import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent

# verify_container.sh refuses to run beside a .env (an existence check, as the
# script makes it), and a two-host run spends minutes on image builds and three
# 90 s recovery waits on top of its other checks.
VERIFY_TIMEOUT_SECONDS = 1800

# The run builds images, reaches the network and starts root containers, so a
# bare `pytest tests/` must not start it: it needs this variable set to 1.
OPT_IN_VARIABLE = "AURORA_CONTAINER_SMOKE"


@pytest.mark.skipif(
    os.environ.get(OPT_IN_VARIABLE) != "1",
    reason="set AURORA_CONTAINER_SMOKE=1 to run the container verify (builds images, uses the network)",
)
@pytest.mark.skipif(shutil.which("docker") is None, reason="docker not available")
@pytest.mark.skipif(
    os.path.lexists(ROOT / ".env"), reason="verify runs only in a checkout without .env"
)
def test_container_invariants():
    result = subprocess.run(
        ["sh", str(ROOT / "scripts" / "verify_container.sh")],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=VERIFY_TIMEOUT_SECONDS,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "ALL CONTAINER CHECKS PASSED" in result.stdout
    for checkpoint in (
        "agent has the workshop runtime packages",
        "garden contains only three read-only documents",
        "retired tools and workspace metadata are absent",
        "agent state starts empty and is writable",
        "state survives tracked-code recovery",
        "state survives agent container recreation without executing stored code",
        "state marker is absent from other services",
    ):
        assert checkpoint in result.stdout
