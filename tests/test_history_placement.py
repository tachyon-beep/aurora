import hashlib
import json

from aurora_history.placement import EntryMeta, Tomb, place
from stage.data import classify_life

BASE = 1_790_000_000.0


def _key(n):
    return hashlib.sha256(f"entry {n}".encode()).hexdigest()


def _entry(seq, epoch, kind="loop", has_reply=True, error=False, self_edits=0, stream=None):
    if stream is None:
        stream = "scout" if kind == "stream" else "core"
    return EntryMeta(
        seq=seq,
        key=_key(seq),
        epoch=epoch,
        stream=stream,
        kind=kind,
        has_reply=has_reply,
        error=error,
        self_edits=self_edits,
    )


def _tomb(label, epoch, ending_kind="declared"):
    return Tomb(
        label=label,
        epoch=epoch,
        sha=hashlib.sha256(label.encode()).hexdigest(),
        ending_kind=ending_kind,
    )


def test_entries_place_by_tombstone_time():
    entries = [
        _entry(1, BASE + 10),
        _entry(2, BASE + 20, kind="subcall"),
        _entry(3, BASE + 30, self_edits=2),
        _entry(4, BASE + 110, error=True, has_reply=False),
        _entry(5, BASE + 120),
        _entry(6, BASE + 130, kind="stream"),
        _entry(7, BASE + 210),
        _entry(8, BASE + 220, kind="stream"),
    ]
    tombs = [
        _tomb("incarnation-b.txt", BASE + 200, "harness"),
        _tomb("incarnation-a.txt", BASE + 50),
    ]

    placement = place(entries, tombs)

    assert [life.identity for life in placement.lives] == [
        "first",
        "after:incarnation-a.txt",
        "after:incarnation-b.txt",
    ]
    assert [life.ordinal for life in placement.lives] == [1, 2, 3]
    assert [life.ix for life in placement.lives] == [0, 1, 2]
    assert [life.seqs for life in placement.lives] == [[1, 2, 3], [4, 5, 6], [7, 8]]
    first, second, last = placement.lives
    assert (first.start_label, first.end_label) == (None, "incarnation-a.txt")
    assert (second.start_label, second.end_label) == ("incarnation-a.txt", "incarnation-b.txt")
    assert (last.start_label, last.end_label) == ("incarnation-b.txt", None)
    assert (first.began, first.ended) == (BASE + 10, BASE + 50)
    assert (second.began, second.ended) == (BASE + 50, BASE + 200)
    assert (last.began, last.ended) == (BASE + 200, None)
    assert [life.ending_kind for life in placement.lives] == ["declared", "harness", None]
    assert (first.first_epoch, first.last_epoch) == (BASE + 10, BASE + 30)
    assert (first.turns, first.subcalls, first.stream_requests) == (2, 1, 0)
    assert (second.turns, second.subcalls, second.stream_requests) == (1, 0, 1)
    assert (last.turns, last.stream_requests) == (1, 1)
    assert (first.self_edits, first.errors, second.errors) == (2, 0, 1)
    assert not any(life.inexact for life in placement.lives)
    assert placement.unplaced == []
    assert placement.undatable == 0
    assert sorted(placement.slots) == [1, 2, 3, 4, 5, 6, 7, 8]
    assert placement.slots[2].life_ix == 0 and placement.slots[2].turn is None
    assert (placement.slots[3].life_ix, placement.slots[3].turn) == (0, 2)
    assert (placement.slots[5].life_ix, placement.slots[5].turn) == (1, 1)
    assert (placement.slots[7].life_ix, placement.slots[7].turn) == (2, 1)


def test_entry_at_tombstone_time_belongs_to_the_next_life():
    tombs = [_tomb("incarnation-a.txt", BASE + 50), _tomb("incarnation-b.txt", BASE + 90)]
    epochs = [BASE + 49.999, BASE + 50, BASE + 50.001, BASE + 90, BASE + 95]
    entries = [_entry(seq, epoch) for seq, epoch in enumerate(epochs, start=1)]

    placement = place(entries, tombs)

    assert [placement.slots[seq].life_ix for seq in range(1, 6)] == [0, 1, 1, 2, 2]
    deaths = sorted(t.epoch for t in tombs)
    for seq, epoch in enumerate(epochs, start=1):
        assert placement.slots[seq].life_ix == classify_life(epoch, deaths, len(tombs) + 1) - 1


def test_empty_life_between_tombstones():
    entries = [_entry(1, BASE + 10), _entry(2, BASE + 310)]
    tombs = [
        _tomb("incarnation-a.txt", BASE + 100),
        _tomb("incarnation-b.txt", BASE + 200, "unknown"),
    ]

    placement = place(entries, tombs)

    assert len(placement.lives) == 3
    empty = placement.lives[1]
    assert empty.identity == "after:incarnation-a.txt"
    assert empty.ordinal == 2
    assert empty.seqs == []
    assert empty.ending_kind == "unknown"
    assert (empty.began, empty.ended) == (BASE + 100, BASE + 200)
    assert (empty.first_epoch, empty.last_epoch) == (None, None)
    assert (empty.turns, empty.subcalls, empty.stream_requests) == (0, 0, 0)
    assert (empty.errors, empty.self_edits) == (0, 0)
    assert isinstance(empty.digest, str) and len(empty.digest) == 64
    assert placement.lives[2].seqs == [2]


def test_tombstones_at_one_time_leave_an_empty_life_between_them():
    tombs = [_tomb("incarnation-b.txt", BASE + 100), _tomb("incarnation-a.txt", BASE + 100)]

    placement = place([_entry(1, BASE + 10)], tombs)

    assert [life.end_label for life in placement.lives] == [
        "incarnation-a.txt",
        "incarnation-b.txt",
        None,
    ]
    assert placement.lives[1].seqs == []


def test_no_tombstones_and_no_entries_give_one_open_life():
    placement = place([], [])

    assert len(placement.lives) == 1
    life = placement.lives[0]
    assert (life.identity, life.ordinal, life.ix) == ("first", 1, 0)
    assert (life.start_label, life.end_label, life.ended, life.ending_kind) == (
        None,
        None,
        None,
        None,
    )
    assert life.began is None
    assert life.seqs == []
    assert placement.slots == {}


def test_refused_attempt_joins_next_replied_attempt():
    entries = [
        _entry(1, BASE + 10, has_reply=False, error=True),
        _entry(2, BASE + 20),
        _entry(3, BASE + 30),
    ]

    placement = place(entries, [])

    refused, replied, nxt = (placement.slots[s] for s in (1, 2, 3))
    assert (refused.turn, refused.attempt, refused.attempts, refused.final) == (1, 1, 2, False)
    assert (replied.turn, replied.attempt, replied.attempts, replied.final) == (1, 2, 2, True)
    assert (nxt.turn, nxt.attempt, nxt.attempts, nxt.final) == (2, 1, 1, True)
    life = placement.lives[0]
    assert life.turns == 2
    assert life.errors == 1


def test_unclosed_run_at_life_end_is_one_turn():
    entries = [
        _entry(1, BASE + 10),
        _entry(2, BASE + 20, has_reply=False),
        _entry(3, BASE + 30, has_reply=False),
        _entry(4, BASE + 110, has_reply=False),
    ]

    placement = place(entries, [_tomb("incarnation-a.txt", BASE + 50)])

    second, third = placement.slots[2], placement.slots[3]
    assert (second.turn, second.attempt, second.attempts, second.final) == (2, 1, 2, False)
    assert (third.turn, third.attempt, third.attempts, third.final) == (2, 2, 2, True)
    assert placement.lives[0].turns == 2
    after = placement.slots[4]
    assert (after.life_ix, after.turn, after.attempt, after.attempts, after.final) == (
        1,
        1,
        1,
        1,
        True,
    )


def test_subcall_between_attempts_does_not_break_turn():
    entries = [
        _entry(1, BASE + 10, has_reply=False),
        _entry(2, BASE + 15, kind="subcall"),
        _entry(3, BASE + 16, kind="stream"),
        _entry(4, BASE + 17, kind="unreadable", has_reply=False),
        _entry(5, BASE + 20),
    ]

    placement = place(entries, [])

    assert (placement.slots[1].turn, placement.slots[1].attempts) == (1, 2)
    assert (placement.slots[5].turn, placement.slots[5].attempt) == (1, 2)
    assert placement.slots[5].final
    for seq in (2, 3, 4):
        slot = placement.slots[seq]
        assert (slot.life_ix, slot.turn, slot.attempt, slot.attempts, slot.final) == (
            0,
            None,
            None,
            None,
            False,
        )
    life = placement.lives[0]
    assert (life.turns, life.subcalls, life.stream_requests) == (1, 1, 1)


def test_untimed_entry_is_unplaced():
    entries = [
        _entry(1, BASE + 10),
        _entry(2, None, kind="unreadable", has_reply=False),
        _entry(3, None),
        _entry(4, BASE + 20),
    ]

    placement = place(entries, [_tomb("incarnation-a.txt", BASE + 50)])

    assert placement.unplaced == [2, 3]
    for seq in (2, 3):
        slot = placement.slots[seq]
        assert (slot.life_ix, slot.turn, slot.attempt, slot.attempts, slot.final) == (
            None,
            None,
            None,
            None,
            False,
        )
    assert placement.lives[0].seqs == [1, 4]
    assert placement.lives[0].turns == 2
    assert placement.lives[1].seqs == []
    assert [life.inexact for life in placement.lives] == [True, False]


def _inexact(epochs, tomb_epochs):
    entries = [_entry(seq, epoch) for seq, epoch in enumerate(epochs, start=1)]
    tombs = [_tomb(f"incarnation-{n}.txt", epoch) for n, epoch in enumerate(tomb_epochs)]
    return [life.inexact for life in place(entries, tombs).lives]


def test_untimed_entry_marks_neighbouring_lives_inexact():
    ends = [BASE + 100, BASE + 200, BASE + 300]

    straddling = [BASE + 10, None, BASE + 110, BASE + 210, BASE + 310]
    assert _inexact(straddling, ends) == [True, True, False, False]

    at_start = [None, BASE + 110, BASE + 310]
    assert _inexact(at_start, ends) == [False, True, False, False]

    at_end = [BASE + 10, BASE + 210, None, None]
    assert _inexact(at_end, ends) == [False, False, True, False]

    skipping_an_empty_life = [BASE + 10, None, BASE + 210]
    assert _inexact(skipping_an_empty_life, ends) == [True, False, True, False]

    assert _inexact([None, None], ends) == [False, False, False, False]
    assert _inexact([BASE + 10, BASE + 110], ends) == [False, False, False, False]


def test_undatable_tombstone_marks_lives_inexact():
    entries = [_entry(1, BASE + 10), _entry(2, BASE + 110)]
    tombs = [_tomb("incarnation-a.txt", BASE + 50), _tomb("incarnation-x.txt", None)]

    placement = place(entries, tombs)

    assert placement.undatable == 1
    assert [life.identity for life in placement.lives] == ["first", "after:incarnation-a.txt"]
    assert all(life.inexact for life in placement.lives)
    assert placement.lives[1].seqs == [2]
    assert not any(life.inexact for life in place(entries, tombs[:1]).lives)


def test_identity_is_stable_when_open_life_ends():
    entries = [_entry(1, BASE + 10), _entry(2, BASE + 110), _entry(3, BASE + 120)]
    tombs = [_tomb("incarnation-a.txt", BASE + 50)]

    before = place(entries, tombs)
    after = place(entries, tombs + [_tomb("incarnation-b.txt", BASE + 200, "harness")])

    open_life = before.lives[1]
    ended = after.lives[1]
    assert open_life.identity == ended.identity == "after:incarnation-a.txt"
    assert open_life.seqs == ended.seqs == [2, 3]
    assert (open_life.end_label, open_life.ended, open_life.ending_kind) == (None, None, None)
    assert (ended.end_label, ended.ended, ended.ending_kind) == (
        "incarnation-b.txt",
        BASE + 200,
        "harness",
    )
    assert open_life.digest != ended.digest
    assert after.lives[2].identity == "after:incarnation-b.txt"
    assert after.lives[2].seqs == []
    assert before.lives[0].digest == after.lives[0].digest


def test_digest_changes_when_boundary_moves():
    entries = [_entry(1, BASE + 10), _entry(2, BASE + 40), _entry(3, BASE + 110)]
    early = place(entries, [_tomb("incarnation-a.txt", BASE + 30)])
    late = place(entries, [_tomb("incarnation-a.txt", BASE + 50)])

    assert early.lives[0].identity == late.lives[0].identity == "first"
    assert early.lives[0].seqs == [1]
    assert late.lives[0].seqs == [1, 2]
    assert early.lives[0].digest != late.lives[0].digest
    assert early.lives[1].digest != late.lives[1].digest

    relabelled = place(entries, [_tomb("incarnation-z.txt", BASE + 50)])
    assert relabelled.lives[0].seqs == late.lives[0].seqs
    assert relabelled.lives[0].digest != late.lives[0].digest


def test_digest_is_the_documented_hash():
    entries = [_entry(2, BASE + 40), _entry(1, BASE + 10), _entry(3, BASE + 110)]
    tombs = [_tomb("incarnation-a.txt", BASE + 50)]

    placement = place(entries, tombs)

    a_sha = tombs[0].sha
    first_keys = sorted([_key(1), _key(2)])
    expected_first = json.dumps([first_keys, None, None, "incarnation-a.txt", a_sha])
    expected_open = json.dumps([[_key(3)], "incarnation-a.txt", a_sha, None, None])
    assert placement.lives[0].digest == hashlib.sha256(expected_first.encode()).hexdigest()
    assert placement.lives[1].digest == hashlib.sha256(expected_open.encode()).hexdigest()
    assert placement.lives[0].seqs == [1, 2]
