"""Lives, turns and attempts computed from entry metadata and tombstones.

A life is identified by the tombstone it follows, never by its ordinal, so the identity
survives when an open life ends or when an earlier tombstone is added or removed. Entries
are placed by time against the datable tombstones and grouped in index order, the same
boundaries the stage census uses. Nothing here reads files or the index: the indexer
builds the inputs and stores the result per revision.
"""

import bisect
import hashlib
import json
from dataclasses import dataclass, field

FIRST_LIFE = "first"


@dataclass(frozen=True)
class EntryMeta:
    seq: int
    key: str
    epoch: float | None
    stream: str
    kind: str
    has_reply: bool
    error: bool
    self_edits: int


@dataclass(frozen=True)
class Tomb:
    label: str
    epoch: float | None
    sha: str
    ending_kind: str


@dataclass
class LifeInfo:
    ix: int
    identity: str
    ordinal: int
    start_label: str | None
    end_label: str | None
    began: float | None
    ended: float | None
    ending_kind: str | None
    inexact: bool
    seqs: list[int] = field(default_factory=list)
    first_epoch: float | None = None
    last_epoch: float | None = None
    turns: int = 0
    subcalls: int = 0
    stream_requests: int = 0
    errors: int = 0
    self_edits: int = 0
    digest: str = ""


@dataclass
class Slot:
    seq: int
    life_ix: int | None
    turn: int | None
    attempt: int | None
    attempts: int | None
    final: bool


@dataclass
class Placement:
    lives: list[LifeInfo]
    slots: dict[int, Slot]
    unplaced: list[int]
    undatable: int


def life_identity(start_label: str | None) -> str:
    """The identity of the life that follows a tombstone, or of the first life."""
    return FIRST_LIFE if start_label is None else f"after:{start_label}"


def is_loop(entry: EntryMeta) -> bool:
    """Whether an entry is an attempt of a loop turn rather than a row between turns."""
    return entry.kind == "loop" and entry.stream == "core"


def life_digest(
    keys: list[str],
    start_label: str | None,
    start_sha: str | None,
    end_label: str | None,
    end_sha: str | None,
) -> str:
    """What a life's summary was written against: its entries and both boundaries.

    Ordinals and positions are left out so the digest moves only when the life's own
    contents or boundary evidence move, not when an unrelated life is renumbered.
    """
    material = json.dumps([sorted(keys), start_label, start_sha, end_label, end_sha])
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def _close_run(run: list[Slot], turn: int) -> None:
    """Number one turn's attempts; the run always ends at its replied or last attempt."""
    for position, slot in enumerate(run, start=1):
        slot.turn = turn
        slot.attempt = position
        slot.attempts = len(run)
        slot.final = position == len(run)


def _fill_life(life: LifeInfo, members: list[EntryMeta], slots: dict[int, Slot]) -> None:
    """Group a life's entries, in index order, into turns and count them."""
    run: list[Slot] = []
    for entry in members:
        slot = slots[entry.seq]
        if entry.error:
            life.errors += 1
        if entry.kind == "subcall":
            life.subcalls += 1
        elif entry.kind == "stream":
            life.stream_requests += 1
        if not is_loop(entry):
            continue
        life.self_edits += entry.self_edits
        run.append(slot)
        if entry.has_reply:
            life.turns += 1
            _close_run(run, life.turns)
            run = []
    if run:
        life.turns += 1
        _close_run(run, life.turns)
    life.seqs = [entry.seq for entry in members]
    epochs = [entry.epoch for entry in members]
    life.first_epoch = min(epochs) if epochs else None
    life.last_epoch = max(epochs) if epochs else None


def refill(life: LifeInfo, members: list[EntryMeta]) -> dict[int, Slot]:
    """Count a life afresh from the given entries, in index order, as place() counts it.

    The life's counts start from zero and its seqs and epochs are replaced; the returned
    slots number the entries' turns and attempts. A reader of an older revision uses
    this to see a life as it stood when only some of its entries were indexed.
    """
    slots = {entry.seq: Slot(entry.seq, life.ix, None, None, None, False) for entry in members}
    _fill_life(life, members, slots)
    return slots


def straddled(life_ixs) -> set[int]:
    """The lives of the nearest placed entries before and after each untimed entry, given
    every entry's life (None when untimed) in index order."""
    found: set[int] = set()
    previous: int | None = None
    waiting = False
    for life_ix in life_ixs:
        if life_ix is None:
            if previous is not None:
                found.add(previous)
            waiting = True
            continue
        if waiting:
            found.add(life_ix)
            waiting = False
        previous = life_ix
    return found


def _straddled_lives(ordered: list[EntryMeta], slots: dict[int, Slot]) -> set[int]:
    """The lives of the nearest placed entries before and after each untimed entry."""
    return straddled(slots[entry.seq].life_ix for entry in ordered)


def place(entries: list[EntryMeta], tombstones: list[Tomb]) -> Placement:
    """Place every entry in a life, or in the unplaced list when it has no usable time.

    Each datable tombstone ends one life and the last life stays open. An entry belongs
    to the life whose interval contains its time; one stamped exactly at a tombstone's
    time starts the next life, as in the stage census. A tombstone that cannot be dated
    sets no boundary, so every life is marked inexact rather than silently absorbing the
    entries that boundary would have separated. An untimed entry marks inexact the lives
    on either side of it in index order, since it may belong to either.
    """
    ordered = sorted(entries, key=lambda entry: entry.seq)
    datable = sorted(
        (t for t in tombstones if t.epoch is not None), key=lambda t: (t.epoch, t.label)
    )
    undatable = sum(1 for t in tombstones if t.epoch is None)
    ends = [t.epoch for t in datable]

    slots: dict[int, Slot] = {}
    members: list[list[EntryMeta]] = [[] for _ in range(len(datable) + 1)]
    unplaced: list[int] = []
    for entry in ordered:
        if entry.epoch is None:
            slots[entry.seq] = Slot(entry.seq, None, None, None, None, False)
            unplaced.append(entry.seq)
            continue
        ix = bisect.bisect_right(ends, entry.epoch)
        slots[entry.seq] = Slot(entry.seq, ix, None, None, None, False)
        members[ix].append(entry)

    straddled = _straddled_lives(ordered, slots)
    lives: list[LifeInfo] = []
    for ix, life_entries in enumerate(members):
        start = datable[ix - 1] if ix > 0 else None
        end = datable[ix] if ix < len(datable) else None
        life = LifeInfo(
            ix=ix,
            identity=life_identity(start.label if start else None),
            ordinal=ix + 1,
            start_label=start.label if start else None,
            end_label=end.label if end else None,
            began=None,
            ended=end.epoch if end else None,
            ending_kind=end.ending_kind if end else None,
            inexact=undatable > 0 or ix in straddled,
        )
        _fill_life(life, life_entries, slots)
        life.began = start.epoch if start else life.first_epoch
        life.digest = life_digest(
            [entry.key for entry in life_entries],
            life.start_label,
            start.sha if start else None,
            life.end_label,
            end.sha if end else None,
        )
        lives.append(life)

    return Placement(lives=lives, slots=slots, unplaced=unplaced, undatable=undatable)
