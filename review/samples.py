"""Keep one recent, bounded review sample separate from the paid review schedule."""

import json
import sqlite3
import sys
import time
from contextlib import closing

from aurora_history.views_common import (
    NotFound,
    RevisionUnavailable,
    Snapshot,
    SourceFailed,
    call_result,
    raw_line,
)
from review import editions, protocol
from review.evidence import attach_results, choose, excerpt, observation

# Generate more often than the sample expiry. A restarter can miss a paid
# interval if the sample clock and the reviewer's persisted timer drift apart.
SAMPLE_INTERVAL = 60
STARTUP_GRACE = 30
SAMPLE_ERRORS = (
    OSError,
    sqlite3.Error,
    ValueError,
    TypeError,
    LookupError,
    AttributeError,
    RecursionError,
    OverflowError,
    NotFound,
    SourceFailed,
    RevisionUnavailable,
)


def _observed(runtime, conn, snap, life_ix, seq, new, limits):
    item, _, ids = observation(json.loads(raw_line(runtime, conn, seq)), limits)
    calls = conn.execute("SELECT * FROM calls WHERE seq=?", (seq,)).fetchall()
    texts = {call["call_id"]: call_result(snap, call, life_ix)[1] for call in calls}
    attach_results(item, ids, texts, limits)
    return item | {"new": new}


def _window(runtime, cutoff, since=None, count=1):
    """Select turns, mostly from after the last edition's cutoff.

    A request that failed and was sent again is not a turn. Such requests are only counted.
    """
    limits = protocol.limits(count)
    lives = []
    warnings = set()
    cursor = 0
    with closing(runtime.store.connect()) as conn:
        conn.execute("BEGIN")
        snap = Snapshot.load(runtime, conn, {})
        for row in snap.lives[-2:]:
            if row["inexact"]:
                warnings.add("One or more handoff boundaries are approximate.")
            args = (snap.place_rev, row["ix"], cutoff, snap.max_seq)
            where = """FROM placement p JOIN entries e ON e.seq=p.seq
                       WHERE p.rev=? AND p.life_ix=? AND e.stream='core' AND e.epoch<=?
                       AND e.seq<=?"""
            order = " ORDER BY e.epoch,e.seq"
            requests = conn.execute(
                "SELECT e.seq,e.epoch,e.error,p.turn " + where + order, args
            ).fetchall()
            # The last request of a turn is the one that was answered, or the latest attempt.
            found = list({r["turn"]: r for r in requests if r["turn"] is not None}.values())
            seqs = [r[0] for r in found]
            new = len(seqs) if since is None else sum(r[1] > since for r in found)
            cursor = max(cursor, max(seqs, default=0))
            counts = conn.execute(
                """SELECT substr(name,1,64),count(*) AS uses FROM calls WHERE seq IN
                   (SELECT e.seq """
                + where
                + """) GROUP BY 1 ORDER BY uses DESC,1 LIMIT 64""",
                args,
            )
            current = row["end_label"] is None
            life = {
                "number": row["ordinal"],
                "status": "current" if current else "completed",
                "turns": len(seqs),
                "tool_counts": {excerpt(name, 64): total for name, total in counts},
                "new_turns": new,
                "failed_requests": sum(r["error"] is not None for r in requests),
                "sample": [
                    _observed(runtime, conn, snap, row["ix"], seqs[n], n >= len(seqs) - new, limits)
                    for n in choose(len(seqs), None if since is None else new, limits["turns"])
                ],
            }
            if not current:
                note = conn.execute(
                    "SELECT text FROM tombstones WHERE label=?", (row["end_label"],)
                ).fetchone()
                life["handoff"] = excerpt(note[0] if note else "", 1500)
            lives.append(life)
    return {"agent": runtime.n, "lives": lives, "coverage_notes": sorted(warnings)}, cursor


def sources_active(source, now):
    # Each successful watchdog mirror renames a tree into the telemetry root.
    # Its directory time advances even when the original working files are unchanged.
    heartbeat = source.transcripts / ".recorder-alive"
    try:
        return (
            heartbeat.is_file(follow_symlinks=False)
            and protocol.fresh(heartbeat.stat().st_mtime, now, protocol.HEARTBEAT_AGE)
            and protocol.fresh(source.telemetry.stat().st_mtime, now, protocol.HEARTBEAT_AGE)
        )
    except OSError:
        return False


class SampleWriter:
    def __init__(self, folder, report=None):
        self.folder = folder
        self.report = report
        self.next_sample = 0
        self.first_evidence = None

    def close(self):
        (self.folder / "heartbeat.json").unlink(missing_ok=True)

    def update(self, live):
        try:
            self._publish(live, time.time())
        except SAMPLE_ERRORS as exc:
            # Index refresh must continue if sampling or publication fails.
            print(f"Review sample deferred ({type(exc).__name__})", file=sys.stderr, flush=True)

    def _last_cutoff(self, run_id):
        """When the newest saved edition of this run stopped reading, or None before the first."""
        if self.report is None:
            return None
        try:
            report = editions.read(self.report)["report"]
        except (OSError, ValueError, TypeError, AttributeError):
            return None
        return report["cutoff"] if report and report.get("run_id") == run_id else None

    def _publish(self, live, now):
        pulse = self.folder / "heartbeat.json"
        online = [
            runtime
            for runtime in live.history.runtimes.values()
            if runtime.status.get("status") == "ok"
            and runtime.status.get("live_complete")
            and sources_active(runtime.indexer.source, now)
        ]
        if not online:
            pulse.unlink(missing_ok=True)
            return
        base = {"version": protocol.VERSION, "run_id": live.run_id}
        protocol.publish(pulse, base | {"at": now})
        if now < self.next_sample:
            return
        self.next_sample = now + 15
        since = self._last_cutoff(live.run_id)
        windows = []
        cursors = []
        for runtime in live.history.runtimes.values():
            window, cursor = None, 0
            if runtime in online:
                try:
                    window, cursor = _window(runtime, now, since, live.count)
                except SAMPLE_ERRORS:
                    # A rotation during sampling must not discard the other slots.
                    pass
            if window is None:
                window = {
                    "agent": runtime.n,
                    "lives": [],
                    "coverage_notes": ["This agent's evidence was unavailable at the cutoff."],
                }
            windows.append(window)
            cursors.append(cursor)
        if not any(cursors):
            return
        if self.first_evidence is None:
            self.first_evidence = now
        if not all(cursors) and now - self.first_evidence < STARTUP_GRACE:
            return
        message = base | {"cutoff": now, "windows": windows, "cursors": cursors}
        if not protocol.validate_sample(message, live.run_id, live.count, now):
            raise ValueError("Invalid review sample")
        protocol.publish(self.folder / "sample.json", message, protocol.SAMPLE_BYTES)
        self.next_sample = now + SAMPLE_INTERVAL
