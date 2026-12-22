import json
import time


from stage import projection


def _turn_entry(index, error=None, reasoning=None, tool_calls=None, timestamp="T"):
    message = {"content": f"c{index}"}
    if reasoning is not None:
        message["reasoning_content"] = reasoning
    if tool_calls is not None:
        message["tool_calls"] = [{"function": {"name": n, "arguments": a}} for n, a in tool_calls]
    response = {"error": error} if error is not None else {"choices": [{"message": message}]}
    return {"timestamp": timestamp, "request": {"model": "m"}, "response": response}


def _project(root, publish=True, counts=None):
    """The projection of the recorder, mirror and diode directories under root."""
    transcripts = root / "transcripts"
    return projection.project_snapshot(
        time.time(),
        work=str(root / "telemetry" / "work"),
        transcript=str(transcripts / "agent_life_transcript.jsonl"),
        events=str(transcripts / "events.jsonl"),
        diode_dir=str(root / "diode"),
        publish=publish,
        edit=None,
        life_counts=lambda _stats: counts,
    )


def _snapshot(tmp_path, monkeypatch, entries, tombstones=(), diode=()):
    telemetry = tmp_path / "telemetry"
    (telemetry / "work" / "tombstones").mkdir(parents=True)
    for name, text in tombstones:
        (telemetry / "work" / "tombstones" / name).write_text(text, encoding="utf-8")
    transcripts = tmp_path / "transcripts"
    transcripts.mkdir()
    with open(transcripts / "agent_life_transcript.jsonl", "w", encoding="utf-8") as f:
        for entry in entries:
            f.write(json.dumps(entry) + "\n")
    diode_dir = tmp_path / "diode"
    diode_dir.mkdir()
    for relative, text in diode:
        target = diode_dir / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    return _project(tmp_path)


def test_stream_snapshot_carries_the_full_key_set(tmp_path, monkeypatch):
    snap = _snapshot(tmp_path, monkeypatch, [_turn_entry(0)])
    assert set(snap) == {
        "now",
        "stats",
        "code",
        "turns",
        "events",
        "lanes",
        "lanes_omitted",
        "pulse",
        "records",
        "diode",
        "lineage",
        "commentary",
    }
    assert set(snap["stats"]) == {
        "incarnation",
        "model",
        "transcript_turns",
        "turns_this_life",
        "turns_this_life_exact",
        "last_timestamp",
        "last_epoch",
        "started_epoch",
        "session_file_present",
        "lives_ended",
        "ended_by_choice",
        "error_count",
        "self_calls",
        "self_edits_this_life",
        "errors_this_life",
    }
    assert set(snap["diode"]) == {
        "outputs",
        "operations_total",
        "operations_life",
        "published",
        "published_total",
        "spoken",
        "spoken_total",
    }
    assert isinstance(snap["now"], float)
    assert snap["code"] == {"available": False, "added": 0, "removed": 0, "latest_edit": None}


def test_snapshot_carries_a_commentary_block(tmp_path, monkeypatch):
    snap = _snapshot(tmp_path, monkeypatch, [_turn_entry(0)])
    assert set(snap["commentary"]) == {"play", "colour"}
    assert set(snap["commentary"]["play"]) == {"tag", "phrase", "epoch"}
    assert set(snap["commentary"]["colour"]) == {"text", "generated", "beat", "evidence"}
    assert snap["commentary"]["colour"]["text"].strip()


def test_beat_detection_reads_the_full_tail_not_the_display_slice(tmp_path, monkeypatch):
    """Handing detect_beat the 6-turn display slice would hide most of the evidence."""
    seen = {}
    real = projection.commentary.detect_beat

    def spy(turns, stats, diode, published, now, spoken=None):
        seen["count"] = len(turns)
        return real(turns, stats, diode, published, now, spoken=spoken)

    monkeypatch.setattr(projection.commentary, "detect_beat", spy)
    entries = [_turn_entry(i) for i in range(projection.DISPLAY_TURNS * 3)]
    _snapshot(tmp_path, monkeypatch, entries)
    assert seen["count"] == len(entries)
    assert seen["count"] > projection.DISPLAY_TURNS


def test_stream_snapshot_publishes_only_the_newest_display_turns(tmp_path, monkeypatch):
    snap = _snapshot(tmp_path, monkeypatch, [_turn_entry(i) for i in range(12)])
    assert len(snap["turns"]) == projection.DISPLAY_TURNS
    assert [t["index"] for t in snap["turns"]] == list(range(12 - projection.DISPLAY_TURNS, 12))
    assert snap["stats"]["transcript_turns"] == 12


def test_stream_snapshot_error_field_is_capped_for_both_shapes(tmp_path, monkeypatch):
    entries = [
        _turn_entry(0, error={"message": "z" * 5000, "code": 400}),
        _turn_entry(1, error="a bare string failure " * 100),
        _turn_entry(2, error={"message": "x", "code": {"nested": "y" * 5000}}),
        _turn_entry(3, error={"message": "x", "code": "rate_limit_exceeded_" + "q" * 500}),
    ]
    snap = _snapshot(tmp_path, monkeypatch, entries)
    first, second, third, fourth = snap["turns"]
    assert third["error"]["code"] is None
    assert len(fourth["error"]["code"]) == 40
    assert len(first["error"]["message"]) == 600
    assert first["error"]["code"] == 400
    assert len(second["error"]["message"]) == 600
    assert second["error"]["code"] is None
    assert snap["stats"]["error_count"] == 4


def test_stream_snapshot_marks_edits_and_endings(tmp_path, monkeypatch):
    entries = [
        _turn_entry(0, tool_calls=[("validate", "{}")]),
        _turn_entry(1, tool_calls=[("write_file", '{"start_line": 1, "end_line": 2}')]),
        _turn_entry(2, tool_calls=[("reset", '{"message": "enough. really."}')]),
    ]
    snap = _snapshot(tmp_path, monkeypatch, entries)
    assert [t["is_edit"] for t in snap["turns"]] == [False, True, False]
    assert [t["is_end"] for t in snap["turns"]] == [False, False, True]
    assert snap["events"][0]["headline"] == "REWROTE LINES 1-2"
    assert snap["events"][1]["summary"] == "enough."
    assert snap["events"][1]["quoted"] is True


def test_stream_snapshot_reports_diff_statistics_but_no_source(tmp_path, monkeypatch):
    telemetry = tmp_path / "telemetry"
    (telemetry / "work").mkdir(parents=True)
    (telemetry / "work" / "agent_stock.py").write_text("a\nb\n", encoding="utf-8")
    (telemetry / "work" / "agent.py").write_text("a\nSECRETLINE\nb\n", encoding="utf-8")
    transcripts = tmp_path / "transcripts"
    transcripts.mkdir()
    (transcripts / "agent_life_transcript.jsonl").write_text(
        json.dumps(_turn_entry(0)) + "\n", encoding="utf-8"
    )
    snap = _project(tmp_path)
    assert snap["code"] == {"available": True, "added": 1, "removed": 0, "latest_edit": None}
    assert "SECRETLINE" not in json.dumps(snap)
    assert "SECRETLINE" not in json.dumps(snap)


def test_stream_snapshot_carries_published_transmissions(tmp_path, monkeypatch):
    diode = [
        ("output/20260814T041050Z-fetchlinks.txt", "links"),
        ("output/20260814T040012Z-wikipedia.md", "summary"),
        ("published/20260814_041231_004411.txt", "p" * 900),
        ("published/20260814_041000_000001.txt", "older"),
        ("published/20260813_041000_000001.txt", "oldest"),
    ]
    snap = _snapshot(tmp_path, monkeypatch, [_turn_entry(0)], diode=diode)
    assert snap["diode"]["published_total"] == 3
    assert len(snap["diode"]["published"]) == 2
    assert len(snap["diode"]["published"][0]["text"]) == 400
    assert snap["diode"]["published"][0]["chars"] == 900
    assert snap["diode"]["outputs"][0]["verb"] == "followed a link"
    assert "name" in snap["diode"]["outputs"][0]
    epochs = [o["epoch"] for o in snap["diode"]["outputs"]]
    assert epochs == sorted(epochs, reverse=True)


def test_stream_snapshot_carries_operation_counts_past_the_display_slice(tmp_path, monkeypatch):
    """`outputs` is sliced to DISPLAY_OUTPUTS rows, so a page counting the rows it
    was sent stops counting at four. publish files a result in output/ like every
    other command, so published_total is already inside the operation count and
    adding it would count one reach outside twice."""
    diode = [(f"output/20260814_0410{i:02d}_000000_weather_x.txt", "x") for i in range(9)]
    diode.append(("output/20260814_041100_000000_publish_hello.txt", "published"))
    diode.append(("published/20260814_041100_000001.txt", "hello"))
    snap = _snapshot(tmp_path, monkeypatch, [_turn_entry(0)], diode=diode)
    assert len(snap["diode"]["outputs"]) == projection.DISPLAY_OUTPUTS
    assert snap["diode"]["operations_total"] == 10
    assert snap["diode"]["operations_life"] == 10
    assert snap["diode"]["published_total"] == 1


def test_stream_snapshot_carries_spoken_utterances(tmp_path, monkeypatch):
    diode = [
        ("spoken/20260814_120000_000000.mp3", "ID3audio"),
        ("spoken/20260814_120000_000000.txt", "hello there"),
        ("spoken/20260814_110000_000000.mp3", "ID3audio"),
        ("spoken/20260814_110000_000000.txt", "older"),
        ("spoken/20260814_100000_000000.mp3", "ID3audio"),
        ("spoken/20260814_100000_000000.txt", "oldest"),
    ]
    snap = _snapshot(tmp_path, monkeypatch, [_turn_entry(0)], diode=diode)
    assert snap["diode"]["spoken_total"] == 3
    assert len(snap["diode"]["spoken"]) == 2
    assert snap["diode"]["spoken"][0]["name"] == "20260814_120000_000000.mp3"
    assert snap["diode"]["spoken"][0]["text"] == "hello there"


def test_stream_snapshot_limits_diode_outputs_to_four(tmp_path, monkeypatch):
    diode = [(f"output/2026081{i}T041050Z-weather.txt", "x") for i in range(9)]
    snap = _snapshot(tmp_path, monkeypatch, [_turn_entry(0)], diode=diode)
    assert len(snap["diode"]["outputs"]) == 4
    assert snap["diode"]["published"] == []
    assert snap["diode"]["published_total"] == 0


def test_stream_snapshot_never_raises_on_missing_directories(tmp_path, monkeypatch):
    snap = _project(tmp_path)
    assert set(snap) == {
        "now",
        "stats",
        "code",
        "turns",
        "events",
        "lanes",
        "lanes_omitted",
        "pulse",
        "records",
        "diode",
        "lineage",
        "commentary",
    }
    assert snap["turns"] == []
    assert snap["stats"]["incarnation"] == 1
    assert snap["lineage"] == []


def test_stream_snapshot_stays_small_with_the_longest_legal_payload(tmp_path, monkeypatch):
    entries = [
        _turn_entry(
            i,
            reasoning="r" * 12_000,
            tool_calls=[("write_file", "z" * 5_000) for _ in range(5)],
        )
        for i in range(10)
    ]
    snap = _snapshot(tmp_path, monkeypatch, entries)
    body = json.dumps(snap)
    assert len(snap["turns"]) == projection.DISPLAY_TURNS
    assert all(t["reasoning_chars"] == 12_000 for t in snap["turns"])
    assert all(len(t["reasoning"]) == 8_000 for t in snap["turns"])
    assert len(body) < 22_000 * projection.DISPLAY_TURNS


def test_stream_snapshot_first_boot_does_not_look_like_a_dead_life(tmp_path, monkeypatch):
    entries = [
        _turn_entry(0, timestamp="2026-08-14T04:11:02Z"),
        _turn_entry(1, timestamp="2026-08-14T04:12:02Z"),
    ]
    snap = _snapshot(tmp_path, monkeypatch, entries)
    assert snap["stats"]["incarnation"] == 1
    assert snap["stats"]["lives_ended"] == 0
    assert [t["life"] for t in snap["turns"]] == [1, 1]
    assert snap["stats"]["turns_this_life"] == 2
    assert snap["lineage"] == []


def test_stream_snapshot_turns_are_ascending_and_carry_no_model(tmp_path, monkeypatch):
    snap = _snapshot(tmp_path, monkeypatch, [_turn_entry(i) for i in range(3)])
    indexes = [t["index"] for t in snap["turns"]]
    assert indexes == sorted(indexes)
    assert set(snap["turns"][0]) == {
        "index",
        "kind",
        "prompt",
        "timestamp",
        "epoch",
        "life",
        "reasoning",
        "reasoning_chars",
        "reasoning_truncated",
        "content",
        "content_chars",
        "content_truncated",
        "tool_calls",
        "error",
        "is_edit",
        "is_end",
    }


def test_select_display_counts_loop_turns_only():
    turns = [
        {"index": 0, "kind": "loop"},
        {"index": 1, "kind": "subcall"},
        {"index": 2, "kind": "loop"},
        {"index": 3, "kind": "subcall"},
        {"index": 4, "kind": "subcall"},
        {"index": 5, "kind": "loop"},
    ]
    got = projection.select_display(turns, count=2)
    assert [t["index"] for t in got] == [2, 3, 4, 5]
    got = projection.select_display(turns, count=1)
    assert [t["index"] for t in got] == [5]


def test_select_display_drops_orphan_leading_subcalls():
    turns = [{"index": 0, "kind": "subcall"}, {"index": 1, "kind": "loop"}]
    assert [t["index"] for t in projection.select_display(turns, count=5)] == [1]


def test_select_display_caps_subcalls_per_parent_to_the_newest_three():
    turns = [{"index": 0, "kind": "loop"}]
    turns += [{"index": i, "kind": "subcall"} for i in range(1, 6)]
    got = projection.select_display(turns, count=5)
    assert [t["index"] for t in got] == [0, 3, 4, 5]


def test_select_display_caps_subcalls_in_every_run_independently():
    turns = [
        {"index": 0, "kind": "loop"},
        {"index": 1, "kind": "subcall"},
        {"index": 2, "kind": "subcall"},
        {"index": 3, "kind": "subcall"},
        {"index": 4, "kind": "subcall"},
        {"index": 5, "kind": "loop"},
        {"index": 6, "kind": "subcall"},
        {"index": 7, "kind": "subcall"},
    ]
    got = projection.select_display(turns, count=5)
    assert [t["index"] for t in got] == [0, 2, 3, 4, 5, 6, 7]


def test_public_turn_carries_kind_and_capped_prompt():
    public = projection._public_turn(
        {"index": 1, "kind": "subcall", "prompt": "y" * 500, "tool_calls": []}
    )
    assert public["kind"] == "subcall"
    assert len(public["prompt"]) == projection.PROMPT_CAP
    loop = projection._public_turn({"index": 2, "kind": "loop", "prompt": "", "tool_calls": []})
    assert loop["kind"] == "loop"
    assert loop["prompt"] == ""


def test_public_turn_slims_a_subcall_but_not_a_loop_turn():
    subcall = projection._public_turn(
        {
            "index": 1,
            "kind": "subcall",
            "prompt": "reply",
            "timestamp": "T",
            "epoch": 1.0,
            "life": 2,
            "reasoning": "should never surface",
            "content": "should never surface either",
            "tool_calls": [{"name": "write_file", "arguments": "{}"}],
            "error": None,
        }
    )
    assert set(subcall) == {"index", "kind", "prompt", "timestamp", "epoch", "life"}
    assert "reasoning" not in subcall
    assert "content" not in subcall

    loop = projection._public_turn(
        {
            "index": 2,
            "kind": "loop",
            "prompt": "",
            "timestamp": "T",
            "epoch": 1.0,
            "life": 2,
            "reasoning": "thinking",
            "content": "saying",
            "tool_calls": [],
            "error": None,
        }
    )
    assert "reasoning" in loop
    assert "content" in loop
    assert loop["reasoning"] == "thinking"
    assert loop["content"] == "saying"


def test_stream_snapshot_demotes_a_tool_sub_call(tmp_path, monkeypatch):
    loop = _turn_entry(0)
    loop["request"]["messages"] = [{"role": "system"}, {"role": "user"}]
    loop["request"]["tools"] = [{"type": "function"}]
    sub = _turn_entry(1)
    sub["request"] = {
        "model": "other/sub",
        "messages": [{"role": "user", "content": "Reply  with\nPONG"}],
    }
    snap = _snapshot(tmp_path, monkeypatch, [loop, sub, _turn_entry(2)])
    assert [t["kind"] for t in snap["turns"]] == ["loop", "subcall", "loop"]
    assert snap["turns"][1]["prompt"] == "Reply with PONG"
    assert snap["stats"]["turns_this_life"] == 2
    assert snap["stats"]["self_calls"] == 1
    assert snap["stats"]["model"] == "m"


def test_the_snapshot_carries_lanes(tmp_path, monkeypatch):
    snap = _project(tmp_path)
    assert isinstance(snap["lanes"], list)
    assert snap["lanes"][0]["name"] == "core"


def test_public_lanes_cap_names_and_count():
    lanes = [
        {
            "name": "x" * 100,
            "bound": True,
            "in_flight": 1,
            "in_flight_since": 5.0,
            "last_epoch": 6.0,
            "requests_hour": 2,
            "errors_hour": 1,
            "tokens_hour": 30,
        }
    ] * 20
    public = projection._public_lanes(lanes)
    assert len(public) == projection.LANES_CAP
    assert len(public[0]["name"]) == projection.LANE_NAME_CAP
    assert public[0]["in_flight"] == 1
    assert public[0]["tokens_hour"] == 30


def _lane(name, **fields):
    lane = {
        "name": name,
        "bound": False,
        "in_flight": 0,
        "in_flight_since": None,
        "last_epoch": None,
        "requests_hour": 0,
        "errors_hour": 0,
        "tokens_hour": 0,
    }
    lane.update(fields)
    return lane


def test_public_lanes_cap_drops_retired_lanes_before_bound_ones():
    """stream_lanes keeps a recently active unbound lane for an hour and sorts by
    name, so after a round of renaming the list outruns the cap with retired lanes
    sorted ahead of live ones. Slicing that order drops sockets the agent is using
    in favour of sockets that no longer exist."""
    retired = [_lane("aaa-%d" % i, requests_hour=1) for i in range(8)]
    bound = [_lane("zzz-%d" % i, bound=True) for i in range(3)]
    public = projection._public_lanes([_lane("core", bound=True)] + retired + bound)
    names = [lane["name"] for lane in public]
    assert names[0] == "core"
    assert set(names) >= {"zzz-0", "zzz-1", "zzz-2"}
    assert len(public) == projection.LANES_CAP


def test_public_lanes_order_survives_a_lane_that_has_never_been_used():
    """last_epoch is None until a lane opens or closes a request, and comparing
    None with a float raises. stream_snapshot swallows the error into the empty
    snapshot, so the whole page would blank rather than fail loudly."""
    public = projection._public_lanes(
        [_lane("quiet", bound=True), _lane("busy", bound=True, last_epoch=5.0)]
    )
    assert [lane["name"] for lane in public] == ["busy", "quiet"]


def test_public_lanes_ranks_in_flight_above_idle_and_recent_above_stale():
    public = projection._public_lanes(
        [
            _lane("stale", bound=True, last_epoch=1.0),
            _lane("recent", bound=True, last_epoch=9.0),
            _lane("busy", bound=True, in_flight=1, last_epoch=1.0),
        ]
    )
    assert [lane["name"] for lane in public] == ["busy", "recent", "stale"]


def test_the_snapshot_reports_the_lanes_the_cap_dropped(tmp_path, monkeypatch):
    """A cap that silently shortens the list leaves the page's "N more streams not
    shown" understating what it hides."""
    assert (
        projection._lanes_omitted([_lane("l-%d" % i) for i in range(projection.LANES_CAP + 4)]) == 4
    )
    assert projection._lanes_omitted([_lane("core")]) == 0
    assert _project(tmp_path)["lanes_omitted"] == 0


def test_public_records_passes_lives_through_capped_and_coerced():
    lives = [
        {"ordinal": i, "kind": "declared", "seconds": 10.0 * i, "ended_epoch": 1000.0 + i}
        for i in range(1, projection.LIVES_CAP + 4)
    ]
    lives[0]["kind"] = "bogus"
    lives[1]["seconds"] = None
    out = projection._public_records({"lives_ended": len(lives), "chose": 1, "lives": lives})
    assert out["lives_omitted"] == 3
    assert len(out["lives"]) == projection.LIVES_CAP
    assert out["lives"][0]["ordinal"] == 4, "the newest LIVES_CAP survive"
    assert out["lives"][-1] == {
        "ordinal": projection.LIVES_CAP + 3,
        "kind": "declared",
        "seconds": 10.0 * (projection.LIVES_CAP + 3),
        "ended_epoch": 1000.0 + projection.LIVES_CAP + 3,
    }


def test_public_records_normalises_kind_and_absent_lives():
    out = projection._public_records({"lives": [{"ordinal": "1", "kind": "weird", "seconds": "x"}]})
    assert out["lives"] == [{"ordinal": 1, "kind": "unknown", "seconds": None, "ended_epoch": None}]
    assert projection._public_records({})["lives"] == []
    assert projection._public_records({})["lives_omitted"] == 0


def test_exact_index_counts_replace_the_tail_figures(tmp_path, monkeypatch):
    snap = _snapshot(tmp_path, monkeypatch, [_turn_entry(0), _turn_entry(1)])
    assert snap["stats"]["self_edits_this_life"] is None
    row = {"turns": 250, "edits": 19, "exact": True}
    stats = _project(tmp_path, counts=row)["stats"]
    assert stats["turns_this_life"] == 250 and stats["turns_this_life_exact"] is True
    assert stats["self_edits_this_life"] == 19
    # Inexact counts (an undatable ending, an unplaceable entry) are not used.
    stats = _project(tmp_path, counts=row | {"exact": False})["stats"]
    assert stats["turns_this_life"] == 2 and stats["self_edits_this_life"] is None


def test_publication_switch_hides_published_text(tmp_path, monkeypatch):
    entry = ("published/20260817_120000_000000.txt", "a public note")
    shown = _snapshot(tmp_path, monkeypatch, [_turn_entry(0)], diode=[entry])["diode"]
    assert shown["published_total"] == 1 and "a public note" in json.dumps(shown)
    hidden = _project(tmp_path, publish=False)["diode"]
    assert hidden["published"] == [] and hidden["published_total"] == 0
    assert "a public note" not in json.dumps(hidden)


def test_public_life_caps_and_rejects_malformed_shapes():
    life = projection.public_life(
        {
            "ordinal": "7",
            "current": False,
            "began_epoch": True,
            "ended_epoch": "x",
            "turns": True,
            "summary": "n" * 500,
            "ending_kind": "weird",
        },
    )
    assert life["ordinal"] == 7
    assert (
        life["began_epoch"] is None
        and life["ended_epoch"] is None
        and life["lived_seconds"] is None
    )
    assert life["turns"] is None
    assert life["kind"] is None
    assert len(life["note"]) == projection.NOTE_CAP
    assert projection.public_life("junk")["ordinal"] == 0


# ---------- STAGE_ROLE: which servers and refreshers main() starts ----------
