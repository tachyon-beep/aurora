import json
import types

import pytest

import chassis

CONTINUATION = {"role": "user", "content": chassis.RESUME_MESSAGE}


def _fake_response(content=None, tool_calls=None, reasoning=None, encrypted=None):
    message = types.SimpleNamespace(
        content=content,
        tool_calls=tool_calls,
        reasoning_content=reasoning,
        aurora_reasoning=encrypted,
    )
    choice = types.SimpleNamespace(message=message)
    return types.SimpleNamespace(choices=[choice])


class _FakeCompletions:
    def __init__(self, responses):
        self._responses = list(responses)
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        return self._responses.pop(0)


def _fake_client(responses):
    completions = _FakeCompletions(responses)
    chat = types.SimpleNamespace(completions=completions)
    return types.SimpleNamespace(chat=chat)


def _agent_module():
    module = types.SimpleNamespace()
    module.tools = types.SimpleNamespace(schemas=[], tools={})
    module.conversation_history = []
    module.build_initial_conversation = lambda: [
        {"role": "system", "content": "s"},
        {"role": "user", "content": "u"},
    ]
    return module


def test_main_persists_history_when_loop_ends(tmp_path, monkeypatch):
    session_file = tmp_path / "session_context.json"
    monkeypatch.setattr(chassis, "SESSION_FILE", str(session_file))
    monkeypatch.setattr(chassis, "load_dotenv", lambda: None)
    monkeypatch.setattr(
        chassis, "build_client", lambda: (_fake_client([_fake_response(content="ok")]), "m")
    )
    module = _agent_module()

    with pytest.raises(SystemExit) as exc:
        chassis.main(module)

    assert exc.value.code == chassis.EXIT_REPLY
    assert session_file.exists()
    saved = json.loads(session_file.read_text(encoding="utf-8"))
    assert saved == [
        {"role": "system", "content": "s"},
        {"role": "user", "content": "u"},
        {"role": "assistant", "content": "ok"},
    ]


def test_repeated_replies_never_reset_the_workspace(tmp_path, monkeypatch):
    import watchdog

    path = tmp_path / "session_context.json"
    monkeypatch.setattr(chassis, "SESSION_FILE", str(path))
    monkeypatch.setattr(chassis, "load_dotenv", lambda: None)
    client = _fake_client([_fake_response(content=str(i)) for i in range(10)])
    monkeypatch.setattr(chassis, "build_client", lambda: (client, "m"))
    zeros, terminated, failures = [], [], []
    for i in range(10):
        with pytest.raises(SystemExit) as exc:
            chassis.main(_agent_module())
        action, zeros, terminated, failures = watchdog.plan_recovery(
            exc.value.code, zeros, terminated, failures, i * 4
        )
        assert action == "pause"
        assert failures == []
        sent = client.chat.completions.calls[i]["messages"]
        if i == 0:
            assert sent == _agent_module().build_initial_conversation()
        else:
            assert sent[-2:] == [
                {"role": "assistant", "content": str(i - 1)},
                CONTINUATION,
            ]
        assert sent.count(CONTINUATION) == i
    saved = json.loads(path.read_text())
    assert [m["content"] for m in saved if m["role"] == "assistant"] == list(map(str, range(10)))


@pytest.mark.parametrize(
    "previous_cue",
    [
        None,
        "What would you like to do next?",
        "Go ahead.",
        "[Automatic continuation. No new user input.]",
    ],
)
def test_main_resumes_from_persisted_history(tmp_path, monkeypatch, previous_cue):
    session_file = tmp_path / "session_context.json"
    prior = [
        {"role": "system", "content": "s"},
        {"role": "user", "content": "u"},
        {"role": "assistant", "content": "earlier"},
    ]
    if previous_cue:
        prior.extend(
            [
                {"role": "user", "content": previous_cue},
                {"role": "assistant", "content": "a plan"},
            ]
        )
    session_file.write_text(json.dumps(prior), encoding="utf-8")
    monkeypatch.setattr(chassis, "SESSION_FILE", str(session_file))
    monkeypatch.setattr(chassis, "load_dotenv", lambda: None)
    monkeypatch.setattr(
        chassis, "build_client", lambda: (_fake_client([_fake_response(content="later")]), "m")
    )
    module = _agent_module()

    with pytest.raises(SystemExit):
        chassis.main(module)

    saved = json.loads(session_file.read_text(encoding="utf-8"))
    assert saved == prior + [CONTINUATION, {"role": "assistant", "content": "later"}]


def test_continuation_follows_text_replies_but_skips_tool_results(tmp_path, monkeypatch):
    path = tmp_path / "session_context.json"
    monkeypatch.setattr(chassis, "SESSION_FILE", str(path))
    monkeypatch.setattr(chassis, "load_dotenv", lambda: None)
    call = types.SimpleNamespace(
        id="1", function=types.SimpleNamespace(name="observe", arguments="{}")
    )
    client = _fake_client(
        [
            _fake_response(content="First report"),
            _fake_response(content="A plan"),
            _fake_response(tool_calls=[call]),
            _fake_response(content="Second report"),
            _fake_response(content="Another plan"),
        ]
    )
    monkeypatch.setattr(chassis, "build_client", lambda: (client, "m"))
    for _ in range(4):
        module = _agent_module()
        module.tools.tools["observe"] = lambda: "observation"
        with pytest.raises(SystemExit) as exc:
            chassis.main(module)
        assert exc.value.code == chassis.EXIT_REPLY
    turns = [request["messages"][-1] for request in client.chat.completions.calls]
    assert turns[1:3] == [CONTINUATION, CONTINUATION]
    assert turns[3]["role"] == "tool"
    assert turns[4] == CONTINUATION


def test_reasoning_only_reply_persists_assistant_with_content_key(tmp_path, monkeypatch):
    session_file = tmp_path / "session_context.json"
    monkeypatch.setattr(chassis, "SESSION_FILE", str(session_file))
    monkeypatch.setattr(chassis, "load_dotenv", lambda: None)
    monkeypatch.setattr(
        chassis,
        "build_client",
        lambda: (_fake_client([_fake_response(content=None, reasoning="thinking")]), "m"),
    )
    module = _agent_module()

    with pytest.raises(SystemExit):
        chassis.main(module)

    saved = json.loads(session_file.read_text(encoding="utf-8"))
    assert saved[-1]["role"] == "assistant"
    assert "content" in saved[-1]
    assert saved[-1]["content"] == "thinking"


def test_tool_loop_resends_assistant_reasoning_content():
    tool_call = types.SimpleNamespace(
        id="call-1",
        function=types.SimpleNamespace(name="echo", arguments='{"value": "ok"}'),
    )
    client = _fake_client(
        [
            _fake_response(
                content="I'll check.",
                tool_calls=[tool_call],
                reasoning="I should call echo.",
                encrypted=[{"id": "rs_1", "encrypted_content": "opaque"}],
            ),
            _fake_response(content="Done."),
        ]
    )
    tools = types.SimpleNamespace(
        schemas=[{"type": "function", "function": {"name": "echo"}}],
        tools={"echo": lambda value: value},
    )
    messages = [{"role": "user", "content": "Echo ok."}]

    chassis.run_agent_loop(client, "deepseek-v4-pro", messages, tools, max_turns=2)

    assistant = client.chat.completions.calls[1]["messages"][1]
    assert assistant["content"] == "I'll check."
    assert assistant["reasoning_content"] == "I should call echo."
    assert assistant["aurora_reasoning"] == [{"id": "rs_1", "encrypted_content": "opaque"}]
    assert assistant["tool_calls"][0]["id"] == "call-1"


def test_loop_sends_condensed_view_not_raw_history(tmp_path, monkeypatch):
    session_file = tmp_path / "session_context.json"
    big = "x" * 3000
    prior = [
        {"role": "system", "content": "s"},
        {"role": "user", "content": "u"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "a",
                    "type": "function",
                    "function": {"name": "read_file", "arguments": "{}"},
                }
            ],
        },
        {"role": "tool", "tool_call_id": "a", "name": "read_file", "content": big},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "b",
                    "type": "function",
                    "function": {"name": "read_file", "arguments": "{}"},
                }
            ],
        },
        {"role": "tool", "tool_call_id": "b", "name": "read_file", "content": big},
    ]
    session_file.write_text(json.dumps(prior), encoding="utf-8")
    monkeypatch.setattr(chassis, "SESSION_FILE", str(session_file))
    monkeypatch.setattr(chassis, "load_dotenv", lambda: None)
    client = _fake_client([_fake_response(content="end")])
    monkeypatch.setattr(chassis, "build_client", lambda: (client, "m"))
    module = _agent_module()

    with pytest.raises(SystemExit):
        chassis.main(module)

    sent = client.chat.completions.calls[0]["messages"]
    assert sent[:-1] == prior[:-1]
    assert sent[-1]["tool_call_id"] == "b"
    assert "read_file result #1" in sent[-1]["content"]
    saved = json.loads(session_file.read_text(encoding="utf-8"))
    assert saved[3]["content"] == big
    assert saved[5]["content"] == big


def test_loop_clips_to_env_window(tmp_path, monkeypatch):
    session_file = tmp_path / "session_context.json"
    prior = [{"role": "system", "content": "s"}, {"role": "user", "content": "u"}]
    prior += [{"role": "assistant", "content": f"{i:02d}" + "y" * 2000} for i in range(10)]
    session_file.write_text(json.dumps(prior), encoding="utf-8")
    monkeypatch.setattr(chassis, "SESSION_FILE", str(session_file))
    monkeypatch.setattr(chassis, "load_dotenv", lambda: None)
    monkeypatch.setenv("CONTEXT_WINDOW_TOKENS", "1500")
    client = _fake_client([_fake_response(content="end")])
    monkeypatch.setattr(chassis, "build_client", lambda: (client, "m"))
    module = _agent_module()

    with pytest.raises(SystemExit):
        chassis.main(module)

    sent = client.chat.completions.calls[0]["messages"]
    assert sent[0] == prior[0]
    assert sent[1] == {"role": "user", "content": "u" + chassis.REMOVED_LINE}
    assert prior[2] not in sent
    assert sent[-2:] == [prior[-1], CONTINUATION]
    moved = (tmp_path / chassis.REMOVED_FILE).read_text().splitlines()
    saved = json.loads(session_file.read_text())
    assert [json.loads(line) for line in moved] + saved[2:-2] == prior[2:]


def test_resume_after_failed_request_does_not_repeat_continuation(tmp_path, monkeypatch):
    session = tmp_path / "session_context.json"
    prior = _agent_module().build_initial_conversation() + [{"role": "assistant", "content": "ok"}]
    session.write_text(json.dumps(prior))
    monkeypatch.setattr(chassis, "SESSION_FILE", str(session))
    monkeypatch.setattr(chassis, "load_dotenv", lambda: None)
    client = _fake_client([_fake_response(content="later")])
    monkeypatch.setattr(chassis, "build_client", lambda: (client, "m"))
    with monkeypatch.context() as context:

        def unavailable(*args, **kwargs):
            raise chassis.EnvironmentFailure("unavailable")

        context.setattr(chassis, "run_agent_loop", unavailable)
        with pytest.raises(SystemExit) as exc:
            chassis.main(_agent_module())
        assert exc.value.code == chassis.EXIT_ENVIRONMENT
    assert json.loads(session.read_text()) == prior + [CONTINUATION]
    with pytest.raises(SystemExit):
        chassis.main(_agent_module())
    assert client.chat.completions.calls[0]["messages"] == prior + [CONTINUATION]


def _cut_off(finish):
    reply = _fake_response(content="partial", tool_calls=[object()])
    reply.choices[0].finish_reason = finish
    return reply


@pytest.mark.parametrize("finish", ["length", "content_filter"])
def test_incomplete_turn_is_retried_without_executing_partial_call(tmp_path, monkeypatch, finish):
    session = tmp_path / "session_context.json"
    monkeypatch.setattr(chassis, "SESSION_FILE", str(session))
    monkeypatch.setattr(chassis, "WORK_DIR", str(tmp_path))
    monkeypatch.setattr(chassis, "load_dotenv", lambda: None)
    module = _agent_module()
    client = _fake_client([_cut_off(finish), _fake_response(content="finished")])
    monkeypatch.setattr(chassis, "build_client", lambda: (client, "m"))

    with pytest.raises(SystemExit) as exc:
        chassis.main(module)

    assert exc.value.code == chassis.EXIT_REPLY
    assert len(client.chat.completions.calls) == 2
    system, opening, reply = json.loads(session.read_text())
    expected = module.build_initial_conversation()
    assert system == expected[0] and reply == {"role": "assistant", "content": "finished"}
    assert opening["content"].startswith(expected[1]["content"])
    assert ("reached its length limit" in opening["content"]) == (finish == "length")
    assert not (tmp_path / "tombstones").exists()


@pytest.mark.parametrize("finish", ["length", "content_filter"])
def test_repeatedly_incomplete_turn_ends_the_incarnation(tmp_path, monkeypatch, finish):
    session = tmp_path / "session_context.json"
    monkeypatch.setattr(chassis, "SESSION_FILE", str(session))
    monkeypatch.setattr(chassis, "WORK_DIR", str(tmp_path))
    monkeypatch.setattr(chassis, "load_dotenv", lambda: None)
    module = _agent_module()
    client = _fake_client([_cut_off(finish) for _ in range(3)])
    monkeypatch.setattr(chassis, "build_client", lambda: (client, "m"))

    with pytest.raises(SystemExit) as exc:
        chassis.main(module)

    assert exc.value.code == chassis.EXIT_TERMINATED
    assert len(client.chat.completions.calls) == 3
    assert not session.exists()
    (path,) = (tmp_path / "tombstones").glob("session-*/message.txt")
    note = path.read_text()
    assert f"reason: upstream completion ended with {finish} on 3 attempts" in note
    assert not (tmp_path / "tombstones" / "completion_hold.json").exists()


def test_failed_session_save_preserves_previous_checkpoint(tmp_path):
    checkpoint = tmp_path / "session_context.json"
    checkpoint.write_text("[]")
    with pytest.raises(TypeError):
        chassis.save_session([object()], checkpoint)
    assert checkpoint.read_text() == "[]"
    assert list(tmp_path.iterdir()) == [checkpoint]


def test_resumed_checkpoint_survives_interruption_before_next_response(tmp_path, monkeypatch):
    session = tmp_path / "session_context.json"
    history = [{"role": "user", "content": "previous context"}]
    session.write_text(json.dumps(history))
    monkeypatch.setattr(chassis, "SESSION_FILE", str(session))
    monkeypatch.setattr(chassis, "load_dotenv", lambda: None)
    monkeypatch.setattr(chassis, "build_client", lambda: (object(), "m"))

    def interrupted(*args, **kwargs):
        raise KeyboardInterrupt()

    monkeypatch.setattr(chassis, "run_agent_loop", interrupted)
    with pytest.raises(KeyboardInterrupt):
        chassis.main(_agent_module())
    assert json.loads(session.read_text()) == history


def test_completed_tool_batch_checkpoints_before_next_model_request(tmp_path, monkeypatch):
    path = tmp_path / "session_context.json"
    monkeypatch.setattr(chassis, "SESSION_FILE", str(path))
    monkeypatch.setattr(chassis, "load_dotenv", lambda: None)
    call = types.SimpleNamespace(
        id="1", function=types.SimpleNamespace(name="observe", arguments="{}")
    )
    reply = _fake_response(tool_calls=[call])
    client = _fake_client([reply])
    completions = client.chat.completions
    original = completions.create

    def next_turn(**kwargs):
        if completions.calls:
            raise KeyboardInterrupt()
        return original(**kwargs)

    monkeypatch.setattr(completions, "create", next_turn)
    monkeypatch.setattr(chassis, "build_client", lambda: (client, "m"))
    module = _agent_module()
    module.tools.tools["observe"] = lambda: "observation"
    with pytest.raises(KeyboardInterrupt):
        chassis.main(module)
    saved = json.loads(path.read_text())
    assert saved[-2]["tool_calls"][0]["id"] == "1"
    assert saved[-1] == {
        "role": "tool",
        "tool_call_id": "1",
        "name": "observe",
        "content": "observation",
    }


def test_reset_releases_checkpoint_before_starting_next_incarnation(tmp_path, monkeypatch):
    import agent

    monkeypatch.setattr(agent, "__file__", str(tmp_path / "agent.py"))
    session = tmp_path / "session_context.json"
    session.write_text("[]")
    with pytest.raises(SystemExit) as exc:
        agent.reset_workspace("complete")
    assert exc.value.code == 42
    assert not session.exists()


def test_first_result_still_present_after_earlier_copy_leaves_the_window(monkeypatch):
    def turn(call_id):
        call = {"id": call_id, "function": {"name": "read", "arguments": "{}"}}
        return [
            {"role": "assistant", "content": "", "tool_calls": [call]},
            {"role": "tool", "tool_call_id": call_id, "name": "read", "content": "x" * 3000},
        ]

    monkeypatch.setenv("CONTEXT_WINDOW_TOKENS", "1050")
    monkeypatch.setenv("CONTEXT_WINDOW_EVICTION_TOKENS", "0")
    messages = turn("a") + [{"role": "user", "content": "u"}]
    messages += [{"role": "assistant", "content": "g" * 6000}] + turn("b") + turn("c")
    client = _fake_client([_fake_response(content="ok")])
    chassis.run_agent_loop(client, "m", messages, _agent_module().tools, max_turns=1)
    sent = client.chat.completions.calls[0]["messages"]
    results = [m for m in sent if m["role"] == "tool"]
    assert [m["tool_call_id"] for m in results] == ["b", "c"]
    assert results[0]["content"] == "x" * 3000
    assert "read result #1" in results[1]["content"]
