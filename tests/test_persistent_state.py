import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tests"))

import build_compose  # noqa: E402
import compose_text  # noqa: E402


def _service_block(compose: str, name: str, end_marker: str) -> str:
    start_marker = f"  {name}:\n"
    start = compose.index(start_marker)
    end = compose.index(end_marker, start + len(start_marker))
    return compose[start:end]


def test_state_volume_is_private_to_agent() -> None:
    compose = (ROOT / "docker-compose.yml").read_text()
    agent = _service_block(compose, "agent", "  diode:\n")
    networks_start = compose.index("\nnetworks:\n")
    volumes_start = compose.index("\nvolumes:\n", networks_start)
    volumes = compose[volumes_start + 1 :]

    assert "      - state:/state\n" in agent
    assert "  state: {}\n" in volumes


def test_dockerfile_seeds_state_mountpoint_ownership() -> None:
    dockerfile = (ROOT / "Dockerfile").read_text()

    assert "mkdir -p /diode /transcripts /state" in dockerfile
    assert "chown appuser:appuser /diode /transcripts /state" in dockerfile


def test_state_has_no_automatic_runtime_consumers() -> None:
    compose = (ROOT / "docker-compose.yml").read_text()
    service_blocks = {
        "recorder": _service_block(compose, "recorder", "  agent:\n"),
        "diode": _service_block(compose, "diode", "  viewer:\n"),
        "viewer": _service_block(compose, "viewer", "\nnetworks:\n"),
    }

    for service, block in service_blocks.items():
        assert "state:/state" not in block, f"{service} must not mount private agent state"

    lifecycle_files = (
        "entrypoint.sh",
        "agent.py",
        "agent_stock.py",
        "chassis.py",
        "watchdog.py",
        "proxy.py",
        "diode.py",
        "viewer.py",
        "pump.py",
        "sense.py",
        "video.py",
    )
    for relative in lifecycle_files:
        contents = (ROOT / relative).read_text()
        assert "/state" not in contents, (
            f"{relative} must not reference /state; automatic coupling would make "
            "the persistent volume non-inert"
        )


def _state_mounters(text: str) -> list[str]:
    return [
        name
        for name, body in compose_text.services(text).items()
        if any(source == "state" for source, _, _ in compose_text.mount_flags(body))
    ]


def test_only_the_agent_mounts_the_state_volume() -> None:
    base = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    assert _state_mounters(base) == ["agent"]
    assert "agent" not in _state_mounters(build_compose.build_text(3))
    merged = compose_text.merged(base, build_compose.build_text(3))
    mounters = [
        name
        for name, body in merged.items()
        if any(source == "state" for source, _, _ in compose_text.mount_flags(body))
    ]
    assert mounters == ["agent"]
