"""Where a host's transcript segments and tombstones are read from.

The indexer sees one narrow interface: list and fetch rotated archives, read complete
live-file lines from a byte offset, and list and read tombstone notes. The directory
source reads the files in place. It reports the live file's size and first-line digest
with every read, so a rotation between two reads is detected rather than read across.

The tombstones sit in a mirror of the agent's own working tree, where the agent can
plant links. The directory source therefore lists only regular files that are not links,
and opens every file through the stage's open_contained, so what it reads is the file
it opened and that file lies inside the directory the operator named.
"""

import hashlib
import os
import re
import shutil
import stat
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from stage.data import open_contained

ARCHIVE_PATTERN = re.compile(r"^agent_life_transcript-.+\.jsonl\.gz$")
# A tombstone is a folder holding message.txt. Runs before 2026-12-22 wrote one text file.
TOMBSTONE_NOTE = "message.txt"
TOMBSTONE_PATTERN = re.compile(r"^(?:incarnation-.+\.txt|session-\d{8}_\d{6}_\d{6}-\d+)$")
LIVE_NAME = "agent_life_transcript.jsonl"
READ_CHUNK = 64 * 1024
COPY_CHUNK = 1 << 20
TOMBSTONE_MAX_BYTES = 64 * 1024
MAX_LINE_BYTES = 64 * 2**20
NOT_REGULAR = "not_regular"


@dataclass(frozen=True)
class ArchiveInfo:
    name: str
    size: int


@dataclass(frozen=True)
class TombstoneInfo:
    label: str
    mtime: float | None
    size: int


@dataclass(frozen=True)
class LiveChunk:
    """Complete lines from offset to next_offset, with the file's size and identity.

    head is the SHA-256 of the file's first complete line without its newline, or None
    when the file holds no complete line yet.
    """

    data: bytes
    size: int
    head: str | None
    offset: int
    next_offset: int


class SourceUnavailable(Exception):
    """A source that cannot be read now; reason is unreachable, unauthorized, no_token,
    bad_response or not_regular, and detail never carries a token, key or endpoint URL.

    not_regular means a listed name is not a regular file inside the source, such as
    a link planted under a tombstone's name; its detail is the name alone.
    """

    def __init__(self, reason: str, detail: str = ""):
        super().__init__(f"{reason}: {detail}" if detail else reason)
        self.reason = reason
        self.detail = detail


class Source(Protocol):
    """What the indexer reads. Failures to read raise SourceUnavailable.

    list_tombstones returns None when the tombstones folder does not exist, which is
    not the same as an empty folder: a mirror pass can remove the folder for a moment.
    """

    def list_archives(self) -> list[ArchiveInfo]: ...

    def fetch_archive(self, name: str, dest: Path) -> None: ...

    def read_live(self, offset: int, max_bytes: int) -> LiveChunk: ...

    def list_tombstones(self) -> list[TombstoneInfo] | None: ...

    def read_tombstone(self, label: str) -> bytes: ...


def tombstone_file(folder: Path, label: str) -> Path:
    """The file that holds a tombstone's message."""
    return folder / label if label.endswith(".txt") else folder / label / TOMBSTONE_NOTE


def is_plain_name(name: str, pattern: re.Pattern) -> bool:
    """Whether a listed name can be used as one path component: it matches the pattern,
    names no other directory and is valid UTF-8, which the index requires."""
    return (
        isinstance(name, str)
        and pattern.fullmatch(name) is not None
        and not any(c in name for c in ("/", "\\", "\x00"))
        and not any("\ud800" <= c <= "\udfff" for c in name)
        and name not in (".", "..")
    )


def _plain_name(name: str, pattern: re.Pattern) -> str:
    if not is_plain_name(name, pattern):
        raise ValueError("not a listed name")
    return name


def _inside(root: Path, path: Path) -> bool:
    root_real = os.path.realpath(root)
    real = os.path.realpath(path)
    return real == root_real or real.startswith(root_real + os.sep)


def _removed(name: str) -> SourceUnavailable:
    return SourceUnavailable("unreachable", f"removed before it was read: {name}")


def _regular_files(directory: Path, pattern: re.Pattern) -> list[tuple[str, os.stat_result]]:
    """Matching names that are regular files themselves, never links or special files."""
    found = []
    try:
        with os.scandir(directory) as entries:
            for entry in entries:
                if not is_plain_name(entry.name, pattern):
                    continue
                try:
                    info = entry.stat(follow_symlinks=False)
                except FileNotFoundError:
                    continue
                if stat.S_ISREG(info.st_mode):
                    found.append((entry.name, info))
    except FileNotFoundError:
        raise _removed(directory.name) from None
    except OSError as exc:
        raise SourceUnavailable("bad_response", f"cannot list {directory.name}: {exc.strerror}")
    return sorted(found, key=lambda item: item[0])


def _open_regular(root: Path, path: Path):
    """An open handle on path when it is a regular file, not a link, inside root.

    The name is checked first, then open_contained checks the descriptor it opens, so
    a name replaced by a link in between is still refused when it leads outside root.
    A refusal says why, without following a link to find out: a name that is not, or
    is no longer, a regular file inside root is not_regular, as it would have been had
    it been that way when the directory was listed.
    """
    name = path.name
    try:
        mode = os.lstat(path).st_mode
    except FileNotFoundError:
        raise _removed(name) from None
    except OSError as exc:
        raise SourceUnavailable("bad_response", f"cannot read {name}: {exc.strerror}") from None
    if not stat.S_ISREG(mode):
        raise SourceUnavailable(NOT_REGULAR, name)
    handle = open_contained(root, path)
    if handle is not None:
        return handle
    if not os.path.lexists(path):
        raise _removed(name)
    if not os.access(path, os.R_OK, follow_symlinks=False):
        raise SourceUnavailable("bad_response", f"permission denied: {name}")
    raise SourceUnavailable(NOT_REGULAR, name)


def first_line_sha(f, size: int) -> str | None:
    """The digest of a file's first complete line, read in chunks from the start.

    Only the first MAX_LINE_BYTES are read: a first line that needs more, newline
    included, can never be indexed, and gives None as a line not yet ended does.
    """
    f.seek(0)
    digest = hashlib.sha256()
    read = 0
    end = min(size, MAX_LINE_BYTES)
    while read < end:
        block = f.read(min(READ_CHUNK, end - read))
        if not block:
            break
        cut = block.find(b"\n")
        if cut >= 0:
            digest.update(block[:cut])
            return digest.hexdigest()
        digest.update(block)
        read += len(block)
    return None


def read_complete_lines(f, offset: int, max_bytes: int, size: int) -> bytes:
    """Bytes from offset that end at a newline: up to max_bytes cut at the last newline,
    or the whole of the first line when it is longer than max_bytes.

    A first line that needs more than MAX_LINE_BYTES, newline included, raises
    SourceUnavailable("bad_response", "line too long"), the case the console route
    answers with 413, so no single line is held in memory without bound.
    """
    if offset >= size:
        return b""
    f.seek(offset)
    data = f.read(min(max_bytes, size - offset))
    cut = data.rfind(b"\n")
    if cut >= 0:
        return data[: cut + 1]
    parts = [data]
    read = len(data)
    while True:
        if read >= MAX_LINE_BYTES:
            raise SourceUnavailable("bad_response", "line too long")
        if offset + read >= size:
            return b""
        block = f.read(min(READ_CHUNK, size - offset - read))
        if not block:
            return b""
        cut = block.find(b"\n")
        if cut >= 0:
            if read + cut + 1 > MAX_LINE_BYTES:
                raise SourceUnavailable("bad_response", "line too long")
            parts.append(block[: cut + 1])
            return b"".join(parts)
        parts.append(block)
        read += len(block)


class DirectorySource:
    """A host's transcripts and telemetry mirror read directly from the filesystem."""

    def __init__(self, transcripts: Path, telemetry: Path):
        self.transcripts = Path(transcripts)
        self.telemetry = Path(telemetry)
        self.tombstones = self.telemetry / "work" / "tombstones"
        self.live = self.transcripts / LIVE_NAME

    def list_archives(self) -> list[ArchiveInfo]:
        if not self.transcripts.is_dir():
            raise SourceUnavailable("unreachable", "transcripts directory not found")
        return [
            ArchiveInfo(name=name, size=info.st_size)
            for name, info in _regular_files(self.transcripts, ARCHIVE_PATTERN)
        ]

    def fetch_archive(self, name: str, dest: Path) -> None:
        path = self.transcripts / _plain_name(name, ARCHIVE_PATTERN)
        with _open_regular(self.transcripts, path) as src, open(dest, "wb") as dst:
            shutil.copyfileobj(src, dst, COPY_CHUNK)

    def read_live(self, offset: int, max_bytes: int) -> LiveChunk:
        """Sizes and bytes come from one open descriptor, so a concurrent append or
        truncation never mixes two states of the file into one chunk."""
        if offset < 0 or max_bytes < 1:
            raise ValueError("offset must be 0 or more and max_bytes 1 or more")
        if not os.path.lexists(self.live):
            return LiveChunk(data=b"", size=0, head=None, offset=offset, next_offset=offset)
        with _open_regular(self.transcripts, self.live) as f:
            size = os.fstat(f.fileno()).st_size
            head = first_line_sha(f, size)
            data = read_complete_lines(f, offset, max_bytes, size)
        return LiveChunk(
            data=data, size=size, head=head, offset=offset, next_offset=offset + len(data)
        )

    def _tombstone_folder(self) -> bool:
        """Whether the folder exists; a folder leading out of the mirror is refused."""
        if not os.path.lexists(self.tombstones):
            return False
        if not _inside(self.telemetry, self.tombstones):
            raise SourceUnavailable("bad_response", "tombstones folder is outside the mirror")
        return os.path.isdir(self.tombstones)

    def list_tombstones(self) -> list[TombstoneInfo] | None:
        """The notes in the tombstones folder, or None when there is no such folder."""
        if not self._tombstone_folder():
            return None
        found = [
            TombstoneInfo(label=name, mtime=info.st_mtime, size=info.st_size)
            for name, info in _regular_files(self.tombstones, TOMBSTONE_PATTERN)
            if name.endswith(".txt") and is_plain_name(name, TOMBSTONE_PATTERN)
        ]
        try:
            names = os.listdir(self.tombstones)
        except OSError:
            raise _removed(self.tombstones.name) from None
        for name in names:
            if name.endswith(".txt") or not is_plain_name(name, TOMBSTONE_PATTERN):
                continue
            try:
                if stat.S_ISDIR(os.lstat(self.tombstones / name).st_mode):
                    info = os.lstat(tombstone_file(self.tombstones, name))
                    if stat.S_ISREG(info.st_mode):
                        found.append(TombstoneInfo(name, info.st_mtime, info.st_size))
            except (FileNotFoundError, NotADirectoryError):
                continue
            except OSError as exc:
                raise SourceUnavailable("bad_response", f"cannot read {name}: {exc.strerror}")
        return sorted(found, key=lambda info: info.label)

    def read_tombstone(self, label: str) -> bytes:
        """The first TOMBSTONE_MAX_BYTES of a note, all the index keeps of it."""
        path = tombstone_file(self.tombstones, _plain_name(label, TOMBSTONE_PATTERN))
        if path.parent != self.tombstones and path.parent.is_symlink():
            raise SourceUnavailable(NOT_REGULAR, label)
        with _open_regular(self.telemetry, path) as f:
            return f.read(TOMBSTONE_MAX_BYTES)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuses every redirect, so a credential header is never carried to another address.

    A refused redirect is raised as the HTTPError of its 3xx status.
    """

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None
