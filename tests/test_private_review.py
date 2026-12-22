import io
import json
import os
import socket
import threading
import time
from types import SimpleNamespace

import pytest

import proxy
from review import editions, live, model, protocol, reviewer, samples
from review.server import Handler, UnixObserverServer, send_file


def test_private_transport_enforces_authority_and_read_only_auth(tmp_path):
    path = tmp_path / "http.sock"
    with UnixObserverServer(str(path), Handler) as server:
        assert path.stat().st_mode & 0o777 == 0o660
        server.behind_proxy = True
        server.auth = b"Basic fixture"
        server.authorities = {"observer.internal"}
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()

        def request(method="GET", auth="Basic fixture", host="observer.internal"):
            with socket.socket(socket.AF_UNIX) as sock:
                sock.settimeout(2)
                sock.connect(str(path))
                sock.sendall(
                    (
                        f"{method} / HTTP/1.1\r\nHost: {host}\r\nAuthorization: {auth}\r\n"
                        "X-Aurora-Peer: 192.168.1.5\r\n\r\n"
                    ).encode()
                )
                with sock.makefile("rb") as stream:
                    return stream.read()

        try:
            assert b" 403 " in request(host="unknown")
            assert b" 401 " in request(auth="")
            assert not server.failures
            assert b" 401 " in request(auth="Basic wrong")
            assert "192.168.1.5" in server.failures
            assert b" 200 " in request()
            assert b" 405 " in request(method="POST")
            assert request(method="HEAD").endswith(b"\r\n\r\n")
        finally:
            server.shutdown()
            thread.join(timeout=2)
    assert not path.exists()
    body = io.BytesIO()
    send_file(io.BytesIO(b"testextra"), body, 4)
    assert body.getvalue() == b"test"


def test_recorder_drain_does_not_lose_an_admitted_write_or_leak_permits(monkeypatch, tmp_path):
    monkeypatch.setattr(proxy, "TRANSCRIPT_DIR", str(tmp_path))
    proxy.recorder_heartbeat()
    assert (tmp_path / ".recorder-alive").is_file()
    permits = threading.BoundedSemaphore(proxy.MAX_CONNECTIONS)
    monkeypatch.setattr(proxy, "_connection_permits", permits)
    completed = []
    monkeypatch.setattr(proxy, "flush_transcripts", lambda: completed.append(True) or True)
    with permits:
        assert not proxy.drain_connections(timeout=0.01)
        assert not completed
    assert proxy.drain_connections(timeout=0.01)
    assert completed == [True]


def setup_review(root):
    inputs, outputs = root / "samples", root / "editions"
    inputs.mkdir()
    outputs.mkdir()
    secret = root / "key"
    secret.write_text("fixture")
    return reviewer.Reviewer("test", 1, inputs, outputs, secret)


def sampled_life():
    row = {
        "at": "2026-12-18",
        "speech": "Hello",
        "actions": [],
        "new": True,
        "reasoning": "",
        "error": False,
    }
    return {
        "number": 1,
        "status": "current",
        "turns": 1,
        "new_turns": 1,
        "failed_requests": 0,
        "tool_counts": {},
        "sample": [row],
    }


def write_sample(service, now, *, cursor=1, project="test"):
    base = {"version": protocol.VERSION, "run_id": project}
    protocol.publish(service.inputs / "heartbeat.json", base | {"at": now})
    life = sampled_life()
    windows = [{"agent": 1, "lives": [life], "coverage_notes": []}]
    protocol.publish(
        service.inputs / "sample.json",
        base | {"cutoff": now, "cursors": [cursor], "windows": windows},
    )


def test_interrupted_review_retains_last_good_edition_and_wont_repeat_after_restart(
    tmp_path, monkeypatch
):
    service = setup_review(tmp_path)
    calls = []

    def review(windows, key, cutoff, previous):
        assert key == "fixture"
        assert not service.tick(cutoff)
        calls.append(cutoff)
        if len(calls) == 2:
            raise InterruptedError
        return {"cutoff": cutoff, "headline": "A first edition"}

    monkeypatch.setattr(model, "compose_report", review)
    assert not service.tick(10)
    write_sample(service, 100)
    assert service.tick(100)
    service = reviewer.Reviewer("test", 1, service.inputs, service.outputs, service.secret)
    write_sample(service, 999, cursor=2)
    assert not service.tick(999)
    with pytest.raises(InterruptedError):
        service.tick(1000)
    write_sample(service, 1001, cursor=3)
    assert not service.tick(1001)
    for cursor in (1, 2):
        write_sample(service, 1901, cursor=cursor)
        assert not service.tick(1901)
    assert editions.read(service.outputs / "review.json")["report"]["cutoff"] == 100
    write_sample(service, 1902, cursor=3)
    assert service.tick(1902)
    assert calls == [100, 999, 1902]


@pytest.mark.parametrize(
    "condition",
    [
        "wrong_run",
        "stale",
        "stale_sample",
        "future",
        "missing_heartbeat",
        "no_key",
        "zero",
        "wrong_count",
        "bad_version",
        "no_samples",
    ],
)
def test_schedule_requires_fresh_matching_evidence(tmp_path, monkeypatch, condition):
    service = setup_review(tmp_path)
    monkeypatch.setattr(model, "compose_report", lambda *_: pytest.fail("paid request"))
    write_sample(service, 1000, project="different" if condition == "wrong_run" else "test")
    now = 1000
    path = service.inputs / "sample.json"
    data = protocol.read_json(path)
    if condition == "stale":
        now += 26
    elif condition == "stale_sample":
        data["cutoff"] = 600
    elif condition == "future":
        data["cutoff"] = 1001
    elif condition == "missing_heartbeat":
        (service.inputs / "heartbeat.json").unlink()
    elif condition == "no_key":
        service.secret.write_text("")
    elif condition == "zero":
        data["cursors"] = [0]
    elif condition == "wrong_count":
        data["windows"].append(data["windows"][0])
    elif condition == "bad_version":
        data["version"] = protocol.VERSION - 1
    elif condition == "no_samples":
        data["windows"][0]["lives"] = []
    protocol.publish(path, data)
    assert not service.tick(now)
    assert not (service.outputs / "attempt.json").exists()


def test_schedule_rejects_oversized_sample_and_corrupt_state(tmp_path, monkeypatch):
    service = setup_review(tmp_path)
    monkeypatch.setattr(model, "compose_report", lambda *_: pytest.fail("paid request"))
    write_sample(service, 1000)
    with (service.inputs / "sample.json").open("ab") as f:
        f.truncate(protocol.SAMPLE_BYTES + 1)
    with pytest.raises(ValueError, match="Oversized"):
        service.tick(1000)
    write_sample(service, 1000)
    (service.outputs / "attempt.json").write_text("{}")
    with pytest.raises(ValueError, match="schedule state"):
        service.tick(1000)


@pytest.mark.parametrize(
    "agent,recorder", [(False, False), (True, False), (False, True), (True, True)]
)
def test_only_live_pair_publishes_indexed_excerpts(tmp_path, monkeypatch, agent, recorder):
    service = setup_review(tmp_path)
    source = live.source_at(tmp_path, 1)
    source.transcripts.mkdir(parents=True)
    source.tombstones.mkdir(parents=True)
    entry = {
        "timestamp": "2026-11-01T00:00:00Z",
        "stream": "core",
        "request": {"messages": [], "tools": [{"name": "fixture"}]},
        "response": {
            "choices": [{"message": {"content": "Hello", "reasoning_content": "I will say hello"}}]
        },
    }
    source.live.write_text(json.dumps(entry) + "\n")
    if recorder:
        (source.transcripts / ".recorder-alive").touch()
    if not agent:
        os.utime(source.telemetry, (100, 100))
    env = {
        "AURORA_HOSTS": "1",
        "AURORA_RUN_ID": "test",
        "HOST1_LLM_MODEL": "a",
        "HOST1_REASONING_EFFORT": "high",
        "HOST1_STAGE_PUBLISH_BLOG": "1",
    }
    writer = samples.SampleWriter(service.inputs)
    store = live.LiveRecords(tmp_path, tmp_path / "index", env=env, samples=writer)
    monkeypatch.setattr(model, "review", lambda *_: pytest.fail("Observer must never call a model"))
    store.refresh()
    first = store.fleet()["agents"][0]
    assert ("stale" in first.get("error", "")) == (not agent or not recorder)
    store.get(1, "snapshot", {})
    path = service.inputs / "sample.json"
    assert path.exists() == (agent and recorder)
    assert (service.inputs / "heartbeat.json").exists() == (agent and recorder)
    if agent and recorder:
        message = protocol.read_json(path)
        assert protocol.validate_sample(message, "test", 1, time.time())
        assert message["windows"][0]["lives"][0]["sample"][0]["speech"] == "Hello"
        assert message["windows"][0]["lives"][0]["sample"][0]["reasoning"] == "I will say hello"
        (source.transcripts / ".recorder-alive").unlink()
        store.refresh()
        assert not (service.inputs / "heartbeat.json").exists()
        assert "stale" in store.fleet()["agents"][0]["error"]


@pytest.mark.parametrize(
    "patch",
    [
        {"unexpected": "extra"},
        {"speech": "x" * 601},
        {"reasoning": "x" * 1201},
        {"actions": [{"tool": "t", "arguments": "", "result": None}] * 5},
        {"actions": [{"tool": "t", "arguments": "", "result": "x" * 501}]},
        {"new": 1},
        {"error": 1},
        {"at": ""},
    ],
)
def test_only_bounded_review_fields_are_accepted(tmp_path, monkeypatch, patch):
    service = setup_review(tmp_path)
    monkeypatch.setattr(model, "compose_report", lambda *_: pytest.fail("unexpected review"))
    write_sample(service, 100)
    path = service.inputs / "sample.json"
    message = protocol.read_json(path)
    message["windows"][0]["lives"][0]["sample"][0].update(patch)
    protocol.publish(path, message)
    assert not service.tick(100)
    assert not (service.outputs / "attempt.json").exists()


def stub_fleet(count):
    runtimes = {
        n: SimpleNamespace(
            n=n,
            status={"status": "ok", "live_complete": True},
            indexer=SimpleNamespace(source=None),
        )
        for n in range(1, count + 1)
    }
    return SimpleNamespace(count=count, run_id="test", history=SimpleNamespace(runtimes=runtimes))


def test_drifting_sample_clock_after_observer_restart_keeps_review_on_time(tmp_path, monkeypatch):
    service = setup_review(tmp_path)
    calls = []

    def review(windows, key, cutoff, previous):
        calls.append(cutoff)
        return {"cutoff": cutoff}

    monkeypatch.setattr(model, "compose_report", review)
    monkeypatch.setattr(samples, "sources_active", lambda *args: True)
    monkeypatch.setattr(
        samples,
        "_window",
        lambda runtime, now, since, count: (
            {"agent": 1, "lives": [sampled_life()], "coverage_notes": []},
            int(now),
        ),
    )
    fleet = stub_fleet(1)
    writer = samples.SampleWriter(service.inputs)
    for now in range(1000, 1906, 5):
        if now == 1375:
            writer = samples.SampleWriter(service.inputs)
        writer._publish(fleet, now)
        assert service.tick(now) == (now in {1000, 1900})
    assert len(calls) == 2 and calls[0] == 1000
    assert 1900 - samples.SAMPLE_INTERVAL <= calls[1] <= 1900


def test_the_next_edition_reads_mostly_new_turns_and_receives_the_last_report(
    tmp_path, monkeypatch
):
    service = setup_review(tmp_path)
    source = live.source_at(tmp_path, 1)
    source.transcripts.mkdir(parents=True)
    source.tombstones.mkdir(parents=True)
    messages, lines = [{"role": "user", "content": "Begin."}], []
    for n in range(60):
        call = {"id": f"c{n}", "function": {"name": "run_command", "arguments": f'{{"n": {n}}}'}}
        reply = {"role": "assistant", "content": "", "tool_calls": [call]}
        row = {
            "timestamp": f"2026-11-01T00:{n:02d}:00Z",
            "stream": "core",
            "request": {"messages": list(messages), "tools": [{"name": "run_command"}]},
            "response": {"choices": [{"message": reply | {"reasoning_content": f"Aim {n}"}}]},
        }
        lines.append(json.dumps(row) + "\n")
        messages += [reply, {"role": "tool", "tool_call_id": f"c{n}", "content": f"result {n}"}]
    source.live.write_text("".join(lines))
    records = live.Records(
        tmp_path, tmp_path / "index", 1, source_factory=lambda n: live.source_at(tmp_path, n)
    )
    records.prepare()
    runtime = records.runtimes[1]
    now = time.time()
    first, cursor = samples._window(runtime, now)
    (life,) = first["lives"]
    assert len(life["sample"]) == 24 and life["new_turns"] == 60
    assert life["sample"][5]["reasoning"].startswith("Aim ")
    number = life["sample"][5]["reasoning"].split()[1]
    assert life["sample"][5]["actions"][0]["result"] == f"result {number}"

    since = live.data.parse_epoch("2026-11-01T00:49:00Z")
    (life,) = samples._window(runtime, now, since)[0]["lives"]
    assert life["new_turns"] == 10
    assert [row["new"] for row in life["sample"]] == [False] * 14 + [True] * 10
    (life,) = samples._window(runtime, now, now)[0]["lives"]
    assert life["new_turns"] == 0 and len(life["sample"]) == protocol.REPORTED_TURNS

    message = {"version": protocol.VERSION, "run_id": "test", "cutoff": now}
    message |= {"windows": [first], "cursors": [cursor]}
    assert protocol.validate_sample(message, "test", 1, now)
    editions.publish(service.outputs / "review.json", {"cutoff": since, "run_id": "test"})
    writer = samples.SampleWriter(service.inputs, service.outputs / "review.json")
    assert writer._last_cutoff("test") == since and writer._last_cutoff("other") is None
    assert service._last_edition(service.outputs / "review.json")["cutoff"] == since


def test_failed_slot_does_not_hold_the_first_edition_forever(tmp_path, monkeypatch):
    service = setup_review(tmp_path)
    writer = samples.SampleWriter(service.inputs)
    fleet = stub_fleet(2)

    def window(runtime, now, since, count):
        if runtime.n == 1:
            raise LookupError("rotating")
        return {"agent": runtime.n, "lives": [sampled_life()], "coverage_notes": []}, 1

    monkeypatch.setattr(samples, "_window", window)
    monkeypatch.setattr(samples, "sources_active", lambda *args: True)
    writer._publish(fleet, 1000)
    path = service.inputs / "sample.json"
    assert not path.exists()
    writer._publish(fleet, 1000 + samples.STARTUP_GRACE)
    result = protocol.read_json(path)
    assert result["cursors"] == [0, 1]
    assert result["windows"][0]["coverage_notes"]
    assert result["windows"][1]["lives"] == [sampled_life()]


def test_stopping_observer_removes_socket_and_reviewer_heartbeat(tmp_path):
    import subprocess
    import sys
    import tempfile
    from pathlib import Path

    source = live.source_at(tmp_path, 1)
    source.transcripts.mkdir(parents=True)
    source.tombstones.mkdir(parents=True)
    (source.transcripts / ".recorder-alive").touch()
    outputs = tmp_path / "samples"
    outputs.mkdir()
    pulse = outputs / "heartbeat.json"
    password = tmp_path / "login"
    password.write_text("fixture")
    env = {
        "AURORA_HOSTS": "1",
        "AURORA_RUN_ID": "verify-stop",
        "HOST1_LLM_MODEL": "stub",
        "HOST1_REASONING_EFFORT": "high",
        "HOST1_STAGE_PUBLISH_BLOG": "1",
    }
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "private.sock"
        child = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "review.server",
                "--live",
                "--socket",
                path,
                "--password-file",
                password,
                "--samples",
                outputs,
                "--state",
                tmp_path / "state",
                "--evidence",
                tmp_path,
            ],
            env=env,
        )
        try:
            until = time.monotonic() + 10
            while time.monotonic() < until and child.poll() is None:
                if path.is_socket() and pulse.is_file():
                    break
                time.sleep(0.05)
            assert path.is_socket() and pulse.is_file()
            child.terminate()
            assert child.wait(timeout=8) == 0
            assert not path.exists() and not pulse.exists()
        finally:
            if child.poll() is None:
                child.kill()
                child.wait(timeout=5)


def test_six_hour_review_interval_uses_last_persisted_attempt(tmp_path, monkeypatch):
    service = setup_review(tmp_path)
    monkeypatch.setattr(protocol, "INTERVAL", 6 * 3600)
    monkeypatch.setattr(
        model, "compose_report", lambda windows, key, cutoff, previous: {"cutoff": cutoff}
    )
    write_sample(service, 100)
    assert service.tick(100)
    due = 100 + 6 * 3600
    write_sample(service, due - 1, cursor=2)
    restarted = reviewer.Reviewer("test", 1, service.inputs, service.outputs, service.secret)
    assert not restarted.tick(due - 1)
    assert restarted.tick(due)


@pytest.mark.parametrize("stopped_early", [False, True])
def test_the_reviewer_waits_ten_minutes_after_it_starts(monkeypatch, stopped_early):
    events = []

    class Stop:
        stopped = False

        def is_set(self):
            return self.stopped

        def wait(self, seconds):
            events.append(seconds)
            self.stopped = stopped_early or len(events) > 2

        set = is_set

    monkeypatch.setenv("AURORA_RUN_ID", "test")
    monkeypatch.setenv("AURORA_HOSTS", "1")
    monkeypatch.setattr(reviewer.threading, "Event", Stop)
    monkeypatch.setattr(reviewer.signal, "signal", lambda *args: None)
    monkeypatch.setattr(reviewer.Reviewer, "tick", lambda self: events.append("tick"))
    reviewer.main()
    assert events == ([600] if stopped_early else [600, "tick", 5])
