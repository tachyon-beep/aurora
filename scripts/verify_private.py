"""Integration checks for the verifier's disposable, credential-free project only."""

import base64
import http.client
import json
import os
import ssl
import subprocess
import sys
import tempfile
import time
from pathlib import Path


def compose(*args):
    return subprocess.check_output(["docker", "compose", *args], text=True).strip()


def mounts(count):
    ids = compose("ps", "-q").splitlines()
    assert len(ids) == count + 8, "unexpected service count"
    containers = json.loads(subprocess.check_output(["docker", "inspect", *ids]))
    services = {c["Config"]["Labels"]["com.docker.compose.service"]: c for c in containers}
    expected = {"agent", "observer", "reviewer", "gateway", "sense", "video", "recorder"}
    expected |= {"diode", "diode_net"}
    assert set(services) == expected | {f"recorder_{n}" for n in range(2, count + 1)}
    for folder, owner in (("diode_call", "diode"), ("video_call", "video")):
        holders = {
            name: mount["RW"]
            for name, container in services.items()
            for mount in container["Mounts"]
            if Path(mount["Source"]).name == folder
        }
        recorders = {name: False for name in services if name.startswith("recorder")}
        assert holders == {owner: True, **recorders}, holders
    for name, container in services.items():
        host = container["HostConfig"]
        assert host["ReadonlyRootfs"] and host["CapDrop"] == ["ALL"], name
        assert host["CapAdd"] in (None, []) or name == "diode_net", name
        assert any("no-new-privileges" in item for item in host["SecurityOpt"]), name
        if name != "gateway":
            assert not host["PortBindings"], name
        else:
            bindings = host["PortBindings"]
            assert set(bindings) == {"8088/tcp", "8089/tcp"}
            assert all(len(b) == 1 and b[0]["HostIp"] == "127.0.0.1" for b in bindings.values())
        if name in ("agent", "observer", "sense", "video"):
            assert host["NetworkMode"] == "none", name
        paths = {m["Destination"]: m["RW"] for m in container["Mounts"] if m["Type"] != "tmpfs"}
        assert "/var/run/docker.sock" not in paths
        if name == "observer":
            assert paths == {
                "/index": True,
                "/samples": True,
                "/editions": False,
                "/run/observer": True,
                "/run/secrets/observer_password": False,
                "/evidence/shared/diode": False,
                "/evidence/shared/press": False,
                "/evidence/shared/sense": False,
                **{
                    f"/evidence/agent-{n}/{folder}": False
                    for n in range(1, count + 1)
                    for folder in ("telemetry", "transcripts")
                },
            }, paths
        elif name == "gateway":
            assert paths == {"/data": True, "/run/observer": False}, paths
        elif name == "reviewer":
            assert paths == {
                "/editions": True,
                "/samples": False,
                "/run/secrets/review_key": False,
            }, paths
        else:
            assert not any(
                path.startswith(("/run/secrets", "/evidence", "/run/observer")) for path in paths
            )
        if name in ("gateway", "observer", "reviewer"):
            assert not any(
                "API_KEY=" in item or "CONSOLE_TOKEN=" in item
                for item in container["Config"]["Env"]
            )
        if name.startswith("recorder"):
            assert paths == {"/transcripts": True, "/llm/console": False, "/llm/sock": True}
    compose(
        "exec",
        "-T",
        "recorder",
        "sh",
        "-ec",
        "test ! -e /garden && test ! -e /opt/agent && ! command -v gcc "
        "&& test -f /opt/recorder/proxy.py && test -f /opt/recorder/recorder_anthropic.py",
    )
    compose(
        "exec",
        "-T",
        "observer",
        "sh",
        "-ec",
        "test -S /run/observer/http.sock && test ! -e /opt/observer/review/model.py",
    )
    compose(
        "exec",
        "-T",
        "reviewer",
        "sh",
        "-ec",
        "test ! -s /run/secrets/review_key && test ! -e /editions/attempt.json",
    )


def offline_reviewer(count):
    """Exercise the packaged worker against a real observer sample with no network."""
    inputs = Path(os.environ["AURORA_VOLUMES_DIR"]) / "review_samples/data"
    image = compose("images", "-q", "reviewer")
    subprocess.run(
        [
            "docker",
            "run",
            "--rm",
            "-i",
            "--network",
            "none",
            "--read-only",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--tmpfs",
            "/tmp:size=32m,mode=1777,noexec,nosuid,nodev",
            "--mount",
            f"type=bind,src={inputs},dst=/samples,readonly",
            "--entrypoint",
            "python",
            image,
            "-B",
            "-",
            os.environ["COMPOSE_PROJECT_NAME"],
            str(count),
        ],
        check=True,
        text=True,
        input="""
import sys, time
from pathlib import Path
from review import editions, model, protocol, reviewer

run, count = sys.argv[1], int(sys.argv[2])
for _ in range(45):
    try:
        sample = protocol.read_json(Path("/samples/sample.json"), protocol.SAMPLE_BYTES)
        pulse = protocol.read_json(Path("/samples/heartbeat.json"))
    except FileNotFoundError:
        time.sleep(2)
        continue
    now = time.time()
    if (protocol.validate_sample(sample,run,count,now) and all(sample["cursors"])
            and pulse["run_id"] == run and protocol.fresh(pulse["at"],now,protocol.HEARTBEAT_AGE)):
        break
    time.sleep(2)
else:
    raise AssertionError("The packaged observer produced no fresh full-fleet sample")

root = Path("/tmp")
key = root / "key"
key.write_text("offline")
calls = []
def stub(windows, credential, cutoff, previous=None):
    assert len(windows) == count and credential == "offline"
    calls.append(cutoff)
    if len(calls) > 1:
        raise InterruptedError
    return {"cutoff":cutoff,"headline":"Verification edition"}

model.compose_report = stub
def worker():
    return reviewer.Reviewer(run,count,root,root,key)

def evidence(stamp, cursors):
    protocol.publish(root/"sample.json",sample | {"cutoff":stamp, "cursors":cursors},protocol.SAMPLE_BYTES)
    protocol.publish(root/"heartbeat.json",pulse | {"at":stamp})

evidence(now, sample["cursors"])
assert worker().tick(now)
assert not worker().tick(now)
later = now + protocol.INTERVAL + 1
evidence(later, [n+1 for n in sample["cursors"]])
try:
    worker().tick(later)
except InterruptedError:
    pass
else:
    raise AssertionError("Expected a simulated review interruption")
assert not worker().tick(later+1)
assert calls == [now,later]
assert editions.read(root/"review.json")["report"]["cutoff"] == now
""",
    )


def dashboard(count, *, rotated=False):
    login = (Path(os.environ["AURORA_SECRET_DIR"]) / "observer_password").read_text().strip()
    auth = "Basic " + base64.b64encode(("observer:" + login).encode()).decode()
    ca = compose("exec", "-T", "gateway", "cat", "/data/caddy/pki/authorities/local/root.crt")
    context = ssl.create_default_context(cadata=ca)

    def request(path, *, tls=False, signed=True, method="GET", host=None, expected=200):
        headers = {"Authorization": auth} if signed else {}
        if host:
            headers["Host"] = host
        if tls:
            conn = http.client.HTTPSConnection(
                "127.0.0.1", int(os.environ["OBSERVER_HTTPS_PORT"]), context=context, timeout=10
            )
        else:
            conn = http.client.HTTPConnection(
                "127.0.0.1", int(os.environ["OBSERVER_LOCAL_PORT"]), timeout=10
            )
        try:
            conn.request(method, path, headers=headers)
            response = conn.getresponse()
            assert response.status == expected, (method, path, response.status, expected)
            body = response.read()
            if expected == 200 and method == "GET":
                assert login.encode() not in body
                return json.loads(body)
            if method == "HEAD":
                assert not body
        finally:
            conn.close()

    for tls in (False, True):
        request("/api/fleet", tls=tls, signed=False, expected=401)
        request("/", method="HEAD", tls=tls)
        request("/api/review", method="POST", tls=tls, expected=405)
        request("/", tls=tls, host="unknown.invalid", expected=403)
        assert request("/api/review", tls=tls)["report"] is None
    checkpoint = Path(os.environ["AURORA_VOLUMES_DIR"]).parent / "before-rotation.json"
    for _ in range(20):
        fleet = request("/api/fleet", tls=True)
        if all(
            a.get("index_complete") and not a.get("error") and a["stage"].get("lanes")
            for a in fleet["agents"]
        ):
            break
        time.sleep(2)
    assert fleet["run_id"] == os.environ["COMPOSE_PROJECT_NAME"]
    assert [a["agent"] for a in fleet["agents"]] == list(range(1, count + 1))
    for row in fleet["agents"]:
        n = row["agent"]
        assert row.get("index_complete") and not row.get("error"), (n, row.get("error"))
        prefix = f"/api/agent/{n}/"
        assert row["stage"]["lanes"][0]["name"] == "core"
        assert request(prefix + "lineage")["lives"]
        recent = request(prefix + "recent")["entries"]
        assert recent
        if n == 1:
            if rotated:
                before = json.loads(checkpoint.read_text())
                prior = request(prefix + "raw?key=" + before["key"])
                assert prior["timestamp"] == before["timestamp"]
            else:
                checkpoint.write_text(json.dumps(recent[0]))
        assert request(prefix + "activity")["entries"]
        assert request(prefix + "diag/streams")["streams"]
        assert "transcripts" in request(prefix + "roots")["roots"]
        assert request(prefix + "browse?root=transcripts")["entries"]
        request(prefix + "file?root=host&path=.env", expected=404)
    request("/api/cameras")
    assert request("/api/review")["report"] is None


def snapshot(folder, count):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from review.records import Records
    from review.server import SavedFleet

    fleet = SavedFleet(folder)
    with tempfile.TemporaryDirectory(dir=folder.parent) as tmp:
        records = Records(folder, Path(tmp), count)
        fleet.prepare(records)
        assert len(fleet.fleet()["agents"]) == count
        for row in fleet.fleet()["agents"]:
            n = row["agent"]
            assert records.runtimes[n].status["live_complete"]
            assert json.loads(records.get(n, "recent", {}).body)["entries"]
            assert row["stage"]["stats"]["incarnation"] >= 1
            for name, ns in row["tombstone_mtimes_ns"].items():
                path = folder / f"agent-{n}/telemetry/work/tombstones" / name
                if path.is_dir():
                    path /= "message.txt"
                assert path.stat().st_mtime_ns == ns
        assert len(list((folder / "workspaces").glob("work*.tar"))) == count
        root = folder / "agent-1/transcripts"
        assert list(root.glob("agent_life_transcript-*.jsonl.gz"))
        assert b"after-rotation" in (root / "agent_life_transcript.jsonl").read_bytes()
        before = json.loads((folder.parent / "before-rotation.json").read_text())
        raw = records.get(1, "raw", {"key": before["key"]})
        assert raw.status == 200 and json.loads(raw.body)["timestamp"] == before["timestamp"]


if __name__ == "__main__":
    if (
        os.path.lexists(".env")
        or os.environ.get("AURORA_VERIFY_SANITIZED") != "1"
        or not os.environ.get("COMPOSE_PROJECT_NAME", "").startswith("aurora_verify_")
    ):
        raise SystemExit("Run from the sanitized container verifier only")
    count = int(sys.argv[1])
    if sys.argv[2:] == ["--rotated"]:
        mounts(count)
        offline_reviewer(count)
        dashboard(count, rotated=True)
    elif len(sys.argv) == 3:
        snapshot(Path(sys.argv[2]), count)
    else:
        mounts(count)
        dashboard(count)
