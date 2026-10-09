import datetime
import hashlib
import http.client
import json
import math
import os
import socket
import threading
import time
import urllib.parse
from contextlib import closing, contextmanager

import pytest

from aurora_history import config
from aurora_history import server as history_server
from aurora_history.fixtures import ARCHIVE_NAME, NOTES, build_fixture
from aurora_history.indexer import Indexer
from aurora_history.records import FIELD_PAGE_CHARS
from aurora_history.server import HostRuntime, host_status, make_server, start_background
from aurora_history.sources import ConsoleSource, DirectorySource, SourceUnavailable
from aurora_history.store import Store
from aurora_history.summaries import DemoWriter, HttpWriter
from aurora_history.worker import Worker
from stage.data import parse_epoch
from tests.test_history_summaries import DAY, Clock

CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
    "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
)
TOKEN = "sekrit-token"
SUMMARY_URL = "http://model.invalid"


class Host:
    """One indexed fixture host with a store, an indexer and a summary worker."""

    def __init__(self, root, writer=None, enabled=True, n=1):
        self.fixture = build_fixture(root / "host")
        self.store = Store(root / "state" / "index.sqlite")
        source = DirectorySource(self.fixture.transcripts, self.fixture.telemetry)
        self.indexer = Indexer(self.store, source, root / "state" / "segments")
        self.clock = Clock(self.fixture.base_epoch + DAY)
        self.writer = writer if writer is not None else DemoWriter()
        settings = config.Settings(enabled=enabled, model="demo")
        self.worker = Worker(self.store, self.writer, settings, self.indexer.state, self.clock)
        self.n = n

    def index(self) -> int:
        result = self.indexer.cycle()
        assert result["error"] is None
        return result["revision"]

    def summarise(self) -> None:
        for _ in range(8):
            if self.worker.cycle()["ran"] == 0:
                return
        raise AssertionError("the worker did not settle within eight cycles")

    def runtime(self) -> HostRuntime:
        return HostRuntime(
            n=self.n,
            store=self.store,
            indexer=self.indexer,
            worker=self.worker,
            status={"status": "ok", "detail": None},
        )

    def key(self, seq: int) -> str:
        with closing(self.store.connect()) as conn:
            return conn.execute("SELECT key FROM entries WHERE seq = ?", (seq,)).fetchone()[0]

    def append(self, *lines: bytes) -> None:
        with open(self.fixture.transcripts / "agent_life_transcript.jsonl", "ab") as f:
            for line in lines:
                f.write(line + b"\n")


@contextmanager
def serving(runtimes: dict, worker_enabled: bool = True):
    server = make_server(0, runtimes, worker_enabled)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()


def request(server, path: str, method: str = "GET", host: str | None = None):
    """One request; host replaces the Host header, and "" sends none at all."""
    conn = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=30)
    try:
        if host == "":
            conn.putrequest(method, path, skip_host=True)
            conn.endheaders()
        else:
            conn.request(method, path, headers={"Host": host} if host else {})
        response = conn.getresponse()
        return response.status, dict(response.getheaders()), response.read()
    finally:
        conn.close()


def get(server, path: str, status: int = 200) -> dict:
    code, _, body = request(server, path)
    assert code == status, (path, code, body[:300])
    return json.loads(body)


def query(path: str, **params) -> str:
    return f"{path}?{urllib.parse.urlencode(params)}"


@pytest.fixture(scope="module")
def site(tmp_path_factory):
    """The indexed fixture with demo summaries, served read-only for the whole module."""
    host = Host(tmp_path_factory.mktemp("site"))
    host.index()
    host.summarise()
    with serving({1: host.runtime()}) as server:
        yield host, server


def _stamp(epoch: float) -> str:
    moment = datetime.datetime.fromtimestamp(epoch, datetime.timezone.utc)
    return moment.isoformat().replace("+00:00", "Z")


def _loop_line(
    epoch: float,
    n: int,
    reasoning: str = "",
    calls=(),
    messages=None,
    tools=("read_file",),
    ids=None,
) -> bytes:
    """A loop turn timed after the fixture's last entry, so it lands in the open life."""
    tool_calls = [
        {
            "id": ids[pos - 1] if ids else f"call_extra_{n}_{pos}",
            "type": "function",
            "function": {"name": name, "arguments": json.dumps(args)},
        }
        for pos, (name, args) in enumerate(calls, start=1)
    ]
    entry = {
        "timestamp": _stamp(epoch),
        "stream": "core",
        "request": {
            "model": "m",
            "messages": messages
            or [{"role": "system", "content": "s"}, {"role": "user", "content": f"u {n}"}],
            "tools": [{"type": "function", "function": {"name": t}} for t in tools],
        },
        "response": {
            "choices": [
                {
                    "index": 0,
                    "message": {
                        "role": "assistant",
                        "content": "",
                        "reasoning_content": reasoning,
                        "tool_calls": tool_calls,
                    },
                }
            ]
        },
    }
    return json.dumps(entry, ensure_ascii=False).encode("utf-8")


def _sub_line(epoch: float, n: int) -> bytes:
    entry = {
        "timestamp": _stamp(epoch),
        "stream": "core",
        "request": {"model": "m", "messages": [{"role": "user", "content": f"extra {n}"}]},
        "response": {"choices": [{"index": 0, "message": {"role": "assistant", "content": "x"}}]},
    }
    return json.dumps(entry).encode("utf-8")


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _walk(server, first: dict, direction: str) -> list[dict]:
    """Every item reached by paging from a first page, in stream order."""
    pages = [first["items"]]
    page = first
    edge = "has_later" if direction == "after" else "has_earlier"
    for _ in range(200):
        if not page[edge]:
            break
        cursor = page["items"][-1 if direction == "after" else 0]["cursor"]
        params = {"host": 1, "limit": 3, direction: cursor}
        page = get(server, query("/api/stream", **params))
        assert page["items"], "a page that reports more must return items"
        if direction == "after":
            pages.append(page["items"])
        else:
            pages.insert(0, page["items"])
    else:
        raise AssertionError("paging did not reach the end")
    return [item for items in pages for item in items]


def _turn(items: list[dict], life_ordinal: int, turn: int) -> dict:
    (found,) = [
        item
        for item in items
        if item["type"] == "turn" and item["life_ordinal"] == life_ordinal and item["turn"] == turn
    ]
    return found


def _all_items(server) -> list[dict]:
    return _walk(server, get(server, query("/api/stream", host=1, start=1, limit=3)), "after")


# Hosts, revisions and lives.


def test_hosts_and_revision(site):
    host, server = site

    hosts = get(server, "/api/hosts")
    assert hosts["worker"] == "on"
    (row,) = hosts["hosts"]
    assert row["n"] == 1 and row["label"] == "Host 1"
    assert row["status"] == "ok" and row["detail"] is None
    assert row["entries"] == 28 and row["revision"] == 1
    assert row["waiting_for_archive"] is False and row["indexing"] is False

    revision = get(server, query("/api/revision", host=1, since=1))
    assert revision == {
        "host": 1,
        "revision": 1,
        "changed": False,
        "boundaries_changed": False,
        "new_entries": 0,
    }


def test_revision_reports_new_entries_and_boundary_changes(tmp_path):
    host = Host(tmp_path)
    host.index()
    host.append(_sub_line(host.fixture.base_epoch + 7200, 1))
    host.index()
    with serving({1: host.runtime()}) as server:
        revision = get(server, query("/api/revision", host=1, since=1))
        assert revision["revision"] == 2 and revision["changed"] is True
        assert revision["new_entries"] == 1 and revision["boundaries_changed"] is False

        tombstones = host.fixture.telemetry / "work" / "tombstones"
        sorted(tombstones.iterdir())[-1].unlink()
        host.index()
        revision = get(server, query("/api/revision", host=1, since=2))
        assert revision["revision"] == 3 and revision["boundaries_changed"] is True
        assert revision["new_entries"] == 0


def test_lives_page_lists_empty_life_and_open_life(site):
    host, server = site

    page = get(server, query("/api/lives", host=1, start=1))

    assert page["host"] == 1 and page["revision"] == 1
    assert page["total"] == 5 and len(page["lives"]) == 5
    assert page["has_earlier"] is False and page["has_later"] is False
    assert page["unplaced"] == 3 and page["tombstones"] == 4
    assert page["undatable_tombstones"] == 0
    lives = {life["ordinal"]: life for life in page["lives"]}
    assert lives[1]["identity"] == "first" and lives[1]["ix"] == 0
    assert lives[3]["empty"] is True and lives[3]["summary_status"] == "no_entries"
    assert lives[3]["ending_kind"] == "harness" and lives[3]["turns"] == 0
    assert lives[3]["first_epoch"] is None and lives[3]["began_epoch"] is not None
    assert lives[5]["open"] is True and lives[5]["summary_status"] == "recording"
    assert lives[5]["ending_label"] is None and lives[5]["ending_kind"] is None
    assert lives[2]["inexact"] is True and lives[2]["subcalls"] == 1
    assert lives[2]["stream_requests"] == 1 and lives[2]["errors"] == 1
    for ordinal in (1, 2, 4):
        assert lives[ordinal]["summary_status"] == "available"
        assert lives[ordinal]["accomplishment"].startswith("Whether it accomplished")
        assert "summary" not in lives[ordinal]
    assert lives[3]["accomplishment"] is None and lives[5]["accomplishment"] is None


def test_lives_paging_and_summaries(site):
    host, server = site

    first = get(server, query("/api/lives", host=1, start=1, limit=2))
    assert [life["ordinal"] for life in first["lives"]] == [1, 2]
    assert first["has_earlier"] is False and first["has_later"] is True
    later = get(server, query("/api/lives", host=1, after=1, limit=2))
    assert [life["ordinal"] for life in later["lives"]] == [3, 4]
    earlier = get(server, query("/api/lives", host=1, before=4, limit=2))
    assert [life["ordinal"] for life in earlier["lives"]] == [3, 4]
    assert earlier["has_earlier"] is True and earlier["has_later"] is True
    around = get(server, query("/api/lives", host=1, around="first", limit=3))
    assert [life["ordinal"] for life in around["lives"]][0] == 1

    full = get(server, query("/api/lives", host=1, start=1, summaries=1))
    lives = {life["ordinal"]: life for life in full["lives"]}
    summary = lives[1]["summary"]
    assert summary["status"] == "available" and summary["activity"] == "idle"
    assert summary["version"]["template"] == "life-accomplishment/1"
    assert lives[5]["summary"]["status"] == "recording"

    assert get(server, query("/api/lives", host=1, around="after:nope"), 404) == {
        "error": "life_not_found"
    }


def test_turns_list_attempts_and_rows_between_turns(site):
    host, server = site
    identity = get(server, query("/api/lives", host=1, start=1))["lives"][1]["identity"]

    page = get(server, query("/api/turns", host=1, life=identity))

    assert page["life"] == identity and page["has_later"] is False
    rows = page["rows"]
    assert [row["seq"] for row in rows] == [7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 19, 21]
    by_seq = {row["seq"]: row for row in rows}
    assert by_seq[11]["kind"] == "subcall" and by_seq[11]["turn"] is None
    assert by_seq[15]["kind"] == "stream"
    assert by_seq[12]["kind"] == "attempt" and by_seq[12]["outcome"] == "HTTP 429"
    assert (by_seq[12]["turn"], by_seq[12]["attempt"], by_seq[12]["attempt_count"]) == (5, 1, 2)
    assert by_seq[13]["kind"] == "turn" and by_seq[13]["attempt"] == 2
    assert by_seq[16]["label"] == "write_file, validate" and by_seq[16]["self_edit"] is True
    assert by_seq[7]["label"] == "list_dir" and by_seq[7]["outcome"] == "Reply recorded"

    first = get(server, query("/api/turns", host=1, life=identity, limit=4))
    assert len(first["rows"]) == 4 and first["has_later"] is True
    assert first["has_earlier"] is False
    rest = get(server, query("/api/turns", host=1, life=identity, after=first["rows"][-1]["seq"]))
    assert [row["seq"] for row in first["rows"] + rest["rows"]] == [row["seq"] for row in rows]
    assert rest["has_earlier"] is True and rest["has_later"] is False


def test_turns_around_an_entry_is_a_window_centred_on_its_row(site):
    host, server = site
    lives = get(server, query("/api/lives", host=1, start=1))["lives"]
    identity = lives[1]["identity"]
    rows = get(server, query("/api/turns", host=1, life=identity))["rows"]
    assert len(rows) == 12

    def around(index: int, **params) -> dict:
        key = rows[index]["key"]
        return get(server, query("/api/turns", host=1, life=identity, around=key, **params))

    middle = around(6, limit=5)
    assert middle["life"] == identity and middle["revision"] == 1
    assert middle["rows"] == rows[4:9]
    assert middle["has_earlier"] is True and middle["has_later"] is True
    even = around(6, limit=4)
    assert even["rows"] == rows[5:9]
    start = around(1, limit=5)
    assert start["rows"] == rows[0:5]
    assert start["has_earlier"] is False and start["has_later"] is True
    end = around(11, limit=5)
    assert end["rows"] == rows[7:12]
    assert end["has_earlier"] is True and end["has_later"] is False
    whole = around(6)
    assert whole["rows"] == rows
    assert whole["has_earlier"] is False and whole["has_later"] is False
    alone = around(3, limit=1)
    assert alone["rows"] == [rows[3]]
    assert alone["has_earlier"] is True and alone["has_later"] is True

    other = get(server, query("/api/turns", host=1, life=lives[0]["identity"]))["rows"][0]["key"]
    missing = query("/api/turns", host=1, life=identity, around=other)
    assert get(server, missing, 404) == {"error": "entry_not_found"}
    get(server, query("/api/turns", host=1, life=identity, around="0" * 64), 404)
    get(server, query("/api/turns", host=1, life=identity, around="not-a-key"), 400)


def test_turns_before_a_sequence_mirrors_after(site):
    host, server = site
    identity = get(server, query("/api/lives", host=1, start=1))["lives"][1]["identity"]
    rows = get(server, query("/api/turns", host=1, life=identity))["rows"]
    seqs = [row["seq"] for row in rows]

    page = get(server, query("/api/turns", host=1, life=identity, before=seqs[6], limit=3))
    assert page["rows"] == rows[3:6]
    assert page["has_earlier"] is True and page["has_later"] is True
    head = get(server, query("/api/turns", host=1, life=identity, before=seqs[2], limit=5))
    assert head["rows"] == rows[0:2]
    assert head["has_earlier"] is False and head["has_later"] is True

    walked, before = [], seqs[-1] + 1
    for _ in range(20):
        page = get(server, query("/api/turns", host=1, life=identity, before=before, limit=5))
        walked = page["rows"] + walked
        if not page["has_earlier"]:
            break
        before = page["rows"][0]["seq"]
    assert walked == rows
    last = get(server, query("/api/turns", host=1, life=identity, before=seqs[-1] + 1, limit=5))
    assert last["has_later"] is False


# The stream.


def test_stream_start_reads_across_life_boundary(site):
    host, server = site

    page = get(server, query("/api/stream", host=1, start=1))

    types = [item["type"] for item in page["items"]]
    assert types[:8] == ["life_start"] + ["turn"] * 6 + ["life_end"]
    assert types[8] == "life_start"
    assert page["items"][0]["cursor"] == "0.0.0"
    assert page["items"][1]["cursor"] == "0.1.1"
    assert page["items"][7]["cursor"] == "0.2.0"
    assert page["has_earlier"] is False and page["missing"] is False
    end = page["items"][7]
    assert end["tombstone"]["ending_kind"] == "declared"
    assert end["tombstone"]["note"] == NOTES[1]
    assert end["tombstone"]["label"] == end["life"]["ending_label"]
    assert end["gap_seconds"] == pytest.approx(10.0)
    start = page["items"][0]
    assert start["summary"]["status"] == "available"
    assert start["life"]["ordinal"] == 1


def test_stream_life_without_entries_has_start_and_end_only(site):
    host, server = site

    items = _all_items(server)

    starts = [i for i, item in enumerate(items) if item["type"] == "life_start"]
    third = items[starts[2] : starts[3]]
    assert [item["type"] for item in third] == ["life_start", "life_end"]
    assert third[0]["summary"]["status"] == "no_entries"
    assert third[1]["tombstone"]["ending_kind"] == "harness"
    assert third[1]["gap_seconds"] == pytest.approx(10.0)
    assert items[starts[2] - 1]["gap_seconds"] is None
    assert items[-1]["type"] == "row" and items[-1]["kind"] == "subcall"
    assert [item["type"] for item in items].count("life_end") == 4


def test_stream_turn_has_three_lanes_and_actions(site):
    host, server = site
    items = _all_items(server)

    turn = _turn(items, 2, 7)

    assert turn["key"] == host.key(16) and turn["seq"] == 16
    assert turn["reasoning"]["text"] == "Return the count as text, then validate."
    assert turn["reasoning"]["pages"] == 1 and turn["output"] is None
    assert turn["outcome"] == "Reply recorded" and turn["self_edits"] == 1
    assert [action["name"] for action in turn["actions"]] == ["write_file", "validate"]
    write, validate = turn["actions"]
    assert write["id"] == f"{host.key(16)}:call:1" and write["call_id"] == "call_2_7_1"
    assert write["arg"] == "replace line 427" and write["self_edit"] is True
    assert write["edit"] == {"kind": "line", "added": 1, "removed": 1}
    assert write["result"]["state"] == "paired"
    assert write["result"]["line"].startswith("Changed line 427:")
    assert (write["result"]["turn"], write["result"]["life_ordinal"]) == (8, 2)
    assert write["result"]["key"] == host.key(19)
    assert validate["result"]["line"] == "agent.py: no syntax errors"
    assert validate["edit"] is None and validate["arg"] == "agent.py"

    unanswered = _turn(items, 2, 2)
    assert unanswered["actions"][0]["result"] == {
        "state": "none",
        "turn": None,
        "life_ordinal": None,
        "key": None,
        "line": None,
    }


def test_refused_attempt_is_inside_its_turn(site):
    host, server = site
    items = _all_items(server)

    turn = _turn(items, 2, 5)

    assert turn["attempt"] == 2 and turn["attempt_count"] == 2
    (refused,) = turn["refused"]
    assert refused["outcome"] == "HTTP 429" and refused["attempt"] == 1
    assert refused["key"] == host.key(12) and refused["error"] == "Rate limit exceeded"
    assert turn["input"]["identical_to_attempt"] == 1 and turn["input"]["new"] == 0
    assert host.key(12) not in [item.get("key") for item in items]


def test_first_loop_entry_of_a_life_observes_its_whole_window(site):
    host, server = site
    items = _all_items(server)

    assert _turn(items, 2, 1)["input"] == {"new": 2, "sent": 2, "identical_to_attempt": None}
    assert _turn(items, 5, 1)["input"]["new"] == 3
    assert _turn(items, 2, 2)["input"]["new"] == 1

    details = get(server, query("/api/entry", host=1, key=host.key(26)))
    assert details["input"]["new"] == 3 and details["input"]["prev_sent"] is None
    roles = [message["role"] for message in details["input"]["messages"]]
    assert roles == ["system", "user", "tool"]


def test_entry_link_to_archived_entry_resolves(site):
    host, server = site
    key = host.key(4)

    page = get(server, query("/api/stream", host=1, entry=key))

    assert page["missing"] is False and page["target"] == "0.1.4"
    assert page["target_attempt"] is None
    (target,) = [item for item in page["items"] if item["cursor"] == page["target"]]
    assert target["key"] == key and target["turn"] == 4
    details = get(server, query("/api/entry", host=1, key=key))
    assert details["segment"] == "agent_life_transcript-20260928_120000.jsonl.gz"
    assert details["line"] == 4 and details["life_ordinal"] == 1 and details["turn"] == 4
    raw = get(server, query("/api/field", host=1, key=key, field="raw"))
    assert _sha(raw["text"].encode("utf-8")) == key


def test_entry_link_to_refused_attempt_targets_its_turn(site):
    host, server = site

    page = get(server, query("/api/stream", host=1, entry=host.key(12)))

    assert page["target"] == "1.1.13" and page["target_attempt"] == host.key(12)
    cursors = [item["cursor"] for item in page["items"]]
    assert "1.1.13" in cursors and "1.1.12" not in cursors


def test_result_across_life_boundary_is_unmatched(site):
    host, server = site
    call = host.fixture.facts["cross_life_call"]

    details = get(server, query("/api/entry", host=1, key=call["key"]))

    result = details["actions"][call["pos"] - 1]["result"]
    assert result == {
        "state": "unmatched",
        "turn": None,
        "life_ordinal": None,
        "key": None,
        "line": None,
    }
    preview = get(server, query("/api/preview", host=1, key=call["key"], call=call["pos"]))
    assert preview["result"]["state"] == "unmatched" and preview["result"]["text"] is None
    get(server, query("/api/field", host=1, key=call["key"], field="result:1"), 404)


def test_paging_after_and_before_are_contiguous(site):
    host, server = site
    turn_keys = [host.key(seq) for seq in (1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 13, 14, 16, 19, 21)]
    turn_keys += [host.key(seq) for seq in range(22, 29)]

    forward = _all_items(server)
    latest = get(server, query("/api/stream", host=1, latest=1, limit=3))
    backward = _walk(server, latest, "before")

    assert [item["key"] for item in forward if item["type"] == "turn"] == turn_keys
    assert [item["key"] for item in backward if item["type"] == "turn"] == turn_keys
    cursors = [item["cursor"] for item in forward]
    assert len(cursors) == len(set(cursors))
    triples = [tuple(int(part) for part in cursor.split(".")) for cursor in cursors]
    assert triples == sorted(triples)
    assert [item["cursor"] for item in backward] == cursors[: len(backward)]
    assert latest["target"] == "4.1.28"


def test_stream_page_completes_the_turn_in_progress(site):
    host, server = site

    page = get(server, query("/api/stream", host=1, after="1.1.11", limit=1))
    assert [item["cursor"] for item in page["items"]] == ["1.1.13"]
    assert page["has_earlier"] is True and page["has_later"] is True

    before = get(server, query("/api/stream", host=1, before="1.1.13", limit=1))
    assert [item["cursor"] for item in before["items"]] == ["1.1.11"]


def test_stream_page_emits_at_most_twenty_life_blocks(tmp_path):
    host = Host(tmp_path)
    tombstones = host.fixture.telemetry / "work" / "tombstones"
    for n in range(25):
        epoch = host.fixture.base_epoch + 7200 + 60 * n
        moment = datetime.datetime.fromtimestamp(epoch, datetime.timezone.utc)
        path = tombstones / f"incarnation-{moment.strftime('%Y%m%d_%H%M%S_%f')}-{500 + n}.txt"
        path.write_text(f"Ended after waiting {n}.", encoding="utf-8")
        os.utime(path, (epoch, epoch))
    host.index()
    with serving({1: host.runtime()}) as server:
        assert get(server, query("/api/lives", host=1, start=1))["total"] == 30
        page = get(server, query("/api/stream", host=1, after="4.0.0", limit=200))
        blocks = [item for item in page["items"] if item["type"] in ("life_start", "life_end")]
        assert len(blocks) == 20 and page["has_later"] is True
        rest = get(server, query("/api/stream", host=1, after=page["items"][-1]["cursor"]))
        assert rest["items"][0]["type"] in ("life_start", "life_end")


def test_stream_life_and_unplaced_targets(site):
    host, server = site
    lives = get(server, query("/api/lives", host=1, start=1))["lives"]

    start = get(server, query("/api/stream", host=1, life=lives[3]["identity"]))
    assert start["target"] == "3.0.0" and start["missing"] is False
    end = get(server, query("/api/stream", host=1, life=lives[3]["identity"], at="end"))
    assert end["target"] == "3.2.0"
    open_end = get(server, query("/api/stream", host=1, life=lives[4]["identity"], at="end"))
    assert open_end["target"] == "4.1.28"

    unplaced = get(server, query("/api/stream", host=1, unplaced=1))
    assert unplaced["target"] == "5.0.0"
    items = {item["cursor"]: item for item in unplaced["items"]}
    assert items["5.0.0"] == {"type": "unplaced_start", "cursor": "5.0.0", "count": 3}
    assert items["5.1.17"]["kind"] == "unreadable"
    assert items["5.1.17"]["outcome"] == "Unreadable entry"
    assert items["5.1.17"]["life"] is None and items["5.1.17"]["epoch"] is None
    assert items["5.1.18"]["key"] == host.key(17) + "~2"
    assert items["5.1.20"]["kind"] == "subcall" and items["5.1.20"]["reply_chars"] == 1
    assert items["5.1.20"]["prompt"].startswith("How many words")
    assert unplaced["has_later"] is False


def test_missing_entry_reports_missing(site):
    host, server = site
    empty = {
        "items": [],
        "has_earlier": False,
        "has_later": False,
        "target": None,
        "target_attempt": None,
        "missing": True,
    }

    for params in ({"entry": "0" * 64}, {"life": "after:incarnation-x.txt"}):
        page = get(server, query("/api/stream", host=1, **params))
        assert {k: v for k, v in page.items() if k not in ("host", "revision")} == empty
    assert get(server, query("/api/entry", host=1, key="0" * 64), 404) == {
        "error": "entry_not_found"
    }
    get(server, query("/api/stream", host=1, entry="not-a-key"), 400)


def _refused_line(epoch: float, n: int) -> bytes:
    """A loop request the model refused, timed after the fixture's last entry."""
    entry = {
        "timestamp": _stamp(epoch),
        "stream": "core",
        "request": {
            "model": "m",
            "messages": [{"role": "system", "content": "s"}, {"role": "user", "content": f"u {n}"}],
            "tools": [{"type": "function", "function": {"name": "read_file"}}],
        },
        "response": {"error": {"message": "Rate limit exceeded", "code": 429}},
    }
    return json.dumps(entry).encode("utf-8")


def test_stream_bounds_retry_metadata_and_preserves_links_to_omitted_attempts(tmp_path):
    import tracemalloc

    from aurora_history.views_stream import REFUSED_ROWS_MAX

    host = Host(tmp_path)
    host.index()
    first = _max_seq(host) + 1
    epoch = host.fixture.base_epoch + 10 * DAY
    lines = []
    for index in range(REFUSED_ROWS_MAX + 5):
        entry = json.loads(_refused_line(epoch + index, index))
        entry["request"]["tools"][0]["function"]["name"] = "x" * 65_536
        entry["response"]["error"]["message"] = "😀" * 1000
        lines.append(json.dumps(entry).encode())
    host.append(*lines, _loop_line(epoch + len(lines), len(lines)))
    host.index()
    with serving({1: host.runtime()}) as server:
        tracemalloc.start()
        try:
            page = get(server, query("/api/stream", host=1, latest=1, limit=1))
            _current, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        (turn,) = [item for item in page["items"] if item["type"] == "turn"]
        assert len(turn["refused"]) == REFUSED_ROWS_MAX
        assert turn["refused_omitted"] == 5
        assert turn["attempt_count"] == REFUSED_ROWS_MAX + 6
        assert peak < 4_000_000
        assert all(len(row["error"]) <= 300 for row in turn["refused"])
        target = host.key(first)
        named = get(server, query("/api/stream", host=1, entry=target, limit=1))
        (target_turn,) = [item for item in named["items"] if item["type"] == "turn"]
        assert named["target_attempt"] == target
        assert target in [row["key"] for row in target_turn["refused"]]
        assert len(target_turn["refused"]) <= REFUSED_ROWS_MAX + 1
        assert target_turn["refused_omitted"] == 4


def _untimed_line(n: int) -> bytes:
    entry = {
        "stream": "core",
        "request": {"model": "m", "messages": [{"role": "user", "content": f"untimed {n}"}]},
        "response": {"choices": [{"index": 0, "message": {"role": "assistant", "content": "x"}}]},
    }
    return json.dumps(entry).encode("utf-8")


def _pinned_reading(server, rev: int) -> dict:
    """Everything a reader pinned to rev reads: every life, the whole stream, each life's
    navigator rows, every entry's details, every turn found by number, and coverage."""

    def at(path: str, **params) -> dict:
        return get(server, query(path, host=1, rev=rev, **params))

    lives = at("/api/lives", start=1, summaries=1)
    page = at("/api/stream", start=1, limit=7)
    items = list(page["items"])
    while page["has_later"]:
        page = at("/api/stream", after=page["items"][-1]["cursor"], limit=7)
        items += page["items"]
    rows = {life["identity"]: at("/api/turns", life=life["identity"]) for life in lives["lives"]}
    keys = [row["key"] for page in rows.values() for row in page["rows"]]
    finds = {
        f"{life['identity']}#{turn}": at("/api/find", **{"in": life["identity"]}, turn=turn)
        for life in lives["lives"]
        for turn in range(1, life["turns"] + 2)
    }
    return {
        "lives": lives,
        "items": items,
        "rows": rows,
        "entries": {key: at("/api/entry", key=key) for key in keys},
        "previews": {key: at("/api/preview", key=key) for key in keys},
        "finds": finds,
        "coverage": at("/api/coverage"),
        "latest": at("/api/stream", latest=1),
        "unplaced": at("/api/stream", unplaced=1),
    }


def test_pinned_revision_reads_the_same_while_the_host_records(tmp_path):
    """A reader keeps its revision after ten appends and ten cycles: every view it reads is
    what it read when the revision was new, including a revision that ended on a refused
    attempt whose reply arrived later, an ended life that gained an entry, and an untimed
    entry that marks the lives beside it inexact."""
    host = Host(tmp_path)
    host.index()
    host.summarise()
    t = host.fixture.base_epoch + 7200
    with serving({1: host.runtime()}) as server:
        ended = get(server, query("/api/lives", host=1, start=1))["lives"][1]
        inside = (ended["first_epoch"] + ended["last_epoch"]) / 2
        lines = [
            _loop_line(t + 1, 1),
            _refused_line(t + 2, 2),
            _loop_line(t + 3, 3),
            _sub_line(inside, 4),
            _untimed_line(5),
            _loop_line(t + 6, 6),
            _refused_line(t + 7, 7),
            _sub_line(t + 8, 8),
            _loop_line(t + 9, 9),
            _sub_line(t + 10, 10),
        ]
        pinned = {1: _pinned_reading(server, 1)}
        for rev, line in enumerate(lines, start=2):
            host.append(line)
            assert host.index() == rev
            if rev in (3, 8, 9):
                pinned[rev] = _pinned_reading(server, rev)

        with closing(host.store.connect()) as conn:
            assert host.store.revisions_kept(conn) == [9, 10, 11]
        for rev, reading in pinned.items():
            assert _pinned_reading(server, rev) == reading, rev
        newest = get(server, query("/api/lives", host=1, start=1))["lives"]
        assert newest[1]["subcalls"] == ended["subcalls"] + 1
        assert _pinned_reading(server, 1)["lives"]["lives"][1]["subcalls"] == ended["subcalls"]


def test_refused_attempt_at_a_revisions_end_stays_its_own_final_attempt(tmp_path):
    host = Host(tmp_path)
    host.index()
    t = host.fixture.base_epoch + 7200
    host.append(_loop_line(t + 1, 1), _refused_line(t + 2, 2))
    rev = host.index()
    refused = host.key(_max_seq(host))
    host.append(_loop_line(t + 3, 3))
    host.index()
    replied = host.key(_max_seq(host))
    for n in range(3):
        host.append(_sub_line(t + 4 + n, n))
        host.index()

    with serving({1: host.runtime()}) as server:
        with closing(host.store.connect()) as conn:
            assert rev not in host.store.revisions_kept(conn)
        old = get(server, query("/api/stream", host=1, rev=rev, entry=refused))
        (turn,) = [item for item in old["items"] if item.get("key") == refused]
        assert old["target"] == turn["cursor"] and old["target_attempt"] is None
        assert turn["type"] == "turn" and turn["outcome"] == "HTTP 429"
        assert (turn["attempt"], turn["attempt_count"], turn["refused"]) == (1, 1, [])
        identity = turn["life"]
        rows = get(server, query("/api/turns", host=1, rev=rev, life=identity))["rows"]
        assert rows[-1]["key"] == refused and rows[-1]["kind"] == "turn"
        assert rows[-1]["attempt_count"] == 1
        found = get(
            server, query("/api/find", host=1, rev=rev, turn=turn["turn"], **{"in": identity})
        )
        assert found["key"] == refused
        entry = get(server, query("/api/entry", host=1, rev=rev, key=refused))
        assert (entry["turn"], entry["attempt"], entry["attempt_count"]) == (turn["turn"], 1, 1)

        new = get(server, query("/api/stream", host=1, entry=refused))
        (now,) = [item for item in new["items"] if item.get("key") == replied]
        assert new["target_attempt"] == refused and now["turn"] == turn["turn"]
        assert now["attempt_count"] == 2 and [r["key"] for r in now["refused"]] == [refused]


def _max_seq(host) -> int:
    with closing(host.store.connect()) as conn:
        return conn.execute("SELECT MAX(seq) FROM entries").fetchone()[0]


def test_life_whose_first_loop_entry_came_after_the_pinned_revision(tmp_path):
    """An ended life that held only a sub-call at the pinned revision and gained its first
    loop entries later still reads, at that revision, as a life with no turns."""
    host = Host(tmp_path)
    host.index()
    with serving({1: host.runtime()}) as server:
        empty = get(server, query("/api/lives", host=1, start=1))["lives"][2]
        assert empty["empty"] is True and empty["ending_label"] is not None
        inside = empty["began_epoch"] + 1
        host.append(_sub_line(inside, 1))
        rev = host.index()
        subcall = host.key(_max_seq(host))
        reading = _pinned_reading(server, rev)
        host.append(_loop_line(inside + 1, 2, calls=[("list_dir", {"path": "."})]))
        host.index()
        first_loop = host.key(_max_seq(host))
        host.append(_loop_line(inside + 2, 3))
        host.index()
        host.append(_sub_line(host.fixture.base_epoch + 7200, 4))
        host.index()

        with closing(host.store.connect()) as conn:
            assert rev not in host.store.revisions_kept(conn)
        assert _pinned_reading(server, rev) == reading
        life = reading["lives"]["lives"][2]
        assert (life["turns"], life["subcalls"], life["empty"]) == (0, 1, False)
        assert [row["key"] for row in reading["rows"][life["identity"]]["rows"]] == [subcall]
        assert reading["finds"][f"{life['identity']}#1"]["key"] is None
        get(server, query("/api/entry", host=1, rev=rev, key=first_loop), 404)

        newest = get(server, query("/api/lives", host=1, start=1))["lives"][2]
        assert (newest["turns"], newest["subcalls"]) == (2, 1)
        opened = get(server, query("/api/stream", host=1, entry=first_loop))
        (turn,) = [item for item in opened["items"] if item.get("key") == first_loop]
        assert turn["turn"] == 1 and turn["input"]["sent"] == 2


def test_revision_before_a_tombstone_change_becomes_unavailable(tmp_path):
    """Only a tombstone change makes a revision unrestorable: once no stored revision shares
    its tombstone manifest it answers 409, while later revisions that share one still read."""
    host = Host(tmp_path)
    host.index()
    with serving({1: host.runtime()}) as server:
        tombstones = host.fixture.telemetry / "work" / "tombstones"
        sorted(tombstones.iterdir())[-1].unlink()
        assert host.index() == 2
        assert get(server, query("/api/lives", host=1, rev=1))["revision"] == 1
        for n in range(3):
            host.append(_sub_line(host.fixture.base_epoch + 7200 + n, n))
            host.index()

        for route in ("/api/lives", "/api/stream", "/api/coverage"):
            refused = get(server, query(route, host=1, rev=1), 409)
            assert refused == {"error": "revision_unavailable", "revision": 5}
        life = get(server, query("/api/lives", host=1, start=1))["lives"][0]["identity"]
        get(server, query("/api/turns", host=1, rev=1, life=life), 409)
        assert get(server, query("/api/lives", host=1, rev=2))["revision"] == 2
        assert get(server, query("/api/lives", host=1, rev=9), 409)["revision"] == 5


def test_field_pages_and_download_preserve_unicode(tmp_path):
    host = Host(tmp_path)
    host.index()
    reasoning = "Größe 漢字 😀 naïve café — ünïcødé.\n" * 40_000
    assert len(reasoning.encode("utf-8")) > 2**20
    line = _loop_line(host.fixture.base_epoch + 7200, 1, reasoning=reasoning)
    host.append(line)
    host.index()
    key = _sha(line)
    with serving({1: host.runtime()}) as server:
        first = get(server, query("/api/field", host=1, key=key, field="reasoning"))
        assert first["chars"] == len(reasoning) and first["page"] == 1
        assert first["pages"] == math.ceil(len(reasoning) / FIELD_PAGE_CHARS)
        assert first["field"] == "reasoning"
        text = [first["text"]]
        for n in range(2, first["pages"] + 1):
            text.append(
                get(server, query("/api/field", host=1, key=key, field="reasoning", page=n))["text"]
            )
        assert "".join(text) == reasoning

        status, headers, body = request(
            server, query("/api/download", host=1, key=key, field="reasoning")
        )
        assert status == 200 and body.decode("utf-8") == reasoning
        assert headers["Content-Type"] == "text/plain; charset=utf-8"
        assert headers["Content-Disposition"].startswith("attachment;")

        page = get(server, query("/api/stream", host=1, entry=key))
        (turn,) = [item for item in page["items"] if item.get("key") == key]
        assert turn["reasoning"]["chars"] == len(reasoning)
        assert turn["reasoning"]["text"] == reasoning[:FIELD_PAGE_CHARS]


def test_fields_of_an_entry(site):
    host, server = site
    key = host.key(16)

    args = get(server, query("/api/field", host=1, key=key, field="args:1"))
    assert json.loads(args["text"])["line_number"] == 427
    result = get(server, query("/api/field", host=1, key=key, field="result:2"))
    assert result["text"] == "agent.py: no syntax errors"
    request_text = get(server, query("/api/field", host=1, key=key, field="request"))["text"]
    assert json.loads(request_text)["messages"][0]["role"] == "system"
    assert "\n  " in request_text
    message = get(server, query("/api/field", host=1, key=host.key(19), field="input:14"))
    assert message["text"].startswith("Changed line 427:")
    get(server, query("/api/field", host=1, key=key, field="output"), 404)
    get(server, query("/api/field", host=1, key=key, field="args:9"), 404)
    get(server, query("/api/field", host=1, key=key, field="bogus"), 400)
    get(server, query("/api/field", host=1, key=key, field="reasoning", page=0), 400)


# Entry details, previews and comparisons.


def test_entry_details_report_tools_change_and_input(site):
    host, server = site

    details = get(server, query("/api/entry", host=1, key=host.key(10)))

    assert details["kind"] == "loop" and details["stream"] == "core"
    assert details["life_ordinal"] == 2 and details["turn"] == 4
    assert details["tools_change"] == {"added": ["count_words"], "removed": []}
    assert details["request"]["messages"] == 7
    assert "count_words" in details["request"]["tools"]
    assert details["input"]["new"] == 1 and details["input"]["prev_sent"] == 5
    (message,) = details["input"]["messages"]
    assert message["role"] == "tool" and message["status"] == "new"
    assert message["text"].startswith("Successfully migrated")
    assert message["chars"] == len(message["text"]) and message["first_text"] is None
    assert details["compact_discards"] == []
    assert details["usage"]["total_tokens"] > 0

    first = get(server, query("/api/entry", host=1, key=host.key(1)))
    assert first["tools_change"] is None

    sub = get(server, query("/api/entry", host=1, key=host.key(11)))
    assert sub["kind"] == "subcall" and sub["turn"] is None and sub["actions"] == []
    assert sub["input"]["new"] == 2 and sub["tools_change"] is None

    unreadable = get(server, query("/api/entry", host=1, key=host.key(17)))
    assert unreadable["kind"] == "unreadable" and unreadable["life"] is None
    assert unreadable["input"] is None


def test_preview_bounds_arguments_and_result(site):
    host, server = site

    preview = get(server, query("/api/preview", host=1, key=host.key(4), call=1))

    recorded = json.dumps(
        {
            "mode": "replace",
            "line_number": 425,
            "text": "def count_words(text: str) -> str:",
            "indent_spaces": 0,
        }
    )
    assert preview["name"] == "write_file"
    assert preview["args"] == {
        "text": recorded,
        "lines_shown": 1,
        "lines_total": 1,
        "chars": len(recorded),
    }
    assert preview["edit"] == {"kind": "line", "added": 1, "removed": 1, "against": None}
    assert preview["result"]["state"] == "paired" and preview["result"]["turn"] == 5
    assert preview["result"]["text"].startswith("Changed line 425:")

    entry = get(server, query("/api/preview", host=1, key=host.key(12)))
    assert entry["kind"] == "loop" and entry["outcome"] == "HTTP 429"
    assert entry["reasoning"] is None and entry["reply"] is None
    turn = get(server, query("/api/preview", host=1, key=host.key(1)))
    assert turn["reasoning"]["text"] == "Start by listing the working directory."
    sub = get(server, query("/api/preview", host=1, key=host.key(15)))
    assert sub["kind"] == "stream" and sub["prompt"]["text"].startswith("List three")
    assert sub["reply"]["text"] == "the, and, of"
    get(server, query("/api/preview", host=1, key=host.key(4), call=2), 404)


def test_large_arguments_preview_is_bounded(tmp_path):
    host = Host(tmp_path)
    host.index()
    source = "\n".join(f"line {n}" for n in range(400)) + "\n"
    first = _loop_line(
        host.fixture.base_epoch + 7200,
        1,
        calls=[("write_file", {"path": "agent.py", "content": source})],
        tools=("write_file",),
    )
    changed = source.replace("line 7\n", "line seven\n") + "line 400\n"
    second = _loop_line(
        host.fixture.base_epoch + 7220,
        2,
        calls=[("write_file", {"path": "agent.py", "content": changed})],
        tools=("write_file",),
    )
    host.append(first, second)
    host.index()
    with serving({1: host.runtime()}) as server:
        preview = get(server, query("/api/preview", host=1, key=_sha(second), call=1))
        lines = preview["args"]["text"].split("\n")
        assert lines[0] == "path: agent.py"
        assert lines[1:] == [
            "line 0",
            "line 1",
            "line 2",
            "line 3",
            "line 4",
            "line 5",
            "line 6",
            "line seven",
            "line 8",
            "line 9",
            "line 10",
            "line 11",
        ]
        assert preview["args"]["lines_shown"] == 12 and preview["args"]["lines_total"] == 401
        assert preview["args"]["chars"] == len(json.dumps({"path": "agent.py", "content": changed}))
        assert preview["edit"]["kind"] == "source"
        assert (preview["edit"]["added"], preview["edit"]["removed"]) == (2, 1)
        assert preview["edit"]["against"] == {"key": _sha(first), "life_ordinal": 5, "turn": 4}

        compare = get(server, query("/api/compare", host=1, key=_sha(second), call=1))
        assert compare["against"] == {"key": _sha(first), "life_ordinal": 5, "turn": 4}
        assert "-line 7" in compare["diff"] and "+line seven" in compare["diff"]
        assert "+line 400" in compare["diff"]
        earliest = get(server, query("/api/compare", host=1, key=_sha(first), call=1))
        assert earliest == {"host": 1, "revision": 2, "against": None, "diff": ""}
        get(server, query("/api/compare", host=1, key=host.key(4), call=1), 400)


def test_compact_discards_are_listed_for_later_entries(tmp_path):
    host = Host(tmp_path)
    host.index()
    epoch = host.fixture.base_epoch + 7200
    discard = _loop_line(epoch, 1, calls=[("compact", {"discard": True})], tools=("compact",))
    keep = _loop_line(epoch + 20, 2, calls=[("compact", {"discard": False})], tools=("compact",))
    after = _loop_line(epoch + 40, 3, tools=("compact", "count_words"))
    host.append(discard, keep, after)
    host.index()
    with serving({1: host.runtime()}) as server:
        details = get(server, query("/api/entry", host=1, key=_sha(after)))
        assert details["compact_discards"] == [{"key": _sha(discard), "turn": 4, "pos": 1}]
        assert details["tools_change"] == {"added": ["count_words"], "removed": []}


# Finding lives and turns, coverage.


def test_find_life_by_ordinal_label_and_date(site):
    host, server = site
    lives = get(server, query("/api/lives", host=1, start=1))["lives"]

    for text in ("2", "Life 2", "life 002"):
        found = get(server, query("/api/find", host=1, life=text))["candidates"]
        assert [life["ordinal"] for life in found] == [2]
    label = lives[3]["ending_label"]
    found = get(server, query("/api/find", host=1, life=label))["candidates"]
    assert [life["ordinal"] for life in found] == [4]
    found = get(server, query("/api/find", host=1, life="2026-09-28"))["candidates"]
    assert [life["ordinal"] for life in found] == [1, 2, 4, 5]
    assert get(server, query("/api/find", host=1, life="2026-09-29"))["candidates"] == []
    assert get(server, query("/api/find", host=1, life="Life 99"))["candidates"] == []
    get(server, query("/api/find", host=1, life=""), 400)


def test_find_turn_returns_final_attempt(site):
    host, server = site
    identity = get(server, query("/api/lives", host=1, start=1))["lives"][1]["identity"]

    found = get(server, query("/api/find", host=1, **{"in": identity, "turn": 5}))
    assert found["key"] == host.key(13)
    assert get(server, query("/api/find", host=1, **{"in": identity, "turn": 99}))["key"] is None
    get(server, query("/api/find", host=1, **{"in": identity, "turn": "x"}), 400)


def test_coverage_counts_ended_lives(site):
    host, server = site

    coverage = get(server, query("/api/coverage", host=1))

    assert coverage == {
        "host": 1,
        "revision": 1,
        "ended": 3,
        "with_summary": 3,
        "partial": 0,
        "older": 0,
        "no_entries": 1,
        "unplaced": 3,
        "worker": "on",
    }


# HTTP handling.


def test_security_headers_and_loopback_bind(site):
    host, server = site

    assert server.server_address[0] == "127.0.0.1"
    for path in ("/api/hosts", "/api/nothing", query("/api/lives", host=7), "/static/x.js"):
        status, headers, _ = request(server, path)
        assert headers["Content-Security-Policy"] == CSP
        assert headers["X-Content-Type-Options"] == "nosniff"
        assert headers["Referrer-Policy"] == "no-referrer"
    _, headers, _ = request(server, "/api/hosts")
    assert headers["Cache-Control"] == "no-store"
    assert headers["Content-Type"].startswith("application/json")


def test_http_errors_methods_and_static_allow_list(site):
    host, server = site

    assert get(server, query("/api/lives", host=7), 404) == {"error": "host_unavailable"}
    assert get(server, query("/api/lives", host="x"), 400)["error"] == "bad_request"
    for number in (0, -1, 2, 99):
        assert get(server, query("/api/lives", host=number), 404) == {"error": "host_unavailable"}
        download = query("/api/download", host=number, key="0" * 64, field="raw")
        assert request(server, download)[0] == 404
    get(server, query("/api/lives", host=""), 400)
    get(server, query("/api/lives", host="1.5"), 400)
    get(server, "/api/lives", 400)
    get(server, query("/api/stream", host=1, after="1.x.3"), 400)
    get(server, query("/api/stream", host=1, limit=0), 400)
    get(server, query("/api/lives", host=1, rev="r"), 400)
    for method in ("POST", "PUT", "DELETE", "HEAD", "OPTIONS", "PATCH"):
        status, headers, _ = request(server, "/api/hosts", method=method)
        assert status == 405 and headers["Allow"] == "GET"
        assert headers["Content-Security-Policy"] == CSP
    for path in ("/static/../server.py", "/static/views.py", "/site/index.html", "/nothing"):
        assert request(server, path)[0] == 404
    status, headers, _ = request(server, "/?host=2")
    assert status in (302, 303) and headers["Location"] == "/history?host=2"


def test_requests_naming_another_host_are_refused(site):
    host, server = site
    port = server.server_address[1]

    for name in (f"evil.example:{port}", f"127.0.0.1:{port + 1}", "127.0.0.1", ""):
        for method, path in (("GET", "/api/hosts"), ("GET", "/history"), ("POST", "/api/hosts")):
            status, headers, body = request(server, path, method=method, host=name)
            assert status == 421, (name, method, path)
            assert json.loads(body) == {"error": "misdirected_request"}
            assert headers["Content-Security-Policy"] == CSP
            assert headers["Cache-Control"] == "no-store"
    key = host.key(16)
    path = query("/api/field", host=1, key=key, field="raw")
    status, _, body = request(server, path, host=f"evil.example:{port}")
    assert status == 421 and key.encode() not in body


def test_loopback_names_of_this_server_are_accepted(site):
    host, server = site
    port = server.server_address[1]

    for name in (f"127.0.0.1:{port}", f"localhost:{port}", f"[::1]:{port}", f"LOCALHOST:{port}"):
        status, _, body = request(server, "/api/hosts", host=name)
        assert status == 200 and json.loads(body)["hosts"][0]["n"] == 1
        assert request(server, "/api/hosts", method="DELETE", host=name)[0] == 405


def test_stream_limit_is_capped(site):
    host, server = site

    page = get(server, query("/api/stream", host=1, start=1, limit=5000))
    entries = sum(
        item.get("attempt_count", 1) for item in page["items"] if item["type"] in ("turn", "row")
    )
    assert entries == 28 and page["has_later"] is False


def test_reading_routes_never_call_writer(site):
    host, _ = site

    class FakeWriter:
        model = "fake"

        def complete(self, messages):
            raise AssertionError("a reading route called the summary writer")

    worker = Worker(
        host.store,
        FakeWriter(),
        config.Settings(enabled=True, model="fake"),
        host.indexer.state,
        host.clock,
    )
    runtime = HostRuntime(1, host.store, host.indexer, worker, {"status": "ok", "detail": None})
    with serving({1: runtime}) as server:
        for path in _every_route(host):
            status, _, _ = request(server, path)
            assert status < 500, path
    with closing(host.store.connect()) as conn:
        states = {row[0] for row in conn.execute("SELECT state FROM summary_jobs")}
    assert states == {"done"}


def _every_route(host) -> list[str]:
    key = host.key(16)
    identity = "first"
    paths = ["/api/hosts", "/", "/history", "/static/app.js", "/static/style.css"]
    for route, params in (
        ("/api/revision", {"since": 1}),
        ("/api/lives", {"start": 1, "summaries": 1}),
        ("/api/lives", {"around": identity}),
        ("/api/turns", {"life": identity}),
        ("/api/stream", {"start": 1}),
        ("/api/stream", {"latest": 1}),
        ("/api/stream", {"entry": key}),
        ("/api/stream", {"life": identity, "at": "end"}),
        ("/api/stream", {"unplaced": 1}),
        ("/api/stream", {"after": "0.1.3"}),
        ("/api/stream", {"before": "2.0.0"}),
        ("/api/entry", {"key": key}),
        ("/api/preview", {"key": key}),
        ("/api/preview", {"key": key, "call": 1}),
        ("/api/field", {"key": key, "field": "raw"}),
        ("/api/field", {"key": key, "field": "request"}),
        ("/api/download", {"key": key, "field": "raw"}),
        ("/api/compare", {"key": key, "call": 1}),
        ("/api/find", {"life": "1"}),
        ("/api/find", {"in": identity, "turn": 1}),
        ("/api/coverage", {}),
    ):
        paths.append(query(route, host=host.n, **params))
    return paths


class Named:
    """Another host number with the first host's keys, to request every route of it."""

    def __init__(self, n, key):
        self.n = n
        self.key = key


def _closed_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_api_never_echoes_token_or_endpoint(tmp_path):
    class LeakyWriter:
        model = "m"

        def complete(self, messages):
            raise RuntimeError(f"could not reach {SUMMARY_URL}/v1/chat/completions")

    summarised = Host(tmp_path / "one", writer=LeakyWriter())
    summarised.index()
    summarised.worker.cycle()
    console = ConsoleSource(_closed_port(), TOKEN, timeout=5.0)
    store = Store(tmp_path / "two" / "index.sqlite")
    indexer = Indexer(store, console, tmp_path / "two" / "segments")
    writer = HttpWriter(SUMMARY_URL, TOKEN, "m")
    settings = config.Settings(enabled=True, model="m")
    worker = Worker(store, writer, settings, indexer.state)
    unreachable = HostRuntime(2, store, indexer, worker, {"status": "ok", "detail": None})
    unreachable.status = host_status(indexer.cycle())
    assert unreachable.status["status"] == "unreachable"
    runtimes = {1: summarised.runtime(), 2: unreachable}

    with serving(runtimes) as server:
        hosts = get(server, "/api/hosts")["hosts"]
        assert hosts[1]["status"] == "unreachable" and hosts[1]["detail"]
        summary = get(server, query("/api/lives", host=1, start=1, summaries=1))
        jobs = [life["summary"]["job"] for life in summary["lives"] if life["summary"]["job"]]
        (failed,) = [job for job in jobs if job["state"] == "failed"]
        assert failed["last_error"] == "RuntimeError: could not reach [url]"
        bodies = []
        for host in (summarised, Named(2, summarised.key)):
            for path in _every_route(host):
                bodies.append(request(server, path)[2])
    for body in bodies:
        assert TOKEN.encode() not in body
        assert b"model.invalid" not in body


def test_host_without_a_revision_answers_empty(tmp_path):
    store = Store(tmp_path / "index.sqlite")
    runtime = HostRuntime(1, store, None, None, {"status": "no_token", "detail": "no token"})
    with serving({1: runtime}, worker_enabled=False) as server:
        (row,) = get(server, "/api/hosts")["hosts"]
        assert row["status"] == "no_token" and row["revision"] is None
        assert row["entries"] == 0 and row["indexing"] is False
        lives = get(server, query("/api/lives", host=1, start=1))
        assert lives["lives"] == [] and lives["revision"] is None and lives["total"] == 0
        stream = get(server, query("/api/stream", host=1, start=1))
        assert stream["items"] == [] and stream["missing"] is False
        assert get(server, query("/api/coverage", host=1))["worker"] == "off"
        get(server, query("/api/entry", host=1, key="0" * 64), 404)


# Host status and the background threads.


def test_host_status_maps_step_errors():
    ok = {"error": None, "errors": {"tombstones": None, "archives": None, "live": None}}
    assert host_status(ok) == {"status": "ok", "detail": None}
    assert host_status(ok, ok_status="demo") == {"status": "demo", "detail": None}
    assert host_status({"error": None}) == {"status": "ok", "detail": None}

    live = {"reason": "unauthorized", "detail": "console 127.0.0.1:8092 answered 401"}
    failed = {"error": live, "errors": {"tombstones": None, "archives": None, "live": live}}
    status = host_status(failed)
    assert status["status"] == "unreachable"
    assert status["detail"] == "live: unauthorized: console 127.0.0.1:8092 answered 401"

    token = {"reason": "no_token", "detail": "no console token is set"}
    missing = {"error": token, "errors": {"tombstones": token, "archives": None, "live": None}}
    assert host_status(missing)["status"] == "no_token"

    leaky = {"reason": "index_error", "detail": f"ValueError: {SUMMARY_URL}/x failed"}
    status = host_status({"error": leaky})
    assert status["status"] == "unreachable" and "model.invalid" not in status["detail"]


def test_start_background_indexes_and_summarises(tmp_path):
    host = Host(tmp_path)
    runtime = host.runtime()
    runtime.status = {"status": "demo", "detail": None}
    stop = threading.Event()

    threads = start_background({1: runtime}, 0.05, stop=stop)
    try:
        assert len(threads) == 2 and all(thread.daemon for thread in threads)
        assert [thread.name for thread in threads] == [
            "aurora-history-host-1",
            "aurora-history-summaries-1",
        ]
        for _ in range(400):
            with closing(host.store.connect()) as conn:
                done = conn.execute(
                    "SELECT COUNT(*) FROM summary_jobs WHERE state = 'done'"
                ).fetchone()[0]
            if done == 3:
                break
            stop.wait(0.05)
        assert done == 3
        assert runtime.status == {"status": "demo", "detail": None}
    finally:
        stop.set()
        for thread in threads:
            thread.join(timeout=10)


def test_start_background_skips_hosts_without_an_indexer(tmp_path):
    store = Store(tmp_path / "index.sqlite")
    runtime = HostRuntime(1, store, None, None, {"status": "no_token", "detail": "x"})
    assert start_background({1: runtime}, 1.0) == []


def test_stream_epochs_are_parsed_times(site):
    host, server = site
    items = _all_items(server)
    turn = _turn(items, 1, 1)
    assert turn["epoch"] == parse_epoch("2026-09-28T12:00:00Z")
    assert turn["timestamp"] == "2026-09-28T12:00:00Z"


# Fix round 1: revision-bounded ambiguity, exact raw bytes, ruling paths.

SYSTEM = {"role": "system", "content": "s"}
USER = {"role": "user", "content": "u"}


def _asked(call_id: str, name: str = "list_dir", args: dict | None = None) -> dict:
    """The assistant message that made a call, as a later window carries it."""
    function = {"name": name, "arguments": json.dumps(args or {"path": "."})}
    return {
        "role": "assistant",
        "content": "",
        "tool_calls": [{"id": call_id, "type": "function", "function": function}],
    }


def _answer(call_id: str, text: str) -> dict:
    return {"role": "tool", "tool_call_id": call_id, "content": text}


def test_ambiguous_result_is_bounded_by_revision(tmp_path):
    host = Host(tmp_path)
    host.index()
    epoch = host.fixture.base_epoch + 7200
    first, second = (
        _loop_line(
            epoch + 20 * n,
            n,
            calls=[("list_dir", {"path": "."})],
            messages=[SYSTEM, USER],
            tools=("list_dir",),
            ids=["call_shared"],
        )
        for n in (1, 2)
    )
    answered = _loop_line(
        epoch + 40,
        3,
        messages=[SYSTEM, USER, _asked("call_shared"), _answer("call_shared", "agent.py")],
        tools=("list_dir",),
    )
    host.append(first, second)
    before = host.index()
    host.append(answered)
    with closing(host.store.connect()) as conn:
        host.indexer._live(conn)
        states = conn.execute(
            "SELECT result_state, result_seq FROM calls WHERE call_id = 'call_shared'"
        ).fetchall()
    assert [tuple(row) for row in states] == [("ambiguous", None), ("ambiguous", None)]

    with serving({1: host.runtime()}) as server:
        for key in (_sha(first), _sha(second)):
            details = get(server, query("/api/entry", host=1, key=key))
            assert details["revision"] == before
            assert details["actions"][0]["result"]["state"] == "none"
        after = host.index()
        assert after == before + 1
        for key in (_sha(first), _sha(second)):
            now = get(server, query("/api/entry", host=1, key=key))
            assert now["actions"][0]["result"]["state"] == "ambiguous"
            old = get(server, query("/api/entry", host=1, key=key, rev=before))
            assert old["actions"][0]["result"]["state"] == "none"
            preview = get(server, query("/api/preview", host=1, key=key, call=1, rev=before))
            assert preview["result"]["state"] == "none"


def test_raw_download_is_the_recorded_bytes(tmp_path):
    host = Host(tmp_path)
    host.index()
    line = _loop_line(host.fixture.base_epoch + 7200, 1, reasoning="bad BYTES here")
    line = line.replace(b"BYTES", b"\xff\xfe\xc3")
    host.append(line)
    host.index()
    key = _sha(line)
    with serving({1: host.runtime()}) as server:
        status, headers, body = request(
            server, query("/api/download", host=1, key=key, field="raw")
        )
        assert status == 200 and body == line and _sha(body) == key
        assert headers["Content-Disposition"].startswith("attachment;")
        page = get(server, query("/api/field", host=1, key=key, field="raw"))
        assert page["text"] == line.decode("utf-8", errors="replace")
        status, _, body = request(
            server, query("/api/download", host=1, key=key, field="reasoning")
        )
        assert body.decode("utf-8") == "bad ��� here"


def test_background_thread_survives_any_failure(tmp_path, monkeypatch):
    host = Host(tmp_path)
    runtime = host.runtime()
    seen = []

    def failing_status(result, ok_status="ok"):
        seen.append(result)
        raise RuntimeError("status failed")

    def failing_log(text):
        raise RuntimeError("log failed")

    def failing_cycle():
        seen.append("summaries")
        raise RuntimeError("worker failed")

    monkeypatch.setattr(history_server, "host_status", failing_status)
    monkeypatch.setattr(history_server, "_log", failing_log)
    monkeypatch.setattr(runtime.worker, "cycle", failing_cycle)
    stop = threading.Event()
    threads = start_background({1: runtime}, 0.01, stop=stop)
    try:
        for _ in range(1000):
            if seen.count("summaries") >= 3 and len(seen) - seen.count("summaries") >= 3:
                break
            stop.wait(0.01)
        assert seen.count("summaries") >= 3 and len(seen) - seen.count("summaries") >= 3
        assert len(threads) == 2 and all(thread.is_alive() for thread in threads)
    finally:
        stop.set()
        for thread in threads:
            thread.join(timeout=10)


def test_a_summary_being_written_does_not_delay_indexing(tmp_path):
    """The summary worker has its own thread: while a model call blocks for three seconds,
    the host's index keeps taking new entries at its own cadence."""
    entered, finished = threading.Event(), threading.Event()

    class Blocking(DemoWriter):
        def complete(self, messages):
            entered.set()
            stop.wait(3.0)
            finished.set()
            return super().complete(messages)

    stop = threading.Event()
    host = Host(tmp_path, writer=Blocking())
    threads = start_background({1: host.runtime()}, 0.05, stop=stop)
    try:
        assert entered.wait(10)
        host.append(_sub_line(host.fixture.base_epoch + 7200, 1))
        appended = time.monotonic()
        key = None
        while key is None and time.monotonic() - appended < 2.5:
            stop.wait(0.05)
            with closing(host.store.connect()) as conn:
                newest = conn.execute(
                    "SELECT e.key FROM revisions r JOIN entries e ON e.seq = r.max_seq"
                    " ORDER BY r.id DESC LIMIT 1"
                ).fetchone()
            if newest is not None and newest[0] == _sha(
                _sub_line(host.fixture.base_epoch + 7200, 1)
            ):
                key = newest[0]
        assert key is not None and not finished.is_set()
    finally:
        stop.set()
        for thread in threads:
            thread.join(timeout=10)


def test_record_gone_from_its_segment_reads_unavailable(tmp_path):
    host = Host(tmp_path)
    host.index()
    host.indexer.cache_path(ARCHIVE_NAME).unlink()
    with serving({1: host.runtime()}) as server:
        for field in ("raw", "request"):
            refused = get(server, query("/api/field", host=1, key=host.key(4), field=field), 404)
            assert refused == {"error": "record_unavailable"}
        status, _, body = request(
            server, query("/api/download", host=1, key=host.key(4), field="raw")
        )
        assert status == 404 and json.loads(body) == {"error": "record_unavailable"}
        details = get(server, query("/api/entry", host=1, key=host.key(7)))
        assert details["input"]["new"] is None and details["input"]["sent"] == 2
        page = get(server, query("/api/stream", host=1, start=1))
        assert _turn(page["items"], 2, 1)["input"]["new"] is None
        assert _turn(page["items"], 1, 1)["input"]["new"] == 2


def test_source_that_cannot_be_read_now_answers_503(tmp_path, monkeypatch):
    host = Host(tmp_path)
    host.index()

    def refuse(offset, max_bytes):
        raise SourceUnavailable("unreachable", "console 127.0.0.1:1: Connection refused")

    monkeypatch.setattr(host.indexer.source, "read_live", refuse)
    live, archived = host.key(26), host.key(4)
    with serving({1: host.runtime()}) as server:
        refused = get(server, query("/api/field", host=1, key=live, field="raw"), 503)
        assert refused == {"error": "source_unavailable"}
        status, _, _ = request(server, query("/api/download", host=1, key=live, field="raw"))
        assert status == 503
        assert get(server, query("/api/entry", host=1, key=live))["input"]["new"] is None
        assert get(server, query("/api/field", host=1, key=archived, field="raw"))["text"]
    detached = HostRuntime(1, host.store, None, None, {"status": "no_token", "detail": None})
    with serving({1: detached}) as server:
        refused = get(server, query("/api/field", host=1, key=archived, field="raw"), 503)
        assert refused == {"error": "source_unavailable"}
        assert get(server, query("/api/field", host=1, key=archived, field="reasoning"))["text"]


def test_shown_differently_first_text_is_from_the_first_observing_entry(tmp_path):
    host = Host(tmp_path)
    host.index()
    epoch = host.fixture.base_epoch + 7200

    def asked(n):
        return _asked(f"call_extra_{n}_1", args={"path": f"d{n}"})

    def answer(n, text):
        return _answer(f"call_extra_{n}_1", text)

    lines = [
        _loop_line(epoch, 1, calls=[("list_dir", {"path": "d1"})], messages=[SYSTEM, USER]),
        _loop_line(
            epoch + 10,
            2,
            calls=[("list_dir", {"path": "d2"})],
            messages=[SYSTEM, USER, asked(1), answer(1, "full result one")],
        ),
        _loop_line(
            epoch + 20,
            3,
            calls=[("list_dir", {"path": "d3"})],
            messages=[SYSTEM, USER, asked(1), answer(1, "condensed A"), asked(2), answer(2, "r2")],
        ),
        _loop_line(
            epoch + 30,
            4,
            messages=[
                *(SYSTEM, USER, asked(1), answer(1, "condensed B")),
                *(asked(2), answer(2, "r2"), asked(3), answer(3, "r3")),
            ],
        ),
    ]
    host.append(*lines)
    host.index()
    with closing(host.store.connect()) as conn:
        stored = conn.execute(
            "SELECT input FROM entries WHERE key = ?", (_sha(lines[3]),)
        ).fetchone()[0]
    (recorded,) = [m for m in json.loads(stored) if m["status"] == "shown_differently"]
    assert recorded["first_text"] == "condensed A"
    with serving({1: host.runtime()}) as server:
        details = get(server, query("/api/entry", host=1, key=_sha(lines[3])))
        (shown,) = [m for m in details["input"]["messages"] if m["status"] == "shown_differently"]
        assert shown["text"] == "condensed B" and shown["first_text"] == "full result one"


def test_tombstone_note_changed_since_revision_reads_null(tmp_path):
    host = Host(tmp_path)
    first = host.index()
    tombstones = host.fixture.telemetry / "work" / "tombstones"
    path = sorted(tombstones.iterdir())[0]
    epoch = path.stat().st_mtime
    rewritten = "Rewritten later, with a note longer than the one first recorded."
    path.write_text(rewritten, encoding="utf-8")
    os.utime(path, (epoch, epoch))
    second = host.index()
    assert second == first + 1
    with serving({1: host.runtime()}) as server:

        def ending(rev):
            page = get(server, query("/api/stream", host=1, life="first", at="end", rev=rev))
            (end,) = [item for item in page["items"] if item["cursor"] == page["target"]]
            return end["tombstone"]

        old = ending(first)
        assert old["note"] is None and old["text"] is None
        assert old["digest"] == hashlib.sha256(NOTES[1].encode("utf-8")).hexdigest()
        new = ending(second)
        assert new["text"] == rewritten and new["note"] == rewritten
        assert new["digest"] == hashlib.sha256(rewritten.encode("utf-8")).hexdigest()


def test_entry_details_cap_message_text(tmp_path):
    host = Host(tmp_path)
    host.index()
    epoch = host.fixture.base_epoch + 7200
    long = "word " * 1000
    asked, answer = _asked("call_extra_1_1"), _answer("call_extra_1_1", long)
    lines = [
        _loop_line(epoch, 1, calls=[("list_dir", {"path": "."})], messages=[SYSTEM, USER]),
        _loop_line(epoch + 10, 2, messages=[SYSTEM, USER, asked, answer]),
    ]
    host.append(*lines)
    host.index()
    with serving({1: host.runtime()}) as server:
        details = get(server, query("/api/entry", host=1, key=_sha(lines[1])))
        (message,) = details["input"]["messages"]
        assert message["pos"] == 3 and message["chars"] == len(long)
        assert message["text"] == long[:2000]
        whole = get(server, query("/api/field", host=1, key=_sha(lines[1]), field="input:3"))
        assert whole["text"] == long and whole["chars"] == len(long)
