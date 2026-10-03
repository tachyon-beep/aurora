"""The history page's JSON views, one function per route, built from one host's index.

Each view takes the host's runtime, a connection held in one read transaction, and the
request's parameters, and returns the response body. Each reads one index revision: the
one the request names, which must still be stored, or else the newest. Views only read:
they never call a model, enqueue a summary job or index anything. The stream and the
entry evidence views live in views_stream and views_entry and are exported from here.
"""

import datetime
import re

from aurora_history.views_common import (
    ERROR_CHARS,
    LIFE_PAGE,
    ROW_CAP,
    BadRequest,
    NotFound,
    RevisionUnavailable,
    Snapshot,
    SourceFailed,
    clip,
    flag,
    int_param,
    key_param,
    limit_param,
    outcome,
    text_param,
    worker_enabled,
)
from aurora_history.views_entry import (
    compare_view,
    download_field,
    entry_view,
    field_view,
    preview_view,
)
from aurora_history.views_stream import stream_view
from aurora_history.worker import summary_view

__all__ = [
    "BadRequest",
    "NotFound",
    "RevisionUnavailable",
    "SourceFailed",
    "compare_view",
    "coverage_view",
    "download_field",
    "entry_view",
    "field_view",
    "find_view",
    "hosts_view",
    "lives_view",
    "preview_view",
    "revision_view",
    "stream_view",
    "turns_view",
]

LABEL_CHARS = 60
LABEL_SOURCE_CHARS = 400
DAY_SECONDS = 86_400
STEPS = ("tombstones", "archives", "live")
_ORDINAL = re.compile(r"(?:life\s*)?0*([0-9]{1,9})", re.IGNORECASE)
_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
NAV_ROWS = (
    "SELECT p.seq, p.turn, p.attempt, p.attempts, p.final, e.key, e.kind, e.epoch, e.status,"
    " e.error, e.has_reply, substr(e.output, 1, ?) AS output, substr(e.prompt, 1, ?) AS prompt"
    " FROM placement p JOIN entries e ON e.seq = p.seq"
    " WHERE p.rev = ? AND p.life_ix = ? AND p.seq > ? AND p.seq < ? AND p.seq <= ?"
    " ORDER BY p.seq {order} LIMIT ?"
)
NAV_ANY = (
    "SELECT 1 FROM placement WHERE rev = ? AND life_ix = ? AND seq > ? AND seq < ? AND seq <= ?"
    " LIMIT 1"
)
NO_SEQ = 2**62


def _failed(state: dict) -> bool:
    errors = state.get("errors")
    if errors is None:
        return state.get("error") is not None
    return any(errors.get(step) for step in STEPS)


def hosts_view(ctx, conn, params: dict) -> dict:
    """One host's row for /api/hosts: its status, indexed entries and indexing state.

    ``indexing`` is true while the indexer has not yet read the live file to its end
    without an error or a wait for an archive, which is the index still being built.
    """
    latest = ctx.store.latest_revision(conn)
    entries = 0
    if latest is not None:
        max_seq = conn.execute("SELECT max_seq FROM revisions WHERE id = ?", (latest,)).fetchone()
        entries = conn.execute(
            "SELECT COUNT(*) FROM entries WHERE seq <= ?", (max_seq[0],)
        ).fetchone()[0]
    if ctx.indexer is not None:
        state = ctx.indexer.state()
        waiting = bool(state.get("waiting_for_archive"))
        indexing = not state.get("live_complete") and not waiting and not _failed(state)
    else:
        waiting = bool(ctx.store.get_meta(conn, "waiting_for_archive", False))
        indexing = False
    status = ctx.status or {}
    return {
        "n": ctx.n,
        "label": f"Host {ctx.n}",
        "status": status.get("status", "ok"),
        "detail": status.get("detail"),
        "entries": entries,
        "revision": latest,
        "indexing": indexing,
        "waiting_for_archive": waiting,
    }


def revision_view(ctx, conn, params: dict) -> dict:
    """The newest revision and what changed since the reader's own (``since``).

    Boundaries changed when the two revisions' tombstone manifests differ; the counts
    compare entry bounds. A ``since`` that was never recorded is refused with the newest.
    """
    latest = ctx.store.latest_revision(conn)
    since = int_param(params, "since", minimum=0)
    body = {"revision": latest, "changed": False, "boundaries_changed": False, "new_entries": 0}
    if latest is None or since is None:
        return body
    query = "SELECT max_seq, tombstones FROM revisions WHERE id = ?"
    old = conn.execute(query, (since,)).fetchone()
    if old is None:
        raise RevisionUnavailable(latest)
    new = conn.execute(query, (latest,)).fetchone()
    return body | {
        "changed": since != latest,
        "boundaries_changed": old["tombstones"] != new["tombstones"],
        "new_entries": max(0, new["max_seq"] - old["max_seq"]),
    }


def _life_rows(snap: Snapshot, lives, enabled: bool, summaries: bool) -> list[dict]:
    rows = []
    for life in lives:
        row, view = snap.life_row(life["ix"], enabled)
        rows.append(row | {"summary": view} if summaries else row)
    return rows


def lives_view(ctx, conn, params: dict) -> dict:
    """A page of life rows: from the start, around a life, or after or before an index."""
    snap = Snapshot.load(ctx, conn, params)
    limit = limit_param(params, LIFE_PAGE)
    total = len(snap.lives)
    around = text_param(params, "around")
    after = int_param(params, "after", minimum=0)
    before = int_param(params, "before", minimum=0)
    if around is not None:
        life = snap.life_by_identity(around)
        if life is None:
            raise NotFound("life_not_found")
        start = max(0, life["ix"] - limit // 2)
        end = min(total, start + limit)
        start = max(0, end - limit)
    elif after is not None:
        start = after + 1
        end = min(total, start + limit)
    elif before is not None:
        end = min(before, total)
        start = max(0, end - limit)
    else:
        start, end = 0, min(total, limit)
    tombstones = [entry for entry in snap.tombstones().values() if entry[2]]
    return {
        "revision": snap.rev,
        "lives": _life_rows(
            snap, snap.lives[start:end], worker_enabled(params), flag(params, "summaries")
        ),
        "total": total,
        "has_earlier": start > 0 and total > 0,
        "has_later": end < total,
        "unplaced": snap.unplaced_count(),
        "tombstones": len(tombstones),
        "undatable_tombstones": sum(1 for epoch, _, _ in tombstones if epoch is None),
    }


def _label(names: list[str], output: str | None, prompt: str | None) -> str:
    """Tool names, consecutive repeats collapsed, else the start of the output or prompt."""
    runs: list[list] = []
    for name in names:
        if runs and runs[-1][0] == name:
            runs[-1][1] += 1
        else:
            runs.append([name, 1])
    if runs:
        text = ", ".join(name if count == 1 else f"{name} ×{count}" for name, count in runs)
    else:
        text = " ".join((output or prompt or "").split())
    return clip(text, LABEL_CHARS)


def _nav_rows(snap: Snapshot, life_ix: int, low: int, high: int, limit: int, descending=False):
    """Up to limit of a life's placed rows with low < seq < high, in index order or reversed."""
    sql = NAV_ROWS.format(order="DESC" if descending else "ASC")
    params = (LABEL_SOURCE_CHARS, LABEL_SOURCE_CHARS, snap.rev, life_ix, low, high, snap.max_seq)
    return snap.conn.execute(sql, (*params, limit)).fetchall()


def _nav_any(snap: Snapshot, life_ix: int, low: int, high: int) -> bool:
    """Whether the life holds any placed row with low < seq < high at this revision."""
    found = snap.conn.execute(NAV_ANY, (snap.rev, life_ix, low, high, snap.max_seq)).fetchone()
    return found is not None


def _nav_window(snap: Snapshot, life_ix: int, seq: int, limit: int) -> tuple[list, bool, bool]:
    """At most limit rows centred on the row at seq: half before it, the rest from it on.

    When one side runs out, the other fills the window, so a target near either end of
    the life still gets a full window.
    """
    earlier = _nav_rows(snap, life_ix, -1, seq, limit + 1, descending=True)
    later = _nav_rows(snap, life_ix, seq - 1, NO_SEQ, limit + 1)
    before = min(len(earlier), (limit - 1) // 2)
    after = min(len(later), limit - before)
    before = min(len(earlier), limit - after)
    rows = earlier[:before][::-1] + later[:after]
    return rows, len(earlier) > before, len(later) > after


def turns_view(ctx, conn, params: dict) -> dict:
    """A life's navigator rows in index order: every attempt, sub-call and stream request.

    ``after=<seq>`` (the default, from the start) pages forward and ``before=<seq>`` back;
    ``around=<entry key>`` returns a window centred on that entry's own row, and a key the
    life does not hold at this revision is not found. With more than one, ``around`` is
    used, then ``before``. Every page says whether the life has rows on either side.
    """
    snap = Snapshot.load(ctx, conn, params)
    identity = text_param(params, "life", required=True)
    life = snap.life_by_identity(identity)
    if life is None:
        raise NotFound("life_not_found")
    limit = limit_param(params, ROW_CAP)
    after = int_param(params, "after", default=0, minimum=0)
    before = int_param(params, "before", minimum=0)
    ix = life["ix"]
    if params.get("around"):
        key = key_param(params, "around")
        found = conn.execute(
            "SELECT seq FROM entries WHERE key = ? AND seq <= ?", (key, snap.max_seq)
        ).fetchone()
        place = snap.place(found["seq"]) if found is not None else None
        if place is None or place["life_ix"] != ix:
            raise NotFound("entry_not_found")
        rows, has_earlier, has_later = _nav_window(snap, ix, place["seq"], limit)
    elif before is not None:
        rows = _nav_rows(snap, ix, -1, before, limit + 1, descending=True)
        has_earlier = len(rows) > limit
        rows = rows[:limit][::-1]
        has_later = _nav_any(snap, ix, before - 1, NO_SEQ)
    else:
        rows = _nav_rows(snap, ix, after, NO_SEQ, limit + 1)
        has_later = len(rows) > limit
        rows = rows[:limit]
        has_earlier = _nav_any(snap, ix, -1, after + 1)
    return {
        "revision": snap.rev,
        "life": identity,
        "rows": _nav(conn, rows),
        "has_earlier": has_earlier,
        "has_later": has_later,
    }


def _nav(conn, rows) -> list[dict]:
    """NavRows for placed rows in index order, labelled by the tools each entry called."""
    calls: dict[int, list] = {}
    if rows:
        found = conn.execute(
            "SELECT seq, name, self_edit FROM calls WHERE seq BETWEEN ? AND ? ORDER BY seq, pos",
            (rows[0]["seq"], rows[-1]["seq"]),
        )
        for call in found:
            calls.setdefault(call["seq"], []).append(call)
    nav = []
    for row in rows:
        made = calls.get(row["seq"], [])
        if row["kind"] == "loop" and row["attempts"] is not None:
            kind = "turn" if row["final"] else "attempt"
        else:
            kind = row["kind"]
        nav.append(
            {
                "kind": kind,
                "key": row["key"],
                "seq": row["seq"],
                "turn": row["turn"],
                "attempt": row["attempt"],
                "attempt_count": row["attempts"],
                "epoch": row["epoch"],
                "label": _label([call["name"] for call in made], row["output"], row["prompt"]),
                "self_edit": any(call["self_edit"] for call in made),
                "outcome": outcome(row),
                "error": clip(row["error"], ERROR_CHARS),
            }
        )
    return nav


def _day(text: str) -> tuple[float, float] | None:
    try:
        day = datetime.date.fromisoformat(text)
    except ValueError:
        return None
    start = datetime.datetime(day.year, day.month, day.day, tzinfo=datetime.timezone.utc)
    return start.timestamp(), start.timestamp() + DAY_SECONDS


def find_view(ctx, conn, params: dict) -> dict:
    """Find life candidates by ordinal, tombstone label or UTC date, or a turn's final
    attempt in a life. Nothing nearby is offered in place of a missing match."""
    snap = Snapshot.load(ctx, conn, params)
    identity = text_param(params, "in")
    if identity is not None:
        turn = int_param(params, "turn", minimum=1, required=True)
        life = snap.life_by_identity(identity)
        if life is None:
            raise NotFound("life_not_found")
        row = conn.execute(
            "SELECT e.key FROM placement p JOIN entries e ON e.seq = p.seq"
            " WHERE p.rev = ? AND p.life_ix = ? AND p.turn = ? AND p.final = 1 AND p.seq <= ?",
            (snap.rev, life["ix"], turn, snap.max_seq),
        ).fetchone()
        return {"revision": snap.rev, "key": row["key"] if row else None}
    text = (text_param(params, "life", required=True) or "").strip()
    if not text:
        raise BadRequest("life is required")
    ordinal = _ORDINAL.fullmatch(text)
    if ordinal is not None:
        found = [life for life in snap.lives if life["ordinal"] == int(ordinal.group(1))]
    elif _DATE.fullmatch(text):
        day = _day(text)
        found = [
            life
            for life in snap.lives
            if day is not None
            and life["first_epoch"] is not None
            and life["first_epoch"] < day[1]
            and life["last_epoch"] >= day[0]
        ]
    else:
        found = [life for life in snap.lives if text in (life["end_label"], life["identity"])]
    rows = _life_rows(snap, found[:ROW_CAP], worker_enabled(params), False)
    return {"revision": snap.rev, "candidates": rows}


def coverage_view(ctx, conn, params: dict) -> dict:
    """How many ended lives with indexed entries have a usable summary at this revision.

    The open life is not counted; ended lives with no indexed entries are counted apart.
    Partial and older counts are qualifiers of with_summary, and may overlap.
    """
    snap = Snapshot.load(ctx, conn, params)
    enabled = worker_enabled(params)
    counts = dict.fromkeys(("ended", "with_summary", "partial", "older", "no_entries"), 0)
    for life in snap.lives:
        if life["end_label"] is None:
            continue
        if life["first_seq"] is None:
            counts["no_entries"] += 1
            continue
        counts["ended"] += 1
        view = summary_view(conn, snap.rev, life, enabled)
        if view["status"] == "available":
            counts["with_summary"] += 1
            counts["partial"] += view["coverage"] == "partial"
            counts["older"] += view["freshness"] == "older"
    return {
        "revision": snap.rev,
        **counts,
        "unplaced": snap.unplaced_count(),
        "worker": "on" if enabled else "off",
    }
