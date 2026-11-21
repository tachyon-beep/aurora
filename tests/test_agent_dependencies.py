import subprocess
import hashlib
import re
from pathlib import Path

import pytest
from packaging.requirements import Requirement

from scripts.install_local_wheels import install


ROOT = Path(__file__).resolve().parents[1]

EXPECTED_PACKAGES = [
    "openai<3",
    "httpx<1",
    "numpy",
    "sympy",
    "networkx",
    "rich",
    "pyyaml",
    "beautifulsoup4",
    "markdownify",
    "fastapi",
    "uvicorn",
    "websockets",
    "jinja2",
    "pyzmq",
    "aiosqlite",
    "psutil",
    "watchfiles",
    "simpy",
    "jsonschema",
    "pytest",
    "hypothesis",
    "ruff",
    "pillow",
    "matplotlib",
    "pygments",
    "lark",
    "python-chess",
    "pycryptodome",
    "sortedcontainers",
    "more-itertools",
    "python-dateutil",
    "msgpack",
    "z3-solver",
    "tenacity",
    "hy",
    "jplephem",
    "model2vec",
    "filigree",
    "pypdf",
    "duckdb",
    "skyfield",
    "scipy",
    "netCDF4",
]


def _requirements() -> list[str]:
    return [
        line
        for raw_line in (ROOT / "requirements-agent.txt").read_text().splitlines()
        if (line := raw_line.strip()) and not line.startswith("#")
    ]


def _dockerfile_instructions() -> list[str]:
    instructions: list[str] = []
    continuation: list[str] = []

    for raw_line in (ROOT / "Dockerfile").read_text().splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue

        continuation.append(line.removesuffix("\\").rstrip())
        if not line.endswith("\\"):
            instructions.append(" ".join(continuation))
            continuation = []

    assert not continuation, "Dockerfile ends with an unterminated continuation"
    return instructions


def test_agent_dependency_manifest_is_exact() -> None:
    assert _requirements() == EXPECTED_PACKAGES


def test_agent_package_locks_exclude_loomweave_and_its_plugins():
    for name in ("requirements-agent.lock", "requirements-local-wheels.lock"):
        assert "loomweave" not in (ROOT / name).read_text().lower()


@pytest.mark.parametrize(
    "stem,inputs",
    [
        ("agent", "requirements-agent.txt"),
        ("diode", "requirements-diode.in"),
        ("media", "requirements-media.in"),
        ("build", "requirements-build.in"),
    ],
)
def test_locks_pin_and_hash_every_package_and_match_inputs(stem, inputs):
    raw = (ROOT / f"requirements-{stem}.lock").read_text()
    entries = raw.replace("\\\n", " ").splitlines()
    locked = {}
    for entry in entries:
        words = entry.split()
        requirement = Requirement(words[0])
        versions = list(requirement.specifier)
        assert len(versions) == 1 and versions[0].operator == "=="
        assert words[1:] and all(re.fullmatch(r"--hash=sha256:[a-f0-9]{64}", h) for h in words[1:])
        locked[requirement.name.lower().replace("_", "-")] = versions[0].version
    for entry in (ROOT / inputs).read_text().splitlines():
        if not entry or entry.startswith("#"):
            continue
        requirement = Requirement(entry)
        version = locked[requirement.name.lower().replace("_", "-")]
        assert version in requirement.specifier


def test_every_runtime_pip_install_requires_hashes():
    for name in ("Dockerfile", "Dockerfile.diode", "Dockerfile.sense", "Dockerfile.video"):
        text = (ROOT / name).read_text().replace("\\\n", " ")
        installs = [line for line in text.splitlines() if "pip install" in line]
        assert installs and all("--require-hashes" in line and ".lock" in line for line in installs)
    text = (ROOT / "Dockerfile").read_text()
    assert text.index("python /tmp/install_local_wheels.py") < text.index("pip install")


def test_source_builds_cannot_resolve_an_unhashed_build_environment():
    text = (ROOT / "Dockerfile").read_text()
    assert "--only-binary=:all: --require-hashes -r /tmp/requirements-build.lock" in text
    assert text.index("requirements-build.lock \\\n") < text.index("--no-build-isolation")
    assert '--no-build-isolation --require-hashes -r /tmp/requirements-agent.lock' in text
    for name in ("Dockerfile.diode", "Dockerfile.sense", "Dockerfile.video"):
        assert "--only-binary=:all: --require-hashes" in (ROOT / name).read_text()


def test_optional_local_wheels_are_skipped_when_absent(tmp_path, monkeypatch):
    manifest = tmp_path / "manifest"
    manifest.write_text("example-1-py3-none-any.whl " + "0" * 64 + "\n")
    calls = []
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: calls.append(a))
    install(tmp_path / "missing", manifest)
    assert not calls


@pytest.mark.parametrize("kind", ["tampered", "unreviewed"])
def test_invalid_local_wheel_refuses_before_any_installer(tmp_path, monkeypatch, kind):
    wheel_dir = tmp_path / "wheels"
    wheel_dir.mkdir()
    name = "example-1-py3-none-any.whl"
    (wheel_dir / (name if kind == "tampered" else "other-1-py3-none-any.whl")).write_bytes(b"bad")
    manifest = tmp_path / "manifest"
    manifest.write_text(name + " " + "0" * 64 + "\n")
    calls = []
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: calls.append(a))
    with pytest.raises(ValueError):
        install(wheel_dir, manifest)
    assert not calls


def test_reviewed_local_wheel_keeps_override_and_is_hash_checked(tmp_path, monkeypatch):
    wheel_dir = tmp_path / "wheels"
    wheel_dir.mkdir()
    wheel = wheel_dir / "example-1-py3-none-any.whl"
    wheel.write_bytes(b"reviewed local source")
    digest = hashlib.sha256(wheel.read_bytes()).hexdigest()
    manifest = tmp_path / "manifest"
    manifest.write_text(wheel.name + " " + digest + "\n")
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        assert kwargs["check"] is True
        assert "--no-deps" in command and "--require-hashes" in command
        lock = Path(command[-1]).read_text()
        assert wheel.as_uri() in lock and f"--hash=sha256:{digest}" in lock

    monkeypatch.setattr(subprocess, "run", run)
    install(wheel_dir, manifest)
    assert len(calls) == 1


def test_failed_registry_install_fails_layer_and_does_not_hide_failure(tmp_path):
    instruction = next(line for line in _dockerfile_instructions() if "pip install" in line)
    body = instruction.removeprefix("RUN ").replace("/tmp/", str(tmp_path) + "/")
    bins = tmp_path / "bin"
    bins.mkdir()
    for name, code in (("python", 0), ("pip", 7)):
        path = bins / name
        path.write_text(f"#!/bin/sh\nexit {code}\n")
        path.chmod(0o755)
    result = subprocess.run(["sh", "-c", body], env={"PATH": str(bins) + ":/usr/bin:/bin"})
    assert result.returncode == 7


def test_local_override_versions_match_registry_lock():
    locked = (ROOT / "requirements-agent.lock").read_text()
    for line in (ROOT / "requirements-local-wheels.lock").read_text().splitlines():
        filename, digest = line.split()
        name, version, *_parts = filename.split("-")
        assert f"{name.replace('_', '-')}=={version}" in locked
        assert re.fullmatch(r"[a-f0-9]{64}", digest)
