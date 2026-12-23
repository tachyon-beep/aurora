import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import compose_text

ROOT = Path(__file__).resolve().parents[1]

SERVICES = (
    "recorder",
    "agent",
    "diode",
    "sense",
    "viewer",
    "stage",
    "cloudflared",
    "stage_console",
)


def _read(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


def _service_block(name: str) -> str:
    compose = _read("docker-compose.yml")
    start = compose.index(f"\n  {name}:\n")
    for following in SERVICES[SERVICES.index(name) + 1 :]:
        marker = f"\n  {following}:\n"
        if marker in compose:
            return compose[start : compose.index(marker, start)]
    return compose[start : compose.index("\nnetworks:\n", start)]


def _pump_command() -> str:
    line = next(li for li in _read("entrypoint.sh").splitlines() if "pump.py" in li)
    return line.strip()


def test_host_preparation_builds_missing_offline_assets_before_the_garden() -> None:
    script = _read("scripts/prepare_host.sh")
    vendor = script.index("scripts/build_vendor.sh")
    garden = script.index("scripts/build_garden.py")

    assert vendor < garden
    for asset in (
        "vendor/registry",
        "vendor/lisp/bundle.lisp",
        "vendor/models/potion-base-8m/model.safetensors",
        "vendor/models/potion-base-8m/tokenizer.json",
        "vendor/models/potion-base-8m/config.json",
    ):
        assert asset in script


def test_every_advertised_quick_start_runs_host_preparation_before_compose() -> None:
    readme_quick_start = (
        _read("README.md").split("## Quick start", 1)[1].split("### Building the image", 1)[0]
    )
    agents_commands = (
        _read("AGENTS.md")
        .split("## Build, Test, and Development Commands", 1)[1]
        .split("## Coding Style", 1)[0]
    )
    site = _read("site/index.html")

    for text in (readme_quick_start, agents_commands):
        assert "scripts/prepare_host.sh" in text
        assert text.index("scripts/prepare_host.sh") < text.index("docker compose")
    for element_id in ("hero-command", "quickstart-code"):
        command = site.split(f'id="{element_id}"', 1)[1].split("</", 1)[0]
        assert "scripts/prepare_host.sh" in command
        assert command.index("scripts/prepare_host.sh") < command.index("docker compose")


def test_container_verifier_builds_missing_vendor_assets_before_images() -> None:
    script = _read("scripts/verify_container.sh")
    vendor = script.index("scripts/build_vendor.sh")

    assert "docker build " not in script
    assert vendor < script.index("docker compose build")


def test_entrypoint_starts_the_pump_before_handing_off_to_the_watchdog() -> None:
    script = _read("entrypoint.sh")
    command = _pump_command()

    assert command.endswith("&")
    assert script.index(command) < script.rindex("run_watchdog")


def test_the_entrypoint_ends_with_the_watchdog_of_the_first_host() -> None:
    script = _read("entrypoint.sh")
    lines = [line for line in script.splitlines() if line.strip()]

    assert lines[-3:] == ["cd /work", "set_primary_model 1", "run_watchdog"]
    assert not [line for line in lines if line.startswith("exec ")]


def _supervise(tmp_path, stub):
    """Run the entrypoint's run_watchdog in a workspace, with ``stub`` as the watchdog."""
    work, commands = tmp_path / "work", tmp_path / "bin"
    work.mkdir()
    commands.mkdir()
    (commands / "python").write_text(f"#!/bin/sh\necho start >> starts\n{stub}\n")
    (commands / "python").chmod(0o755)
    function = _read("entrypoint.sh").split("run_watchdog() {", 1)[1].split("\n}\n", 1)[0]
    script = f"set -eu\nrun_watchdog() {{{function}\n}}\nrun_watchdog\n".replace("sleep 2", ":")
    env = os.environ | {"PATH": f"{commands}:{os.environ['PATH']}"}
    done = subprocess.run(["sh", "-c", script], cwd=work, env=env, timeout=30)
    return done.returncode, len((work / "starts").read_text().split())


def test_a_watchdog_stopped_by_a_signal_is_started_again(tmp_path) -> None:
    # Tier 4 and a broken edit of watchdog.py exit with 1, which has to replace the container.
    stub = "[ $(wc -l <starts) -lt 3 ] || exit 1\nkill -9 $$"
    assert _supervise(tmp_path, stub) == (1, 3)


def test_a_watchdog_that_exits_is_left_to_the_container(tmp_path) -> None:
    assert _supervise(tmp_path, "exit 1") == (1, 1)


def test_a_watchdog_that_keeps_being_stopped_is_left_to_the_container(tmp_path) -> None:
    assert _supervise(tmp_path, "kill -9 $$") == (137, 4)


def test_an_agent_left_behind_is_stopped_before_the_next_watchdog(tmp_path) -> None:
    # Two agents would otherwise share one conversation and one workspace.
    ours, other = tmp_path / "work/agent.py", tmp_path / "other/agent.py"
    other.parent.mkdir()
    other.write_text("import time\ntime.sleep(60)\n")
    stub = (
        '[ "$(wc -l <starts)" -eq 1 ] || exit 1\n'
        f"cp {other} {ours}\n{sys.executable} {ours} &\necho $! >left\nsleep 0.5\nkill -9 $$"
    )
    peer = subprocess.Popen([sys.executable, str(other)])
    try:
        assert _supervise(tmp_path, stub) == (1, 2)
        left = Path(f"/proc/{(tmp_path / 'work/left').read_text().strip()}/stat")
        assert not left.exists() or left.read_text().rsplit(")", 1)[1].split()[0] == "Z"
        assert peer.poll() is None
    finally:
        peer.kill()
        peer.wait()


def test_a_crashing_pump_is_restarted_by_the_loop(tmp_path) -> None:
    # entrypoint.sh runs under set -e, which is not suspended inside a loop
    # body: an unguarded non-zero exit ends the restart loop for the life of
    # the container rather than restarting the pump.
    marker = tmp_path / "starts"
    command = _pump_command()
    command = command.replace(
        "python /usr/local/bin/pump.py", f"sh -c 'echo tick >> {marker}; exit 1'"
    )
    command = command.replace("sleep 5", "sleep 0.05")
    script = f"set -eu\n{command}\nsleep 0.6\nkill $! 2>/dev/null || true\n"

    subprocess.run(["sh", "-c", script], check=True, timeout=30)

    assert len(marker.read_text(encoding="utf-8").split()) >= 2


def test_the_image_ships_the_pump_outside_the_agent_workspace() -> None:
    # The entrypoint copies /opt/agent into /work, so a pump placed there would
    # become a file in the agent's own workspace and in the telemetry mirror.
    dockerfile = _read("Dockerfile")
    copy = next(line for line in dockerfile.splitlines() if "pump.py" in line)
    workspace = next(line for line in dockerfile.splitlines() if " /opt/agent/" in line)

    assert "/usr/local/bin/pump.py" in copy
    assert "/opt/agent" not in copy
    assert "pump.py" not in workspace


def test_the_image_precreates_the_pump_mountpoint() -> None:
    # Docker copies image-mountpoint ownership into a newly created empty
    # volume; a mkdir-only mountpoint arrives root-owned and the agent, which
    # runs as uid 65532, cannot write to it.
    dockerfile = _read("Dockerfile")
    mkdir_line = next(line for line in dockerfile.splitlines() if "mkdir -p /state" in line)
    chown_line = next(line for line in dockerfile.splitlines() if "chown appuser:appuser /" in line)

    assert "/pump" in mkdir_line
    assert "/pump" in chown_line


def test_the_pump_volume_is_mounted_into_the_agent_alone() -> None:
    services = compose_text.services(_read("docker-compose.yml"))
    image = "${AURORA_VOLUMES_DIR:-./volumes}/pump/data"

    assert (image, "/pump", False) in compose_text.mount_flags(services["agent"])
    holders = [
        name
        for name, body in services.items()
        if any(
            target == "/pump" or source == image
            for source, target, _ in compose_text.mount_flags(body)
        )
    ]
    assert holders == ["agent"]


def test_the_agent_receives_the_pump_resource_limits() -> None:
    agent = _service_block("agent")
    example = _read(".env.example")

    assert "PUMP_MAX_ENTRIES: ${PUMP_MAX_ENTRIES:-32}" in agent
    assert "PUMP_MAX_CONCURRENT: ${PUMP_MAX_CONCURRENT:-8}" in agent
    assert "PUMP_MAX_ENTRIES" in example
    assert "PUMP_MAX_CONCURRENT" in example


def test_the_recorder_bounds_its_connection_fan_out() -> None:
    # Under HTTP/1.1 keep-alive a connection holds a thread for its whole life,
    # and Linux counts threads against the pids cgroup.
    recorder = _service_block("recorder")

    assert "pids_limit: 512" in recorder
    assert "mem_limit: 512m" in recorder


def test_the_recorder_receives_the_operator_token_ceiling() -> None:
    assert "STREAM_TOKEN_HOURLY_MAX: ${STREAM_TOKEN_HOURLY_MAX:-}" in _service_block("recorder")
    assert "STREAM_TOKEN_HOURLY_MAX" not in _service_block("agent")


def test_the_shipped_template_permits_models_out_of_the_box() -> None:
    # Both lists commented out is a stack in which no declaration is permitted
    # and no socket binds.
    lines = _read(".env.example").splitlines()

    assert (
        "STREAM_MODEL_ALLOW_TEXT=deepseek/deepseek-v4-pro-0813,deepseek/deepseek-v4-flash,qwen/qwen3.8-max"
        in lines
    )
    assert "STREAM_MODEL_ALLOW_VISION=qwen/qwen3.7-flash" in lines
    for key in ("STREAM_MODEL_ALLOW_TEXT", "STREAM_MODEL_ALLOW_VISION"):
        assert [li for li in lines if li.lstrip("#").startswith(key + "=")][0].startswith(key + "=")


def test_the_shipped_template_states_both_stream_ceilings() -> None:
    lines = _read(".env.example").splitlines()

    assert "STREAM_TOKEN_HOURLY_MAX=200000" in lines
    assert "STREAM_HOURLY_MAX=30" in lines


def test_the_image_bakes_the_books_directory_into_a_read_only_surface() -> None:
    # /books is built from the gitignored books/ directory; only .gitkeep is
    # tracked so a fresh clone still builds, and .dockerignore keeps that
    # keep-file off the image so an empty directory yields an empty /books.
    dockerfile = _read("Dockerfile")
    copy = next(line for line in dockerfile.splitlines() if line.startswith("COPY books/"))
    workspace = next(line for line in dockerfile.splitlines() if " /opt/agent/" in line)

    assert copy == "COPY books/ /books/"
    assert "books" not in workspace
    assert "books/.gitkeep" in _read(".dockerignore").splitlines()
    gitignore = _read(".gitignore").splitlines()
    assert "books/*" in gitignore and "!books/.gitkeep" in gitignore
    assert (ROOT / "books" / ".gitkeep").is_file()


def test_the_garden_names_the_books_surface_factually() -> None:
    template = _read("scripts/build_garden.py")
    assert "read-only document files are present at /books." in template
    assert template.count("/books") == 1


def test_the_entrypoint_starts_a_loop_for_each_host_past_the_first() -> None:
    script = _read("entrypoint.sh")

    assert 'while [ "$n" -le "$AURORA_HOSTS" ]' in script
    assert "run_watchdog || true" in script


def test_every_further_host_gets_its_own_tree_socket_and_telemetry() -> None:
    script = _read("entrypoint.sh")

    assert 'seed_workspace "/work$n"' in script
    assert 'LLM_SOCKET_PATH="/llm/sock$n/core.sock"' in script
    assert 'TELEMETRY_DIR="/telemetry$n"' in script


def test_every_further_host_seeds_its_console_only_when_absent() -> None:
    script = _read("entrypoint.sh")

    assert '[ -e "/llm/console$n/console.json" ]' in script


def test_saltmere_seeds_one_distinct_document_per_workspace_and_reset(tmp_path, monkeypatch):
    image = tmp_path / "image"
    image.mkdir()
    monkeypatch.setenv("AURORA_COLLECTION", "saltmere")
    monkeypatch.setenv("HOME", str(tmp_path))

    def git(path, *args):
        return subprocess.check_output(["git", "-C", str(path), *args])

    git(image, "init", "-q")
    git(image, "config", "user.name", "fixture")
    git(image, "config", "user.email", "fixture@example.org")
    git(image, "commit", "--allow-empty", "-qm", "initial")
    git(image, "tag", "baseline")
    setup = _read("entrypoint.sh").split("set_primary_model() {", 1)[0]
    setup = setup.replace("/opt/agent", str(image)).replace(
        "/usr/local/share/aurora/saltmere", str(ROOT / "seeds/saltmere")
    )
    fragments = set()
    for name in ("work", "work2", "work3", "work4"):
        work = tmp_path / name
        work.mkdir()
        subprocess.run(["sh", "-ec", setup + 'seed_workspace "$1"', "sh", str(work)], check=True)
        assert git(work, "ls-files").splitlines() == [b"saltmere.md"]
        original = (work / "saltmere.md").read_bytes()
        assert git(work, "show", "baseline:saltmere.md") == original
        assert original == (ROOT / "seeds/saltmere" / f"{name}.md").read_bytes()
        fragments.add(original)
    assert len(fragments) == 4


def test_new_and_restored_workspaces_copy_the_stock_tree_without_tracker(tmp_path) -> None:
    image = tmp_path / "image"
    (image / ".git").mkdir(parents=True)
    (image / ".git/HEAD").write_text("baseline")
    (image / "agent.py").write_text("stock")
    setup = _read("entrypoint.sh").split("set_primary_model() {", 1)[0]
    setup = setup.replace("/work", str(tmp_path / "work")).replace("/opt/agent", str(image))

    def seed(work):
        work.mkdir()
        subprocess.run(["sh", "-ec", setup + 'seed_workspace "$1"', "sh", str(work)], check=True)
        assert sorted(path.name for path in work.iterdir()) == [".git", "agent.py"]
        assert (work / ".git/HEAD").read_text() == "baseline"
        assert (work / "agent.py").read_text() == "stock"

    primary = tmp_path / "work"
    peer = tmp_path / "work2"
    seed(primary)
    (primary / "agent.py").write_text("primary edit")
    seed(peer)
    (peer / "agent.py").write_text("peer edit")
    shutil.rmtree(peer)
    seed(peer)
    assert (primary / "agent.py").read_text() == "primary edit"


def test_the_further_host_loops_run_before_the_handoff_to_host_one() -> None:
    script = _read("entrypoint.sh")

    assert script.index('while [ "$n" -le "$AURORA_HOSTS" ]') < script.rindex("run_watchdog")


def test_the_build_area_is_one_shared_development_environment() -> None:
    # Operator ruling, 2026-09-11: /build is shared by every host and
    # deconflicting it is the hosts' own responsibility, which is the point.
    # Any host's incarnation boundary clears it for all of them, which also
    # keeps the garden's statement that /build is cleared when the workspace is reset
    # true at every host count. Scoping it per host would falsify that.
    script = _read("entrypoint.sh")

    assert "/build/host" not in script
    assert "BUILD_DIR" not in script
    assert "CARGO_HOME" not in script


def test_the_per_host_supervisor_runs_in_the_background() -> None:
    # Without the trailing &, the entrypoint blocks inside host 2's supervisor
    # loop, host 1's watchdog is never exec'd, and host 1 has no agent at all.
    script = _read("entrypoint.sh")
    loop = script.split('while [ "$n" -le "$AURORA_HOSTS" ]', 1)[1]

    assert "\n    ) &\n" in loop
    assert loop.index("\n    ) &\n") < loop.index("n=$((n + 1))")


def test_a_failed_tree_restore_does_not_end_the_host() -> None:
    # The loop body inherits set -e. An agent (or a sibling, since hosts share
    # each other's trees) can leave a mode-000 directory behind, which would
    # make the wipe exit non-zero and end that host for the life of the
    # container. Modes are restored first and every step tolerates failure, so
    # a bad iteration retries rather than terminating the host.
    script = _read("entrypoint.sh")
    loop = script.split("while true; do", 1)[1]

    assert 'chmod -R u+rwX "/work$n" 2>/dev/null || true' in loop
    assert 'find "/work$n" -mindepth 1 -maxdepth 1 -exec rm -rf {} + 2>/dev/null || true' in loop
    assert 'seed_workspace "/work$n" && break' in loop


def test_a_single_host_entrypoint_starts_no_further_loop(tmp_path) -> None:
    # The loop body must not execute at AURORA_HOSTS=1, which is the whole of
    # the "works the same" guarantee inside the container. Run the REAL loop
    # lifted from entrypoint.sh, not a hand-written copy of it: a copy would
    # keep passing if the file's own counter started at 1.
    marker = tmp_path / "started"
    real = _read("entrypoint.sh")
    counter = next(li for li in real.splitlines() if li.strip().startswith("n="))
    head = 'AURORA_HOSTS="${AURORA_HOSTS:-1}"'
    assert head in real

    script = f"""set -eu
{head}
{counter}
while [ "$n" -le "$AURORA_HOSTS" ]; do
    echo tick >> {marker}
    n=$((n + 1))
done
"""
    subprocess.run(["sh", "-c", script], check=True, timeout=30)

    assert not marker.exists(), "a further-host loop ran at AURORA_HOSTS=1"


def test_the_further_host_counter_starts_past_host_one() -> None:
    # Pins the counter the test above lifts, so an off-by-one cannot make both
    # of them agree on the wrong value.
    script = _read("entrypoint.sh")
    loop_start = script.index('while [ "$n" -le "$AURORA_HOSTS" ]')

    assert "\nn=2\n" in script[:loop_start]


def test_a_host_tree_is_emptied_rather_than_removed() -> None:
    # /workN is a tmpfs mountpoint: rm -rf on it exits 1 with EBUSY, and the
    # loop body's inherited set -e would end that host for the life of the
    # container. The test below runs on a plain directory and cannot catch
    # this, so pin the idiom in the script itself.
    script = _read("entrypoint.sh")

    assert 'find "/work$n" -mindepth 1 -maxdepth 1 -exec rm -rf {} +' in script
    assert 'rm -rf "/work$n"' not in script


def test_a_crashing_host_watchdog_is_restarted_with_a_fresh_tree(tmp_path) -> None:
    # The supervisor loop is a further host's equivalent of the container
    # replacement tier that only host 1 has.
    work = tmp_path / "work2"
    seed = tmp_path / "opt"
    seed.mkdir()
    (seed / "agent.py").write_text("seed\n", encoding="utf-8")
    marker = tmp_path / "starts"
    script = f"""set -eu
mkdir -p "{work}"
cp -r "{seed}/." "{work}/"
(
    while true; do
        cd "{work}"
        cat agent.py >> {marker}
        sh -c 'echo edited > agent.py; exit 1' || true
        cd /
        find "{work}" -mindepth 1 -maxdepth 1 -exec rm -rf {{}} +
        cp -r "{seed}/." "{work}/"
        sleep 0.05
    done
) &
sleep 0.4
kill $! 2>/dev/null || true
"""
    subprocess.run(["sh", "-c", script], check=True, timeout=30)

    # Every iteration begins with a tree restored from the image, so each
    # recorded line is the seed rather than the edit the previous one made.
    recorded = marker.read_text(encoding="utf-8").split()
    assert len(recorded) >= 2
    assert set(recorded) == {"seed"}


def _entrypoint_checked_paths() -> set[str]:
    script = _read("entrypoint.sh")
    checked: set[str] = set()
    for line in script.splitlines():
        match = re.match(r"\s*for mount_root in (.+); do$", line)
        if match:
            checked.update(word.strip('"') for word in match.group(1).split())
    return checked


def _manifest_agent_targets() -> set[str]:
    sys.path.insert(0, str(ROOT / "scripts"))
    try:
        import volume_images
    finally:
        sys.path.remove(str(ROOT / "scripts"))

    return {
        target for kind in volume_images.KINDS for role, target, _ in kind.mounts if role == "agent"
    }


def _dockerfile_mountpoint_text() -> str:
    text = _read("Dockerfile")
    start = text.index("RUN mkdir -p /state")
    return text[start : text.index("USER appuser", start)]


def test_the_entrypoint_checks_exactly_the_manifest_agent_targets() -> None:
    manifest = {target.format(n="") for target in _manifest_agent_targets()}
    manifest_further = {target.format(n="$n") for target in _manifest_agent_targets()}
    expected = manifest | manifest_further

    assert _entrypoint_checked_paths() == expected


def test_the_image_makes_every_manifest_agent_mountpoint() -> None:
    text = _dockerfile_mountpoint_text()
    targets = {target.format(n="") for target in _manifest_agent_targets()}
    further = {target.format(n="$n") for target in _manifest_agent_targets()} - targets

    for target in targets:
        assert re.search(rf"(?<![\w/]){re.escape(target)}(?![\w/])", text), target
    for target in further:
        assert f'"{target}"' in text, target
    # the image also makes mountpoints for volumes that are not the agent's
    for extra in ("/vendor", "/corpus", "/sense"):
        assert extra in text


def test_the_entrypoint_never_lists_reads_or_copies_state() -> None:
    script = _read("entrypoint.sh")

    for line in script.splitlines():
        if "/state" in line:
            assert not re.search(r"\b(ls|find|cat|cp|rm|chmod|chown)\b", line), line


def test_each_mount_root_check_is_guarded_and_names_no_other_command() -> None:
    script = _read("entrypoint.sh")
    calls = [li for li in script.splitlines() if "warn_if_unbounded " in li]

    assert len(calls) == 2
    for line in calls:
        assert line.rstrip().endswith("|| true"), line
    function = script.split("warn_if_unbounded() {", 1)[1].split("\n}\n", 1)[0]
    assert function.rstrip().endswith("|| true")
    assert "stat -c %d" in function
    assert "exit" not in function


def test_the_shared_filesystem_warning_is_factual_and_on_stderr() -> None:
    script = _read("entrypoint.sh")

    assert (
        'echo "warning: $1 shares a filesystem with the host; its size boundary is absent" >&2'
        in script
    )


def _run_warning_function(tmp_path) -> str:
    script = _read("entrypoint.sh")
    function = (
        "warn_if_unbounded() {"
        + script.split("warn_if_unbounded() {", 1)[1].split("\n}\n", 1)[0]
        + "\n}\n"
    )
    vendor = tmp_path / "vendor"
    vendor.mkdir()
    function = function.replace("/vendor", str(vendor))
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    stub = bin_dir / "stat"
    roots = [tmp_path / name for name in ("a", "b")]
    for root in roots:
        root.mkdir()
    stub.write_text(
        f'#!/bin/sh\ncase "$3" in\n    "{roots[0]}"|"{vendor}") echo 7;;\n    *) echo 9;;\nesac\n'
    )
    stub.chmod(0o755)
    run = f'set -eu\n{function}\nfor r in {roots[0]} {roots[1]} {tmp_path}/missing; do warn_if_unbounded "$r" || true; done\n'
    result = subprocess.run(
        ["sh", "-c", run],
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
        env={"PATH": f"{bin_dir}:/usr/bin:/bin"},
    )
    assert result.stdout == ""
    return result.stderr


def test_only_a_mount_root_on_the_host_filesystem_draws_the_warning(tmp_path) -> None:
    stderr = _run_warning_function(tmp_path)

    assert stderr == (
        f"warning: {tmp_path}/a shares a filesystem with the host; its size boundary is absent\n"
    )
