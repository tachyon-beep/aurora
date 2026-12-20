import shutil
import subprocess
from pathlib import Path

import pytest

from scripts import prepare_external_storage, volume_images


def test_run_refuses_system_disk_and_existing_directories(tmp_path):
    run = tmp_path / "run"
    with pytest.raises(SystemExit, match="filesystem"):
        prepare_external_storage.create_run(run, 3, system_disk=tmp_path)
    assert not run.exists()
    run.mkdir()
    with pytest.raises(SystemExit, match="existing directory"):
        prepare_external_storage.create_run(run, 3, system_disk=Path("/proc"))


@pytest.mark.skipif(not shutil.which("setfacl"), reason="requires Linux POSIX ACL tools")
def test_empty_private_run_grants_only_the_service_user_access(tmp_path):
    mapping = Path("/proc/self/uid_map").read_text().splitlines()
    if not any(int(lo) <= 65532 < int(lo) + int(size) for lo, _, size in map(str.split, mapping)):
        pytest.skip("Container UID 65532 is unmapped in this user namespace")
    run = tmp_path / "run"
    prepare_external_storage.create_run(run, 3, system_disk=Path("/proc"))
    assert run.stat().st_mode & 0o777 == 0o700
    for path in [
        run / "sense",
        run / "diode_camera",
        run / "diode_video",
        *(run / name / "data" for name in volume_images.names(3)),
    ]:
        assert not list(path.iterdir())
        acl = subprocess.check_output(["getfacl", "-cn", str(path)], text=True)
        assert "user:65532:rwx" in acl
        assert "group::---" in acl
        assert "other::---" in acl
