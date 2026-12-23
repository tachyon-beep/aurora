"""Single-writer review schedule. Only this container can issue paid review requests."""

import fcntl
import http.client
import os
import re
import signal
import sys
import threading
import time
from pathlib import Path

from review import biographer, editions, model, protocol, residents

# Gives the agents time to do something worth reviewing after a start.
START_DELAY = 600
# An agent decides when its life ends and how fast its turns pass, so this interval bounds
# what endings and updates can cost.
ARTICLE_INTERVAL = 1800
# A long life can need over 40 requests at once, so the requests in one UTC day are limited too.
ARTICLE_DAILY_CALLS = int(os.environ.get("REVIEW_BIOGRAPHY_DAILY_CALLS") or 50)
if ARTICLE_DAILY_CALLS < 1:
    raise ValueError("REVIEW_BIOGRAPHY_DAILY_CALLS must be positive")
SPARE_CALLS = 2
RETRY_DELAY = 300


class Reviewer:
    def __init__(self, run_id, count, inputs, outputs, secret):
        if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,127}", run_id) or not 1 <= count <= 20:
            raise ValueError("Invalid reviewer roster")
        self.run_id = run_id
        self.count = count
        self.inputs = inputs
        self.outputs = outputs
        self.secret = secret

    def tick(self, now=None):
        with (self.outputs / ".review.lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return False
            return self._attempt(time.time() if now is None else now)

    def _attempt(self, now):
        state = self.outputs / "attempt.json"
        report = self.outputs / "review.json"
        prior = [0] * self.count
        cutoff = 0
        try:
            old = protocol.read_json(state)
        except FileNotFoundError:
            if report.exists() or editions.archive(report).exists():
                raise ValueError("Missing schedule state for existing editions")
        else:
            if (
                old.get("run_id") != self.run_id
                or old.get("version") != protocol.STATE_VERSION
                or not protocol.valid_cursors(old.get("cursors"), self.count)
                or not protocol.fresh(old.get("attempted"), now, 1e11)
                or not protocol.fresh(old.get("cutoff"), old["attempted"], protocol.SAMPLE_AGE)
            ):
                raise ValueError("Invalid review schedule state")
            if now - old["attempted"] < protocol.INTERVAL:
                return False
            cutoff, prior = old["cutoff"], old["cursors"]
        key = self.secret.read_text().strip()
        if not key:
            return False
        try:
            pulse = protocol.read_json(self.inputs / "heartbeat.json")
            if (
                pulse.get("version") != protocol.VERSION
                or pulse.get("run_id") != self.run_id
                or not protocol.fresh(pulse.get("at"), now, protocol.HEARTBEAT_AGE)
            ):
                return False
            sample = protocol.read_json(self.inputs / "sample.json", protocol.SAMPLE_BYTES)
        except FileNotFoundError:
            return False
        if (
            not protocol.validate_sample(sample, self.run_id, self.count, now)
            or sample["cutoff"] <= cutoff
            or sample["cutoff"] > pulse["at"]
        ):
            return False
        seen = [max(old, new) for old, new in zip(prior, sample["cursors"], strict=True)]
        if seen == prior:
            return False
        # Reserve this interval before networking. An interrupted paid call is never retried.
        protocol.publish(
            state,
            {
                "version": protocol.STATE_VERSION,
                "run_id": self.run_id,
                "attempted": now,
                "cutoff": sample["cutoff"],
                "cursors": seen,
            },
            durable=True,
        )
        previous = self._last_edition(report)
        result = model.compose_report(sample["windows"], key, sample["cutoff"], previous)
        editions.publish(report, result | {"run_id": self.run_id})
        return True

    def _last_edition(self, path):
        """The newest edition of this run, so that the next one can continue from it."""
        try:
            edition = editions.read(path)["report"]
        except (OSError, ValueError, TypeError, AttributeError):
            return None
        return edition if edition and edition.get("run_id") == self.run_id else None

    def biography(self, now=None):
        """Make at most one paid call towards one article: a final one or an update."""
        with (self.outputs / ".review.lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return False
            return self._write_life(time.time() if now is None else now)

    def _reserve_article_call(self, now):
        """Count one more article request in this UTC day, or refuse it."""
        path = self.outputs / "article-calls.json"
        day = int(now // 86400)
        try:
            used = protocol.read_json(path)
        except FileNotFoundError:
            used = {"day": day, "calls": 0}
        if type(used.get("day")) is not int or type(used.get("calls")) is not int:
            raise ValueError("Invalid count of article requests")
        calls = used["calls"] if used["day"] == day else 0
        if calls >= ARTICLE_DAILY_CALLS:
            return False
        protocol.publish(path, {"day": day, "calls": calls + 1}, durable=True)
        return True

    def _next_article(self, folder, now):
        """The evidence to work on and the state of that work, or None when nothing may start."""
        waiting = []
        for (name, turns), path in residents.pending(self.inputs).items():
            if int(name.partition("-")[0]) > self.count or residents.finished(folder, name, turns):
                continue
            work = residents.progress(folder, name)
            begun = work is not None and work["target"] == turns
            # Finish what has been started, then prefer completed lives, then the longest wait.
            order = (not begun, turns is not None, work["started"] if work else 0, name)
            waiting.append((order, name, turns, path, work, begun))
        if not waiting:
            return None
        _, name, turns, path, work, begun = min(waiting, key=lambda item: item[0])
        if not begun:
            started = [
                protocol.read_json(p, residents.WORK_BYTES)["started"]
                for p in folder.glob("*.work")
            ]
            if started and now - max(started) < ARTICLE_INTERVAL:
                return None
        elif now < work["retry"]:
            return None
        evidence = protocol.read_json(path, residents.EVIDENCE_BYTES)
        if not residents.valid_evidence(evidence, self.run_id, name, turns):
            raise ValueError("Invalid life evidence")
        # Notes on earlier parts of the same record are kept, so no part is paid for twice.
        digests = [chunk["digest"] for chunk in evidence["chunks"]]
        notes = residents.covered(work["notes"] if work else [], digests)
        missing = len(digests) - len(notes)
        if missing and any(c["text"] is None for c in evidence["chunks"][len(notes) :]):
            raise ValueError("Life evidence relies on missing notes")
        if not begun:
            work = {"target": turns, "started": now, "calls": 0, "failed": False, "retry": 0}
            work["usage"] = {"input_tokens": 0, "output_tokens": 0}
            work["allowed"] = SPARE_CALLS + (
                1 if self._at_once(turns, notes, missing) else missing + 1
            )
        # Only what a request can carry is stored, so the notes on a long life stay bounded.
        short = biographer.shorten([n["note"] for n in notes])
        work["notes"] = [n | {"note": s} for n, s in zip(notes, short, strict=True)]
        return evidence, work

    @staticmethod
    def _at_once(turns, notes, missing):
        """A completed life in one part needs no notes. A current one is noted for later updates."""
        return turns is None and not notes and missing == 1

    def _write_life(self, now):
        folder = residents.folder(self.outputs / "review.json")
        key = self.secret.read_text().strip()
        if not key:
            return False
        chosen = self._next_article(folder, now)
        if chosen is None:
            return False
        evidence, work = chosen
        name, turns, notes = evidence["id"], work["target"], work["notes"]
        missing = len(evidence["chunks"]) - len(notes)
        noting = missing > 0 and not self._at_once(turns, notes, missing)
        if not self._reserve_article_call(now):
            return False
        folder.mkdir(mode=0o700, exist_ok=True)
        state = folder / f"{name}.work"
        # Count the call before networking, so an interrupted one still uses up an attempt.
        work["calls"] += 1
        work["retry"] = now + RETRY_DELAY
        if work["calls"] > work["allowed"]:
            work["failed"] = True
        protocol.publish(state, work, residents.WORK_BYTES, durable=True)
        if work["failed"]:
            raise RuntimeError("Too many failed calls for one article")
        path = folder / f"{name}.json"
        if noting:
            result, usage = biographer.take_notes(evidence, [n["note"] for n in notes], key)
            notes.append({"digest": evidence["chunks"][len(notes)]["digest"], "note": result})
        else:
            literal = residents.STYLE == "literal"
            known = residents.articles(folder)
            earlier = [
                a
                for a in known
                if a["agent"] == evidence["agent"] and (a["began"] or 0) < (evidence["began"] or 0)
            ]
            predecessor = None
            if earlier:
                summary = residents.summary(earlier[-1])
                predecessor = {k: summary[k] for k in ("name", "description")}
            previous = next((a for a in known if (a["id"], a["literal"]) == (name, literal)), None)
            result, usage = biographer.write(
                evidence, [n["note"] for n in notes], predecessor, previous, key, literal
            )
        work["retry"] = 0
        for k in usage:
            work["usage"][k] += usage[k]
        if not noting:
            facts = {k: evidence[k] for k in residents.FACTS | {"id", "run_id", "coverage"}}
            article = (
                result
                | facts
                | {
                    "literal": literal,
                    "factual": True,
                    "written": now,
                    "written_by": model.MODEL,
                }
            )
            article |= {"usage": work["usage"], "calls": work["calls"]}
            protocol.publish(path, article, residents.ARTICLE_BYTES, durable=True)
            if turns is None:
                work["notes"] = []
        protocol.publish(state, work, residents.WORK_BYTES, durable=True)
        return not noting


def main():
    service = Reviewer(
        os.environ["AURORA_RUN_ID"],
        int(os.environ["AURORA_HOSTS"]),
        Path("/samples"),
        Path("/editions"),
        Path("/run/secrets/review_key"),
    )
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    jobs = [(service.tick, "Published an Astra Review edition")]
    if residents.STYLE != "off":
        jobs.append((service.biography, "Published an article"))
    stop.wait(START_DELAY)
    while not stop.is_set():
        for job, done in jobs:
            if not stop.is_set():
                _run(job, done)
        stop.wait(5)


def _run(job, done):
    try:
        if job():
            print(done, flush=True)
    except (
        OSError,
        http.client.HTTPException,
        ValueError,
        LookupError,
        RuntimeError,
        TypeError,
        AttributeError,
        OverflowError,
    ) as exc:
        # A provider failure can include request details. Do not emit its text.
        print(f"Review deferred ({type(exc).__name__})", file=sys.stderr, flush=True)


if __name__ == "__main__":
    main()
