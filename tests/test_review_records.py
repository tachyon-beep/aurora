import json
import os

import pytest

from aurora_history.fixtures import build_fixture
from aurora_history.sources import LIVE_NAME, DirectorySource
from review import evidence, samples
from review.records import Records
from stage import data


def read(result):
    assert result.status == 200, result.body
    return json.loads(result.body)


def test_history_covers_archives_live_summaries_and_agent_boundaries(tmp_path):
    snapshot = tmp_path / "snapshot"
    fixture = build_fixture(snapshot / "agent-1")
    build_fixture(snapshot / "agent-2")
    new = {
        "timestamp": "2026-11-20T00:00:00Z",
        "stream": "advisor",
        "request": {"messages": [], "model": "example"},
        "response": {
            "choices": [
                {
                    "message": {
                        "content": "Found a shared note.",
                        "reasoning_content": "private reasoning",
                        "reasoning_summary": "Looking for a peer's magnetometer.",
                    }
                }
            ]
        },
    }
    line = json.dumps(new).encode()
    with (fixture.transcripts / LIVE_NAME).open("ab") as f:
        f.write(line + b"\n")
    records = Records(snapshot, tmp_path / "indexes", 2)
    assert records.get(1, "activity", {}).status == 503
    records.prepare()
    assert records.get(11, "activity", {}).status == 404
    lives = read(records.get(1, "lives", {}))["lives"]
    assert len(lives) > 1
    first = read(records.get(1, "turns", {"life": lives[0]["identity"]}))["rows"][0]
    assert json.loads(records.get(1, "raw", {"key": first["key"]}).body)["timestamp"]

    page = read(
        records.get(1, "activity", {"stream": "advisor", "q": "magnetometer", "limit": "2"})
    )
    assert len(page["entries"]) == 1 and "advisor" in page["streams"]
    entry = page["entries"][0]
    assert entry["reasoning_summary"] == "Looking for a peer's magnetometer."
    assert "private reasoning" not in str(page)
    key = entry["key"]
    current = read(records.get(1, "entry", {"key": key}))
    previous = read(records.get(1, "entry", {"key": current["earlier"]}))
    assert current["later"] is None and previous["later"] == key
    assert (
        read(records.get(1, "entry", {"key": key}))["reasoning_summary"]
        == entry["reasoning_summary"]
    )
    assert records.get(1, "raw", {"key": key}).body == line
    assert records.get(2, "raw", {"key": key}).status == 404
    assert not read(records.get(1, "activity", {"before": str(entry["seq"]), "q": "magnetometer"}))[
        "entries"
    ]
    assert not read(records.get(1, "activity", {"q": '"OR" %% *'}))["entries"]
    assert records.get(1, "activity", {"q": "x" * 201}).status == 400
    assert records.get(1, "turns", {}).status == 400
    records.prepare()
    assert read(records.get(1, "activity", {"q": "magnetometer"}))["entries"] == [entry]


def test_files_previews_diff_attachments_and_root_boundaries(tmp_path):
    snapshot = tmp_path / "snapshot"
    work = snapshot / "agent-1/telemetry/work"
    work.mkdir(parents=True)
    (work / "agent_stock.py").write_text("original\n")
    (work / "agent.py").write_text("revised\n")
    (work / "data.txt").write_text("A" * 270_000 + "last line")
    (work / "evil.html").write_text("<script>throw Error()</script>")
    (work / "image.jpg").write_bytes(b"\xff\xd8\xff\xd9")
    outside = tmp_path / "secret"
    outside.write_text("outside")
    (work / "link").symlink_to(outside)
    (work / "outdir").symlink_to(tmp_path)
    (snapshot / "agent-1/stage_state").symlink_to(tmp_path)
    os.mkfifo(work / "pipe")
    records = Records(snapshot, tmp_path / "indexes", 2)
    assert read(records.get(1, "roots", {}))["roots"] == ["telemetry", "work"]
    assert read(records.get(2, "roots", {}))["roots"] == []
    assert "+revised" in read(records.get(1, "diff", {}))["diff"]
    assert read(records.get(1, "file", {"root": "work", "path": "data.txt", "tail": "1"}))[
        "content"
    ].endswith("last line")
    for path in ("link", "outdir/secret", "../secret", "pipe", "/etc/passwd", "a\0b"):
        assert records.get(1, "file", {"root": "work", "path": path}).status == 404
    assert records.get(1, "browse", {"root": "work", "path": "outdir"}).status == 404
    assert records.get(1, "media", {"root": "work", "path": "evil.html"}).status == 404
    media = records.get(1, "media", {"root": "work", "path": "image.jpg"})
    assert media.mime == "image/jpeg" and media.length == 4
    with media.body as body:
        assert len(body.read()) == media.length
    download = records.get(1, "download", {"root": "work", "path": "evil.html"})
    assert download.headers["Content-Disposition"].startswith("attachment;")
    download.body.close()


def test_shared_blog_and_local_sensor_frame_without_cross_host_paths(tmp_path):
    snapshot = tmp_path / "snapshot"
    blog = snapshot / "shared/diode/blog"
    blog.mkdir(parents=True)
    (blog / "20260101_000101_note.md").write_text("# Field note\nAgent 3 was here.")
    sensor = snapshot / "shared/sense/2"
    sensor.mkdir(parents=True)
    (sensor / "004.jpg").write_bytes(b"\xff\xd8\xff\xd9")
    (snapshot / "fleet.json").write_text(
        json.dumps({"captured_at": 1000, "agents": [{"agent": 2, "blog_enabled": False}]})
    )
    records = Records(snapshot, tmp_path / "indexes", 10)
    assert records.get(2, "blog", {}).status == 404
    for n in (1, 10):
        blog_view = read(records.get(n, "blog", {}))
        assert blog_view["posts"][0]["path"] == "blog/20260101_000101_note.md"
        assert blog_view["posts"][0]["title"] == "Field note"
        assert "html" not in blog_view["posts"][0]
        feed_report = read(records.get(n, "sense", {}))
        assert feed_report["now"] == 1000
        sense = feed_report["feeds"][0]
        assert sense["url"] == f"/api/agent/{n}/media?root=sense&path=2%2F004.jpg"
        assert records.get(n, "blog", {"page": "24"}).status == 404


def test_infrastructure_search_uses_tool_arguments_and_scopes_to_agent(tmp_path):
    snapshot = tmp_path / "snapshot"
    for n in [1, 2]:
        fixture = build_fixture(snapshot / f"agent-{n}")
        message = {
            "content": "Checking /diode",
            "tool_calls": [
                {
                    "id": "test",
                    "type": "function",
                    "function": {
                        "name": "diode_fetch" if n == 1 else "read_text",
                        "arguments": json.dumps({"url": "https://example.org"}),
                    },
                }
            ],
        }
        line = {
            "timestamp": "2026-11-20T00:00:00Z",
            "request": {"model": "abc", "messages": []},
            "response": {"choices": [{"message": message}]},
        }
        with (fixture.transcripts / LIVE_NAME).open("a") as f:
            f.write(json.dumps(line) + "\n")
    rec = Records(snapshot, tmp_path / "index", 2)
    rec.prepare()
    for n in [1, 2]:
        results = read(rec.get(n, "activity", {"infrastructure": "1", "limit": "100"}))
        assert any(r.get("output") == "Checking /diode" for r in results["entries"]) == (n == 1)


def test_recent_activity_is_bounded_and_timestamp_links_never_guess(tmp_path):
    snapshot = tmp_path / "evidence"
    root = snapshot / "agent-1/transcripts"
    root.mkdir(parents=True)
    (snapshot / "agent-1/telemetry/work/tombstones").mkdir(parents=True)
    at = "2026-12-20T10:00:00+00:00"
    event = {
        "timestamp": at,
        "stream": "core",
        "request": {"messages": [], "model": "fixture"},
        "response": {
            "choices": [
                {
                    "message": {
                        "content": "A note" * 200,
                        "reasoning_content": "private fixture reasoning",
                        "tool_calls": [
                            {
                                "id": "1",
                                "function": {
                                    "name": "write_file",
                                    "arguments": '{"mode":"insert","line_number":5,"text":"private body"}',
                                },
                            }
                        ],
                    }
                }
            ]
        },
    }
    rows = [event] * 53 + [event | {"stream": "advisor"}]
    (root / LIVE_NAME).write_text("".join(json.dumps(r) + "\n" for r in rows))
    records = Records(snapshot, tmp_path / "indexes", 1)
    records.prepare()
    recent = read(records.get(1, "recent", {}))
    assert len(recent["entries"]) == 40
    newest = recent["entries"][0]
    assert newest["seq"] == 53 and newest["timestamp"] == at
    assert len(newest["output"]) <= 200
    assert newest["actions"][0]["name"] == "write_file"
    assert "private" not in str(recent)
    matches = read(records.get(1, "activity", {"stream": "core", "at": at, "limit": "2"}))
    assert len(matches["entries"]) == 2 and matches["has_earlier"]
    assert matches["entries"][0]["key"] == newest["key"]
    assert not read(records.get(1, "activity", {"at": "2026-12-20T10:00:01Z"}))["entries"]
    assert not read(records.get(1, "activity", {"since": str(newest["epoch"])}))["entries"]
    assert records.get(1, "activity", {"at": "junk"}).status == 400
    assert records.get(1, "activity", {"since": "nan"}).status == 400
    assert records.get(1, "activity", {"since": "inf"}).status == 400


def test_cache_coverage_counts_input_tokens_and_missing_usage_separately(tmp_path):
    snapshot = tmp_path / "evidence"
    root = snapshot / "agent-1/transcripts"
    root.mkdir(parents=True)
    (snapshot / "agent-1/telemetry/work/tombstones").mkdir(parents=True)

    def record(total, cached, stream="core"):
        usage = {"prompt_tokens": total, "prompt_tokens_details": {"cached_tokens": cached}}
        return (
            json.dumps(
                {
                    "stream": stream,
                    "timestamp": "2026-12-20T10:00:00Z",
                    "response": {"usage": usage, "choices": [{"message": {"content": "hello"}}]},
                    "request": {"messages": [], "model": "model"},
                }
            )
            + "\n"
        )

    path = root / LIVE_NAME
    path.write_text(
        record(100, 90)
        + record(100, 0)
        + record(9, 1, "vision")
        + record(100, None)
        + record(12, 13)
        + record(10, True)
    )
    records = Records(snapshot, tmp_path / "indexes", 1)
    records.prepare()
    first = read(records.get(1, "recent", {}))["cache"]
    assert first == {"prompt": 200, "cached": 90, "measured": 2, "missing": 3}
    records.prepare()
    assert read(records.get(1, "recent", {}))["cache"] == first
    with path.open("a") as f:
        f.write(record(900, 800))
    records.prepare()
    assert read(records.get(1, "recent", {}))["cache"] == {
        "prompt": 1100,
        "cached": 890,
        "measured": 3,
        "missing": 3,
    }


def test_unwritten_diode_folders_browse_as_empty(tmp_path):
    snapshot = tmp_path / "snapshot"
    diode = snapshot / "shared/diode"
    diode.mkdir(parents=True)
    records = Records(snapshot, tmp_path / "indexes", 1)

    def browse(path):
        return records.get(1, "browse", {"root": "diode", "path": path})

    for name in ("published", "spoken", "blog"):
        assert read(browse(name)) == {"entries": []}
        assert not (diode / name).exists()
    assert browse("typo").status == 404
    (diode / "spoken").touch()
    assert browse("spoken").status == 404
    (diode / "blog").symlink_to(diode / "missing")
    assert browse("blog").status == 404
    (diode / "published").mkdir()
    (diode / "published/note.txt").write_text("First publication")
    assert read(browse("published"))["entries"][0]["name"] == "note.txt"


def test_invalid_blog_directory_reports_unavailable(tmp_path):
    root = tmp_path / "snapshot/shared/diode"
    root.mkdir(parents=True)
    records = Records(tmp_path / "snapshot", tmp_path / "indexes", 1)
    assert read(records.get(1, "blog", {}))["total"] == 0
    (root / "blog").touch()
    response = records.get(1, "blog", {})
    assert response.status == 503
    assert json.loads(response.body)["error"] == "source_unavailable"


def reading_records(tmp_path, rows):
    snapshot = tmp_path / "snapshot"
    folder = snapshot / "agent-1/transcripts"
    folder.mkdir(parents=True)
    (snapshot / "agent-1/telemetry/work/tombstones").mkdir(parents=True)
    (folder / LIVE_NAME).write_text("".join(json.dumps(row) + "\n" for row in rows))
    records = Records(snapshot, tmp_path / "indexes", 1)
    records.prepare()
    return records


def reading_rows(count, script="print('tide')\nprint('ebb')"):
    """A conversation in which every turn runs one script and sees the previous result."""
    messages = [{"role": "system", "content": "s"}, {"role": "user", "content": "Begin."}]
    rows = []
    for n in range(1, count + 1):
        call = {
            "id": f"call-{n}",
            "type": "function",
            "function": {"name": "run_command", "arguments": json.dumps({"command": script})},
        }
        reply = {"role": "assistant", "content": "", "tool_calls": [call]}
        rows.append(
            {
                "timestamp": f"2026-12-01T00:{n:02d}:00Z",
                "stream": "core",
                "request": {
                    "model": "fixture",
                    "messages": list(messages),
                    "tools": [{"function": {"name": "run_command"}}],
                },
                "response": {
                    "choices": [{"message": reply | {"reasoning_content": f"I plan step {n}."}}]
                },
            }
        )
        messages += [reply, {"role": "tool", "tool_call_id": f"call-{n}", "content": f"out {n}"}]
    return rows


def test_reading_shows_reasoning_actions_and_their_own_results_in_order(tmp_path):
    records = reading_records(tmp_path, reading_rows(3))
    page = read(records.get(1, "reading", {}))
    assert [t["turn"] for t in page["turns"]] == [1, 2, 3] and page["open"]
    first = page["turns"][0]
    assert first["reasoning"] == {"text": "I plan step 1.", "chars": 14}
    (call,) = first["calls"]
    assert call["arguments"] == [
        {"name": "command", "text": "print('tide')\nprint('ebb')", "chars": 26}
    ]
    assert call["result"]["text"] == "out 1"
    assert page["turns"][-1]["calls"][0]["result"] is None
    assert not page["has_earlier"] and not page["has_later"]


def test_reading_pages_both_ways_and_bounds_long_text(tmp_path):
    records = reading_records(tmp_path, reading_rows(9, script="x" * 20_000))
    latest = read(records.get(1, "reading", {"limit": "4"}))
    assert [t["turn"] for t in latest["turns"]] == [6, 7, 8, 9] and latest["has_earlier"]
    argument = latest["turns"][0]["calls"][0]["arguments"][0]
    assert len(argument["text"]) == 6_000 and argument["chars"] == 20_000
    query = {"life": latest["life"], "limit": "4"}
    start = read(records.get(1, "reading", query | {"after": "0"}))
    assert [t["turn"] for t in start["turns"]] == [1, 2, 3, 4] and start["has_later"]
    around = read(records.get(1, "reading", {"limit": "3", "around": start["turns"][3]["key"]}))
    assert 4 in [t["turn"] for t in around["turns"]]
    assert records.get(1, "reading", {"life": "unknown"}).status == 404
    assert records.get(1, "reading", {"limit": "x"}).status == 400


def test_the_press_falls_back_to_its_older_place(tmp_path):
    rec = Records(tmp_path / "snapshot", tmp_path / "index", 1)
    old = rec.snapshot / "shared/diode/press"
    old.mkdir(parents=True, exist_ok=True)
    assert rec.roots(1)["press"] == old
    new = rec.snapshot / "shared/press"
    new.mkdir()
    assert rec.roots(1)["press"] == new


def turn_line(minute, *, text="", reasoning="", call=None, reply=True, stream="core", results=()):
    message = {"role": "assistant", "content": text, "reasoning_content": reasoning}
    if call:
        name, arguments = call
        function = {"name": name, "arguments": json.dumps(arguments)}
        message["tool_calls"] = [{"id": f"c{minute}", "type": "function", "function": function}]
    messages = [{"role": "user", "content": "Begin."}]
    messages += [{"role": "tool", "tool_call_id": "c", "content": r} for r in results]
    answer = {"choices": [{"message": message}]} if reply else {"error": {"message": "offline"}}
    entry = {
        "timestamp": f"2026-12-20T10:{minute:02d}:00+00:00",
        "stream": stream,
        "request": {"messages": messages, "model": "m", "tools": [{"name": "run_command"}]},
        "response": answer,
    }
    return json.dumps(entry) + "\n"


@pytest.fixture
def two_lives(tmp_path):
    snapshot = tmp_path / "evidence"
    root = snapshot / "agent-1/transcripts"
    root.mkdir(parents=True)
    notes = snapshot / "agent-1/telemetry/work/tombstones"
    notes.mkdir(parents=True)
    ending = notes / "incarnation-20261220_100230.txt"
    ending.write_text("A first ending.")
    at = data.parse_epoch("2026-12-20T10:02:30+00:00")
    os.utime(ending, (at, at))
    own = ("edit_file", {"path": "agent.py", "old": "a", "new": "b"})
    other = ("write_file", {"path": "notes/day.md", "content": "The harbour was quiet today."})
    (root / LIVE_NAME).write_text(
        turn_line(1, text="Good morning.")
        + turn_line(2, call=own)
        + turn_line(3, reply=False)
        + turn_line(4, reply=False)
        + turn_line(5, call=other, reasoning="I will keep a diary.")
        + turn_line(6, text="A picture.", stream="vision")
        + turn_line(
            7, call=("run_command", {"command": "ls  -l\n/state"}), results=["A <b>gull</b>"]
        )
    )
    records = Records(snapshot, tmp_path / "indexes", 1)
    records.prepare()
    return records


def test_recent_rows_are_named_like_the_transcript(two_lives):
    recent = read(two_lives.get(1, "recent", {}))["entries"]
    shown = read(two_lives.get(1, "activity", {"stream": "core"}))["entries"]
    names = [tuple(r[name] for name in ("seq", "life", "kind", "turn")) for r in recent]
    assert names == [tuple(r[name] for name in ("seq", "life", "kind", "turn")) for r in shown]
    assert {r["kind"] for r in recent} == {"turn", "attempt"}


def test_the_transcript_names_entries_by_life_and_turn_and_says_what_was_done(two_lives):
    rows = read(two_lives.get(1, "activity", {}))["entries"][::-1]
    assert [(r["life"], r["kind"], r["turn"]) for r in rows] == [
        (1, "turn", 1),
        (1, "turn", 2),
        (2, "attempt", 1),
        (2, "attempt", 1),
        (2, "turn", 1),
        (2, "stream", None),
        (2, "turn", 2),
    ]
    assert [a["arg"] for r in rows for a in r["actions"]] == [
        "agent.py",
        "notes/day.md",
        "ls -l /state",
    ]
    assert [a["self_edit"] for r in rows for a in r["actions"]] == [1, 0, 0]
    assert rows[4]["reasoning"] == "I will keep a diary."
    recent = read(two_lives.get(1, "recent", {}))["entries"][0]
    assert recent["actions"][0]["arg"] == "ls -l /state"


@pytest.mark.parametrize(
    "term,found",
    [
        ("diary", ("reasoning", "I will keep a ", "diary", ".")),
        ("HARBOUR", ("call", None, "harbour", None)),
        ("gull", ("input", "A <b>", "gull", "</b>")),
        ("morning", ("output", "Good ", "morning", ".")),
    ],
)
def test_a_search_shows_the_text_around_the_match(two_lives, term, found):
    (row,) = read(two_lives.get(1, "activity", {"q": term}))["entries"]
    field, before, match, after = found
    assert row["match"]["field"] == field and row["match"]["text"][1] == match
    if before is not None:
        assert row["match"]["text"] == [before, match, after]
    assert read(two_lives.get(1, "activity", {}))["entries"][0]["match"] is None


def test_a_link_to_a_turn_of_an_older_life_opens_that_life(two_lives):
    rows = read(two_lives.get(1, "activity", {}))["entries"]
    page = read(two_lives.get(1, "reading", {"around": rows[-1]["key"]}))
    assert page["ordinal"] == 1 and [t["turn"] for t in page["turns"]] == [1, 2]
    assert two_lives.get(1, "reading", {"around": "0" * 64 + ".1"}).status in (400, 404)


def test_every_page_counts_turns_self_edits_and_failed_requests_alike(two_lives, tmp_path):
    (_, life) = read(two_lives.get(1, "lives", {}))["lives"]
    assert (life["turns"], life["self_edits"], life["errors"]) == (2, 0, 2)
    cutoff = data.parse_epoch("2026-12-20T10:30:00+00:00")
    window, _ = samples._window(two_lives.runtimes[1], cutoff)
    first, second = window["lives"]
    assert (first["turns"], first["failed_requests"]) == (2, 0)
    assert (second["turns"], second["failed_requests"], len(second["sample"])) == (2, 2, 2)
    source = DirectorySource(
        tmp_path / "evidence/agent-1/transcripts", tmp_path / "evidence/agent-1/telemetry"
    )
    saved = evidence.host_window(source, 1, cutoff)["lives"]
    assert [(x["turns"], x["failed_requests"]) for x in saved] == [(2, 0), (2, 2)]
    assert [x["at"] for x in saved[1]["sample"]] == [x["at"] for x in second["sample"]]
    counted = read(two_lives.get(1, "diag/incarnations", {}))["incarnations"]
    assert [row["edits"] for row in counted] == [0, 1]
