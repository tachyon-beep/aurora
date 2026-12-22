"""One host's history index, built from its transcript segments and tombstones.

A host's history is its rotated archives in name order, then the live file. The recorder
rotates by compressing the live file into a new archive and then truncating it, so the
lines of one live *generation* (identified by the digest of its first line) later
reappear, unchanged and in order, at the start of an archive. The indexer remembers the
generation it is reading; when an archive starts with that generation's first line, the
entries already read from the live file are moved to the archive with their keys and
sequence numbers unchanged, and only the lines the live file never showed are added.
A live file whose first line names an archived generation is waiting to be truncated,
and a new generation seen before the old one's archive is listed is left unread until
that archive arrives, so no line is indexed twice and none is read out of order. An
archive that is still not listed five minutes on is taken as lost, as when the
transcript volume is replaced: the waiting generation is retired with its entries kept,
and the new one is read.

Each cycle ends by recording a revision whenever the entry bound, the segment inventory
or the tombstone manifest changed, with the lives and placement computed for it.
"""

import datetime
import gzip
import hashlib
import json
import re
import shutil
import time
import zlib
from collections.abc import Callable
from contextlib import contextmanager
from pathlib import Path

from aurora_history import sources
from aurora_history.observe import AMBIGUOUS, NEW, observe
from aurora_history.placement import EntryMeta, Tomb, place
from aurora_history.records import Call, Record, entry_key, message_text, parse_line, unreadable
from aurora_history.sources import (
    ARCHIVE_PATTERN,
    NOT_REGULAR,
    TOMBSTONE_MAX_BYTES,
    TOMBSTONE_PATTERN,
    ArchiveInfo,
    Source,
    SourceUnavailable,
    is_plain_name,
)
from aurora_history.store import Store
from stage import difftext
from stage.data import _ending_kind, names_own_source

LIVE_PREFIX = "live:"
FUTURE_SLACK_SECONDS = 86_400
PROMPT_CHARS = 2_000
KEPT_REVISIONS = 3
ERROR_DETAIL_CHARS = 300
COPY_CHUNK = 1 << 20
SELF_EDIT_TOOLS = ("write_file", "edit_file", "migrate")
LINE_EDITS = {"replace": (1, 1), "insert": (1, 0), "delete": (0, 1)}
SOURCE_NEWLINES = 2
MISSING_FOLDER_CYCLES = 2
NOT_REGULAR_CYCLES = 2
NOT_REGULAR_META = "tombstones_not_regular"
STEPS = ("tombstones", "archives", "live")
ARCHIVE_NOT_FOUND = "archive not found; entries retained"
WAIT_FOR_ARCHIVE_SECONDS = 300
CORRUPT_TEXT = "archive could not be decompressed"
CORRUPT_ARCHIVE = (gzip.BadGzipFile, EOFError, zlib.error)
# Faults that come from what a line holds, not from the disk or the database.
UNINDEXABLE = (
    ValueError,
    TypeError,
    LookupError,
    AttributeError,
    RecursionError,
    MemoryError,
    OverflowError,
)
_TOMBSTONE_STAMP = re.compile(r"^(?:incarnation|session)-(\d{8}_\d{6}_\d{6})-")


def _insert(table: str, columns: str) -> str:
    """An INSERT binding each column to the named parameter of the same name."""
    names = [name.strip() for name in columns.split(",")]
    placeholders = ", ".join(f":{name}" for name in names)
    return f"INSERT INTO {table}({', '.join(names)}) VALUES ({placeholders})"


INSERT_ENTRY = _insert(
    "entries",
    "sha, occ, key, segment, line, offset, length, timestamp, epoch, stream, kind, model,"
    " status, error, has_reply, msg_count, reasoning, output, usage, tools, prompt, input,"
    " input_counts",
)
INSERT_CALL = _insert(
    "calls",
    "seq, pos, call_id, name, arguments, self_edit, edit_kind, added, removed, prev_seq, prev_pos",
)
INSERT_LIFE = _insert(
    "lives",
    "rev, ix, identity, ordinal, start_label, end_label, began, ended, ending_kind, inexact,"
    " first_seq, last_seq, first_epoch, last_epoch, turns, subcalls, stream_requests, errors,"
    " self_edits, digest",
)
INSERT_PLACEMENT = _insert("placement", "rev, seq, life_ix, turn, attempt, attempts, final")
ENTRY_META = (
    "SELECT e.seq, e.key, e.epoch, e.stream, e.kind, e.has_reply, e.error IS NOT NULL AS error,"
    " COALESCE(SUM(c.self_edit), 0) AS self_edits"
    " FROM entries e LEFT JOIN calls c ON c.seq = e.seq GROUP BY e.seq ORDER BY e.seq"
)
PRESENT_TOMBSTONES = (
    "SELECT label, epoch, COALESCE(sha256, '') AS sha, ending_kind FROM tombstones"
    " WHERE present = 1"
)
SEGMENT_MANIFEST = (
    "SELECT name, CASE WHEN kind = 'live' THEN NULL ELSE size END AS size, sha256, present,"
    " error FROM segments ORDER BY name"
)
TOMBSTONE_MANIFEST = "SELECT label, epoch, sha256, present FROM tombstones ORDER BY label"


def live_segment(head: str) -> str:
    """The segment name of the live generation whose first line has this digest."""
    return f"{LIVE_PREFIX}{head[:16]}"


def tombstone_epoch(label: str, mtime: float | None, now: float) -> float | None:
    """The time a tombstone ends its life: its mtime, else the stamp in its name.

    An mtime more than a day ahead of the clock is not a time the note was written.
    """
    if mtime is not None and mtime <= now + FUTURE_SLACK_SECONDS:
        return mtime
    match = _TOMBSTONE_STAMP.match(label)
    if match is None:
        return None
    try:
        moment = datetime.datetime.strptime(match.group(1), "%Y%m%d_%H%M%S_%f")
    except ValueError:
        return None
    return moment.replace(tzinfo=datetime.timezone.utc).timestamp()


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _file_digest(path: Path) -> tuple[str, int]:
    digest = hashlib.sha256()
    size = 0
    with open(path, "rb") as f:
        while block := f.read(COPY_CHUNK):
            digest.update(block)
            size += len(block)
    return digest.hexdigest(), size


def _lines(f):
    """(1-based line number, byte offset, bytes without the newline) for every line."""
    offset = 0
    for number, raw in enumerate(f, start=1):
        yield number, offset, raw[:-1] if raw.endswith(b"\n") else raw
        offset += len(raw)


def _arguments(arguments: str) -> dict | None:
    try:
        value = json.loads(arguments)
    except (ValueError, TypeError, RecursionError):
        return None
    return value if isinstance(value, dict) else None


def _source_argument(args: dict) -> str | None:
    """The key of the longest string argument spanning lines, as a whole source would."""
    best = None
    for key, value in args.items():
        if isinstance(value, str) and value.count("\n") >= SOURCE_NEWLINES:
            if best is None or len(value) > len(args[best]):
                best = key
    return best


def _diff_size(old: str, new: str) -> tuple[int, int]:
    """Lines added and removed between two texts, as a unified diff counts them."""
    added = removed = 0
    diff = difftext.unified_diff(old.splitlines(), new.splitlines(), lineterm="", n=0)
    for number, line in enumerate(diff):
        if number < 2:
            continue
        if line.startswith("+"):
            added += 1
        elif line.startswith("-"):
            removed += 1
    return added, removed


@contextmanager
def _write(conn):
    """One immediate write transaction, committed on success and rolled back otherwise."""
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        yield


def _copy_state(state: dict) -> dict:
    """A cycle result a caller can keep or change without touching the indexer's own."""
    return {**state, "errors": dict(state["errors"])}


class Indexer:
    """Reads one host's source into its store, one bounded cycle at a time."""

    def __init__(
        self,
        store: Store,
        source: Source,
        cache_dir: Path,
        clock: Callable[[], float] = time.time,
        live_chunk_bytes: int = 8 * 2**20,
        live_bytes_per_cycle: int = 64 * 2**20,
    ):
        self.store = store
        self.source = source
        self.cache_dir = Path(cache_dir)
        self.clock = clock
        self.live_chunk_bytes = live_chunk_bytes
        self.live_bytes_per_cycle = live_bytes_per_cycle
        self._state: dict | None = None
        self._new = 0
        self._error: dict | None = None
        self._errors: dict[str, dict | None] = dict.fromkeys(STEPS)
        self._current: str | None = None
        self._forget()

    def _forget(self) -> None:
        """Drop what is held in memory so it is reloaded from the store."""
        self._prev_loop: Record | None = None
        self._prev_loaded = False

    def cache_path(self, name: str) -> Path:
        """Where an archive is kept decompressed, so reading one entry is a seek."""
        return self.cache_dir / f"{name}.jsonl"

    def state(self) -> dict:
        """The last cycle's result; before the first, what the store last recorded.

        Until this process has read the live file it does not claim it is complete.
        """
        if self._state is not None:
            return _copy_state(self._state)
        conn = self.store.connect()
        try:
            return {
                "new_entries": 0,
                "revision": self.store.latest_revision(conn),
                "changed": False,
                "waiting_for_archive": bool(
                    self.store.get_meta(conn, "waiting_for_archive", False)
                ),
                "live_complete": False,
                "error": None,
                "errors": dict.fromkeys(STEPS),
            }
        finally:
            conn.close()

    def cycle(self) -> dict:
        """Read what is new, then record a revision if anything a reader sees changed.

        Tombstones, archives and the live file are read as three separate steps, and a
        failure in one never stops the others: the tombstones sit in a tree the agent
        can write, so a note it makes unreadable must not halt the transcript index. A
        source that cannot be read, or any other failure while reading it, is reported
        rather than raised, as ``{"reason", "detail"}``: ``errors`` holds the first one
        of each step, keyed tombstones, archives and live, and ``error`` the first one
        of the cycle. What was committed stays indexed and is covered by this cycle's
        revision. A single note that cannot be read is a boundary, not an error (see
        _tombstones), so it fills neither.
        """
        conn = self.store.connect()
        try:
            self._new = 0
            self._error = None
            self._errors = dict.fromkeys(STEPS)
            self._step("tombstones", self._tombstones, conn)
            self._step("archives", self._archives, conn)
            waiting, complete = self._step("live", self._live, conn) or (None, False)
            if waiting is None:
                waiting = bool(self.store.get_meta(conn, "waiting_for_archive", False))
            with _write(conn):
                self.store.set_meta(conn, "waiting_for_archive", waiting)
                self.store.set_meta(conn, "live_complete", complete)
                if not waiting:
                    self.store.set_meta(conn, "waiting_since", None)
            revision, changed = self._revise(conn)
            self._state = {
                "new_entries": self._new,
                "revision": revision,
                "changed": changed,
                "waiting_for_archive": waiting,
                "live_complete": complete,
                "error": self._error,
                "errors": self._errors,
            }
            return _copy_state(self._state)
        finally:
            conn.close()

    def _step(self, name: str, step, conn):
        """Run one read step, recording its failure under its name instead of raising it."""
        self._current = name
        try:
            return step(conn)
        except SourceUnavailable as exc:
            self._forget()
            self._note(exc.reason, exc.detail)
        except Exception as exc:
            self._forget()
            self._note("index_error", f"{type(exc).__name__}: {exc}")
        finally:
            self._current = None
        return None

    def _note(self, reason: str, detail: str) -> None:
        """Keep the cycle's first error and each step's first; later ones are what the
        next cycle will meet."""
        error = {"reason": reason, "detail": detail[:ERROR_DETAIL_CHARS]}
        if self._error is None:
            self._error = error
        if self._current is not None and self._errors[self._current] is None:
            self._errors[self._current] = dict(error)

    def raw_line(self, conn, seq: int) -> bytes:
        """An entry's exact line, read from where the index says it now is.

        The bytes are checked against the entry's digest, so an offset that has gone
        stale (a rewritten or rotated live file) raises LookupError instead of
        returning another line.
        """
        row = conn.execute(
            "SELECT sha, segment, offset, length FROM entries WHERE seq = ?", (seq,)
        ).fetchone()
        if row is None:
            raise LookupError(f"no entry {seq}")
        if row["segment"].startswith(LIVE_PREFIX):
            chunk = self.source.read_live(row["offset"], row["length"] + 1)
            raw = chunk.data.split(b"\n", 1)[0]
        else:
            try:
                with open(self.cache_path(row["segment"]), "rb") as f:
                    f.seek(row["offset"])
                    raw = f.read(row["length"])
            except OSError as exc:
                raise LookupError(f"segment {row['segment']} is not cached") from exc
        if _sha(raw) != row["sha"]:
            raise LookupError(f"entry {seq} is no longer at its recorded offset")
        return raw

    # Step 1: tombstones.

    def _tombstones(self, conn) -> None:
        """Bring the stored tombstones up to the listing; a failed listing changes no row.

        A note that is listed but cannot be read still ends its life: it is stored with
        its listed time and size, no text or digest and an unknown ending, and read
        again every cycle until it reads. The notes sit in a tree the agent writes, so
        one unreadable note must not hold back the others or the boundary it marks; it
        is a boundary rather than an error, so it is not reported as one.

        A name the source reports as not_regular, such as a link planted under a
        tombstone's name, is no note at all: it marks no boundary, as if it had never
        been listed. A directory source never lists such a name, and a console source
        cannot tell until it reads it. A name with no row gets none. A name whose row is
        present is given one more cycle first, its row left as it was, since a note
        rewritten between a console's listing and its download reads the same way for a
        moment; when it is still not_regular on the next cycle its row is kept and
        marked not present, as a removed note's is, so older revisions still show it.
        The count of consecutive not_regular reads is kept in meta and cleared when the
        name reads.

        A missing folder while tombstones are known is taken as unchanged once, since
        the mirror can remove it for a moment, and as every tombstone removed when it
        is still missing on the next cycle.
        """
        listed = self.source.list_tombstones()
        known = {
            row["label"]: row
            for row in conn.execute("SELECT label, size, mtime, sha256, present FROM tombstones")
        }
        missing = self.store.get_meta(conn, "tombstones_missing", 0)
        if listed is None:
            missing += 1
            if missing < MISSING_FOLDER_CYCLES and any(r["present"] for r in known.values()):
                with _write(conn):
                    self.store.set_meta(conn, "tombstones_missing", missing)
                return
            listed = []
        else:
            missing = 0
        refused = [
            info.label for info in listed if not is_plain_name(info.label, TOMBSTONE_PATTERN)
        ]
        if refused:
            self._note("bad_response", f"refused tombstone name: {refused[0]!r}")
        listed = [info for info in listed if info.label not in refused]
        now = self.clock()
        changed = []
        skipped = set()
        counts = self.store.get_meta(conn, NOT_REGULAR_META, {})
        held = {}
        for info in listed:
            row = known.get(info.label)
            unchanged = row is not None and (row["size"], row["mtime"]) == (info.size, info.mtime)
            if unchanged and row["sha256"] is not None:
                continue
            epoch = tombstone_epoch(info.label, info.mtime, now)
            try:
                data = self.source.read_tombstone(info.label)
            except SourceUnavailable as exc:
                count = counts.get(info.label, 0) + 1
                if exc.reason != NOT_REGULAR:
                    changed.append(
                        (info.label, info.mtime, epoch, info.size, None, None, "unknown")
                    )
                elif row is not None and row["present"] and count < NOT_REGULAR_CYCLES:
                    held[info.label] = count
                else:
                    skipped.add(info.label)
                continue
            text = data[:TOMBSTONE_MAX_BYTES].decode("utf-8", errors="replace")
            changed.append(
                (info.label, info.mtime, epoch, info.size, _sha(data), text, _ending_kind(text))
            )
        labels = {info.label for info in listed} - skipped
        with _write(conn):
            self.store.set_meta(conn, "tombstones_missing", missing)
            self.store.set_meta(conn, NOT_REGULAR_META, held)
            conn.executemany(
                "INSERT OR REPLACE INTO tombstones"
                "(label, mtime, epoch, size, sha256, text, ending_kind, present)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, 1)",
                changed,
            )
            for label, row in known.items():
                if label in held:
                    continue
                present = 1 if label in labels else 0
                if row["present"] != present:
                    conn.execute(
                        "UPDATE tombstones SET present = ? WHERE label = ?", (present, label)
                    )

    # Step 2: archives.

    def _archives(self, conn) -> None:
        listed = self.source.list_archives()
        refused = [info.name for info in listed if not is_plain_name(info.name, ARCHIVE_PATTERN)]
        if refused:
            self._note("bad_response", f"refused archive name: {refused[0]!r}")
        listed = [info for info in listed if info.name not in refused]
        names = {info.name for info in listed}
        known = {
            row["name"]: row
            for row in conn.execute(
                "SELECT name, present, size, error FROM segments WHERE kind = 'archive'"
            )
        }
        with _write(conn):
            for name, row in known.items():
                present = 1 if name in names else 0
                if row["present"] != present:
                    conn.execute("UPDATE segments SET present = ? WHERE name = ?", (present, name))
        for info in listed:
            row = known.get(info.name)
            if row is not None and (row["error"] is None or row["size"] == info.size):
                continue
            newest = conn.execute(
                "SELECT MAX(name) FROM segments"
                " WHERE kind = 'archive' AND out_of_order = 0 AND error IS NULL"
            ).fetchone()[0]
            if newest is not None and info.name < newest:
                with _write(conn):
                    conn.execute(
                        "INSERT OR REPLACE INTO segments(name, kind, size, present, out_of_order)"
                        " VALUES (?, 'archive', ?, 1, 1)",
                        (info.name, info.size),
                    )
                continue
            self._ingest_archive(conn, info)

    def _fetch_archive(self, conn, info: ArchiveInfo) -> tuple[Path, str] | None:
        """Download and decompress an archive into the cache; None when it is corrupt.

        A download shorter or longer than the listing is a transfer fault and is tried
        again next cycle. An archive that arrives whole but cannot be decompressed is
        recorded with its error and fetched again only once its listed size changes.
        """
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        part = self.cache_dir / f"{info.name}.part"
        cache = self.cache_path(info.name)
        try:
            self.source.fetch_archive(info.name, part)
            digest, size = _file_digest(part)
            if size != info.size:
                raise SourceUnavailable("bad_response", f"incomplete download: {info.name}")
            try:
                with gzip.open(part, "rb") as src, open(cache, "wb") as dst:
                    shutil.copyfileobj(src, dst, COPY_CHUNK)
            except CORRUPT_ARCHIVE as exc:
                cache.unlink(missing_ok=True)
                with _write(conn):
                    conn.execute(
                        "INSERT OR REPLACE INTO segments(name, kind, size, sha256, present, error)"
                        " VALUES (?, 'archive', ?, ?, 1, ?)",
                        (info.name, size, digest, f"{CORRUPT_TEXT}: {type(exc).__name__}"),
                    )
                return None
        finally:
            part.unlink(missing_ok=True)
        return cache, digest

    def _ingest_archive(self, conn, info: ArchiveInfo) -> None:
        """Index one in-order archive, moving into it the live generation it holds.

        Archives are processed in name order and the recorder archives each generation
        before the next, so an in-order archive that starts a generation not yet seen
        and does not hold the live one can only mean that the live generation's own
        archive was lost or could not be read. The generation is then retired with its
        entries kept and marked, rather than leaving the live file waiting for an
        archive that cannot arrive in order. An archive with no lines says nothing
        about any generation, and the archive of a generation already retired that way
        arrives late: its entries move into it, as the live generation's would.
        """
        fetched = self._fetch_archive(conn, info)
        if fetched is None:
            return
        cache, digest = fetched
        with open(cache, "rb") as f:
            first = f.readline()
        head = _sha(first[:-1] if first.endswith(b"\n") else first) if first else None

        live_head = self.store.get_meta(conn, "live_head")
        archived = self.store.get_meta(conn, "archived_heads", [])
        late = head is not None and head != live_head and self._retired(conn, head)
        with _write(conn):
            conn.execute(
                "INSERT OR REPLACE INTO segments(name, kind, size, sha256, head, present, ingested)"
                " VALUES (?, 'archive', ?, ?, ?, 1, ?)",
                (info.name, info.size, digest, head, self.clock()),
            )
            generation = []
            if head is not None and (head == live_head or late):
                generation = conn.execute(
                    "SELECT seq, sha FROM entries WHERE segment = ? ORDER BY seq",
                    (live_segment(head),),
                ).fetchall()
            remapped = 0
            remapping = bool(generation)
            with open(cache, "rb") as f:
                for number, offset, raw in _lines(f):
                    if not raw.strip():
                        continue
                    if remapping and _sha(raw) == generation[remapped]["sha"]:
                        conn.execute(
                            "UPDATE entries SET segment = ?, line = ?, offset = ? WHERE seq = ?",
                            (info.name, number, offset, generation[remapped]["seq"]),
                        )
                        remapped += 1
                        remapping = remapped < len(generation)
                        continue
                    remapping = False
                    self._ingest_line(conn, raw, info.name, number, offset)
            if remapped < len(generation):
                conn.execute("UPDATE segments SET mismatch = 1 WHERE name = ?", (info.name,))
            heads = list(archived)
            if head is not None and head not in heads:
                heads.append(head)
            if head is not None and head == live_head:
                self._retire_generation(conn, live_head)
            elif late:
                self._drop_empty_segment(conn, live_segment(head))
            elif head is not None and head not in archived and live_head not in (None, *archived):
                heads.append(live_head)
                self._retire_generation(conn, live_head, ARCHIVE_NOT_FOUND)
            self.store.set_meta(conn, "archived_heads", heads)

    def _retired(self, conn, head: str) -> bool:
        """Whether a generation was retired because its archive was not found."""
        row = conn.execute(
            "SELECT 1 FROM segments WHERE name = ? AND kind = 'live' AND error = ?",
            (live_segment(head), ARCHIVE_NOT_FOUND),
        ).fetchone()
        return row is not None

    def _drop_empty_segment(self, conn, name: str) -> None:
        """Forget a live segment once none of its entries are left in it."""
        left = conn.execute("SELECT COUNT(*) FROM entries WHERE segment = ?", (name,)).fetchone()[0]
        if not left:
            conn.execute("DELETE FROM segments WHERE name = ?", (name,))

    def _retire_generation(self, conn, head: str, error: str | None = None) -> None:
        """The live generation will not be read again: read the live file afresh."""
        self.store.set_meta(conn, "live_head", None)
        self.store.set_meta(conn, "live_offset", 0)
        self.store.set_meta(conn, "live_line", 0)
        self.store.set_meta(conn, "waiting_for_archive", False)
        name = live_segment(head)
        conn.execute("UPDATE segments SET present = 0, error = ? WHERE name = ?", (error, name))
        self._drop_empty_segment(conn, name)

    # Step 3: the live file.

    def _live(self, conn) -> tuple[bool, bool]:
        """Read the live file's new complete lines; returns (waiting, complete).

        No head with at least MAX_LINE_BYTES in the file means the first line is longer
        than any line can be, since a source hashes no further; that is reported rather
        than waited on as a line still being written.

        A new generation waits for the previous one's archive. The wait starts when it
        is first seen (``waiting_since``), and once WAIT_FOR_ARCHIVE_SECONDS have passed
        with the archives listed this cycle and still none holding it, the previous
        generation is retired as an in-order archive would retire it, and the new one
        is read. A wait is never ended by a listing that failed.
        """
        live_head = self.store.get_meta(conn, "live_head")
        live_offset = self.store.get_meta(conn, "live_offset", 0)
        live_line = self.store.get_meta(conn, "live_line", 0)
        archived = self.store.get_meta(conn, "archived_heads", [])
        chunk = self.source.read_live(live_offset, self.live_chunk_bytes)
        head = chunk.head
        if head is None:
            if chunk.size >= sources.MAX_LINE_BYTES:
                raise SourceUnavailable("bad_response", "line too long")
            return False, live_offset == chunk.size
        if head in archived:
            return False, False
        if head != live_head:
            if live_head is not None and live_head not in archived:
                if not self._waited(conn):
                    return True, False
                with _write(conn):
                    self.store.set_meta(conn, "archived_heads", [*archived, live_head])
                    self._retire_generation(conn, live_head, ARCHIVE_NOT_FOUND)
            live_head, live_offset, live_line = head, 0, 0
            with _write(conn):
                self.store.set_meta(conn, "live_head", head)
                self.store.set_meta(conn, "live_offset", 0)
                self.store.set_meta(conn, "live_line", 0)
                conn.execute(
                    "INSERT OR REPLACE INTO segments(name, kind, size, head, present, ingested)"
                    " VALUES (?, 'live', 0, ?, 1, ?)",
                    (live_segment(head), head, self.clock()),
                )
            chunk = self.source.read_live(0, self.live_chunk_bytes)

        segment = live_segment(head)
        read = 0
        while chunk.head == head:
            end = chunk.data.rfind(b"\n") + 1
            if end == 0:
                break
            with _write(conn):
                offset = chunk.offset
                for raw in chunk.data[: end - 1].split(b"\n"):
                    live_line += 1
                    if raw.strip():
                        self._ingest_line(conn, raw, segment, live_line, offset)
                    offset += len(raw) + 1
                live_offset = chunk.offset + end
                self.store.set_meta(conn, "live_offset", live_offset)
                self.store.set_meta(conn, "live_line", live_line)
                conn.execute(
                    "UPDATE segments SET size = ?, ingested = ? WHERE name = ?",
                    (live_offset, self.clock(), segment),
                )
            read += end
            if live_offset >= chunk.size or read >= self.live_bytes_per_cycle:
                break
            chunk = self.source.read_live(live_offset, self.live_chunk_bytes)
        return False, chunk.head == head and live_offset == chunk.size

    def _waited(self, conn) -> bool:
        """Whether the wait for the previous generation's archive is over: started now if
        it was not, and over once it has lasted long enough with the archives listed."""
        now = self.clock()
        since = self.store.get_meta(conn, "waiting_since")
        if since is None:
            with _write(conn):
                self.store.set_meta(conn, "waiting_since", now)
            return False
        return now - since >= WAIT_FOR_ARCHIVE_SECONDS and self._errors["archives"] is None

    # Step 4: one line.

    def _previous_loop(self, conn) -> Record | None:
        """The previous loop entry in index order, reloaded from its line after a restart."""
        if not self._prev_loaded:
            row = conn.execute(
                "SELECT seq FROM entries WHERE kind = 'loop' AND msg_count > 0"
                " ORDER BY seq DESC LIMIT 1"
            ).fetchone()
            self._prev_loop = None
            if row is not None:
                try:
                    self._prev_loop = parse_line(self.raw_line(conn, row["seq"]))
                except LookupError:
                    self._prev_loop = None
            self._prev_loaded = True
        return self._prev_loop

    def _ingest_line(self, conn, raw: bytes, segment: str, line: int, offset: int) -> None:
        """Index one line. A line that cannot be indexed is kept as unreadable, so that it
        does not hold back the lines around it."""
        before = self._new, self._prev_loop, self._prev_loaded
        conn.execute("SAVEPOINT line")
        try:
            self._ingest(conn, raw, segment, line, offset)
        except UNINDEXABLE:
            conn.execute("ROLLBACK TO line")
            self._new, self._prev_loop, self._prev_loaded = before
            Indexer._ingest(self, conn, raw, segment, line, offset, unreadable(raw))
        conn.execute("RELEASE line")

    def _ingest(self, conn, raw, segment, line, offset, rec: Record | None = None) -> None:
        rec = parse_line(raw) if rec is None else rec
        occ = (
            1 + conn.execute("SELECT COUNT(*) FROM entries WHERE sha = ?", (rec.sha,)).fetchone()[0]
        )
        observation = None
        prompt = None
        # A refused request can be recorded without its messages. The next one is then
        # compared with the last request whose messages are known.
        if rec.kind == "loop" and rec.messages:
            observation = observe(self._previous_loop(conn), rec)
            self._prev_loop = rec
        elif rec.kind in ("subcall", "stream") and rec.messages:
            prompt = message_text(rec.messages[-1])[:PROMPT_CHARS]
        values = vars(rec) | {
            "occ": occ,
            "key": entry_key(rec.sha, occ),
            "segment": segment,
            "line": line,
            "offset": offset,
            "length": len(raw),
            "msg_count": None if rec.kind == "unreadable" else len(rec.messages),
            "usage": None if rec.usage is None else json.dumps(rec.usage),
            "tools": json.dumps(rec.tools),
            "prompt": prompt,
            "input": None if observation is None else json.dumps(observation.stored()),
            "input_counts": None if observation is None else json.dumps(observation.to_counts()),
        }
        seq = conn.execute(INSERT_ENTRY, values).lastrowid
        self._new += 1
        for call in rec.calls:
            edit = self._edit(conn, call, loop=rec.kind == "loop")
            conn.execute(INSERT_CALL, vars(call) | {"seq": seq} | edit)

        texts = []
        if observation is not None:
            texts.extend(
                ("input", m.text)
                for m in observation.messages
                if m.status in (NEW, AMBIGUOUS) and m.text
            )
            texts.append(("reasoning", rec.reasoning))
        elif prompt is not None:
            texts.append(("prompt", prompt))
        if rec.kind != "unreadable":
            texts.append(("output", rec.output))
        conn.executemany(
            "INSERT INTO fts(text, field, seq) VALUES (?, ?, ?)",
            [(text, field, seq) for field, text in texts if text],
        )
        if observation is not None:
            self._pair(conn, seq, observation)

    def _pair(self, conn, seq: int, observation) -> None:
        """Pair each newly arrived tool result with the one earlier unanswered call it names."""
        for message in observation.messages:
            if message.status != NEW or message.role != "tool" or not message.tool_call_id:
                continue
            candidates = conn.execute(
                "SELECT seq, pos FROM calls WHERE call_id = ? AND result_seq IS NULL AND seq < ?",
                (message.tool_call_id, seq),
            ).fetchall()
            if len(candidates) == 1:
                conn.execute(
                    "UPDATE calls SET result_seq = ?, result_msg = ?, result_state = 'paired'"
                    " WHERE seq = ? AND pos = ?",
                    (seq, message.pos, candidates[0]["seq"], candidates[0]["pos"]),
                )
            elif len(candidates) > 1:
                conn.executemany(
                    "UPDATE calls SET result_state = 'ambiguous' WHERE seq = ? AND pos = ?",
                    [(row["seq"], row["pos"]) for row in candidates],
                )

    def _edit(self, conn, call: Call, loop: bool) -> dict:
        """Whether a call edits the agent's own source, and by how many lines.

        Only the agent loop's own calls edit its source; a sub-call or stream reply
        naming write_file is a model's answer to a tool, not the agent acting. A genesis
        write_file changes one line; a write or migrate carrying a string that spans
        lines is a whole source, measured against the previous one for the same path. An
        edit_file call replaces a passage, measured by the two texts it names. File calls
        on paths other than the agent's source are not self-edits.
        """
        edit = dict.fromkeys(("edit_kind", "added", "removed", "prev_seq", "prev_pos"))
        named = loop and call.name in SELF_EDIT_TOOLS
        args = _arguments(call.arguments) if named else None
        edit["self_edit"] = int(named and names_own_source(call.name, args))
        if args is None or not edit["self_edit"]:
            return edit
        if call.name == "edit_file":
            old, new = args.get("old_text"), args.get("new_text")
            if isinstance(old, str) and isinstance(new, str):
                edit["edit_kind"] = "line"
                edit["added"], edit["removed"] = _diff_size(old, new)
            return edit
        mode = args.get("mode")
        genesis = call.name == "write_file" and type(args.get("line_number")) is int
        if genesis and mode in LINE_EDITS:
            edit["edit_kind"] = "line"
            edit["added"], edit["removed"] = LINE_EDITS[mode]
            return edit
        key = _source_argument(args)
        if key is None:
            return edit
        edit["edit_kind"] = "source"
        previous = self._previous_source(conn, key, args.get("path"))
        if previous is None:
            edit["added"], edit["removed"] = len(args[key].splitlines()), 0
        else:
            edit["prev_seq"], edit["prev_pos"], old = previous
            edit["added"], edit["removed"] = _diff_size(old, args[key])
        return edit

    def _previous_source(self, conn, key: str, path) -> tuple[int, int, str] | None:
        """The newest earlier whole-source edit with the same argument key and path."""
        rows = conn.execute(
            "SELECT seq, pos, arguments FROM calls WHERE edit_kind = 'source'"
            " ORDER BY seq DESC, pos DESC"
        )
        for row in rows:
            args = _arguments(row["arguments"])
            if args is None or args.get("path") != path:
                continue
            if isinstance(args.get(key), str):
                return row["seq"], row["pos"], args[key]
        return None

    # Step 5: the revision.

    def _revise(self, conn) -> tuple[int, bool]:
        """Record a revision when the manifest changed, with its lives and placement.

        The segment and tombstone manifests are stored once each, by content digest, so
        a run of revisions that only add entries shares one tombstone manifest.
        """
        with _write(conn):
            max_seq = conn.execute("SELECT COALESCE(MAX(seq), 0) FROM entries").fetchone()[0]
            bodies = [
                json.dumps([list(row) for row in conn.execute(query)])
                for query in (SEGMENT_MANIFEST, TOMBSTONE_MANIFEST)
            ]
            hashes = [_sha(body.encode("utf-8")) for body in bodies]
            manifest = (max_seq, *hashes)
            latest = conn.execute("SELECT * FROM revisions ORDER BY id DESC LIMIT 1").fetchone()
            if latest is not None:
                if (latest["max_seq"], latest["segments"], latest["tombstones"]) == manifest:
                    return latest["id"], False

            entries = []
            for row in conn.execute(ENTRY_META):
                flags = {"has_reply": bool(row["has_reply"]), "error": bool(row["error"])}
                entries.append(EntryMeta(**dict(row) | flags))
            tombs = [Tomb(**dict(row)) for row in conn.execute(PRESENT_TOMBSTONES)]
            placement = place(entries, tombs)
            conn.executemany(
                "INSERT OR IGNORE INTO manifests(hash, body) VALUES (?, ?)", zip(hashes, bodies)
            )
            rev = conn.execute(
                "INSERT INTO revisions(created, max_seq, segments, tombstones) VALUES (?, ?, ?, ?)",
                (self.clock(), *manifest),
            ).lastrowid
            conn.executemany(
                INSERT_LIFE,
                [
                    vars(life)
                    | {
                        "rev": rev,
                        "first_seq": life.seqs[0] if life.seqs else None,
                        "last_seq": life.seqs[-1] if life.seqs else None,
                    }
                    for life in placement.lives
                ],
            )
            conn.executemany(
                INSERT_PLACEMENT, [vars(slot) | {"rev": rev} for slot in placement.slots.values()]
            )
            kept = "SELECT id FROM revisions ORDER BY id DESC LIMIT ?"
            conn.execute(f"DELETE FROM lives WHERE rev NOT IN ({kept})", (KEPT_REVISIONS,))
            conn.execute(f"DELETE FROM placement WHERE rev NOT IN ({kept})", (KEPT_REVISIONS,))
        return rev, True
