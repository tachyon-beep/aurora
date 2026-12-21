"""Export only the public roster and exact boundary times for a frozen copy."""

import json
import os
from pathlib import Path

from aurora_history.sources import tombstone_file
from review.live import roster, source_at


def describe(evidence, env):
    run_id, agents = roster(env)
    for agent in agents:
        source = source_at(evidence, agent["agent"])
        times = {}
        for note in source.list_tombstones() or ():
            path = tombstone_file(source.tombstones, note.label)
            if path.is_file(follow_symlinks=False):
                times[note.label] = path.stat(follow_symlinks=False).st_mtime_ns
        agent["tombstone_mtimes_ns"] = times
    return {"run_id": run_id, "agents": agents}


if __name__ == "__main__":
    print(json.dumps(describe(Path("/evidence"), os.environ)))
