"""Read the current and preceding completed lives from an operator evidence source."""

import datetime
import gzip
import hashlib
import json
import re
import tempfile
from collections import Counter
from pathlib import Path

from aurora_history.indexer import tombstone_epoch
from aurora_history.sources import MAX_LINE_BYTES
from stage.data import parse_epoch


def excerpt(text, limit):
    clean = re.sub(r"sk-(?:proj-)?[A-Za-z0-9_-]{20,}", "[redacted]", str(text or ""))
    return " ".join(clean.split())[:limit]


def observation(row):
    reply = row.get("response") or {}
    choices = reply.get("choices") or []
    msg = choices[0].get("message", {}) if choices else {}
    actions = []
    counts = Counter()
    for call in msg.get("tool_calls") or []:
        fn = call.get("function") or {}
        name = excerpt(fn.get("name"), 64)
        if not name:
            continue
        counts[name] += 1
        if len(actions) < 4:
            actions.append([name, excerpt(fn.get("arguments"), 160)])
    results = []
    for m in reversed((row.get("request") or {}).get("messages") or []):
        if m.get("role") != "tool":
            break
        results.append(excerpt(m.get("content"), 180))
        if len(results) == 3:
            break
    return {
        "at": row["timestamp"],
        "actions": actions,
        "preceding_tool_results": results,
        "speech": excerpt(msg.get("content"), 350),
        "provider_summary": excerpt(msg.get("reasoning_summary"), 220),
        "error": bool(reply.get("error")),
    }, counts


def sample(rows, limit=20):
    if len(rows) <= limit:
        return rows
    return [rows[i * (len(rows) - 1) // (limit - 1)] for i in range(limit)]


def _live_lines(source):
    first = chunk = source.read_live(0, 2**20)
    while True:
        remain = first.size - chunk.offset
        block = chunk.data[:remain]
        for line in block.splitlines(keepends=True):
            if line.endswith(b"\n"):
                yield line
        if len(chunk.data) >= remain or not chunk.data:
            return
        chunk = source.read_live(chunk.next_offset, 2**20)
        if chunk.head != first.head or chunk.size < first.size:
            raise RuntimeError("Transcript rotated during the review snapshot")


def _archive_lines(source, name):
    with tempfile.TemporaryDirectory() as td:
        path = Path(td) / "segment.gz"
        source.fetch_archive(name, path)
        with gzip.open(path, "rb") as f:
            while line := f.readline(MAX_LINE_BYTES + 1):
                if len(line) > MAX_LINE_BYTES:
                    raise ValueError("Oversized transcript record")
                yield line


def _archive_precedes(name, epoch):
    # The recorder stamps its archive in UTC after all writes to the segment.
    match = re.fullmatch(r"agent_life_transcript-(\d{8}_\d{6})\.jsonl\.gz", name)
    if not match:
        return False
    try:
        end = datetime.datetime.strptime(match[1], "%Y%m%d_%H%M%S").replace(tzinfo=datetime.UTC)
    except ValueError:
        return False
    return end.timestamp() + 1 <= epoch


def host_window(source, host, cutoff):
    notes = []
    warnings = set()
    listed_notes = source.list_tombstones()
    for note in listed_notes or ():
        epoch = tombstone_epoch(note.label, note.mtime, cutoff)
        if epoch is None:
            warnings.add("An undated handoff makes the life numbers and boundaries approximate.")
        elif epoch <= cutoff:
            notes.append((epoch, note.label))
    notes.sort()
    if listed_notes is None:
        warnings.add("No handoff directory was available. Life numbering uses the visible record.")
    start = notes[-2][0] if len(notes) >= 2 else float("-inf")
    boundary = notes[-1][0] if notes else None
    archives = source.list_archives()

    def collect(lines, rank, digest=None):
        rows = []
        for index, line in enumerate(lines):
            if digest is not None:
                digest.update(line)
            try:
                row = json.loads(line)
                if (row.get("stream") or "core") != "core":
                    continue
                when = parse_epoch(row.get("timestamp"))
                if when is None:
                    raise ValueError("Undated record")
                if not start <= when <= cutoff:
                    continue
                item, counts = observation(row)
            except (ValueError, AttributeError, KeyError, TypeError, IndexError, RecursionError):
                warnings.add("Some unreadable or undated transcript records could not be placed.")
                continue
            rows.append((when, rank, index, item, counts))
        return rows

    # Rotation publishes the completed archive before truncating the live file. Detect the
    # whole-segment overlap; equal timestamps, actions and even repeated lines within one life
    # are all legitimate separate exchanges. Never deduplicate individual observations.
    live_digest = hashlib.sha256()
    live_rows = collect(_live_lines(source), len(archives), live_digest)
    if source.list_archives() != archives:
        raise RuntimeError("Archive list changed during the review snapshot")
    rows = []
    for rank, archive in enumerate(archives):
        if _archive_precedes(archive.name, start):
            continue
        digest = hashlib.sha256() if rank == len(archives) - 1 and live_rows else None
        rows.extend(collect(_archive_lines(source, archive.name), rank, digest))
        if digest is not None and digest.digest() == live_digest.digest():
            live_rows = []
    rows.extend(live_rows)
    rows.sort(key=lambda r: r[:3])

    lives = []
    ordinals = [len(notes), len(notes) + 1] if notes else [1]
    for ordinal in ordinals:
        current = ordinal > len(notes)
        members = [r for r in rows if (boundary is None or r[0] >= boundary) == current]
        counts = Counter()
        for row in members:
            counts.update(row[4])
        life = {
            "number": ordinal,
            "status": "current" if current else "completed",
            "turns": len(members),
            "tool_counts": dict(counts),
            "sample": [r[3] for r in sample(members)],
        }
        if not current:
            life["handoff"] = excerpt(
                source.read_tombstone(notes[-1][1]).decode("utf-8", "replace"), 1500
            )
        lives.append(life)
    return {"agent": host, "lives": lives, "coverage_notes": sorted(warnings)}
