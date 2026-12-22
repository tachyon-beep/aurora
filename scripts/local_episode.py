"""Select a fresh single-agent run on the external experiment disk."""

import argparse
import os
import secrets
import stat
import subprocess
import tempfile
from datetime import UTC, datetime
from pathlib import Path

if __package__:
    from . import build_compose, build_console_seed, build_garden, prepare_external_storage
    from .build_console_seed import env_value
else:
    import build_compose
    import build_console_seed
    import build_garden
    import prepare_external_storage
    from build_console_seed import env_value


ROOT = Path(__file__).resolve().parents[1]
CONTEXTS = {
    "bolt": {"balanced": 98304, "speed": 65536, "long": 262144},
    "qwen": {"balanced": 131072, "speed": 65536, "long": 196608},
    "qwen4": {"balanced": 262144, "speed": 131072, "long": 393216},
    # A fine-tune of qwen4 with the same architecture, so the same memory limits apply.
    "qwen-ft": {"balanced": 262144, "speed": 131072, "long": 393216},
    # No speed profile: its draft model can corrupt tool calls (llama.cpp #35393).
    "muse": {"balanced": 262144, "long": 524288},
}
KEEP = (
    "AURORA_ASSETS_DIR",
    "AURORA_SECRET_DIR",
    "AURORA_EDGE_DATA",
    "AURORA_EDGE_UID",
    "AURORA_LAN_CIDR",
    "OBSERVER_LAN_IP",
    "OBSERVER_LOCAL_PORT",
    "OBSERVER_HTTPS_PORT",
    "SENSE_FEEDS",
    "SENSE_INTERVAL_MINUTES",
    "SENSE_RING_SLOTS",
    "SENSE_MAX_AGE_HOURS",
    "SENSE_STATIC_THRESHOLD",
    "DIODE_HOURLY_MAX",
    "CLONE_MAX_BYTES",
    "VIDEO_HOURLY_MAX",
    "VIDEO_STILL_HOURLY_MAX",
    "VIDEO_TEXT_HOURLY_MAX",
    "STAGE_PUBLISH_BLOG",
    "REVIEW_BIOGRAPHIES",
    "PUMP_MAX_ENTRIES",
    "PUMP_MAX_CONCURRENT",
)


TOOL_DIODE = "docker-compose.tool-diode.yml"


def settings(source: Path, run: Path, model: str, profile: str, tool_diode: bool = False) -> str:
    """Carry over operator infrastructure, never the old model or stream credentials."""
    capacity = CONTEXTS[model][profile]
    values = {
        "COMPOSE_FILE": "docker-compose.yml:docker-compose.solo.yml:docker-compose.external-storage.yml"
        + (f":{TOOL_DIODE}" if tool_diode else ""),
        "COMPOSE_PROJECT_NAME": run.name,
        "AURORA_VOLUMES_DIR": str(run),
        "AURORA_HOSTS": "1",
        "AURORA_SOLO": "1",
        "AURORA_LOCAL_PROFILE": profile,
        "LLM_MODEL": model,
        # The harness estimates tokens. Leave space for tools, estimation error and generation.
        "CONTEXT_WINDOW_TOKENS": str(capacity * 3 // 4),
    }
    for name in KEEP:
        value = env_value(name, source)
        if value is not None:
            values[name] = value
    return "".join(f"{key}={value}\n" for key, value in values.items())


def require_down():
    if subprocess.check_output(["docker", "compose", "ps", "--all", "--quiet"], cwd=ROOT).strip():
        raise SystemExit("Stop this Aurora project with docker compose down before switching.")


def provision(run: Path):
    directory = run / "model"
    if len(os.fsencode(directory / "llama.sock")) >= 108:
        raise SystemExit("The Unix socket path is too long. Use a shorter experiment root.")
    prepare_external_storage.create_run(run, 1)
    directory.mkdir(mode=0o700)
    # The server owns the socket. Only the recorder needs to traverse this directory
    # and connect to sockets the launcher creates or replaces.
    subprocess.run(
        ["setfacl", "-m", "u:65532:rx,d:u:65532:rw,d:g::---,d:o::---", directory], check=True
    )


def generate():
    count = build_compose.build()
    build_console_seed.build()
    build_garden.sync_library()
    # The garden describes the topology that the same setting starts.
    layers = (env_value("COMPOSE_FILE", ROOT / ".env") or "").split(":")
    build_garden.build(
        build_gib="shared",
        limits_sentence=build_garden.container_limits_sentence(count),
        tool_diode=TOOL_DIODE in layers,
    )
    subprocess.run(["docker", "compose", "config", "--quiet"], cwd=ROOT, check=True)


def private_file(path):
    if not path.is_file() or path.is_symlink() or stat.S_IMODE(path.stat().st_mode) != 0o600:
        raise SystemExit(f"Expected a private, mode 0600 file at {path}")


def switch(source, content):
    previous = source.read_bytes()

    def publish(data):
        fd, path = tempfile.mkstemp(dir=source.parent, prefix=".env.")
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(path, source)
        finally:
            Path(path).unlink(missing_ok=True)

    publish(content)
    try:
        generate()
    except BaseException:
        publish(previous)
        generate()
        raise


def configure(source, model, profile, tool_diode=False):
    if profile not in CONTEXTS[model]:
        raise SystemExit(
            f"{model} has no {profile} profile. Choose from {', '.join(CONTEXTS[model])}."
        )
    private_file(source)
    require_down()
    saved = source.with_name(".env.pre-local")
    local = env_value("AURORA_SOLO", source) == "1"
    if local:
        private_file(saved)
    elif os.path.lexists(saved):
        raise SystemExit("An existing .env.pre-local would be overwritten.")
    root = Path(env_value("AURORA_VOLUMES_DIR", source) or "").parent
    if not root.is_absolute() or not env_value("AURORA_ASSETS_DIR", source):
        raise SystemExit("Configure external storage in .env first. See README.md.")
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    run = root / f"aurora-{model}-{stamp}-{secrets.token_hex(2)}"
    content = settings(source, run, model, profile, tool_diode)
    provision(run)
    if not local:
        os.link(source, saved)
    try:
        switch(source, content.encode())
    except BaseException:
        if not local and source.is_file() and source.read_bytes() == saved.read_bytes():
            saved.unlink()
        raise
    print(f"Prepared {run.name} with {model} ({profile}). No model or container started.")


def restore(source):
    private_file(source)
    saved = source.with_name(".env.pre-local")
    private_file(saved)
    if env_value("AURORA_SOLO", source) != "1":
        raise SystemExit("The current project is not a local episode.")
    require_down()
    switch(source, saved.read_bytes())
    saved.unlink()
    print("Restored the previous Aurora profile. The stack is still down.")


def serve(source, launcher):
    private_file(source)
    if env_value("AURORA_SOLO", source) != "1":
        raise SystemExit("Configure a local episode first.")
    model = env_value("LLM_MODEL", source)
    profile = env_value("AURORA_LOCAL_PROFILE", source)
    if profile not in CONTEXTS.get(model, {}):
        raise SystemExit("Unknown local model or profile.")
    run = Path(env_value("AURORA_VOLUMES_DIR", source) or "")
    if not run.is_absolute() or not (run / "model").is_dir():
        raise SystemExit("The local model socket directory is missing.")
    if not launcher.is_file() or "AURORA_MODEL_SOCKET" not in launcher.read_text():
        raise SystemExit(f"{launcher} needs the AURORA_MODEL_SOCKET option described in README.md.")
    env = os.environ | {
        "AURORA_MODEL_SOCKET": str(run / "model/llama.sock"),
        "CTX_SIZE": str(CONTEXTS[model][profile]),
    }
    os.execve(launcher, [str(launcher), model, profile], env)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    select = commands.add_parser("configure", help="prepare a new, empty episode")
    select.add_argument("model", choices=CONTEXTS)
    select.add_argument(
        "profile",
        choices=sorted({name for profiles in CONTEXTS.values() for name in profiles}),
        nargs="?",
        default="balanced",
    )
    select.add_argument(
        "--tool-diode",
        action="store_true",
        help="answer diode requests through tool calls instead of a shared volume",
    )
    launch = commands.add_parser("serve", help="start the configured model in the foreground")
    launch.add_argument("--launcher", type=Path, default=Path.home() / "bolt/start.sh")
    commands.add_parser("restore", help="return to the previous Docker Compose profile")
    args = parser.parse_args()
    source = ROOT / ".env"
    if args.command == "configure":
        configure(source, args.model, args.profile, args.tool_diode)
    elif args.command == "serve":
        serve(source, args.launcher.resolve())
    else:
        restore(source)


if __name__ == "__main__":
    main()
