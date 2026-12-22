"""Project one fleet from read-only evidence mounts. Nothing here makes a model call."""

import os
import re
import sqlite3
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

from aurora_history.sources import LIVE_NAME, DirectorySource
from aurora_history.views_common import RevisionUnavailable, Snapshot, life_row
from review import health, protocol, residents
from review.records import RecordResponse, Records
from review.samples import sources_active
from stage import codewatch, data, projection

POLL_SECONDS = 5
MAX_HOSTS = 20
SLOT_ERRORS = (
    OSError,
    sqlite3.Error,
    data.DirectoryLimitError,
    ValueError,
    TypeError,
    LookupError,
    AttributeError,
    RecursionError,
    MemoryError,
    OverflowError,
    RevisionUnavailable,
)


def roster(env):
    """Only these non-secret labels enter the observer. Slot numbers determine all paths."""
    project = env["AURORA_RUN_ID"]
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,127}", project):
        raise ValueError("Invalid run identity")
    count = int(env["AURORA_HOSTS"])
    if not 1 <= count <= MAX_HOSTS:
        raise ValueError("Invalid agent count")
    agents = []
    for n in range(1, count + 1):
        model = env[f"HOST{n}_LLM_MODEL"].strip()
        effort = env[f"HOST{n}_REASONING_EFFORT"].strip().lower()
        publish = env[f"HOST{n}_STAGE_PUBLISH_BLOG"].strip().lower()
        if not re.fullmatch(r"[\w./:@+-]{0,180}", model) or not re.fullmatch(
            r"[a-z0-9_-]{0,32}", effort
        ):
            raise ValueError(f"Invalid roster label for slot {n}")
        if publish not in {"0", "no", "off", "false", "1", "yes", "on", "true"}:
            raise ValueError(f"Invalid publication setting for slot {n}")
        agents.append(
            {
                "agent": n,
                "model": model or None,
                "effort": effort,
                "blog_enabled": publish in {"1", "yes", "on", "true"},
            }
        )
    if env.get("AURORA_SOLO") == "1":
        if count != 1:
            raise ValueError("A solo episode needs exactly one agent")
        agents[0]["solo"] = True
    return project, agents


def source_at(root, n):
    base = root / f"agent-{n}"
    return DirectorySource(base / "transcripts", base / "telemetry")


def _lineage(runtime, work, now):
    notes = {
        item["ordinal"]: item.get("sentence", "")
        for item in data.lineage(work, [], limit=projection.LIVES_CAP, now=now)
    }
    with closing(runtime.store.connect()) as conn:
        conn.execute("BEGIN")
        snap = Snapshot.load(runtime, conn, {})
        rows = []
        for life in reversed(snap.lives[-projection.LIVES_CAP - 1 :]):
            row = life_row(life, {"status": "off"})
            rows.append(
                row
                | {
                    "current": row["open"],
                    "exact": not row["inexact"],
                    "edits": row["self_edits"],
                    "summary": notes.get(row["ordinal"], ""),
                }
            )
        result = {
            "now": now,
            "incarnation": rows[0]["ordinal"] if rows else 1,
            "lives": [projection.public_life(row) for row in rows],
            "lives_omitted": len(snap.lives) - len(rows),
        }
    return result, rows[0] if rows else None


class LiveRecords:
    def __init__(self, root, state_dir, *, env=None, samples=None, lives=None):
        self.run_id, self.roster = roster(os.environ if env is None else env)
        self.root = Path(root).resolve()
        self.count = len(self.roster)
        self.history = Records(
            self.root,
            Path(state_dir) / self.run_id,
            self.count,
            source_factory=lambda n: source_at(self.root, n),
        )
        self.history.blog_enabled = {a["agent"]: a["blog_enabled"] for a in self.roster}
        self.edits = {n: codewatch.edit_state() for n in self.history.runtimes}
        self.samples = samples
        self.lives = lives
        self._start_lock = threading.Lock()
        self._poller = None
        self._stopped = threading.Event()
        self._observed = health.marker(state_dir, self.run_id)
        self._current = (0, [a | {"stage": None, "error": "Indexing"} for a in self.roster], {})

    def prepare(self):
        """Start a single background reader. HTTP requests only read the resulting projection."""
        with self._start_lock:
            if self._poller is None:
                self._observed.unlink(missing_ok=True)
                self._poller = threading.Thread(target=self._index_loop, daemon=True)
                self._poller.start()

    def _index_loop(self):
        while not self._stopped.is_set():
            try:
                self.refresh()
                self._observed.touch()
            except Exception as exc:
                # The evidence is written by agents. One bad pass must not end the reader.
                print(f"Observation failed ({type(exc).__name__})", file=sys.stderr, flush=True)
            self._stopped.wait(POLL_SECONDS)

    def refresh(self):
        with self.history.prepare_lock, ThreadPoolExecutor(max_workers=2) as pool:
            rows = list(pool.map(self._slot, self.roster))
            self._current = (
                time.time(),
                [row for row, _ in rows],
                {row["agent"]: lineage for row, lineage in rows if lineage},
            )
        if self.samples and not self._stopped.is_set():
            self.samples.update(self)
        if self.lives and not self._stopped.is_set():
            self.lives.update(self)

    def _slot(self, agent):
        n = agent["agent"]
        runtime = self.history.runtimes[n]
        try:
            roots = self.history.roots(n)
            if not {"transcripts", "telemetry"} <= roots.keys():
                raise OSError("Evidence unavailable")
            self.history._index(runtime)
            now = time.time()
            work = roots["telemetry"] / "work"
            if work.is_symlink():
                raise OSError("Invalid work mirror")
            lineage, current = _lineage(runtime, work, now)
            complete = runtime.status["status"] == "ok" and runtime.status["live_complete"]

            def counts(stats):
                if not complete or not current or not current["current"] or not current["exact"]:
                    return None
                if current["ordinal"] != stats["incarnation"]:
                    return None
                if stats["last_epoch"] and (current["last_epoch"] or 0) < stats["last_epoch"]:
                    return None
                stats["count_source"] = "archived_transcript"
                return current

            transcript = roots["transcripts"] / LIVE_NAME
            events = roots["transcripts"] / "events.jsonl"
            if any(
                path.is_symlink() or (path.exists() and not path.is_file())
                for path in (transcript, events)
            ):
                raise OSError("Invalid recorder file")
            stage = projection.project_snapshot(
                now,
                work=work,
                transcript=transcript,
                events=events,
                diode_dir=roots.get("diode"),
                publish=agent["blog_enabled"],
                edit=codewatch.latest_edit(work, now, memo=self.edits[n]),
                life_counts=counts,
            )
            row = agent | {
                "stage": stage,
                "indexed_at": runtime.status["observed_at"],
                "index_complete": complete,
            }
            if not complete:
                row["error"] = "History index incomplete"
            elif not sources_active(runtime.indexer.source, now):
                row["error"] = "Recorder or workspace mirror is stale"
            return row, lineage
        except SLOT_ERRORS:
            runtime.status = runtime.status | {"status": "unreachable", "live_complete": False}
            return agent | {"stage": None, "error": "Evidence unavailable"}, None

    def close(self):
        self._stopped.set()
        if self._poller and self._poller is not threading.current_thread():
            self._poller.join(timeout=POLL_SECONDS)
        if self.samples:
            self.samples.close()

    def fleet(self):
        captured, agents, _ = self._current
        if captured and time.time() - captured > 6 * POLL_SECONDS:
            agents = [row | {"error": "Last observation is stale"} for row in agents]
        return {
            "mode": "live",
            "review_interval_minutes": protocol.REVIEW_INTERVAL_MINUTES,
            "biographies": residents.STYLE,
            "run_id": self.run_id,
            "captured_at": captured or time.time(),
            "agents": agents,
        }

    def completed_lives(self):
        """Every completed life seen by the last refresh, when biographies are on."""
        known = dict(self.lives.completed) if self.lives else {}
        return [life for n in sorted(known) for life in known[n]]

    def get(self, agent, route, params):
        if type(agent) is not int or not 1 <= agent <= self.count:
            return RecordResponse.json({"error": "unknown_agent"}, 404)
        if route in {"lineage", "snapshot"}:
            _, rows, lineages = self._current
            value = lineages.get(agent) if route == "lineage" else rows[agent - 1].get("stage")
            if value is None:
                return RecordResponse.json({"error": "source_unavailable"}, 503)
            return RecordResponse.json(value)
        return self.history.get(agent, route, params)
