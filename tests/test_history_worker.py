import hashlib
import json
import os
import urllib.error
from contextlib import closing
from dataclasses import dataclass

import pytest

from aurora_history import config, summaries
from aurora_history.store import Store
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
    _rows,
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

    monkeypatch.setattr(summaries.urllib.request, "urlopen", urlopen)
    host.index()
    worker = host.worker(HttpWriter(URL, KEY, "m-1", 30.0))

    assert worker.cycle()["ran"] == 1
    (job,) = [job for job in _jobs(host.store).values() if job["state"] == "failed"]
    assert job["last_error"]
    assert KEY not in job["last_error"] and "model.invalid" not in job["last_error"]


# The worker.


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
    worker = host.worker(writer, daily_requests=1)

    assert worker.cycle()["ran"] == 1
    assert worker.cycle()["ran"] == 0

    assert len(writer.calls) == 1
    assert _job(host.store, life)["state"] == "queued"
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
    assert [(job["digest"] == life["digest"], job["state"]) for job in jobs] == [
        (True, "cancelled"),
        (False, "done"),
    ]
    assert jobs[1]["priority"] == 1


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


def test_budget_is_checked_before_every_request(host):
    rev = host.index()
    life = _life(host.store, rev, 4)
    _, evidence = _materials(host.store, rev, 3, chunk_chars=300, max_chunks=8)
    assert len(evidence.chunks) + 1 >= 4
    writer = FakeWriter()
    worker = host.worker(writer, chunk_chars=300, max_chunks=8, daily_requests=3)

    assert worker.cycle()["ran"] == 1

    assert len(writer.calls) == 3
    job = _job(host.store, life["identity"])
    assert job["state"] == "budget"
    assert job["last_error"] is None
    (attempt,) = json.loads(job["attempt_times"])
    assert len(attempt["requests"]) == 3
    assert _rows(host.store, "SELECT * FROM summary_versions") == []
    assert life["identity"] not in _current(host.store)
    assert worker.cycle()["ran"] == 0
    assert len(writer.calls) == 3
    assert _view(host.store, rev, 4)["activity"] == "budget"
    others = [_job(host.store, _life(host.store, rev, n)["identity"]) for n in (1, 2)]
    assert [job["state"] for job in others] == ["queued", "queued"]


def _paused(host) -> tuple[dict, FakeWriter, Worker, int]:
    """Life 4's job stopped part-way by a budget of three requests."""
    rev = host.index()
    life = _life(host.store, rev, 4)
    writer = FakeWriter()
    worker = host.worker(writer, chunk_chars=300, max_chunks=8, daily_requests=3)
    worker.cycle()
    assert _job(host.store, life["identity"])["state"] == "budget"
    return life, writer, worker, rev


def test_budget_paused_job_resumes_on_its_own_when_the_day_has_room(host):
    life, writer, worker, rev = _paused(host)
    paused_at = host.clock.now

    host.clock.now = paused_at + 3_600
    assert worker.cycle()["ran"] == 0
    assert _job(host.store, life["identity"])["state"] == "budget"
    assert len(writer.calls) == 3

    host.clock.now = paused_at + DAY
    assert worker.cycle()["ran"] == 1
    assert len(writer.calls) == 6
    job = _job(host.store, life["identity"])
    assert job["attempts"] == 2
    (attempt,) = json.loads(job["attempt_times"])
    assert (attempt["at"], len(attempt["requests"])) == (host.clock.now, 3)

    roomy = host.worker(writer, chunk_chars=300, max_chunks=8, daily_requests=50)
    assert roomy.cycle()["ran"] == 1
    assert _job(host.store, life["identity"])["state"] == "done"
    assert _view(host.store, rev, 4)["status"] == "available"


def test_jobs_resume_requeues_a_paused_job_for_the_operator(host):
    life, writer, worker, _ = _paused(host)

    assert jobs_status(host.store)["budget"] == 1
    assert jobs_resume(host.store) == 1

    assert _job(host.store, life["identity"])["state"] == "queued"
    assert worker.cycle()["ran"] == 0
    assert _job(host.store, life["identity"])["state"] == "queued"
    assert len(writer.calls) == 3


def test_jobs_status_counts_each_state(host):
    host.index()
    host.worker(FakeWriter()).cycle()

    status = jobs_status(host.store)

    assert status["done"] == 1 and status["queued"] == 2
    assert {"writing", "failed", "budget", "cancelled", "versions"} <= set(status)
    assert status["versions"] == 1
