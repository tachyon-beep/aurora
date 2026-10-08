import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import build_compose  # noqa: E402

# The variable the script sets on its own sanitized re-execution.
MARKER = "AURORA_VERIFY_SANITIZED"

# A value no path or setting of the run contains, so finding it anywhere in
# the environment the script hands to docker means a caller's value leaked.
LEAK = "leaked-from-caller"


def _script():
    return Path("scripts/verify_container.sh").read_text(encoding="utf-8")


def _commands(text):
    """The script's lines with backslash continuations joined into one command."""
    return re.sub(r"\\\n\s*", " ", text).splitlines()


def test_verifier_masks_real_upstreams_and_uses_an_isolated_project():
    text = _script()
    assert 'export OPENROUTER_API_KEY="sk-verify-dummy"' in text
    assert "openrouter.ai" not in text
    assert 'export LLM_BASE_URL="http://verify-stub:${VERIFY_STUB_PORT}/v1"' in text
    assert 'export LLM_API_KEY=""' in text
    assert 'AURORA_VERIFY_PROJECT="aurora_verify_$$"' in text
    assert 'export COMPOSE_PROJECT_NAME="$AURORA_VERIFY_PROJECT"' in text
    assert "docker compose down -v" not in text


def test_verifier_starts_and_tears_down_a_local_stub_upstream():
    text = _script()
    assert "scripts/verify_stub_llm.py" in text
    assert 'STUB_CONTAINER="verify-stub_$$"' in text
    assert 'docker rm -f "$STUB_CONTAINER"' in text
    # The stub must be detached before the network it sits on is torn down,
    # so its removal has to precede "compose down" in the cleanup trap.
    stub_rm_pos = text.index('docker rm -f "$STUB_CONTAINER"')
    compose_down_pos = text.index("docker compose down --remove-orphans")
    assert stub_rm_pos < compose_down_pos
    # No stub port is published to the host; the stub is reachable only from
    # containers on the run's own egress network.
    assert "-p " not in text.split("docker run -d")[1].split("\n\n")[0]


def test_verifier_checks_the_workshop_and_state_contract():
    text = _script()
    for phrase in (
        "agent has the workshop runtime packages",
        "garden contains only two read-only documents",
        "agent state starts empty and is writable",
        "state survives tracked-code recovery",
        "state survives agent container recreation without executing stored code",
        "state marker is absent from other services",
    ):
        assert phrase in text


def test_verifier_checks_ripgrep_and_loomweave_removal():
    text = _script()
    assert "docker compose exec -T agent rg --version" in text
    assert "docker compose exec -T agent filigree --version" in text
    assert "docker compose exec -T agent loomweave --version" not in text
    assert "importlib.metadata.distributions()" in text
    assert 'startswith("loomweave")' in text
    assert "if docker compose exec -T agent sh -c 'command -v loomweave'" in text


def test_verifier_checks_the_speech_credential_is_agent_unreachable():
    text = _script()
    assert "ELEVENLABS" in text
    assert "speech credential" in text


def test_verifier_checks_the_console_cannot_open_the_speech_gate():
    text = _script()
    assert "speech gate does not open from the agent-writable console" in text
    assert "ENABLE_SPEECH" in text


def test_verifier_greps_help_for_patterns_write_help_actually_emits():
    """A refutation check that cannot match is a check that always passes.

    Every pattern the script greps out of HELP.md is asserted against the real
    write_help output here, so a help line that gains an argument (as `speak`
    has, unlike `time`) cannot leave a container assertion silently dead.
    """
    import re

    import diode

    text = _script()
    patterns = set(re.findall(r"""grep -q ["']([^"']+)["'] /diode/HELP\.md""", text))
    assert patterns, "the HELP.md assertions moved or were renamed"
    written = "\n".join(diode.COMMANDS[name]["help"] for name in diode.COMMANDS)
    written += "\n" + "\n".join(
        f"enable_{v}" for v in ("fetchlinks", "clock", "feeds", "speech", "publishing")
    )
    for pattern in patterns:
        assert pattern in written, f"{pattern!r} never appears in a HELP.md line"


def test_verifier_asserts_the_agent_has_no_network_interface():
    text = _script()
    for phrase in (
        "agent has exactly one network interface",
        "agent has an empty routing table",
        "/sys/class/net",
        "/proc/net/route",
    ):
        assert phrase in text


def test_verifier_checks_the_socket_rather_than_a_recorder_port():
    text = _script()
    assert "create_connection(('recorder',8088))" not in text
    assert "agent CAN reach the recorder" not in text
    assert "/llm/sock/core.sock" in text
    assert "socket is not unlinkable from the agent" in text


def test_verifier_checks_the_console_as_its_own_service():
    text = _script()
    assert "console_cid=$(docker compose ps -q stage_console)" in text
    assert (
        '[ -n "$console_cid" ] || { echo "FAIL: stage_console container not running"; exit 1; }'
        in text
    )
    for path in ("/video", "/state"):
        assert f'echo "FAIL: stage mounts {path}"; exit 1' in text
        assert f'echo "FAIL: stage_console mounts {path}"; exit 1' in text
    assert "for svc in recorder diode sense video viewer stage stage_console; do" in text


def test_verifier_checks_the_console_is_off_the_stream_network():
    text = _script()
    block = text.split('echo "==> the console runs as stage_console, alone on its own network"')[1]
    block = block.split('echo "==> pump volume is mounted into the agent and nowhere else"')[0]
    # The block fetches its own container ids rather than relying on an
    # earlier check's variables.
    assert block.index("console_cid=$(docker compose ps -q stage_console)") < block.index(
        'docker inspect "$console_cid"'
    )
    assert block.index("stage_cid=$(docker compose ps -q stage)") < block.index(
        'docker port "$stage_cid"'
    )
    assert '[ "$console_nets" = "${COMPOSE_PROJECT_NAME}_console " ]' in block
    assert 'if docker port "$stage_cid" 8092 >/dev/null 2>&1; then' in block
    assert 'echo "FAIL: stage publishes the console port"; exit 1' in block
    assert "grep -q '^STAGE_CONSOLE_TOKEN='" in block
    assert 'echo "FAIL: stage holds the console token"; exit 1' in block
    assert "grep -qx 'STAGE_ROLE=stream'" in block
    # The token check targets the console port, which only stage_console
    # publishes once the checks above have passed.
    assert block.index("STAGE_ROLE=stream") < block.index("console fails closed without a token")
    assert "http://127.0.0.1:${STAGE_CONSOLE_PORT}/api/roots" in block


def test_verifier_exercises_the_stream_console():
    text = _script()
    for phrase in (
        "agent declares a stream in the llm console",
        "/llm/sock/aux.sock",
        "streams.json",
        "rate limited",
        "streams.json is not writable from the agent",
    ):
        assert phrase in text


def test_the_image_ships_the_stream_module():
    dockerfile = Path("Dockerfile").read_text(encoding="utf-8")
    assert "recorder_streams.py" in dockerfile


def test_env_example_documents_the_stream_ceiling():
    text = Path(".env.example").read_text(encoding="utf-8")
    assert "STREAM_HOURLY_MAX" in text


def test_env_example_documents_the_model_allow_lists_and_diode_ceiling():
    text = Path(".env.example").read_text(encoding="utf-8")
    assert "STREAM_MODEL_ALLOW_TEXT" in text
    assert "STREAM_MODEL_ALLOW_VISION" in text
    assert "DIODE_HOURLY_MAX" in text


def test_verifier_permits_the_stream_model_it_declares():
    # The verifier's console declaration names "stream-model"; without this
    # export the recorder's allow-lists (empty by default) would reject the
    # declaration and the aux.sock wait would time out.
    text = _script()
    assert 'export STREAM_MODEL_ALLOW_TEXT="stream-model"' in text
    assert text.index('export STREAM_MODEL_ALLOW_TEXT="stream-model"') < text.index(
        "docker compose create"
    )


def test_verifier_aims_declared_streams_at_the_stub():
    # Declared streams do not follow LLM_BASE_URL, so the verifier must
    # re-aim their fixed upstream at its stub or the stream round-trip
    # would leave the machine.
    text = _script()
    assert 'export STREAM_UPSTREAM_URL="http://verify-stub:${VERIFY_STUB_PORT}/v1"' in text
    assert text.index("export STREAM_UPSTREAM_URL=") < text.index("docker compose create")


def test_verifier_checks_the_event_log_and_lanes():
    text = _script()
    for phrase in (
        "events.jsonl",
        "recorder emits open and close events",
        "stage snapshot carries stream lanes",
        "/api/stream",
    ):
        assert phrase in text


def test_the_verifier_is_valid_posix_shell():
    import subprocess

    subprocess.run(["sh", "-n", "scripts/verify_container.sh"], check=True)


# A logging docker stub. It records each call's arguments and environment, and
# the env file and compose files that environment names, because the script
# removes its scratch root (where both live) before it exits. The environment
# is read from /proc/self/environ, as the stub was executed with it: under an
# environment without a locale, Python's own start-up adds LC_CTYPE to
# os.environ.
DOCKER_STUB = """#!{python}
import json, sys

with open("/proc/self/environ", "rb") as f:
    entries = [item.decode("utf-8", "surrogateescape") for item in f.read().split(b"\\0")]
env = dict(entry.partition("=")[::2] for entry in entries if entry)
files = {{}}
names = [p for p in env.get("COMPOSE_ENV_FILES", "").split(",") if p]
names += [p for p in env.get("COMPOSE_FILE", "").split(":") if p]
for name in names:
    try:
        with open(name, encoding="utf-8") as f:
            files[name] = f.read()
    except OSError:
        files[name] = None
record = {{"argv": sys.argv[1:], "env": env, "files": files}}
with open({log!r}, "a", encoding="utf-8") as f:
    f.write(json.dumps(record) + "\\n")
"""

# The names the script exports for compose, at two hosts.
SCRIPT_EXPORTS = {
    "OPENROUTER_API_KEY",
    "LLM_BASE_URL",
    "LLM_API_KEY",
    "STREAM_UPSTREAM_URL",
    "STREAM_MODEL_ALLOW_TEXT",
    "COMPOSE_PROJECT_NAME",
    "COMPOSE_FILE",
    "COMPOSE_PROFILES",
    "COMPOSE_ENV_FILES",
    "AURORA_VOLUMES_DIR",
    "STAGE_STREAM_PORT",
    "STAGE_CONSOLE_PORT",
    "VIEWER_HOST_PORT",
    "HOST2_VIEWER_HOST_PORT",
    "HOST2_STAGE_STREAM_PORT",
    "HOST2_STAGE_CONSOLE_PORT",
}

# The names the sanitized re-execution passes on, and those a shell sets itself.
PASSED_ON = {"HOME", "PATH", "VERIFY_PARENT", MARKER, "PWD", "OLDPWD", "SHLVL", "_"}

HOSTILE = {
    "ELEVENLABS_API_KEY": LEAK,
    "ENABLE_SPEECH": "1",
    "SENSE_FEEDS": f'["{LEAK}"]',
    "STAGE_SUMMARY_API_KEY": LEAK,
    "OPENROUTER_API_KEY": LEAK,
    "TUNNEL_TOKEN": LEAK,
    "COMPOSE_PROFILES": "stream",
    "COMPOSE_FILE": f"/{LEAK}/compose.yml",
    "AURORA_HOSTS": "8",
    "AURORA_VOLUMES_DIR": f"/{LEAK}/volumes",
    "COMPOSE_ENV_FILES": f"/{LEAK}/.env",
    "COMPOSE_PROJECT_NAME": LEAK,
    "LLM_API_KEY": LEAK,
    "STREAM_API_KEY": LEAK,
    "STAGE_CONSOLE_TOKEN": LEAK,
    "PYTHONPATH": f"/{LEAK}",
}

DISABLED_INPUTS = (
    "ELEVENLABS_API_KEY",
    "ENABLE_SPEECH",
    "STAGE_SUMMARY_API_KEY",
    "STAGE_SUMMARY_BASE_URL",
    "STREAM_BASE_URL",
    "STREAM_API_KEY",
    "TUNNEL_TOKEN",
    "STAGE_CONSOLE_TOKEN",
)


@pytest.fixture
def harness(tmp_path):
    """A copied checkout with no .env, and a bin directory holding the docker stub.

    Each run is expected to stop at --config-only or earlier, before any
    vendor, helper, build or container step.
    """
    tree = tmp_path / "tree"
    shutil.copytree(
        ROOT / "scripts", tree / "scripts", ignore=shutil.ignore_patterns("__pycache__")
    )
    shutil.copy2(ROOT / "docker-compose.yml", tree / "docker-compose.yml")
    shutil.copy2(ROOT / ".env.example", tree / ".env.example")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "docker-calls.jsonl"
    stub = bin_dir / "docker"
    stub.write_text(DOCKER_STUB.format(python=sys.executable, log=str(log)), encoding="utf-8")
    stub.chmod(0o755)
    (bin_dir / "python3").symlink_to(sys.executable)
    # Nothing these tests run may fetch: the network tools and the vendor
    # builder, which fetches, are replaced by stubs that record and refuse.
    refused = tmp_path / "refused-calls.log"
    refusal = f'#!/bin/sh\necho "$0 $*" >> "{refused}"\nexit 1\n'
    for path in (bin_dir / "curl", bin_dir / "wget", tree / "scripts" / "build_vendor.sh"):
        path.write_text(refusal, encoding="utf-8")
        path.chmod(0o755)
    home = tmp_path / "home"
    home.mkdir()

    def run(extra=None, args=("--config-only",), allow_refused=False):
        env = {
            "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
            "HOME": str(home),
            "VERIFY_PARENT": str(tree),
        }
        env.update(extra or {})
        result = subprocess.run(
            ["sh", str(tree / "scripts" / "verify_container.sh"), *args],
            cwd=tmp_path,
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
        )
        if not allow_refused:
            assert not refused.exists(), refused.read_text(encoding="utf-8")
        return result

    def calls():
        if not log.exists():
            return []
        return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]

    return tree, run, calls


def test_config_only_hands_compose_only_the_verifier_environment(harness):
    tree, run, calls = harness

    result = run(HOSTILE)

    assert result.returncode == 0, result.stderr
    recorded = calls()
    assert [call["argv"] for call in recorded] == [["compose", "config"]]
    env = recorded[0]["env"]
    assert LEAK not in json.dumps(env)
    for name in HOSTILE:
        if name not in SCRIPT_EXPORTS:
            assert name not in env, name
    assert set(env) <= SCRIPT_EXPORTS | PASSED_ON, set(env) - SCRIPT_EXPORTS - PASSED_ON
    assert env["OPENROUTER_API_KEY"] == "sk-verify-dummy"
    assert env["LLM_API_KEY"] == ""
    assert env["COMPOSE_PROFILES"] == ""

    root = Path(env["AURORA_VOLUMES_DIR"]).parent
    assert root.parent == tree.resolve()
    assert root.name.startswith(".verify-")
    assert env["AURORA_VOLUMES_DIR"] == f"{root}/volumes"
    assert env["COMPOSE_PROJECT_NAME"].startswith("aurora_verify_")

    override = f"{root}/override.yml"
    assert env["COMPOSE_FILE"] == f"docker-compose.yml:{override}"
    assert recorded[0]["files"][override] == build_compose.build_text(2)

    env_file = f"{root}/verify.env"
    assert env["COMPOSE_ENV_FILES"] == env_file
    lines = recorded[0]["files"][env_file].splitlines()
    assert "SENSE_FEEDS=[]" in lines
    for name in DISABLED_INPUTS:
        assert f"{name}=" in lines, name

    assert env["HOST2_VIEWER_HOST_PORT"] == "8193"
    assert env["HOST2_STAGE_STREAM_PORT"] == "8194"
    assert env["HOST2_STAGE_CONSOLE_PORT"] == "8195"
    assert not list(tree.glob(".verify-*")), "the scratch root outlived the run"


@pytest.mark.parametrize("hosts", [1, 3])
def test_the_host_count_sets_the_override_and_each_further_hosts_ports(harness, hosts):
    tree, run, calls = harness

    result = run({"VERIFY_HOSTS": str(hosts)})

    assert result.returncode == 0, result.stderr
    (call,) = calls()
    env = call["env"]
    override = env["COMPOSE_FILE"].split(":", 1)[1]
    assert call["files"][override] == build_compose.build_text(hosts)
    for n in range(2, hosts + 1):
        base = 8193 + 3 * (n - 2)
        assert env[f"HOST{n}_VIEWER_HOST_PORT"] == str(base)
        assert env[f"HOST{n}_STAGE_STREAM_PORT"] == str(base + 1)
        assert env[f"HOST{n}_STAGE_CONSOLE_PORT"] == str(base + 2)
    assert f"HOST{hosts + 1}_VIEWER_HOST_PORT" not in env
    assert not list(tree.glob(".verify-*"))


@pytest.mark.parametrize("args", [("--config-only",), ()])
def test_the_verifier_refuses_a_checkout_with_an_env_file(harness, args):
    tree, run, calls = harness
    (tree / ".env").write_text("TUNNEL_TOKEN=x\n", encoding="utf-8")

    result = run(args=args)

    assert result.returncode == 1
    assert ".env" in result.stderr
    assert calls() == []
    assert not list(tree.glob(".verify-*"))


def test_a_hand_set_marker_does_not_skip_the_sanitizing(harness):
    tree, run, calls = harness

    result = run({MARKER: "1", "ELEVENLABS_API_KEY": LEAK})

    assert result.returncode == 1
    assert "ELEVENLABS_API_KEY" in result.stderr
    assert LEAK not in result.stdout + result.stderr
    assert calls() == []
    assert not list(tree.glob(".verify-*"))


@pytest.mark.parametrize(
    "extra, args",
    [
        ({"VERIFY_HOSTS": "0"}, ("--config-only",)),
        ({"VERIFY_HOSTS": "9"}, ("--config-only",)),
        ({"VERIFY_HOSTS": "02"}, ("--config-only",)),
        ({"VERIFY_HOSTS": "two"}, ("--config-only",)),
        ({}, ("--config",)),
        ({}, ("--config-only", "extra")),
    ],
)
def test_an_invalid_host_count_or_argument_is_refused_before_docker(harness, extra, args):
    tree, run, calls = harness

    result = run(extra, args)

    assert result.returncode == 1
    assert calls() == []
    assert not list(tree.glob(".verify-*"))


def _load_stub(monkeypatch):
    spec = importlib.util.spec_from_file_location(
        "verify_stub_llm", ROOT / "scripts" / "verify_stub_llm.py"
    )
    stub = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(stub)
    monkeypatch.setattr(stub, "REPLY_DELAY_SECONDS", 0)
    monkeypatch.setattr(stub, "TURNS_PER_INCARNATION", 3)
    return stub


def _finish_reason(stub, client):
    """One completion request through the stub's handler, from one client address."""
    body = json.dumps({"model": "m", "messages": []}).encode("utf-8")
    handler = stub.Handler.__new__(stub.Handler)
    handler.client_address = (client, 40000)
    handler.command = "POST"
    handler.path = "/v1/chat/completions"
    handler.request_version = "HTTP/1.1"
    handler.requestline = "POST /v1/chat/completions HTTP/1.1"
    handler.headers = {"Content-Length": str(len(body))}
    handler.rfile = io.BytesIO(body)
    handler.wfile = io.BytesIO()
    handler.do_POST()
    _, _, payload = handler.wfile.getvalue().partition(b"\r\n\r\n")
    return json.loads(payload)["choices"][0]["finish_reason"]


def test_the_stub_ends_each_clients_incarnations_on_its_own_turns(monkeypatch):
    stub = _load_stub(monkeypatch)
    host1, host2 = "172.18.0.2", "172.18.0.3"

    first = [_finish_reason(stub, host1) for _ in range(2)]
    second = [_finish_reason(stub, host2) for _ in range(2)]

    assert first == second == ["tool_calls", "tool_calls"]
    assert _finish_reason(stub, host1) == "stop"
    assert _finish_reason(stub, host2) == "stop"
    assert _finish_reason(stub, host1) == "tool_calls"


def test_the_stub_container_logs_are_bounded():
    text = _script()
    (stub_run,) = [line for line in _commands(text) if "docker run -d" in line]
    for option in ("--log-opt max-size=10m", "--log-opt max-file=5"):
        assert option in stub_run


def test_the_scratch_root_is_a_dot_verify_directory_ignored_by_git_and_docker():
    text = _script()
    assert 'VERIFY_ROOT=$(mktemp -d "${VERIFY_PARENT:-$PWD}/.verify-XXXXXX")' in text
    assert 'export AURORA_VOLUMES_DIR="$VERIFY_ROOT/volumes"' in text
    for ignore in (".gitignore", ".dockerignore"):
        assert ".verify-*" in Path(ignore).read_text(encoding="utf-8").splitlines(), ignore


def test_the_helpers_get_explicit_inputs_before_the_first_image_build():
    text = _script()
    builds = [m.start() for m in re.finditer(r"^\s*docker (?:compose )?build\b", text, re.M)]
    assert builds, "the image build sites moved or were renamed"
    seed = text.index("scripts/build_console_seed.py --source .env.example")
    garden = text.index('scripts/build_garden.py --build-gib "$build_gib" --hosts "$VERIFY_HOSTS"')
    assert seed < builds[0]
    assert garden < builds[0]
    # The /build figure is the manifest's default, computed without a file read.
    assert 'volume_images.kind("build").default_size' in text
    assert text.index('kind("build").default_size') < garden
    # The override is generated in memory: build() and main() write the
    # repository's own override.
    assert "build_compose.build_text(" in text
    assert "build_compose.build(" not in text
    assert "build_compose.main(" not in text
    assert "host_count()" not in text


def test_every_image_build_site_carries_the_verify_host_count():
    """Both build sites write "aurora-prime-harness", whose per-host mountpoints exist
    only for the hosts its AURORA_HOSTS build argument names. A build site added
    without the argument fails here."""
    text = _script()
    builds = re.findall(r"^\s*docker (?:compose )?build\b.*$", text, re.M)
    assert builds, "the image build sites moved or were renamed"
    for line in builds:
        assert '--build-arg AURORA_HOSTS="$VERIFY_HOSTS"' in line, line
    assert "AURORA_HOSTS_ARG" not in text
    assert re.search(r"\$\{AURORA_HOSTS[:}]", text) is None


def test_the_removed_settings_and_steps_are_gone():
    text = _script()
    for gone in (
        "VERIFY_BUILD_DIR",
        "AURORA_BUILD_DIR",
        "image_host_count",
        "docker volume rm",
        "create_sense_volume.sh",
        "export COMPOSE_FILE=docker-compose.yml\n",
    ):
        assert gone not in text, gone


def test_the_scratch_layout_comes_from_the_manifest_and_one_unrecursive_chown():
    text = _script()
    assert 'scripts/volume_images.py names --hosts "$VERIFY_HOSTS"' in text
    assert 'mkdir -m 0755 "$AURORA_VOLUMES_DIR/sense"' in text
    chowns = [line for line in _commands(text) if "--entrypoint chown" in line]
    assert len(chowns) == 1, chowns
    (chown,) = chowns
    assert chown.strip().startswith("docker run --rm --network none --user 0 ")
    assert chown.count(" -v ") == 1
    assert '-v "$VERIFY_ROOT:/scratch"' in chown
    assert "aurora-prime-harness" in chown
    assert "65532:65532" in chown
    assert " -R" not in chown
    assert "--recursive" not in chown


def _cleanup_body(text):
    return text.split("cleanup() {", 1)[1].split("\n}\n", 1)[0]


def test_cleanup_reaches_nothing_outside_the_scratch_root():
    text = _script()
    body = _cleanup_body(text)
    assert 'docker rm -f "$STUB_CONTAINER"' in body
    assert "docker compose down --remove-orphans" in body
    assert "closed_compose down --remove-orphans" in body
    lines = _commands(body)
    (remover,) = [line for line in lines if "--entrypoint rm" in line]
    assert remover.strip().startswith("docker run --rm --network none --user 0 ")
    assert remover.count(" -v ") == 1
    assert '-v "$VERIFY_ROOT:/scratch"' in remover
    assert "--entrypoint rm aurora-prime-harness -rf /scratch/volumes /scratch/closed >" in remover
    removals = [
        line
        for line in lines
        if re.search(r"\brm -rf\b", line)
        and line is not remover
        and not line.lstrip().startswith("#")
    ]
    assert len(removals) == 1, removals
    assert removals[0].strip().startswith('rm -rf "$VERIFY_ROOT" ||')
    # The root is checked to be a .verify- directory before the trap is set.
    guard = text.index('case "$VERIFY_ROOT" in')
    assert "/.verify-" in text[guard : guard + 120]
    assert guard < text.index("trap cleanup EXIT")


def test_every_running_service_is_checked_for_its_uid_and_gid():
    text = _script()
    assert "docker compose ps --services --status running" in text
    assert 'docker compose exec -T "$svc" id -u' in text
    assert 'docker compose exec -T "$svc" id -g' in text
    assert '[ "$uid:$gid" = 65532:65532 ]' in text
    assert "recorder_$n viewer_$n stage_$n stage_console_$n" in text
    assert 'docker compose exec -T agent stat -c %u:%g "$path"' in text


def test_the_write_probes_cover_every_writing_service():
    text = _script()
    # The agent's roots come from the manifest, so a new kind is probed too.
    assert 'volume_images.mounts_for("agent", n, count)' in text
    assert "for path in $work_trees $agent_writable; do" in text
    for probe in (
        "/stage-state/.verify-probe",
        "/sense/.verify-probe",
        "/transcripts/.verify-probe",
    ):
        assert probe in text, probe
    assert "for svc in stage $further_stages; do" in text
    assert "for svc in recorder $further_recorders; do" in text
    assert "uds='/llm/sock$n/core.sock'" in text
    assert 'docker compose exec -T "recorder_$n"' in text


def test_the_books_and_shared_filesystem_checks_are_present():
    text = _script()
    assert "docker compose exec -T agent find /books ! -readable" in text
    assert "shares a filesystem with the host" in text
    assert "for root in /state /build; do" in text


def test_the_fail_closed_block_refuses_an_empty_root():
    text = _script()
    assert 'COMPOSE_PROJECT_NAME="${AURORA_VERIFY_PROJECT}_closed"' in text
    assert 'AURORA_VOLUMES_DIR="$VERIFY_ROOT/closed"' in text
    block = text.split('echo "==> an empty volumes root refuses to start the agent"', 1)[1]
    block = block.split('echo "ALL CONTAINER CHECKS PASSED"', 1)[0]
    assert "closed_compose up -d --no-deps agent" in block
    assert '"$VERIFY_ROOT/closed/"' in block
    assert "status=running" in block


def test_the_smoke_test_skips_beside_an_env_file_and_fits_a_two_host_run():
    # The docker-gated smoke test runs this script, which refuses where a .env
    # exists; that checkout must skip it rather than fail.
    path = ROOT / "tests" / "test_container_smoke.py"
    spec = importlib.util.spec_from_file_location("container_smoke", path)
    smoke = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(smoke)
    reasons = [mark.kwargs.get("reason") for mark in smoke.test_container_invariants.pytestmark]
    assert "docker not available" in reasons
    assert "verify runs only in a checkout without .env" in reasons
    assert any(r and "AURORA_CONTAINER_SMOKE=1" in r for r in reasons)
    assert smoke.VERIFY_TIMEOUT_SECONDS >= 1800
    text = path.read_text(encoding="utf-8")
    assert 'os.path.lexists(ROOT / ".env")' in text
    assert '["sh", str(ROOT / "scripts" / "verify_container.sh")]' in text


def _load_smoke():
    path = ROOT / "tests" / "test_container_smoke.py"
    spec = importlib.util.spec_from_file_location("container_smoke", path)
    smoke = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(smoke)
    return smoke


def _smoke_skip_conditions(smoke):
    return {
        mark.kwargs["reason"]: mark.args[0] for mark in smoke.test_container_invariants.pytestmark
    }


def test_the_smoke_test_skips_with_docker_and_no_env_unless_opted_in(monkeypatch):
    # Docker present and no .env: only the opt-in variable keeps the verify from
    # running. The test body is never called here.
    monkeypatch.delenv("AURORA_CONTAINER_SMOKE", raising=False)
    monkeypatch.setattr("shutil.which", lambda name: "/usr/bin/docker")
    monkeypatch.setattr("os.path.lexists", lambda path: False)
    conditions = _smoke_skip_conditions(_load_smoke())
    assert conditions["docker not available"] is False
    assert conditions["verify runs only in a checkout without .env"] is False
    opt_in = [v for r, v in conditions.items() if "AURORA_CONTAINER_SMOKE" in r]
    assert opt_in == [True]

    monkeypatch.setenv("AURORA_CONTAINER_SMOKE", "0")
    conditions = _smoke_skip_conditions(_load_smoke())
    assert [v for r, v in conditions.items() if "AURORA_CONTAINER_SMOKE" in r] == [True]

    monkeypatch.setenv("AURORA_CONTAINER_SMOKE", "1")
    conditions = _smoke_skip_conditions(_load_smoke())
    assert [v for r, v in conditions.items() if "AURORA_CONTAINER_SMOKE" in r] == [False]


def test_a_symlinked_vendor_directory_with_missing_assets_is_never_built(harness, tmp_path):
    tree, run, calls = harness
    live = tmp_path / "live-vendor"
    (live / "registry").mkdir(parents=True)
    (tree / "volumes").mkdir()
    (tree / "volumes" / "vendor").symlink_to(live)

    result = run(args=())

    assert result.returncode == 1
    assert "symlink" in result.stderr
    assert f"{tree}/volumes/vendor/registry/*.crate" in result.stderr
    assert calls() == []
    assert sorted(path.name for path in live.iterdir()) == ["registry"]


def test_a_vendor_directory_with_missing_assets_is_built(harness, tmp_path):
    tree, run, calls = harness
    (tree / "volumes" / "vendor").mkdir(parents=True)

    run(args=(), allow_refused=True)

    refused = tmp_path / "refused-calls.log"
    assert "build_vendor.sh" in refused.read_text(encoding="utf-8")
