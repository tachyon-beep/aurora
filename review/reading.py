"""One life read in order: what each turn reasoned, did and got back, on one page."""

import json

from aurora_history import views
from aurora_history.views_common import Snapshot, call_result, key_param, limit_param

PAGE_TURNS = 25
PAGE_TURNS_MAX = 50
TEXT_CHARS = 8_000
ARGUMENT_CHARS = 6_000
RESULT_CHARS = 6_000
ARGUMENT_FIELDS = 12


def _shown(text, limit):
    """The head of a recorded text and its full length, or None when nothing was recorded."""
    if not text:
        return None
    return {"text": text[:limit], "chars": len(text)}


def _fields(arguments):
    """A call's arguments one by one, so that a script or a file keeps its own lines."""
    try:
        values = json.loads(arguments)
    except (ValueError, RecursionError):
        values = None
    if not isinstance(values, dict) or len(values) > ARGUMENT_FIELDS:
        return [{"name": None} | (_shown(arguments, ARGUMENT_CHARS) or {"text": "", "chars": 0})]
    fields = []
    for name, value in values.items():
        text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
        fields.append({"name": name[:80], "text": text[:ARGUMENT_CHARS], "chars": len(text)})
    return fields


def _calls(snap, seq, life_ix):
    rows = snap.conn.execute("SELECT * FROM calls WHERE seq=? ORDER BY pos", (seq,)).fetchall()
    calls = []
    for call in rows:
        result, text = call_result(snap, call, life_ix)
        calls.append(
            {
                "pos": call["pos"],
                "name": call["name"],
                "self_edit": bool(call["self_edit"]),
                "arguments": _fields(call["arguments"]),
                "state": result["state"],
                "result": _shown(text, RESULT_CHARS),
            }
        )
    return calls


def reading_view(ctx, conn, params):
    """A page of a life's turns. Without a life, the newest with turns; without a position, its latest page."""
    snap = Snapshot.load(ctx, conn, params)
    identity = params.get("life")
    if not identity and params.get("around"):
        # A link to one turn names no life, and the turn may belong to an older one.
        place = snap.place(snap.entry(key_param(params, "around"))["seq"])
        if place["life_ix"] is None:
            raise views.NotFound("entry_not_found")
        identity = snap.lives[place["life_ix"]]["identity"]
    if not identity:
        if not snap.lives:
            raise views.NotFound("life_not_found")
        # A conversation that has only just started has nothing to read yet.
        begun = [each for each in snap.lives if each["first_seq"] is not None]
        identity = (begun or snap.lives)[-1]["identity"]
    query = {k: params[k] for k in ("after", "before", "around", "revision") if params.get(k)}
    if not query.keys() & {"after", "before", "around"}:
        query["before"] = str(10**12 - 1)
    query["limit"] = str(min(limit_param(params, PAGE_TURNS), PAGE_TURNS_MAX))
    page = views.turns_view(ctx, conn, query | {"life": identity})
    life = snap.life_by_identity(identity)
    turns = []
    for row in page["rows"]:
        entry = conn.execute(
            """SELECT e.reasoning,e.output,e.prompt,e.error,e.model,s.summary
               FROM entries e LEFT JOIN review_summaries s ON e.seq=s.seq WHERE e.seq=?""",
            (row["seq"],),
        ).fetchone()
        turns.append(
            {k: row[k] for k in ("seq", "key", "turn", "kind", "epoch")}
            | {
                "model": entry["model"],
                "reasoning": _shown(entry["reasoning"], TEXT_CHARS),
                "summary": None if entry["reasoning"] else _shown(entry["summary"], TEXT_CHARS),
                "prompt": _shown(entry["prompt"], TEXT_CHARS)
                if row["kind"] not in ("turn", "attempt")
                else None,
                "reply": _shown(entry["output"], TEXT_CHARS),
                "error": (entry["error"] or "")[:1000] or None,
                "calls": _calls(snap, row["seq"], life["ix"]),
            }
        )
    ordinals = [{"life": each["identity"], "ordinal": each["ordinal"]} for each in snap.lives]
    return {
        "revision": page["revision"],
        "life": identity,
        "ordinal": life["ordinal"],
        "open": life["end_label"] is None,
        "lives": ordinals[-200:],
        "turns": turns,
        "has_earlier": page["has_earlier"],
        "has_later": page["has_later"],
    }
