"""What every history view shares: parameters, the reading revision, life rows, actions
and the first observation of an entry.

A view reads one revision. The indexer commits entries, calls and search rows in small
units, so rows above the revision's highest sequence number can exist while a request
runs; every query here is bounded by that number, and a result first observed above it
reads as not yet paired. A view never writes, never calls a model and never enqueues a
summary job: it reads the store, and an entry's exact line through the indexer.

The index keeps lives and placement for its newest revisions only. An older revision is
still read while a kept revision shares its tombstone manifest: entries only append under
one manifest, so the kept placement holds the older one's entries with the same lives and
turn numbers, and only what the newer entries continued is counted again, bounded by the
older revision's entry bound (see Snapshot).
"""

import json
import math
import re

from aurora_history.observe import SHOWN_DIFFERENTLY, observe_whole
from aurora_history.placement import EntryMeta, LifeInfo, life_digest, refill, straddled
from aurora_history.records import (
    ELLIPSIS,
    FIELD_PAGE_CHARS,
    arg_summary,
    first_line,
    parse_line,
    split_key,
)
from aurora_history.sources import SourceUnavailable
from aurora_history.worker import summary_view

ROW_CAP = 200
LIFE_PAGE = 50
STREAM_PAGE = 100
RESULT_LINE_CHARS = 120
ERROR_CHARS = 300
WORKER_ENABLED = "worker_enabled"
UNREADABLE = "Unreadable entry"
_WHOLE = re.compile(r"[0-9]{1,12}")


class NotFound(Exception):
    """Nothing at this revision answers the request; error is the code sent back."""

    def __init__(self, error: str):
        super().__init__(error)
        self.error = error


class RevisionUnavailable(Exception):
    """The named revision's lives and placement are no longer stored."""

    def __init__(self, newest: int | None):
        super().__init__(f"revision unavailable; newest is {newest}")
        self.newest = newest


class BadRequest(Exception):
    """A parameter that is missing or malformed; the message names the parameter only."""


class SourceFailed(Exception):
    """The exact line sits in a source that cannot be read now; asking again may work."""


# Parameters.


def int_param(params: dict, name: str, default=None, minimum: int = 0, required=False):
    raw = params.get(name)
    if raw is None or raw == "":
        if required:
            raise BadRequest(f"{name} is required")
        return default
    if not isinstance(raw, str) or not _WHOLE.fullmatch(raw):
        raise BadRequest(f"{name} must be a whole number")
    value = int(raw)
    if value < minimum:
        raise BadRequest(f"{name} must be {minimum} or more")
    return value


def limit_param(params: dict, default: int) -> int:
    """The row limit a request names, capped at the server's per-request row cap."""
    return min(int_param(params, "limit", default, minimum=1), ROW_CAP)


def key_param(params: dict, name: str = "key") -> str:
    key = params.get(name)
    try:
        split_key(key)
    except ValueError:
        raise BadRequest(f"{name} must be an entry key") from None
    return key


def text_param(params: dict, name: str, required: bool = False) -> str | None:
    value = params.get(name)
    if value is None or value == "":
        if required:
            raise BadRequest(f"{name} is required")
        return None
    return value


def flag(params: dict, name: str) -> bool:
    return params.get(name) not in (None, "", "0")


def worker_enabled(params: dict) -> bool:
    """Set by the server, never by a query: a query only ever supplies strings."""
    return params.get(WORKER_ENABLED) is True


def clip(text: str | None, cap: int) -> str | None:
    if text is None or len(text) <= cap:
        return text
    return text[: cap - 1] + ELLIPSIS


def pages(chars: int) -> int:
    return max(1, math.ceil(chars / FIELD_PAGE_CHARS))


def field(text: str | None) -> dict | None:
    """A long field as the stream starts it: its first page and how much there is."""
    if text is None:
        return None
    return {"text": text[:FIELD_PAGE_CHARS], "chars": len(text), "pages": pages(len(text))}


def cursor_text(cursor: tuple[int, int, int]) -> str:
    return ".".join(str(part) for part in cursor)


def parse_cursor(params: dict, name: str) -> tuple[int, int, int] | None:
    raw = params.get(name)
    if raw is None or raw == "":
        return None
    parts = raw.split(".") if isinstance(raw, str) else []
    if len(parts) != 3 or not all(_WHOLE.fullmatch(part) for part in parts):
        raise BadRequest(f"{name} must be a stream cursor")
    life_ix, phase, seq = (int(part) for part in parts)
    if phase > 2:
        raise BadRequest(f"{name} must be a stream cursor")
    return life_ix, phase, seq


# The reading revision.


LIFE_ENTRIES = (
    "SELECT e.seq, e.key, e.epoch, e.stream, e.kind, e.has_reply, e.error IS NOT NULL AS error,"
    " COALESCE((SELECT SUM(c.self_edit) FROM calls c WHERE c.seq = e.seq), 0) AS self_edits,"
    " p.turn AS p_turn, p.attempt AS p_attempt, p.attempts AS p_attempts, p.final AS p_final"
    " FROM placement p JOIN entries e ON e.seq = p.seq"
    " WHERE p.rev = ? AND p.life_ix = ? AND p.seq <= ? ORDER BY p.seq"
)
SLOT_FIELDS = ("turn", "attempt", "attempts", "final")


class Snapshot:
    """One revision as a reader sees it: its entry bound, its lives and its tombstones.

    ``rev`` is the revision the reader holds, and the one every response names.
    ``place_rev`` is the revision whose stored placement is read: the same one while it
    is kept, else the newest kept revision with the same tombstone manifest. Read
    through a newer placement, every query stays bounded by ``max_seq``; the turns and
    lives that newer entries continued are counted again from the entries within the
    bound (``_bound``), and ``slot`` and ``final_seq`` give their placement as it stood.
    """

    def __init__(self, conn, rev: int | None, max_seq: int, lives: list, place_rev=None):
        self.conn = conn
        self.rev = rev
        self.place_rev = rev if place_rev is None else place_rev
        self.max_seq = max_seq
        self.lives = lives
        self._by_identity = {life["identity"]: life for life in lives}
        self._first_loop: dict[int, int | None] = {}
        self._tombstones: dict | None = None
        self._unplaced: int | None = None
        self._rows: dict[int, dict] = {}
        self._slots: dict[int, dict] = {}
        self._finals: dict[tuple[int, int], int] = {}

    @classmethod
    def load(cls, ctx, conn, params: dict) -> "Snapshot":
        """The revision a request names, else the newest.

        A named revision whose own lives and placement are no longer kept is read from
        the newest kept revision sharing its tombstone manifest. When none does, its
        boundaries cannot be restored and it is refused with the newest.
        """
        latest = ctx.store.latest_revision(conn)
        rev = int_param(params, "rev", minimum=1)
        if rev is None:
            rev = latest
        if rev is None:
            return cls(conn, None, 0, [])
        row = conn.execute(
            "SELECT max_seq, tombstones FROM revisions WHERE id = ?", (rev,)
        ).fetchone()
        if row is None:
            raise RevisionUnavailable(latest)
        kept = ctx.store.revisions_kept(conn)
        place_rev = rev
        if rev not in kept:
            sharing = [k for k in kept if k > rev]
            marks = ", ".join("?" * len(sharing))
            place_rev = conn.execute(
                f"SELECT MAX(id) FROM revisions WHERE id IN ({marks}) AND tombstones = ?",
                (*sharing, row["tombstones"]),
            ).fetchone()[0]
            if place_rev is None:
                raise RevisionUnavailable(latest)
        lives = conn.execute(
            "SELECT * FROM lives WHERE rev = ? ORDER BY ix", (place_rev,)
        ).fetchall()
        snap = cls(conn, rev, row["max_seq"], lives, place_rev)
        if place_rev != rev:
            snap._bound()
        return snap

    def _bound(self) -> None:
        """Count again what the newer placement's later entries changed, within max_seq.

        Under one tombstone manifest an entry keeps its life and turn number as entries
        are added, so only the lives holding entries above the bound differ: their
        counts, epochs and digest, and the attempts and final attempt of a turn the
        later entries continued. An untimed entry above the bound can also mark a life
        inexact, so the inexact marks are worked out again whenever any entry is untimed.
        """
        conn, rev, bound = self.conn, self.place_rev, self.max_seq
        touched = [
            row[0]
            for row in conn.execute(
                "SELECT DISTINCT life_ix FROM placement"
                " WHERE rev = ? AND seq > ? AND life_ix IS NOT NULL",
                (rev, bound),
            )
        ]
        untimed = conn.execute(
            "SELECT 1 FROM placement WHERE rev = ? AND life_ix IS NULL LIMIT 1", (rev,)
        ).fetchone()
        if not touched and untimed is None:
            return
        lives = [dict(life) | {"rev": self.rev} for life in self.lives]
        tombs = self.tombstones()
        for ix in touched:
            self._recount(lives[ix], tombs)
        if untimed is not None:
            order = conn.execute(
                "SELECT life_ix FROM placement WHERE rev = ? AND seq <= ? ORDER BY seq",
                (rev, bound),
            )
            marked = straddled(row[0] for row in order)
            undatable = any(epoch is None for epoch, _, present in tombs.values() if present)
            for life in lives:
                life["inexact"] = int(undatable or life["ix"] in marked)
        self.lives = lives
        self._by_identity = {life["identity"]: life for life in lives}

    def _recount(self, life: dict, tombs: dict) -> None:
        """One life's counts from its entries within the bound, and the placement of any
        of them that differs from the newer revision's."""
        rows = self.conn.execute(LIFE_ENTRIES, (self.place_rev, life["ix"], self.max_seq))
        members, stored = [], {}
        for row in rows:
            flags = {"has_reply": bool(row["has_reply"]), "error": bool(row["error"])}
            fields = {name: row[name] for name in ("seq", "key", "epoch", "stream", "kind")}
            members.append(EntryMeta(**fields, self_edits=row["self_edits"], **flags))
            stored[row["seq"]] = tuple(row[f"p_{name}"] for name in SLOT_FIELDS)
        info = LifeInfo(
            ix=life["ix"],
            identity=life["identity"],
            ordinal=life["ordinal"],
            start_label=life["start_label"],
            end_label=life["end_label"],
            began=None,
            ended=life["ended"],
            ending_kind=life["ending_kind"],
            inexact=bool(life["inexact"]),
        )
        for seq, slot in refill(info, members).items():
            placed = (slot.turn, slot.attempt, slot.attempts, int(slot.final))
            if placed != stored[seq]:
                self._slots[seq] = dict(zip(SLOT_FIELDS, placed))
                if slot.final:
                    self._finals[(life["ix"], slot.turn)] = seq

        def sha(label):
            return None if label is None else (tombs.get(label, (None, None, False))[1] or "")

        start = life["start_label"]
        life.update(
            first_seq=info.seqs[0] if info.seqs else None,
            last_seq=info.seqs[-1] if info.seqs else None,
            first_epoch=info.first_epoch,
            last_epoch=info.last_epoch,
            began=life["began"] if start is not None else info.first_epoch,
            turns=info.turns,
            subcalls=info.subcalls,
            stream_requests=info.stream_requests,
            errors=info.errors,
            self_edits=info.self_edits,
            digest=life_digest(
                [entry.key for entry in members],
                start,
                sha(start),
                life["end_label"],
                sha(life["end_label"]),
            ),
        )

    @property
    def unplaced_ix(self) -> int:
        """The section index the unplaced entries take in cursors, after the last life."""
        return len(self.lives)

    def life(self, ix: int | None):
        return self.lives[ix] if ix is not None and 0 <= ix < len(self.lives) else None

    def life_by_identity(self, identity: str | None):
        return self._by_identity.get(identity)

    def slot(self, row):
        """A placement row with this revision's turn, attempt, attempts and final."""
        fixed = self._slots.get(row["seq"]) if self._slots and row is not None else None
        return row if fixed is None else dict(row) | fixed

    def final_seq(self, life_ix: int, turn: int) -> int | None:
        """The seq of a turn's final attempt at this revision, or None beyond the bound."""
        if (life_ix, turn) in self._finals:
            return self._finals[(life_ix, turn)]
        row = self.conn.execute(
            "SELECT seq FROM placement"
            " WHERE rev = ? AND life_ix = ? AND turn = ? AND final = 1 AND seq <= ?",
            (self.place_rev, life_ix, turn, self.max_seq),
        ).fetchone()
        return None if row is None else row[0]

    def place(self, seq: int):
        """An entry's placement at this revision, with its kind; None above the bound."""
        if seq is None or seq > self.max_seq or self.rev is None:
            return None
        return self.slot(
            self.conn.execute(
                "SELECT p.seq, p.life_ix, p.turn, p.attempt, p.attempts, p.final, e.kind"
                " FROM placement p JOIN entries e ON e.seq = p.seq"
                " WHERE p.rev = ? AND p.seq = ?",
                (self.place_rev, seq),
            ).fetchone()
        )

    def entry(self, key: str):
        """The entry a key names, if this revision holds it."""
        row = self.conn.execute(
            "SELECT * FROM entries WHERE key = ? AND seq <= ?", (key, self.max_seq)
        ).fetchone()
        if row is None or self.place(row["seq"]) is None:
            raise NotFound("entry_not_found")
        return row

    def first_loop_seq(self, life_ix: int) -> int | None:
        """The life's first loop entry, which has no earlier window in its life to compare."""
        if life_ix not in self._first_loop:
            self._first_loop[life_ix] = self.conn.execute(
                "SELECT MIN(p.seq) FROM placement p JOIN entries e ON e.seq = p.seq"
                " WHERE p.rev = ? AND p.life_ix = ? AND p.seq <= ? AND e.kind = 'loop'",
                (self.place_rev, life_ix, self.max_seq),
            ).fetchone()[0]
        return self._first_loop[life_ix]

    def tombstones(self) -> dict[str, tuple]:
        """label -> (epoch, sha256, present), from the revision's own tombstone manifest."""
        if self._tombstones is None:
            self._tombstones = {}
            if self.rev is not None:
                row = self.conn.execute(
                    "SELECT m.body FROM revisions r JOIN manifests m ON m.hash = r.tombstones"
                    " WHERE r.id = ?",
                    (self.rev,),
                ).fetchone()
                for label, epoch, sha, present in json.loads(row[0]) if row else []:
                    self._tombstones[label] = (epoch, sha, bool(present))
        return self._tombstones

    def unplaced_count(self) -> int:
        if self._unplaced is None:
            self._unplaced = 0
            if self.rev is not None:
                self._unplaced = self.conn.execute(
                    "SELECT COUNT(*) FROM placement WHERE rev = ? AND life_ix IS NULL AND seq <= ?",
                    (self.place_rev, self.max_seq),
                ).fetchone()[0]
        return self._unplaced

    def life_row(self, ix: int, enabled: bool) -> tuple[dict, dict]:
        """A life's LifeRow and its SummaryView, read once per request."""
        if ix not in self._rows:
            life = self.lives[ix]
            view = summary_view(self.conn, self.rev, life, enabled)
            self._rows[ix] = (life_row(life, view), view)
        return self._rows[ix]


def accomplishment(view: dict) -> str | None:
    """The accomplishment line: the first sentence of the summary's last paragraph."""
    version = view.get("version")
    if view.get("status") != "available" or not version or not version["paragraphs"]:
        return None
    last = version["paragraphs"][-1]
    return last[0]["text"] if last else None


def life_row(life, view: dict) -> dict:
    return {
        "identity": life["identity"],
        "ix": life["ix"],
        "ordinal": life["ordinal"],
        "ending_label": life["end_label"],
        "ending_kind": life["ending_kind"],
        "began_epoch": life["began"],
        "ended_epoch": life["ended"],
        "first_epoch": life["first_epoch"],
        "last_epoch": life["last_epoch"],
        "turns": life["turns"],
        "subcalls": life["subcalls"],
        "stream_requests": life["stream_requests"],
        "errors": life["errors"],
        "self_edits": life["self_edits"],
        "empty": life["first_seq"] is None,
        "open": life["end_label"] is None,
        "inexact": bool(life["inexact"]),
        "accomplishment": accomplishment(view),
        "summary_status": view["status"],
    }


# Entries.


def shown_kind(row) -> str:
    """How a placed entry is named: a turn, an earlier attempt at one, or its recorded kind."""
    if row["kind"] == "loop" and row["attempts"] is not None:
        return "turn" if row["final"] else "attempt"
    return row["kind"]


def outcome(row) -> str:
    """What came back for an entry, in the page's fixed vocabulary."""
    if row["kind"] == "unreadable":
        return UNREADABLE
    if row["has_reply"]:
        return "Reply recorded"
    if row["status"] is not None:
        return f"HTTP {row['status']}"
    return "Request error" if row["error"] is not None else "No reply recorded"


def raw_line(ctx, conn, seq: int) -> bytes:
    """An entry's exact line; never another line in its place."""
    if ctx.indexer is None:
        raise SourceFailed()
    try:
        return ctx.indexer.raw_line(conn, seq)
    except LookupError:
        raise NotFound("record_unavailable") from None
    except (SourceUnavailable, OSError):
        raise SourceFailed() from None


def message_at(stored_input: str | None, pos: int | None) -> dict | None:
    """The stored first-observed message at a request position, if the entry stored it."""
    if stored_input is None or pos is None:
        return None
    for message in json.loads(stored_input):
        if message.get("pos") == pos:
            return message
    return None


def _no_counts(sent) -> dict:
    keys = ("prev_sent", "new", "ambiguous", "shown_differently", "not_sent_again")
    return {"sent": sent, **dict.fromkeys(keys), "identical": False}


def observation(ctx, conn, snap: Snapshot, row, place) -> dict | None:
    """An entry's input: its counts, the messages it first observed, and whether it opens
    its life.

    The index observes every loop entry against the previous loop entry of the host, so
    the first loop entry of a later life has its re-seeded prompts stored as carried over.
    Within its life it has nothing before it, so its whole window is read again from its
    line. Sub-calls and stream requests have no conversation to continue: their whole
    request is their input. When the line cannot be read, the counts the index could not
    give are null rather than borrowed from the host-wide comparison.
    """
    if row["kind"] == "unreadable":
        return None
    stored = json.loads(row["input"]) if row["input"] else []
    counts = json.loads(row["input_counts"]) if row["input_counts"] else None
    first = (
        row["kind"] == "loop"
        and place is not None
        and place["life_ix"] is not None
        and snap.first_loop_seq(place["life_ix"]) == row["seq"]
    )
    if counts is not None and (not first or counts.get("prev_sent") is None):
        return {"counts": counts, "messages": stored, "first": first}
    try:
        whole = observe_whole(parse_line(raw_line(ctx, conn, row["seq"])))
    except (NotFound, SourceFailed):
        return {"counts": _no_counts(row["msg_count"]), "messages": stored, "first": first}
    return {"counts": whole.to_counts(), "messages": whole.stored(), "first": first}


def identical_to_attempt(snap: Snapshot, row, place, obs: dict | None) -> int | None:
    """The refused attempt of the same turn this request repeated unchanged, if any."""
    if obs is None or obs["first"] or not obs["counts"].get("identical"):
        return None
    if place is None or place["life_ix"] is None:
        return None
    prev = snap.conn.execute(
        "SELECT seq FROM entries WHERE kind = 'loop' AND msg_count > 0 AND seq < ?"
        " ORDER BY seq DESC LIMIT 1",
        (row["seq"],),
    ).fetchone()
    before = snap.place(prev["seq"]) if prev is not None else None
    if before is None or before["final"]:
        return None
    same = (before["life_ix"], before["turn"]) == (place["life_ix"], place["turn"])
    return before["attempt"] if same else None


def first_text(snap: Snapshot, row, place, message: dict) -> str | None:
    """A shown-differently message's first-observed form, from the entry that first
    observed it in this life when it can be found, else the previous request's form."""
    if message.get("status") != SHOWN_DIFFERENTLY:
        return message.get("first_text")
    call_id = message.get("tool_call_id")
    if call_id and place is not None and place["life_ix"] is not None:
        needle = '"tool_call_id": ' + json.dumps(call_id)
        earlier = snap.conn.execute(
            "SELECT e.input FROM placement p JOIN entries e ON e.seq = p.seq"
            " WHERE p.rev = ? AND p.life_ix = ? AND p.seq < ? AND e.input IS NOT NULL"
            " AND instr(e.input, ?) > 0 ORDER BY p.seq DESC",
            (snap.place_rev, place["life_ix"], row["seq"], needle),
        )
        for candidate in earlier:
            for seen in json.loads(candidate["input"]):
                if seen.get("tool_call_id") == call_id and seen.get("status") == "new":
                    return seen.get("text")
    return message.get("first_text")


# Actions.


def _answered_within(snap: Snapshot, call) -> bool:
    """Whether a result naming the call's id was first observed by the revision's bound.

    The index marks a call ambiguous when such a result arrives with more than one
    unanswered call to match, and the call then never pairs; the result itself is
    stored as a new tool message of the entry that observed it. So an ambiguous call
    was already ambiguous at this revision exactly when one such entry lies within it.
    """
    call_id = call["call_id"]
    if not call_id:
        return False
    rows = snap.conn.execute(
        "SELECT input FROM entries WHERE seq > ? AND seq <= ? AND input IS NOT NULL"
        " AND instr(input, ?) > 0 ORDER BY seq",
        (call["seq"], snap.max_seq, '"tool_call_id": ' + json.dumps(call_id)),
    )
    return any(
        message.get("status") == "new"
        and message.get("role") == "tool"
        and message.get("tool_call_id") == call_id
        for row in rows
        for message in json.loads(row["input"])
    )


def call_result(snap: Snapshot, call, life_ix: int | None) -> tuple[dict, str | None]:
    """A call's result as this revision shows it, and the first-observed result text.

    A pair recorded by the index is shown only when its result is within the revision
    and in the call's own life; one that crosses a life boundary is unmatched. A call
    the index has since marked ambiguous is ambiguous only from the revision holding
    the result that made it so.
    """
    result = {"state": "none", "turn": None, "life_ordinal": None, "key": None, "line": None}
    state = call["result_state"]
    if state == "ambiguous":
        if _answered_within(snap, call):
            return result | {"state": "ambiguous"}, None
        return result, None
    result_seq = call["result_seq"]
    if state != "paired" or result_seq is None or result_seq > snap.max_seq:
        return result, None
    where = snap.place(result_seq)
    if where is None or where["life_ix"] is None or life_ix is None or where["life_ix"] != life_ix:
        return result | {"state": "unmatched"}, None
    entry = snap.conn.execute(
        "SELECT key, input FROM entries WHERE seq = ?", (result_seq,)
    ).fetchone()
    message = message_at(entry["input"], call["result_msg"])
    text = message.get("text") if message else None
    return {
        "state": "paired",
        "turn": where["turn"],
        "life_ordinal": snap.lives[where["life_ix"]]["ordinal"],
        "key": entry["key"],
        "line": None if text is None else first_line(text, RESULT_LINE_CHARS),
    }, text


def edit_size(call) -> dict | None:
    if call["edit_kind"] is None:
        return None
    return {"kind": call["edit_kind"], "added": call["added"], "removed": call["removed"]}


def actions(snap: Snapshot, seq: int, key: str, life_ix: int | None) -> list[dict]:
    """An entry's tool calls in recorded order, each with its result at this revision."""
    calls = snap.conn.execute("SELECT * FROM calls WHERE seq = ? ORDER BY pos", (seq,))
    return [
        {
            "pos": call["pos"],
            "id": f"{key}:call:{call['pos']}",
            "call_id": call["call_id"],
            "name": call["name"],
            "arg": arg_summary(call["name"], call["arguments"]),
            "self_edit": bool(call["self_edit"]),
            "edit": edit_size(call),
            "result": call_result(snap, call, life_ix)[0],
        }
        for call in calls.fetchall()
    ]
