"""Whether the live observer answers and still completes its passes over the evidence."""

import os
import socket
import sys
import time
from pathlib import Path

# A pass runs every few seconds. Indexing a long backlog can take a minute.
MAX_AGE = 180


def marker(state_dir, run_id):
    """A file touched after each complete pass. It is absent until the first one ends."""
    return Path(state_dir) / run_id / "observed"


def stalled(path, now=None):
    try:
        observed = path.stat().st_mtime
    except FileNotFoundError:
        return False
    return (time.time() if now is None else now) - observed > MAX_AGE


def main():
    with socket.socket(socket.AF_UNIX) as s:
        s.settimeout(2)
        s.connect("/run/observer/http.sock")
    if stalled(marker("/index", os.environ["AURORA_RUN_ID"])):
        sys.exit("The observer has stopped reading the evidence")


if __name__ == "__main__":
    main()
