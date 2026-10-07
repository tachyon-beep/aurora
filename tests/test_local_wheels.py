import subprocess
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_local_wheel_builder_only_builds_filigree_and_clears_stale_wheels(tmp_path) -> None:
    repo = tmp_path / "repo"
    scripts = repo / "scripts"
    scripts.mkdir(parents=True)
    script = scripts / "build_local_wheels.sh"
    script.write_bytes((ROOT / "scripts" / script.name).read_bytes())
    wheels = repo / "vendor" / "wheels"
    wheels.mkdir(parents=True)
    (wheels / "loomweave-1.0-py3-none-any.whl").write_text("stale")
    source = tmp_path / "filigree source"
    source.mkdir()
    stubs = tmp_path / "bin"
    stubs.mkdir()
    pip = stubs / "pip"
    pip.write_text('#!/bin/sh\nprintf "%s\\n" "$@"\n')
    pip.chmod(0o755)

    result = subprocess.run(
        ["sh", str(script)],
        env={
            "PATH": f"{stubs}:/usr/bin:/bin",
            "HOME": str(tmp_path),
            "FILIGREE_SRC": str(source),
            "LOOMWEAVE_SRC": str(tmp_path / "must-not-build"),
        },
        capture_output=True,
        text=True,
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [
        "wheel",
        "-q",
        "--no-deps",
        "-w",
        str(wheels),
        str(source),
        "total 0",
    ]
    assert list(wheels.iterdir()) == []
