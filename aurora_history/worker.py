"""The life-summary worker, the operator's job commands and the read-side summary view.

The worker writes each ended life's summary from the index, one job per cycle, at the time
the life ends; nothing here runs on a page view, and only the worker calls a model. Jobs are
durable in the host's store, deduplicated by life, source digest and template, and resume
after a restart. The view reads stored versions only.
"""

import hashlib
import json
import re
import time
from collections.abc import Callable
from contextlib import contextmanager

from aurora_history.config import Settings
from aurora_history.store import Store
from aurora_history.summaries import (
    RETRY,
    TEMPLATE,
    Evidence,
    Writer,
    build_evidence,
    build_ledger,
    build_messages,
    build_notes_messages,
    parse_output,
    validate,
)

ERROR_CHARS = 300
READY_SECONDS = 120.0
FRESH_SECONDS = 3_600.0
BACKOFF_SECONDS = 300.0
DAY_SECONDS = 86_400.0
DAILY_ATTEMPTS = 5
JOB_STATES = ("queued", "writing", "failed", "budget", "done", "cancelled")
ACTIVITY = ("queued", "writing", "failed", "budget")
_URL = re.compile(r"[a-zA-Z][a-zA-Z0-9+.-]*://\S+")
CURRENT_VERSION = (
    "SELECT c.life, c.withdrawn, v.* FROM summary_current c"
    " JOIN summary_versions v ON v.id = c.version"
)
SET_CURRENT = (
    "INSERT INTO summary_current(life, version, withdrawn) VALUES (?, ?, 0)"
    " ON CONFLICT(life) DO UPDATE SET version = excluded.version, withdrawn = 0"
)
INSERT_VERSION = (
    "INSERT INTO summary_versions(id, life, rev, digest, template, model, written, life_ended,"
    " coverage, body, ledger, manifest) VALUES (:id, :life, :rev, :digest, :template, :model,"
    " :written, :life_ended, :coverage, :body, :ledger, :manifest)"
)


@contextmanager
def _transaction(conn):
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        yield


class SummaryRejected(Exception):
    """A model output that failed validation twice."""


class BudgetSpent(Exception):
    """The day's request budget ran out before a request; the run stops and stores nothing."""


def _error_text(exc: Exception) -> str:
    """A job's last error: bounded, and with anything shaped like a URL removed."""
    if isinstance(exc, SummaryRejected):
        text = f"validation: {exc}"
    else:
        text = f"{type(exc).__name__}: {exc}"
    return _URL.sub("[url]", text)[:ERROR_CHARS]


class Worker:
    """Writes one host's life summaries, one job per cycle, from the indexer's revisions.

    A life is summarised once it is ready: its ending tombstone is indexed, no archive is
    awaited, and the records have moved past it (a later life's entry is indexed, or two
    minutes have passed with the live file read to its end). Nothing here runs on a page
    view. When disabled, or without a writer, it only keeps withdrawals and stale jobs in
    step with the index, and never enqueues or calls a model.
    """

    def __init__(
        self,
        store: Store,
        writer: Writer | None,
        settings: Settings,
        indexer_state: Callable[[], dict],
        clock: Callable[[], float] = time.time,
    ):
        self.store = store
        self.writer = writer
        self.settings = settings
        self.indexer_state = indexer_state
        self.clock = clock
        conn = store.connect()
        try:
            with _transaction(conn):
                conn.execute(
                    "UPDATE summary_jobs SET state = 'queued', updated = ? WHERE state = 'writing'",
                    (clock(),),
                )
        finally:
            conn.close()

    def cycle(self) -> dict:
        result = {"enqueued": 0, "ran": 0, "withdrawn": 0}
        conn = self.store.connect()
        try:
            rev = self.store.latest_revision(conn)
            if rev is None:
                return result
            lives = conn.execute("SELECT * FROM lives WHERE rev = ? ORDER BY ix", (rev,)).fetchall()
            result["withdrawn"] = self._withdraw(conn, lives)
            if self.settings.enabled and self.writer is not None:
                self._resume(conn)
                result["enqueued"] = self._enqueue(conn, lives)
                result["ran"] = self._run_next(conn, rev)
            return result
        finally:
            conn.close()

    def _withdraw(self, conn, lives) -> int:
        """Withdraw the summaries of lives open again; cancel jobs whose life has changed."""
        by_identity = {life["identity"]: life for life in lives}
        withdrawn = 0
        now = self.clock()
        with _transaction(conn):
            for row in conn.execute("SELECT life, withdrawn FROM summary_current").fetchall():
                life = by_identity.get(row["life"])
                if life is None or bool(row["withdrawn"]) == (life["end_label"] is None):
                    continue
                flag = int(life["end_label"] is None)
                conn.execute(
                    "UPDATE summary_current SET withdrawn = ? WHERE life = ?", (flag, row["life"])
                )
                withdrawn += flag
            pending = conn.execute(
                "SELECT id, life, digest FROM summary_jobs"
                " WHERE state IN ('queued', 'failed', 'budget')"
            ).fetchall()
            for job in pending:
                life = by_identity.get(job["life"])
                if life is None or life["digest"] != job["digest"]:
                    conn.execute(
                        "UPDATE summary_jobs SET state = 'cancelled', updated = ? WHERE id = ?",
                        (now, job["id"]),
                    )
        return withdrawn

    def _ready(self, lives) -> list:
        state = self.indexer_state()
        if state.get("waiting_for_archive"):
            return []
        now = self.clock()
        ready, later = [], False
        for life in reversed(lives):
            has_entries = life["first_seq"] is not None
            if has_entries and life["end_label"] is not None and life["ended"] is not None:
                waited = now - life["ended"] >= READY_SECONDS and state.get("live_complete")
                if later or waited:
                    ready.append(life)
            later = later or has_entries
        return ready[::-1]

    def _enqueue(self, conn, lives) -> int:
        """Queue each ready life whose current summary is not for its digest.

        A life that ended within the hour is written first; a backlog follows, its newest
        life first and then the rest from the oldest.
        """
        current = {
            row["life"]: (row["digest"], row["template"]) for row in conn.execute(CURRENT_VERSION)
        }
        ready = [
            life
            for life in self._ready(lives)
            if current.get(life["identity"]) != (life["digest"], TEMPLATE)
        ]
        if not ready:
            return 0
        versions = {
            (row["life"], row["digest"]): row["id"]
            for row in conn.execute(
                "SELECT id, life, digest FROM summary_versions WHERE template = ? ORDER BY written",
                (TEMPLATE,),
            )
        }
        jobs = {
            (row["life"], row["digest"]): row
            for row in conn.execute(
                "SELECT id, life, digest, state FROM summary_jobs WHERE template = ?", (TEMPLATE,)
            )
        }
        found = [life for life in ready if (life["identity"], life["digest"]) in versions]
        wanted = []
        for life in ready:
            job = jobs.get((life["identity"], life["digest"]))
            if life not in found and (job is None or job["state"] in ("cancelled", "done")):
                wanted.append(life)
        if not found and not wanted:
            return 0
        now = self.clock()
        backlog = [life for life in wanted if now - life["ended"] > FRESH_SECONDS]
        with _transaction(conn):
            for life in found:
                version = versions[(life["identity"], life["digest"])]
                conn.execute(SET_CURRENT, (life["identity"], version))
            for life in wanted:
                priority = 0 if life not in backlog else 1 if life is backlog[-1] else 2
                job = jobs.get((life["identity"], life["digest"]))
                if job is None:
                    conn.execute(
                        "INSERT INTO summary_jobs(life, digest, template, state, priority,"
                        " created, updated) VALUES (?, ?, ?, 'queued', ?, ?, ?)",
                        (life["identity"], life["digest"], TEMPLATE, priority, now, now),
                    )
                else:
                    conn.execute(
                        "UPDATE summary_jobs SET state = 'queued', priority = ?, created = ?,"
                        " updated = ?, next_at = NULL WHERE id = ?",
                        (priority, now, now, job["id"]),
                    )
        return len(wanted)

    def _requests_today(self, conn, now: float) -> int:
        """Model requests made by every job in the last 24 hours."""
        rows = conn.execute("SELECT attempt_times FROM summary_jobs WHERE attempt_times != '[]'")
        return sum(
            1
            for row in rows
            for attempt in json.loads(row[0])
            for t in attempt["requests"]
            if t > now - DAY_SECONDS
        )

    def _spent(self, conn) -> bool:
        return self._requests_today(conn, self.clock()) >= self.settings.daily_requests

    def _resume(self, conn) -> None:
        """Requeue jobs stopped by the budget once the last 24 hours leave room again."""
        if self._spent(conn):
            return
        with _transaction(conn):
            conn.execute(
                "UPDATE summary_jobs SET state = 'queued', updated = ? WHERE state = 'budget'",
                (self.clock(),),
            )

    def _pause(self, conn, job_id: int) -> None:
        with _transaction(conn):
            conn.execute(
                "UPDATE summary_jobs SET state = 'budget', updated = ? WHERE id = ?",
                (self.clock(), job_id),
            )

    def _run_next(self, conn, rev: int) -> int:
        """Run the most urgent due job, unless the day's request budget is spent.

        A spent budget leaves every job as it is; only a run the budget stopped part-way
        becomes ``budget``. ``attempt_times`` holds one ``{"at", "requests"}`` record per
        run, with one time per model request, so the budget counts requests and the retry
        limit counts runs.
        """
        now = self.clock()
        if self._spent(conn):
            return 0
        job = conn.execute(
            "SELECT * FROM summary_jobs WHERE state = 'queued'"
            " OR (state = 'failed' AND next_at <= ?) ORDER BY priority, created, id LIMIT 1",
            (now,),
        ).fetchone()
        if job is None:
            return 0
        life = conn.execute(
            "SELECT * FROM lives WHERE rev = ? AND identity = ?", (rev, job["life"])
        ).fetchone()
        attempts = [
            attempt
            for attempt in json.loads(job["attempt_times"])
            if max([attempt["at"], *attempt["requests"]]) > now - DAY_SECONDS
        ] + [{"at": now, "requests": []}]
        with _transaction(conn):
            conn.execute(
                "UPDATE summary_jobs SET state = 'writing', attempts = attempts + 1,"
                " attempt_times = ?, updated = ? WHERE id = ?",
                (json.dumps(attempts), now, job["id"]),
            )
        try:
            if life is None or life["digest"] != job["digest"]:
                raise LookupError("the life no longer has this digest")
            written = self._write(
                conn, rev, life, lambda messages: self._ask(conn, job, attempts, messages)
            )
        except BudgetSpent:
            self._pause(conn, job["id"])
            return 1
        except Exception as exc:
            self._fail(conn, job, attempts, exc)
            return 1
        self._store(conn, job, life, *written)
        return 1

    def _ask(self, conn, job, attempts: list[dict], messages: list[dict]) -> str:
        """One model request, refused before it is sent when the day's budget is spent."""
        if self._spent(conn):
            raise BudgetSpent()
        attempts[-1]["requests"].append(self.clock())
        with _transaction(conn):
            conn.execute(
                "UPDATE summary_jobs SET attempt_times = ? WHERE id = ?",
                (json.dumps(attempts), job["id"]),
            )
        return self.writer.complete(messages)

    def _write(self, conn, rev: int, life, ask: Callable) -> tuple[dict, dict, Evidence]:
        """Notes per chunk when there are several, then the summary, retried once if invalid."""
        ledger = build_ledger(conn, rev, life["ix"])
        evidence = build_evidence(
            conn, rev, life["ix"], self.settings.chunk_chars, self.settings.max_chunks
        )
        notes = None
        if len(evidence.chunks) > 1:
            notes = [ask(build_notes_messages(evidence, n)) for n in range(len(evidence.chunks))]
        messages = build_messages(evidence, ledger, notes)
        reply = ask(messages)
        output = parse_output(reply)
        errors = validate(output, evidence.manifest, evidence.coverage)
        if errors:
            messages += [
                {"role": "assistant", "content": reply},
                {"role": "user", "content": RETRY.format(errors="; ".join(errors))},
            ]
            output = parse_output(ask(messages))
            errors = validate(output, evidence.manifest, evidence.coverage)
        if errors:
            raise SummaryRejected("; ".join(errors))
        return output, ledger, evidence

    def _fail(self, conn, job, attempts: list[dict], exc: Exception) -> None:
        """Back off from 300 s, doubling; five runs in a day wait for the oldest to age out."""
        now = self.clock()
        next_at = now + BACKOFF_SECONDS * 2 ** job["attempts"]
        started = [attempt["at"] for attempt in attempts if attempt["at"] > now - DAY_SECONDS]
        if len(started) >= DAILY_ATTEMPTS:
            next_at = max(next_at, min(started) + DAY_SECONDS)
        with _transaction(conn):
            conn.execute(
                "UPDATE summary_jobs SET state = 'failed', last_error = ?, next_at = ?,"
                " updated = ? WHERE id = ?",
                (_error_text(exc), next_at, now, job["id"]),
            )

    def _store(self, conn, job, life, output: dict, ledger: dict, evidence: Evidence) -> None:
        """Store the version and make it current together, if its life is still unchanged."""
        written = self.clock()
        identity, digest = life["identity"], job["digest"]
        material = f"{identity}\n{digest}\n{TEMPLATE}\n{written!r}"
        body = {
            "paragraphs": [
                [{"text": s["text"].strip(), "cites": list(dict.fromkeys(s["cites"]))} for s in p]
                for p in output["paragraphs"]
            ]
        }
        row = {
            "id": hashlib.sha256(material.encode("utf-8")).hexdigest()[:24],
            "life": identity,
            "rev": life["rev"],
            "digest": digest,
            "template": TEMPLATE,
            "model": self.writer.model,
            "written": written,
            "life_ended": life["ended"],
            "coverage": evidence.coverage,
            "body": json.dumps(body, ensure_ascii=False),
            "ledger": json.dumps(ledger, ensure_ascii=False),
            "manifest": json.dumps(evidence.manifest, ensure_ascii=False),
        }
        with _transaction(conn):
            latest = self.store.latest_revision(conn)
            still = conn.execute(
                "SELECT 1 FROM lives WHERE rev = ? AND identity = ? AND digest = ?",
                (latest, identity, digest),
            ).fetchone()
            state = "done" if still else "cancelled"
            if still:
                conn.execute(INSERT_VERSION, row)
                conn.execute(SET_CURRENT, (identity, row["id"]))
            conn.execute(
                "UPDATE summary_jobs SET state = ?, last_error = NULL, next_at = NULL,"
                " updated = ? WHERE id = ?",
                (state, written, job["id"]),
            )


# Operator commands and the read side.


def _update(store: Store, sql: str) -> int:
    conn = store.connect()
    try:
        with _transaction(conn):
            return conn.execute(sql).rowcount
    finally:
        conn.close()


def jobs_status(store: Store) -> dict:
    """How many jobs are in each state, and how many versions are stored."""
    conn = store.connect()
    try:
        status = dict.fromkeys(JOB_STATES, 0)
        for state, count in conn.execute("SELECT state, COUNT(*) FROM summary_jobs GROUP BY state"):
            status[state] = count
        status["versions"] = conn.execute("SELECT COUNT(*) FROM summary_versions").fetchone()[0]
        return status
    finally:
        conn.close()


def jobs_retry(store: Store) -> int:
    """Requeue every failed job now rather than after its backoff."""
    return _update(
        store, "UPDATE summary_jobs SET state = 'queued', next_at = NULL WHERE state = 'failed'"
    )


def jobs_resume(store: Store) -> int:
    """Requeue every job paused by the daily budget."""
    return _update(store, "UPDATE summary_jobs SET state = 'queued' WHERE state = 'budget'")


def _version_view(row) -> dict:
    manifest = json.loads(row["manifest"])
    paragraphs = [
        [
            {"text": s["text"], "cites": [manifest[t] for t in s["cites"] if t in manifest]}
            for s in paragraph
        ]
        for paragraph in json.loads(row["body"])["paragraphs"]
    ]
    return {
        "id": row["id"],
        "template": row["template"],
        "written_at": row["written"],
        "life_ended_at": row["life_ended"],
        "model": row["model"],
        "paragraphs": paragraphs,
        "ledger": json.loads(row["ledger"]),
    }


def summary_view(conn, rev: int, life_row, enabled: bool) -> dict:
    """One life's SummaryView as the reader's revision shows it; it never calls a model.

    An open life shows its stored summary as withdrawn when the summary was written at or
    before this revision, so the life had ended and is open again; a reader whose revision
    predates the summary sees the life still recording.
    """
    identity = life_row["identity"]
    current = conn.execute(f"{CURRENT_VERSION} WHERE c.life = ?", (identity,)).fetchone()
    job = conn.execute(
        "SELECT state, attempts, last_error FROM summary_jobs WHERE life = ?"
        " ORDER BY id DESC LIMIT 1",
        (identity,),
    ).fetchone()
    if life_row["end_label"] is None:
        withdrawn = current is not None and (current["withdrawn"] or current["rev"] <= rev)
        status = "withdrawn" if withdrawn else "recording"
    elif life_row["first_seq"] is None:
        status = "no_entries"
    else:
        status = "available" if current is not None else "absent"
    version = _version_view(current) if status in ("available", "withdrawn") else None
    freshness = None
    if version is not None:
        freshness = "current" if current["digest"] == life_row["digest"] else "older"
    activity = "off"
    if enabled:
        activity = job["state"] if job is not None and job["state"] in ACTIVITY else "idle"
    return {
        "status": status,
        "activity": activity,
        "freshness": freshness,
        "coverage": None if version is None else current["coverage"],
        "version": version,
        "job": None if job is None else dict(job),
    }
