"""The two bounded files shared across the observer and reviewer boundary."""

import json
import os
import stat
import tempfile
from pathlib import Path

VERSION = 3
# The schedule file outlives an upgrade, so its format has a version of its own.
STATE_VERSION = 1
REVIEW_INTERVAL_MINUTES = int(os.environ.get("REVIEW_INTERVAL_MINUTES", "15"))
if REVIEW_INTERVAL_MINUTES < 1:
    raise ValueError("REVIEW_INTERVAL_MINUTES must be positive")
INTERVAL = REVIEW_INTERVAL_MINUTES * 60
HEARTBEAT_AGE = 25
SAMPLE_AGE = 150
SAMPLE_BYTES = 3 * 2**20
STATE_BYTES = 4096
ACTIONS = 4
# A long life that the last edition already covered needs only a reminder.
REPORTED_TURNS = 6


def limits(count):
    """Turns sampled from each life, and characters kept of each part of a turn.

    One agent has the whole review to itself. A fleet shares one request between its agents.
    """
    if count == 1:
        return {"turns": 24, "reasoning": 1200, "speech": 600, "arguments": 500, "result": 500}
    return {"turns": 20, "reasoning": 300, "speech": 350, "arguments": 160, "result": 180}


def read_json(path, limit=STATE_BYTES):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as f:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError("Expected a regular file")
        raw = f.read(limit + 1)
    if len(raw) > limit:
        raise ValueError("Oversized message")
    result = json.loads(raw)
    if not isinstance(result, dict):
        raise TypeError("Expected a message object")
    return result


def publish(path, message, limit=STATE_BYTES, *, durable=False):
    raw = json.dumps(message, ensure_ascii=False, allow_nan=False).encode()
    if len(raw) > limit:
        raise ValueError("Oversized message")
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        try:
            f.write(raw)
            f.flush()
            if durable:
                os.fsync(f.fileno())
            os.replace(f.name, path)
            if durable:
                directory = os.open(path.parent, os.O_DIRECTORY)
                try:
                    os.fsync(directory)
                finally:
                    os.close(directory)
        finally:
            Path(f.name).unlink(missing_ok=True)


def fresh(stamp, now, age):
    return type(stamp) in (int, float) and 0 <= stamp < 1e11 and 0 <= now - stamp <= age


def valid_cursors(values, count):
    return (
        isinstance(values, list)
        and len(values) == count
        and all(type(n) is int and 0 <= n < 2**63 for n in values)
    )


def _text(value, limit):
    return isinstance(value, str) and len(value) <= limit


def _action(action, bound):
    return (
        isinstance(action, dict)
        and set(action) == {"tool", "arguments", "result"}
        and _text(action["tool"], 64)
        and _text(action["arguments"], bound["arguments"])
        and (action["result"] is None or _text(action["result"], bound["result"]))
    )


def _excerpt(row, bound):
    if not isinstance(row, dict) or set(row) != {
        "at",
        "new",
        "reasoning",
        "speech",
        "actions",
        "error",
    }:
        return False
    return (
        _text(row["at"], 64)
        and bool(row["at"])
        and isinstance(row["new"], bool)
        and _text(row["reasoning"], bound["reasoning"])
        and _text(row["speech"], bound["speech"])
        and isinstance(row["error"], bool)
        and isinstance(row["actions"], list)
        and len(row["actions"]) <= ACTIONS
        and all(_action(action, bound) for action in row["actions"])
    )


def _valid_life(life, bound):
    if not isinstance(life, dict) or life.get("status") not in ("current", "completed"):
        return False
    fields = {"number", "status", "tool_counts", "turns", "new_turns", "failed_requests", "sample"}
    if life["status"] == "completed":
        fields.add("handoff")
    if set(life) != fields:
        return False
    counts = life["tool_counts"]
    return (
        type(life["number"]) is int
        and 0 < life["number"] < 2**63
        and type(life["turns"]) is int
        and 0 <= life["turns"] < 2**63
        and type(life["new_turns"]) is int
        and 0 <= life["new_turns"] <= life["turns"]
        and type(life["failed_requests"]) is int
        and 0 <= life["failed_requests"] < 2**63
        and _text(life.get("handoff", ""), 1500)
        and isinstance(counts, dict)
        and len(counts) <= 64
        and all(_text(name, 64) and type(n) is int and 0 < n < 2**63 for name, n in counts.items())
        and isinstance(life["sample"], list)
        and min(REPORTED_TURNS, life["turns"])
        <= len(life["sample"])
        <= min(bound["turns"], life["turns"])
        and all(_excerpt(row, bound) for row in life["sample"])
    )


def validate_sample(message, run_id, count, now):
    """Reject unrecognised versions, other runs, partial rosters and malformed inputs."""
    if (
        not isinstance(message, dict)
        or set(message) != {"version", "run_id", "cutoff", "cursors", "windows"}
        or type(message["version"]) is not int
        or message["version"] != VERSION
        or message["run_id"] != run_id
        or not fresh(message.get("cutoff"), now, SAMPLE_AGE)
        or not valid_cursors(message.get("cursors"), count)
    ):
        return False
    windows = message.get("windows")
    if not isinstance(windows, list) or len(windows) != count:
        return False
    for n, window in enumerate(windows, 1):
        if not isinstance(window, dict) or set(window) != {"agent", "lives", "coverage_notes"}:
            return False
        if (
            type(window["agent"]) is not int
            or window["agent"] != n
            or not isinstance(window["coverage_notes"], list)
            or len(window["coverage_notes"]) > 8
            or not all(_text(note, 512) for note in window["coverage_notes"])
        ):
            return False
        lives = window["lives"]
        if not isinstance(lives, list) or len(lives) > 2:
            return False
        if not all(_valid_life(life, limits(count)) for life in lives):
            return False
        if bool(message["cursors"][n - 1]) != any(life["sample"] for life in lives):
            return False
    return any(message["cursors"])
