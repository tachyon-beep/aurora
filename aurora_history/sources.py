"""Where a host's transcript segments and tombstones are read from.

The indexer sees one narrow interface: list and fetch rotated archives, read complete
live-file lines from a byte offset, and list and read tombstone notes. A directory
source reads the files in place; a console source reads the same things through the
host's stage console. Both report the live file's size and first-line digest with every
read, so a rotation between two reads is detected rather than read across.

The tombstones sit in a mirror of the agent's own working tree, where the agent can
plant links. A directory source therefore lists only regular files that are not links,
and opens every file through the stage's open_contained, so what it reads is the file
it opened and that file lies inside the directory the operator named. A console source
relies on the console for the same containment, and applies the same name patterns and
read caps itself, so both sources index a host identically.
"""

import hashlib
import http.client
import json
import os
import re
import shutil
import stat
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol
from urllib.parse import urlencode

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
CONSOLE_HOST = "127.0.0.1"
LISTING_MAX_BYTES = 16 * 2**20
ERROR_BODY_BYTES = 4096
LIVE_MISSING = "no live file"
HEAD_PATTERN = re.compile(r"^[0-9a-f]{64}$")
NOT_REGULAR = "not_regular"
BAD_TOKEN = "the configured console token is not a valid header value"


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
    """Whether a listed name can be used as one path component: it matches the pattern
    and names no other directory."""
    return (
        isinstance(name, str)
        and pattern.fullmatch(name) is not None
        and not any(c in name for c in ("/", "\\", "\x00"))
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
            if name.endswith(".txt")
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


def _failure(exc: BaseException) -> str:
    """A short reason for a failed request; it never repeats a URL or a header."""
    reason = getattr(exc, "reason", None)
    if isinstance(exc, urllib.error.URLError) and isinstance(reason, BaseException):
        exc = reason
    if isinstance(exc, OSError) and exc.strerror:
        return exc.strerror
    return type(exc).__name__


def _requestable(name: object, pattern: re.Pattern) -> bool:
    """A plain listed name that a query string can carry back to the console unchanged."""
    if not is_plain_name(name, pattern):
        return False
    try:
        name.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _count(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _malformed(root: str) -> SourceUnavailable:
    return SourceUnavailable("bad_response", f"malformed listing of {root}")


class ConsoleSource:
    """A host's transcripts and telemetry mirror read through its stage console.

    The console is loopback-only and needs its token on every request. The token goes
    only in the X-Console-Token header, never in a URL, and no failure detail names it
    or a URL. Proxy settings in the environment are ignored and redirects are refused,
    so the header is only ever sent to the console itself. A token that is not printable
    ASCII without whitespace is refused here, because the HTTP client would otherwise
    fail on it with an error that quotes it.

    The console's browse listing cannot tell a link from a file, so a tombstone whose
    download is not the file listed is reported not_regular, as a directory source
    would never have listed it: one that downloads as 404 yet is still listed, or one
    whose download length is not its listed size. That verdict is remembered while
    the listing shows the name unchanged, so a planted link costs no request after the
    cycle it is found in.
    """

    def __init__(self, port: int, token: str, timeout: float = 20.0):
        if not token:
            raise SourceUnavailable("no_token", "no console token is set")
        if not all("!" <= c <= "~" for c in token):
            raise SourceUnavailable("no_token", BAD_TOKEN)
        self.port = int(port)
        self.timeout = timeout
        self._token = token
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect)
        self._listed: dict[str, TombstoneInfo] = {}
        self._relisted: dict[str, TombstoneInfo] | None = None
        self._not_regular: dict[str, TombstoneInfo] = {}

    def __repr__(self) -> str:
        return f"ConsoleSource(port={self.port})"

    def _where(self) -> str:
        return f"console {CONSOLE_HOST}:{self.port}"

    def _unreachable(self, exc: BaseException) -> SourceUnavailable:
        return SourceUnavailable("unreachable", f"{self._where()}: {_failure(exc)}")

    def _open(self, route: str, params: dict, allow: tuple[int, ...] = ()):
        """The response to one GET; an error status in allow is returned, not raised."""
        url = f"http://{CONSOLE_HOST}:{self.port}{route}?{urlencode(params)}"
        request = urllib.request.Request(url, headers={"X-Console-Token": self._token})
        try:
            return self._opener.open(request, timeout=self.timeout)
        except urllib.error.HTTPError as exc:
            if exc.code in allow:
                return exc
            exc.close()
            if exc.code in (401, 403):
                raise SourceUnavailable(
                    "unauthorized", f"{self._where()} answered {exc.code}"
                ) from None
            raise SourceUnavailable(
                "bad_response", f"{self._where()} answered {exc.code} for {route}"
            ) from None
        except (OSError, http.client.HTTPException) as exc:
            raise self._unreachable(exc) from None
        except ValueError:
            raise SourceUnavailable(
                "bad_response", f"{self._where()}: the request could not be sent"
            ) from None

    def _read(self, response, size: int) -> bytes:
        try:
            return response.read(size)
        except (OSError, http.client.HTTPException) as exc:
            raise self._unreachable(exc) from None

    def _length(self, response) -> int:
        value = response.headers.get("Content-Length", "")
        if not value.isascii() or not value.isdigit():
            raise SourceUnavailable("bad_response", f"{self._where()} sent no content length")
        return int(value)

    def _body(self, response, cap: int, truncate: bool = False) -> bytes:
        """The body, or its first cap bytes when truncate; a short body is unreachable.

        A read cut short by a dropped connection returns what arrived rather than
        raising, so the length is checked here: a tombstone cut short would otherwise
        be stored as read and never fetched again.
        """
        length = self._length(response)
        if length > cap and not truncate:
            raise SourceUnavailable("bad_response", f"{self._where()} sent too much")
        want = min(length, cap)
        data = self._read(response, want)
        if len(data) != want:
            raise SourceUnavailable("unreachable", f"{self._where()}: incomplete response")
        return data

    def _listing(self, path: str, root: str, pattern: re.Pattern) -> list[tuple] | None:
        """The (name, size, mtime) of each listed file whose name matches, or None on 404.

        Names are checked before anything else is: one that is not plain, does not
        match, or could not be requested back unchanged is skipped, as a directory
        source skips it.
        """
        with self._open("/api/browse", {"root": root, "path": path}, allow=(404,)) as response:
            if response.status == 404:
                return None
            body = self._body(response, LISTING_MAX_BYTES)
        try:
            entries = json.loads(body)["entries"]
        except (ValueError, KeyError, TypeError):
            raise _malformed(root) from None
        if not isinstance(entries, list):
            raise _malformed(root)
        found = []
        for entry in entries:
            if not isinstance(entry, dict):
                raise _malformed(root)
            name, is_dir = entry.get("name"), entry.get("is_dir")
            if not _requestable(name, pattern) or is_dir is True:
                continue
            size, mtime = entry.get("size"), entry.get("mtime")
            if is_dir is not False or not _count(size):
                raise _malformed(root)
            if isinstance(mtime, bool) or not isinstance(mtime, int | float):
                raise _malformed(root)
            found.append((name, size, float(mtime)))
        return sorted(found)

    def list_archives(self) -> list[ArchiveInfo]:
        listed = self._listing("", "transcripts", ARCHIVE_PATTERN)
        if listed is None:
            raise SourceUnavailable("unreachable", "transcripts directory not found")
        return [ArchiveInfo(name=name, size=size) for name, size, _ in listed]

    def fetch_archive(self, name: str, dest: Path) -> None:
        name = _plain_name(name, ARCHIVE_PATTERN)
        params = {"root": "transcripts", "path": name}
        with self._open("/download", params, allow=(404,)) as response:
            if response.status == 404:
                raise _removed(name)
            length = self._length(response)
            copied = 0
            with open(dest, "wb") as dst:
                while block := self._read(response, COPY_CHUNK):
                    dst.write(block)
                    copied += len(block)
        if copied != length:
            raise SourceUnavailable("unreachable", f"{self._where()}: incomplete download")

    def read_live(self, offset: int, max_bytes: int) -> LiveChunk:
        """Complete lines from the console's live route, cut to max_bytes as a directory
        source cuts them, since the route reads at least 1 KiB.

        A missing live file reads as an empty one, as it does from a directory; any
        other 404 means the console does not serve the live file, and is reported.
        """
        if offset < 0 or max_bytes < 1:
            raise ValueError("offset must be 0 or more and max_bytes 1 or more")
        params = {"offset": str(offset), "max": str(max_bytes)}
        with self._open("/api/history/live", params, allow=(404, 413)) as response:
            if response.status == 413:
                raise SourceUnavailable("bad_response", "line too long")
            if response.status == 404:
                if not self._live_missing(response):
                    raise SourceUnavailable(
                        "bad_response", f"{self._where()} does not serve the live file"
                    )
                return LiveChunk(data=b"", size=0, head=None, offset=offset, next_offset=offset)
            size, head, start, end = self._live_headers(response)
            if start != offset or end < start or self._length(response) != end - start:
                raise SourceUnavailable("bad_response", "live range does not match the request")
            if end - start > max(max_bytes, MAX_LINE_BYTES):
                raise SourceUnavailable("bad_response", "line too long")
            data = self._body(response, end - start)
        if data and not data.endswith(b"\n"):
            raise SourceUnavailable("bad_response", "live range does not end a line")
        if len(data) > max_bytes:
            cut = data.rfind(b"\n", 0, max_bytes)
            if cut < 0:
                cut = data.find(b"\n")
            data = data[: cut + 1]
        return LiveChunk(
            data=data, size=size, head=head, offset=offset, next_offset=offset + len(data)
        )

    def _live_missing(self, response) -> bool:
        """Whether a 404 from the live route says the live file does not exist."""
        body = self._body(response, ERROR_BODY_BYTES, truncate=True)
        try:
            return json.loads(body).get("error") == LIVE_MISSING
        except (ValueError, AttributeError):
            return False

    def _live_headers(self, response) -> tuple[int, str | None, int, int]:
        values = []
        for name in ("X-Live-Size", "X-Live-Offset", "X-Live-Next"):
            value = response.headers.get(name, "")
            if not value.isascii() or not value.isdigit():
                raise SourceUnavailable("bad_response", f"malformed {name}")
            values.append(int(value))
        head = response.headers.get("X-Live-Head", "")
        if head != "none" and not HEAD_PATTERN.fullmatch(head):
            raise SourceUnavailable("bad_response", "malformed X-Live-Head")
        size, start, end = values
        return size, (None if head == "none" else head), start, end

    def list_tombstones(self) -> list[TombstoneInfo] | None:
        """The notes in the tombstones folder, or None when the console finds no folder.

        Each listing starts a new round: remembered not_regular verdicts are kept only
        for names it still shows, and a fresh listing is taken again on the next 404.
        """
        listed = self._tombstone_listing()
        self._listed = listed or {}
        self._relisted = None
        self._not_regular = {
            label: info for label, info in self._not_regular.items() if label in self._listed
        }
        return None if listed is None else list(listed.values())

    def _tombstone_listing(self) -> dict[str, TombstoneInfo] | None:
        listed = self._listing("work/tombstones", "telemetry", TOMBSTONE_PATTERN)
        if listed is None:
            return None
        return {
            name: TombstoneInfo(label=name, mtime=mtime, size=size) for name, size, mtime in listed
        }

    def read_tombstone(self, label: str) -> bytes:
        """The first TOMBSTONE_MAX_BYTES of a note, the cap a directory source applies.

        The listing gives a link's own size, while a download follows the link to its
        target, so a download whose length is not the listed size is not the file that
        was listed, and is not_regular. A 404 is a note removed since it was listed,
        unless a fresh listing still shows the name, which makes it not_regular too.
        A name not in the last listing is looked up in a fresh one first. One fresh
        listing serves the whole round, until the next list_tombstones, so many planted
        links cost one listing, not one each.
        """
        label = _plain_name(label, TOMBSTONE_PATTERN)
        verdict = self._not_regular.get(label)
        if verdict is not None and verdict == self._listed.get(label):
            raise SourceUnavailable(NOT_REGULAR, label)
        listed = self._listed.get(label) or self._relisting().get(label)
        if listed is None:
            raise _removed(label)
        params = {"root": "telemetry", "path": f"work/tombstones/{label}"}
        with self._open("/download", params, allow=(404,)) as response:
            if response.status != 404:
                if self._length(response) == listed.size:
                    return self._body(response, TOMBSTONE_MAX_BYTES, truncate=True)
                self._not_regular[label] = listed
                raise SourceUnavailable(NOT_REGULAR, label)
        info = self._relisting().get(label)
        if info is None:
            raise _removed(label)
        self._not_regular[label] = info
        raise SourceUnavailable(NOT_REGULAR, label)

    def _relisting(self) -> dict[str, TombstoneInfo]:
        """A listing taken after the round's own, once per round."""
        if self._relisted is None:
            self._relisted = self._tombstone_listing() or {}
        return self._relisted
