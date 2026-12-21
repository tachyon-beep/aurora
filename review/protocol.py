"""The two bounded files shared across the observer and reviewer boundary."""

import json
import os
import stat
import tempfile
from pathlib import Path

VERSION = 1
REVIEW_INTERVAL_MINUTES = int(os.environ.get("REVIEW_INTERVAL_MINUTES", "15"))
if REVIEW_INTERVAL_MINUTES < 1:
    raise ValueError("REVIEW_INTERVAL_MINUTES must be positive")
INTERVAL = REVIEW_INTERVAL_MINUTES * 60
HEARTBEAT_AGE = 25
SAMPLE_AGE = 150
SAMPLE_BYTES = 3 * 2**20
STATE_BYTES = 4096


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


def _excerpt(row):
    if not isinstance(row, dict) or set(row) != {
        "at",
        "speech",
        "provider_summary",
        "error",
        "actions",
        "preceding_tool_results",
    }:
        return False
    actions = row["actions"]
    results = row["preceding_tool_results"]
    return (
        _text(row["at"], 64)
        and bool(row["at"])
        and _text(row["speech"], 350)
        and _text(row["provider_summary"], 220)
        and isinstance(row["error"], bool)
        and isinstance(actions, list)
        and len(actions) <= 4
        and all(
            isinstance(pair, list) and len(pair) == 2 and _text(pair[0], 64) and _text(pair[1], 160)
            for pair in actions
        )
        and isinstance(results, list)
        and len(results) <= 3
        and all(_text(text, 180) for text in results)
    )


def _valid_life(life):
    if not isinstance(life, dict) or life.get("status") not in ("current", "completed"):
        return False
    fields = {"number", "status", "tool_counts", "turns", "sample"}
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
        and _text(life.get("handoff", ""), 1500)
        and isinstance(counts, dict)
        and len(counts) <= 64
        and all(_text(name, 64) and type(n) is int and 0 < n < 2**63 for name, n in counts.items())
        and isinstance(life["sample"], list)
        and len(life["sample"]) == min(20, life["turns"])
        and all(_excerpt(row) for row in life["sample"])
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
        if not all(_valid_life(life) for life in lives):
            return False
        if bool(message["cursors"][n - 1]) != any(life["sample"] for life in lives):
            return False
    return any(message["cursors"])
