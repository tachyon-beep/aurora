"""Capture a frozen Aurora run for the read-only observer on the operator's host."""

import argparse
import json
import os
import re
import subprocess
import sys
import tarfile
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

if __package__ in (None, ""):  # Invoked as python scripts/capture_observer.py.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from aurora_history.sources import TOMBSTONE_PATTERN, tombstone_file
from review import editions, residents
from review.live import LiveRecords


def docker(*args):
    return subprocess.check_output(["docker", *args], text=True).strip()


def copy_tree(container, mount, destination):
    destination.mkdir(parents=True)
    subprocess.run(["docker", "cp", f"{container}:/{mount}/.", str(destination)], check=True)


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=True), encoding="utf-8")


def restore_times(root, times):
    """docker cp can round boundaries down to whole seconds. Restore the exact source times."""
    folder = root / "telemetry/work/tombstones"
    if times and (folder.is_symlink() or folder.parent.is_symlink()):
        raise ValueError("Invalid handoff directory")
    for name, stamp in times.items():
        path = tombstone_file(folder, name)
        if (
            not TOMBSTONE_PATTERN.fullmatch(name)
            or Path(name).name != name
            or type(stamp) is not int
            or (folder / name).is_symlink()
            or not path.is_file(follow_symlinks=False)
        ):
            raise ValueError("Invalid handoff metadata")
        os.utime(path, ns=(stamp, stamp), follow_symlinks=False)
        if path.stat().st_mtime_ns != stamp:
            raise ValueError("Snapshot storage cannot preserve boundary timestamps")


def _freeze():
    services = docker("compose", "ps", "--services", "--status", "running").splitlines()
    if "agent" in services:
        docker("compose", "pause", "agent")
    jobs = [name for name in services if name.startswith("recorder") or name == "reviewer"]
    if jobs:
        docker("compose", "stop", *jobs)
    media = [name for name in services if name in ("diode", "sense", "video")]
    if media:
        docker("compose", "pause", *media)


def _manifest(project):
    exported = json.loads(
        docker("compose", "exec", "-T", "observer", "python", "-B", "-m", "review.export")
    )
    agents = exported["agents"]
    if (
        exported["run_id"] != project
        or not 1 <= len(agents) <= 20
        or [agent["agent"] for agent in agents] != list(range(1, len(agents) + 1))
    ):
        raise ValueError("Unexpected observer run or agents")
    for n in range(1, len(agents) + 1):
        service = "recorder" if n == 1 else f"recorder_{n}"
        cid = docker("compose", "ps", "-aq", service)
        if (
            not cid
            or docker("inspect", "--format", "{{.State.Status}} {{.State.ExitCode}}", cid)
            != "exited 0"
        ):
            raise ValueError(f"{service} did not finish a clean drain")
    return agents


def _projection(temp, project, agents):
    env = {"AURORA_RUN_ID": project, "AURORA_HOSTS": str(len(agents))}
    for row in agents:
        prefix = f"HOST{row['agent']}_"
        env[prefix + "LLM_MODEL"] = row["model"] or ""
        env[prefix + "REASONING_EFFORT"] = row["effort"]
        env[prefix + "STAGE_PUBLISH_BLOG"] = str(int(row["blog_enabled"]))
    # Reindex the exact copy after the writers stop, independently of the poller's last cycle.
    with tempfile.TemporaryDirectory(dir=temp) as state:
        records = LiveRecords(temp, state, env=env)
        records.refresh()
        for row, observed in zip(agents, records.fleet()["agents"], strict=True):
            n = row["agent"]
            if not observed.get("index_complete"):
                raise RuntimeError(f"Agent {n} history could not be fully indexed")
            row.update(
                stage=observed["stage"],
                indexed_entries=records.history.runtimes[n].status["cache_cursor"],
            )
            write_json(temp / f"agent-{n}/stage.json", row["stage"])


def capture(destination, *, freeze=False):
    if destination.exists():
        raise FileExistsError(destination)
    work = docker("compose", "ps", "-aq", "agent")
    if not work:
        raise ValueError("The Compose experiment has no agent container")
    if freeze:
        _freeze()
    fmt = '{{index .Config.Labels "com.docker.compose.project"}} {{.State.Paused}} {{.Image}}'
    project, paused, image = docker("inspect", "--format", fmt, work).split()
    if paused != "true":
        raise ValueError("The agent must be frozen before capture. Use --freeze")
    if not re.fullmatch("[a-z0-9][a-z0-9_-]*", project):
        raise ValueError("Invalid Compose project name")
    running = set(docker("compose", "ps", "--services", "--status", "running").splitlines())
    if any(name.startswith("recorder") or name == "reviewer" for name in running):
        raise ValueError("Stop all model recorders and the reviewer before capture")
    observer = docker("compose", "ps", "-q", "observer")
    if not observer:
        raise ValueError("Leave the observer running during capture")
    agents = _manifest(project)
    count = len(agents)
    destination.parent.mkdir(parents=True, exist_ok=True)
    temp = Path(tempfile.mkdtemp(prefix=destination.name + ".partial-", dir=destination.parent))
    workspaces = temp / "workspaces"
    workspaces.mkdir()

    def save_agent(row):
        n = row["agent"]
        here = temp / f"agent-{n}"
        for folder in ("telemetry", "transcripts"):
            copy_tree(observer, f"evidence/agent-{n}/{folder}", here / folder)
        restore_times(here, row["tombstone_mtimes_ns"])
        mount = "work" if n == 1 else f"work{n}"
        # The work trees are tmpfs. A stopped container has already lost them and docker cp
        # on a frozen container can read the empty underlying directory. Read the mounted tree
        # through the frozen PID namespace as the same unprivileged container user.
        archive = workspaces / f"{mount}.tar"
        with archive.open("xb") as stream:
            subprocess.run(
                [
                    "docker",
                    "run",
                    "--rm",
                    "--network",
                    "none",
                    "--read-only",
                    "--cap-drop",
                    "ALL",
                    "--security-opt",
                    "no-new-privileges",
                    "--user",
                    "65532:65532",
                    "--pid=container:" + work,
                    "--entrypoint",
                    "/bin/tar",
                    image,
                    "--format=pax",
                    "--one-file-system",
                    "-C",
                    f"/proc/1/root/{mount}",
                    "-cf",
                    "-",
                    ".",
                ],
                stdout=stream,
                check=True,
            )
        with tarfile.open(archive) as tar:
            names = {p.name.removeprefix("./") for p in tar}
            if not {"agent.py", "watchdog.py", "chassis.py"} <= names:
                raise ValueError(f"Agent {n} workspace was incomplete")

    started = time.time()
    with ThreadPoolExecutor(max_workers=min(3, count)) as pool:
        list(pool.map(save_agent, agents))
    for mount in ("diode", "sense"):
        copy_tree(observer, "evidence/shared/" + mount, temp / "shared" / mount)
    copy_tree(docker("compose", "ps", "-aq", "video"), "video", temp / "shared/video")
    with tempfile.TemporaryDirectory(dir=temp) as staging:
        folder = Path(staging) / "editions"
        copy_tree(observer, "editions", folder)
        latest = folder / "review.json"
        if latest.is_file(follow_symlinks=False):
            editions.copy_to(latest, temp / "review.json")
        residents.copy_to(residents.folder(latest), temp / "residents")
    _projection(temp, project, agents)
    write_json(
        temp / "fleet.json",
        {
            "mode": "paused",
            "captured_at": started,
            "project": project,
            "run_id": project,
            "agents": agents,
        },
    )
    temp.rename(destination)
    return destination


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path, help="New snapshot directory on the data drive")
    parser.add_argument(
        "--freeze",
        action="store_true",
        help="Pause the agents and media, drain recorders and stop the reviewer",
    )
    args = parser.parse_args()
    os.umask(0o077)
    print(capture(args.destination.resolve(), freeze=args.freeze))


if __name__ == "__main__":
    main()
