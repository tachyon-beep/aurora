import hashlib
import json
import os
import sqlite3
import urllib.error
from contextlib import closing
from dataclasses import dataclass

import pytest

from aurora_history import config
from aurora_history import worker as worker_module
from aurora_history.store import SCHEMA_VERSION, Store
from aurora_history.summaries import NOTES_PROMPT, SYSTEM_PROMPT, TEMPLATE, HttpWriter
from aurora_history.worker import Worker, jobs_resume, jobs_retry, jobs_status, summary_view
from tests.test_history_summaries import (
    DAY,
    KEY,
    URL,
    FakeWriter,
    Host,
    _append,
    _block,
    _entry,
    _life,
    _make_host,
    _materials,
    _placed_keys,
    _rows,
    _serve_opener,
    _source_write,
    _tombstone,
)


@dataclass
class WorkerHost(Host):
    def worker(self, writer, indexer_state=None, enabled=True, **settings) -> Worker:
        return Worker(
            self.store,
            writer,
            config.Settings(enabled=enabled, model="fake-model", **settings),
            indexer_state or self.indexer.state,
            clock=self.clock,
        )


def _worker_host(root) -> WorkerHost:
    return WorkerHost(**vars(_make_host(root)))


@pytest.fixture
def host(tmp_path):
    return _worker_host(tmp_path)


def _job(store: Store, life: str) -> dict:
    rows = _rows(store, "SELECT * FROM summary_jobs WHERE life = ? ORDER BY id", life)
    return rows[-1]


def _jobs(store: Store) -> dict[str, dict]:
    return {row["life"]: row for row in _rows(store, "SELECT * FROM summary_jobs ORDER BY id")}


def _current(store: Store) -> dict[str, dict]:
    rows = _rows(
        store,
        "SELECT c.life, c.withdrawn, v.* FROM summary_current c"
        " JOIN summary_versions v ON v.id = c.version",
    )
    return {row["life"]: row for row in rows}


def _view(store: Store, rev: int, ordinal: int, enabled: bool = True) -> dict:
    with closing(store.connect()) as conn:
        row = conn.execute(
            "SELECT * FROM lives WHERE rev = ? AND ordinal = ?", (rev, ordinal)
        ).fetchone()
        return summary_view(conn, rev, row, enabled)


def _drain(worker: Worker) -> list[dict]:
    results = []
    for _ in range(8):
        results.append(worker.cycle())
        if results[-1]["ran"] == 0:
            return results
    raise AssertionError("the worker did not settle within eight cycles")


def test_worker_failure_stores_no_endpoint_or_key(monkeypatch, host):
    def urlopen(request, timeout):
        raise urllib.error.URLError(f"cannot reach {URL} with {KEY}")

    _serve_opener(monkeypatch, urlopen)
    host.index()
    worker = host.worker(HttpWriter(URL, KEY, "m-1", 30.0))

    assert worker.cycle()["ran"] == 1
    (job,) = [job for job in _jobs(host.store).values() if job["state"] == "failed"]
    assert job["last_error"]
    assert KEY not in job["last_error"] and "model.invalid" not in job["last_error"]


# The worker.


def test_version_view_lists_the_stored_manifest_as_citations():
    """Every covered source is listed in manifest order with its type, apart from the
    sentences' citations, and a partly read entry keeps its partial mark."""
    manifest = {
        "T1": {"type": "tombstone", "label": "incarnation-1.txt", "digest": "d1"},
        "E1": {"type": "entry", "key": "a" * 64},
        "E2": {"type": "entry", "key": "b" * 64, "partial": True},
        "T2": {"type": "tombstone", "label": "incarnation-2.txt", "digest": "d2"},
        "L": {"type": "ledger"},
    }
    body = {"paragraphs": [[{"text": "It listed the directory.", "cites": ["E1", "L"]}]]}
    row = {
        "id": "v1",
        "template": TEMPLATE,
        "written": 20.0,
        "life_ended": 10.0,
        "model": "fake-model",
        "manifest": json.dumps(manifest),
        "body": json.dumps(body),
        "ledger": json.dumps({"tools": []}),
    }

    view = worker_module._version_view(row)

    assert view["manifest"] == list(manifest.values())
    assert view["manifest"][2] == {"type": "entry", "key": "b" * 64, "partial": True}
    assert view["paragraphs"] == [
        [{"text": "It listed the directory.", "cites": [manifest["E1"], manifest["L"]]}]
    ]


def test_summary_view_carries_the_manifest_of_a_written_version(host):
    rev = host.index()
    _drain(host.worker(FakeWriter()))

    version = _view(host.store, rev, 2)["version"]
    stored = json.loads(_current(host.store)[_life(host.store, rev, 2)["identity"]]["manifest"])

    assert version["manifest"] == list(stored.values())
    kinds = {citation["type"] for citation in version["manifest"]}
    assert kinds == {"entry", "tombstone", "ledger"}


def test_version_records_the_coverage_detail_of_a_life_past_max_chunks(host):
    """X of Y entries covered, the omitted range by key and the partly read entries,
    stored with the version from the evidence the worker built."""
    rev = host.index()
    keys = _placed_keys(host.store, rev, 1)
    _, evidence = _materials(host.store, rev, 1, chunk_chars=700, max_chunks=2)
    assert evidence.coverage == "partial" and evidence.omitted["first"] is not None

    _drain(host.worker(FakeWriter(), chunk_chars=700, max_chunks=2))
    view = _view(host.store, rev, 2)

    assert view["coverage"] == "partial"
    detail = view["version"]["coverage_detail"]
    first = int(evidence.omitted["first"][1:])
    assert detail["expected"] == len(keys)
    assert detail["covered"] == first - 1
    assert detail["omitted"] == [
        {"first_key": keys[first - 1], "last_key": keys[-1], "count": len(keys) - first + 1}
    ]
    partly = [c["key"] for c in evidence.manifest.values() if c.get("partial")]
    assert detail["partly"] == partly
    stored = json.loads(
        _current(host.store)[_life(host.store, rev, 2)["identity"]]["coverage_detail"]
    )
    assert stored == detail


def test_version_of_a_fully_read_life_covers_every_entry(host):
    rev = host.index()
    keys = _placed_keys(host.store, rev, 1)

    _drain(host.worker(FakeWriter()))

    detail = _view(host.store, rev, 2)["version"]["coverage_detail"]
    assert detail == {"covered": len(keys), "expected": len(keys), "omitted": [], "partly": []}


def test_partly_read_entry_is_listed_in_the_coverage_detail(host):
    host.index()
    content = "".join(f"line {n} of a long note\n" for n in range(120))
    _append(host.live, _source_write(host.fixture.base_epoch + 1200, 1, content))
    rev = host.index()
    keys = _placed_keys(host.store, rev, 4)
    _, evidence = _materials(host.store, rev, 4, chunk_chars=800, max_chunks=2)

    assert evidence.omitted["partly"] == "E4"
    assert evidence.coverage_detail == {
        "covered": len(keys),
        "expected": len(keys),
        "omitted": [],
        "partly": [keys[3]],
    }


def test_version_stored_before_coverage_detail_reads_null(host):
    rev = host.index()
    _drain(host.worker(FakeWriter()))
    with closing(host.store.connect()) as conn, conn:
        conn.execute("UPDATE summary_versions SET coverage_detail = NULL")

    assert _view(host.store, rev, 2)["version"]["coverage_detail"] is None


def test_store_adds_the_coverage_detail_column_to_an_older_index(tmp_path):
    path = tmp_path / "index.sqlite"
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute(
            "CREATE TABLE summary_versions(id TEXT PRIMARY KEY, life TEXT NOT NULL, rev INTEGER,"
            " digest TEXT NOT NULL, template TEXT NOT NULL, model TEXT, written REAL,"
            " life_ended REAL, coverage TEXT NOT NULL, body TEXT NOT NULL, ledger TEXT NOT NULL,"
            " manifest TEXT NOT NULL)"
        )
        conn.execute(
            "INSERT INTO summary_versions VALUES ('v1', 'first', 1, 'd', 't', 'm', 1.0, 1.0,"
            " 'all', '{}', '{}', '{}')"
        )
        conn.execute("CREATE TABLE meta(k TEXT PRIMARY KEY, v TEXT)")
        conn.execute("INSERT INTO meta VALUES ('schema', '1')")

    store = Store(path)
    with closing(store.connect()) as conn:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(summary_versions)")}
        (row,) = conn.execute("SELECT id, coverage_detail FROM summary_versions").fetchall()
        assert store.get_meta(conn, "schema") == SCHEMA_VERSION
    assert "coverage_detail" in columns
    assert tuple(row) == ("v1", None)
    with closing(Store(path).connect()) as conn:
        assert conn.execute("SELECT COUNT(*) FROM summary_versions").fetchone()[0] == 1


def test_ready_life_is_summarised_within_one_cycle_without_page(host):
    rev = host.index()
    writer = FakeWriter()
    worker = host.worker(writer)
    lives = {n: _life(host.store, rev, n) for n in range(1, 6)}

    results = _drain(worker)

    assert results[0] == {"enqueued": 3, "ran": 1, "withdrawn": 0}
    assert [r["ran"] for r in results] == [1, 1, 1, 0]
    assert sum(r["enqueued"] for r in results) == 3
    jobs = _jobs(host.store)
    assert set(jobs) == {lives[n]["identity"] for n in (1, 2, 4)}
    assert {n: jobs[lives[n]["identity"]]["priority"] for n in (1, 2, 4)} == {1: 2, 2: 2, 4: 1}
    assert all(job["state"] == "done" and job["template"] == TEMPLATE for job in jobs.values())
    order = _rows(host.store, "SELECT life FROM summary_versions ORDER BY rowid")
    assert [row["life"] for row in order] == [lives[n]["identity"] for n in (4, 1, 2)]
    current = _current(host.store)
    assert set(current) == {lives[n]["identity"] for n in (1, 2, 4)}
    for n in (1, 2, 4):
        version = current[lives[n]["identity"]]
        assert version["digest"] == lives[n]["digest"]
        assert version["template"] == TEMPLATE
        assert version["life_ended"] == lives[n]["ended"]
        assert version["written"] == host.clock.now
        assert version["coverage"] == "all"
        assert version["withdrawn"] == 0
        expected = f"{lives[n]['identity']}\n{lives[n]['digest']}\n{TEMPLATE}\n{host.clock.now!r}"
        assert version["id"] == hashlib.sha256(expected.encode()).hexdigest()[:24]
    assert len(writer.calls) == 3

    assert _view(host.store, rev, 3)["status"] == "no_entries"
    assert _view(host.store, rev, 5)["status"] == "recording"
    view = _view(host.store, rev, 2)
    assert view["status"] == "available"
    assert view["activity"] == "idle"
    assert view["freshness"] == "current"
    assert view["coverage"] == "all"
    assert view["job"] == {"state": "done", "attempts": 1, "last_error": None}
    version = view["version"]
    assert version["model"] == "fake-model"
    assert version["template"] == TEMPLATE
    assert version["written_at"] == host.clock.now
    assert version["life_ended_at"] == lives[2]["ended"]
    assert version["ledger"]["errors"] == 1
    cites = [c for p in version["paragraphs"] for s in p for c in s["cites"]]
    assert {c["type"] for c in cites} <= {"entry", "tombstone", "ledger"}
    assert {"type": "ledger"} in cites
    assert all(set(s) == {"text", "cites"} for p in version["paragraphs"] for s in p)


def test_life_ending_while_running_is_written_before_catch_up(host):
    rev = host.index()
    worker = host.worker(FakeWriter())
    worker.cycle()
    now = host.clock.now
    _append(host.live, _entry(now - 90, 1))
    _tombstone(host, now - 60, 401, "Stopped after one more request.")
    _append(host.live, _entry(now - 30, 2))
    rev = host.index()
    life = _life(host.store, rev, 5)

    result = worker.cycle()

    assert result == {"enqueued": 1, "ran": 1, "withdrawn": 0}
    job = _job(host.store, life["identity"])
    assert (job["priority"], job["state"]) == (0, "done")
    assert _current(host.store)[life["identity"]]["digest"] == life["digest"]
    for n in (1, 2):
        assert _job(host.store, _life(host.store, rev, n)["identity"])["state"] == "queued"


def _has_job(store: Store, life: str) -> bool:
    return bool(_rows(store, "SELECT 1 FROM summary_jobs WHERE life = ?", life))


def test_life_not_ready_until_next_life_or_two_minutes(tmp_path):
    for route in ("clock", "next_life"):
        host = _worker_host(tmp_path / route)
        host.index()
        ended = host.fixture.base_epoch + 1170
        _tombstone(host, ended, 401, "Paused.")
        rev = host.index()
        life = _life(host.store, rev, 5)
        assert life["ended"] == ended
        state = {"waiting_for_archive": False, "live_complete": True}
        worker = host.worker(FakeWriter(), indexer_state=lambda: dict(state))
        host.clock.now = ended + 60
        worker.cycle()
        assert not _has_job(host.store, life["identity"])

        if route == "clock":
            host.clock.now = ended + 120
            state["live_complete"] = False
            worker.cycle()
            assert not _has_job(host.store, life["identity"])
            state.update(live_complete=True, waiting_for_archive=True)
            worker.cycle()
            assert not _has_job(host.store, life["identity"])
            state["waiting_for_archive"] = False
        else:
            state["live_complete"] = False
            _append(host.live, _entry(ended + 30, 1))
            assert _life(host.store, host.index(), 5)["identity"] == life["identity"]
        worker.cycle()
        assert _job(host.store, life["identity"])["priority"] == 0


def test_invalid_output_twice_records_failure(host):
    rev = host.index()
    life = _life(host.store, rev, 4)
    writer = FakeWriter(["not json", json.dumps({"paragraphs": []})])
    worker = host.worker(writer)

    assert worker.cycle()["ran"] == 1

    job = _job(host.store, life["identity"])
    assert job["state"] == "failed"
    assert job["attempts"] == 1
    assert job["next_at"] == host.clock.now + 300
    assert job["last_error"].startswith("validation: ")
    assert "paragraph" in job["last_error"]
    assert len(job["last_error"]) <= 300
    assert len(writer.calls) == 2
    retry = writer.calls[1]
    assert retry[-2] == {"role": "assistant", "content": "not json"}
    assert retry[-1]["role"] == "user" and "JSON" in retry[-1]["content"]
    assert "the reply holds no JSON object" in retry[-1]["content"]
    assert life["identity"] not in _current(host.store)
    assert _rows(host.store, "SELECT * FROM summary_versions") == []
    view = _view(host.store, rev, 4)
    assert (view["status"], view["activity"], view["version"]) == ("absent", "failed", None)
    assert view["job"]["state"] == "failed" and view["job"]["attempts"] == 1


def test_failed_job_backs_off_five_times_a_day_and_retry_requeues(host):
    rev = host.index()
    life = _life(host.store, rev, 4)["identity"]
    worker = host.worker(FakeWriter([RuntimeError("upstream unavailable")] * 40))
    start = host.clock.now

    worker.cycle()
    job = _job(host.store, life)
    assert job["last_error"] == "RuntimeError: upstream unavailable"
    assert job["next_at"] == start + 300
    for attempt in range(2, 6):
        host.clock.now = job["next_at"]
        worker.cycle()
        job = _job(host.store, life)
        assert job["attempts"] == attempt
        if attempt < 5:
            assert job["next_at"] == host.clock.now + 300 * 2 ** (attempt - 1)
    assert job["next_at"] == start + DAY
    assert len(json.loads(job["attempt_times"])) == 5

    assert jobs_retry(host.store) == 1
    job = _job(host.store, life)
    assert (job["state"], job["next_at"]) == ("queued", None)
    assert jobs_status(host.store)["queued"] == 3


def test_spent_budget_runs_nothing_and_leaves_queued_jobs_alone(host):
    rev = host.index()
    life = _life(host.store, rev, 1)["identity"]
    writer = FakeWriter()
    worker = host.worker(writer, daily_requests=2)

    assert worker.cycle()["ran"] == 1
    assert worker.cycle()["ran"] == 0

    assert len(writer.calls) == 1
    job = _job(host.store, life)
    assert (job["state"], job["attempts"], job["attempt_times"]) == ("queued", 0, "[]")
    assert _view(host.store, rev, 1)["activity"] == "queued"
    assert jobs_status(host.store)["budget"] == 0
    host.clock.now += DAY
    assert worker.cycle()["ran"] == 1
    assert _job(host.store, life)["state"] == "done"


def test_restart_requeues_writing_jobs_without_duplicates(host):
    rev = host.index()
    life = _life(host.store, rev, 1)["identity"]
    host.worker(FakeWriter()).cycle()
    with closing(host.store.connect()) as conn, conn:
        conn.execute("UPDATE summary_jobs SET state = 'writing' WHERE life = ?", (life,))

    worker = host.worker(FakeWriter())

    assert _job(host.store, life)["state"] == "queued"
    assert worker.cycle() == {"enqueued": 0, "ran": 1, "withdrawn": 0}
    assert _job(host.store, life)["state"] == "done"
    counts = _rows(
        host.store,
        "SELECT COUNT(*) AS n FROM summary_jobs GROUP BY life, digest, template",
    )
    assert [row["n"] for row in counts] == [1, 1, 1]


def test_tombstone_removal_withdraws_and_new_digest_regenerates(host):
    rev = host.index()
    worker = host.worker(FakeWriter())
    _drain(worker)
    life = _life(host.store, rev, 4)
    old = _current(host.store)[life["identity"]]
    path = host.tombstones / life["end_label"]
    mtime = path.stat().st_mtime
    path.unlink()

    rev = host.index()
    assert _life(host.store, rev, 4)["end_label"] is None
    assert worker.cycle() == {"enqueued": 0, "ran": 0, "withdrawn": 1}
    assert _current(host.store)[life["identity"]]["withdrawn"] == 1
    view = _view(host.store, rev, 4)
    assert view["status"] == "withdrawn"
    assert view["freshness"] == "older"
    assert view["version"]["id"] == old["id"]

    path.write_text("Checked chassis.py again. No source changes.", encoding="utf-8")
    os.utime(path, (mtime, mtime))
    rev = host.index()
    renewed = _life(host.store, rev, 4)
    assert renewed["identity"] == life["identity"]
    assert renewed["digest"] != life["digest"]
    view = _view(host.store, rev, 4)
    assert (view["status"], view["freshness"]) == ("available", "older")
    assert view["version"]["id"] == old["id"]

    assert worker.cycle() == {"enqueued": 1, "ran": 1, "withdrawn": 0}
    view = _view(host.store, rev, 4)
    assert (view["status"], view["freshness"]) == ("available", "current")
    assert view["version"]["id"] != old["id"]
    current = _current(host.store)[life["identity"]]
    assert (current["digest"], current["withdrawn"]) == (renewed["digest"], 0)
    versions = _rows(host.store, "SELECT id FROM summary_versions WHERE life = ?", life["identity"])
    assert {row["id"] for row in versions} == {old["id"], current["id"]}


def test_stale_job_is_cancelled_when_its_life_changes(host):
    rev = host.index()
    worker = host.worker(FakeWriter())
    worker.cycle()
    life = _life(host.store, rev, 2)
    path = host.tombstones / life["end_label"]
    mtime = path.stat().st_mtime
    path.write_text("A different note.", encoding="utf-8")
    os.utime(path, (mtime, mtime))
    host.index()

    worker.cycle()

    jobs = _rows(host.store, "SELECT * FROM summary_jobs WHERE life = ?", life["identity"])
    assert {(job["digest"] == life["digest"], job["state"]) for job in jobs} == {
        (True, "cancelled"),
        (False, "done"),
    }
    replacement = next(job for job in jobs if job["digest"] != life["digest"])
    assert replacement["priority"] == 1


def test_life_returning_to_a_written_digest_reuses_its_version(host):
    rev = host.index()
    writer = FakeWriter()
    worker = host.worker(writer)
    _drain(worker)
    life = _life(host.store, rev, 2)
    first = _current(host.store)[life["identity"]]["id"]
    path = host.tombstones / life["end_label"]
    original, mtime = path.read_bytes(), path.stat().st_mtime
    path.write_text("A different note.", encoding="utf-8")
    os.utime(path, (mtime, mtime))
    host.index()
    _drain(worker)
    assert _current(host.store)[life["identity"]]["id"] != first
    calls = len(writer.calls)

    path.write_bytes(original)
    os.utime(path, (mtime, mtime))
    rev = host.index()

    assert worker.cycle() == {"enqueued": 0, "ran": 0, "withdrawn": 0}
    assert len(writer.calls) == calls
    assert _current(host.store)[life["identity"]]["id"] == first
    assert _view(host.store, rev, 2)["freshness"] == "current"


def test_disabled_worker_makes_no_call_and_enqueues_nothing(host):
    rev = host.index()
    off = Worker(
        host.store, None, config.Settings(enabled=False, model=None), host.indexer.state, host.clock
    )
    assert off.cycle() == {"enqueued": 0, "ran": 0, "withdrawn": 0}

    writer = FakeWriter()
    assert host.worker(writer, enabled=False).cycle() == {"enqueued": 0, "ran": 0, "withdrawn": 0}
    assert writer.calls == []
    assert host.worker(None).cycle() == {"enqueued": 0, "ran": 0, "withdrawn": 0}

    assert _rows(host.store, "SELECT * FROM summary_jobs") == []
    view = _view(host.store, rev, 1, enabled=False)
    assert (view["status"], view["activity"], view["version"]) == ("absent", "off", None)


def test_multi_chunk_life_writes_notes_then_a_final_pass(host):
    rev = host.index()
    life = _life(host.store, rev, 4)
    writer = FakeWriter()
    worker = host.worker(writer, chunk_chars=500, max_chunks=8)
    _, evidence = _materials(host.store, rev, 3, chunk_chars=500, max_chunks=8)
    assert len(evidence.chunks) > 1

    worker.cycle()

    assert len(writer.calls) == len(evidence.chunks) + 1
    assert all(call[0]["content"] == NOTES_PROMPT for call in writer.calls[:-1])
    final = writer.calls[-1]
    assert final[0]["content"] == SYSTEM_PROMPT
    lines = final[1]["content"].split("\n")
    opened, closed = _block(lines)
    recorded = lines[opened + 1 : closed]
    assert [line[:4] for line in recorded if not line.startswith("    ")] == ["[T1]", "[T2]"]
    start, end = _block(lines, "notes")
    assert lines[start][len("<notes-") :] == lines[opened][len("<records-") :]
    notes = lines[start + 1 : end]
    assert notes and all(line.startswith(("Notes on chunk ", "    ")) for line in notes)
    current = _current(host.store)[life["identity"]]
    assert current["coverage"] == evidence.coverage
    assert json.loads(current["manifest"]) == evidence.manifest
    (job,) = [job for job in _jobs(host.store).values() if job["life"] == life["identity"]]
    (attempt,) = json.loads(job["attempt_times"])
    assert attempt["requests"] == [host.clock.now] * len(writer.calls)


CHUNKED = {"chunk_chars": 300, "max_chunks": 8}


def _need(host, rev: int, ordinal: int) -> int:
    """Requests a whole run of a life needs: notes per chunk, the final pass and a retry."""
    _, evidence = _materials(host.store, rev, ordinal - 1, **CHUNKED)
    chunks = len(evidence.chunks)
    return chunks + (1 if chunks > 1 else 0) + 1


def test_run_that_does_not_fit_the_budget_waits_queued_without_a_request(host):
    rev = host.index()
    needs = {n: _need(host, rev, n) for n in (1, 2, 4)}
    assert needs[4] < needs[1] < needs[2]
    writer = FakeWriter()
    budget = needs[2] + 1
    worker = host.worker(writer, daily_requests=budget, **CHUNKED)

    assert worker.cycle()["ran"] == 1
    made = len(writer.calls)
    assert made + needs[1] > budget

    assert worker.cycle() == {"enqueued": 0, "ran": 0, "withdrawn": 0}
    assert len(writer.calls) == made
    for n in (1, 2):
        job = _job(host.store, _life(host.store, rev, n)["identity"])
        assert (job["state"], job["attempts"], job["attempt_times"]) == ("queued", 0, "[]")
    assert _view(host.store, rev, 1)["activity"] == "queued"


def test_run_larger_than_the_daily_budget_fails_without_a_request(host):
    rev = host.index()
    life = _life(host.store, rev, 4)["identity"]
    need = _need(host, rev, 4)
    writer = FakeWriter()
    worker = host.worker(writer, daily_requests=need - 1, **CHUNKED)

    assert worker.cycle()["ran"] == 0

    assert writer.calls == []
    job = _job(host.store, life)
    assert (job["state"], job["attempts"], job["attempt_times"]) == ("failed", 0, "[]")
    assert job["last_error"] == f"the run needs {need} requests; the daily budget is {need - 1}"
    assert job["next_at"] == host.clock.now + 6 * 3600


class _SpendingWriter(FakeWriter):
    """On its first request, another process sharing the store spends `extra` requests."""

    def __init__(self, store: Store, extra: int, at: float):
        super().__init__()
        self.store, self.extra, self.at = store, extra, at

    def complete(self, messages):
        if not self.calls:
            spent = json.dumps([{"at": self.at, "requests": [self.at] * self.extra}])
            with closing(self.store.connect()) as conn, conn:
                conn.execute(
                    "INSERT INTO summary_jobs(life, digest, template, state, priority,"
                    " attempt_times, created, updated) VALUES ('elsewhere', 'd', 't', 'done',"
                    " 9, ?, ?, ?)",
                    (spent, self.at, self.at),
                )
        return super().complete(messages)


def _paused(host) -> tuple[dict, FakeWriter, Worker, int, int]:
    """Life 4's run stopped part-way by the per-request backstop."""
    rev = host.index()
    life = _life(host.store, rev, 4)
    need = _need(host, rev, 4)
    budget = need + 3
    writer = _SpendingWriter(host.store, extra=budget - 4, at=host.clock.now - DAY / 2)
    worker = host.worker(writer, daily_requests=budget, **CHUNKED)
    assert worker.cycle()["ran"] == 1
    return life, writer, worker, rev, need


def test_budget_backstop_pauses_a_run_without_counting_an_attempt(host):
    life, writer, worker, rev, _ = _paused(host)

    assert len(writer.calls) == 4
    job = _job(host.store, life["identity"])
    assert (job["state"], job["attempts"], job["last_error"]) == ("budget", 0, None)
    (attempt,) = json.loads(job["attempt_times"])
    assert len(attempt["requests"]) == 4
    assert _rows(host.store, "SELECT * FROM summary_versions") == []
    assert life["identity"] not in _current(host.store)
    assert worker.cycle()["ran"] == 0
    assert len(writer.calls) == 4
    assert _view(host.store, rev, 4)["activity"] == "budget"
    others = [_job(host.store, _life(host.store, rev, n)["identity"]) for n in (1, 2)]
    assert [job["state"] for job in others] == ["queued", "queued"]


def test_budget_paused_job_resumes_when_the_day_has_room_for_its_whole_run(host):
    life, writer, worker, rev, need = _paused(host)
    paused_at = host.clock.now

    host.clock.now = paused_at + DAY / 2 + 1
    assert worker.cycle()["ran"] == 0
    with closing(host.store.connect()) as conn:
        assert worker._requests_today(conn, host.clock.now) == 4
    assert _job(host.store, life["identity"])["state"] == "budget"
    assert len(writer.calls) == 4

    host.clock.now = paused_at + DAY
    assert worker.cycle()["ran"] == 1
    job = _job(host.store, life["identity"])
    assert (job["state"], job["attempts"]) == ("done", 1)
    assert len(writer.calls) == 4 + need - 1
    assert _view(host.store, rev, 4)["status"] == "available"


def test_jobs_resume_requeues_a_paused_job_for_the_operator(host):
    life, writer, worker, _, _ = _paused(host)

    assert jobs_status(host.store)["budget"] == 1
    assert jobs_resume(host.store) == 1

    assert _job(host.store, life["identity"])["state"] == "queued"
    assert worker.cycle()["ran"] == 0
    assert _job(host.store, life["identity"])["state"] == "queued"
    assert len(writer.calls) == 4


class _SlowWriter(FakeWriter):
    """Each request takes thirty seconds of the test clock."""

    def __init__(self, clock):
        super().__init__()
        self.clock = clock

    def complete(self, messages):
        self.clock.now += 30.0
        return super().complete(messages)


def test_rolling_budget_drips_each_run_through_once_without_waste(host):
    rev = host.index()
    needs = {n: _need(host, rev, n) for n in (1, 2, 4)}
    writer = _SlowWriter(host.clock)
    worker = host.worker(writer, daily_requests=12, **CHUNKED)
    start, states = host.clock.now, set()

    while host.clock.now < start + 3 * DAY:
        worker.cycle()
        states |= {job["state"] for job in _jobs(host.store).values()}
        host.clock.now += 600.0

    assert "budget" not in states
    jobs = _jobs(host.store)
    assert {job["state"] for job in jobs.values()} == {"done"}
    for n, need in needs.items():
        job = jobs[_life(host.store, rev, n)["identity"]]
        assert job["attempts"] == 1
        (attempt,) = json.loads(job["attempt_times"])
        assert (attempt["need"], len(attempt["requests"])) == (need, need - 1)
    assert len(writer.calls) == sum(need - 1 for need in needs.values())
    assert len(_rows(host.store, "SELECT * FROM summary_versions")) == 3


def test_failure_backoff_is_capped_at_six_hours_and_never_overflows(host):
    rev = host.index()
    life = _life(host.store, rev, 4)["identity"]
    worker = host.worker(FakeWriter([RuntimeError("upstream unavailable")] * 4))
    worker.cycle()
    for attempts in (7, 10_000):
        with closing(host.store.connect()) as conn, conn:
            conn.execute(
                "UPDATE summary_jobs SET state = 'queued', attempts = ?, attempt_times = '[]'"
                " WHERE life = ?",
                (attempts, life),
            )
        assert worker.cycle()["ran"] == 1
        job = _job(host.store, life)
        assert (job["state"], job["attempts"]) == ("failed", attempts + 1)
        assert job["next_at"] == host.clock.now + 6 * 3600


def test_failed_regeneration_keeps_the_old_version_current(host):
    rev = host.index()
    worker = host.worker(FakeWriter())
    _drain(worker)
    life = _life(host.store, rev, 2)
    old = _current(host.store)[life["identity"]]["id"]
    path = host.tombstones / life["end_label"]
    mtime = path.stat().st_mtime
    path.write_text("A different note.", encoding="utf-8")
    os.utime(path, (mtime, mtime))
    rev = host.index()
    failing = host.worker(FakeWriter([RuntimeError("upstream unavailable")]))

    assert failing.cycle()["ran"] == 1

    assert _job(host.store, life["identity"])["state"] == "failed"
    assert _current(host.store)[life["identity"]]["id"] == old
    view = _view(host.store, rev, 2)
    assert (view["status"], view["freshness"], view["activity"]) == ("available", "older", "failed")
    assert view["version"]["id"] == old


def test_store_failure_marks_the_job_failed(host):
    rev = host.index()
    life = _life(host.store, rev, 4)
    material = f"{life['identity']}\n{life['digest']}\n{TEMPLATE}\n{host.clock.now!r}"
    taken = hashlib.sha256(material.encode()).hexdigest()[:24]
    with closing(host.store.connect()) as conn, conn:
        conn.execute(
            "INSERT INTO summary_versions(id, life, digest, template, coverage, body, ledger,"
            " manifest) VALUES (?, 'elsewhere', 'd', 't', 'all', '{}', '{}', '{}')",
            (taken,),
        )
    worker = host.worker(FakeWriter())

    assert worker.cycle()["ran"] == 1

    job = _job(host.store, life["identity"])
    assert job["state"] == "failed"
    assert job["last_error"].startswith("IntegrityError: ")
    assert life["identity"] not in _current(host.store)


def test_stale_digest_at_run_time_cancels_the_job(host, monkeypatch):
    rev = host.index()
    worker = host.worker(FakeWriter())
    worker.cycle()
    life = _life(host.store, rev, 1)
    path = host.tombstones / life["end_label"]
    mtime = path.stat().st_mtime
    path.write_text("A different note.", encoding="utf-8")
    os.utime(path, (mtime, mtime))
    host.index()
    monkeypatch.setattr(Worker, "_withdraw", lambda self, conn, lives: 0)
    monkeypatch.setattr(Worker, "_enqueue", lambda self, conn, lives: 0)
    writer = FakeWriter()
    stale = host.worker(writer)

    assert stale.cycle()["ran"] == 0

    job = _job(host.store, life["identity"])
    assert (job["digest"], job["state"], job["attempts"]) == (life["digest"], "cancelled", 0)
    assert writer.calls == []


def test_view_follows_the_most_recently_updated_job(host):
    rev = host.index()
    life = _life(host.store, rev, 1)
    with closing(host.store.connect()) as conn, conn:
        for digest, state, updated in (("b", "failed", 100.0), ("a", "queued", 50.0)):
            conn.execute(
                "INSERT INTO summary_jobs(life, digest, template, state, priority, created,"
                " updated) VALUES (?, ?, ?, ?, 2, ?, ?)",
                (life["identity"], digest, TEMPLATE, state, updated, updated),
            )

    view = _view(host.store, rev, 1)

    assert (view["activity"], view["job"]["state"]) == ("failed", "failed")


def test_evidence_is_read_from_one_state_of_the_index(host, monkeypatch):
    """The worker runs beside the indexer, which keeps lives and placement for its newest
    revisions only; a run reads its life, ledger and evidence from one state of the index,
    so revisions made meanwhile cannot take its rows away."""
    host.index()
    original = worker_module.build_ledger

    def ledger_then_index(conn, rev, life_ix):
        ledger = original(conn, rev, life_ix)
        for n in range(3):
            _append(host.live, _entry(host.fixture.base_epoch + 7200 + n, n))
            host.index()
        return ledger

    monkeypatch.setattr(worker_module, "build_ledger", ledger_then_index)
    writer = FakeWriter()

    assert host.worker(writer).cycle()["ran"] == 1

    states = {job["state"] for job in _jobs(host.store).values()}
    assert "failed" not in states and "done" in states
    assert len(writer.calls) == 1


@pytest.mark.parametrize("builder", ["build_ledger", "build_evidence"])
def test_builder_failure_fails_the_job_and_the_queue_moves_on(host, monkeypatch, builder):
    rev = host.index()
    broken = _life(host.store, rev, 4)
    original = getattr(worker_module, builder)

    def build(conn, rev, life_ix, *args):
        if life_ix == broken["ix"]:
            raise RuntimeError(f"cannot read the index for {URL}")
        return original(conn, rev, life_ix, *args)

    monkeypatch.setattr(worker_module, builder, build)
    writer = FakeWriter()
    worker = host.worker(writer)

    assert worker.cycle()["ran"] == 1

    job = _job(host.store, broken["identity"])
    assert (job["state"], job["attempts"], job["attempt_times"]) == ("failed", 1, "[]")
    assert job["next_at"] == host.clock.now + 300
    assert job["last_error"].startswith("RuntimeError: cannot read the index for ")
    assert "model.invalid" not in job["last_error"]
    assert writer.calls == []
    with closing(host.store.connect()) as conn:
        assert worker._requests_today(conn, host.clock.now) == 0

    assert worker.cycle()["ran"] == 1
    assert len(writer.calls) == 1
    assert _job(host.store, _life(host.store, rev, 1)["identity"])["state"] == "done"


def test_jobs_status_counts_each_state(host):
    host.index()
    host.worker(FakeWriter()).cycle()

    status = jobs_status(host.store)

    assert status["done"] == 1 and status["queued"] == 2
    assert {"writing", "failed", "budget", "cancelled", "versions"} <= set(status)
    assert status["versions"] == 1
