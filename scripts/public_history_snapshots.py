#!/usr/bin/env python3
"""Copy operator-owned history indexes to atomic, read-only public snapshots."""

import argparse
import math
import os
import signal
import sqlite3
import stat
import tempfile
import threading
import time
from pathlib import Path


class SnapshotFailed(Exception):
    """A snapshot was not ready for publication."""


def _directory(path, create=False):
    path = Path(path).absolute()
    for directory in reversed((path, *path.parents)):
        try:
            info = directory.lstat()
        except FileNotFoundError:
            if not create:
                raise
            directory.mkdir(mode=0o755)
            info = directory.lstat()
            if not stat.S_ISDIR(info.st_mode):
                raise SnapshotFailed("directory must not be linked")
            handle = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                os.fchmod(handle, 0o755)
            finally:
                os.close(handle)
        if not stat.S_ISDIR(info.st_mode):
            raise SnapshotFailed("directory must not be linked")
    return path


def _regular(path):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode):
        raise SnapshotFailed("database must be a regular file")
    return info.st_dev, info.st_ino


def snapshot(source, destination, timeout=10, *, clock=time.monotonic, stopped=None):
    """Use SQLite's consistent backup; publish only after DELETE journaling and fsync."""
    if isinstance(timeout, bool) or not math.isfinite(timeout) or not 0 < timeout <= 25:
        raise ValueError("timeout must be between zero and 25 seconds")
    source, destination = Path(source).absolute(), Path(destination).absolute()
    _directory(source.parent)
    parent = _directory(destination.parent, create=True)
    identity = _regular(source)
    if destination.exists() or destination.is_symlink():
        _regular(destination)
    if source.resolve() == destination.resolve() or (
        destination.exists() and source.samefile(destination)
    ):
        raise SnapshotFailed("source and destination must differ")
    started = clock()
    directory = os.open(parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    temporary = None
    source_db = target_db = None
    try:
        descriptor, temporary = tempfile.mkstemp(prefix=".index-", suffix=".sqlite", dir=parent)
        os.close(descriptor)
        temporary = Path(temporary)
        source_db = sqlite3.connect(source.as_uri() + "?mode=ro", uri=True, timeout=1)
        source_db.execute("PRAGMA query_only=ON")
        target_db = sqlite3.connect(temporary, timeout=1)

        def progress(status, remaining, total):
            if (stopped is not None and stopped.is_set()) or clock() - started > timeout:
                raise SnapshotFailed("backup deadline exceeded")

        source_db.backup(target_db, pages=64, progress=progress, sleep=0.05)
        if target_db.execute("PRAGMA journal_mode=DELETE").fetchone()[0] != "delete":
            raise SnapshotFailed("snapshot journal mode is not DELETE")
        target_db.close()
        target_db = None
        source_db.close()
        source_db = None
        if clock() - started > timeout or (stopped is not None and stopped.is_set()):
            raise SnapshotFailed("backup deadline exceeded")
        if _regular(source) != identity:
            raise SnapshotFailed("source changed identity")
        _directory(parent)
        if (parent.stat().st_dev, parent.stat().st_ino) != (
            os.fstat(directory).st_dev,
            os.fstat(directory).st_ino,
        ):
            raise SnapshotFailed("destination directory changed")
        if destination.exists() or destination.is_symlink():
            _regular(destination)
        handle = os.open(temporary, os.O_RDONLY | os.O_NOFOLLOW)
        try:
            os.fchmod(handle, 0o444)
            os.fsync(handle)
        finally:
            os.close(handle)
        os.fsync(directory)
        os.replace(temporary.name, destination.name, src_dir_fd=directory, dst_dir_fd=directory)
        os.fsync(directory)
    finally:
        if target_db is not None:
            target_db.close()
        if source_db is not None:
            source_db.close()
        if temporary is not None:
            for suffix in ("", "-wal", "-shm", "-journal"):
                try:
                    os.unlink(temporary.name + suffix, dir_fd=directory)
                except FileNotFoundError:
                    pass
        os.close(directory)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-root", required=True, type=Path)
    parser.add_argument("--destination", required=True, type=Path)
    parser.add_argument("--hosts", type=int, default=2)
    parser.add_argument("--interval", type=float, default=30)
    parser.add_argument("--timeout", type=float, default=10)
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args(argv)
    if not 1 <= args.hosts <= 64:
        parser.error("hosts must be between 1 and 64")
    if not math.isfinite(args.interval) or not 1 <= args.interval <= 3600:
        parser.error("interval must be between 1 and 3600 seconds")
    if not math.isfinite(args.timeout) or not 0 < args.timeout <= 25:
        parser.error("timeout must be between zero and 25 seconds")
    if not args.source_root.is_absolute() or not args.destination.is_absolute():
        parser.error("source-root and destination must be absolute paths")
    stopping = threading.Event()
    signal.signal(signal.SIGTERM, lambda signum, frame: stopping.set())
    signal.signal(signal.SIGINT, lambda signum, frame: stopping.set())
    while not stopping.is_set():
        failed = False
        for host in range(1, args.hosts + 1):
            if stopping.is_set():
                break
            try:
                snapshot(
                    args.source_root / f"host-{host}" / "index.sqlite",
                    args.destination / f"host-{host}" / "index.sqlite",
                    args.timeout,
                    stopped=stopping,
                )
            except (OSError, ValueError, sqlite3.Error, SnapshotFailed):
                failed = True
                print(f"Host {host}: history snapshot failed; previous copy retained", flush=True)
        if args.once:
            return int(failed)
        stopping.wait(args.interval)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
