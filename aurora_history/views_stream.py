"""The reading stream: lives, the turns within them and the rows between turns, a page at
a time.

A page is cut from a skeleton of units, each with its cursor: a life's start, each turn at
its final attempt, each sub-call, stream request or unreadable entry, a life's end, and,
after the last life, the unplaced section. Only the units a page takes are filled with
their content, so a page costs what it shows, not what the lives around it hold.
"""

from dataclasses import dataclass

from aurora_history.views_common import (
    ERROR_CHARS,
    STREAM_PAGE,
    BadRequest,
    Snapshot,
    actions,
    clip,
    cursor_text,
    field,
    flag,
    identical_to_attempt,
    key_param,
    limit_param,
    observation,
    outcome,
    parse_cursor,
    text_param,
    worker_enabled,
)
from stage.data import MIN_SUMMARY_CHARS, first_sentence

LIFE_BLOCKS = 20
NO_SEQ = 2**62
REFUSED_ROWS_MAX = 200
UNITS = (
    "SELECT p.seq, p.attempts, p.final, e.kind FROM placement p JOIN entries e ON e.seq = p.seq"
    " WHERE p.rev = ? AND p.life_ix IS ? AND p.seq <= ? AND p.seq > ? AND p.seq < ?"
    " ORDER BY p.seq {order}"
)
TURN_ROWS = (
    "SELECT p.seq, p.life_ix, p.turn, p.attempt, p.attempts, p.final,"
    " e.key, e.epoch, e.kind, e.has_reply, e.status, substr(e.error, 1, ?) AS error"
    " FROM placement p JOIN entries e ON e.seq = p.seq"
    " WHERE p.rev = ? AND p.life_ix = ? AND p.turn = ? AND p.seq < ?"
)


@dataclass(frozen=True)
class Unit:
    """One stream item before it is filled; weight is the entries it holds (0 for blocks)."""

    cursor: tuple[int, int, int]
    type: str
    seq: int | None = None
    weight: int = 0

    @property
    def block(self) -> bool:
        return self.weight == 0


# The skeleton.


def _entry_units(snap: Snapshot, section: int, low: int, high: int, descending: bool):
    """A section's entry units with low < seq < high; a turn stands at its final attempt."""
    life_ix = None if section == snap.unplaced_ix else section
    rows = snap.conn.execute(
        UNITS.format(order="DESC" if descending else "ASC"),
        (snap.place_rev, life_ix, snap.max_seq, low, high),
    )
    for row in map(snap.slot, rows):
        cursor = (section, 1, row["seq"])
        if row["kind"] == "loop" and row["attempts"] is not None:
            if row["final"]:
                yield Unit(cursor, "turn", row["seq"], row["attempts"])
        else:
            yield Unit(cursor, "row", row["seq"], 1)


def _opening(snap: Snapshot, section: int) -> Unit | None:
    if section < snap.unplaced_ix:
        return Unit((section, 0, 0), "life_start")
    return Unit((section, 0, 0), "unplaced_start") if snap.unplaced_count() else None


def _closing(snap: Snapshot, section: int) -> Unit | None:
    life = snap.life(section)
    return Unit((section, 2, 0), "life_end") if life and life["end_label"] is not None else None


def _section_forward(snap: Snapshot, section: int, after: tuple | None):
    opening = _opening(snap, section)
    if opening is None:
        return
    if after is None or opening.cursor > after:
        yield opening
    if after is None or after < (section, 1, 0):
        low = -1
    elif after[:2] == (section, 1):
        low = after[2]
    else:
        low = None
    if low is not None:
        yield from _entry_units(snap, section, low, NO_SEQ, descending=False)
    closing = _closing(snap, section)
    if closing is not None and (after is None or closing.cursor > after):
        yield closing


def _section_backward(snap: Snapshot, section: int, before: tuple | None):
    opening = _opening(snap, section)
    if opening is None:
        return
    closing = _closing(snap, section)
    if closing is not None and (before is None or closing.cursor < before):
        yield closing
    if before is None or before >= (section, 2, 0):
        high = NO_SEQ
    elif before[:2] == (section, 1):
        high = before[2]
    else:
        high = None
    if high is not None:
        yield from _entry_units(snap, section, -1, high, descending=True)
    if before is None or opening.cursor < before:
        yield opening


def forward(snap: Snapshot, after: tuple | None = None):
    """Every unit with a cursor greater than after (every unit when after is None)."""
    first = 0 if after is None else after[0]
    for section in range(first, snap.unplaced_ix + 1):
        yield from _section_forward(snap, section, after if section == first else None)


def backward(snap: Snapshot, before: tuple | None = None):
    """Every unit with a cursor less than before, nearest first."""
    last = snap.unplaced_ix if before is None else min(before[0], snap.unplaced_ix)
    for section in range(last, -1, -1):
        bound = before if before is not None and section == before[0] else None
        yield from _section_backward(snap, section, bound)


def _from(cursor: tuple) -> tuple:
    """The bound that makes forward() include the cursor itself."""
    return cursor[0], cursor[1], cursor[2] - 1


def _take(units, entries: int, blocks: int) -> tuple[list[Unit], bool]:
    """Units until the entry or block budget is spent; a turn is never cut. True when
    a unit was left behind."""
    taken: list[Unit] = []
    used_entries = used_blocks = 0
    for unit in units:
        if used_entries >= entries or (unit.block and used_blocks >= blocks):
            return taken, True
        if unit.block:
            used_blocks += 1
        else:
            used_entries += unit.weight
        taken.append(unit)
    return taken, False


def _around(snap: Snapshot, unit: Unit, limit: int) -> tuple[list[Unit], bool, bool]:
    """About half a page before a target and half after it, with the target itself."""
    half = limit // 2
    before, earlier = _take(backward(snap, unit.cursor), half, LIFE_BLOCKS // 2)
    blocks = LIFE_BLOCKS // 2 - (1 if unit.block else 0)
    after, later = _take(forward(snap, unit.cursor), max(limit - half - unit.weight, 0), blocks)
    return before[::-1] + [unit] + after, earlier, later


# Targets.


def _entry_unit(snap: Snapshot, seq: int) -> tuple[Unit | None, bool]:
    """The unit holding an entry, and whether the entry is an earlier attempt within it."""
    place = snap.place(seq)
    if place is None:
        return None, False
    section = snap.unplaced_ix if place["life_ix"] is None else place["life_ix"]
    if place["kind"] != "loop" or place["attempts"] is None:
        return Unit((section, 1, seq), "row", seq, 1), False
    if place["final"]:
        return Unit((section, 1, seq), "turn", seq, place["attempts"]), False
    final = snap.final_seq(place["life_ix"], place["turn"])
    if final is None:
        return None, False
    return Unit((section, 1, final), "turn", final, place["attempts"]), True


def _target(snap: Snapshot, params: dict) -> tuple[Unit | None, str | None]:
    """The unit a positional request names, and the attempt key it targets inside a turn."""
    if params.get("entry"):
        key = key_param(params, "entry")
        row = snap.conn.execute(
            "SELECT seq FROM entries WHERE key = ? AND seq <= ?", (key, snap.max_seq)
        ).fetchone()
        unit, attempt = _entry_unit(snap, row["seq"]) if row else (None, False)
        return unit, key if attempt else None
    if params.get("life"):
        life = snap.life_by_identity(params["life"])
        at = text_param(params, "at")
        if at not in (None, "end"):
            raise BadRequest("at must be end")
        if life is None:
            return None, None
        ix = life["ix"]
        if at is None:
            return Unit((ix, 0, 0), "life_start"), None
        if life["end_label"] is not None:
            return Unit((ix, 2, 0), "life_end"), None
        return next(backward(snap, (ix, 2, 0))), None
    if flag(params, "latest"):
        seq = snap.conn.execute(
            "SELECT MAX(seq) FROM placement WHERE rev = ? AND seq <= ?",
            (snap.place_rev, snap.max_seq),
        ).fetchone()[0]
        return (_entry_unit(snap, seq)[0] if seq is not None else None), None
    if snap.rev is None or not snap.unplaced_count():
        return None, None
    return Unit((snap.unplaced_ix, 0, 0), "unplaced_start"), None


# Filling units.


class _Filler:
    def __init__(self, ctx, conn, snap: Snapshot, enabled: bool, target_attempt=None):
        self.ctx = ctx
        self.conn = conn
        self.snap = snap
        self.enabled = enabled
        self.target_attempt = target_attempt

    def item(self, unit: Unit) -> dict:
        return getattr(self, unit.type)(unit) | {"cursor": cursor_text(unit.cursor)}

    def life_start(self, unit: Unit) -> dict:
        row, view = self.snap.life_row(unit.cursor[0], self.enabled)
        return {"type": "life_start", "life": row, "summary": view}

    def life_end(self, unit: Unit) -> dict:
        ix = unit.cursor[0]
        life = self.snap.lives[ix]
        label = life["end_label"]
        digest = self.snap.tombstones().get(label, (None, None, False))[1]
        stored = self.conn.execute(
            "SELECT sha256, text FROM tombstones WHERE label = ?", (label,)
        ).fetchone()
        text = None
        if stored is not None and digest is not None and stored["sha256"] == digest:
            text = stored["text"]
        following = self.snap.life(ix + 1)
        gap = None
        if following is not None and following["first_epoch"] is not None:
            gap = following["first_epoch"] - life["ended"]
        return {
            "type": "life_end",
            "life": self.snap.life_row(ix, self.enabled)[0],
            "tombstone": {
                "label": label,
                "ending_kind": life["ending_kind"],
                "epoch": life["ended"],
                "note": first_sentence(text, floor=MIN_SUMMARY_CHARS) if text else None,
                "digest": digest,
                "text": text,
            },
            "gap_seconds": gap,
        }

    def unplaced_start(self, unit: Unit) -> dict:
        return {"type": "unplaced_start", "count": self.snap.unplaced_count()}

    def row(self, unit: Unit) -> dict:
        row = self.conn.execute("SELECT * FROM entries WHERE seq = ?", (unit.seq,)).fetchone()
        life = self.snap.life(unit.cursor[0])
        return {
            "type": "row",
            "kind": row["kind"],
            "key": row["key"],
            "seq": row["seq"],
            "epoch": row["epoch"],
            "timestamp": row["timestamp"],
            "life": life["identity"] if life is not None else None,
            "stream": row["stream"],
            "prompt": row["prompt"],
            "reply_chars": len(row["output"]) if row["output"] is not None else None,
            "outcome": outcome(row),
        }

    def turn(self, unit: Unit) -> dict:
        ix = unit.cursor[0]
        place = self.snap.place(unit.seq)
        final = self.snap.slot(
            self.conn.execute(
                "SELECT e.*, p.life_ix, p.turn, p.attempt, p.attempts, p.final"
                " FROM entries e JOIN placement p ON p.seq = e.seq WHERE e.seq = ? AND p.rev = ?",
                (unit.seq, self.snap.place_rev),
            ).fetchone()
        )
        params = (ERROR_CHARS + 1, self.snap.place_rev, ix, place["turn"], unit.seq)
        rows = [
            self.snap.slot(row)
            for row in self.conn.execute(
                TURN_ROWS + " ORDER BY p.seq DESC LIMIT ?", (*params, REFUSED_ROWS_MAX)
            )
        ]
        if self.target_attempt and not any(row["key"] == self.target_attempt for row in rows):
            target = self.conn.execute(
                TURN_ROWS + " AND e.key = ?", (*params, self.target_attempt)
            ).fetchone()
            if target is not None:
                rows.append(self.snap.slot(target))
        rows.sort(key=lambda row: row["seq"])
        life = self.snap.lives[ix]
        obs = observation(self.ctx, self.conn, self.snap, final, place)
        acts = actions(self.snap, final["seq"], final["key"], ix)
        return {
            "type": "turn",
            "life": life["identity"],
            "life_ordinal": life["ordinal"],
            "turn": final["turn"],
            "key": final["key"],
            "seq": final["seq"],
            "epoch": final["epoch"],
            "timestamp": final["timestamp"],
            "attempt": final["attempt"],
            "attempt_count": final["attempts"],
            "refused_omitted": max(0, final["attempts"] - 1 - len(rows)),
            "refused": [
                {
                    "key": row["key"],
                    "seq": row["seq"],
                    "epoch": row["epoch"],
                    "attempt": row["attempt"],
                    "outcome": outcome(row),
                    "error": clip(row["error"], ERROR_CHARS),
                }
                for row in rows
                if not row["final"]
            ],
            "outcome": outcome(final),
            "reasoning": field(final["reasoning"]),
            "output": field(final["output"]),
            "actions": acts,
            "self_edits": sum(1 for action in acts if action["self_edit"]),
            "input": {
                "new": obs["counts"]["new"],
                "sent": obs["counts"]["sent"],
                "identical_to_attempt": identical_to_attempt(self.snap, final, place, obs),
            },
        }


def _page(snap: Snapshot, params: dict, limit: int) -> tuple:
    """(units, has_earlier, has_later, target unit, attempt key, missing) for a request."""
    after = parse_cursor(params, "after")
    before = parse_cursor(params, "before")
    if (
        params.get("entry")
        or params.get("life")
        or flag(params, "latest")
        or flag(params, "unplaced")
    ):
        unit, attempt = _target(snap, params)
        if unit is not None:
            return *_around(snap, unit, limit), unit, attempt, False
        if not flag(params, "latest"):
            return [], False, False, None, None, True
        units, earlier = _take(backward(snap), limit, LIFE_BLOCKS)
        return units[::-1], earlier, False, None, None, False
    if after is not None:
        units, later = _take(forward(snap, after), limit, LIFE_BLOCKS)
        edge = units[0].cursor if units else (after[0], after[1], after[2] + 1)
        return units, next(backward(snap, edge), None) is not None, later, None, None, False
    if before is not None:
        units, earlier = _take(backward(snap, before), limit, LIFE_BLOCKS)
        units.reverse()
        edge = units[-1].cursor if units else _from(before)
        return units, earlier, next(forward(snap, edge), None) is not None, None, None, False
    units, later = _take(forward(snap), limit, LIFE_BLOCKS)
    return units, False, later, (units[0] if units else None), None, False


def stream_view(ctx, conn, params: dict) -> dict:
    """One page of the stream: a neighbourhood around a target, or a page beside a cursor.

    ``entry``, ``life`` (with ``at=end``), ``latest`` and ``unplaced`` name a target and
    return about half a page on each side of it; ``after`` and ``before`` continue from a
    loaded edge; ``start`` (the default) opens at the first life. A page stops after
    ``limit`` entries, finishing the turn in progress, and holds at most 20 life blocks.
    A key or life the revision does not hold, or an empty unplaced section, reports
    ``missing`` with no items; it never opens a nearby record instead.
    """
    snap = Snapshot.load(ctx, conn, params)
    limit = limit_param(params, STREAM_PAGE)
    units, earlier, later, target, attempt, missing = _page(snap, params, limit)
    filler = _Filler(ctx, conn, snap, worker_enabled(params), attempt)
    return {
        "revision": snap.rev,
        "items": [filler.item(unit) for unit in units],
        "has_earlier": earlier,
        "has_later": later,
        "target": None if target is None else cursor_text(target.cursor),
        "target_attempt": attempt,
        "missing": missing,
    }
