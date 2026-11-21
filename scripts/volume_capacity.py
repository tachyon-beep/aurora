"""Inspect the usable sizes of an ext4 image and its attached loop device."""

import os
import shutil
import subprocess
import sys
from pathlib import Path


def capacity(path: Path, mount: Path) -> tuple[int, int, int]:
    def inspect(tool: str, *args: str) -> str:
        binary = shutil.which(tool, path=os.environ.get("PATH", "") + ":/usr/sbin:/sbin")
        if binary is None:
            raise ValueError(f"{tool} is required to inspect {path}")
        return subprocess.check_output(
            [binary, *args], env={**os.environ, "LC_ALL": "C"}, text=True, stderr=subprocess.PIPE
        ).strip()

    device = mount.stat().st_dev
    size = Path(f"/sys/dev/block/{os.major(device)}:{os.minor(device)}/size")
    loop_bytes = int(size.read_text()) * 512
    header = inspect("dumpe2fs", "-h", str(path))
    fields = dict(line.split(":", 1) for line in header.splitlines() if ":" in line)
    block = int(fields["Block size"])
    return loop_bytes, int(fields["Block count"]) * block, block


if __name__ == "__main__":
    try:
        print(*capacity(Path(sys.argv[1]), Path(sys.argv[2])))
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        sys.exit(f"cannot inspect volume capacity: {error}")
