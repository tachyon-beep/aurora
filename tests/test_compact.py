"""The context and compact tools, and the way a full conversation gives up its oldest messages.

The tools change agent.conversation_history in place: it is the same list object that
chassis.run_agent_loop iterates, so it must never be rebound.
"""

import json
import types

import pytest

import agent
import chassis


def _step(i, size=2000, name="look"):
    call = {
        "id": f"c{i}",
        "type": "function",
        "function": {"name": name, "arguments": f'{{"n": {i}}}'},
    }
    return [
        {"role": "assistant", "content": "", "tool_calls": [call]},
        {"role": "tool", "tool_call_id": f"c{i}", "name": name, "content": f"r{i} " + "x" * size},
    ]


def _conversation(steps, size=2000):
    history = [{"role": "system", "content": "s"}, {"role": "user", "content": "Begin."}]
    for i in range(1, steps + 1):
        history += _step(i, size)
    return history


@pytest.fixture
def history(monkeypatch):
    monkeypatch.setenv("CONTEXT_WINDOW_TOKENS", "10000")
    monkeypatch.delenv("CONTEXT_WINDOW_EVICTION_TOKENS", raising=False)
    held = _conversation(12)
    monkeypatch.setattr(agent, "conversation_history", held)
    return held


def _moved(tmp_path):
    path = tmp_path / chassis.REMOVED_FILE
    return [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []


def _ids(messages):
    return [m["tool_call_id"] for m in messages if m["role"] == "tool"]


def _client(replies):
    """A model double. Each reply is an exception, a finish reason, text or a list of calls."""
    sent = []

    def create(**kwargs):
        sent.append(json.loads(json.dumps(kwargs["messages"])))
        reply = replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        calls = [
            types.SimpleNamespace(
                id=f"n{len(sent)}-{i}", function=types.SimpleNamespace(name=n, arguments=a)
            )
            for i, (n, a) in enumerate(reply if isinstance(reply, list) else [])
        ]
        message = types.SimpleNamespace(
            content=None if calls else reply, tool_calls=calls, reasoning_content="thought"
        )
        finish = "length" if reply == "length" else None
        return types.SimpleNamespace(
            choices=[types.SimpleNamespace(message=message, finish_reason=finish)]
        )

    chat = types.SimpleNamespace(completions=types.SimpleNamespace(create=create))
    return types.SimpleNamespace(chat=chat), sent


def _loop(history, replies, checkpoint=None, **functions):
    client, sent = _client(replies)
    tools = types.SimpleNamespace(schemas=[], tools=functions)
    chassis.run_agent_loop(client, "m", history, tools, len(replies), checkpoint)
    return sent


def test_context_reports_usage_and_the_largest_steps_without_changing_anything(history):
    history[6:8] = _step(3, 8000)
    before = json.dumps(history)
    lines = agent.context().splitlines()
    used = chassis._estimate_tokens(history)
    assert lines[0] == (f"context: {used} of 10000 estimated tokens in use ({round(used / 100)}%)")
    assert lines[1].startswith("12 steps")
    sizes = {int(x.split(":")[0]): int(x.split()[1]) for x in lines[2:]}
    assert list(sizes) == list(range(1, 13))
    assert max(sizes, key=sizes.get) == 3
    assert 'look {"n": 3}' in lines[4]
    assert json.dumps(history) == before


def test_context_stays_short_and_accounts_for_every_step(monkeypatch):
    monkeypatch.setenv("CONTEXT_WINDOW_TOKENS", "0")
    monkeypatch.setattr(agent, "conversation_history", _conversation(200, 50))
    lines = agent.context().splitlines()
    assert "no limit is set" in lines[0]
    assert len(lines) == 3 + agent.CONTEXT_STEPS_SHOWN
    assert lines[-1].startswith("the other 180 steps: ")


def test_compact_keeps_notes_the_opening_and_the_newest_steps(history, tmp_path):
    original = list(history)
    out = agent.compact("found the garden")
    assert agent.conversation_history is history
    assert history[0] == original[0]
    assert history[1]["content"] == (
        "Begin." + chassis.REMOVED_LINE + chassis.NOTES_LINE + "found the garden"
    )
    assert history[-1] is original[-1]
    assert chassis._estimate_tokens(history) <= 2600
    assert _moved(tmp_path) + history[2:] == original[2:]
    assert out.startswith(f"Moved {len(original) - len(history)} messages to ")


def test_compact_removes_only_the_named_steps(history, tmp_path):
    agent.compact("", steps="2-3, 5")
    assert _ids(history) == ["c1", "c4"] + [f"c{i}" for i in range(6, 13)]
    assert _ids(_moved(tmp_path)) == ["c2", "c3", "c5"]
    assert history[1]["content"] == "Begin." + chassis.REMOVED_LINE


@pytest.mark.parametrize(
    "steps", ["12", "0", "3-99999999999", "5-2", "all", "all except 3", "-3", "3 4"]
)
def test_compact_refuses_steps_it_cannot_remove(history, tmp_path, steps):
    before = json.dumps(history)
    out = agent.compact("n", steps=steps)
    assert out.startswith("error") and "nothing was changed" in out
    assert json.dumps(history) == before and not _moved(tmp_path)


def test_new_notes_replace_the_old_and_empty_notes_keep_them(history):
    agent.compact("first")
    agent.compact("", steps="1")
    assert history[1]["content"].endswith(chassis.NOTES_LINE + "first")
    agent.compact("second")
    assert history[1]["content"].count(chassis.NOTES_LINE) == 1
    assert history[1]["content"].endswith("second") and "first" not in history[1]["content"]


def test_notes_without_removed_messages_do_not_claim_a_removal(monkeypatch):
    monkeypatch.setenv("CONTEXT_WINDOW_TOKENS", "10000")
    held = _conversation(1)
    monkeypatch.setattr(agent, "conversation_history", held)
    for text in ("one", "two"):
        assert agent.compact(text).startswith("Moved 0 messages")
        assert held[1]["content"] == "Begin." + chassis.NOTES_LINE + text


def test_oversized_notes_are_refused(history):
    before = json.dumps(history)
    assert "exceed 2500 estimated tokens" in agent.compact("n" * 20000)
    assert json.dumps(history) == before


def test_nothing_is_removed_when_the_file_cannot_be_written(history, monkeypatch):
    def full(messages):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(chassis, "append_removed", full)
    before = json.dumps(history)
    assert "nothing was changed: [Errno 28]" in agent.compact("n")
    monkeypatch.setenv("CONTEXT_WINDOW_TOKENS", "3000")
    (sent,) = _loop(history, ["ok"])
    assert json.dumps(history[:-1]) == before
    assert chassis._estimate_tokens(sent) <= 3000


def test_a_full_conversation_moves_its_oldest_messages_and_says_so(history, tmp_path, monkeypatch):
    agent.compact("kept", steps="1")
    monkeypatch.setenv("CONTEXT_WINDOW_TOKENS", "4000")
    original = list(history)
    (sent,) = _loop(history, ["ok"])
    assert chassis._estimate_tokens(sent) <= 3000
    assert sent == history[:-1]
    assert sent[1]["content"] == ("Begin." + chassis.REMOVED_LINE + chassis.NOTES_LINE + "kept")
    assert _moved(tmp_path)[2:] + history[2:-1] == original[2:]


def test_usage_notice_appears_once_when_a_mark_is_passed(monkeypatch):
    monkeypatch.setenv("CONTEXT_WINDOW_TOKENS", "4000")
    history = _conversation(0)
    calls = [[("look", f'{{"n": {n}}}')] for n in range(4)]
    _loop(history, calls, look=lambda n: f"{n}" + "x" * 2900)
    notices = [m["content"].count("[context: ") for m in history if m["role"] == "tool"]
    assert notices == [0, 0, 1, 1]
    assert "of 4000 estimated tokens in use" in history[-1]["content"]


def test_one_large_result_does_not_push_out_the_conversation(history, tmp_path):
    big = "B" * 400000
    _, second = _loop(history, [[("big", "{}")], "ok"], big=lambda: big)
    assert _ids(second)[:-1] == [f"c{i}" for i in range(1, 13)]
    assert second[-1]["content"].startswith("B" * 10000 + "\n[390000 of 400000 characters omitted")
    assert _moved(tmp_path)[0]["content"] == big


def test_a_thought_beside_a_tool_call_is_sent_once():
    history = _conversation(0)
    _, second = _loop(history, [[("look", "{}")], "ok"], look=lambda: "r")
    assert json.dumps(second).count("thought") == 1


class _TooLong(Exception):
    status_code = 400


def test_a_request_the_model_finds_too_long_is_halved_until_it_fits(history, tmp_path):
    before = chassis._estimate_tokens(history)
    fault = "the request exceeds the available context size"
    sent = _loop(history, [_TooLong(fault), _TooLong(fault), "ok"])
    assert chassis._estimate_tokens(sent[1]) <= before // 2
    assert chassis._estimate_tokens(sent[2]) <= before // 4
    assert _moved(tmp_path)
    with pytest.raises(chassis.UnrecoverableRequestError):
        _loop(_conversation(1), [_TooLong(fault)] * 9)


def test_a_newest_batch_the_model_finds_too_long_is_shortened(history, tmp_path):
    del history[2:]
    history += _step(1, 9000)
    sent = _loop(history, [_TooLong("prompt is too long"), "ok"])
    assert _ids(sent[1]) == ["c1"]
    assert sent[1][-1]["content"].endswith("[tool output truncated]")
    assert len(_moved(tmp_path)[0]["content"]) > 9000


def test_the_last_attempt_after_length_cut_offs_sends_half(history):
    sent = _loop(history, ["length", "length", "ok"])
    assert sent[0][:-1] == sent[1][:-1]
    assert sent[1][-1]["content"].startswith(sent[0][-1]["content"])
    assert "reached its length limit" in sent[1][-1]["content"]
    assert chassis._estimate_tokens(sent[2]) <= chassis._estimate_tokens(sent[0]) // 2


def test_a_call_that_stops_the_process_is_in_the_saved_conversation():
    saved = []

    def stop():
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        _loop(
            _conversation(0),
            [[("look", "{}"), ("stop", "{}")]],
            lambda messages: saved.append(json.dumps(messages)),
            look=lambda: "seen",
            stop=stop,
        )
    results = [m["content"] for m in chassis.repair_send_view(json.loads(saved[-1]))[3:]]
    assert results == ["seen", chassis.UNAVAILABLE_RESULT]
