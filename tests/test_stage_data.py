import json
import os
import time

import diode
from stage import data


def _entry(model="m", content=None, tool_calls=None, error=None, reasoning=None):
    message = {}
    if content is not None:
        message["content"] = content
    if reasoning is not None:
        message["reasoning_content"] = reasoning
    if tool_calls is not None:
        message["tool_calls"] = [{"function": {"name": n, "arguments": a}} for n, a in tool_calls]
    response = {"choices": [{"message": message}]} if not error else {"error": error}
    return {"timestamp": "T", "request": {"model": model, "messages": []}, "response": response}


def _write_jsonl(path, entries):
    with open(path, "w", encoding="utf-8") as f:
        for e in entries:
            f.write(json.dumps(e) + "\n")


def test_load_tail_turns_missing_and_tail(tmp_path):
    assert data.load_tail_turns(str(tmp_path / "absent.jsonl")) == ([], 0)
    p = tmp_path / "t.jsonl"
    _write_jsonl(p, [_entry(content=f"c{i}") for i in range(5)])
    turns, total = data.load_tail_turns(str(p), max_turns=2)
    assert total == 5
    assert [t["index"] for t in turns] == [3, 4]
    assert turns[-1]["content"] == "c4"
    assert turns[-1]["model"] == "m"


def test_load_tail_turns_skips_malformed_and_reads_errors(tmp_path):
    p = tmp_path / "t.jsonl"
    with open(p, "w", encoding="utf-8") as f:
        f.write(json.dumps(_entry(content="ok")) + "\n")
        f.write("{ half-written\n")
        f.write(json.dumps(_entry(error={"message": "boom"})) + "\n")
    turns, total = data.load_tail_turns(str(p))
    assert total == 3
    assert turns[0]["content"] == "ok"
    assert turns[-1]["error"] == {"message": "boom"}


def test_incarnation_stats(tmp_path):
    stats = data.incarnation_stats(
        [{"index": 6, "model": "deepseek/x", "timestamp": "T6"}], 7, str(tmp_path)
    )
    assert stats == {
        "incarnation": 1,
        "model": "deepseek/x",
        "transcript_turns": 7,
        "turns_this_life": 1,
        "turns_this_life_exact": False,
        "last_timestamp": "T6",
        "last_epoch": None,
        "started_epoch": None,
        "session_file_present": False,
        "lives_ended": 0,
        "ended_by_choice": 0,
        "error_count": 0,
        "self_calls": 0,
    }
    tomb = tmp_path / "tombstones"
    tomb.mkdir()
    (tomb / "incarnation-1.txt").write_text("a\n", encoding="utf-8")
    (tomb / "incarnation-2.txt").write_text("b\n", encoding="utf-8")
    (tmp_path / "session_context.json").write_text("[]", encoding="utf-8")
    stats = data.incarnation_stats([], 0, str(tmp_path))
    assert stats["incarnation"] == 3
    assert stats["session_file_present"] is True
    assert stats["model"] is None
    assert stats["last_timestamp"] is None


def test_self_modification_events():
    turns = [
        {"index": 0, "tool_calls": [{"name": "read_file", "arguments": "{}"}]},
        {"index": 1, "tool_calls": [{"name": "write_file", "arguments": "A" * 200}]},
        {"index": 2, "tool_calls": [{"name": "reset_context", "arguments": '{"message": "end"}'}]},
    ]
    events = data.self_modification_events(turns)
    assert [e["name"] for e in events] == ["write_file", "reset_context"]
    assert len(events[0]["detail"]) == 120


def test_first_sentence():
    assert data.first_sentence("One. Two. Three.") == "One."
    assert data.first_sentence("no terminator " * 30).endswith("...")
    assert len(data.first_sentence("x" * 500)) <= 143


def test_lineage_prefers_tombstones(tmp_path):
    tomb = tmp_path / "tombstones"
    tomb.mkdir()
    (tomb / "incarnation-20260101_000000_000001-1.txt").write_text(
        "first life ended. more detail.\n", encoding="utf-8"
    )
    (tomb / "incarnation-20260102_000000_000001-1.txt").write_text(
        "second life ended. detail.\n", encoding="utf-8"
    )
    out = data.lineage(str(tmp_path), [], limit=3)
    assert len(out) == 2
    assert out[0]["summary"] == "second life ended. detail."
    assert out[0]["source"] == "tombstone"


def test_lineage_falls_back_to_reset_calls(tmp_path):
    turns = [
        {
            "index": 4,
            "tool_calls": [{"name": "reset", "arguments": '{"message": "went well. details."}'}],
        },
    ]
    out = data.lineage(str(tmp_path), turns)
    assert out == [
        {
            "source": "transcript",
            "label": "turn 4",
            "summary": "went well. details.",
            "ordinal": None,
            "kind": "declared",
            "turn": None,
            "ended_epoch": None,
            "sentence": "went well. details.",
            "sentence_chars": len("went well. details."),
            "lifespan_seconds": None,
            "turns_lived": None,
            "turns_partial": False,
        }
    ]


def test_diode_activity(tmp_path):
    out_dir = tmp_path / "output"
    out_dir.mkdir()
    (out_dir / "r1.txt").write_text("result", encoding="utf-8")
    (tmp_path / "console.json").write_text('{"commands": []}', encoding="utf-8")
    got = data.diode_activity(str(tmp_path))
    assert got["outputs"][0]["name"] == "r1.txt"
    assert got["console"] == '{"commands": []}'
    assert got["state"] == ""


def test_load_tail_turns_tolerates_null_request_response(tmp_path):
    p = tmp_path / "t.jsonl"
    _write_jsonl(
        p,
        [
            _entry(content="ok"),
            {"timestamp": "T", "request": None, "response": None},
        ],
    )
    turns, total = data.load_tail_turns(str(p))
    assert total == 2
    assert len(turns) == 2
    assert turns[0]["content"] == "ok"
    assert turns[1]["model"] is None
    assert turns[1]["content"] is None


def _stamped_entry(i):
    return {"timestamp": f"T{i}", "request": {"model": "m", "messages": []}, "response": {}}


def test_load_tail_turns_reads_only_the_tail_of_large_files(tmp_path, monkeypatch):
    monkeypatch.setattr(data, "TAIL_READ_BYTES", 1000)
    monkeypatch.setattr(data, "_line_count_state", {})
    path = tmp_path / "t.jsonl"
    _write_jsonl(path, [_stamped_entry(i) for i in range(50)])
    turns, total = data.load_tail_turns(str(path), max_turns=5)
    assert total == 50
    assert [t["timestamp"] for t in turns] == ["T45", "T46", "T47", "T48", "T49"]
    assert turns[0]["index"] == 45


def test_load_tail_turns_tracks_growth_and_truncation(tmp_path, monkeypatch):
    monkeypatch.setattr(data, "_line_count_state", {})
    path = tmp_path / "t.jsonl"
    _write_jsonl(path, [_stamped_entry(i) for i in range(10)])
    _, total = data.load_tail_turns(str(path))
    assert total == 10
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(_stamped_entry(10)) + "\n")
    _, total = data.load_tail_turns(str(path))
    assert total == 11
    _write_jsonl(path, [_stamped_entry(0)])
    _, total = data.load_tail_turns(str(path))
    assert total == 1


def test_load_tail_turns_memory_stays_bounded(tmp_path, monkeypatch):
    import tracemalloc

    monkeypatch.setattr(data, "TAIL_READ_BYTES", 1_000_000)
    monkeypatch.setattr(data, "_line_count_state", {})
    path = tmp_path / "t.jsonl"
    entry = _stamped_entry(0)
    entry["pad"] = "x" * 1000
    line = json.dumps(entry) + "\n"
    with open(path, "w", encoding="utf-8") as f:
        for _ in range(20_000):
            f.write(line)
    tracemalloc.start()
    turns, total = data.load_tail_turns(str(path))
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    assert total == 20_000
    assert turns
    assert peak < 8_000_000


def test_lineage_reads_only_the_head_of_tombstones(tmp_path, monkeypatch):
    monkeypatch.setattr(data, "TOMBSTONE_READ_BYTES", 64)
    work = tmp_path / "work"
    (work / "tombstones").mkdir(parents=True)
    (work / "tombstones" / "incarnation-1.txt").write_text(
        "Short note. " + "y" * 5000, encoding="utf-8"
    )
    items = data.lineage(str(work), [])
    assert items[0]["summary"] == "Short note. " + "y" * 52


def test_parse_epoch_tolerates_both_offsets_and_junk():
    assert data.parse_epoch("2026-08-14T04:14:20Z") == 1786680860.0
    assert data.parse_epoch("2026-08-14T04:14:20+00:00") == 1786680860.0
    assert data.parse_epoch("2026-08-14T04:14:20") == 1786680860.0
    assert data.parse_epoch("T6") is None
    assert data.parse_epoch(None) is None
    assert data.parse_epoch("") is None
    assert data.parse_epoch(1234) is None


def test_first_transcript_epoch_reads_only_the_head(tmp_path):
    path = tmp_path / "t.jsonl"
    assert data.first_transcript_epoch(str(path)) is None
    entries = [
        {"timestamp": "2026-08-14T04:11:02Z", "pad": "x" * 200},
        {"timestamp": "2026-08-14T09:00:00Z"},
    ]
    _write_jsonl(path, entries)
    assert data.first_transcript_epoch(str(path)) == data.parse_epoch("2026-08-14T04:11:02Z")
    assert data.first_transcript_epoch(str(path), read_bytes=8) is None


def test_first_transcript_epoch_reads_timestamp_from_an_oversized_first_record(tmp_path):
    path = tmp_path / "t.jsonl"
    entry = {
        "timestamp": "2026-08-14T04:11:02Z",
        "request": {"messages": [{"content": "x" * (data.HEAD_READ_BYTES * 2)}]},
    }
    _write_jsonl(path, [entry])

    assert path.stat().st_size > data.HEAD_READ_BYTES
    assert data.first_transcript_epoch(str(path)) == data.parse_epoch("2026-08-14T04:11:02Z")


def test_first_transcript_epoch_skips_unparseable_and_untimed_lines(tmp_path):
    path = tmp_path / "t.jsonl"
    with open(path, "w", encoding="utf-8") as f:
        f.write("not json\n")
        f.write(json.dumps({"request": {}}) + "\n")
        f.write(json.dumps({"timestamp": "2026-08-14T04:11:02Z"}) + "\n")
    assert data.first_transcript_epoch(str(path)) == data.parse_epoch("2026-08-14T04:11:02Z")


def _iso(seconds_ago):
    """An ISO-8601 UTC timestamp the given number of seconds in the past."""
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - seconds_ago))


def _tombstone(work, name, text, age_seconds=None):
    tomb = work / "tombstones"
    tomb.mkdir(parents=True, exist_ok=True)
    path = tomb / name
    path.write_text(text, encoding="utf-8")
    if age_seconds is not None:
        stamp = time.time() - age_seconds
        os.utime(path, (stamp, stamp))
    return path


def test_tombstone_deaths_uses_mtime_and_guards_absurd_epochs(tmp_path):
    work = tmp_path / "work"
    _tombstone(work, "incarnation-a.txt", "one.", age_seconds=600)
    _tombstone(work, "incarnation-b.txt", "two.", age_seconds=200)
    _tombstone(work, "incarnation-c.txt", "three.", age_seconds=90 * 86400)
    _tombstone(work, "incarnation-d.txt", "four.", age_seconds=-3600)
    deaths = data.tombstone_deaths(str(work))
    assert len(deaths) == 2
    assert deaths == sorted(deaths)


def test_tombstone_deaths_falls_back_to_the_filename_stamp(tmp_path):
    work = tmp_path / "work"
    stamp = time.strftime("%Y%m%d_%H%M%S", time.localtime(time.time() - 3600)) + "_000001"
    path = _tombstone(work, f"incarnation-{stamp}-42.txt", "note.", age_seconds=90 * 86400)
    assert path.exists()
    deaths = data.tombstone_deaths(str(work))
    assert len(deaths) == 1
    assert abs(deaths[0] - (time.time() - 3600)) < 5


def test_classify_life_distinguishes_first_boot_from_undatable_deaths():
    assert data.classify_life(100.0, [], 1) == 1
    assert data.classify_life(100.0, [], 4) is None
    assert data.classify_life(None, [50.0], 2) is None
    assert data.classify_life(100.0, [50.0, 80.0], 3) == 3
    assert data.classify_life(60.0, [50.0, 80.0], 3) == 2
    assert data.classify_life(10.0, [50.0, 80.0], 3) == 1
    assert data.classify_life(100.0, [50.0, 80.0], 2) == 2


def test_annotate_lives_adds_epoch_and_life():
    turns = [{"timestamp": "2026-08-14T04:11:02Z"}, {"timestamp": "bad"}]
    data.annotate_lives(turns, [data.parse_epoch("2026-08-14T04:00:00Z")], 2)
    assert turns[0]["life"] == 2
    assert turns[0]["epoch"] == data.parse_epoch("2026-08-14T04:11:02Z")
    assert turns[1]["epoch"] is None and turns[1]["life"] is None


def test_code_stats_counts_lines_and_memoises(tmp_path, monkeypatch):
    monkeypatch.setattr(data, "_code_stat_state", {})
    work = tmp_path / "work"
    work.mkdir()
    assert data.code_stats(str(work)) == {"available": False, "added": 0, "removed": 0}
    (work / "agent_stock.py").write_text("a\nb\nc\n", encoding="utf-8")
    (work / "agent.py").write_text("a\nB\nc\nd\n", encoding="utf-8")
    assert data.code_stats(str(work)) == {"available": True, "added": 2, "removed": 1}
    assert data.code_stats(str(work)) == {"available": True, "added": 2, "removed": 1}
    assert len(data._code_stat_state) == 1
    (work / "agent.py").write_text("a\nb\nc\n", encoding="utf-8")
    os.utime(work / "agent.py", (time.time() + 1, time.time() + 1))
    assert data.code_stats(str(work)) == {"available": True, "added": 0, "removed": 0}


def test_code_stats_reads_at_most_the_cap(tmp_path, monkeypatch):
    monkeypatch.setattr(data, "_code_stat_state", {})
    monkeypatch.setattr(data, "CODE_READ_BYTES", 10)
    work = tmp_path / "work"
    work.mkdir()
    (work / "agent_stock.py").write_text("x\n" * 5000, encoding="utf-8")
    (work / "agent.py").write_text("y\n" * 5000, encoding="utf-8")
    stats = data.code_stats(str(work))
    assert stats["available"] is True
    assert stats["added"] <= 5 and stats["removed"] <= 5


def test_self_modification_events_phrase_what_changed():
    turns = [
        {
            "index": 2,
            "life": 4,
            "tool_calls": [
                {
                    "name": "write_file",
                    "arguments": json.dumps(
                        {"start_line": 88, "end_line": 96, "content": "one\ntwo"}
                    ),
                }
            ],
        },
        {
            "index": 4,
            "life": 4,
            "tool_calls": [
                {"name": "migrate", "arguments": '{"reason": "read_file accepts a path"}'}
            ],
        },
        {"index": 11, "life": 4, "tool_calls": [{"name": "reset", "arguments": "{}"}]},
        {
            "index": 63,
            "life": 4,
            "tool_calls": [{"name": "done", "arguments": '{"message": "it matters. really."}'}],
        },
        {"index": 64, "life": 4, "tool_calls": [{"name": "write_file", "arguments": "not json"}]},
    ]
    events = data.self_modification_events(turns)
    assert [e["kind"] for e in events] == ["write", "migrate", "reset", "done", "write"]
    assert events[0]["headline"] == "REWROTE LINES 88-96"
    assert events[0]["summary"] == "9 lines out, 2 lines in"
    assert events[0]["quoted"] is False
    assert events[1]["headline"] == "RESTARTED INTO NEW SOURCE"
    assert events[1]["summary"] == "read_file accepts a path"
    assert events[1]["quoted"] is True
    assert events[2]["summary"] == "everything written this life is gone"
    assert events[3]["headline"] == "CLEARED ITS CONTEXT"
    assert events[3]["summary"] == "it matters."
    assert events[3]["quoted"] is True
    assert events[4]["headline"] == "REWROTE ITS OWN SOURCE"
    assert events[4]["summary"] == "not json"


def test_self_modification_events_tolerate_non_integer_line_numbers():
    turns = [
        {
            "index": 1,
            "tool_calls": [
                {"name": "write_file", "arguments": '{"start_line": "a", "end_line": 4}'}
            ],
        },
        {"index": 2, "tool_calls": [{"name": "write_file", "arguments": "[1, 2]"}]},
        {"index": 3, "tool_calls": [{"name": "migrate", "arguments": "{}"}]},
    ]
    events = data.self_modification_events(turns)
    assert [e["headline"] for e in events] == [
        "REWROTE ITS OWN SOURCE",
        "REWROTE ITS OWN SOURCE",
        "RESTARTED INTO NEW SOURCE",
    ]
    assert events[2]["quoted"] is False


def test_self_modification_events_filter_by_life_before_limiting():
    turns = [
        {"index": i, "life": 3, "tool_calls": [{"name": "write_file", "arguments": "{}"}]}
        for i in range(8)
    ]
    turns.append({"index": 9, "life": 4, "tool_calls": [{"name": "write_file", "arguments": "{}"}]})
    events = data.self_modification_events(turns, limit=6, life=4)
    assert [e["index"] for e in events] == [9]
    assert len(data.self_modification_events(turns, limit=6)) == 6


def test_self_modification_events_cap_every_string():
    turns = [
        {
            "index": 1,
            "tool_calls": [
                {"name": "done", "arguments": json.dumps({"message": "z" * 4000})},
                {"name": "write_file", "arguments": "A" * 4000},
            ],
        }
    ]
    for event in data.self_modification_events(turns):
        assert len(event["headline"]) <= 120
        assert len(event["detail"]) <= 120
        assert len(event["summary"]) <= 160


def test_lineage_records_kind_turn_and_time(tmp_path):
    work = tmp_path / "work"
    _tombstone(
        work,
        "incarnation-0009.txt",
        "Incarnation ended by done() at turn 141. It rewrote its clipping function.",
        age_seconds=3600,
    )
    _tombstone(
        work,
        "incarnation-0010.txt",
        "this incarnation was terminated by the harness.\nreason: upstream 400\n",
        age_seconds=1800,
    )
    _tombstone(work, "incarnation-0011.txt", "   ", age_seconds=60)
    items = data.lineage(str(work), [])
    assert [i["label"] for i in items] == [
        "incarnation-0011.txt",
        "incarnation-0010.txt",
        "incarnation-0009.txt",
    ]
    assert [i["ordinal"] for i in items] == [3, 2, 1]
    assert [i["kind"] for i in items] == ["unknown", "harness", "declared"]
    assert items[2]["turn"] == 141
    assert items[1]["turn"] is None
    assert abs(items[0]["ended_epoch"] - (time.time() - 60)) < 5
    note = "Incarnation ended by done() at turn 141. It rewrote its clipping function."
    assert items[2]["summary"] == note
    assert items[2]["sentence"] == note


def test_lineage_sentence_is_longer_than_summary_and_counts_the_whole_head(tmp_path):
    work = tmp_path / "work"
    body = "w" * 400 + ". tail."
    _tombstone(work, "incarnation-1.txt", body, age_seconds=60)
    item = data.lineage(str(work), [])[0]
    assert len(item["summary"]) <= 143
    assert len(item["sentence"]) <= 323
    assert len(item["sentence"]) > len(item["summary"])
    assert item["sentence_chars"] == len(body)


def test_lineage_limit_is_five_by_default(tmp_path):
    work = tmp_path / "work"
    for i in range(7):
        _tombstone(work, f"incarnation-{i}.txt", f"note {i}.", age_seconds=60 + i)
    items = data.lineage(str(work), [])
    assert len(items) == 5
    assert items[0]["ordinal"] == 7


def test_diode_activity_phrases_both_filename_formats(tmp_path):
    out_dir = tmp_path / "output"
    out_dir.mkdir()
    (out_dir / "20260814T041050Z-fetchlinks.txt").write_text("x", encoding="utf-8")
    (out_dir / "20260814_041231_004411_weather_51_5__0_1.txt").write_text("y", encoding="utf-8")
    got = data.diode_activity(str(tmp_path))
    by_slug = {o["slug"]: o for o in got["outputs"]}
    assert "fetchlinks" in by_slug
    assert by_slug["fetchlinks"]["verb"] == "followed a link"
    assert by_slug["fetchlinks"]["epoch"] == data.parse_epoch("2026-08-14T04:10:50Z")
    weather = [o for o in got["outputs"] if o["slug"].startswith("weather")][0]
    assert weather["verb"] == "read the weather"
    assert int(weather["epoch"]) == int(data.parse_epoch("2026-08-14T04:12:31Z"))
    assert all(len(o["slug"]) <= 24 and len(o["verb"]) <= 40 for o in got["outputs"])


def test_diode_activity_falls_back_to_mtime_and_default_verb(tmp_path):
    out_dir = tmp_path / "output"
    out_dir.mkdir()
    (out_dir / "handmade.txt").write_text("x", encoding="utf-8")
    got = data.diode_activity(str(tmp_path))
    entry = got["outputs"][0]
    assert entry["slug"] == "handmade"
    assert entry["verb"] == "ran handmade"
    assert abs(entry["epoch"] - time.time()) < 60
    assert entry["life"] is None


def test_diode_activity_counts_operations_past_the_display_limit(tmp_path):
    """`outputs` is sliced for display, so a count taken from it stops rising once
    the display is full. Every run of a command files exactly one result, so the
    count is taken over the whole listing the slice came from."""
    out_dir = tmp_path / "output"
    out_dir.mkdir()
    for i in range(12):
        (out_dir / f"20260814_0410{i:02d}_000000_weather_x.txt").write_text("x", encoding="utf-8")
    got = data.diode_activity(str(tmp_path), limit=4)
    assert len(got["outputs"]) == 4
    assert got["operations_total"] == 12


def test_diode_activity_counts_an_artifact_and_its_result_as_one_operation(tmp_path):
    """clone and commons file what they fetched beside the command's own result, so
    a file count counts one reach outside twice."""
    out_dir = tmp_path / "output"
    out_dir.mkdir()
    (out_dir / "20260814_041000_000000_clone_owner_repo.tar.gz").write_bytes(b"x")
    (out_dir / "20260814_041001_000000_clone_owner_repo.txt").write_text("x", encoding="utf-8")
    (out_dir / "20260814_041002_000000_commons_cat.jpg").write_bytes(b"x")
    (out_dir / "20260814_041003_000000_commons_cat.txt").write_text("x", encoding="utf-8")
    got = data.diode_activity(str(tmp_path))
    assert len(got["outputs"]) == 4
    assert got["operations_total"] == 2


def test_diode_activity_counts_this_life_over_the_whole_listing(tmp_path):
    out_dir = tmp_path / "output"
    out_dir.mkdir()
    for i in range(6):
        (out_dir / f"20260814_0350{i:02d}_000000_weather_x.txt").write_text("x", encoding="utf-8")
    for i in range(5):
        (out_dir / f"20260814_0410{i:02d}_000000_weather_x.txt").write_text("x", encoding="utf-8")
    deaths = [data.parse_epoch("2026-08-14T04:00:00Z")]
    got = data.diode_activity(str(tmp_path), limit=4, deaths=deaths, incarnation=2)
    assert got["operations_total"] == 11
    assert got["operations_life"] == 5


def test_diode_activity_counts_only_commands_that_reach_outside(tmp_path):
    """Every command files a result, including a local one and a name the diode does
    not have. The figure the page renders is a count of reaching outside the box, so
    a refused guess and a command that never left must not raise it."""
    out_dir = tmp_path / "output"
    out_dir.mkdir()
    for name in (
        "20260814_041000_000000_help.txt",
        "20260814_041001_000000_time.txt",
        "20260814_041002_000000_notacommand_xyz.txt",
        "20260814_041003_000000_weather_boston.txt",
        "20260814_041004_000000_publish_hello.txt",
    ):
        (out_dir / name).write_text("x", encoding="utf-8")
    got = data.diode_activity(str(tmp_path))
    assert got["operations_total"] == 2


def test_diode_activity_counts_a_fetch_from_every_news_source(tmp_path):
    """One news source is not a special case of the others: a life spent reading
    headlines from any of them has reached outside, and the page says so."""
    out_dir = tmp_path / "output"
    out_dir.mkdir()
    for index, source in enumerate(sorted(diode.NEWS_SOURCES)):
        (out_dir / f"20260814_0410{index:02d}_000000_{source}.txt").write_text(
            "headline — https://example.invalid", encoding="utf-8"
        )
    got = data.diode_activity(str(tmp_path))
    assert got["operations_total"] == len(diode.NEWS_SOURCES)


def test_diode_activity_reports_the_whole_count_when_no_output_can_be_placed(tmp_path):
    """Without a life to place them in, the this-life figure is the whole figure
    rather than a zero the page would render as "0 THIS LIFE"."""
    out_dir = tmp_path / "output"
    out_dir.mkdir()
    (out_dir / "weather.txt").write_text("x", encoding="utf-8")
    (out_dir / "quakes.txt").write_text("x", encoding="utf-8")
    got = data.diode_activity(str(tmp_path), deaths=[], incarnation=3)
    assert got["operations_total"] == 2
    assert got["operations_life"] == 2


def test_diode_activity_counts_without_stating_the_directory(tmp_path, monkeypatch):
    """The count runs over every name in the listing, so it reads epochs out of the
    names rather than stating a file per entry. The work the read does is set by the
    display slice, not by how large the output directory has grown."""
    out_dir = tmp_path / "output"
    out_dir.mkdir()
    calls = []
    real_stat = os.stat
    monkeypatch.setattr(os, "stat", lambda path, *a, **k: (calls.append(path), real_stat(path))[1])

    def _run(count):
        for i in range(count):
            name = f"20260814_04{i // 60:02d}{i % 60:02d}_000000_weather_x.txt"
            (out_dir / name).write_text("x", encoding="utf-8")
        del calls[:]
        got = data.diode_activity(str(tmp_path), limit=4, deaths=[], incarnation=1)
        return got["operations_total"], len(calls)

    small_total, small_stats = _run(12)
    large_total, large_stats = _run(40)
    assert (small_total, large_total) == (12, 40)
    assert small_stats == large_stats


def test_diode_activity_classifies_life_when_asked(tmp_path):
    out_dir = tmp_path / "output"
    out_dir.mkdir()
    (out_dir / "20260814T041050Z-weather.txt").write_text("x", encoding="utf-8")
    deaths = [data.parse_epoch("2026-08-14T04:00:00Z")]
    got = data.diode_activity(str(tmp_path), deaths=deaths, incarnation=2)
    assert got["outputs"][0]["life"] == 2


def test_diode_published_missing_directory(tmp_path):
    assert data.diode_published(str(tmp_path)) == ([], 0)


def test_diode_published_reads_newest_first_and_caps_text(tmp_path):
    pub = tmp_path / "published"
    pub.mkdir()
    (pub / "20260814_041231_004411.txt").write_text("q" * 900, encoding="utf-8")
    (pub / "20260814_041000_000001.txt").write_text("older", encoding="utf-8")
    (pub / "20260813_041000_000001.txt").write_text("oldest", encoding="utf-8")
    items, total = data.diode_published(str(tmp_path))
    assert total == 3
    assert len(items) == 2
    assert items[0]["name"] == "20260814_041231_004411.txt"
    assert len(items[0]["text"]) == 400
    assert items[0]["chars"] == 900
    assert int(items[0]["epoch"]) == int(data.parse_epoch("2026-08-14T04:12:31Z"))
    assert items[1]["text"] == "older"


def test_diode_published_reads_only_the_head_of_huge_files(tmp_path, monkeypatch):
    monkeypatch.setattr(data, "PUBLISHED_READ_BYTES", 32)
    pub = tmp_path / "published"
    pub.mkdir()
    (pub / "20260814_041231_004411.txt").write_text("p" * 100_000, encoding="utf-8")
    items, total = data.diode_published(str(tmp_path))
    assert total == 1
    assert len(items[0]["text"]) == 32
    assert items[0]["chars"] == 100_000


def test_diode_spoken_reads_the_sidecar_text_and_stamp(tmp_path):
    spoken = tmp_path / "spoken"
    spoken.mkdir()
    (spoken / "20260814_120000_000000.mp3").write_bytes(b"ID3audio")
    (spoken / "20260814_120000_000000.txt").write_text("hello there", encoding="utf-8")
    entries, total = data.diode_spoken(str(tmp_path))
    assert total == 1
    assert entries[0]["name"] == "20260814_120000_000000.mp3"
    assert entries[0]["text"] == "hello there"
    assert int(entries[0]["epoch"]) == int(data.parse_epoch("2026-08-14T12:00:00Z"))


def test_diode_spoken_is_newest_first_and_limited(tmp_path):
    spoken = tmp_path / "spoken"
    spoken.mkdir()
    for stamp in ("20260814_120000_000000", "20260814_130000_000000", "20260814_140000_000000"):
        (spoken / (stamp + ".mp3")).write_bytes(b"a")
        (spoken / (stamp + ".txt")).write_text(stamp, encoding="utf-8")
    entries, total = data.diode_spoken(str(tmp_path), limit=2)
    assert total == 3
    assert [e["name"] for e in entries] == [
        "20260814_140000_000000.mp3",
        "20260814_130000_000000.mp3",
    ]


def test_diode_spoken_missing_directory_is_empty(tmp_path):
    assert data.diode_spoken(str(tmp_path)) == ([], 0)


def test_diode_spoken_without_a_sidecar_reports_empty_text(tmp_path):
    spoken = tmp_path / "spoken"
    spoken.mkdir()
    (spoken / "20260814_120000_000000.mp3").write_bytes(b"a")
    entries, total = data.diode_spoken(str(tmp_path))
    assert total == 1
    assert entries[0]["text"] == ""


def test_diode_spoken_caps_the_text(tmp_path):
    spoken = tmp_path / "spoken"
    spoken.mkdir()
    (spoken / "20260814_120000_000000.mp3").write_bytes(b"a")
    (spoken / "20260814_120000_000000.txt").write_text("x" * 5000, encoding="utf-8")
    entries, _ = data.diode_spoken(str(tmp_path))
    assert len(entries[0]["text"]) == data.SPOKEN_TEXT_CAP


def test_incarnation_stats_counts_this_life_and_endings(tmp_path):
    work = tmp_path / "work"
    _tombstone(work, "incarnation-1.txt", "ended by choice.", age_seconds=3600)
    transcript = tmp_path / "t.jsonl"
    _write_jsonl(transcript, [{"timestamp": _iso(7200)}])
    deaths = data.tombstone_deaths(str(work))
    turns = [
        {"index": 0, "model": "m", "timestamp": _iso(120)},
        {"index": 1, "model": "m", "timestamp": _iso(60), "error": {"code": 400}},
    ]
    data.annotate_lives(turns, deaths, 2)
    entries = data.lineage(str(work), turns)
    stats = data.incarnation_stats(
        turns,
        2,
        str(work),
        display_turns=turns[-1:],
        lineage_entries=entries,
        deaths=deaths,
        transcript_path=str(transcript),
    )
    assert stats["incarnation"] == 2
    assert stats["lives_ended"] == 1
    assert stats["ended_by_choice"] == 1
    assert stats["error_count"] == 1
    assert stats["turns_this_life"] == 2
    assert stats["turns_this_life_exact"] is False
    assert stats["last_epoch"] == data.parse_epoch(_iso(60))
    assert stats["started_epoch"] == deaths[-1]


def test_incarnation_stats_marks_a_partial_window_exact(tmp_path):
    work = tmp_path / "work"
    _tombstone(work, "incarnation-1.txt", "gone.", age_seconds=3600)
    deaths = data.tombstone_deaths(str(work))
    turns = [{"timestamp": _iso(7200)}, {"timestamp": _iso(60)}]
    data.annotate_lives(turns, deaths, 2)
    stats = data.incarnation_stats(turns, 2, str(work), deaths=deaths)
    assert stats["turns_this_life"] == 1
    assert stats["turns_this_life_exact"] is True


def test_incarnation_stats_on_first_boot_counts_every_turn(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    turns = [{"timestamp": "2026-08-14T04:11:02Z"}, {"timestamp": "2026-08-14T04:12:02Z"}]
    data.annotate_lives(turns, [], 1)
    assert [t["life"] for t in turns] == [1, 1]
    stats = data.incarnation_stats(turns, 2, str(work), deaths=[])
    assert stats["turns_this_life"] == 2
    assert stats["incarnation"] == 1


def test_diode_activity_orders_mixed_filename_formats_by_time(tmp_path):
    out_dir = tmp_path / "output"
    out_dir.mkdir()
    (out_dir / "20260814T041050Z-weather.txt").write_text("x", encoding="utf-8")
    (out_dir / "20260814_050000_000001_entropy.txt").write_text("x", encoding="utf-8")
    (out_dir / "20260814T030000Z-wikipedia.md").write_text("x", encoding="utf-8")
    outputs = data.diode_activity(str(tmp_path))["outputs"]
    assert [o["slug"] for o in outputs] == ["entropy", "weather", "wikipedia"]


def test_classify_entry_kind_reads_the_request_shape():
    loop = {"model": "m", "messages": [{"role": "system"}, {"role": "user"}], "tools": [{"x": 1}]}
    assert data.classify_entry_kind(loop) == "loop"
    subcall = {"model": "m", "messages": [{"role": "user", "content": "hi"}]}
    assert data.classify_entry_kind(subcall) == "subcall"
    two = {"model": "m", "messages": [{"role": "system"}, {"role": "user"}]}
    assert data.classify_entry_kind(two) == "subcall"


def test_classify_entry_kind_defaults_to_loop():
    assert data.classify_entry_kind({}) == "loop"
    assert data.classify_entry_kind(None) == "loop"
    assert data.classify_entry_kind({"messages": []}) == "loop"
    assert data.classify_entry_kind({"messages": "not a list"}) == "loop"
    long_history = {"messages": [{"role": "user"} for _ in range(9)]}
    assert data.classify_entry_kind(long_history) == "loop"
    tooled = {"messages": [{"role": "user"}], "tools": [{"x": 1}]}
    assert data.classify_entry_kind(tooled) == "loop"


def test_load_tail_turns_tags_kind_and_subcall_prompt(tmp_path):
    p = tmp_path / "t.jsonl"
    loop = _entry(content="loop turn")
    loop["request"]["tools"] = [{"type": "function"}]
    loop["request"]["messages"] = [{"role": "system"}, {"role": "user"}]
    sub = _entry(content="PONG")
    sub["request"]["messages"] = [{"role": "user", "content": "Reply  with\nPONG"}]
    _write_jsonl(p, [loop, sub])
    turns, _ = data.load_tail_turns(str(p))
    assert [t["kind"] for t in turns] == ["loop", "subcall"]
    assert turns[1]["prompt"] == "Reply with PONG"
    assert turns[0]["prompt"] == ""


def test_load_tail_turns_treats_a_toolless_window_as_all_loop(tmp_path):
    """A window with no `tools` anywhere cannot contain a real sub-call: a sub-call

    only exists because a tool the agent built made the request, and a tooled
    agent sends `tools` on its own loop requests too. So a toolless window must
    be the agent's own turns, however few messages each entry carries.
    """
    p = tmp_path / "t.jsonl"
    one_message = _entry(content="short")
    one_message["request"]["messages"] = [{"role": "user", "content": "hi"}]
    two_message = _entry(content="also short")
    two_message["request"]["messages"] = [{"role": "system"}, {"role": "user"}]
    _write_jsonl(p, [one_message, two_message])
    turns, _ = data.load_tail_turns(str(p))
    assert [t["kind"] for t in turns] == ["loop", "loop"]
    assert "_has_tools" not in turns[0]
    assert "_has_tools" not in turns[1]


def test_load_tail_turns_keeps_subcalls_when_the_window_has_tools_elsewhere(tmp_path):
    """A mixed window (some entries carry tools) must not be swept into all-loop:

    the toolless-window fallback exists for a window where the agent has zero
    tools, not as a way to hide sub-calls whenever any one entry lacks tools.
    """
    p = tmp_path / "t.jsonl"
    tooled_loop = _entry(content="loop turn")
    tooled_loop["request"]["tools"] = [{"type": "function"}]
    tooled_loop["request"]["messages"] = [{"role": "system"}, {"role": "user"}]
    sub = _entry(content="PONG")
    sub["request"]["messages"] = [{"role": "user", "content": "reply"}]
    other_loop = _entry(content="second loop turn")
    other_loop["request"]["tools"] = [{"type": "function"}]
    other_loop["request"]["messages"] = [{"role": "system"}, {"role": "user"}]
    _write_jsonl(p, [tooled_loop, sub, other_loop])
    turns, _ = data.load_tail_turns(str(p))
    assert [t["kind"] for t in turns] == ["loop", "subcall", "loop"]


def test_subcall_prompt_is_capped_and_tolerates_junk():
    long_request = {"messages": [{"role": "user", "content": "x" * 500}]}
    assert len(data._subcall_prompt(long_request)) == data.SUBCALL_PROMPT_CHARS
    assert data._subcall_prompt({"messages": []}) == ""
    assert data._subcall_prompt({"messages": [{"role": "user", "content": None}]}) == ""
    assert data._subcall_prompt({"messages": ["not a dict"]}) == ""


def _turn(index, kind="loop", model="m", tool_calls=None, error=None, life=None, epoch=None):
    return {
        "index": index,
        "kind": kind,
        "model": model,
        "timestamp": f"T{index}",
        "epoch": epoch,
        "life": life,
        "tool_calls": [{"name": n, "arguments": a} for n, a in (tool_calls or [])],
        "error": error,
    }


def test_loop_turns_filters_subcalls():
    turns = [_turn(0), _turn(1, kind="subcall"), _turn(2)]
    assert [t["index"] for t in data.loop_turns(turns)] == [0, 2]


def test_incarnation_stats_never_double_counts_a_toolless_window(tmp_path):
    """After the toolless-window relabel, loop_turns and the self-call count must

    partition the same window: no entry can be both a loop turn and a self-call.
    """
    p = tmp_path / "t.jsonl"
    short = _entry(content="c")
    short["request"]["messages"] = [{"role": "user", "content": "hi"}]
    _write_jsonl(p, [short, short])
    turns, total = data.load_tail_turns(str(p))
    assert all(t["kind"] == "loop" for t in turns)
    stats = data.incarnation_stats(turns, total, str(tmp_path))
    assert stats["self_calls"] == 0
    assert stats["turns_this_life"] == len(data.loop_turns(turns)) == 2


def test_incarnation_stats_ignores_subcalls(tmp_path):
    turns = [
        _turn(0, model="deepseek/loop"),
        _turn(1, kind="subcall", model="other/sub", error={"message": "boom"}),
        _turn(2, model="deepseek/loop"),
        _turn(3, kind="subcall", model="other/sub"),
    ]
    stats = data.incarnation_stats(turns, 4, str(tmp_path))
    assert stats["model"] == "deepseek/loop"
    assert stats["turns_this_life"] == 2
    assert stats["error_count"] == 0
    assert stats["self_calls"] == 2
    assert stats["last_timestamp"] == "T2"


def test_self_modification_events_ignores_subcalls():
    turns = [
        _turn(0, kind="subcall", tool_calls=[("write_file", "{}")]),
        _turn(1, tool_calls=[("write_file", '{"start_line": 1, "end_line": 2, "content": "x"}')]),
    ]
    events = data.self_modification_events(turns)
    assert [e["index"] for e in events] == [1]


def test_lineage_transcript_fallback_ignores_subcalls(tmp_path):
    turns = [
        _turn(4, kind="subcall", tool_calls=[("reset", '{"message": "not a real ending."}')]),
        _turn(5, tool_calls=[("reset_workspace", '{"message": "the real ending."}')]),
    ]
    out = data.lineage(str(tmp_path), turns)
    assert len(out) == 1
    assert out[0]["summary"] == "the real ending."


def _listed_diode_commands():
    # The two older names appear in the files of runs from before 2026-12-22.
    return set(diode.COMMANDS) - set(diode.HIDDEN) | {"help", "later"}


def test_the_verb_map_is_exactly_the_diode_command_vocabulary():
    """`output_verb`'s `ran <name>` fallback is for names the stage does not know, so
    no command the agent can actually run may reach it, and no name that is not a
    command may sit in the map: the agent guesses command names, and a phrase for a
    command the diode no longer has would dress a refusal as a run. The stage cannot
    import the diode (separate images), so this is what holds the two copies
    together."""
    assert set(data.DIODE_VERBS) == _listed_diode_commands()


def test_every_diode_command_is_classified_as_reaching_out_or_staying_in():
    """An unclassified command would be counted by whichever default it fell into.
    A new diode command fails here until the stage says which side it is on."""
    listed = _listed_diode_commands()

    assert data.DIODE_LOCAL_COMMANDS == {"entropy", "help", "later", "time"}
    assert data.DIODE_LOCAL_COMMANDS <= listed
    assert listed - data.DIODE_LOCAL_COMMANDS == listed & data.DIODE_REACHING_COMMANDS


def test_every_news_source_counts_as_reaching_outside():
    """The whole news vocabulary is registered from one table, so the count must be
    taken over that table and not over a hand-kept subset of it."""
    assert set(diode.NEWS_SOURCES) <= data.DIODE_REACHING_COMMANDS


def test_a_hidden_command_is_neither_named_nor_counted():
    """Hidden commands emit text only and appear on no surface, so the stage must
    not count them as reach and must not carry their names at all."""
    hidden = set(diode.HIDDEN)
    source = (data.__file__ and open(data.__file__, encoding="utf-8").read()) or ""

    assert hidden
    assert not hidden & data.DIODE_REACHING_COMMANDS
    assert not hidden & set(data.DIODE_VERBS)
    for name in hidden:
        assert name not in source


def test_output_command_splits_the_slug():
    assert data.output_command("weather 33 8688 151") == "weather"
    assert data.output_command("abc") == "abc"
    assert data.output_command("") == ""


def test_a_spoken_output_row_has_its_own_phrase(tmp_path):
    """Every diode command the agent can run carries a phrase; `output_verb`'s
    `ran <name>` fallback is for names the stage does not know. `speak` writes an
    output file like every other command, so the row it produces must not fall back."""
    out_dir = tmp_path / "output"
    out_dir.mkdir()
    (out_dir / "20260814_120000_000000_speak_hello_there.txt").write_text(
        "recorded as 20260814_120000_000000.mp3", encoding="utf-8"
    )
    entry = data.diode_activity(str(tmp_path))["outputs"][0]
    assert entry["command"] == "speak"
    assert entry["verb"] == data.DIODE_VERBS["speak"]
    assert not entry["verb"].startswith("ran ")


def test_diode_activity_separates_command_from_argument(tmp_path):
    out_dir = tmp_path / "output"
    out_dir.mkdir()
    (out_dir / "20260813T192618Z_weather_33.8688_151.2093.txt").write_text(
        "result", encoding="utf-8"
    )
    got = data.diode_activity(str(tmp_path))
    entry = got["outputs"][0]
    assert entry["command"] == "weather"
    assert entry["argument"].startswith("33")
    assert entry["verb"] == data.output_verb(entry["slug"])


def test_diode_activity_argument_survives_a_slug_longer_than_the_cap(tmp_path):
    """`command`/`argument` come from the uncapped stem, so a long argument keeps

    every character even though `slug` itself is still capped at 24. The 24-char
    example from the design review (`weather_33.8688_151.2093`, 24 chars exactly)
    does not actually lose anything; this filename is deliberately one character
    longer per field so it exceeds the cap and would previously have dropped the
    trailing digits of the second coordinate.
    """
    out_dir = tmp_path / "output"
    out_dir.mkdir()
    (out_dir / "20260813T192618Z_weather_33.86881_151.209312.txt").write_text(
        "result", encoding="utf-8"
    )
    got = data.diode_activity(str(tmp_path))
    entry = got["outputs"][0]
    assert len(entry["slug"]) == 24
    assert entry["slug"] == "weather 33.86881 151.209"
    assert entry["command"] == "weather"
    assert entry["argument"] == "33.86881 151.209312"


def _write_events(tmp_path, events):
    path = tmp_path / "events.jsonl"
    lines = [json.dumps(e) for e in events]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return str(path)


def _event_stamp(epoch):
    import datetime

    moment = datetime.datetime.fromtimestamp(epoch, datetime.timezone.utc)
    return moment.strftime("%Y-%m-%dT%H:%M:%S") + "Z"


def test_stream_lanes_reports_core_alone_from_a_missing_file(tmp_path):
    lanes = data.stream_lanes(str(tmp_path / "absent.jsonl"), now=1000.0)
    assert lanes == [
        {
            "name": "core",
            "bound": False,
            "in_flight": 0,
            "in_flight_since": None,
            "last_epoch": None,
            "requests_hour": 0,
            "errors_hour": 0,
            "tokens_hour": 0,
        }
    ]


def test_an_open_without_a_close_is_in_flight(tmp_path):
    now = 1_000_000.0
    path = _write_events(
        tmp_path,
        [
            {"timestamp": _event_stamp(now - 5), "event": "bind", "stream": "core"},
            {"timestamp": _event_stamp(now - 3), "event": "open", "stream": "core", "id": "a"},
        ],
    )
    (core,) = data.stream_lanes(path, now=now)
    assert core["bound"] is True
    assert core["in_flight"] == 1
    assert core["in_flight_since"] == now - 3


def test_a_closed_request_counts_and_is_not_in_flight(tmp_path):
    now = 1_000_000.0
    path = _write_events(
        tmp_path,
        [
            {"timestamp": _event_stamp(now - 10), "event": "open", "stream": "core", "id": "a"},
            {
                "timestamp": _event_stamp(now - 8),
                "event": "close",
                "stream": "core",
                "id": "a",
                "status": 200,
                "usage": {"total_tokens": 8},
            },
        ],
    )
    (core,) = data.stream_lanes(path, now=now)
    assert core["in_flight"] == 0
    assert core["requests_hour"] == 1
    assert core["errors_hour"] == 0
    assert core["tokens_hour"] == 8


def test_an_ancient_open_ages_out_of_in_flight(tmp_path):
    now = 1_000_000.0
    path = _write_events(
        tmp_path,
        [{"timestamp": _event_stamp(now - 700), "event": "open", "stream": "core", "id": "a"}],
    )
    (core,) = data.stream_lanes(path, now=now)
    assert core["in_flight"] == 0


def test_hourly_counts_prune_to_the_window(tmp_path):
    now = 1_000_000.0
    path = _write_events(
        tmp_path,
        [
            {
                "timestamp": _event_stamp(now - 4000),
                "event": "close",
                "stream": "core",
                "id": "old",
                "status": 200,
                "usage": {"total_tokens": 100},
            },
            {
                "timestamp": _event_stamp(now - 100),
                "event": "close",
                "stream": "core",
                "id": "new",
                "status": 500,
            },
        ],
    )
    (core,) = data.stream_lanes(path, now=now)
    assert core["requests_hour"] == 1
    assert core["errors_hour"] == 1
    assert core["tokens_hour"] == 0


def test_lanes_order_core_first_then_names(tmp_path):
    now = 1_000_000.0
    path = _write_events(
        tmp_path,
        [
            {"timestamp": _event_stamp(now - 5), "event": "bind", "stream": "zeta"},
            {"timestamp": _event_stamp(now - 5), "event": "bind", "stream": "aux"},
        ],
    )
    lanes = data.stream_lanes(path, now=now)
    assert [lane["name"] for lane in lanes] == ["core", "aux", "zeta"]


def test_an_unbound_idle_lane_is_dropped(tmp_path):
    now = 1_000_000.0
    path = _write_events(
        tmp_path,
        [
            {"timestamp": _event_stamp(now - 5000), "event": "bind", "stream": "aux"},
            {
                "timestamp": _event_stamp(now - 4500),
                "event": "close",
                "stream": "aux",
                "id": "a",
                "status": 200,
            },
            {"timestamp": _event_stamp(now - 4000), "event": "unbind", "stream": "aux"},
        ],
    )
    lanes = data.stream_lanes(path, now=now)
    assert [lane["name"] for lane in lanes] == ["core"]


def test_stream_lanes_skips_malformed_lines(tmp_path):
    now = 1_000_000.0
    path = tmp_path / "events.jsonl"
    path.write_text(
        json.dumps({"timestamp": _event_stamp(now - 5), "event": "bind", "stream": "core"})
        + "\nnot json\n"
        + '{"timestamp": "'
        + _event_stamp(now - 1)
        + '", "event": "open", "stream": "core", "id"',
        encoding="utf-8",
    )
    (core,) = data.stream_lanes(str(path), now=now)
    assert core["bound"] is True
    assert core["in_flight"] == 0


def _busy_event_history(now, count=5000):
    stamp = _event_stamp(now - 60)
    return [
        {
            "timestamp": stamp,
            "event": "close",
            "stream": "core",
            "id": f"request-{i}",
            "status": 200,
            "usage": {"total_tokens": 1},
        }
        for i in range(count)
    ]


def test_stream_lanes_counts_the_full_requested_window_beyond_the_old_tail(tmp_path):
    now = 1_000_000.0
    path = _write_events(tmp_path, _busy_event_history(now))

    (core,) = data.stream_lanes(path, now=now)

    assert core["requests_hour"] == 5000
    assert core["tokens_hour"] == 5000


def test_stream_lanes_preserves_a_bind_older_than_the_old_tail(tmp_path):
    now = 1_000_000.0
    events = [
        {"timestamp": _event_stamp(now - 120), "event": "bind", "stream": "aux"},
        *_busy_event_history(now),
    ]
    path = _write_events(tmp_path, events)

    lanes = data.stream_lanes(path, now=now)

    aux = next(lane for lane in lanes if lane["name"] == "aux")
    assert aux["bound"] is True


def _count_event_lines(monkeypatch):
    original = data._event_lines
    count = {"lines": 0}

    def counted(*args, **kwargs):
        for text in original(*args, **kwargs):
            count["lines"] += 1
            yield text

    monkeypatch.setattr(data, "_event_lines", counted)
    return count


def test_stream_lanes_reuses_an_unchanged_event_file(tmp_path, monkeypatch):
    now = 1_000_000.0
    path = _write_events(tmp_path, _busy_event_history(now, count=3))
    count = _count_event_lines(monkeypatch)

    data.stream_lanes(path, now=now)
    data.stream_lanes(path, now=now + 1)

    assert count["lines"] == 3


def test_stream_lanes_refreshes_after_an_append(tmp_path):
    now = 1_000_000.0
    path = _write_events(
        tmp_path,
        [{"timestamp": _event_stamp(now - 10), "event": "bind", "stream": "aux"}],
    )
    data.stream_lanes(path, now=now)
    with open(path, "a", encoding="utf-8") as f:
        f.write(
            json.dumps(
                {
                    "timestamp": _event_stamp(now - 5),
                    "event": "close",
                    "stream": "aux",
                    "id": "done",
                    "status": 200,
                }
            )
            + "\n"
        )

    lanes = data.stream_lanes(path, now=now)

    aux = next(lane for lane in lanes if lane["name"] == "aux")
    assert aux["bound"] is True
    assert aux["requests_hour"] == 1


def test_stream_lanes_ages_cached_activity_without_rereading(tmp_path, monkeypatch):
    now = 1_000_000.0
    path = _write_events(
        tmp_path,
        [
            {
                "timestamp": _event_stamp(now - 590),
                "event": "open",
                "stream": "core",
                "id": "active",
            },
            {
                "timestamp": _event_stamp(now - 3590),
                "event": "close",
                "stream": "core",
                "id": "done",
                "status": 200,
            },
        ],
    )
    count = _count_event_lines(monkeypatch)

    (before,) = data.stream_lanes(path, now=now)
    (after,) = data.stream_lanes(path, now=now + 20)

    assert before["in_flight"] == 1
    assert before["requests_hour"] == 1
    assert after["in_flight"] == 0
    assert after["requests_hour"] == 0
    assert count["lines"] == 2


def test_stream_lanes_invalidates_cached_state_after_truncation(tmp_path):
    now = 1_000_000.0
    path = _write_events(
        tmp_path,
        [{"timestamp": _event_stamp(now - 10), "event": "bind", "stream": "aux"}],
    )
    assert [lane["name"] for lane in data.stream_lanes(path, now=now)] == ["core", "aux"]

    _write_events(tmp_path, _busy_event_history(now, count=1))
    lanes = data.stream_lanes(path, now=now)

    assert [lane["name"] for lane in lanes] == ["core"]
    assert lanes[0]["requests_hour"] == 1


def test_stream_lanes_invalidates_cached_state_after_replacement(tmp_path):
    now = 1_000_000.0
    path = _write_events(
        tmp_path,
        [{"timestamp": _event_stamp(now - 10), "event": "bind", "stream": "aux"}],
    )
    assert [lane["name"] for lane in data.stream_lanes(path, now=now)] == ["core", "aux"]
    replacement = tmp_path / "replacement.jsonl"
    replacement.write_text(
        json.dumps(_busy_event_history(now, count=1)[0]) + "\n", encoding="utf-8"
    )
    replacement.replace(path)

    lanes = data.stream_lanes(path, now=now)

    assert [lane["name"] for lane in lanes] == ["core"]
    assert lanes[0]["requests_hour"] == 1


def test_first_sentence_keeps_reading_past_a_very_short_opener():
    """Real tombstone shape: a four-word label, then the substance. Splitting on the
    first '. ' renders the label and discards 2,200 characters of the note."""
    note = (
        "inc10 complete. Substantive action: FIRST REAL USE of subagent streams "
        "— a parallel 3-lens critique of my own durable memory. VERIFIED this boot: "
        "baseline==HEAD, 17 tools, bootcheck 12/12."
    )
    out = data.first_sentence(note, cap=320, floor=data.MIN_SUMMARY_CHARS)
    assert out.startswith("inc10 complete. Substantive action:")
    assert len(out) >= data.MIN_SUMMARY_CHARS


def test_first_sentence_keeps_the_whole_text_when_no_boundary_reaches_the_floor():
    """A short label followed by one closing sentence offers no boundary at or past
    the floor: the terminal period carries no trailing space, so it is no boundary.
    Falling back to the last boundary below the floor returns the label the floor
    exists to read past; the cap, not a short boundary, is what bounds the text."""
    note = "inc10 complete. fixed the queue."
    assert data.first_sentence(note, cap=320, floor=data.MIN_SUMMARY_CHARS) == note


def test_first_sentence_default_behaviour_is_unchanged():
    """_phrase_event wants one short sentence; the floor is opt-in."""
    assert data.first_sentence("One. Two. Three.") == "One."
    assert data.first_sentence("One. Two. Three.", floor=0) == "One."
    assert data.first_sentence("a. b. c. d") == "a."


def test_first_sentence_still_honours_its_cap_with_a_floor():
    out = data.first_sentence("a. " * 400, cap=320, floor=data.MIN_SUMMARY_CHARS)
    assert len(out) <= 323


def test_lineage_derives_each_lifespan_from_the_ending_before_it(tmp_path):
    """An incarnation begins when the one before it ends, so consecutive endings
    give lifespan without the agent recording anything. _tombstone_epoch prefers a
    sane mtime over the filename stamp, so the fixture pins mtime explicitly."""
    now = 1786800000.0
    work = tmp_path / "work"
    tombs = work / "tombstones"
    tombs.mkdir(parents=True)
    pairs = (("20260815_000000_000000", now - 1200), ("20260815_001000_000000", now - 600))
    for i, (stamp, ended) in enumerate(pairs, start=1):
        path = tombs / f"incarnation-{stamp}-{i}.txt"
        path.write_text(f"inc{i} complete.", encoding="utf-8")
        os.utime(path, (ended, ended))
    out = data.lineage(str(work), [], now=now)
    assert len(out) == 2
    assert out[0]["lifespan_seconds"] == 600.0
    assert out[1]["lifespan_seconds"] is None


def test_lineage_lifespan_is_none_when_an_epoch_is_missing(tmp_path):
    work = tmp_path / "work"
    (work / "tombstones").mkdir(parents=True)
    (work / "tombstones" / "incarnation-1.txt").write_text("gone", encoding="utf-8")
    out = data.lineage(str(work), [], now=1786800000.0)
    assert out[0]["lifespan_seconds"] is None


def test_lineage_counts_turns_from_the_transcript_not_the_death_note(tmp_path):
    """These agents write "inc9 complete." — _ending_turn finds no turn in that, so
    a panel built on the note's own turn number would render nothing."""
    work = tmp_path / "work"
    tombs = work / "tombstones"
    tombs.mkdir(parents=True)
    (tombs / "incarnation-20260815_000000_000000-1.txt").write_text("inc1 complete.")
    turns = [{"kind": "loop", "life": 1}, {"kind": "loop", "life": 1}, {"kind": "loop", "life": 2}]
    out = data.lineage(str(work), turns, now=1786800000.0)
    assert out[0]["turns_lived"] == 2


def test_lineage_marks_a_window_capped_turn_count_partial(tmp_path):
    """_assemble_snapshot supplies only the transcript's last 40 records, so a life
    longer than the window leaves a count that is a lower bound, not a turn count.
    The oldest supplied turn already belonging to the life is the evidence the
    window truncated it: nothing older than that life is there to prove otherwise."""
    work = tmp_path / "work"
    tombs = work / "tombstones"
    tombs.mkdir(parents=True)
    (tombs / "incarnation-20260815_000000_000000-1.txt").write_text("inc1 complete.")
    turns = [{"kind": "loop", "life": 1} for _ in range(40)]
    out = data.lineage(str(work), turns, now=1786800000.0)
    assert out[0]["turns_lived"] == 40
    assert out[0]["turns_partial"] is True


def test_lineage_turn_count_is_exact_when_the_window_reaches_past_the_life(tmp_path):
    """A turn from an older life inside the window proves the window holds this
    life's first turn, so its count is the whole count and not a lower bound."""
    work = tmp_path / "work"
    tombs = work / "tombstones"
    tombs.mkdir(parents=True)
    (tombs / "incarnation-20260815_000000_000000-1.txt").write_text("inc1 complete.")
    (tombs / "incarnation-20260815_001000_000000-2.txt").write_text("inc2 complete.")
    turns = [{"kind": "loop", "life": 1}, {"kind": "loop", "life": 2}, {"kind": "loop", "life": 2}]
    out = data.lineage(str(work), turns, now=1786800000.0)
    assert [entry["ordinal"] for entry in out] == [2, 1]
    assert out[0]["turns_lived"] == 2
    assert out[0]["turns_partial"] is False
    assert out[1]["turns_partial"] is True


def test_lineage_never_marks_a_note_derived_turn_count_partial(tmp_path):
    """The note's own turn number is not read out of the window, so the window
    cannot have truncated it."""
    work = tmp_path / "work"
    (work / "tombstones").mkdir(parents=True)
    (work / "tombstones" / "incarnation-1.txt").write_text("ended by done() at turn 63.")
    out = data.lineage(str(work), [{"kind": "loop", "life": 2}], now=1786800000.0)
    assert out[0]["turns_lived"] == 63
    assert out[0]["turns_partial"] is False


def test_lineage_falls_back_to_a_turn_the_note_does_name(tmp_path):
    work = tmp_path / "work"
    (work / "tombstones").mkdir(parents=True)
    (work / "tombstones" / "incarnation-1.txt").write_text("ended by done() at turn 63.")
    out = data.lineage(str(work), [], now=1786800000.0)
    assert out[0]["turns_lived"] == 63


def _full_fold_of_copy(path, tmp_path):
    """A from-scratch fold of a copy, leaving the live path's cache entry alone."""
    import shutil

    copy = str(tmp_path / "copy.jsonl")
    shutil.copyfile(path, copy)
    try:
        return data._event_fold(copy)
    finally:
        data._event_fold_state.pop(copy, None)


def _stream_lanes_of_copy(path, tmp_path, now):
    import shutil

    copy = str(tmp_path / "lanes-copy.jsonl")
    shutil.copyfile(path, copy)
    try:
        return data.stream_lanes(copy, now=now)
    finally:
        data._event_fold_state.pop(copy, None)


def _incremental_events(now):
    stamp = _event_stamp
    return [
        {"timestamp": stamp(now - 100), "event": "bind", "stream": "aux"},
        {"timestamp": stamp(now - 90), "event": "open", "stream": "core", "id": "a"},
        {
            "timestamp": stamp(now - 80),
            "event": "close",
            "stream": "core",
            "id": "a",
            "status": 200,
            "usage": {"total_tokens": 40},
        },
        {"timestamp": stamp(now - 70), "event": "open", "stream": "aux", "id": "b"},
        {
            "timestamp": stamp(now - 85),
            "event": "close",
            "stream": "core",
            "id": "c",
            "status": 500,
            "usage": {"total_tokens": 7},
        },
        {"timestamp": stamp(now - 60), "event": "unbind", "stream": "aux"},
    ]


def test_event_fold_incremental_matches_full_fold_across_chunks(tmp_path):
    now = 1_000_000.0
    path = str(tmp_path / "events.jsonl")
    lines = [json.dumps(e) + "\n" for e in _incremental_events(now)]
    payload = "".join(lines).encode("utf-8")
    cuts = [0, len(lines[0]) + 5, len(lines[0]) + len(lines[1]), len(payload) - 3, len(payload)]
    open(path, "wb").close()
    for start, stop in zip(cuts, cuts[1:]):
        with open(path, "ab") as f:
            f.write(payload[start:stop])
        incremental = data._event_fold(path)
        assert incremental == _full_fold_of_copy(path, tmp_path)
    assert data.stream_lanes(path, now=now) == _stream_lanes_of_copy(path, tmp_path, now)
    assert data._event_fold(path)["closes"]["core"][0] == (now - 85, now - 80)


def test_event_fold_holds_back_a_partial_trailing_line(tmp_path):
    now = 1_000_000.0
    path = tmp_path / "events.jsonl"
    first = json.dumps({"timestamp": _event_stamp(now), "event": "bind", "stream": "aux"})
    path.write_text(first + "\n" + '{"timestamp": "x", "event": "bi', encoding="utf-8")
    fold = data._event_fold(str(path))
    assert set(fold["lanes"]) == {"aux"}
    assert data._event_fold_state[str(path)]["state"]["offset"] == len(first) + 1
    with open(path, "a", encoding="utf-8") as f:
        f.write('nd", "stream": "late"}\n')
    assert set(data._event_fold(str(path))["lanes"]) == {"aux", "late"}


def test_event_fold_survives_in_place_truncation_that_regrows_past_the_offset(tmp_path):
    now = 1_000_000.0
    path = str(tmp_path / "events.jsonl")
    events = _incremental_events(now)
    with open(path, "w", encoding="utf-8") as f:
        for e in events[:3]:
            f.write(json.dumps(e) + "\n")
    data._event_fold(path)
    inode = os.stat(path).st_ino
    offset = data._event_fold_state[path]["state"]["offset"]
    # Truncate in place and refill with different, larger content before the next fold.
    replacement = [dict(e, stream="other" + str(i % 2)) for i, e in enumerate(events * 3)]
    with open(path, "w", encoding="utf-8") as f:
        for e in replacement:
            f.write(json.dumps(e) + "\n")
    assert os.stat(path).st_ino == inode
    assert os.path.getsize(path) > offset

    incremental = data._event_fold(path)

    assert incremental == _full_fold_of_copy(path, tmp_path)
    assert set(incremental["lanes"]) == {"other0", "other1"}


def test_event_fold_does_not_reparse_the_unchanged_prefix(tmp_path, monkeypatch):
    now = 1_000_000.0
    path = str(tmp_path / "events.jsonl")
    events = _incremental_events(now)
    with open(path, "w", encoding="utf-8") as f:
        for e in events[:4]:
            f.write(json.dumps(e) + "\n")
    parsed = []
    real_loads = json.loads

    def counting_loads(text, *args, **kwargs):
        parsed.append(text)
        return real_loads(text, *args, **kwargs)

    monkeypatch.setattr(data.json, "loads", counting_loads)
    data._event_fold(path)
    assert len(parsed) == 4
    with open(path, "a", encoding="utf-8") as f:
        for e in events[4:]:
            f.write(json.dumps(e) + "\n")
    parsed.clear()

    data._event_fold(path)

    assert [real_loads(text)["event"] for text in parsed] == ["close", "unbind"]


def test_event_fold_tolerates_non_finite_token_counts_without_growing(tmp_path):
    now = 1_000_000.0
    path = tmp_path / "events.jsonl"
    stamp = _event_stamp(now - 10)
    path.write_text(
        '{"timestamp": "%s", "event": "close", "stream": "core", "id": "a", "status": 200,'
        ' "usage": {"total_tokens": 1e999}}\n'
        '{"timestamp": "%s", "event": "close", "stream": "core", "id": "b", "status": 200,'
        ' "usage": {"total_tokens": "abc"}}\n' % (stamp, stamp),
        encoding="utf-8",
    )
    sizes = []
    for _ in range(4):
        fold = data._event_fold(str(path))
        sizes.append(len(fold["closes"]["core"][0]))
    assert sizes == [2, 2, 2, 2]
    assert fold["closes"]["core"][2] == (0, 0, 0)
    assert fold == _full_fold_of_copy(str(path), tmp_path)


def test_event_fold_drops_cached_state_when_a_merge_raises(tmp_path, monkeypatch):
    path = tmp_path / "events.jsonl"
    path.write_text('{"event": "bind", "stream": "aux"}\n', encoding="utf-8")
    data._event_fold(str(path))
    with open(path, "a", encoding="utf-8") as f:
        f.write('{"event": "bind", "stream": "other"}\n')

    def boom(*args, **kwargs):
        raise RuntimeError("merge failed")

    monkeypatch.setattr(data, "_apply_event_lines", boom)
    try:
        data._event_fold(str(path))
    except RuntimeError:
        pass
    assert str(path) not in data._event_fold_state
    monkeypatch.undo()
    assert set(data._event_fold(str(path))["lanes"]) == {"aux", "other"}


def test_declared_streams_do_not_supply_core_model_or_activity(tmp_path):
    path = tmp_path / "turns.jsonl"
    core = _entry(content="core")
    aux = _entry(content="aux")
    aux["stream"] = "worker"
    aux["request"]["tools"] = [{"type": "function"}]
    _write_jsonl(path, [core, aux])
    turns, total = data.load_tail_turns(str(path))
    assert total == 2
    assert turns[0]["stream"] == "core"
    assert data.load_tail_turns(str(path), max_turns=0) == ([], 2)
    assert [(turn["index"], turn["content"]) for turn in turns] == [(0, "core")]
    assert data.load_tail_turns(str(path), max_turns=1) == (turns, 2)
    _write_jsonl(path, [aux])
    assert data.load_tail_turns(str(path)) == ([], 1)
