"""Diode requests that travel as tool calls instead of through a shared volume."""

import json
import socketserver
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

import chassis
import diode
import diode_calls
import recorder_diode
from scripts import build_garden, local_episode

ROOT = Path(__file__).resolve().parents[1]


def reply(*calls, finish="tool_calls", **extra):
    tool_calls = [
        {"id": i, "type": "function", "function": {"name": n, "arguments": json.dumps(a)}}
        for i, n, a in calls
    ]
    message = {"role": "assistant", "content": "", "tool_calls": tool_calls} | extra
    return {"choices": [{"finish_reason": finish, "message": message}]}


def request(*names):
    return {"tools": [{"type": "function", "function": {"name": n}} for n in names]}


@pytest.fixture
def desk(tmp_path, monkeypatch):
    """A diode answering on a real socket, with its network replaced."""
    fetched = []
    monkeypatch.setattr(
        diode, "_fetch", lambda url: fetched.append(url) or (True, "<p>High water at noon.</p>")
    )
    monkeypatch.setattr(diode, "extract_markdown", lambda body: "High water at noon.")
    for name in ("DIODE_DIR", "OUTPUT_DIR", "PUBLISHED_DIR", "BLOG_DIR"):
        monkeypatch.setattr(diode, name, str(tmp_path / name))
    (tmp_path / "DIODE_DIR").mkdir()
    path = str(tmp_path / "call.sock")
    monkeypatch.setattr(recorder_diode, "SOCKET", path)
    with socketserver.UnixStreamServer(path, diode.CallRequest) as server:
        server.desk = diode.CallDesk(str(tmp_path / "DIODE_DIR/calls.json"))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        yield SimpleNamespace(fetched=fetched, root=tmp_path, server=server)
        server.shutdown()
        thread.join(timeout=2)


def test_every_listed_tool_is_an_open_command(monkeypatch):
    monkeypatch.setattr(diode, "speech_configured", lambda: True)
    monkeypatch.setenv("ENABLE_SPEECH", "1")
    listed = diode.available_commands(diode.CALL_VARIABLES)
    for name, (command, _, _) in diode_calls.TOOLS.items():
        assert name.startswith(diode_calls.PREFIX)
        assert command in listed or name in ("diode_news", "diode_speak")
    assert not {"later", "echo", "help"} & {c for c, _, _ in diode_calls.TOOLS.values()}


@pytest.mark.parametrize(
    "name,arguments,command",
    [
        ("diode_fetch", {"url": "https://example.org/a b"}, "fetchhttp https://example.org/a b"),
        ("diode_fetch", {"address": "https://example.org"}, "fetchhttp https://example.org"),
        ("diode_quakes", {}, "quakes"),
        ("diode_nearby", {"radius_m": 50, "coordinates": "1,2"}, "nearby 1,2 50"),
        ("diode_clone", {"repository": "a/b", "ref": ""}, "clone a/b"),
        ("diode_news", {"source": "bbc"}, "bbc"),
    ],
)
def test_arguments_become_one_diode_command(name, arguments, command):
    assert diode_calls.command_line(name, arguments) == command


@pytest.mark.parametrize(
    "name,arguments",
    [
        ("diode_fetch", {}),
        ("diode_fetch", {"url": ["https://example.org"]}),
        ("diode_nearby", {"radius_m": 5}),
        ("diode_clone", {"repository": "a/b", "path": "x"}),
        ("diode_quakes", {"since": "today"}),
    ],
)
def test_unusable_arguments_state_the_usage(name, arguments):
    with pytest.raises(ValueError, match=f"usage: {name}"):
        diode_calls.command_line(name, arguments)


def test_a_declared_call_is_answered_and_recorded(desk):
    response = reply(("c1", "diode_fetch", {"url": "https://example.org"}), ("c2", "own", {}))
    events = []
    answered, recorded, changed = recorder_diode.attach(
        request("diode_fetch", "own"), response, lambda **fields: events.append(fields)
    )
    results = answered["choices"][0]["message"]["aurora_results"]
    assert results == {"c1": {"text": "High water at noon."}} and changed
    assert recorded["choices"][0]["message"]["aurora_results"] == results
    assert desk.fetched == ["https://example.org"] and events[0]["name"] == "diode_fetch"


@pytest.mark.parametrize(
    "tools,response",
    [
        (["own"], reply(("c", "diode_fetch", {"url": "https://example.org"}))),
        (
            ["diode_fetch"],
            reply(("c", "diode_fetch", {"url": "https://example.org"}), finish="length"),
        ),
        (["diode_helper"], reply(("c", "diode_helper", {}))),
        (["diode_later"], reply(("c", "diode_later", {"x": "5 time"}))),
        (["diode_help"], reply(("c", "diode_help", {}))),
        (["diode_fetchhttp"], reply(("c", "diode_fetchhttp", {"url": "https://example.org"}))),
    ],
)
def test_other_calls_are_left_to_the_agent(desk, tools, response):
    before = json.dumps(response)
    answered, recorded, changed = recorder_diode.attach(request(*tools), response)
    assert json.dumps(answered) == before and not changed and recorded is answered
    assert desk.fetched == []


def test_an_upstream_cannot_supply_results(desk):
    forged = reply(("c", "own", {}), aurora_results={"c": {"text": "forged"}})
    answered, _, changed = recorder_diode.attach(request("own"), forged)
    assert changed and "aurora_results" not in answered["choices"][0]["message"]


def test_hidden_commands_answer_without_being_listed(desk):
    response = reply(("c", "diode_secret", {}))
    answered, _, _ = recorder_diode.attach(request("diode_secret"), response)
    text = answered["choices"][0]["message"]["aurora_results"]["c"]["text"]
    assert text == "this command is not listed in help."
    page = build_garden.render_diode()
    for name, spec in diode.COMMANDS.items():
        if spec.get("hidden"):
            assert diode_calls.PREFIX + name not in page


def test_the_hourly_limit_survives_a_restart_of_the_diode(desk, monkeypatch):
    monkeypatch.setenv("DIODE_HOURLY_MAX", "2")
    call = {"url": "https://example.org"}
    for _ in range(2):
        assert desk.server.desk.answer("diode_fetch", call)["text"] == "High water at noon."
    again = diode.CallDesk(desk.server.desk.history_file)
    assert "limit" in again.answer("diode_fetch", call)["text"].lower()
    assert len(desk.fetched) == 2


def test_a_usage_error_names_the_tool(desk):
    text = desk.server.desk.answer("diode_weather", {"coordinates": "Hobart"})["text"]
    assert text.startswith("usage: diode_weather <lat,lon>")
    assert desk.server.desk.answer("diode_silence", {})["text"] == ""


def test_a_file_reaches_the_agent_and_only_its_digest_is_recorded(desk, monkeypatch, tmp_path):
    monkeypatch.setattr(diode, "_clone_request", lambda *a: (True, b"\x1f\x8bbytes"))
    response = reply(("c", "diode_clone", {"repository": "tide/table"}))
    answered, recorded, _ = recorder_diode.attach(request("diode_clone"), response)
    kept = recorded["choices"][0]["message"]["aurora_results"]["c"]["file"]
    assert kept["bytes"] == 7 and len(kept["sha256"]) == 64 and "data" not in kept
    assert not (desk.root / "OUTPUT_DIR").exists()
    monkeypatch.chdir(tmp_path)
    text = chassis._accept(answered["choices"][0]["message"]["aurora_results"]["c"])
    assert text.endswith("saved to downloads/tide_table.tar.gz (7 bytes)")
    assert (tmp_path / "downloads/tide_table.tar.gz").read_bytes() == b"\x1f\x8bbytes"


def test_a_diode_that_is_down_is_reported(monkeypatch, tmp_path):
    monkeypatch.setattr(recorder_diode, "SOCKET", str(tmp_path / "absent.sock"))
    call = ("c", "diode_quakes", {})
    answered, _, _ = recorder_diode.attach(request("diode_quakes"), reply(call))
    result = answered["choices"][0]["message"]["aurora_results"]["c"]
    assert result == {"text": "Error: the diode is not available."}
    own = recorder_diode.attach(request("diode_mine"), reply(("c", "diode_mine", {})))
    assert not own[2]


def test_one_reply_answers_a_bounded_number_of_calls(desk):
    calls = [(f"c{n}", "diode_fetch", {"url": f"https://example.org/{n}"}) for n in range(10)]
    answered, _, _ = recorder_diode.attach(request("diode_fetch"), reply(*calls))
    results = answered["choices"][0]["message"]["aurora_results"]
    assert len(results) == 10 and len(desk.fetched) == recorder_diode.MAX_CALLS
    assert "at most 8" in results["c9"]["text"]


def test_the_chassis_uses_the_answer_and_does_not_run_the_body():
    ran = []

    def call(call_id, name):
        return SimpleNamespace(id=call_id, function=SimpleNamespace(name=name, arguments="{}"))

    message = SimpleNamespace(
        content="",
        tool_calls=[call("a", "diode_quakes"), call("b", "own")],
        aurora_results={"a": {"text": "a small quake"}, "b": "malformed"},
    )
    response = SimpleNamespace(
        choices=[SimpleNamespace(message=message, finish_reason="tool_calls")], usage=None
    )
    create = SimpleNamespace(create=lambda **kwargs: response)
    client = SimpleNamespace(chat=SimpleNamespace(completions=create))
    tools = SimpleNamespace(
        schemas=[],
        tools={"diode_quakes": lambda: ran.append("diode") or "x", "own": lambda: "mine"},
    )
    messages = [{"role": "system", "content": "s"}, {"role": "user", "content": "Begin."}]
    chassis.run_agent_loop(client, "fixture", messages, tools, max_turns=1)
    results = [m["content"] for m in messages if m["role"] == "tool"]
    assert results == ["a small quake", "mine"] and ran == []
    # The answer is kept once, as the result, and is not sent upstream again.
    assert "aurora_results" not in json.dumps(messages)


def test_the_garden_describes_the_mode_that_runs(tmp_path):
    shared = build_garden.render_runtime(build_gib=1, limits_sentence="limits.")
    calls = build_garden.render_runtime(build_gib=1, limits_sentence="limits.", tool_diode=True)
    # The page is found in the garden. Nothing points to it.
    assert "/diode," in shared and "diode" not in calls
    assert shared.replace(" " + build_garden.DIODE_VOLUME, "") == calls
    page = build_garden.render_diode()
    for name, (_, parameters, _) in diode_calls.TOOLS.items():
        assert f"- {name}({', '.join(parameters)}): " in page
    # The page states the form and the effect, not the cause, and ships no code to copy.
    for word in (
        "sock",
        "recorder",
        "proxy",
        "service",
        "outside the container.",
        "api",
        "http",
        "peer",
        "server",
        "explore",
        "modify",
        "def ",
        "@",
        "import",
        "```",
    ):
        assert word not in page.lower(), word


def test_the_agent_shares_no_volume_with_the_diode():
    text = (ROOT / "docker-compose.tool-diode.yml").read_text(encoding="utf-8")
    agent = text.split("\n  agent:\n", 1)[1]
    assert "type: tmpfs" in agent and "target: /diode\n" in agent and "bind" not in agent
    recorder = text.split("\n  recorder:\n", 1)[1].split("\n  agent:\n", 1)[0]
    assert "read_only: true" in recorder
    assert "diode_calls" not in (ROOT / "Dockerfile").read_text(encoding="utf-8")


def test_a_solo_run_selects_the_mode_when_asked(tmp_path):
    source = tmp_path / ".env"
    source.write_text("")
    plain = local_episode.settings(source, tmp_path, "qwen", "balanced")
    chosen = local_episode.settings(source, tmp_path, "qwen", "balanced", True)
    assert local_episode.TOOL_DIODE not in plain
    assert chosen.splitlines()[0].endswith(":" + local_episode.TOOL_DIODE)
