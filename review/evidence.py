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
from review import protocol
from stage.data import parse_epoch


def excerpt(text, limit, tail=0):
    """The start of a text on one line, with the last ``tail`` characters when it is cut."""
    clean = re.sub(r"sk-(?:proj-)?[A-Za-z0-9_-]{20,}", "[redacted]", str(text or ""))
    clean = " ".join(clean.split())
    if len(clean) <= limit or not tail:
        return clean[:limit]
    return clean[: limit - tail - 3] + " … " + clean[-tail:]


def observation(row, limits):
    """One exchange, its call counts and the ids of the shown actions, whose results come later."""
    reply = row.get("response") or {}
    choices = reply.get("choices") or []
    msg = choices[0].get("message", {}) if choices else {}
    actions, ids = [], []
    counts = Counter()
    for call in msg.get("tool_calls") or []:
        fn = call.get("function") or {}
        name = excerpt(fn.get("name"), 64)
        if not name:
            continue
        counts[name] += 1
        if len(actions) < protocol.ACTIONS:
            arguments = excerpt(fn.get("arguments"), limits["arguments"])
            actions.append({"tool": name, "arguments": arguments, "result": None})
            ids.append(call.get("id"))
    # A plan opens a train of thought and a decision closes it, so keep both ends.
    thought = msg.get("reasoning_content") or msg.get("reasoning") or msg.get("reasoning_summary")
    return (
        {
            "at": row["timestamp"],
            "new": True,
            "reasoning": excerpt(thought, limits["reasoning"], limits["reasoning"] // 3),
            "speech": excerpt(msg.get("content"), limits["speech"]),
            "actions": actions,
            "error": bool(reply.get("error")),
        },
        counts,
        ids,
    )


def attach_results(item, ids, texts, limits):
    """Give each shown action the result recorded for its own call id."""
    for action, call_id in zip(item["actions"], ids, strict=True):
        if isinstance(call_id, str) and texts.get(call_id) is not None:
            action["result"] = excerpt(texts[call_id], limits["result"], limits["result"] // 3)


def _returned(row, limits):
    """Results that a request carries for the calls of the exchange before it, by call id."""
    found = {}
    for m in reversed((row.get("request") or {}).get("messages") or []):
        if m.get("role") == "assistant":
            break
        if m.get("role") == "tool" and isinstance(m.get("tool_call_id"), str):
            found[m["tool_call_id"]] = excerpt(
                m.get("content"), limits["result"], limits["result"] // 3
            )
    return found


def _spread(start, stop, count):
    """Evenly spaced positions in a range, including both of its ends."""
    size = stop - start
    if count >= size:
        return list(range(start, stop))
    if count < 2:
        return [stop - 1] * count
    return [start + i * (size - 1) // (count - 1) for i in range(count)]


def choose(total, new, limit):
    """Positions to sample. Three quarters go to turns newer than the last edition.

    ``new`` counts those turns, which are the last ones, or is None when there is no edition yet.
    """
    if total <= limit:
        return list(range(total))
    if new is None or new >= total:
        return _spread(0, total, limit)
    if new == 0:
        return _spread(0, total, protocol.REPORTED_TURNS)
    recent = max(min(new, limit * 3 // 4), limit - (total - new))
    return _spread(0, total - new, limit - recent) + _spread(total - new, total, recent)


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


def host_window(source, host, cutoff, count=1):
    limits = protocol.limits(count)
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
                item, counts, ids = observation(row, limits)
                returned = _returned(row, limits)
            except (ValueError, AttributeError, KeyError, TypeError, IndexError, RecursionError):
                warnings.add("Some unreadable or undated transcript records could not be placed.")
                continue
            replied = bool((row.get("response") or {}).get("choices"))
            rows.append((when, rank, index, item, counts, ids, returned, replied))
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
        # A request that failed and was sent again is not a turn. The newest one may still be tried.
        turns = [n for n, row in enumerate(members) if row[7] or n == len(members) - 1]
        picked = []
        for n in (turns[i] for i in choose(len(turns), None, limits["turns"])):
            item, ids = members[n][3], members[n][5]
            # A retried request repeats the results, so look a little past the next one.
            texts = {}
            for later in members[n + 1 : n + 4]:
                texts = later[6] | texts
            attach_results(item, ids, texts, limits)
            picked.append(item)
        life = {
            "number": ordinal,
            "status": "current" if current else "completed",
            "turns": len(turns),
            "tool_counts": dict(counts),
            "new_turns": len(turns),
            "failed_requests": sum(row[3]["error"] for row in members),
            "sample": picked,
        }
        if not current:
            life["handoff"] = excerpt(
                source.read_tombstone(notes[-1][1]).decode("utf-8", "replace"), 1500
            )
        lives.append(life)
    return {"agent": host, "lives": lives, "coverage_notes": sorted(warnings)}
