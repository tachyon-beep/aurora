"""Hand each life to the reviewer as bounded evidence, during the life and after its end."""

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


def identity(run_id, agent, life):
    """Named after the life's start, so that an address outlasts the updates and the ending."""
    return f"{agent}-{residents.digest(json.dumps([run_id, life['identity']]))[:16]}"


def _former_identity(agent, life):
    """Articles were named after the end of the life until 2026-12-22."""
    return f"{agent}-{residents.digest(life['end_label'])[:16]}"


def _parts(conn, rev, ix, noted, turns):
    """The record in parts, without the text of the parts that the notes already cover.

    The record of a life that goes on is split after every UPDATE_TURNS turns, so that later
    updates can use the notes. A completed life keeps only the splits that its notes rely on.
    Its other turns share parts, because the number of parts is limited.
    """
    while True:
        built = summaries.build_evidence(
            conn,
            rev,
            ix,
            residents.CHUNK_CHARS,
            len(noted) + residents.MAX_CHUNKS,
            block=residents.UPDATE_TURNS,
            blocked=len(noted) if turns is None else None,
            through=turns,
        )
        texts = [_KEY.sub("[redacted]", c)[: residents.CHUNK_CHARS] for c in built.chunks if c]
        digests = [residents.digest(text) for text in texts]
        same = len(residents.covered(noted, digests))
        if same == len(noted):
            break
        noted = noted[:same]
    return built, [
        {"digest": digest, "text": None if n < same else text}
        for n, (digest, text) in enumerate(zip(digests, texts, strict=True))
    ]


def _counts(conn, rev, ix, entries):
    """The errors, self-edits and tool calls in the first entries of a life that goes on."""
    first = "SELECT seq FROM placement WHERE rev=? AND life_ix=? ORDER BY seq LIMIT ?"
    given = (rev, ix, entries)
    errors = "SELECT count(*) FROM entries WHERE coalesce(error,'')<>'' AND seq IN"
    calls = "SELECT name, count(*), coalesce(sum(self_edit),0) FROM calls WHERE seq IN"
    rows = conn.execute(f"{calls} ({first}) GROUP BY name ORDER BY 2 DESC, 1", given).fetchall()
    return {
        "errors": conn.execute(f"{errors} ({first})", given).fetchone()[0],
        "self_edits": sum(row[2] for row in rows),
        "tools": [{"name": row[0], "count": row[1]} for row in rows],
    }


def evidence(conn, snap, life, run_id, agent, model, noted=(), turns=None):
    """The record of a life, or of its first turns while it goes on."""
    rev, ix = snap.place_rev, life["ix"]
    built, chunks = _parts(conn, rev, ix, noted, turns)
    times = dict(
        conn.execute(
            "SELECT e.key,e.epoch FROM placement p JOIN entries e ON e.seq=p.seq"
            " WHERE p.rev=? AND p.life_ix=?",
            (rev, ix),
        )
    )
    refs = {}
    for token, source in built.manifest.items():
        if source["type"] == "entry":
            refs[token] = {"key": source["key"], "at": times.get(source["key"])}
        elif source["type"] == "tombstone":
            refs[token] = {"key": None, "at": life["began"] if token == "T1" else life["ended"]}
    if turns is None:
        counts = {k: life[k] for k in ("self_edits", "errors")}
        counts["tools"] = summaries.build_ledger(conn, rev, ix)["tools"]
        as_of = None
    else:
        counts = _counts(conn, rev, ix, built.coverage_detail["expected"])
        as_of = max(ref["at"] for ref in refs.values() if ref["at"] is not None)
    return {
        "version": residents.VERSION,
        "run_id": run_id,
        "id": identity(run_id, agent, life),
        "agent": agent,
        "model": model or "",
        "ordinal": life["ordinal"],
        "began": life["began"],
        "ended": life["ended"],
        "ending": life["ending_kind"] or "",
        "as_of": as_of,
        "turns": life["turns"] if turns is None else turns,
        "self_edits": counts["self_edits"],
        "errors": counts["errors"],
        "tools": {t["name"][:64]: t["count"] for t in counts["tools"][:64]},
        "coverage": built.coverage,
        "chunks": chunks,
        "refs": refs,
    }


class LifeWriter:
    """Keeps at most one evidence file for each agent.

    Completed lives come first, the oldest without a final article before the others. Then
    the current life is due for an update when it has completed enough turns since the last.
    """

    def __init__(self, samples, articles):
        self.samples = samples
        self.articles = articles
        self.completed = {}
        # What each agent's evidence file is for, and how many parts it left out as noted.
        self.sent = {}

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

    def _name(self, run_id, agent, life):
        """The name of a life's article. One that is already finished keeps its former name."""
        if life["end_label"] is not None:
            former = _former_identity(agent, life)
            if residents.finished(self.articles, former):
                return former
        return identity(run_id, agent, life)

    def _due(self, run_id, agent, lives, now):
        """The life to write about next and the update, or None when nothing is due."""
        for life in lives:
            name = self._name(run_id, agent, life)
            if life["end_label"] is None:
                turns = (life["turns"] - 1) // residents.UPDATE_TURNS * residents.UPDATE_TURNS
                if turns > 0 and not residents.finished(self.articles, name, turns):
                    return life, name, turns
            elif life["ended"] is not None and now - life["ended"] < SETTLE_SECONDS:
                return None
            elif not residents.finished(self.articles, name):
                return life, name, None
        return None

    def _next(self, runtime, run_id, agent, model, now):
        with closing(runtime.store.connect()) as conn:
            conn.execute("BEGIN")
            snap = Snapshot.load(runtime, conn, {})
            lives = [life for life in snap.lives if life["turns"]]
            self.completed[agent] = [
                {"id": self._name(run_id, agent, life), "agent": agent, "model": model or ""}
                | {k: life[k] for k in ("ordinal", "began", "ended", "turns")}
                for life in lives
                if life["end_label"] is not None
            ]
            due = self._due(run_id, agent, lives, now)
            target = due and due[1:]
            waiting = False
            for (name, turns), path in residents.pending(self.samples).items():
                if name.startswith(f"{agent}-"):
                    if (name, turns) == target:
                        waiting = True
                    else:
                        path.unlink()
            if due is None:
                return
            life, name, turns = due
            noted = (residents.progress(self.articles, name) or {}).get("notes", [])
            sent, left_out = self.sent.get(agent, (None, 0))
            if waiting and sent == target and len(noted) >= left_out:
                return
            message = evidence(conn, snap, life, run_id, agent, model, noted, turns)
            message = json.loads(json.dumps(message, allow_nan=False))
            if not residents.valid_evidence(message, run_id, name, turns):
                raise ValueError("Invalid life evidence")
            path = residents.evidence_path(self.samples, name, turns)
            protocol.publish(path, message, residents.EVIDENCE_BYTES)
            self.sent[agent] = target, sum(c["text"] is None for c in message["chunks"])
