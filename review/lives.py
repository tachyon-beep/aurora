"""Hand each completed life to the reviewer as one bounded evidence file."""

import hashlib
import json
import re
import sqlite3
import sys
import time
from contextlib import closing

from aurora_history import summaries
from aurora_history.views_common import NotFound, RevisionUnavailable, Snapshot, SourceFailed
from review import protocol, residents

# The last records of a life can reach the index shortly after its ending.
SETTLE_SECONDS = 60
_KEY = re.compile(r"sk-(?:proj-)?[A-Za-z0-9_-]{20,}")
ERRORS = (
    OSError,
    sqlite3.Error,
    ValueError,
    TypeError,
    LookupError,
    AttributeError,
    RecursionError,
    MemoryError,
    OverflowError,
    NotFound,
    SourceFailed,
    RevisionUnavailable,
)


def identity(agent, life):
    """Named after the ending, which stays the same if earlier lives are renumbered."""
    return f"{agent}-{hashlib.sha256(life['end_label'].encode()).hexdigest()[:16]}"


def evidence(conn, snap, life, run_id, agent, model):
    built = summaries.build_evidence(
        conn, snap.place_rev, life["ix"], residents.CHUNK_CHARS, residents.MAX_CHUNKS
    )
    times = dict(
        conn.execute(
            "SELECT e.key,e.epoch FROM placement p JOIN entries e ON e.seq=p.seq"
            " WHERE p.rev=? AND p.life_ix=?",
            (snap.place_rev, life["ix"]),
        )
    )
    refs = {}
    for token, source in built.manifest.items():
        if source["type"] == "entry":
            refs[token] = {"key": source["key"], "at": times.get(source["key"])}
        elif source["type"] == "tombstone":
            refs[token] = {"key": None, "at": life["began"] if token == "T1" else life["ended"]}
    tools = summaries.build_ledger(conn, snap.place_rev, life["ix"])["tools"]
    return {
        "version": residents.VERSION,
        "run_id": run_id,
        "id": identity(agent, life),
        "agent": agent,
        "model": model or "",
        "ordinal": life["ordinal"],
        "began": life["began"],
        "ended": life["ended"],
        "ending": life["ending_kind"] or "",
        "turns": life["turns"],
        "self_edits": life["self_edits"],
        "errors": life["errors"],
        "tools": {t["name"][:64]: t["count"] for t in tools[:64]},
        "coverage": built.coverage,
        "chunks": [_KEY.sub("[redacted]", c)[: residents.CHUNK_CHARS] for c in built.chunks if c],
        "refs": refs,
    }


class LifeWriter:
    """Keeps at most one evidence file for each agent, for its oldest life without an article."""

    def __init__(self, samples, articles):
        self.samples = samples
        self.articles = articles
        self.completed = {}

    def update(self, live):
        models = {a["agent"]: a["model"] for a in live.roster}
        for n, runtime in live.history.runtimes.items():
            status = runtime.status
            if status.get("status") != "ok" or not status.get("live_complete"):
                continue
            try:
                self._next(runtime, live.run_id, n, models[n], time.time())
            except ERRORS as exc:
                print(f"Life evidence deferred ({type(exc).__name__})", file=sys.stderr, flush=True)

    def _next(self, runtime, run_id, agent, model, now):
        with closing(runtime.store.connect()) as conn:
            conn.execute("BEGIN")
            snap = Snapshot.load(runtime, conn, {})
            ended = [life for life in snap.lives if life["end_label"] is not None and life["turns"]]
            self.completed[agent] = [
                {"id": identity(agent, life), "agent": agent, "model": model or ""}
                | {k: life[k] for k in ("ordinal", "began", "ended", "turns")}
                for life in ended
            ]
            for name, path in residents.pending(self.samples).items():
                if name.startswith(f"{agent}-"):
                    if not residents.finished(self.articles, name):
                        return
                    path.unlink()
            for life in ended:
                if life["ended"] is not None and now - life["ended"] < SETTLE_SECONDS:
                    return
                name = identity(agent, life)
                if residents.finished(self.articles, name):
                    continue
                message = evidence(conn, snap, life, run_id, agent, model)
                message = json.loads(json.dumps(message, allow_nan=False))
                if not residents.valid_evidence(message, run_id, name):
                    raise ValueError("Invalid life evidence")
                path = residents.evidence_path(self.samples, name)
                protocol.publish(path, message, residents.EVIDENCE_BYTES)
                return
