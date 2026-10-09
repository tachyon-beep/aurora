"""Copy regular kern scores from one extracted repository without following links."""

import argparse
import os
import shutil
import stat
import tempfile
from pathlib import Path


DIRECTORY_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
FILE_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK


def _copy_directory(source_fd: int, destination: Path) -> None:
    with os.scandir(source_fd) as entries:
        for entry in entries:
            if entry.is_dir(follow_symlinks=False):
                child_fd = os.open(entry.name, DIRECTORY_FLAGS, dir_fd=source_fd)
                try:
                    child = destination / entry.name
                    child.mkdir(mode=0o755)
                    child.chmod(0o755)
                    _copy_directory(child_fd, child)
                finally:
                    os.close(child_fd)
            elif entry.name.endswith(".krn") and entry.is_file(follow_symlinks=False):
                score_fd = os.open(entry.name, FILE_FLAGS, dir_fd=source_fd)
                with os.fdopen(score_fd, "rb") as score:
                    if not stat.S_ISREG(os.fstat(score.fileno()).st_mode):
                        raise ValueError("score is not a regular file")
                    output = destination / entry.name
                    with output.open("xb") as target:
                        shutil.copyfileobj(score, target)
                    output.chmod(0o644)


def copy_scores(extracted: Path, destination: Path) -> None:
    """Publish a complete score directory from one real archive root.

    Directory and score descriptors never follow symlinks. A private output
    directory keeps an interrupted or rejected import from becoming a cache hit.
    """
    if destination.exists() or destination.is_symlink():
        raise FileExistsError(destination)
    extraction_fd = os.open(extracted, DIRECTORY_FLAGS)
    try:
        roots = os.listdir(extraction_fd)
        if len(roots) != 1:
            raise ValueError("expected one extracted repository directory")
        repository_fd = os.open(roots[0], DIRECTORY_FLAGS, dir_fd=extraction_fd)
        try:
            with tempfile.TemporaryDirectory(
                prefix=f".{destination.name}-", dir=destination.parent
            ) as temporary:
                staging = Path(temporary)
                _copy_directory(repository_fd, staging)
                staging.chmod(0o755)
                os.rename(staging, destination)
        finally:
            os.close(repository_fd)
    finally:
        os.close(extraction_fd)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("extracted", type=Path)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    copy_scores(args.extracted, args.destination)


if __name__ == "__main__":
    main()
