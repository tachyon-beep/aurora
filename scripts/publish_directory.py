"""Atomically publish a staged directory on the same Linux filesystem."""

import ctypes
import os
import sys
from pathlib import Path


def publish(source: Path, destination: Path) -> None:
    if not source.is_dir():
        raise ValueError(f"missing staged directory {source}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    if not os.path.lexists(destination):
        os.rename(source, destination)
        return
    if destination.is_symlink() or not destination.is_dir():
        raise ValueError(f"expected a directory at {destination}")
    # RENAME_EXCHANGE swaps the existing directory back to the staging path.
    rename = ctypes.CDLL(None, use_errno=True).renameat2
    if rename(-100, os.fsencode(source), -100, os.fsencode(destination), 2):
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))


if __name__ == "__main__":
    publish(Path(sys.argv[1]), Path(sys.argv[2]))
