"""Extension loading, migrate restarts, reset_context and reset."""

import json
import os
import shutil
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

import agent
import chassis
import watchdog
from aurora_history.sources import TOMBSTONE_PATTERN

ROOT = Path(__file__).resolve().parent.parent
TOOL = '''from agent import tools


@tools.register
def double(n: int) -> str:
    """Return twice a number."""
    return str(2 * n)
'''


def _call(ident, name, **arguments):
    return {
        "id": ident,
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(arguments)},
    }


PACKET = ["agent.py", "chassis.py", "message.txt", "session_log.jsonl"]


@pytest.fixture
def home(tmp_path, monkeypatch):
    for name in ("agent.py", "agent_stock.py", "chassis.py", "system_prompt.txt"):
        shutil.copy(ROOT / name, tmp_path)
    (tmp_path / "user_prompt.txt").write_text("Begin.\n")
    monkeypatch.setattr(agent, "__file__", str(tmp_path / "agent.py"))
    monkeypatch.setattr(chassis, "WORK_DIR", str(tmp_path))
    monkeypatch.setattr(agent.tools, "tools", dict(agent.tools.tools))
    monkeypatch.setattr(agent.tools, "schemas", list(agent.tools.schemas))
    return tmp_path


@pytest.fixture
def restarts(monkeypatch):
    seen = []

    def execv(*args):
        seen.append(args)
        raise SystemExit("restarted")

    monkeypatch.setattr(agent.os, "execv", execv)
    return seen


def _history(monkeypatch, *names, answered=0):
    calls = [_call(f"c{n}", name) for n, name in enumerate(names)]
    history = [{"role": "user", "content": "u"}, {"role": "assistant", "tool_calls": calls}]
    history += [
        {"role": "tool", "tool_call_id": c["id"], "name": c["function"]["name"], "content": "ok"}
        for c in calls[:answered]
    ]
    monkeypatch.setattr(agent, "conversation_history", history)
    return history


def _saved_results(home):
    saved = json.loads((home / "session_context.json").read_text())
    assert chassis.repair_send_view(saved) == saved
    return [m["content"] for m in saved if m["role"] == "tool"]


def test_tool_files_load_and_a_faulty_one_adds_nothing(home):
    (home / "tools").mkdir()
    (home / "tools/a_good.py").write_text(TOOL)
    (home / "tools/b_bad.py").write_text(TOOL.replace("double", "triple") + "missing_name\n")
    (home / "tools/c_exit.py").write_text("raise SystemExit(0)\n")
    (home / "tools/_helper.py").write_text("missing_name\n")
    errors = agent.load_tools()
    assert [e.split(" ")[0] for e in errors] == ["tools/b_bad.py", "tools/c_exit.py"]
    assert "NameError" in errors[0]
    assert agent.tools.tools["double"](n=4) == "8"
    assert "triple" not in agent.tools.tools
    assert [s["function"]["name"] for s in agent.tools.schemas] == list(agent.tools.tools)


@pytest.mark.parametrize("answered", [0, 1, 2])
def test_migrate_answers_every_call_in_its_batch(home, restarts, monkeypatch, answered):
    names = ["write_file", "write_file", "validate"]
    names.insert(answered, "migrate")
    history = _history(monkeypatch, *names, answered=answered)
    before = list(history)
    with pytest.raises(SystemExit):
        agent.migrate()
    results = _saved_results(home)
    assert results[:answered] == ["ok"] * answered
    assert results[answered].startswith("Restarted with the current code. Registered tools: read_")
    assert set(results[answered + 1 :]) == {"not run: the process restarted first"}
    assert history == before


@pytest.mark.parametrize(
    "change, expected",
    [
        (lambda s: s + "def (:\n", "SyntaxError"),
        (lambda s: s.replace("tools = ToolRegistry()", "tools = Missing()"), "NameError"),
        (lambda s: s + "\n\ndef late():\n    pass\n", "does not end with"),
        (lambda s: "", "does not end with"),
    ],
)
def test_migrate_refuses_code_that_would_not_run(home, restarts, monkeypatch, change, expected):
    _history(monkeypatch, "migrate")
    source = home / "agent.py"
    source.write_text(change(source.read_text()))
    out = agent.migrate()
    assert out.startswith("error during migration; the current process continues:")
    assert expected in out
    assert not restarts and not (home / "session_context.json").exists()


def test_migrate_reports_a_faulty_tool_file(home, restarts, monkeypatch):
    _history(monkeypatch, "migrate")
    (home / "tools").mkdir()
    (home / "tools/bad.py").write_text("missing_name\n")
    out = agent.migrate()
    assert "tools/bad.py did not load" in out and "NameError" in out
    assert not restarts


def test_a_failed_save_does_not_record_success(home, restarts, monkeypatch):
    history = _history(monkeypatch, "migrate")

    def full(*args):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(chassis, "save_session", full)
    out = agent.migrate()
    assert out.startswith("error") and "No space left" in out
    assert len(history) == 2 and not restarts


def test_done_ends_the_conversation_and_keeps_the_workspace(home, monkeypatch):
    history = _history(monkeypatch, "reset_context", "list_dir")
    (home / "session_context.json").write_text("[]")
    chassis.append_removed([{"role": "assistant", "content": "older"}])
    (home / "agent.py").write_text("changed = True\n")
    with pytest.raises(SystemExit) as stop:
        agent.reset_context(json.loads('"bye \\ud83d"'))
    assert watchdog.plan_recovery(stop.value.code, [], [], [], 1.0)[0] == "pause"
    assert not (home / "session_context.json").exists()
    assert (home / "agent.py").read_text() == "changed = True\n"
    (folder,) = (home / "tombstones").iterdir()
    assert TOMBSTONE_PATTERN.fullmatch(folder.name)
    assert sorted(p.name for p in folder.iterdir()) == PACKET
    assert (folder / "message.txt").read_text() == "bye \\ud83d"
    assert (folder / "agent.py").read_text() == "changed = True\n"
    assert (folder / "chassis.py").read_bytes() == (home / "chassis.py").read_bytes()
    lines = [json.loads(line) for line in (folder / "session_log.jsonl").read_text().splitlines()]
    assert lines == [{"role": "assistant", "content": "older"}, *history]
    opening = agent.build_initial_conversation()[1]["content"]
    assert opening == (
        f"Begin.\n\n[An earlier conversation ended. It was saved in tombstones/{folder.name}, "
        "which contains agent.py, chassis.py, message.txt, session_log.jsonl.]"
    )


def test_each_conversation_gets_its_own_folder_and_only_its_own_messages(home, monkeypatch):
    for word in ("first", "second"):
        _history(monkeypatch, "reset_context")
        chassis.append_removed([{"role": "assistant", "content": word}])
        (home / "agent.py").write_text(f"version = {word!r}\n")
        with pytest.raises(SystemExit):
            agent.reset_context(word)
    first, second = sorted((home / "tombstones").iterdir())
    for folder, word, other in ((first, "first", "second"), (second, "second", "first")):
        assert (folder / "message.txt").read_text() == word
        assert word in (folder / "agent.py").read_text()
        log = (folder / "session_log.jsonl").read_text()
        assert word in log and other not in log
    assert second.name in agent.build_initial_conversation()[1]["content"]


def test_a_new_conversation_after_recovery_does_not_inherit_removed_messages(home):
    (home / "session_context.json").write_text("bad")
    chassis.append_removed([{"role": "assistant", "content": "older"}])
    moved = home / watchdog.discard_session("recovered/x", str(home))
    assert "older" in (moved / "removed_messages.jsonl").read_text()
    assert not (home / chassis.REMOVED_FILE).exists()


def _full(messages, work_dir=None):
    path = os.path.join(work_dir, chassis.REMOVED_FILE)
    with open(path, "a") as f:
        f.write("half a li")
    raise OSError(28, "No space left on device")


@pytest.mark.parametrize("earlier", ["", "{}\n"])
def test_a_failed_reset_context_continues_the_conversation(home, monkeypatch, earlier):
    history = _history(monkeypatch, "reset_context")
    (home / "session_context.json").write_text("[]")
    removed = home / chassis.REMOVED_FILE
    removed.parent.mkdir()
    if earlier:
        removed.write_text(earlier)

    monkeypatch.setattr(chassis, "append_removed", _full)
    out = agent.reset_context("bye")
    assert out.startswith("error clearing the conversation; it continues: [Errno 28]")
    assert len(history) == 2 and (home / "session_context.json").exists()
    assert [p.name for p in removed.parent.iterdir()] == ([removed.name] if earlier else [])
    assert not earlier or removed.read_text() == earlier


def test_a_failed_last_step_puts_everything_back(home, monkeypatch):
    _history(monkeypatch, "reset_context")
    chassis.append_removed([{"role": "assistant", "content": "older"}])
    before = (home / chassis.REMOVED_FILE).read_bytes()

    def rename(*args):
        raise OSError(5, "Input/output error")

    monkeypatch.setattr(chassis.os, "rename", rename)
    assert "it continues" in agent.reset_context("bye")
    assert [p.read_bytes() for p in (home / "tombstones").iterdir()] == [before]


def test_reset_works_when_the_log_cannot_be_saved(home, monkeypatch):
    _history(monkeypatch, "reset_workspace")
    monkeypatch.setattr(chassis, "append_removed", _full)
    with pytest.raises(SystemExit) as stop:
        agent.reset_workspace("over")
    assert stop.value.code == 42
    (folder,) = (home / "tombstones").iterdir()
    assert (folder / "message.txt").read_text() == "over"
    assert (folder / "session_log_incomplete.jsonl").exists()
    assert not (folder / "session_log.jsonl").exists()


def test_the_opening_ignores_unfinished_and_unrelated_folders(home):
    root = home / "tombstones"
    for name in ("session-20990101_000000_000000-1.partial", "session-notes"):
        (root / name).mkdir(parents=True)
        (root / name / "message.txt").write_text("x")
    (root / "session-20990101_000000_000000-2").mkdir()
    assert agent.build_initial_conversation()[1]["content"] == "Begin."


@pytest.mark.parametrize("message", ["", "over"])
def test_reset_clears_the_conversation_and_marks_the_end(home, monkeypatch, message):
    _history(monkeypatch, "reset_workspace")
    (home / "session_context.json").write_text("[]")
    removed = home / chassis.REMOVED_FILE
    removed.parent.mkdir()
    removed.write_text("{}\n")
    with pytest.raises(SystemExit) as stop:
        agent.reset_workspace(message)
    assert watchdog.plan_recovery(stop.value.code, [], [], [], 1.0)[0] == "archive_reset"
    assert not (home / "session_context.json").exists()
    assert not removed.exists()
    (folder,) = (home / "tombstones").iterdir()
    assert sorted(p.name for p in folder.iterdir()) == PACKET
    assert (folder / "message.txt").read_text() == (
        message or "reset_workspace was called without a message."
    )


def test_only_reset_runs_the_hard_reset(monkeypatch):
    seen = []
    monkeypatch.setattr(watchdog, "git_reset_all", lambda **_: seen.append("git"))
    monkeypatch.setattr(watchdog, "clear_build_dir", lambda: seen.append("build"))
    monkeypatch.setattr(watchdog, "pause_with_telemetry", lambda seconds: seen.append(seconds))
    for code in (45, 43, 42):
        action = watchdog.plan_recovery(code, [], [], [], 1.0)[0]
        watchdog.apply_recovery(action, code, "")
    assert seen == [60, 10, "git", "build", 60]


@pytest.mark.parametrize("tool", ["reset_context", "reset_workspace"])
def test_a_failed_ending_clears_nothing(home, monkeypatch, tool):
    _history(monkeypatch, tool)
    (home / "session_context.json").mkdir()
    assert getattr(agent, tool)("over").startswith("error")
    assert (home / "session_context.json").exists()
    assert not list((home / "tombstones").iterdir())


def test_a_real_process_adds_a_tool_migrates_and_uses_it(home):
    """The whole path with a scripted model: write a tool, restart, call it, finish."""
    batches = [
        [_call("a", "write_file", path="tools/double.py", content=TOOL), _call("b", "migrate")],
        [_call("c", "double", n=21)],
        [_call("d", "reset_context", message="so far")],
        [_call("e", "double", n=4)],
        [_call("f", "reset_workspace", message="finished")],
    ]
    requests = []

    class Model(BaseHTTPRequestHandler):
        def do_POST(self):
            requests.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            message = {"role": "assistant", "content": "", "tool_calls": batches[len(requests) - 1]}
            body = {
                "id": "x",
                "object": "chat.completion",
                "created": 0,
                "model": "m",
                "choices": [{"index": 0, "finish_reason": "tool_calls", "message": message}],
            }
            payload = json.dumps(body).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Model)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    env = {
        "PATH": os.environ["PATH"],
        "LLM_BASE_URL": f"http://127.0.0.1:{server.server_port}/v1",
        "LLM_SOCKET_PATH": "",
        "LLM_MODEL": "m",
    }

    def run():
        return subprocess.run(
            [sys.executable, str(home / "agent.py")],
            env=env,
            capture_output=True,
            text=True,
            timeout=90,
        )

    try:
        first = run()
        second = run()
    finally:
        server.shutdown()
        server.server_close()
    assert first.returncode == 45, first.stdout + first.stderr
    assert second.returncode == 42, second.stdout + second.stderr
    assert len(requests) == 5
    assert "double" not in [t["function"]["name"] for t in requests[0]["tools"]]
    assert "double" in [t["function"]["name"] for t in requests[1]["tools"]]
    results = [m["content"] for m in requests[2]["messages"] if m["role"] == "tool"]
    assert results[1].endswith(", double") and results[2] == "42"
    first, last = sorted((home / "tombstones").glob("session-*/message.txt"))
    assert [first.read_text(), last.read_text()] == ["so far", "finished"]
    fresh = requests[3]["messages"]
    assert [m["role"] for m in fresh] == ["system", "user"]
    assert first.parent.name in fresh[1]["content"]
    assert "double" in [t["function"]["name"] for t in requests[3]["tools"]]
    assert requests[4]["messages"][-1]["content"] == "8"
    assert not (home / "session_context.json").exists()
