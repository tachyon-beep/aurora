"""One entry's evidence: its record details, bounded previews, paged fields and the
comparison of a whole-source write with the previous one.

Every text here is recorded text, returned exactly: a field page is a slice of the stored
or recorded string, and arguments are the recorded argument string. A request for an
entry, call or field the revision does not hold is answered as not found, never with a
nearby record.
"""

import json
import re

from aurora_history.indexer import _arguments, _source_argument
from aurora_history.records import bounded, message_text, page, parse_line, split_key
from aurora_history.views_common import (
    ERROR_CHARS,
    BadRequest,
    NotFound,
    Snapshot,
    actions,
    call_result,
    clip,
    edit_size,
    first_text,
    identical_to_attempt,
    int_param,
    key_param,
    message_at,
    observation,
    outcome,
    raw_line,
)
from stage import difftext

ARG_LINES, ARG_CHARS = 12, 1_200
ARG_VALUE_CHARS = 60
ARG_SUMMARY_CHARS = 200
INPUT_TEXT_CHARS = 2_000
RESULT_LINES, RESULT_CHARS = 8, 800
FIELD = re.compile(r"(reasoning|output|request|raw)|(args|result|input):([0-9]{1,6})")


def _call(snap: Snapshot, seq: int, pos: int):
    call = snap.conn.execute("SELECT * FROM calls WHERE seq = ? AND pos = ?", (seq, pos)).fetchone()
    if call is None:
        raise NotFound("call_not_found")
    return call


def _located(snap: Snapshot, seq: int | None) -> dict:
    """Where an entry sits at this revision: its key, life ordinal and turn."""
    if seq is None:
        return {"key": None, "life_ordinal": None, "turn": None}
    key = snap.conn.execute("SELECT key FROM entries WHERE seq = ?", (seq,)).fetchone()["key"]
    place = snap.place(seq)
    life = snap.life(place["life_ix"]) if place is not None else None
    return {
        "key": key,
        "life_ordinal": life["ordinal"] if life is not None else None,
        "turn": place["turn"] if place is not None else None,
    }


def _against(snap: Snapshot, call) -> dict | None:
    """The previous recorded whole-source write a source edit was measured against."""
    if call["edit_kind"] != "source" or call["prev_seq"] is None:
        return None
    return _located(snap, call["prev_seq"])


def _tools_change(snap: Snapshot, row, place) -> dict | None:
    """Registered tools added and removed since the previous loop entry of the same life."""
    if row["kind"] != "loop" or place is None or place["life_ix"] is None:
        return None
    previous = snap.conn.execute(
        "SELECT e.tools FROM placement p JOIN entries e ON e.seq = p.seq"
        " WHERE p.rev = ? AND p.life_ix = ? AND p.seq < ? AND e.kind = 'loop'"
        " ORDER BY p.seq DESC LIMIT 1",
        (snap.place_rev, place["life_ix"], row["seq"]),
    ).fetchone()
    if previous is None:
        return None
    now, before = json.loads(row["tools"] or "[]"), json.loads(previous["tools"] or "[]")
    return {
        "added": [name for name in now if name not in before],
        "removed": [name for name in before if name not in now],
    }


def _compact_discards(snap: Snapshot, row, place) -> list[dict]:
    """Earlier compact calls of the life that asked for messages to be removed."""
    if place is None or place["life_ix"] is None:
        return []
    calls = snap.conn.execute(
        "SELECT c.pos, c.arguments, e.key, p.turn FROM placement p"
        " JOIN calls c ON c.seq = p.seq JOIN entries e ON e.seq = p.seq"
        " WHERE p.rev = ? AND p.life_ix = ? AND p.seq < ? AND e.kind = 'loop'"
        " AND c.name = 'compact' ORDER BY c.seq, c.pos",
        (snap.place_rev, place["life_ix"], row["seq"]),
    )
    found = []
    for call in calls:
        args = _arguments(call["arguments"])
        if args is not None and (args.get("discard") is True or "notes" in args):
            found.append({"key": call["key"], "turn": call["turn"], "pos": call["pos"]})
    return found


def _input(snap: Snapshot, row, place, obs: dict | None) -> dict | None:
    if obs is None:
        return None
    counts = obs["counts"]
    messages = []
    for message in obs["messages"]:
        text = message.get("text") or ""
        earlier = first_text(snap, row, place, message)
        messages.append(
            {
                "pos": message.get("pos"),
                "role": message.get("role"),
                "status": message.get("status"),
                "name": message.get("name"),
                "tool_call_id": message.get("tool_call_id"),
                "text": text[:INPUT_TEXT_CHARS],
                "chars": len(text),
                "first_text": None if earlier is None else earlier[:INPUT_TEXT_CHARS],
            }
        )
    return {
        "sent": counts.get("sent"),
        "prev_sent": counts.get("prev_sent"),
        "new": counts.get("new"),
        "ambiguous": counts.get("ambiguous"),
        "shown_differently": counts.get("shown_differently"),
        "not_sent_again": counts.get("not_sent_again"),
        "identical_to_attempt": identical_to_attempt(snap, row, place, obs),
        "messages": messages,
    }


def entry_view(ctx, conn, params: dict) -> dict:
    """EntryDetails: the record's metadata, place, request summary, input and actions."""
    snap = Snapshot.load(ctx, conn, params)
    row = snap.entry(key_param(params))
    place = snap.place(row["seq"])
    life = snap.life(place["life_ix"])
    obs = observation(ctx, conn, snap, row, place)
    return {
        "revision": snap.rev,
        "key": row["key"],
        "seq": row["seq"],
        "segment": row["segment"],
        "line": row["line"],
        "timestamp": row["timestamp"],
        "epoch": row["epoch"],
        "stream": row["stream"],
        "kind": row["kind"],
        "model": row["model"],
        "usage": json.loads(row["usage"]) if row["usage"] else None,
        "status": row["status"],
        "error": row["error"],
        "outcome": outcome(row),
        "life": life["identity"] if life is not None else None,
        "life_ordinal": life["ordinal"] if life is not None else None,
        "turn": place["turn"],
        "attempt": place["attempt"],
        "attempt_count": place["attempts"],
        "request": {"messages": row["msg_count"], "tools": json.loads(row["tools"] or "[]")},
        "tools_change": _tools_change(snap, row, place),
        "input": _input(snap, row, place, obs),
        "compact_discards": _compact_discards(snap, row, place),
        "actions": actions(snap, row["seq"], row["key"], place["life_ix"]),
    }


def _shown(text: str | None, lines: int, chars: int) -> dict | None:
    return None if text is None else bounded(text, lines, chars)


def _value(value) -> str:
    text = " ".join(value.split()) if isinstance(value, str) else json.dumps(value)
    return clip(text, ARG_VALUE_CHARS)


def _preview_arguments(call) -> dict:
    """The head of a call's arguments: the recorded text, or for a whole-source write
    the source's own lines, under one line naming the call's other arguments.

    Lines shown and total count the recorded text's lines, or the source's; chars is
    always the recorded text's length, which is what the args field pages over.
    """
    recorded = call["arguments"]
    args = _arguments(recorded) if call["edit_kind"] == "source" else None
    name = _source_argument(args) if args is not None else None
    if name is None:
        return bounded(recorded, ARG_LINES, ARG_CHARS) | {"chars": len(recorded)}
    shown = bounded(args[name], ARG_LINES, ARG_CHARS)
    others = ", ".join(f"{key}: {_value(value)}" for key, value in args.items() if key != name)
    if others:
        shown["text"] = f"{clip(others, ARG_SUMMARY_CHARS)}\n{shown['text']}"
    return shown | {"chars": len(recorded)}


def preview_view(ctx, conn, params: dict) -> dict:
    """A bounded preview: CallPreview with ``call``, otherwise EntryPreview."""
    snap = Snapshot.load(ctx, conn, params)
    row = snap.entry(key_param(params))
    pos = int_param(params, "call", minimum=1)
    if pos is None:
        return {
            "revision": snap.rev,
            "kind": row["kind"],
            "outcome": outcome(row),
            "error": clip(row["error"], ERROR_CHARS),
            "reasoning": _shown(row["reasoning"], RESULT_LINES, RESULT_CHARS),
            "prompt": _shown(row["prompt"], RESULT_LINES, RESULT_CHARS),
            "reply": _shown(row["output"], RESULT_LINES, RESULT_CHARS),
        }
    call = _call(snap, row["seq"], pos)
    place = snap.place(row["seq"])
    result, text = call_result(snap, call, place["life_ix"])
    shown = _shown(text, RESULT_LINES, RESULT_CHARS) or {"text": None}
    edit = edit_size(call)
    return {
        "revision": snap.rev,
        "name": call["name"],
        "args": _preview_arguments(call),
        "edit": None if edit is None else edit | {"against": _against(snap, call)},
        "result": {
            "state": result["state"],
            "turn": result["turn"],
            "life_ordinal": result["life_ordinal"],
            "text": shown["text"],
            "lines_shown": shown.get("lines_shown", 0),
            "lines_total": shown.get("lines_total", 0),
        },
    }


def _recorded(ctx, conn, row) -> dict | None:
    """The entry's line as recorded, parsed as JSON; None when it is not a JSON object."""
    text = raw_line(ctx, conn, row["seq"]).decode("utf-8", errors="replace")
    try:
        entry = json.loads(text)
    except (ValueError, RecursionError):
        return None
    return entry if isinstance(entry, dict) else None


def field_text(ctx, conn, snap: Snapshot, key: str, name: str | None) -> str:
    """The whole text of one field of an entry, as recorded."""
    match = FIELD.fullmatch(name) if isinstance(name, str) else None
    if match is None:
        raise BadRequest(
            "field must be reasoning, output, args:N, result:N, input:N, request or raw"
        )
    row = snap.entry(key)
    kind = match.group(1) or match.group(2)
    text = None
    if kind in ("reasoning", "output"):
        text = row[kind]
    elif kind == "raw":
        text = raw_line(ctx, conn, row["seq"]).decode("utf-8", errors="replace")
    elif kind == "request":
        entry = _recorded(ctx, conn, row)
        request = entry.get("request") if entry is not None else None
        if isinstance(request, dict):
            text = json.dumps(request, indent=2, ensure_ascii=False)
    elif kind in ("args", "result"):
        call = _call(snap, row["seq"], int(match.group(3)))
        if kind == "args":
            text = call["arguments"]
        else:
            text = call_result(snap, call, snap.place(row["seq"])["life_ix"])[1]
    else:
        pos = int(match.group(3))
        message = message_at(row["input"], pos)
        if message is not None:
            text = message.get("text")
        elif row["kind"] != "unreadable":
            messages = parse_line(raw_line(ctx, conn, row["seq"])).messages
            text = message_text(messages[pos]) if pos < len(messages) else None
    if text is None:
        raise NotFound("field_unavailable")
    return text


def field_view(ctx, conn, params: dict) -> dict:
    """One 16,384-character page of a field; pages beyond the last read as the last."""
    snap = Snapshot.load(ctx, conn, params)
    key = key_param(params)
    number = int_param(params, "page", default=1, minimum=1)
    text = field_text(ctx, conn, snap, key, params.get("field"))
    return {"revision": snap.rev, "field": params["field"], **page(text, number)}


def download_field(ctx, conn, key, field) -> bytes:
    """A field's whole content at the newest revision, for a deliberate download.

    The raw line is its recorded bytes exactly, so a download hashes to its key even
    when the line is not valid UTF-8; every other field is its text in UTF-8.
    """
    try:
        split_key(key)
    except ValueError:
        raise BadRequest("key must be an entry key") from None
    snap = Snapshot.load(ctx, conn, {})
    if field == "raw":
        return raw_line(ctx, conn, snap.entry(key)["seq"])
    return field_text(ctx, conn, snap, key, field).encode("utf-8", errors="replace")


def compare_view(ctx, conn, params: dict) -> dict:
    """A whole-source write diffed against the previous recorded one, never a guess.

    With no earlier recorded write there is nothing to compare: ``against`` is null and
    the diff empty. Line edits and calls carrying no source are refused.
    """
    snap = Snapshot.load(ctx, conn, params)
    row = snap.entry(key_param(params))
    call = _call(snap, row["seq"], int_param(params, "call", minimum=1, required=True))
    args = _arguments(call["arguments"]) if call["edit_kind"] == "source" else None
    name = _source_argument(args) if args is not None else None
    if name is None:
        raise BadRequest("call must be a whole-source write")
    if call["prev_seq"] is None:
        return {"revision": snap.rev, "against": None, "diff": ""}
    previous = _call(snap, call["prev_seq"], call["prev_pos"])
    before = _arguments(previous["arguments"]) or {}
    old = before.get(name) if isinstance(before.get(name), str) else ""
    diff = difftext.unified_diff(
        old.splitlines(),
        args[name].splitlines(),
        fromfile="previous recorded write",
        tofile="this write",
        lineterm="",
    )
    return {"revision": snap.rev, "against": _against(snap, call), "diff": "\n".join(diff)}
