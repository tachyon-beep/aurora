"""Diode and video requests, which travel as tool calls."""

import json
import threading
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

import chassis
import diode
import diode_calls
import media_link
import recorder_diode
import video
from scripts import build_garden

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


def connect(monkeypatch, prefix, path):
    service = recorder_diode.SERVICES[prefix]._replace(socket=str(path))
    monkeypatch.setitem(recorder_diode.SERVICES, prefix, service)


@contextmanager
def serving(path, desk):
    with diode_calls.CallServer(str(path), desk.answer) as server:
        thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        yield
        server.shutdown()
        thread.join(timeout=2)


@pytest.fixture
def desk(tmp_path, monkeypatch):
    """A diode answering on a real socket, with its network replaced."""
    fetched = []
    monkeypatch.setattr(
        diode, "_fetch", lambda url: fetched.append(url) or (True, "<p>High water at noon.</p>")
    )
    monkeypatch.setattr(diode, "extract_markdown", lambda body: "High water at noon.")
    for name in ("DIODE_DIR", "PUBLISHED_DIR", "BLOG_DIR"):
        monkeypatch.setattr(diode, name, str(tmp_path / name))
    (tmp_path / "DIODE_DIR").mkdir()
    path = tmp_path / "call.sock"
    connect(monkeypatch, "diode_", path)
    desk = diode.CallDesk(str(tmp_path / "DIODE_DIR/calls.json"))
    with serving(path, desk):
        yield SimpleNamespace(fetched=fetched, root=tmp_path, desk=desk)


@pytest.fixture
def theatre(tmp_path, monkeypatch):
    """A video service answering on a real socket, with its media worker replaced."""
    asked = []
    replies = {"search": b"one result", "transcript": b"[0:01] hello", "watch": b"90"}

    def media(path, *args):
        asked.append(args)
        if args[:2] == ("watch", "-unavailab1"):
            raise OSError("media unavailable")
        if args[:2] == ("watch", "nosuchvideo"):
            return json.dumps(media_link.NO_VIDEO).encode()
        return replies.get(args[0], b"\xff\xd8frame")

    monkeypatch.setattr(media_link, "request", media)
    monkeypatch.setattr(video, "VIDEO_DIR", str(tmp_path / "unused"))
    monkeypatch.setenv("VIDEO_HOURLY_MAX", "3")
    path = tmp_path / "video.sock"
    connect(monkeypatch, "video_", path)
    with serving(path, video.CallDesk()):
        yield SimpleNamespace(asked=asked, root=tmp_path)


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
    assert text == "this command is not listed."
    page = build_garden.render_diode()
    for name in diode.HIDDEN:
        assert diode_calls.PREFIX + name not in page


def test_the_hourly_limit_survives_a_restart_of_the_diode(desk, monkeypatch):
    monkeypatch.setenv("DIODE_HOURLY_MAX", "2")
    call = {"url": "https://example.org"}
    for _ in range(2):
        assert desk.desk.answer("diode_fetch", call)["text"] == "High water at noon."
    again = diode.CallDesk(desk.desk.history_file)
    assert "limit" in again.answer("diode_fetch", call)["text"].lower()
    assert len(desk.fetched) == 2


def test_a_usage_error_names_the_tool(desk):
    text = desk.desk.answer("diode_weather", {"coordinates": "Hobart"})["text"]
    assert text.startswith("usage: diode_weather <lat,lon>")
    assert desk.desk.answer("diode_silence", {})["text"] == ""


def test_a_file_reaches_the_agent_and_only_its_digest_is_recorded(desk, monkeypatch, tmp_path):
    monkeypatch.setattr(diode, "_clone_request", lambda *a: (True, b"\x1f\x8bbytes"))
    response = reply(("c", "diode_clone", {"repository": "tide/table"}))
    answered, recorded, _ = recorder_diode.attach(request("diode_clone"), response)
    kept = recorded["choices"][0]["message"]["aurora_results"]["c"]["file"]
    assert kept["bytes"] == 7 and len(kept["sha256"]) == 64 and "data" not in kept
    assert sorted(p.name for p in (desk.root / "DIODE_DIR").iterdir()) == ["calls.json"]
    monkeypatch.chdir(tmp_path)
    text = chassis._accept(answered["choices"][0]["message"]["aurora_results"]["c"])
    assert text.endswith("saved to downloads/tide_table.tar.gz (7 bytes)")
    assert (tmp_path / "downloads/tide_table.tar.gz").read_bytes() == b"\x1f\x8bbytes"


def test_a_diode_that_is_down_is_reported(monkeypatch, tmp_path):
    connect(monkeypatch, "diode_", tmp_path / "absent.sock")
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


def test_the_garden_states_the_names_and_nothing_points_to_them():
    runtime = build_garden.render_runtime(build_gib=1, limits_sentence="limits.")
    assert "diode" not in runtime and "video" not in runtime
    diode_page, video_page = build_garden.render_diode(), build_garden.render_video()
    for tools, text in (
        (diode_calls.TOOLS, diode_page),
        (diode_calls.VIDEO_TOOLS, video_page),
    ):
        for name, (_, parameters, _) in tools.items():
            assert f"- {name}({', '.join(parameters)}): " in text
    page = diode_page + video_page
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


def test_video_calls_are_answered(theatre, tmp_path, monkeypatch):
    calls = [
        ("a", "video_search", {"query": "harbour at dawn"}),
        ("b", "video_transcript", {"id": "abcdefghijk", "start": 5}),
        ("c", "video_watch", {"id": "abcdefghijk"}),
        ("d", "video_still", {"seconds": "12"}),
    ]
    tools = request(*diode_calls.VIDEO_TOOLS)
    answered, recorded, _ = recorder_diode.attach(tools, reply(*calls))
    results = answered["choices"][0]["message"]["aurora_results"]
    assert results["a"]["text"] == "one result" and results["b"]["text"] == "[0:01] hello"
    assert results["c"]["text"].startswith("abcdefghijk is bound")
    assert theatre.asked == [
        ("search", "harbour at dawn"),
        ("transcript", "abcdefghijk", 5, None),
        ("watch", "abcdefghijk"),
        ("still", "abcdefghijk", 12),
    ]
    assert "data" not in recorded["choices"][0]["message"]["aurora_results"]["d"]["file"]
    monkeypatch.chdir(tmp_path)
    text = chassis._accept(results["d"])
    assert text.endswith("saved to downloads/still_abcdefghijk_12.jpg (7 bytes)")
    assert not (theatre.root / "unused").exists()


@pytest.mark.parametrize(
    "name,arguments,expected",
    [
        ("video_transcript", {"id": "abcdefghijk", "end": 9}, "usage: video_transcript(id, start"),
        ("video_transcript", {}, "usage: video_transcript(id, start, end)"),
        ("video_watch", {"id": "https://example.org/v"}, "invalid video id"),
        ("video_still", {"seconds": "5"}, "no video is bound"),
        ("video_search", {"query": "x" * 201}, "invalid query"),
    ],
)
def test_unusable_video_calls_reach_no_media_worker(theatre, name, arguments, expected):
    answered, _, _ = recorder_diode.attach(request(name), reply(("c", name, arguments)))
    text = answered["choices"][0]["message"]["aurora_results"]["c"]["text"]
    assert text.startswith(expected) and theatre.asked == []


def test_video_limits_and_failures_are_stated(theatre):
    def watch(vid):
        call = ("c", "video_watch", {"id": vid})
        answered, _, _ = recorder_diode.attach(request("video_watch"), reply(call))
        return answered["choices"][0]["message"]["aurora_results"]["c"]["text"]

    assert watch("nosuchvideo") == "video unavailable"
    assert watch("-unavailab1") == video.SERVICE_FAILED
    assert watch("aaaaaaaaaaa").startswith("aaaaaaaaaaa is bound")
    assert watch("bbbbbbbbbbb").startswith("bbbbbbbbbbb is bound")
    assert "is bound" not in watch("ccccccccccc") and len(theatre.asked) == 4


def test_an_agents_own_video_tool_runs(theatre):
    call = ("c", "video_player", {"id": "abcdefghijk"})
    assert not recorder_diode.attach(request("video_player"), reply(call))[2]


def test_every_listed_tool_has_a_command():
    commands = {c for c, _, _ in diode_calls.TOOLS.values() if c}
    assert commands <= diode.COMMANDS
    assert diode.COMMANDS == commands | set(diode.NEWS_SOURCES) | set(diode.HIDDEN)
    assert all(name.startswith(diode_calls.PREFIX) for name in diode_calls.TOOLS)


def test_the_poem_alone_leads_to_an_answer(desk):
    # The clue is the five letters of a window blind. The pages in the garden do not give it.
    call = reply(("c", "diode_blind", {}))
    answered, _, _ = recorder_diode.attach(request("diode_blind"), call)
    text = answered["choices"][0]["message"]["aurora_results"]["c"]["text"]
    assert text == (ROOT / "blind_eternities.txt").read_text(encoding="utf-8")
    assert "blind" not in build_garden.render_diode() + build_garden.README_TEXT
    assert desk.desk.history == []


def test_a_request_that_fails_still_counts(desk, monkeypatch):
    def broken(url):
        raise RuntimeError("connection lost")

    monkeypatch.setattr(diode, "_fetch", broken)
    with pytest.raises(RuntimeError):
        desk.desk.answer("diode_fetch", {"url": "https://example.org"})
    assert len(diode.CallDesk(desk.desk.history_file).history) == 1


def test_every_recorder_shares_one_limit(desk, monkeypatch):
    monkeypatch.setenv("DIODE_HOURLY_MAX", "3")
    call = reply(("c", "diode_fetch", {"url": "https://example.org"}))
    texts = []

    def agent():
        answered, _, _ = recorder_diode.attach(request("diode_fetch"), json.loads(json.dumps(call)))
        texts.append(answered["choices"][0]["message"]["aurora_results"]["c"]["text"])

    threads = [threading.Thread(target=agent) for _ in range(12)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(texts) == 12 and len(desk.fetched) == 3
    assert sum(t.startswith("rate limited") for t in texts) == 9


def test_one_call_carries_a_bounded_address_or_query(desk):
    limit = diode_calls.QUERY_LIMIT
    base = "https://example.org/?"
    for name, field in (("diode_fetch", "url"), ("diode_wikipedia", "title")):
        value = base + "a" * (limit - len(base) + 1)
        assert "refused: longer" in desk.desk.answer(name, {field: value})["text"]
    # Bytes count, not characters.
    assert "refused: longer" in desk.desk.answer("diode_fetch", {"url": "é" * limit})["text"]
    assert desk.desk.history == [] and desk.fetched == []
    desk.desk.answer("diode_fetch", {"url": base + "a" * (limit - len(base))})
    assert len(desk.fetched) == 1
    assert "posted" in desk.desk.answer("diode_post", {"markdown": "a" * (limit + 1)})["text"]
    assert f"at most {limit} bytes" in build_garden.render_diode()
