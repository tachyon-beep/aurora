import gzip
import hashlib
import json
import os
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

import pytest

import proxy
from aurora_history.fixtures import ARCHIVE_NAME, LIVE_NAME, UNREADABLE_LINE, build_fixture
from aurora_history.indexer import Indexer
from aurora_history.records import entry_key
from aurora_history.sources import DirectorySource, SourceUnavailable
from aurora_history.store import Store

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
