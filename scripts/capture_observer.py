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

from review import editions
from scripts import overview


def docker(*args):
    return subprocess.check_output(["docker", *args], text=True).strip()


def copy_tree(container, mount, destination):
    destination.mkdir(parents=True)
    subprocess.run(["docker", "cp", f"{container}:/{mount}/.", str(destination)], check=True)


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=True), encoding="utf-8")


def capture(destination):
    work = docker("compose", "ps", "-aq", "agent")
    if not work:
        raise ValueError("The Compose experiment has no agent container")
    fmt = '{{index .Config.Labels "com.docker.compose.project"}} {{.State.Paused}} {{.Image}}'
    project, paused, image = docker("inspect", "--format", fmt, work).split()
    if paused != "true":
        raise ValueError("The agent must be frozen with docker compose pause agent before capture")
    if not re.fullmatch("[a-z0-9][a-z0-9_-]*", project):
        raise ValueError("Invalid Compose project name")
    running = set(docker("compose", "ps", "--services", "--status", "running").splitlines())
    if any(name.startswith("recorder") for name in running):
        raise ValueError("Stop all model recorders before capturing their transcripts")
    count = overview.host_count()
    if destination.exists():
        raise FileExistsError(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    temp = Path(tempfile.mkdtemp(prefix=destination.name + ".partial-", dir=destination.parent))
    workspaces = temp / "workspaces"
    workspaces.mkdir()

    def save_agent(n):
        suffix = "" if n == 1 else f"_{n}"
        stage = docker("compose", "ps", "-q", "stage" + suffix)
        observation = overview.fetch(n)
        if not observation["up"]:
            raise RuntimeError(f"Agent {n} stage unavailable")
        here = temp / f"agent-{n}"
        here.mkdir()
        write_json(here / "stage.json", observation["data"])
        for mount, folder in (
            ("telemetry", "telemetry"),
            ("transcripts", "transcripts"),
            ("stage-state", "stage_state"),
        ):
            copy_tree(stage, mount, here / folder)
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
        publish = overview._env(f"HOST{n}_STAGE_PUBLISH_BLOG") or overview._env(
            "STAGE_PUBLISH_BLOG", "1"
        )
        return {
            "agent": n,
            "model": overview.configured_model(n),
            "effort": overview.configured_effort(n),
            "stage": observation["data"],
            "blog_enabled": publish.lower() not in {"0", "no", "off", "false"},
        }

    started = time.time()
    with ThreadPoolExecutor(max_workers=min(3, count)) as pool:
        rows = list(pool.map(save_agent, range(1, count + 1)))
    for service, mount in (("stage", "diode"), ("stage", "sense"), ("video", "video")):
        copy_tree(docker("compose", "ps", "-q", service), mount, temp / "shared" / mount)
    state = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
    cache = state / "aurora-observer" / "live" / project / "review.json"
    if cache.is_file():
        editions.copy_to(cache, temp / "review.json")
    write_json(
        temp / "fleet.json",
        {"mode": "paused", "captured_at": started, "project": project, "agents": rows},
    )
    temp.rename(destination)
    return destination


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path, help="New snapshot directory on the data drive")
    args = parser.parse_args()
    os.umask(0o077)
    print(capture(args.destination.resolve()))


if __name__ == "__main__":
    main()
