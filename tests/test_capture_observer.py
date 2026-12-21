import io
import json
import os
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
    agents = [
        {
            "agent": n,
            "model": "test",
            "effort": "medium",
            "blog_enabled": n != 3,
            "tombstone_mtimes_ns": {"incarnation-1.txt": 1793491200789123456},
        }
        for n in (1, 2, 3)
    ]

    def docker(*args):
        if args[0] == "inspect":
            if "ExitCode" in args[2]:
                return "exited 0"
            return "run true sha256:image"
        if "review.export" in args:
            return json.dumps({"run_id": "run", "agents": agents})
        if "--services" in args:
            return "observer\ngateway"
        return "id-" + args[-1]

    def run(args, **kwargs):
        if args[1] == "cp":
            folder = Path(args[-1])
            (folder / "sentinel").write_text(args[-2])
            if folder.name == "telemetry":
                tombs = folder / "work/tombstones"
                tombs.mkdir(parents=True)
                (tombs / "incarnation-1.txt").write_text("handoff")
            if folder.name == "transcripts":
                (folder / "agent_life_transcript.jsonl").write_text(
                    '{"timestamp":"2026-11-01T00:00:00.400000Z","stream":"core",'
                    '"request":{"messages":[]},"response":{}}\n'
                )
            if folder.name == "editions":
                capture.editions.publish(folder / "review.json", {"cutoff": 100})
                capture.editions.publish(folder / "review.json", {"cutoff": 200})
                (folder / "attempt.json").write_text("private")
        else:
            assert "--read-only" in args and "none" in args and "ALL" in args
            assert "--format=pax" in args
            with tarfile.open(fileobj=kwargs["stdout"], mode="w") as tar:
                for name in ("agent.py", "chassis.py", "watchdog.py"):
                    item = tarfile.TarInfo(name)
                    tar.addfile(item, io.BytesIO(b""))

    monkeypatch.setattr(capture, "docker", docker)
    monkeypatch.setattr(capture.subprocess, "run", run)
    destination = tmp_path / "snapshot"
    capture.capture(destination)
    fleet = json.loads((destination / "fleet.json").read_text())
    assert capture.editions.read(destination / "review.json")["editions"] == [
        "100000000",
        "200000000",
    ]
    assert not list(destination.rglob("attempt.json"))
    assert fleet["agents"][0]["effort"] == "medium"
    assert [r["indexed_entries"] for r in fleet["agents"]] == [1, 1, 1]
    assert [r["blog_enabled"] for r in fleet["agents"]] == [True, True, False]
    assert (
        destination / "agent-3/transcripts/sentinel"
    ).read_text() == "id-observer:/evidence/agent-3/transcripts/."
    assert (destination / "workspaces/work3.tar").is_file()
    assert (destination / "shared/sense/sentinel").is_file()
    assert (
        destination / "agent-3/telemetry/work/tombstones/incarnation-1.txt"
    ).stat().st_mtime_ns == 1793491200789123456
    assert not list(tmp_path.glob("*.partial-*"))
    with pytest.raises(FileExistsError):
        capture.capture(destination, freeze=True)


def test_capture_refuses_crashed_or_forced_recorder(monkeypatch):
    def docker(*args):
        if "review.export" in args:
            return '{"run_id":"test","agents":[{"agent":1}]}'
        if args[0] == "inspect":
            return "exited 137"
        return "container"

    monkeypatch.setattr(capture, "docker", docker)
    with pytest.raises(ValueError, match="clean drain"):
        capture._manifest("test")


def test_freeze_pauses_before_stopping_the_recorders_and_reviewer(monkeypatch):
    calls = []

    def docker(*args):
        if "ps" in args:
            return "diode\nobserver\nvideo\nagent\nrecorder\nreviewer\nrecorder_2\nsense"
        calls.append(args)

    monkeypatch.setattr(capture, "docker", docker)
    capture._freeze()
    assert calls == [
        ("compose", "pause", "agent"),
        ("compose", "stop", "recorder", "reviewer", "recorder_2"),
        ("compose", "pause", "diode", "video", "sense"),
    ]


def test_export_keeps_subsecond_times_and_rejects_linked_notes(tmp_path):
    from review.export import describe

    env = {
        "AURORA_RUN_ID": "run",
        "AURORA_HOSTS": "1",
        "HOST1_LLM_MODEL": "example",
        "HOST1_REASONING_EFFORT": "medium",
        "HOST1_STAGE_PUBLISH_BLOG": "1",
        "SECRET": "private",
    }
    root = tmp_path / "agent-1"
    tombs = root / "telemetry/work/tombstones"
    tombs.mkdir(parents=True)
    note = tombs / "incarnation-1.txt"
    note.write_text("one")
    (tombs / "incarnation-2.txt").symlink_to(note)
    folder = tombs / "session-20261222_100000_000000-7"
    folder.mkdir()
    (folder / "message.txt").write_text("two")
    os.utime(folder / "message.txt", ns=(5, 1797849151123456789))
    (tombs / "session-20261222_100000_000000-8").symlink_to(folder)
    output = describe(tmp_path, env)
    assert "private" not in json.dumps(output)
    assert output["agents"][0]["tombstone_mtimes_ns"] == {
        note.name: note.stat().st_mtime_ns,
        folder.name: 1797849151123456789,
    }
    capture.restore_times(root, {folder.name: 1797849151000000001})
    assert (folder / "message.txt").stat().st_mtime_ns == 1797849151000000001
    with pytest.raises(ValueError):
        capture.restore_times(root, {"session-20261222_100000_000000-8": 1})
    with pytest.raises(ValueError):
        capture.restore_times(root, {"incarnation-2.txt": 1})
    with pytest.raises(ValueError):
        capture.restore_times(root, {"incarnation-path/../incarnation-1.txt": 1})
