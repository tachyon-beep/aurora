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

from review import editions, model, protocol

# Gives the agents time to do something worth reviewing after a start.
START_DELAY = 600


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
                or old.get("version") != protocol.VERSION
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
                "version": protocol.VERSION,
                "run_id": self.run_id,
                "attempted": now,
                "cutoff": sample["cutoff"],
                "cursors": seen,
            },
            durable=True,
        )
        result = model.compose_report(sample["windows"], key, sample["cutoff"])
        editions.publish(report, result | {"run_id": self.run_id})
        return True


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
    stop.wait(START_DELAY)
    while not stop.is_set():
        try:
            if service.tick():
                print("Published an Astra Review edition", flush=True)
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
        stop.wait(5)


if __name__ == "__main__":
    main()
