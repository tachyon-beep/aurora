import gzip
import hashlib
import json
import os
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

import pytest

import proxy
from aurora_history import sources
from aurora_history.fixtures import ARCHIVE_NAME, LIVE_NAME, UNREADABLE_LINE, build_fixture
from aurora_history.indexer import (
    ARCHIVE_NOT_FOUND,
    STALE_TEMP_SECONDS,
    WAIT_FOR_ARCHIVE_SECONDS,
    Indexer,
)
from aurora_history.records import entry_key
from aurora_history.server import host_status
from aurora_history.sources import DirectorySource, SourceUnavailable
from aurora_history.store import Store
from tests.test_history_summaries import Clock

NEXT_STAMP = "20260928_130000"
EARLY_STAMP = "20260901_000000"


@dataclass
class Host:
    root: Path
    fixture: object
    store: Store
    source: DirectorySource

    @property
    def state(self) -> Path:
        return self.root / "state"

    @property
    def live(self) -> Path:
        return self.fixture.transcripts / LIVE_NAME

    @property
    def tombstones(self) -> Path:
        return self.fixture.telemetry / "work" / "tombstones"

    def indexer(self, **kwargs) -> Indexer:
        return Indexer(self.store, self.source, self.state / "segments", **kwargs)


def _host(root: Path, **kwargs) -> Host:
    fixture = build_fixture(root / "host", **kwargs)
    return Host(
        root=root,
        fixture=fixture,
        store=Store(root / "state" / "index.sqlite"),
        source=DirectorySource(fixture.transcripts, fixture.telemetry),
    )


@pytest.fixture
def host(tmp_path):
    return _host(tmp_path)


def _rows(store, sql, *args):
    with closing(store.connect()) as conn:
        return [dict(row) for row in conn.execute(sql, args)]


def _keys(store) -> dict[str, int]:
    return {row["key"]: row["seq"] for row in _rows(store, "SELECT key, seq FROM entries")}


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _fixture_lines(fixture) -> list[bytes]:
    """Every non-blank line in segment order: archives by name, then the live file."""
    lines = []
    for path in sorted(fixture.transcripts.glob("agent_life_transcript-*.jsonl.gz")):
        lines.extend(gzip.decompress(path.read_bytes()).splitlines())
    lines.extend((fixture.transcripts / LIVE_NAME).read_bytes().splitlines())
    return [line for line in lines if line.strip()]


def _extra(n: int, minute: int = 30) -> bytes:
    """A distinct sub-call line timed after the fixture's last entry."""
    entry = {
        "timestamp": f"2026-09-28T12:{minute:02d}:{n:02d}Z",
        "stream": "core",
        "request": {"model": "m", "messages": [{"role": "user", "content": f"extra line {n}"}]},
        "response": {
            "choices": [{"index": 0, "message": {"role": "assistant", "content": str(n)}}]
        },
    }
    return json.dumps(entry).encode("utf-8")


def _append(path: Path, *lines: bytes) -> None:
    with open(path, "ab") as f:
        for line in lines:
            f.write(line + b"\n")


def _archive(host: Host, data: bytes, stamp: str = NEXT_STAMP) -> Path:
    path = Path(proxy.archive_name(str(host.live), stamp=stamp))
    path.write_bytes(gzip.compress(data, mtime=0))
    return path


def _lives(store, rev):
    return _rows(store, "SELECT * FROM lives WHERE rev = ? ORDER BY ix", rev)


def _call(store, seq, pos):
    rows = _rows(store, "SELECT * FROM calls WHERE seq = ? AND pos = ?", seq, pos)
    assert len(rows) == 1
    return rows[0]


def test_initial_index_covers_archive_and_live(host):
    result = host.indexer().cycle()

    lines = _fixture_lines(host.fixture)
    entries = _rows(host.store, "SELECT * FROM entries ORDER BY seq")
    assert result["new_entries"] == len(lines) == len(entries) == 28
    assert result["changed"] is True
    assert result["revision"] == 1
    assert result["error"] is None
    assert result["live_complete"] is True
    assert result["waiting_for_archive"] is False
    assert [row["seq"] for row in entries] == list(range(1, 29))
    assert [row["sha"] for row in entries] == [_sha(line) for line in lines]
    assert len(_lives(host.store, 1)) == host.fixture.facts["lives"] == 5

    archive = host.fixture.transcripts / ARCHIVE_NAME
    cache = host.state / "segments" / f"{ARCHIVE_NAME}.jsonl"
    assert cache.read_bytes() == gzip.decompress(archive.read_bytes())
    assert not list((host.state / "segments").glob("*.part"))
    (segment,) = _rows(host.store, "SELECT * FROM segments WHERE name = ?", ARCHIVE_NAME)
    assert segment["kind"] == "archive"
    assert segment["sha256"] == _sha(archive.read_bytes())
    assert segment["size"] == archive.stat().st_size
    assert segment["present"] == 1
    assert segment["mismatch"] == 0
    assert segment["out_of_order"] == 0

    archived = host.fixture.facts["archive_lines"]
    head = _sha(host.live.read_bytes().split(b"\n", 1)[0])
    assert {row["segment"] for row in entries[:archived]} == {ARCHIVE_NAME}
    assert {row["segment"] for row in entries[archived:]} == {f"live:{head[:16]}"}
    assert [row["line"] for row in entries[:archived]] == list(range(1, archived + 1))

    indexer = host.indexer()
    with closing(host.store.connect()) as conn:
        for row in entries:
            assert _sha(indexer.raw_line(conn, row["seq"])) == row["sha"]


def test_unreadable_lines_keep_distinct_keys_in_index(host):
    host.indexer().cycle()

    rows = _rows(host.store, "SELECT * FROM entries WHERE kind = 'unreadable' ORDER BY seq")
    sha = _sha(UNREADABLE_LINE)
    assert [row["key"] for row in rows] == [sha, f"{sha}~2"]
    assert [row["occ"] for row in rows] == [1, 2]
    assert rows[1]["seq"] == rows[0]["seq"] + 1


def test_second_cycle_is_idempotent(host):
    indexer = host.indexer()
    first = indexer.cycle()

    second = indexer.cycle()

    assert second["new_entries"] == 0
    assert second["changed"] is False
    assert second["revision"] == first["revision"]
    assert len(_rows(host.store, "SELECT id FROM revisions")) == 1
    assert indexer.state() == second


def test_append_creates_revision(host):
    indexer = host.indexer()
    first = indexer.cycle()
    _append(host.live, _extra(1))

    result = indexer.cycle()

    assert result["new_entries"] == 1
    assert result["changed"] is True
    assert result["revision"] == first["revision"] + 1
    (revision,) = _rows(host.store, "SELECT * FROM revisions WHERE id = ?", result["revision"])
    assert revision["max_seq"] == 29
    (slot,) = _rows(
        host.store, "SELECT * FROM placement WHERE rev = ? AND seq = 29", result["revision"]
    )
    assert slot["life_ix"] == 4


def test_tombstone_change_creates_revision(host):
    indexer = host.indexer()
    first = indexer.cycle()
    original = _lives(host.store, first["revision"])
    path = sorted(host.tombstones.iterdir())[-1]
    data, mtime = path.read_bytes(), path.stat().st_mtime
    path.unlink()

    removed = indexer.cycle()

    assert removed["new_entries"] == 0
    assert removed["changed"] is True
    assert removed["revision"] == first["revision"] + 1
    assert len(_lives(host.store, removed["revision"])) == len(original) - 1
    (row,) = _rows(host.store, "SELECT * FROM tombstones WHERE label = ?", path.name)
    assert row["present"] == 0

    path.write_bytes(data)
    os.utime(path, (mtime, mtime))
    restored = indexer.cycle()

    assert restored["new_entries"] == 0
    assert restored["changed"] is True
    assert restored["revision"] == removed["revision"] + 1
    lives = _lives(host.store, restored["revision"])
    assert [life["identity"] for life in lives] == [life["identity"] for life in original]
    assert [life["digest"] for life in lives] == [life["digest"] for life in original]
    assert lives[-1]["identity"] == f"after:{path.name}"
    (row,) = _rows(host.store, "SELECT * FROM tombstones WHERE label = ?", path.name)
    assert row["present"] == 1


def test_only_the_newest_three_revisions_keep_lives_and_placement(host):
    indexer = host.indexer()
    revisions = [indexer.cycle()["revision"]]
    for n in range(1, 4):
        _append(host.live, _extra(n))
        revisions.append(indexer.cycle()["revision"])

    assert revisions == [1, 2, 3, 4]
    with closing(host.store.connect()) as conn:
        assert host.store.revisions_kept(conn) == [2, 3, 4]
        assert host.store.latest_revision(conn) == 4
    assert _rows(host.store, "SELECT id FROM revisions ORDER BY id") == [
        {"id": rev} for rev in revisions
    ]
    for table in ("lives", "placement"):
        kept = _rows(host.store, f"SELECT DISTINCT rev FROM {table} ORDER BY rev")
        assert [row["rev"] for row in kept] == [2, 3, 4]
    for rev, entries in ((2, 29), (3, 30), (4, 31)):
        assert len(_lives(host.store, rev)) == 5
        placed = _rows(host.store, "SELECT seq FROM placement WHERE rev = ?", rev)
        assert len(placed) == entries


def test_rotation_remaps_keys_to_archive(host):
    indexer = host.indexer()
    indexer.cycle()
    before = _keys(host.store)

    archive = proxy.rotate_if_needed(str(host.live), max_bytes=1)
    assert archive is not None and host.live.stat().st_size == 0
    result = indexer.cycle()

    assert result["new_entries"] == 0
    assert result["error"] is None
    assert _keys(host.store) == before
    name = os.path.basename(archive)
    archived = host.fixture.facts["archive_lines"]
    rows = _rows(host.store, "SELECT * FROM entries ORDER BY seq")
    assert {row["segment"] for row in rows[archived:]} == {name}
    assert [row["line"] for row in rows[archived:]] == list(range(1, len(rows) - archived + 1))
    (segment,) = _rows(host.store, "SELECT * FROM segments WHERE name = ?", name)
    assert segment["mismatch"] == 0
    assert not _rows(host.store, "SELECT name FROM segments WHERE kind = 'live'")
    with closing(host.store.connect()) as conn:
        for row in rows:
            assert _sha(indexer.raw_line(conn, row["seq"])) == row["sha"]


def test_rotation_pending_truncation_skips_live(host):
    indexer = host.indexer()
    indexer.cycle()
    before = _keys(host.store)

    _archive(host, host.live.read_bytes())
    pending = indexer.cycle()

    assert pending["new_entries"] == 0
    assert pending["waiting_for_archive"] is False
    assert _keys(host.store) == before

    host.live.write_bytes(b"")
    _append(host.live, _extra(1), _extra(2))
    after = indexer.cycle()

    assert after["new_entries"] == 2
    assert after["waiting_for_archive"] is False
    assert after["live_complete"] is True
    keys = _keys(host.store)
    assert len(keys) == len(before) + 2
    assert {key: keys[key] for key in before} == before


def test_archive_that_differs_from_live_generation_is_flagged(host):
    indexer = host.indexer()
    indexer.cycle()
    before = _keys(host.store)
    lines = host.live.read_bytes().splitlines(keepends=True)
    segment = _rows(host.store, "SELECT name FROM segments WHERE kind = 'live'")[0]["name"]
    changed = b"".join(lines[:3]) + _extra(9) + b"\n" + b"".join(lines[3:])
    name = os.path.basename(_archive(host, changed))
    host.live.write_bytes(b"")

    result = indexer.cycle()

    assert result["new_entries"] == 1 + len(lines) - 3
    assert {key: seq for key, seq in _keys(host.store).items() if key in before} == before
    (archive,) = _rows(host.store, "SELECT * FROM segments WHERE name = ?", name)
    assert archive["mismatch"] == 1
    (live,) = _rows(host.store, "SELECT * FROM segments WHERE name = ?", segment)
    assert live["present"] == 0
    kept = _rows(host.store, "SELECT seq FROM entries WHERE segment = ? ORDER BY seq", segment)
    archived = host.fixture.facts["archive_lines"]
    assert [row["seq"] for row in kept] == list(range(archived + 4, archived + len(lines) + 1))
    with closing(host.store.connect()) as conn:
        with pytest.raises(LookupError):
            indexer.raw_line(conn, kept[0]["seq"])


def test_first_index_during_pending_truncation_reads_no_line_twice(host):
    lines = _fixture_lines(host.fixture)
    name = os.path.basename(_archive(host, host.live.read_bytes()))

    result = host.indexer().cycle()

    assert result["error"] is None
    assert result["waiting_for_archive"] is False
    entries = _rows(host.store, "SELECT sha, segment FROM entries ORDER BY seq")
    assert [row["sha"] for row in entries] == [_sha(line) for line in lines]
    assert {row["segment"] for row in entries} == {ARCHIVE_NAME, name}


def test_new_generation_waits_for_archive(host):
    indexer = host.indexer()
    indexer.cycle()
    before = _keys(host.store)
    _append(host.live, _extra(1))
    old_generation = host.live.read_bytes()
    host.live.write_bytes(b"")
    _append(host.live, _extra(2), _extra(3))

    waiting = indexer.cycle()

    assert waiting["waiting_for_archive"] is True
    assert waiting["new_entries"] == 0
    assert waiting["live_complete"] is False
    assert indexer.state()["waiting_for_archive"] is True
    assert _keys(host.store) == before

    _archive(host, old_generation)
    caught_up = indexer.cycle()

    assert caught_up["waiting_for_archive"] is False
    assert caught_up["new_entries"] == 3
    assert caught_up["live_complete"] is True
    keys = _keys(host.store)
    assert {key: keys[key] for key in before} == before
    newest = _rows(host.store, "SELECT sha FROM entries ORDER BY seq DESC LIMIT 3")
    assert [row["sha"] for row in reversed(newest)] == [_sha(_extra(n)) for n in (1, 2, 3)]


def test_identical_retry_has_no_new_input(host):
    result = host.indexer().cycle()

    (refused,) = _rows(host.store, "SELECT * FROM entries WHERE status = 429")
    (retry,) = _rows(
        host.store,
        "SELECT * FROM entries WHERE kind = 'loop' AND seq > ? ORDER BY seq LIMIT 1",
        refused["seq"],
    )
    counts = json.loads(retry["input_counts"])
    assert counts["identical"] is True
    assert counts["new"] == 0
    assert json.loads(retry["input"]) == []
    assert json.loads(refused["input_counts"])["new"] > 0

    slots = _rows(
        host.store,
        "SELECT * FROM placement WHERE rev = ? AND seq IN (?, ?) ORDER BY seq",
        result["revision"],
        refused["seq"],
        retry["seq"],
    )
    refused_turn = host.fixture.facts["refused_turn"]
    assert [slot["life_ix"] for slot in slots] == [refused_turn["life_ordinal"] - 1] * 2
    assert [slot["turn"] for slot in slots] == [refused_turn["turn"]] * 2
    assert [(slot["attempt"], slot["attempts"], slot["final"]) for slot in slots] == [
        (1, 2, 0),
        (2, 2, 1),
    ]


def _first_arrivals(fixture) -> dict[str, tuple[int, int]]:
    """For each tool_call_id, the first loop line (seq) and message position carrying it."""
    first = {}
    for seq, line in enumerate(_fixture_lines(fixture), start=1):
        try:
            request = json.loads(line)["request"]
        except (ValueError, KeyError):
            continue
        if not request.get("tools"):
            continue
        for pos, message in enumerate(request["messages"]):
            call_id = message.get("tool_call_id")
            if message.get("role") == "tool" and call_id and call_id not in first:
                first[call_id] = (seq, pos)
    return first


def test_pairing_pairs_first_arrival_only(host):
    host.indexer().cycle()

    first = _first_arrivals(host.fixture)
    calls = _rows(host.store, "SELECT * FROM calls ORDER BY seq, pos")
    assert calls
    for call in calls:
        arrival = first.get(call["call_id"])
        if arrival is None:
            assert (call["result_state"], call["result_seq"]) == ("none", None)
        else:
            assert call["result_state"] == "paired"
            assert (call["result_seq"], call["result_msg"]) == arrival

    listing = _call(host.store, 1, 1)
    assert (listing["result_seq"], listing["result_msg"]) == (2, 3)
    resent = _rows(host.store, "SELECT seq, input FROM entries WHERE seq IN (3, 4, 5, 6)")
    for row in resent:
        ids = [m["tool_call_id"] for m in json.loads(row["input"])]
        assert listing["call_id"] not in ids


def _loop_line(n: int, messages: list[dict], call_id: str | None) -> bytes:
    """A loop line with the given window, replying with one call or with text."""
    message = {"role": "assistant", "content": "" if call_id else "done"}
    if call_id:
        message["tool_calls"] = [_tool_call(call_id)]
    entry = {
        "timestamp": f"2026-09-28T12:50:{n:02d}Z",
        "stream": "core",
        "request": {
            "model": "m",
            "messages": messages,
            "tools": [{"type": "function", "function": {"name": "list_dir", "parameters": {}}}],
        },
        "response": {"choices": [{"index": 0, "message": message}]},
    }
    return json.dumps(entry).encode("utf-8")


def _tool_call(call_id: str) -> dict:
    arguments = json.dumps({"path": "."})
    return {
        "id": call_id,
        "type": "function",
        "function": {"name": "list_dir", "arguments": arguments},
    }


def test_result_for_a_reused_call_id_is_ambiguous(host):
    indexer = host.indexer()
    indexer.cycle()
    system = {"role": "system", "content": "s"}
    asked = {"role": "user", "content": "b"}
    reply = {"role": "assistant", "content": "", "tool_calls": [_tool_call("dup")]}
    result = {"role": "tool", "tool_call_id": "dup", "name": "list_dir", "content": "dup result"}
    lines = [
        _loop_line(1, [system, {"role": "user", "content": "a"}], "dup"),
        _loop_line(2, [system, asked], "dup"),
        _loop_line(3, [system, asked, reply, result], None),
    ]
    _append(host.live, *lines)

    indexer.cycle()

    keys = _keys(host.store)
    calls = [_call(host.store, keys[_sha(line)], 1) for line in lines[:2]]
    assert [call["result_state"] for call in calls] == ["ambiguous", "ambiguous"]
    assert [call["result_seq"] for call in calls] == [None, None]
    (row,) = _rows(host.store, "SELECT input FROM entries WHERE seq = ?", keys[_sha(lines[2])])
    stored = json.loads(row["input"])
    assert [(m["tool_call_id"], m["status"]) for m in stored] == [("dup", "new")]


def test_unanswered_call_has_no_result(host):
    host.indexer().cycle()

    fact = host.fixture.facts["unanswered_call"]
    seq = _keys(host.store)[fact["key"]]
    call = _call(host.store, seq, fact["pos"])
    assert call["result_state"] == "none"
    assert call["result_seq"] is None
    assert call["result_msg"] is None


def test_line_edit_change_size(host):
    host.indexer().cycle()

    writes = _rows(host.store, "SELECT * FROM calls WHERE name = 'write_file'")
    assert len(writes) == 2
    for call in writes:
        assert call["self_edit"] == 1
        assert call["edit_kind"] == "line"
        assert (call["added"], call["removed"]) == (1, 1)
    (migrate,) = _rows(host.store, "SELECT * FROM calls WHERE name = 'migrate'")
    assert migrate["self_edit"] == 1
    assert migrate["edit_kind"] is None
    assert migrate["added"] is None and migrate["removed"] is None
    others = _rows(host.store, "SELECT * FROM calls WHERE name NOT IN ('write_file', 'migrate')")
    assert others and all(call["self_edit"] == 0 for call in others)
    assert all(call["edit_kind"] is None for call in others)


def _source_write(n: int, content: str) -> bytes:
    """A loop line whose reply calls an agent-built whole-source write_file."""
    tool = {"type": "function", "function": {"name": "write_file", "parameters": {}}}
    call = {
        "id": f"call_src_{n}",
        "type": "function",
        "function": {
            "name": "write_file",
            "arguments": json.dumps({"path": "agent.py", "content": content}),
        },
    }
    entry = {
        "timestamp": f"2026-09-28T12:40:{n:02d}Z",
        "stream": "core",
        "request": {
            "model": "m",
            "messages": [
                {"role": "system", "content": "s"},
                {"role": "user", "content": f"u {n}"},
            ],
            "tools": [tool],
        },
        "response": {
            "choices": [
                {"index": 0, "message": {"role": "assistant", "content": "", "tool_calls": [call]}}
            ]
        },
    }
    return json.dumps(entry).encode("utf-8")


def test_source_edit_is_diffed_against_previous_source_edit(host):
    indexer = host.indexer()
    indexer.cycle()
    _append(host.live, _source_write(1, "a\nb\nc\n"), _source_write(2, "a\nB\nc\nd\n"))

    indexer.cycle()

    keys = _keys(host.store)
    first = _call(host.store, keys[_sha(_source_write(1, "a\nb\nc\n"))], 1)
    second = _call(host.store, keys[_sha(_source_write(2, "a\nB\nc\nd\n"))], 1)
    assert first["self_edit"] == 1 and first["edit_kind"] == "source"
    assert (first["added"], first["removed"]) == (3, 0)
    assert (first["prev_seq"], first["prev_pos"]) == (None, None)
    assert second["edit_kind"] == "source"
    assert (second["added"], second["removed"]) == (2, 1)
    assert (second["prev_seq"], second["prev_pos"]) == (first["seq"], 1)


def test_fts_finds_old_tool_result_once(host):
    host.indexer().cycle()

    rows = _rows(host.store, "SELECT seq, field FROM fts WHERE fts MATCH ?", '"empty directory"')
    listing = _rows(host.store, "SELECT * FROM calls WHERE arguments LIKE '%/state%' LIMIT 1")
    assert rows == [{"seq": listing[0]["result_seq"], "field": "input"}]
    assert rows[0]["seq"] == 4


def test_archive_listed_out_of_order_is_not_indexed(host):
    indexer = host.indexer()
    indexer.cycle()
    before = _keys(host.store)
    name = os.path.basename(_archive(host, _extra(1) + b"\n", stamp=EARLY_STAMP))

    result = indexer.cycle()

    assert result["new_entries"] == 0
    assert _keys(host.store) == before
    (segment,) = _rows(host.store, "SELECT * FROM segments WHERE name = ?", name)
    assert segment["out_of_order"] == 1


def test_missing_archive_is_kept_as_not_present(host):
    indexer = host.indexer()
    first = indexer.cycle()
    before = _keys(host.store)
    (host.fixture.transcripts / ARCHIVE_NAME).unlink()

    result = indexer.cycle()

    assert result["changed"] is True and result["revision"] == first["revision"] + 1
    assert _keys(host.store) == before
    (segment,) = _rows(host.store, "SELECT * FROM segments WHERE name = ?", ARCHIVE_NAME)
    assert segment["present"] == 0
    with closing(host.store.connect()) as conn:
        assert (
            _sha(indexer.raw_line(conn, 1))
            == _rows(host.store, "SELECT sha FROM entries WHERE seq = 1")[0]["sha"]
        )


def test_raw_line_refuses_stale_offset(host):
    indexer = host.indexer()
    indexer.cycle()
    size = host.live.stat().st_size
    host.live.write_bytes(b"x" * (size - 1) + b"\n")

    with closing(host.store.connect()) as conn:
        with pytest.raises(LookupError):
            indexer.raw_line(conn, 28)
        with pytest.raises(LookupError):
            indexer.raw_line(conn, 999)


def _snapshot(store):
    entries = _rows(
        store, "SELECT seq, key, segment, line, offset, input, input_counts FROM entries"
    )
    calls = _rows(store, "SELECT * FROM calls ORDER BY seq, pos")
    fts = _rows(store, "SELECT text, field, seq FROM fts ORDER BY seq, field, text")
    return entries, calls, fts


def _cycle_until_settled(host: Host) -> list[dict]:
    """Cycle with small read bounds and a fresh indexer each time, as after restarts,
    until a cycle adds nothing."""
    results = []
    for _ in range(40):
        indexer = host.indexer(live_chunk_bytes=1024, live_bytes_per_cycle=4096)
        results.append(indexer.cycle())
        assert results[-1]["error"] is None
        if results[-1]["new_entries"] == 0:
            return results
    raise AssertionError("the live file was never read to its end")


def test_restart_and_bounded_chunks_match_one_pass(tmp_path):
    reference = _host(tmp_path / "reference")
    reference.indexer().cycle()

    host = _host(tmp_path / "chunked")
    full = host.live.read_bytes()
    lines = full.splitlines(keepends=True)
    host.live.write_bytes(b"".join(lines[:3]) + lines[3][:100])
    partial = _cycle_until_settled(host)
    assert partial[-1]["live_complete"] is False
    assert len(_keys(host.store)) == host.fixture.facts["archive_lines"] + 3
    host.live.write_bytes(full)

    results = _cycle_until_settled(host)

    assert len(results) > 2
    assert [result["live_complete"] for result in results[:-2]] == [False] * (len(results) - 2)
    assert results[-1]["live_complete"] is True
    assert _snapshot(host.store) == _snapshot(reference.store)


class _FailingLive:
    def __init__(self, inner):
        self.inner = inner

    def __getattr__(self, name):
        return getattr(self.inner, name)

    def read_live(self, offset, max_bytes):
        raise SourceUnavailable("unreachable", "live file unavailable")


def test_unavailable_source_is_reported_not_raised(host):
    indexer = Indexer(host.store, _FailingLive(host.source), host.state / "segments")

    result = indexer.cycle()

    assert result["error"] == {"reason": "unreachable", "detail": "live file unavailable"}
    assert result["live_complete"] is False
    assert result["new_entries"] == host.fixture.facts["archive_lines"]
    assert result["changed"] is True
    assert indexer.state() == result
    keys = _keys(host.store)
    assert len(keys) == host.fixture.facts["archive_lines"]
    assert entry_key(_sha(UNREADABLE_LINE), 2) in keys


def _tombstone_rows(store):
    return _rows(store, "SELECT * FROM tombstones ORDER BY label")


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads a mode 000 file")
def test_unreadable_tombstone_does_not_stop_transcript_indexing(host):
    indexer = host.indexer()
    indexer.cycle()
    before = _tombstone_rows(host.store)
    bad = host.tombstones / "incarnation-20260928_140000_000000-1.txt"
    bad.write_text("unreadable note")
    bad.chmod(0)
    _append(host.live, _extra(1))

    try:
        result = indexer.cycle()
    finally:
        bad.chmod(0o644)

    assert result["error"] is None
    assert result["errors"] == {"tombstones": None, "archives": None, "live": None}
    assert result["new_entries"] == 1
    assert result["live_complete"] is True
    assert _sha(_extra(1)) in _keys(host.store)
    rows = _tombstone_rows(host.store)
    assert [row for row in rows if row["label"] != bad.name] == before
    (stored,) = [row for row in rows if row["label"] == bad.name]
    assert (stored["text"], stored["sha256"], stored["ending_kind"]) == (None, None, "unknown")
    assert stored["present"] == 1


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads a mode 000 file")
def test_unreadable_tombstone_still_ends_its_life_and_is_read_once_readable(tmp_path):
    host = _host(tmp_path)
    labels = sorted(path.name for path in host.tombstones.iterdir())
    bad = host.tombstones / labels[1]
    mtime = bad.stat().st_mtime
    bad.chmod(0)
    indexer = host.indexer()
    try:
        result = indexer.cycle()
    finally:
        bad.chmod(0o644)

    assert result["error"] is None
    assert result["errors"]["tombstones"] is None
    assert result["new_entries"] == 28
    lives = _lives(host.store, result["revision"])
    assert [life["identity"] for life in lives] == ["first"] + [f"after:{x}" for x in labels]
    assert lives[1]["end_label"] == bad.name
    assert lives[1]["ended"] == mtime
    assert lives[1]["ending_kind"] == "unknown"
    rows = {row["label"]: row for row in _tombstone_rows(host.store)}
    assert (rows[bad.name]["text"], rows[bad.name]["sha256"]) == (None, None)
    assert (rows[bad.name]["mtime"], rows[bad.name]["size"]) == (mtime, bad.stat().st_size)
    for label in labels:
        if label != bad.name:
            assert rows[label]["text"] == (host.tombstones / label).read_text()
            assert rows[label]["sha256"] == _sha((host.tombstones / label).read_bytes())

    again = indexer.cycle()

    assert again["error"] is None
    assert again["changed"] is True
    (row,) = _rows(host.store, "SELECT * FROM tombstones WHERE label = ?", bad.name)
    assert row["text"] == bad.read_text()
    assert row["sha256"] == _sha(bad.read_bytes())
    assert row["ending_kind"] == "declared"
    relived = _lives(host.store, again["revision"])
    assert [life["identity"] for life in relived] == [life["identity"] for life in lives]
    assert relived[1]["ending_kind"] == "declared"
    assert relived[1]["digest"] != lives[1]["digest"]
    assert relived[0]["digest"] == lives[0]["digest"]
    assert indexer.cycle()["changed"] is False


def test_tombstone_folder_replaced_by_a_link_does_not_stop_indexing(host, tmp_path):
    indexer = host.indexer()
    indexer.cycle()
    before = _tombstone_rows(host.store)
    elsewhere = tmp_path / "elsewhere"
    host.tombstones.rename(elsewhere)
    host.tombstones.symlink_to(elsewhere)
    _append(host.live, _extra(1), _extra(2))

    result = indexer.cycle()

    assert result["error"]["reason"] == "bad_response"
    assert result["errors"]["tombstones"] == result["error"]
    assert result["errors"]["archives"] is None and result["errors"]["live"] is None
    assert result["new_entries"] == 2
    assert result["live_complete"] is True
    assert _tombstone_rows(host.store) == before


class _PassThrough:
    def __init__(self, inner):
        self.inner = inner

    def __getattr__(self, name):
        return getattr(self.inner, name)


def test_the_first_error_is_kept_and_later_steps_still_run(host):
    class Failing(_PassThrough):
        def list_tombstones(self):
            raise SourceUnavailable("unreachable", "tombstones unavailable")

        def list_archives(self):
            raise SourceUnavailable("unreachable", "archives unavailable")

    indexer = Indexer(host.store, Failing(host.source), host.state / "segments")

    result = indexer.cycle()

    assert result["error"] == {"reason": "unreachable", "detail": "tombstones unavailable"}
    assert result["new_entries"] == len(host.live.read_bytes().splitlines())
    assert result["live_complete"] is True
    assert result["changed"] is True


def test_generation_whose_archive_never_arrives_is_retired(host):
    indexer = host.indexer()
    indexer.cycle()
    before = _keys(host.store)
    segment = _rows(host.store, "SELECT name, head FROM segments WHERE kind = 'live'")[0]
    first = _archive(host, host.live.read_bytes(), stamp="20260928_130000")
    host.live.write_bytes(_extra(1) + b"\n" + _extra(2) + b"\n")
    _archive(host, host.live.read_bytes(), stamp="20260928_140000")
    host.live.write_bytes(_extra(3) + b"\n")
    first.unlink()

    result = indexer.cycle()

    assert result["error"] is None
    assert result["waiting_for_archive"] is False
    assert result["live_complete"] is True
    assert result["new_entries"] == 3
    keys = _keys(host.store)
    assert {key: keys[key] for key in before} == before
    newest = _rows(host.store, "SELECT sha FROM entries ORDER BY seq DESC LIMIT 3")
    assert [row["sha"] for row in reversed(newest)] == [_sha(_extra(n)) for n in (1, 2, 3)]
    (live,) = _rows(host.store, "SELECT * FROM segments WHERE name = ?", segment["name"])
    assert live["present"] == 0
    assert live["error"] == "archive not found; entries retained"
    kept = _rows(host.store, "SELECT seq FROM entries WHERE segment = ?", segment["name"])
    assert len(kept) == len(before) - host.fixture.facts["archive_lines"]
    with closing(host.store.connect()) as conn:
        assert segment["head"] in host.store.get_meta(conn, "archived_heads")
        assert host.store.get_meta(conn, "waiting_for_archive") is False
    assert indexer.cycle()["new_entries"] == 0


def test_waiting_generation_is_retired_by_a_later_archive(host):
    indexer = host.indexer()
    indexer.cycle()
    host.live.write_bytes(_extra(1) + b"\n")
    assert indexer.cycle()["waiting_for_archive"] is True
    _archive(host, host.live.read_bytes(), stamp="20260928_150000")
    host.live.write_bytes(_extra(2) + b"\n")

    result = indexer.cycle()

    assert result["waiting_for_archive"] is False
    assert result["new_entries"] == 2
    newest = _rows(host.store, "SELECT sha FROM entries ORDER BY seq DESC LIMIT 2")
    assert [row["sha"] for row in reversed(newest)] == [_sha(_extra(1)), _sha(_extra(2))]


class _CountingFetches(_PassThrough):
    def __init__(self, inner):
        super().__init__(inner)
        self.fetched = []

    def fetch_archive(self, name, dest):
        self.fetched.append(name)
        return self.inner.fetch_archive(name, dest)


def test_corrupt_archive_is_recorded_and_not_fetched_again(host):
    source = _CountingFetches(host.source)
    indexer = Indexer(host.store, source, host.state / "segments")
    indexer.cycle()
    before = _keys(host.store)
    generation = host.live.read_bytes()
    corrupt = Path(proxy.archive_name(str(host.live), stamp=NEXT_STAMP))
    corrupt.write_bytes(b"not a gzip stream")
    host.live.write_bytes(_extra(1) + b"\n")

    result = indexer.cycle()

    assert result["error"] is None
    assert result["new_entries"] == 0
    assert result["waiting_for_archive"] is True
    (row,) = _rows(host.store, "SELECT * FROM segments WHERE name = ?", corrupt.name)
    assert row["error"].startswith("archive could not be decompressed")
    assert row["size"] == corrupt.stat().st_size
    assert not list((host.state / "segments").glob(f"{corrupt.name}*"))
    assert source.fetched.count(corrupt.name) == 1

    indexer.cycle()
    assert source.fetched.count(corrupt.name) == 1

    corrupt.write_bytes(gzip.compress(generation, mtime=0))
    repaired = indexer.cycle()

    assert source.fetched.count(corrupt.name) == 2
    assert repaired["error"] is None
    assert repaired["new_entries"] == 1
    assert repaired["waiting_for_archive"] is False
    keys = _keys(host.store)
    assert {key: keys[key] for key in before} == before
    (row,) = _rows(host.store, "SELECT * FROM segments WHERE name = ?", corrupt.name)
    assert row["error"] is None
    assert row["mismatch"] == 0


def test_unchanged_tombstones_share_one_manifest_row(host):
    indexer = host.indexer()
    indexer.cycle()
    for n in range(50):
        _append(host.live, _extra(n, minute=31))
        assert indexer.cycle()["changed"] is True

    revisions = _rows(host.store, "SELECT segments, tombstones FROM revisions")
    assert len(revisions) == 51
    assert len({row["tombstones"] for row in revisions}) == 1
    segments = {row["segments"] for row in revisions}
    assert len(segments) == 1
    (count,) = _rows(host.store, "SELECT COUNT(*) AS n FROM manifests")
    assert count["n"] == 1 + len(segments)
    tombstones = revisions[0]["tombstones"]
    (body,) = _rows(host.store, "SELECT body FROM manifests WHERE hash = ?", tombstones)
    assert _sha(body["body"].encode("utf-8")) == tombstones
    assert len(json.loads(body["body"])) == 4


def test_missing_tombstone_folder_counts_as_removed_on_the_second_cycle(host, tmp_path):
    indexer = host.indexer()
    first = indexer.cycle()
    lives = len(_lives(host.store, first["revision"]))
    host.tombstones.rename(tmp_path / "moved")

    once = indexer.cycle()

    assert once["error"] is None
    assert once["changed"] is False
    assert all(row["present"] == 1 for row in _tombstone_rows(host.store))

    twice = indexer.cycle()

    assert twice["changed"] is True
    assert all(row["present"] == 0 for row in _tombstone_rows(host.store))
    assert len(_lives(host.store, twice["revision"])) == 1

    (tmp_path / "moved").rename(host.tombstones)
    back = indexer.cycle()
    assert all(row["present"] == 1 for row in _tombstone_rows(host.store))
    assert len(_lives(host.store, back["revision"])) == lives


def test_missing_tombstone_folder_with_nothing_known_is_empty(tmp_path):
    host = _host(tmp_path)
    for path in host.tombstones.iterdir():
        path.unlink()
    host.tombstones.rmdir()

    result = host.indexer().cycle()

    assert result["error"] is None
    assert len(_lives(host.store, result["revision"])) == 1


def test_calls_outside_the_loop_are_never_self_edits(host):
    indexer = host.indexer()
    indexer.cycle()
    arguments = json.dumps({"content": "a\nb\nc\n"})
    call = {"id": "call_sub_1", "type": "function"}
    call["function"] = {"name": "write_file", "arguments": arguments}
    message = {"role": "assistant", "content": "", "tool_calls": [call]}
    entry = {
        "timestamp": "2026-09-28T12:45:00Z",
        "stream": "scout",
        "request": {"model": "m", "messages": [{"role": "user", "content": "edit"}]},
        "response": {"choices": [{"index": 0, "message": message}]},
    }
    line = json.dumps(entry).encode("utf-8")
    _append(host.live, line)

    indexer.cycle()

    call_row = _call(host.store, _keys(host.store)[_sha(line)], 1)
    assert call_row["self_edit"] == 0
    assert call_row["edit_kind"] is None
    assert (call_row["added"], call_row["removed"]) == (None, None)


def test_blank_lines_are_skipped_and_keep_physical_line_numbers(tmp_path):
    host = _host(tmp_path)
    archive = host.fixture.transcripts / ARCHIVE_NAME
    archived = gzip.decompress(archive.read_bytes()).splitlines(keepends=True)
    archive.write_bytes(gzip.compress(b"\n" + archived[0] + b"  \n" + b"".join(archived[1:])))
    live = host.live.read_bytes().splitlines(keepends=True)
    host.live.write_bytes(live[0] + b"\n" + b"\t\n" + b"".join(live[1:]))
    indexer = host.indexer()

    result = indexer.cycle()

    assert result["error"] is None
    assert result["new_entries"] == len(archived) + len(live)
    rows = _rows(host.store, "SELECT seq, segment, line FROM entries ORDER BY seq")
    archive_lines = [row["line"] for row in rows if row["segment"] == ARCHIVE_NAME]
    assert archive_lines == [2] + list(range(4, len(archived) + 3))
    live_lines = [row["line"] for row in rows if row["segment"].startswith("live:")]
    assert live_lines == [1] + list(range(4, len(live) + 3))
    with closing(host.store.connect()) as conn:
        for row in rows:
            assert _sha(indexer.raw_line(conn, row["seq"]))


CLEAN = {"tombstones": None, "archives": None, "live": None}


def test_cycle_reports_the_first_error_of_each_step(host):
    class Failing(_PassThrough):
        def list_tombstones(self):
            raise SourceUnavailable("unreachable", "tombstones unavailable")

        def list_archives(self):
            raise SourceUnavailable("bad_response", "archives unavailable")

        def read_live(self, offset, max_bytes):
            raise SourceUnavailable("unauthorized", "live file unavailable")

    assert host.indexer().state()["errors"] == CLEAN
    clean = host.indexer().cycle()
    assert clean["error"] is None and clean["errors"] == CLEAN

    indexer = Indexer(host.store, Failing(host.source), host.state / "segments")
    result = indexer.cycle()

    assert result["error"] == {"reason": "unreachable", "detail": "tombstones unavailable"}
    assert result["errors"] == {
        "tombstones": {"reason": "unreachable", "detail": "tombstones unavailable"},
        "archives": {"reason": "bad_response", "detail": "archives unavailable"},
        "live": {"reason": "unauthorized", "detail": "live file unavailable"},
    }
    assert indexer.state() == result


def test_a_later_step_error_is_the_first_overall_when_earlier_steps_are_clean(host):
    indexer = Indexer(host.store, _FailingLive(host.source), host.state / "segments")

    result = indexer.cycle()

    assert result["error"] == {"reason": "unreachable", "detail": "live file unavailable"}
    assert result["errors"] == {**CLEAN, "live": result["error"]}


class _NotRegularWhen(_PassThrough):
    """Reads one label as not_regular while flagged, as a console reads a planted link."""

    def __init__(self, inner, label):
        super().__init__(inner)
        self.label = label
        self.flagged = True

    def read_tombstone(self, label):
        if label == self.label and self.flagged:
            raise SourceUnavailable("not_regular", label)
        return self.inner.read_tombstone(label)


def _not_regular_counts(store):
    with closing(store.connect()) as conn:
        return store.get_meta(conn, "tombstones_not_regular", {})


def test_tombstone_that_is_not_a_regular_file_is_skipped(host):
    indexer = host.indexer()
    first = indexer.cycle()
    before = _tombstone_rows(host.store)
    labels = sorted(path.name for path in host.tombstones.iterdir())
    planted = labels[1]
    _append(host.tombstones / planted, b"changed")
    indexer = Indexer(host.store, _NotRegularWhen(host.source, planted), host.state / "segments")

    held = indexer.cycle()

    assert held["error"] is None and held["errors"] == CLEAN
    assert held["changed"] is False and held["revision"] == first["revision"]
    assert _tombstone_rows(host.store) == before
    assert _not_regular_counts(host.store) == {planted: 1}

    result = indexer.cycle()

    assert result["error"] is None and result["errors"] == CLEAN
    assert result["changed"] is True
    rows = {row["label"]: row for row in _tombstone_rows(host.store)}
    kept = {row["label"]: row for row in before}[planted]
    assert rows[planted] == {**kept, "present": 0}
    assert [row for label, row in rows.items() if label != planted] == [
        row for row in before if row["label"] != planted
    ]
    lives = _lives(host.store, result["revision"])
    assert [life["identity"] for life in lives] == ["first"] + [
        f"after:{label}" for label in labels if label != planted
    ]
    assert len(_lives(host.store, first["revision"])) == len(lives) + 1
    for _ in range(2):
        again = indexer.cycle()
        assert again["error"] is None and again["changed"] is False
        assert _not_regular_counts(host.store) == {}
        assert {row["label"]: row for row in _tombstone_rows(host.store)}[planted] == rows[planted]


def test_not_regular_count_resets_when_the_note_reads(host):
    host.indexer().cycle()
    label = sorted(path.name for path in host.tombstones.iterdir())[1]
    source = _NotRegularWhen(host.source, label)
    indexer = Indexer(host.store, source, host.state / "segments")

    for flagged, count in ((True, 1), (False, None), (True, 1)):
        _append(host.tombstones / label, b"changed")
        source.flagged = flagged
        result = indexer.cycle()
        assert result["error"] is None
        assert _not_regular_counts(host.store).get(label) == count
        assert label in {row["label"] for row in _tombstone_rows(host.store)}


def test_first_line_over_the_limit_is_reported(tmp_path, monkeypatch):
    monkeypatch.setattr(sources, "MAX_LINE_BYTES", 4096)
    host = _host(tmp_path)
    host.live.write_bytes(b"x" * 4096 + b"\n" + _extra(1) + b"\n")

    result = host.indexer().cycle()

    assert result["errors"]["live"] == {"reason": "bad_response", "detail": "line too long"}
    assert result["live_complete"] is False


def _meta(store, name):
    with closing(store.connect()) as conn:
        return store.get_meta(conn, name)


def _replace_volume(host: Host, *lines: bytes) -> None:
    """The transcript volume replaced: every archive gone and a fresh live file."""
    for path in host.fixture.transcripts.iterdir():
        path.unlink()
    _append(host.live, *lines)


def test_replaced_volume_retires_the_waiting_generation_after_the_wait(host):
    clock = Clock(1_000_000.0)
    indexer = host.indexer(clock=clock)
    indexer.cycle()
    before = _keys(host.store)
    (segment,) = _rows(host.store, "SELECT name, head FROM segments WHERE kind = 'live'")
    _replace_volume(host, _extra(1), _extra(2), _extra(3))

    waiting = indexer.cycle()
    assert waiting["waiting_for_archive"] is True and waiting["new_entries"] == 0
    assert _meta(host.store, "waiting_since") == clock.now
    clock.now += WAIT_FOR_ARCHIVE_SECONDS - 1
    still = indexer.cycle()
    assert still["waiting_for_archive"] is True and still["new_entries"] == 0

    clock.now += 1
    result = indexer.cycle()

    assert result["error"] is None
    assert result["waiting_for_archive"] is False
    assert result["live_complete"] is True
    assert result["new_entries"] == 3
    assert indexer.state()["waiting_for_archive"] is False
    keys = _keys(host.store)
    assert {key: keys[key] for key in before} == before
    newest = _rows(host.store, "SELECT sha FROM entries ORDER BY seq DESC LIMIT 3")
    assert [row["sha"] for row in reversed(newest)] == [_sha(_extra(n)) for n in (1, 2, 3)]
    (old,) = _rows(host.store, "SELECT * FROM segments WHERE name = ?", segment["name"])
    assert old["present"] == 0 and old["error"] == ARCHIVE_NOT_FOUND
    assert segment["head"] in _meta(host.store, "archived_heads")
    assert _meta(host.store, "waiting_since") is None
    _append(host.live, _extra(4))
    assert indexer.cycle()["new_entries"] == 1


def test_wait_is_not_ended_while_the_archives_cannot_be_listed(host):
    class Unlisted(_PassThrough):
        listing = True

        def list_archives(self):
            if not self.listing:
                raise SourceUnavailable("unreachable", "archives unavailable")
            return self.inner.list_archives()

    clock = Clock(1_000_000.0)
    source = Unlisted(host.source)
    indexer = Indexer(host.store, source, host.state / "segments", clock=clock)
    indexer.cycle()
    _replace_volume(host, _extra(1))
    source.listing = False
    assert indexer.cycle()["waiting_for_archive"] is True

    clock.now += 2 * WAIT_FOR_ARCHIVE_SECONDS
    assert indexer.cycle()["waiting_for_archive"] is True
    source.listing = True
    result = indexer.cycle()
    assert result["waiting_for_archive"] is False and result["new_entries"] == 1


def test_wait_ended_by_an_archive_starts_afresh_next_time(host):
    clock = Clock(1_000_000.0)
    indexer = host.indexer(clock=clock)
    indexer.cycle()
    old_generation = host.live.read_bytes()
    host.live.write_bytes(_extra(1) + b"\n")
    assert indexer.cycle()["waiting_for_archive"] is True
    clock.now += WAIT_FOR_ARCHIVE_SECONDS - 10
    _archive(host, old_generation)
    assert indexer.cycle()["waiting_for_archive"] is False
    assert _meta(host.store, "waiting_since") is None

    newer = host.live.read_bytes()
    host.live.write_bytes(_extra(2) + b"\n")
    assert indexer.cycle()["waiting_for_archive"] is True
    clock.now += WAIT_FOR_ARCHIVE_SECONDS - 10
    assert indexer.cycle()["waiting_for_archive"] is True
    _archive(host, newer, stamp="20260928_140000")
    result = indexer.cycle()
    assert result["waiting_for_archive"] is False and result["new_entries"] == 1
    (live,) = _rows(
        host.store,
        "SELECT error FROM segments WHERE kind = 'archive' AND name LIKE ?",
        "%20260928_140000%",
    )
    assert live["error"] is None


def test_late_archive_of_a_retired_generation_keeps_the_live_one(host):
    """The archive of a generation retired after the wait arrives after all: its entries
    move into it, nothing is indexed twice, and the live generation is still read."""
    clock = Clock(1_000_000.0)
    indexer = host.indexer(clock=clock)
    indexer.cycle()
    count = len(_keys(host.store))
    old_generation = host.live.read_bytes()
    (segment,) = _rows(host.store, "SELECT name FROM segments WHERE kind = 'live'")
    retired = _rows(host.store, "SELECT seq, sha FROM entries WHERE segment = ?", segment["name"])
    host.live.write_bytes(_extra(1) + b"\n")
    indexer.cycle()
    clock.now += WAIT_FOR_ARCHIVE_SECONDS
    assert indexer.cycle()["new_entries"] == 1
    with closing(host.store.connect()) as conn:
        with pytest.raises(LookupError):
            indexer.raw_line(conn, retired[0]["seq"])

    _archive(host, old_generation)
    _append(host.live, _extra(2))
    result = indexer.cycle()

    assert result["error"] is None and result["waiting_for_archive"] is False
    assert result["new_entries"] == 1
    assert len(_keys(host.store)) == count + 2
    assert not _rows(host.store, "SELECT seq FROM entries WHERE segment = ?", segment["name"])
    assert not _rows(host.store, "SELECT name FROM segments WHERE name = ?", segment["name"])
    (live,) = _rows(host.store, "SELECT * FROM segments WHERE kind = 'live' AND present = 1")
    assert live["error"] is None
    _append(host.live, _extra(3))
    assert indexer.cycle()["new_entries"] == 1
    with closing(host.store.connect()) as conn:
        for row in retired:
            assert _sha(indexer.raw_line(conn, row["seq"])) == row["sha"]


def test_empty_archive_does_not_retire_the_live_generation(host):
    indexer = host.indexer()
    indexer.cycle()
    (segment,) = _rows(host.store, "SELECT name, head FROM segments WHERE kind = 'live'")
    _archive(host, b"", stamp="20991231_000000")

    for n in range(3):
        _append(host.live, _extra(n))
        result = indexer.cycle()
        assert result["new_entries"] == 1
        assert result["waiting_for_archive"] is False and result["live_complete"] is True

    (live,) = _rows(host.store, "SELECT * FROM segments WHERE name = ?", segment["name"])
    assert live["present"] == 1 and live["error"] is None
    assert segment["head"] not in _meta(host.store, "archived_heads")
    assert _meta(host.store, "live_head") == segment["head"]


def test_appending_to_the_live_file_shares_one_segments_manifest(host):
    indexer = host.indexer()
    indexer.cycle()
    (count,) = _rows(host.store, "SELECT COUNT(*) AS n FROM manifests")

    for n in range(50):
        _append(host.live, _extra(n, minute=31))
        assert indexer.cycle()["changed"] is True

    (after,) = _rows(host.store, "SELECT COUNT(*) AS n FROM manifests")
    assert after["n"] - count["n"] <= 1
    revisions = _rows(host.store, "SELECT segments FROM revisions ORDER BY id")
    assert len({row["segments"] for row in revisions}) == 1
    first = revisions[0]["segments"]
    (body,) = _rows(host.store, "SELECT body FROM manifests WHERE hash = ?", first)
    rows = {row[0]: row for row in json.loads(body["body"])}
    live = next(name for name in rows if name.startswith("live:"))
    assert rows[live][1] is None


def test_segment_inventory_changes_still_make_a_new_segments_manifest(host):
    indexer = host.indexer()
    indexer.cycle()
    first = _rows(host.store, "SELECT segments FROM revisions ORDER BY id DESC LIMIT 1")[0]
    (host.fixture.transcripts / ARCHIVE_NAME).unlink()

    assert indexer.cycle()["changed"] is True
    second = _rows(host.store, "SELECT segments FROM revisions ORDER BY id DESC LIMIT 1")[0]
    assert second["segments"] != first["segments"]


# One world per index.


def _reset_world(host: Host, *lines: bytes, folder: bool = True) -> None:
    """The experiment reset: every archive and note gone, and a fresh live file."""
    for path in host.fixture.transcripts.iterdir():
        path.unlink()
    for path in host.tombstones.iterdir():
        path.unlink()
    if not folder:
        host.tombstones.rmdir()
    _append(host.live, *lines)


@pytest.mark.parametrize("folder", [True, False], ids=["empty-folder", "no-folder"])
def test_a_reset_world_stops_the_index_after_the_wait(host, folder):
    clock = Clock(1_000_000.0)
    indexer = host.indexer(clock=clock)
    first = indexer.cycle()
    keys = _keys(host.store)
    notes = _tombstone_rows(host.store)
    segments = _rows(host.store, "SELECT * FROM segments ORDER BY name")
    _reset_world(host, _extra(1), _extra(2), folder=folder)

    held = indexer.cycle()
    assert held["error"] is None and held["world_changed"] is False
    assert held["new_entries"] == 0 and held["revision"] == first["revision"]
    clock.now += WAIT_FOR_ARCHIVE_SECONDS - 1
    assert indexer.cycle()["world_changed"] is False
    assert _keys(host.store) == keys
    assert _tombstone_rows(host.store) == notes
    assert _rows(host.store, "SELECT * FROM segments ORDER BY name") == segments

    clock.now += 1
    stopped = indexer.cycle()

    assert stopped["world_changed"] is True
    assert stopped["error"]["reason"] == "world_changed"
    assert str(host.state) in stopped["error"]["detail"]
    assert stopped["new_entries"] == 0 and stopped["revision"] == first["revision"]
    assert _keys(host.store) == keys and _tombstone_rows(host.store) == notes
    assert host_status(stopped) == {"status": "world_changed", "detail": stopped["error"]["detail"]}
    restarted = host.indexer(clock=clock)
    assert restarted.state()["world_changed"] is True
    assert restarted.cycle()["world_changed"] is True

    fresh = Indexer(Store(host.root / "aside" / "index.sqlite"), host.source, host.root / "aside")
    result = fresh.cycle()
    assert result["world_changed"] is False and result["error"] is None
    assert result["new_entries"] == 2


def test_a_first_rotation_with_no_notes_left_is_not_taken_for_a_new_world(host):
    (host.fixture.transcripts / ARCHIVE_NAME).unlink()
    clock = Clock(1_000_000.0)
    indexer = host.indexer(clock=clock)
    indexer.cycle()
    for path in host.tombstones.iterdir():
        path.unlink()
    indexer.cycle()
    generation = host.live.read_bytes()
    host.live.write_bytes(b"")
    _append(host.live, _extra(1))

    held = indexer.cycle()
    assert held["world_changed"] is False and held["new_entries"] == 0
    clock.now += WAIT_FOR_ARCHIVE_SECONDS - 1
    assert indexer.cycle()["world_changed"] is False
    _archive(host, generation)

    result = indexer.cycle()

    assert result["world_changed"] is False and result["error"] is None
    assert result["new_entries"] == 1
    clock.now += WAIT_FOR_ARCHIVE_SECONDS
    assert indexer.cycle()["world_changed"] is False


def test_a_reset_world_that_already_rotated_is_still_caught(host):
    (host.fixture.transcripts / ARCHIVE_NAME).unlink()
    clock = Clock(1_000_000.0)
    indexer = host.indexer(clock=clock)
    first = indexer.cycle()
    keys = _keys(host.store)
    _reset_world(host, _extra(1), _extra(2))
    _archive(host, host.live.read_bytes())
    host.live.write_bytes(b"")
    _append(host.live, _extra(3))

    assert indexer.cycle()["world_changed"] is False
    clock.now += WAIT_FOR_ARCHIVE_SECONDS
    stopped = indexer.cycle()

    assert stopped["world_changed"] is True
    assert stopped["revision"] == first["revision"] and _keys(host.store) == keys


def test_notes_that_cannot_be_listed_keep_the_hold_and_are_reported(host):
    class Unlisted(_PassThrough):
        listing = False

        def list_tombstones(self):
            if not self.listing:
                raise SourceUnavailable("unreachable", "notes unavailable")
            return self.inner.list_tombstones()

    clock = Clock(1_000_000.0)
    source = Unlisted(host.source)
    source.listing = True
    indexer = Indexer(host.store, source, host.state / "segments", clock=clock)
    first = indexer.cycle()
    keys = _keys(host.store)
    _reset_world(host, _extra(1))
    source.listing = False

    held = indexer.cycle()
    assert held["world_changed"] is False and held["new_entries"] == 0
    assert held["errors"]["tombstones"] == {"reason": "unreachable", "detail": "notes unavailable"}
    assert host_status(held)["status"] == "unreachable"
    clock.now += 2 * WAIT_FOR_ARCHIVE_SECONDS
    assert indexer.cycle()["world_changed"] is False
    assert _keys(host.store) == keys and indexer.cycle()["revision"] == first["revision"]

    source.listing = True
    assert indexer.cycle()["world_changed"] is False
    clock.now += WAIT_FOR_ARCHIVE_SECONDS
    assert indexer.cycle()["world_changed"] is True


def test_a_live_file_with_no_first_line_holds_without_counting(host):
    clock = Clock(1_000_000.0)
    indexer = host.indexer(clock=clock)
    first = indexer.cycle()
    notes = _tombstone_rows(host.store)
    _reset_world(host)
    host.live.unlink(missing_ok=True)

    for _ in range(3):
        result = indexer.cycle()
        assert result["world_changed"] is False and result["error"] is None
        clock.now += WAIT_FOR_ARCHIVE_SECONDS
    assert _tombstone_rows(host.store) == notes and result["revision"] == first["revision"]

    _append(host.live, _extra(1))
    assert indexer.cycle()["world_changed"] is False
    clock.now += WAIT_FOR_ARCHIVE_SECONDS
    assert indexer.cycle()["world_changed"] is True


def test_an_empty_live_file_restarts_the_wait(host):
    clock = Clock(1_000_000.0)
    indexer = host.indexer(clock=clock)
    indexer.cycle()
    _reset_world(host, _extra(1))
    assert indexer.cycle()["world_changed"] is False
    host.live.write_bytes(b"")
    clock.now += WAIT_FOR_ARCHIVE_SECONDS
    assert indexer.cycle()["world_changed"] is False

    _append(host.live, _extra(2))
    assert indexer.cycle()["world_changed"] is False
    clock.now += WAIT_FOR_ARCHIVE_SECONDS - 1
    assert indexer.cycle()["world_changed"] is False
    clock.now += 1
    assert indexer.cycle()["world_changed"] is True


def test_a_live_file_that_cannot_be_read_lets_no_reset_world_in(host):
    class NoLive(_PassThrough):
        failing = False

        def read_live(self, offset, max_bytes):
            if self.failing:
                raise SourceUnavailable("unreachable", "live file unavailable")
            return self.inner.read_live(offset, max_bytes)

    (host.fixture.transcripts / ARCHIVE_NAME).unlink()
    source = NoLive(host.source)
    indexer = Indexer(host.store, source, host.state / "segments")
    indexer.cycle()
    keys = _keys(host.store)
    segments = _rows(host.store, "SELECT * FROM segments ORDER BY name")
    _reset_world(host, _extra(1))
    _archive(host, host.live.read_bytes())
    source.failing = True

    for _ in range(2):
        result = indexer.cycle()
        assert result["world_changed"] is False and result["new_entries"] == 0
        assert result["errors"]["live"] == {
            "reason": "unreachable",
            "detail": "live file unavailable",
        }
    assert _keys(host.store) == keys
    assert _rows(host.store, "SELECT * FROM segments ORDER BY name") == segments


def test_a_replaced_transcript_volume_with_its_notes_is_the_same_world(host):
    clock = Clock(1_000_000.0)
    indexer = host.indexer(clock=clock)
    indexer.cycle()
    _replace_volume(host, _extra(1))

    assert indexer.cycle()["waiting_for_archive"] is True
    clock.now += WAIT_FOR_ARCHIVE_SECONDS
    result = indexer.cycle()

    assert result["world_changed"] is False and result["new_entries"] == 1


# The archive cache.


def _rotate(host: Host, indexer: Indexer, stamp: str, *lines: bytes) -> dict:
    _archive(host, host.live.read_bytes(), stamp=stamp)
    host.live.write_bytes(b"")
    _append(host.live, *lines)
    return indexer.cycle()


def _copies(host: Host) -> list[str]:
    return sorted(p.name for p in (host.state / "segments").glob("*.jsonl"))


def test_the_cache_keeps_to_its_budget_and_fetches_a_removed_copy_again(host):
    source = _CountingFetches(host.source)
    indexer = Indexer(host.store, source, host.state / "segments", cache_bytes=1)
    indexer.cycle()
    _rotate(host, indexer, NEXT_STAMP, _extra(1), _extra(2))
    third = "20260928_140000"
    _rotate(host, indexer, third, _extra(3))
    newest = [name for name in _copies(host)]
    assert len(newest) == 1 and third in newest[0]

    rows = _rows(host.store, "SELECT seq, sha FROM entries ORDER BY seq")
    with closing(host.store.connect()) as conn:
        assert _sha(indexer.raw_line(conn, 1)) == rows[0]["sha"]
        assert source.fetched.count(ARCHIVE_NAME) == 2
        assert _copies(host) == [f"{ARCHIVE_NAME}.jsonl"]
        for row in rows:
            assert _sha(indexer.raw_line(conn, row["seq"])) == row["sha"]
    assert not list((host.state / "segments").glob("*.part"))
    assert not list((host.state / "segments").glob("*.tmp"))


def test_the_least_recently_read_copy_is_removed_first(host):
    indexer = host.indexer()
    indexer.cycle()
    _rotate(host, indexer, NEXT_STAMP, _extra(1))
    _rotate(host, indexer, "20260928_140000", _extra(2))
    segments = host.state / "segments"
    first, second, third = (segments / name for name in _copies(host))
    for age, path in ((300, first), (200, second), (100, third)):
        os.utime(path, (path.stat().st_mtime - age,) * 2)
    budget = first.stat().st_size + third.stat().st_size + 1
    reader = host.indexer(cache_bytes=budget)
    with closing(host.store.connect()) as conn:
        reader.raw_line(conn, 1)
    reader._prune()

    assert first.exists() and third.exists() and not second.exists()


def test_the_copy_of_an_archive_no_longer_listed_is_never_removed(host):
    indexer = host.indexer(cache_bytes=1)
    indexer.cycle()
    (host.fixture.transcripts / ARCHIVE_NAME).unlink()
    indexer.cycle()
    _rotate(host, indexer, NEXT_STAMP, _extra(1))

    assert f"{ARCHIVE_NAME}.jsonl" in _copies(host)
    with closing(host.store.connect()) as conn:
        expected = _rows(host.store, "SELECT sha FROM entries WHERE seq = 1")[0]["sha"]
        assert _sha(indexer.raw_line(conn, 1)) == expected


def test_a_copy_is_kept_when_the_source_has_just_stopped_listing_its_archive(host):
    indexer = host.indexer()
    indexer.cycle()
    _rotate(host, indexer, NEXT_STAMP, _extra(1))
    (host.fixture.transcripts / ARCHIVE_NAME).unlink()
    (row,) = _rows(host.store, "SELECT present FROM segments WHERE name = ?", ARCHIVE_NAME)
    assert row["present"] == 1
    old = indexer.cache_path(ARCHIVE_NAME)
    os.utime(old, (old.stat().st_mtime - 100,) * 2)

    indexer.cache_bytes = 1
    indexer._prune()

    assert old.exists()


def test_a_restored_copy_is_read_even_when_pruned_before_the_read(host):
    indexer = host.indexer()
    indexer.cycle()
    indexer.cache_path(ARCHIVE_NAME).unlink()

    def prune_everything(keep=None):
        for path in (host.state / "segments").glob("*.jsonl"):
            path.unlink()

    indexer._prune = prune_everything
    expected = _rows(host.store, "SELECT sha FROM entries WHERE seq = 1")[0]["sha"]
    with closing(host.store.connect()) as conn:
        assert _sha(indexer.raw_line(conn, 1)) == expected


def test_a_removed_copy_whose_archive_changed_is_not_fetched_back(host):
    indexer = host.indexer()
    indexer.cycle()
    indexer.cache_path(ARCHIVE_NAME).unlink()
    archive = host.fixture.transcripts / ARCHIVE_NAME
    data = bytearray(archive.read_bytes())
    data[-5] ^= 0xFF
    archive.write_bytes(bytes(data))

    with closing(host.store.connect()) as conn:
        with pytest.raises(LookupError, match="changed since it was indexed"):
            indexer.raw_line(conn, 1)
    assert not indexer.cache_path(ARCHIVE_NAME).exists()
    assert not list((host.state / "segments").glob(f"{ARCHIVE_NAME}.*.*"))


def test_a_stale_download_temporary_is_removed(host):
    indexer = host.indexer()
    indexer.cycle()
    segments = host.state / "segments"
    stale, fresh = segments / f"{ARCHIVE_NAME}.x.part", segments / f"{ARCHIVE_NAME}.y.tmp"
    stale.write_bytes(b"x")
    fresh.write_bytes(b"y")
    old = stale.stat().st_mtime - STALE_TEMP_SECONDS - 1
    os.utime(stale, (old, old))

    indexer.cycle()

    assert not stale.exists() and fresh.exists()
