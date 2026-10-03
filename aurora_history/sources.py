"""Where a host's transcript segments and tombstones are read from.

The indexer sees one narrow interface: list and fetch rotated archives, read complete
live-file lines from a byte offset, and list and read tombstone notes. A directory
source reads the files in place; a console source reads the same things through the
host's stage console. Both report the live file's size and first-line digest with every
read, so a rotation between two reads is detected rather than read across.
"""

import hashlib
import os
import re
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

ARCHIVE_PATTERN = re.compile(r"^agent_life_transcript-.+\.jsonl\.gz$")
TOMBSTONE_PATTERN = re.compile(r"^incarnation-.+\.txt$")
LIVE_NAME = "agent_life_transcript.jsonl"
READ_CHUNK = 64 * 1024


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
    """A source that cannot be read now; reason is unreachable, unauthorized, no_token
    or bad_response, and detail never carries a token, key or endpoint URL."""

    def __init__(self, reason: str, detail: str = ""):
        super().__init__(f"{reason}: {detail}" if detail else reason)
        self.reason = reason
        self.detail = detail


class Source(Protocol):
    def list_archives(self) -> list[ArchiveInfo]: ...

    def fetch_archive(self, name: str, dest: Path) -> None: ...

    def read_live(self, offset: int, max_bytes: int) -> LiveChunk: ...

    def list_tombstones(self) -> list[TombstoneInfo]: ...

    def read_tombstone(self, label: str) -> bytes: ...


def _plain_name(name: str, pattern: re.Pattern) -> str:
    """A listed name used as a path component: it must match and name no other directory."""
    if not pattern.fullmatch(name) or "/" in name or "\\" in name or "\x00" in name:
        raise ValueError("not a listed name")
    return name


def first_line_sha(f, size: int) -> str | None:
    """The digest of a file's first complete line, read in chunks from the start."""
    f.seek(0)
    digest = hashlib.sha256()
    read = 0
    while read < size:
        block = f.read(min(READ_CHUNK, size - read))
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
    or the whole of the first line when it is longer than max_bytes."""
    if offset >= size:
        return b""
    f.seek(offset)
    data = f.read(min(max_bytes, size - offset))
    cut = data.rfind(b"\n")
    if cut >= 0:
        return data[: cut + 1]
    parts = [data]
    read = offset + len(data)
    while read < size:
        block = f.read(min(READ_CHUNK, size - read))
        if not block:
            break
        cut = block.find(b"\n")
        if cut >= 0:
            parts.append(block[: cut + 1])
            return b"".join(parts)
        parts.append(block)
        read += len(block)
    return b""


class DirectorySource:
    """A host's transcripts and telemetry mirror read directly from the filesystem."""

    def __init__(self, transcripts: Path, telemetry: Path):
        self.transcripts = Path(transcripts)
        self.tombstones = Path(telemetry) / "work" / "tombstones"
        self.live = self.transcripts / LIVE_NAME

    def list_archives(self) -> list[ArchiveInfo]:
        if not self.transcripts.is_dir():
            raise SourceUnavailable("unreachable", "transcripts directory not found")
        archives = []
        for path in self.transcripts.iterdir():
            if ARCHIVE_PATTERN.fullmatch(path.name) and path.is_file():
                archives.append(ArchiveInfo(name=path.name, size=path.stat().st_size))
        return sorted(archives, key=lambda archive: archive.name)

    def fetch_archive(self, name: str, dest: Path) -> None:
        shutil.copyfile(self.transcripts / _plain_name(name, ARCHIVE_PATTERN), dest)

    def read_live(self, offset: int, max_bytes: int) -> LiveChunk:
        """Sizes and bytes come from one open descriptor, so a concurrent append or
        truncation never mixes two states of the file into one chunk."""
        if offset < 0 or max_bytes < 1:
            raise ValueError("offset must be 0 or more and max_bytes 1 or more")
        try:
            f = open(self.live, "rb")
        except FileNotFoundError:
            return LiveChunk(data=b"", size=0, head=None, offset=offset, next_offset=offset)
        with f:
            size = os.fstat(f.fileno()).st_size
            head = first_line_sha(f, size)
            data = read_complete_lines(f, offset, max_bytes, size)
        return LiveChunk(
            data=data, size=size, head=head, offset=offset, next_offset=offset + len(data)
        )

    def list_tombstones(self) -> list[TombstoneInfo]:
        if not self.tombstones.is_dir():
            return []
        found = []
        for path in self.tombstones.iterdir():
            if TOMBSTONE_PATTERN.fullmatch(path.name) and path.is_file():
                stat = path.stat()
                found.append(TombstoneInfo(label=path.name, mtime=stat.st_mtime, size=stat.st_size))
        return sorted(found, key=lambda tombstone: tombstone.label)

    def read_tombstone(self, label: str) -> bytes:
        return (self.tombstones / _plain_name(label, TOMBSTONE_PATTERN)).read_bytes()
