import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _compose(*files):
    args = ["docker", "compose", "--env-file", "/dev/null"]
    for file in files:
        args.extend(["-f", str(ROOT / file)])
    out = subprocess.check_output([*args, "config", "--format", "json"], cwd=ROOT)
    return json.loads(out)["services"]


@pytest.mark.skipif(not shutil.which("docker"), reason="needs Docker Compose")
@pytest.mark.parametrize("hosts", [1, 3])
def test_named_volumes_preserve_mounts_and_access(tmp_path, monkeypatch, hosts):
    from scripts import build_compose

    env = tmp_path / "experiment.env"
    env.write_text(f"AURORA_HOSTS={hosts}\n")
    generated = tmp_path / "override.yml"
    build_compose.build(generated, env)
    bounded = _compose("docker-compose.yml", generated)
    monkeypatch.setattr(build_compose, "source_path", lambda: env)
    monkeypatch.setattr(build_compose, "DEFAULT_DEST", generated)
    build_compose.main(["--named-volumes"])
    named = _compose("docker-compose.yml", "docker-compose.named-volumes.yml", generated)
    assert named.keys() == bounded.keys()
    for name, service in bounded.items():
        mounts = {v["target"]: v for v in named[name].get("volumes", [])}
        assert mounts.keys() == {v["target"] for v in service.get("volumes", [])}
        for original in service.get("volumes", []):
            mount = mounts[original["target"]]
            if name == "gateway" or mount["target"] in ("/vendor", "/corpus", "/run/observer"):
                assert mount == original
                continue
            path = Path(original["source"])
            assert mount["type"] == "volume"
            assert mount["source"] == (path.parent.name if path.name == "data" else path.name)
            assert mount.get("read_only", False) == original.get("read_only", False)
    if hosts > 1:
        assert named["agent"]["build"]["args"]["AURORA_HOSTS"] == str(hosts)
        assert "args" not in named["recorder"]["build"]
    assert named["agent"]["network_mode"] == "none"


@pytest.mark.skipif(not shutil.which("docker"), reason="needs Docker Compose")
@pytest.mark.parametrize("hosts", [1, 3])
def test_external_storage_keeps_all_writes_on_run_disk(tmp_path, monkeypatch, hosts):
    from scripts import build_compose, volume_images

    env = tmp_path / "experiment.env"
    env.write_text(f"AURORA_HOSTS={hosts}\n")
    generated = tmp_path / "override.yml"
    build_compose.build(generated, env)
    run = tmp_path / "run"
    assets = tmp_path / "assets"
    files = ("docker-compose.yml", generated, "docker-compose.external-storage.yml")
    monkeypatch.setenv("AURORA_ASSETS_DIR", str(assets))
    monkeypatch.delenv("AURORA_VOLUMES_DIR", raising=False)
    with pytest.raises(subprocess.CalledProcessError):
        _compose(*files)
    monkeypatch.setenv("AURORA_VOLUMES_DIR", str(run))
    stack = _compose(*files)
    assert stack.keys() == _compose(*files[:2]).keys()
    assert stack["agent"]["build"]["target"] == "runtime"
    assert stack["recorder"]["build"]["dockerfile"] == "Dockerfile.recorder"
    runtime, bundled = (ROOT / "Dockerfile").read_text().split("FROM runtime AS bundled")
    assert "COPY books/" not in runtime
    assert "COPY books/ /books/" in bundled
    readonly = {
        "/books": ROOT / "books",
        "/vendor": assets / "vendor",
        "/corpus": assets / "corpus",
    }
    found = set()
    writers = set()
    for name, service in stack.items():
        for mount in service.get("volumes", []):
            if mount["target"] == "/run/observer":
                assert mount["type"] == "volume" and mount["source"] == "observer_socket"
                assert name in {"gateway", "observer"}
                continue
            if name == "gateway":
                assert mount["target"] in {"/etc/caddy/Caddyfile", "/data"}
                continue
            assert mount["type"] == "bind"
            assert not mount.get("bind", {}).get("create_host_path")
            path = Path(mount["source"])
            target = mount["target"]
            if target in readonly:
                assert name == "agent" and mount["read_only"] and path == readonly[target]
                found.add(target)
            else:
                assert path.is_relative_to(run)
                if not mount.get("read_only"):
                    writers.add(path)
    assert found == readonly.keys()
    assert writers == {run / name / "data" for name in volume_images.names(hosts)} | {
        run / "sense",
        run / "diode_camera",
        run / "diode_video",
        run / "diode_call",
        run / "video_call",
    }
    assert not run.exists()
