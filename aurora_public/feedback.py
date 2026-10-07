"""Local publication feedback, written beside markdown without changing the publication.

Each safe ASCII publication basename receives ``<filename>.feedback.json`` and a
``<filename>.feedback.lock``. Post identity is world plus basename, so captured source
versions share counters. Counts represent requests, including repeats, not unique people.
The configured directory must permit creating, replacing and syncing these sidecars;
JSON is mode 0644 so an agent with directory access can read it. No directory is created.
"""

import fcntl
import hashlib
import json
import os
import re
import stat
import uuid
from contextlib import contextmanager
from pathlib import Path

REACTIONS = ("thumbsup", "heart", "thinking", "surprised")
MAX_COUNTER = 2**53 - 1
MAX_SIDECAR_BYTES = 4096
_SOURCE_ID = re.compile(r"[0-9a-f]{64}\Z")
_FILENAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*\.md\Z")
_READ_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
_DIRECTORY_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC


class FeedbackError(ValueError):
    """A bounded feedback request or existing sidecar could not be accepted."""


def _regular(info):
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise FeedbackError("feedback requires regular files without links")


def _version(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _pairs(items):
    result = {}
    for key, value in items:
        if key in result:
            raise FeedbackError("feedback sidecar contains duplicate fields")
        result[key] = value
    return result


class Feedback:
    """Explicitly configured feedback for one world's local publication directory."""

    def __init__(self, root: str | Path, world: str):
        if (
            not isinstance(world, str)
            or not world.strip()
            or len(world) > 128
            or any(ord(char) < 32 or ord(char) == 127 for char in world)
        ):
            raise FeedbackError("invalid feedback world")
        self.root = Path(root).absolute()
        if ".." in self.root.parts:
            raise FeedbackError("feedback directory must be a normalized path")
        self.world = world

    def _publication(self, source):
        if not isinstance(source, dict) or source.get("kind") != "output":
            raise FeedbackError("feedback is only available for publication sources")
        source_id = source.get("id")
        if not isinstance(source_id, str) or not _SOURCE_ID.fullmatch(source_id):
            raise FeedbackError("invalid publication source identity")
        if source.get("world") != self.world:
            raise FeedbackError("publication source belongs to a different world")
        metadata = source.get("metadata")
        filename = metadata.get("filename") if isinstance(metadata, dict) else None
        if (
            not isinstance(filename, str)
            or len(filename) > 200
            or not _FILENAME.fullmatch(filename)
            or ".." in filename
        ):
            raise FeedbackError("publication filename is not a safe ASCII markdown basename")
        return filename

    @contextmanager
    def _directory(self):
        descriptor = None
        try:
            descriptor = os.open("/", _DIRECTORY_FLAGS)
            for component in self.root.parts[1:]:
                next_descriptor = os.open(component, _DIRECTORY_FLAGS, dir_fd=descriptor)
                os.close(descriptor)
                descriptor = next_descriptor
            yield descriptor
        except OSError:
            raise FeedbackError("feedback directory or file is unavailable") from None
        finally:
            if descriptor is not None:
                os.close(descriptor)

    def _check_post(self, directory, filename):
        descriptor = os.open(filename, _READ_FLAGS, dir_fd=directory)
        try:
            info = os.fstat(descriptor)
            _regular(info)
            current = os.stat(filename, dir_fd=directory, follow_symlinks=False)
            if _version(current) != _version(info):
                raise FeedbackError("publication changed while feedback was being checked")
            return info.st_dev, info.st_ino
        finally:
            os.close(descriptor)

    def _empty(self, filename):
        identity = json.dumps([self.world, filename], ensure_ascii=True, separators=(",", ":"))
        return {
            "schema": 1,
            "world": self.world,
            "post": filename,
            "post_id": hashlib.sha256(identity.encode()).hexdigest(),
            "views": 0,
            "reacts": dict.fromkeys(REACTIONS, 0),
        }

    def _validate(self, value, filename):
        expected = self._empty(filename)
        if not isinstance(value, dict) or set(value) != set(expected):
            raise FeedbackError("feedback sidecar has an invalid schema")
        for field in ("schema", "world", "post", "post_id"):
            if type(value[field]) is not type(expected[field]) or value[field] != expected[field]:
                raise FeedbackError("feedback sidecar identity does not match this publication")
        if not isinstance(value["reacts"], dict) or set(value["reacts"]) != set(REACTIONS):
            raise FeedbackError("feedback sidecar has an invalid reaction palette")
        for counter in [value["views"], *value["reacts"].values()]:
            if type(counter) is not int or not 0 <= counter <= MAX_COUNTER:
                raise FeedbackError(
                    "feedback sidecar counters must be bounded nonnegative integers"
                )
        return value

    def _load(self, directory, filename):
        sidecar = filename + ".feedback.json"
        try:
            descriptor = os.open(sidecar, _READ_FLAGS, dir_fd=directory)
        except FileNotFoundError:
            return self._empty(filename), None
        try:
            before = os.fstat(descriptor)
            _regular(before)
            if before.st_size > MAX_SIDECAR_BYTES:
                raise FeedbackError("feedback sidecar is too large")
            raw = bytearray()
            while chunk := os.read(descriptor, MAX_SIDECAR_BYTES + 1 - len(raw)):
                raw.extend(chunk)
                if len(raw) > MAX_SIDECAR_BYTES:
                    raise FeedbackError("feedback sidecar is too large")
            current = os.stat(sidecar, dir_fd=directory, follow_symlinks=False)
            if _version(before) != _version(os.fstat(descriptor)) or _version(before) != _version(
                current
            ):
                raise FeedbackError("feedback sidecar changed while it was being read")
            try:
                value = json.loads(raw, object_pairs_hook=_pairs)
            except (ValueError, UnicodeError, RecursionError):
                raise FeedbackError("feedback sidecar is not valid bounded JSON") from None
            return self._validate(value, filename), _version(before)
        finally:
            os.close(descriptor)

    def read(self, source):
        """Read current counts. Missing sidecars return zero without creating any file."""
        filename = self._publication(source)
        with self._directory() as directory:
            self._check_post(directory, filename)
            with self._read_locked(directory, filename):
                return self._load(directory, filename)[0]

    @contextmanager
    def _read_locked(self, directory, filename):
        lockname = filename + ".feedback.lock"
        try:
            descriptor = os.open(lockname, _READ_FLAGS, dir_fd=directory)
        except FileNotFoundError:
            yield
            return
        try:
            _regular(os.fstat(descriptor))
            fcntl.flock(descriptor, fcntl.LOCK_SH)
            self._check_lock(directory, descriptor, lockname)
            yield
        finally:
            os.close(descriptor)

    @contextmanager
    def _locked(self, directory, filename):
        lockname = filename + ".feedback.lock"
        descriptor = os.open(
            lockname,
            os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC,
            0o600,
            dir_fd=directory,
        )
        try:
            _regular(os.fstat(descriptor))
            fcntl.flock(descriptor, fcntl.LOCK_EX)
            yield descriptor, lockname
        finally:
            os.close(descriptor)

    def _check_lock(self, directory, descriptor, lockname):
        current = os.stat(lockname, dir_fd=directory, follow_symlinks=False)
        _regular(current)
        locked = os.fstat(descriptor)
        if (current.st_dev, current.st_ino) != (locked.st_dev, locked.st_ino):
            raise FeedbackError("feedback lock changed while waiting")

    def _write(self, directory, filename, value, previous):
        sidecar = filename + ".feedback.json"
        temporary = "." + filename + ".feedback-" + uuid.uuid4().hex + ".tmp"
        descriptor = os.open(
            temporary,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
            0o644,
            dir_fd=directory,
        )
        try:
            os.fchmod(descriptor, 0o644)
            raw = (json.dumps(value, ensure_ascii=True, sort_keys=True) + "\n").encode()
            position = 0
            while position < len(raw):
                position += os.write(descriptor, raw[position:])
            os.fsync(descriptor)
            try:
                current = os.stat(sidecar, dir_fd=directory, follow_symlinks=False)
            except FileNotFoundError:
                current = None
            if (None if current is None else _version(current)) != previous:
                raise FeedbackError("feedback sidecar changed before the update")
            staged = os.stat(temporary, dir_fd=directory, follow_symlinks=False)
            if _version(staged) != _version(os.fstat(descriptor)):
                raise FeedbackError("feedback temporary file changed before the update")
            os.replace(temporary, sidecar, src_dir_fd=directory, dst_dir_fd=directory)
            os.fsync(directory)
        finally:
            os.close(descriptor)
            try:
                os.unlink(temporary, dir_fd=directory)
            except FileNotFoundError:
                pass

    def record(self, source, event="view", reaction=None):
        """Record one view or one palette reaction. Duplicate requests count again."""
        filename = self._publication(source)
        if not isinstance(event, str) or event not in {"view", "reaction"}:
            raise FeedbackError("feedback event must be view or reaction")
        if event == "view" and reaction is not None:
            raise FeedbackError("view events do not accept a reaction")
        if event == "reaction" and (not isinstance(reaction, str) or reaction not in REACTIONS):
            raise FeedbackError("unknown feedback reaction")
        with self._directory() as directory:
            post_identity = self._check_post(directory, filename)
            with self._locked(directory, filename) as (lock, lockname):
                self._check_lock(directory, lock, lockname)
                if self._check_post(directory, filename) != post_identity:
                    raise FeedbackError("publication was replaced before the feedback update")
                value, previous = self._load(directory, filename)
                counters, key = (value, "views") if event == "view" else (value["reacts"], reaction)
                if counters[key] == MAX_COUNTER:
                    raise FeedbackError("feedback counter has reached its maximum")
                counters[key] += 1
                self._check_lock(directory, lock, lockname)
                if self._check_post(directory, filename) != post_identity:
                    raise FeedbackError("publication was replaced before the feedback update")
                self._write(directory, filename, value, previous)
                return value
