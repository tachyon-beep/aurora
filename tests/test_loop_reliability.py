"""Faults that a long unattended run meets, against the real loop and the real watchdog."""

import json
import os
import shutil
import subprocess
import sys
import threading
import types
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

import agent
import chassis
import recorder_local

ROOT = Path(__file__).resolve().parents[1]
FILES = ("agent.py", "agent_stock.py", "chassis.py", "watchdog.py", "system_prompt.txt")


def _call(call_id, name, arguments="{}"):
    return types.SimpleNamespace(
        id=call_id, function=types.SimpleNamespace(name=name, arguments=arguments)
    )


def _client(replies, prompt_tokens=None):
    """A model double. Each reply is an exception, "length", text, or a list of calls."""
    sent = []

    def create(**kwargs):
        sent.append(json.loads(json.dumps(kwargs)))
        reply = replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        calls = reply if isinstance(reply, list) else None
        message = types.SimpleNamespace(content="" if calls else reply, tool_calls=calls)
        finish = "length" if reply == "length" else "stop"
        usage = prompt_tokens and types.SimpleNamespace(prompt_tokens=prompt_tokens(kwargs))
        choice = types.SimpleNamespace(message=message, finish_reason=finish)
        return types.SimpleNamespace(choices=[choice], usage=usage)

    completions = types.SimpleNamespace(create=create)
    return types.SimpleNamespace(chat=types.SimpleNamespace(completions=completions)), sent


def _run(replies, functions, checkpoint=None, prompt_tokens=None, history=None):
    history = history or [{"role": "system", "content": "s"}, {"role": "user", "content": "u"}]
    client, sent = _client(replies, prompt_tokens)
    tools = types.SimpleNamespace(schemas=[], tools=functions)
    chassis.run_agent_loop(client, "m", history, tools, len(replies), checkpoint)
    return history, sent


def _results(history):
    return [m["content"] for m in history if m["role"] == "tool"]


def test_a_tool_that_exits_returns_an_error_and_done_still_ends_the_process():
    def stop(code):
        raise SystemExit(code)

    arguments = [_call("a", "stop", '{"code": 1}'), _call("b", "stop", '{"code": 0}')]
    history, _ = _run([arguments, "ok"], {"stop": stop})
    assert _results(history) == [
        "Error executing tool: it called sys.exit(1)",
        "Error executing tool: it called sys.exit(0)",
    ]
    for code in (42, 45):
        with pytest.raises(SystemExit):
            _run([[_call("a", "stop", json.dumps({"code": code}))]], {"stop": stop})


def test_text_that_utf8_cannot_carry_does_not_enter_the_conversation(monkeypatch):
    def fail():
        raise ValueError("bad \udce9")

    calls = [_call("a", "look"), _call("b", "fail")]
    history, _ = _run([calls, "reply \ud83d"], {"look": lambda: "x\udce9", "fail": fail})
    monkeypatch.setattr(agent, "conversation_history", history)
    assert agent.compact("note \ud83d").startswith("Moved")
    json.dumps(history, ensure_ascii=False).encode("utf-8")
    assert _results(history) == ["x?", "Error executing tool: ValueError: bad ?"]


def test_a_full_disk_leaves_the_tools_running_and_is_reported():
    ran = []
    full = [True]

    def checkpoint(messages):
        if full[0]:
            raise OSError(28, "No space left on device")

    def free():
        ran.append(1)
        full[0] = False
        return "freed"

    replies = [[_call("a", "look")], [_call("b", "free")], "ok"]
    history, _ = _run(replies, {"look": lambda: "seen", "free": free}, checkpoint)
    assert ran and _results(history) == [
        "seen\n\n[The conversation could not be saved: [Errno 28] No space left on device]",
        "freed",
    ]


def test_a_reply_that_cannot_be_saved_continues_in_memory(monkeypatch, tmp_path):
    client, sent = _client(["first", "second"])
    saves = []

    def save(messages, path=None):
        saves.append(1)
        if len(saves) == 1:
            raise OSError(28, "No space left on device")

    monkeypatch.setattr(chassis, "load_dotenv", lambda: None)
    monkeypatch.setattr(chassis, "build_client", lambda: (client, "m"))
    monkeypatch.setattr(chassis, "SESSION_FILE", str(tmp_path / "none.json"))
    monkeypatch.setattr(chassis, "save_session", save)
    monkeypatch.setattr(chassis.time, "sleep", lambda seconds: None)
    module = types.SimpleNamespace(
        tools=types.SimpleNamespace(schemas=[], tools={}),
        conversation_history=[],
        build_initial_conversation=lambda: [{"role": "user", "content": "u"}],
    )
    held = module.conversation_history
    with pytest.raises(SystemExit) as stop:
        chassis.main(module)
    assert stop.value.code == chassis.EXIT_REPLY
    assert [m["content"] for m in sent[1]["messages"]] == ["u", "first", chassis.RESUME_MESSAGE]
    assert module.conversation_history is held and held[-1]["content"] == "second"


@pytest.mark.parametrize(
    "text, result, kept",
    [
        ("", "ran", "{}"),
        (None, "ran", "{}"),
        ("```json\n{}\n```", "ran", "{}"),
        ("[]", "not a JSON object. The tool did not run. Received: []", "{}"),
        ('{"a": ', 'The tool did not run. Received: {"a":', "{}"),
        ('{ "a": 1}', "TypeError", '{ "a": 1}'),
    ],
)
def test_malformed_arguments_are_reported_and_not_sent_back(text, result, kept):
    history, sent = _run([[_call("a", "look", text)], "ok"], {"look": lambda: "ran"})
    assert result in _results(history)[0]
    (call,) = sent[1]["messages"][2]["tool_calls"]
    assert call["function"]["arguments"] == kept


def test_the_estimate_follows_the_reported_size_of_the_last_request(monkeypatch):
    """Digits take about a token each, four times the usual estimate."""
    monkeypatch.setenv("CONTEXT_WINDOW_TOKENS", "20000")

    def count(kwargs):
        return sum(chassis._message_length(m) for m in kwargs["messages"])

    calls = [[_call(str(n), "table")] for n in range(12)]
    rows = iter(range(100))
    history, sent = _run(calls, {"table": lambda: str(next(rows)) * 1500}, None, count)
    assert max(sum(map(chassis._message_length, r["messages"])) for r in sent) <= 23000
    text = "".join(_results(history))
    assert "[context: " in text or chassis.REMOVED_LINE in history[1]["content"]
    assert chassis._estimate_tokens(history) > 2 * (len(json.dumps(history)) // 4)


@pytest.mark.parametrize("reported", [None, 0, 1, "9"])
def test_a_missing_or_small_report_keeps_the_estimate(reported):
    _run(["ok"], {}, None, lambda kwargs: reported)
    assert chassis._token_scale == 1.0


def test_local_replies_are_limited_and_others_are_not(monkeypatch):
    monkeypatch.setenv("AURORA_SOLO", "1")
    assert _run(["ok"], {})[1][0]["max_tokens"] == 32000
    monkeypatch.delenv("AURORA_SOLO")
    assert "max_tokens" not in _run(["ok"], {})[1][0]


def test_a_local_reply_can_reach_its_limit_before_the_timeouts():
    slowest_tokens_per_second = 10
    assert recorder_local.TIMEOUT * slowest_tokens_per_second >= chassis.LOCAL_REPLY_TOKENS
    assert chassis.LOCAL_TIMEOUT_SECONDS > recorder_local.TIMEOUT


def test_repeated_cut_offs_shrink_a_local_conversation_until_it_works(monkeypatch):
    monkeypatch.setenv("AURORA_SOLO", "1")
    history = [{"role": "user", "content": "u"}]
    history += [{"role": "user", "content": f"{n} " + "x" * 2000} for n in range(16)]
    _, sent = _run(["length"] * 5 + ["ok"], {}, history=list(history))
    sizes = [len(r["messages"]) for r in sent]
    assert sizes[0] == sizes[1] == sizes[2] > sizes[3] > sizes[4] > sizes[5]
    assert json.dumps(sent[2]).count("reached its length limit") == 1
    with pytest.raises(chassis.UnrecoverableRequestError, match="length"):
        _run(["length"] * 40, {}, history=list(history))


class _Refused(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status_code = status


EFFORT_ERROR = (
    'reasoning_effort "high" is not supported by the chat template, '
    "supported levels: low, medium, xhigh"
)


def test_a_refused_reasoning_effort_is_dropped_and_reported(monkeypatch):
    monkeypatch.setenv("REASONING_EFFORT", "high")
    replies = [_Refused(400, EFFORT_ERROR), [_call("a", "look")], "ok"]
    history, sent = _run(replies, {"look": lambda: "seen"})
    assert [r.get("reasoning_effort") for r in sent] == ["high", None, None]
    assert history[1]["content"].endswith(
        "[The model does not accept the reasoning effort high. Requests are sent without one.]"
    )
    monkeypatch.setenv("REASONING_EFFORT", "low")
    assert _run(["ok"], {})[1][0]["reasoning_effort"] == "low"


def _server(refuses):
    """A local server double that answers 500 to the requests that refuses accepts."""
    sent = []

    def create(**kwargs):
        sent.append(kwargs)
        if refuses(kwargs):
            raise _Refused(500, "Jinja Exception: Unexpected message role.")
        message = types.SimpleNamespace(content="ok", tool_calls=None)
        return types.SimpleNamespace(
            choices=[types.SimpleNamespace(message=message, finish_reason="stop")]
        )

    completions = types.SimpleNamespace(create=create)
    return types.SimpleNamespace(chat=types.SimpleNamespace(completions=completions)), sent


def _refused_run(refuses, solo="1"):
    history = [{"role": "system", "content": "s"}, {"role": "user", "content": "u"}]
    history += [{"role": "user", "content": f"{n} " + "x" * 2000} for n in range(8)]
    client, sent = _server(refuses)
    request = {"model": "m", "messages": list(history), "tools": ["t"]}
    os.environ["AURORA_SOLO"] = solo
    chassis.create_with_recovery(client, request, history, sleep=lambda seconds: None)
    return history, sent


@pytest.fixture
def _solo(monkeypatch):
    monkeypatch.setenv("AURORA_SOLO", "1")


def test_a_refused_conversation_is_shortened_until_it_is_accepted(_solo, tmp_path):
    history, _ = _refused_run(lambda k: any(m["content"][:2] == "1 " for m in k["messages"]))
    assert history[-1]["content"].startswith("7 ") and len(history) > 2
    assert '"1 xx' in (tmp_path / chassis.REMOVED_FILE).read_text()


def test_a_server_that_refuses_everything_pauses_with_the_conversation_whole(_solo, tmp_path):
    with pytest.raises(chassis.EnvironmentFailure):
        _refused_run(lambda kwargs: True)
    assert not (tmp_path / chassis.REMOVED_FILE).exists()


def test_refused_tools_or_settings_keep_the_conversation(_solo, tmp_path):
    with pytest.raises(chassis.SettingsFailure):
        _refused_run(lambda kwargs: "tools" in kwargs)
    assert not (tmp_path / chassis.REMOVED_FILE).exists()


def test_a_paid_provider_gets_no_test_requests(_solo):
    with pytest.raises(chassis.EnvironmentFailure):
        _refused_run(lambda kwargs: True if kwargs.get("tools") else pytest.fail("test"), "0")


@pytest.mark.parametrize(
    "timings, limit",
    [
        ({"predicted_n": 500, "predicted_per_second": 12.0}, 32000),
        ({"predicted_n": 500, "predicted_per_second": 4.0}, 10890),
        ({"predicted_n": 20, "predicted_per_second": 1.0}, 32000),
        ({"predicted_n": 500}, 32000),
        (None, 32000),
    ],
)
def test_a_slow_model_gets_a_reply_limit_it_can_reach(timings, limit):
    chassis._measure_speed(types.SimpleNamespace(timings=timings))
    assert chassis._reply_limit == limit


def test_the_note_of_a_terminated_conversation_carries_the_saved_notes(tmp_path):
    opening = {"role": "user", "content": "Begin." + chassis.NOTES_LINE + "found it"}
    with pytest.raises(SystemExit):
        chassis.terminate_incarnation([opening], "x", str(tmp_path), str(tmp_path / "s.json"))
    (path,) = (tmp_path / "tombstones").glob("session-*/message.txt")
    note = path.read_text()
    assert note.endswith("notes saved with the compact tool:\nfound it\n")


def test_read_file_refuses_a_pipe(tmp_path):
    os.mkfifo(tmp_path / "pipe")
    assert "not a regular file" in agent.read_file(str(tmp_path / "pipe"))


@pytest.fixture
def stack(tmp_path):
    """The real watchdog and agent on a scripted model, with only the pauses shortened."""
    for name in FILES:
        shutil.copy(ROOT / name, tmp_path)
    (tmp_path / "user_prompt.txt").write_text("Begin.")
    source = (tmp_path / "watchdog.py").read_text()
    source = source.replace("time.sleep(2)", "time.sleep(0.1)").replace(
        "PAUSE_SECONDS = 60", "PAUSE_SECONDS = 0"
    )
    (tmp_path / "watchdog.py").write_text(source)
    (tmp_path / ".gitignore").write_text("tombstones/\nsession_context.json\n")
    for command in (
        ("init", "-q"),
        ("add", "-A"),
        ("-c", "user.name=a", "-c", "user.email=a@localhost", "commit", "-qm", "baseline"),
        ("tag", "baseline"),
    ):
        subprocess.run(["git", "-C", str(tmp_path), *command], check=True)

    def run(replies):
        requests = []
        finished = threading.Event()

        class Model(BaseHTTPRequestHandler):
            def do_POST(self):
                requests.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
                if len(requests) > len(replies):
                    finished.set()
                    threading.Event().wait(30)
                name, arguments = replies[len(requests) - 1]
                call = {"name": name, "arguments": json.dumps(arguments)}
                call = {"id": f"c{len(requests)}", "type": "function", "function": call}
                message = {"role": "assistant", "content": "", "tool_calls": [call]}
                choice = {"index": 0, "finish_reason": "tool_calls", "message": message}
                body = {"id": "x", "object": "chat.completion", "created": 0, "model": "m"}
                payload = json.dumps(body | {"choices": [choice]}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Model)
        server.daemon_threads = True
        server.block_on_close = False
        threading.Thread(target=server.serve_forever, daemon=True).start()
        environment = {
            "PATH": os.environ["PATH"],
            "HOME": str(tmp_path),
            "LLM_BASE_URL": f"http://127.0.0.1:{server.server_port}/v1",
            "LLM_MODEL": "m",
            "LLM_SOCKET_PATH": "",
            "AURORA_SOLO": "1",
            "BUILD_DIR": str(tmp_path / "absent"),
            "TELEMETRY_DIR": str(tmp_path / "absent"),
        }
        watchdog = subprocess.Popen(
            [sys.executable, "-B", str(tmp_path / "watchdog.py")],
            cwd=tmp_path,
            env=environment,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        try:
            assert finished.wait(40), f"only {len(requests)} requests"
        finally:
            os.killpg(watchdog.pid, 9)
            watchdog.wait()
            server.shutdown()
            server.server_close()
        return requests

    return tmp_path, run


KILL = ("run_command", {"command": "kill -9 $PPID"})


def test_killing_the_process_loses_no_work_and_is_explained(stack):
    home, run = stack
    requests = run([("write_file", {"path": "notes/w.md", "content": "w"}), KILL])
    assert (home / "notes/w.md").read_text() == "w"
    newest = requests[-1]["messages"][-1]["content"]
    assert newest.startswith(chassis.UNAVAILABLE_RESULT)
    assert newest.endswith("started again. No files were changed.]")


def test_repeated_crashes_move_the_work_aside_and_say_where(stack):
    home, run = stack
    requests = run([("write_file", {"path": "notes/w.md", "content": "w"}), KILL, KILL, KILL, KILL])
    (copy,) = home.glob("recovered/*/notes/w.md")
    assert copy.read_text() == "w" and not (home / "notes").exists()
    opening = requests[-1]["messages"]
    assert [m["role"] for m in opening] == ["system", "user"]
    assert "A new conversation was started." in opening[-1]["content"]
    directory = copy.parent.parent.relative_to(home)
    assert any(f"are in {directory}." in json.dumps(r["messages"]) for r in requests)


def test_a_broken_chassis_edit_is_replaced_and_kept(stack):
    home, run = stack
    broken = {"path": "chassis.py", "old_text": "        make_room(messages)\n"}
    requests = run(
        [
            ("write_file", {"path": "notes/w.md", "content": "w"}),
            ("edit_file", broken | {"new_text": "        make_rom(messages)\n"}),
            ("migrate", {}),
        ]
    )
    assert "make_rom(" not in (home / "chassis.py").read_text()
    (copy,) = home.glob("recovered/*/chassis.py")
    assert "make_rom(" in copy.read_text()
    assert list(home.glob("recovered/*/notes/w.md"))
    assert "The original files were restored." in requests[-1]["messages"][-1]["content"]
