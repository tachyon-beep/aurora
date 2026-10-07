"""Read-only, bounded evidence snapshots for the public editorial store.

Agent-authored text is untrusted evidence. These readers never execute markdown,
open raw transcript segments, read request prompts, migrate history, or call a model.
"""

import datetime
import hashlib
import json
import os
import re
import sqlite3
import stat
from pathlib import Path
from urllib.parse import urlencode

from aurora_history.store import SCHEMA_VERSION
from stage.blog import first_heading

SOURCE_TEXT_BYTES = 65_536
HISTORY_FIELD_CHARS = 8000
MAX_BATCH = 100
MAX_CALLS = 32
MAX_CALL_DETAILS = 8
CALL_FIELD_CHARS = 1024
CALL_EXCERPT_BYTES = 2048
CALL_EVIDENCE_BYTES = 8192
MAX_OUTPUT_FILES = 1000
MAX_OUTPUT_FILE_BYTES = 8 * 1024 * 1024
_STAMP = re.compile(r"[0-9]{8}_[0-9]{6}_[0-9]{6}")
_CONTROLS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def _id(*parts) -> str:
    encoded = json.dumps(parts, ensure_ascii=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _batch(limit: int, cap: int = MAX_BATCH) -> int:
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
        raise ValueError("limit must be a positive integer")
    return min(limit, cap)


def _string(value):
    return value.decode("utf-8", "replace") if isinstance(value, bytes) else value or ""


def _has_controls(value):
    return bool(_CONTROLS.search(_string(value)))


def _bounded(text: str | bytes, cap: int = SOURCE_TEXT_BYTES) -> tuple[str, bool]:
    visible = _CONTROLS.sub(lambda match: f"\\u{ord(match[0]):04x}", _string(text))
    raw = visible.encode("utf-8", "replace")
    return raw[:cap].decode("utf-8", "ignore"), len(raw) > cap


def _history_result(status, detail, after, revision=None, anchor=None, sources=None):
    return {
        "sources": sources or [],
        "cursor": sources[-1]["metadata"]["seq"] if sources else after,
        "revision": revision,
        "anchor": anchor,
        "status": status,
        "detail": detail,
    }


def _tool_messages(conn, seq, max_seq, pos=None, call_id=None, life_ix=None, revision=None):
    """Read only tool-message text, never a whole input window or non-tool prompt."""
    return conn.execute(
        "SELECT e.key,substr(CAST(e.timestamp AS BLOB),1,101) AS timestamp,"
        " json_extract(j.value,'$.pos') AS pos,"
        " substr(json_extract(j.value,'$.name'),1,120) AS name,"
        " substr(CAST(json_extract(j.value,'$.text') AS BLOB),1,?) AS text,"
        " length(json_extract(j.value,'$.text')) AS chars,"
        " length(CAST(json_extract(j.value,'$.text') AS BLOB)) AS bytes"
        " FROM entries e JOIN json_each(CASE WHEN json_valid(e.input)"
        " THEN e.input ELSE '[]' END) j"
        " WHERE e.seq=? AND e.seq<=? AND json_extract(j.value,'$.role')='tool'"
        " AND json_extract(j.value,'$.status')='new'"
        " AND (? IS NULL OR json_extract(j.value,'$.pos')=?)"
        " AND (? IS NULL OR json_extract(j.value,'$.tool_call_id')=?)"
        " AND (? IS NULL OR EXISTS(SELECT 1 FROM placement p"
        " WHERE p.seq=e.seq AND p.rev=? AND p.life_ix=?))"
        " ORDER BY json_extract(j.value,'$.pos') LIMIT ?",
        (
            CALL_FIELD_CHARS,
            seq,
            max_seq,
            pos,
            pos,
            call_id,
            call_id,
            life_ix,
            revision,
            life_ix,
            MAX_CALL_DETAILS + 1,
        ),
    ).fetchall()


def _call_evidence(conn, row, calls, max_seq, revision):
    notes, call_details, observations = [], [], []
    budget, truncated = CALL_EVIDENCE_BYTES, len(calls) > MAX_CALL_DETAILS
    controls_escaped = False

    def add(text, clipped=False):
        nonlocal budget, truncated, controls_escaped
        controls_escaped |= _has_controls(text)
        separator = 2 if notes else 0
        if budget <= separator:
            truncated = True
            return False
        excerpt, capped = _bounded(text, min(CALL_EXCERPT_BYTES, budget - separator))
        truncated |= clipped or capped
        notes.append(excerpt)
        budget -= len(excerpt.encode("utf-8")) + separator
        return True

    incoming = _tool_messages(conn, row["seq"], max_seq)
    truncated |= len(incoming) > MAX_CALL_DETAILS
    for message in incoming[:MAX_CALL_DETAILS]:
        text = message["text"]
        if not isinstance(text, (str, bytes)):
            continue
        clipped = (message["bytes"] or 0) > CALL_FIELD_CHARS
        if not add(
            "Newly observed tool message (untrusted recorded text; not independent verification)"
            f" from {message['name'] or 'unnamed tool'}:\n{_string(text)}",
            clipped,
        ):
            break
        observations.append(
            {
                "pos": message["pos"],
                "chars": message["chars"],
                "truncated": clipped,
            }
        )
    for call in calls[:MAX_CALL_DETAILS]:
        controls_escaped |= _has_controls(call["arguments"])
        arguments, args_clipped = _bounded(call["arguments"] or "", 768)
        result = None
        if (
            call["result_state"] == "paired"
            and call["result_seq"] is not None
            and call["result_seq"] <= max_seq
            and call["result_msg"] is not None
            and call["call_id"]
            and row["life_ix"] is not None
        ):
            matches = _tool_messages(
                conn,
                call["result_seq"],
                max_seq,
                call["result_msg"],
                call["call_id"],
                row["life_ix"],
                revision,
            )
            result = (
                matches[0] if matches and isinstance(matches[0]["text"], (str, bytes)) else None
            )
        text = (
            f"Recorded call {call['name']} at position {call['pos']}.\n"
            "Call arguments are the agent's request, not proof of execution:\n" + arguments
        )
        result_clipped = False
        if result is not None:
            controls_escaped |= _has_controls(result["text"]) or _has_controls(result["timestamp"])
            result_text, result_clipped = _bounded(result["text"], 1024)
            result_clipped |= (result["bytes"] or 0) > CALL_FIELD_CHARS
            text += (
                "\nObserved tool result (untrusted recorded text; not independent verification):\n"
                + result_text
            )
        else:
            text += "\nTool result: not recorded within this revision and life."
        clipped = args_clipped or result_clipped or call["arguments_bytes"] > CALL_FIELD_CHARS
        if not add(text, clipped):
            break
        call_details.append(
            {
                "pos": call["pos"],
                "arguments_chars": call["arguments_chars"],
                "result_state": "observed" if result is not None else "not_recorded",
                "result_seq": call["result_seq"] if result is not None else None,
                "result_key": result["key"] if result is not None else None,
                "result_timestamp": _bounded(result["timestamp"], 100)[0] or None
                if result is not None
                else None,
                "result_chars": result["chars"] if result is not None else None,
                "truncated": clipped,
            }
        )
    return notes, call_details, observations, truncated, controls_escaped


def _history_snapshot(conn, world, host, after, limit):
    conn.execute("BEGIN")
    metadata = {row[0]: json.loads(row[1]) for row in conn.execute("SELECT k,v FROM meta")}
    if metadata.get("world_changed") is not None:
        return _history_result(
            "world_changed", "History indexing stopped after a world change.", after
        )
    if metadata.get("schema") != SCHEMA_VERSION:
        return _history_result("unavailable", "History schema is unsupported.", after)
    snapshot = conn.execute("SELECT id,max_seq FROM revisions ORDER BY id DESC LIMIT 1").fetchone()
    if snapshot is None:
        return _history_result("empty", "No indexed revision is available.", after)
    revision, max_seq = snapshot
    if not isinstance(revision, int) or not isinstance(max_seq, int) or max_seq < 0:
        return _history_result("unavailable", "History revision is invalid.", after)
    first = conn.execute(
        "SELECT key FROM entries WHERE seq <= ? ORDER BY seq LIMIT 1", (max_seq,)
    ).fetchone()
    anchor = first[0] if first else None
    if after > max_seq:
        return _history_result(
            "world_changed",
            "History cursor is beyond this index; reset requires review.",
            after,
            revision,
            anchor,
        )
    rows = conn.execute(
        "SELECT e.seq,e.key,substr(CAST(e.timestamp AS BLOB),1,101) AS timestamp,"
        " length(CAST(e.timestamp AS BLOB)) AS timestamp_bytes,"
        " e.kind,e.stream,e.status,e.has_reply,"
        " substr(CAST(e.reasoning AS BLOB),1,?) AS reasoning,"
        " length(e.reasoning) AS reasoning_chars,"
        " length(CAST(e.reasoning AS BLOB)) AS reasoning_bytes,"
        " substr(CAST(e.output AS BLOB),1,?) AS output,length(e.output) AS output_chars,"
        " length(CAST(e.output AS BLOB)) AS output_bytes,"
        " p.turn,p.life_ix,l.ordinal AS lifenumber FROM entries e"
        " LEFT JOIN placement p ON p.seq=e.seq AND p.rev=?"
        " LEFT JOIN lives l ON l.ix=p.life_ix AND l.rev=p.rev"
        " WHERE e.seq>? AND e.seq<=? ORDER BY e.seq LIMIT ?",
        (HISTORY_FIELD_CHARS, HISTORY_FIELD_CHARS, revision, after, max_seq, limit),
    ).fetchall()
    sources = []
    for row in rows:
        calls = conn.execute(
            "SELECT pos,substr(name,1,120) AS name,call_id,result_seq,result_msg,result_state,"
            " substr(CAST(arguments AS BLOB),1,?) AS arguments,"
            " length(arguments) AS arguments_chars,length(CAST(arguments AS BLOB)) AS arguments_bytes"
            " FROM calls WHERE seq=? ORDER BY pos LIMIT ?",
            (CALL_FIELD_CHARS, row["seq"], MAX_CALLS + 1),
        ).fetchall()
        tools = [call["name"] for call in calls[:MAX_CALLS]]
        notes = [
            "Untrusted recorded agent evidence.",
            f"Record kind: {row['kind']}. Reply recorded: {bool(row['has_reply'])}.",
        ]
        if tools:
            notes.append("Recorded tool calls: " + ", ".join(tools) + ".")
        for name in ("reasoning", "output"):
            if row[name]:
                notes.append(f"Recorded {name} excerpt:\n{_string(row[name])}")
        call_notes, call_details, observations, calls_clipped, call_controls = _call_evidence(
            conn, row, calls, max_seq, revision
        )
        notes.extend(call_notes)
        text, clipped = _bounded("\n\n".join(notes))
        truncated = (
            clipped
            or calls_clipped
            or len(calls) > MAX_CALLS
            or any(
                (row[name + "_bytes"] or 0) > HISTORY_FIELD_CHARS
                for name in ("reasoning", "output")
            )
        )
        title = f"Host {host} recorded entry {row['seq']}"
        if row["lifenumber"] is not None and row["turn"] is not None:
            title = f"Host {host}, life {row['lifenumber']}, turn {row['turn']}"
        timestamp, time_clipped = _bounded(row["timestamp"], 100)
        title, title_clipped = _bounded(title, 240)
        controls_escaped = (
            call_controls
            or _has_controls(row["timestamp"])
            or any(_has_controls(note) for note in notes)
        )
        truncated |= time_clipped or title_clipped or (row["timestamp_bytes"] or 0) > 100
        sources.append(
            {
                "id": _id("history", world, host, row["key"], revision),
                "kind": "history",
                "world": world,
                "host": host,
                "revision": revision,
                "key": row["key"],
                "title": title,
                "text": text,
                "observed_at": timestamp if timestamp.strip() else None,
                "attribution": f"Recorded agent on host {host}",
                "truncated": truncated,
                "reader_href": "/history?"
                + urlencode(
                    {
                        "host": host,
                        "entry": row["key"],
                        "rev": revision,
                    }
                ),
                "metadata": {
                    "seq": row["seq"],
                    "timestamp": timestamp if timestamp.strip() else None,
                    "control_chars_escaped": controls_escaped,
                    "lifenumber": row["lifenumber"],
                    "turn": row["turn"],
                    "tools": tools,
                    "call_evidence": call_details,
                    "observed_tool_messages": observations,
                    "call_evidence_limit_bytes": CALL_EVIDENCE_BYTES,
                    "anchor": anchor,
                    "untrusted_evidence": True,
                    "record_kind": row["kind"],
                    "stream": row["stream"],
                    "status": row["status"],
                    "reasoning_chars": row["reasoning_chars"] or 0,
                    "output_chars": row["output_chars"] or 0,
                    "reasoning_bytes": row["reasoning_bytes"] or 0,
                    "output_bytes": row["output_bytes"] or 0,
                },
            }
        )
    return _history_result(
        "ok" if sources else "empty",
        "Indexed evidence snapshot." if sources else "No new entries within the indexed revision.",
        after,
        revision,
        anchor,
        sources,
    )


def collect_history(path: Path, world: str, host: int, after: int = 0, limit: int = 100) -> dict:
    """Snapshot new indexed records. Callers must retain and compare the earliest key anchor.

    The cursor never rewinds. Source ids include the reading revision to freeze placement
    and reader links; consumers deduplicate story candidates by (world, host, key).
    """
    if isinstance(after, bool) or not isinstance(after, int) or after < 0:
        raise ValueError("after must be a nonnegative integer")
    if isinstance(host, bool) or not isinstance(host, int) or host < 1:
        raise ValueError("host must be a positive integer")
    limit = _batch(limit)
    conn = None
    try:
        path = Path(path).absolute()
        if not stat.S_ISREG(path.lstat().st_mode):
            return _history_result("unavailable", "History index is not a regular file.", after)
        conn = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=2)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only=ON")
        return _history_snapshot(conn, world, host, after, limit)
    except (OSError, sqlite3.Error, ValueError, TypeError):
        return _history_result("unavailable", "History index cannot be read safely.", after)
    finally:
        if conn is not None:
            conn.close()


def _version(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _open_directory(root):
    root = Path(root).absolute()
    for component in (root, *root.parents):
        if stat.S_ISLNK(component.lstat().st_mode):
            raise OSError("linked directory")
    before = root.stat()
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    if _version(before) != _version(os.fstat(fd)):
        os.close(fd)
        raise OSError("directory changed")
    return fd


def _read_output(directory, name):
    before = os.stat(name, dir_fd=directory, follow_symlinks=False)
    if not stat.S_ISREG(before.st_mode) or before.st_size > MAX_OUTPUT_FILE_BYTES:
        raise OSError("unsafe or oversized output")
    fd = os.open(name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=directory)
    with os.fdopen(fd, "rb") as handle:
        if _version(before) != _version(os.fstat(handle.fileno())):
            raise OSError("output changed before read")
        digest = hashlib.sha256()
        prefix = bytearray()
        total = 0
        while chunk := handle.read(SOURCE_TEXT_BYTES):
            total += len(chunk)
            if total > MAX_OUTPUT_FILE_BYTES:
                raise OSError("output grew beyond limit")
            digest.update(chunk)
            prefix.extend(chunk[: max(0, SOURCE_TEXT_BYTES - len(prefix))])
        after = os.fstat(handle.fileno())
        named = os.stat(name, dir_fd=directory, follow_symlinks=False)
        if _version(before) != _version(after) or _version(after) != _version(named):
            raise OSError("output changed during read")
    text, clipped = _bounded(bytes(prefix))
    return (
        text,
        digest.hexdigest(),
        total,
        clipped or total > SOURCE_TEXT_BYTES,
        _has_controls(bytes(prefix)),
    )


def _output_timestamp(stem):
    if not _STAMP.fullmatch(stem):
        return None
    try:
        moment = datetime.datetime.strptime(stem, "%Y%m%d_%H%M%S_%f")
    except ValueError:
        return None
    return moment.replace(tzinfo=datetime.timezone.utc).isoformat()


def collect_outputs(root: Path, world: str, limit: int = 100) -> dict:
    """Read top-level .md files from the shared blog directory, newest filename first.

    Files have no trusted author field. Filename timestamps alone establish time;
    filesystem mtime and agent-authored claims do not establish author or publication time.
    """
    limit = _batch(limit, MAX_OUTPUT_FILES)
    directory = None
    try:
        directory = _open_directory(root)
        names = sorted(
            (name for name in os.listdir(directory) if name.endswith(".md")), reverse=True
        )
        sources = []
        skipped = 0
        for name in names[:MAX_OUTPUT_FILES]:
            if len(sources) >= limit:
                break
            stem = name[:-3]
            if not stem or stem in (".", "..") or "/" in stem or "\\" in stem:
                skipped += 1
                continue
            try:
                text, digest, size, truncated, controls_escaped = _read_output(directory, name)
            except OSError:
                skipped += 1
                continue
            label = name.encode("utf-8", "replace").decode("utf-8")
            timestamp = _output_timestamp(stem)
            title, _ = _bounded(first_heading(text) or label, 240)
            sources.append(
                {
                    "id": _id("output", world, name, digest),
                    "kind": "output",
                    "world": world,
                    "host": None,
                    "revision": None,
                    "key": None,
                    "title": title,
                    "text": text,
                    "observed_at": timestamp,
                    "attribution": "Shared agent publication; author unverified",
                    "truncated": truncated,
                    "reader_href": None,
                    "metadata": {
                        "filename": label,
                        "content_sha256": digest,
                        "size_bytes": size,
                        "text_limit_bytes": SOURCE_TEXT_BYTES,
                        "timestamp": timestamp,
                        "untrusted_evidence": True,
                        "author_verified": False,
                        "control_chars_escaped": controls_escaped,
                    },
                }
            )
        detail = "Shared blog evidence snapshot." if sources else "No readable shared blog outputs."
        if skipped:
            detail += f" Skipped {skipped} unsafe, changed, unreadable, or oversized files."
        capped = len(names) > MAX_OUTPUT_FILES or len(sources) == limit and len(names) > limit
        if capped:
            detail += " Listing is bounded; additional files may remain."
        return {
            "sources": sources,
            "status": "partial" if skipped or capped else "ok" if sources else "empty",
            "detail": detail,
            "capped": capped,
        }
    except OSError:
        return {
            "sources": [],
            "status": "unavailable",
            "detail": "Shared blog cannot be read safely.",
            "capped": False,
        }
    finally:
        if directory is not None:
            os.close(directory)
