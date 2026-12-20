import re
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tests"))

import build_compose  # noqa: E402
import compose_text  # noqa: E402

STATE_IMAGE = "${AURORA_VOLUMES_DIR:-./volumes}/state/data"


def test_state_volume_is_private_to_agent() -> None:
    compose = (ROOT / "docker-compose.yml").read_text()
    agent = compose_text.services(compose)["agent"]

    assert (STATE_IMAGE, "/state", False) in compose_text.mount_flags(agent)


def test_dockerfile_seeds_state_mountpoint_ownership() -> None:
    dockerfile = (ROOT / "Dockerfile").read_text()

    assert "mkdir -p /diode /state" in dockerfile
    assert "chown appuser:appuser /diode /state" in dockerfile
    assert "/transcripts" not in dockerfile
    assert "chown 65532:65532 /transcripts" in (ROOT / "Dockerfile.recorder").read_text()


ENTRYPOINT_MOUNT_ROOT_LIST = (
    "for mount_root in /state /diode /pump /video /build /telemetry /llm/console /llm/sock; do"
)


MOUNT_ROOT_LOOP = re.compile(r"for mount_root in [^\n]*; do\n(.*?)\n\s*done", re.S)
WARNING_CALL = re.compile(r'warn_if_unbounded "\$mount_root" \|\| true')


def _loop_commands_besides_the_warning(script: str) -> list[str]:
    """Every command inside a mount-root loop other than the warning call."""
    loops = MOUNT_ROOT_LOOP.findall(script)
    assert loops, "no mount-root loop found"
    return [
        line.strip()
        for body in loops
        for line in body.splitlines()
        if line.strip() and not WARNING_CALL.fullmatch(line.strip())
    ]


def test_the_mount_root_loops_run_only_the_warning() -> None:
    script = (ROOT / "entrypoint.sh").read_text()

    assert _loop_commands_besides_the_warning(script) == []


def test_the_loop_pin_catches_a_command_added_to_a_loop() -> None:
    script = (ROOT / "entrypoint.sh").read_text()
    mutated = script.replace(
        '    warn_if_unbounded "$mount_root" || true\ndone',
        '    warn_if_unbounded "$mount_root" || true\n    cat "$mount_root"/*\ndone',
        1,
    )

    assert mutated != script
    assert _loop_commands_besides_the_warning(mutated) == ['cat "$mount_root"/*']


def test_state_has_no_automatic_runtime_consumers() -> None:
    services = compose_text.services((ROOT / "docker-compose.yml").read_text())

    assert "agent" in services
    for service, body in services.items():
        if service == "agent":
            continue
        for source, target, _ in compose_text.mount_flags(body):
            assert target != "/state", f"{service} must not mount private agent state"
            assert source != STATE_IMAGE, f"{service} must not mount private agent state"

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
        if relative == "entrypoint.sh":
            # The one licence: the mount root is named in the list whose
            # members are only ever stat'd by the warning function.
            contents = contents.replace(ENTRYPOINT_MOUNT_ROOT_LIST, "")
            function = contents.split("warn_if_unbounded() {", 1)[1].split("\n}\n", 1)[0]
            assert "$1" in function and '-d "$1"' in function
            assert not re.search(r"\b(ls|find|cat|cp|rm|chmod|chown)\b", function)
        assert "/state" not in contents, (
            f"{relative} must not reference /state; automatic coupling would make "
            "the persistent volume non-inert"
        )


def _mounts_state(body: dict) -> bool:
    return any(
        target == "/state" or source == STATE_IMAGE
        for source, target, _ in compose_text.mount_flags(body)
    )


def _state_mounters(text: str) -> list[str]:
    return [name for name, body in compose_text.services(text).items() if _mounts_state(body)]


def test_only_the_agent_mounts_the_state_volume() -> None:
    base = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    assert _state_mounters(base) == ["agent"]
    assert "agent" not in _state_mounters(build_compose.build_text(3))
    merged = compose_text.merged(base, build_compose.build_text(3))
    mounters = [name for name, body in merged.items() if _mounts_state(body)]
    assert mounters == ["agent"]
