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
def test_named_volumes_preserve_single_host_mounts_and_access():
    base = _compose("docker-compose.yml")
    named = _compose("docker-compose.yml", "docker-compose.named-volumes.yml")
    assert named.keys() == base.keys()
    for service, original in base.items():
        volumes = {v["target"]: v for v in named[service].get("volumes", [])}
        assert set(volumes) == {v["target"] for v in original.get("volumes", [])}
        for volume in original.get("volumes", []):
            actual = volumes[volume["target"]]
            if volume["target"] in ("/vendor", "/corpus"):
                assert actual == volume
            else:
                assert actual["type"] == "volume"
                path = Path(volume["source"])
                assert actual["source"] == (path.parent.name if path.name == "data" else path.name)
                assert actual.get("read_only", False) == volume.get("read_only", False)
    assert named["agent"]["network_mode"] == "none"
