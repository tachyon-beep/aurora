import io
import json
import tarfile
from pathlib import Path

import pytest

from scripts import capture_observer as capture


def test_capture_requires_frozen_agent_and_stopped_recorders(tmp_path, monkeypatch):
    monkeypatch.setattr(
        capture, "docker", lambda *args: "run false image" if args[0] == "inspect" else "container"
    )
    with pytest.raises(ValueError, match="frozen"):
        capture.capture(tmp_path / "out")

    def docker(*args):
        if args[0] == "inspect":
            return "run true image"
        if "--services" in args:
            return "stage\nrecorder_2"
        return "container"

    monkeypatch.setattr(capture, "docker", docker)
    with pytest.raises(ValueError, match="recorders"):
        capture.capture(tmp_path / "out")
    assert not (tmp_path / "out").exists()


def test_capture_publishes_all_three_hosts_and_shared_media_atomically(tmp_path, monkeypatch):
    def docker(*args):
        if args[0] == "inspect":
            return "run true sha256:image"
        if "--services" in args:
            return "stage\nvideo"
        return "id-" + args[-1]

    def run(args, **kwargs):
        if args[1] == "cp":
            (Path(args[-1]) / "sentinel").write_text(args[-2])
        else:
            assert "--read-only" in args and "none" in args and "ALL" in args
            with tarfile.open(fileobj=kwargs["stdout"], mode="w") as tar:
                for name in ("agent.py", "chassis.py", "watchdog.py"):
                    item = tarfile.TarInfo(name)
                    tar.addfile(item, io.BytesIO(b""))

    monkeypatch.setattr(capture, "docker", docker)
    monkeypatch.setattr(capture.subprocess, "run", run)
    monkeypatch.setattr(capture.overview, "host_count", lambda: 3)
    monkeypatch.setattr(capture.overview, "configured_model", lambda n: "test")
    monkeypatch.setattr(
        capture.overview,
        "_env",
        lambda key, default="": "off" if key == "HOST3_STAGE_PUBLISH_BLOG" else default,
    )
    monkeypatch.setattr(capture.overview, "fetch", lambda n: {"up": True, "data": {"host": n}})
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    cache = tmp_path / "state/aurora-observer/live/run/review.json"
    capture.editions.publish(cache, {"cutoff": 100})
    capture.editions.publish(cache, {"cutoff": 200})
    monkeypatch.setattr(capture.overview, "configured_effort", lambda n: "medium")
    destination = tmp_path / "snapshot"
    capture.capture(destination)
    fleet = json.loads((destination / "fleet.json").read_text())
    assert capture.editions.read(destination / "review.json")["editions"] == [
        "100000000",
        "200000000",
    ]
    assert fleet["agents"][0]["effort"] == "medium"
    assert [r["stage"]["host"] for r in fleet["agents"]] == [1, 2, 3]
    assert [r["blog_enabled"] for r in fleet["agents"]] == [True, True, False]
    assert (destination / "agent-3/transcripts/sentinel").read_text() == "id-stage_3:/transcripts/."
    assert (destination / "workspaces/work3.tar").is_file()
    assert (destination / "shared/sense/sentinel").is_file()
    assert not list(tmp_path.glob("*.partial-*"))
    with pytest.raises(FileExistsError):
        capture.capture(destination)
