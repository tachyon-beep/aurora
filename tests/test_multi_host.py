import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import build_compose  # noqa: E402


def _write_env(tmp_path: Path, body: str) -> Path:
    source = tmp_path / ".env"
    source.write_text(body, encoding="utf-8")
    return source


def test_a_single_host_generates_no_services() -> None:
    assert build_compose.build_text(1) == build_compose.HEADER + "services: {}\n"


def test_an_absent_host_count_is_one(tmp_path: Path) -> None:
    assert build_compose.host_count(_write_env(tmp_path, "LLM_MODEL=x\n")) == 1


def test_an_empty_host_count_is_one(tmp_path: Path) -> None:
    assert build_compose.host_count(_write_env(tmp_path, "AURORA_HOSTS=\n")) == 1


def test_the_host_count_is_read_from_the_environment_file(tmp_path: Path) -> None:
    assert build_compose.host_count(_write_env(tmp_path, "AURORA_HOSTS=3\n")) == 3


def test_a_commented_host_count_is_not_an_assignment(tmp_path: Path) -> None:
    assert build_compose.host_count(_write_env(tmp_path, "#AURORA_HOSTS=4\n")) == 1


def test_a_host_count_that_is_not_a_number_is_refused(tmp_path: Path) -> None:
    with pytest.raises(SystemExit):
        build_compose.host_count(_write_env(tmp_path, "AURORA_HOSTS=many\n"))


def test_a_host_count_below_one_is_refused(tmp_path: Path) -> None:
    with pytest.raises(SystemExit):
        build_compose.host_count(_write_env(tmp_path, "AURORA_HOSTS=0\n"))


def test_a_host_count_beyond_the_maximum_is_refused(tmp_path: Path) -> None:
    body = f"AURORA_HOSTS={build_compose.MAX_HOSTS + 1}\n"
    with pytest.raises(SystemExit):
        build_compose.host_count(_write_env(tmp_path, body))


def test_building_writes_the_override_and_reports_the_count(tmp_path: Path) -> None:
    dest = tmp_path / "docker-compose.override.yml"
    source = _write_env(tmp_path, "AURORA_HOSTS=1\n")

    assert build_compose.build(dest=dest, source=source) == 1
    assert dest.read_text(encoding="utf-8") == build_compose.HEADER + "services: {}\n"


def test_host_preparation_generates_the_compose_override() -> None:
    script = (ROOT / "scripts/prepare_host.sh").read_text(encoding="utf-8")

    assert "scripts/build_compose.py" in script


def test_the_generated_override_is_not_committed() -> None:
    ignored = (ROOT / ".gitignore").read_text(encoding="utf-8")

    assert "docker-compose.override.yml" in ignored


def test_verification_runs_against_a_single_host_stack() -> None:
    script = (ROOT / "scripts/verify_container.sh").read_text(encoding="utf-8")
    pin = "export COMPOSE_FILE=docker-compose.yml"

    assert pin in script
    assert script.index(pin) < script.index("docker compose build")


def test_host_ports_are_offset_by_ten_per_host() -> None:
    assert build_compose.ports(1) == (8090, 8091, 8092)
    assert build_compose.ports(2) == (8100, 8101, 8102)
    assert build_compose.ports(3) == (8110, 8111, 8112)


def test_a_per_host_setting_falls_back_to_the_global_of_the_same_name() -> None:
    assert build_compose.fallback(2, "LLM_MODEL") == "${HOST2_LLM_MODEL:-${LLM_MODEL:-}}"


def test_a_per_host_port_does_not_fall_back_to_the_global() -> None:
    # The unsuffixed port variables belong to host 1; a fallback would collide.
    assert build_compose.port_var(2, "VIEWER_HOST_PORT", 8100) == "${HOST2_VIEWER_HOST_PORT:-8100}"


def test_two_hosts_generate_the_second_host_services() -> None:
    text = build_compose.build_text(2)

    for service in ("  recorder_2:", "  viewer_2:", "  stage_2:"):
        assert service in text
    for absent in ("  recorder_3:", "  viewer_3:", "  stage_3:"):
        assert absent not in text


def test_two_hosts_generate_the_second_host_volumes() -> None:
    text = build_compose.build_text(2)

    for volume in ("transcripts_2", "llm_sock_2", "llm_console_2", "telemetry_2", "stage_state_2"):
        assert f"  {volume}: {{}}" in text


def test_three_hosts_generate_both_further_hosts() -> None:
    text = build_compose.build_text(3)

    for service in ("  recorder_2:", "  recorder_3:", "  stage_3:", "  viewer_3:"):
        assert service in text


def test_the_second_recorder_carries_its_own_upstream_and_transcripts() -> None:
    text = build_compose.build_text(2)

    assert "LLM_BASE_URL: ${HOST2_LLM_BASE_URL:-${LLM_BASE_URL:-}}" in text
    assert "LLM_API_KEY: ${HOST2_LLM_API_KEY:-${LLM_API_KEY:-}}" in text
    assert "- transcripts_2:/transcripts" in text
    assert "- llm_sock_2:/llm/sock" in text
    assert "- llm_console_2:/llm/console:ro" in text


def test_the_second_stage_reads_its_own_lineage_and_the_shared_diode() -> None:
    text = build_compose.build_text(2)

    assert "- transcripts_2:/transcripts:ro" in text
    assert "- telemetry_2:/telemetry:ro" in text
    assert "- diode:/diode:ro" in text
    assert "- stage_state_2:/stage-state" in text
    assert "SENSE_DIR: /sense" in text


def test_the_second_stage_binds_its_ports_to_loopback_only() -> None:
    text = build_compose.build_text(2)

    assert '"127.0.0.1:${HOST2_STAGE_STREAM_PORT:-8101}:8091"' in text
    assert '"127.0.0.1:${HOST2_STAGE_CONSOLE_PORT:-8102}:8092"' in text
    assert '"127.0.0.1:${HOST2_VIEWER_HOST_PORT:-8100}:8090"' in text


def test_no_generated_service_reaches_the_state_volume() -> None:
    # The stage never mounts /state; nor does any viewer.
    assert "state:/state" not in build_compose.build_text(4)


def test_the_generated_override_carries_no_environment_value(monkeypatch) -> None:
    # Placeholders only: the generator must never read a value, let alone a key.
    monkeypatch.setenv("LLM_API_KEY", "sk-should-never-appear")
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-also-never")
    monkeypatch.setenv("STAGE_CONSOLE_TOKEN", "token-never")

    text = build_compose.build_text(3)

    for secret in ("sk-should-never-appear", "sk-also-never", "token-never"):
        assert secret not in text


def test_the_agent_service_gains_each_further_host_mount() -> None:
    text = build_compose.build_text(3)

    for n in (2, 3):
        assert f"- llm_sock_{n}:/llm/sock{n}:ro" in text
        assert f"- llm_console_{n}:/llm/console{n}" in text
        assert f"- telemetry_{n}:/telemetry{n}" in text


def test_the_agent_service_gains_a_working_tree_for_each_further_host() -> None:
    text = build_compose.build_text(3)

    assert "- /work2:size=8g,uid=1000,gid=1000" in text
    assert "- /work3:size=8g,uid=1000,gid=1000" in text


def test_the_agent_service_does_not_restate_its_own_mounts() -> None:
    # Compose appends list entries, so restating host 1's mounts would duplicate
    # them. The override adds and never replaces.
    text = build_compose.build_text(2)

    assert "- llm_sock:/llm/sock:ro" not in text
    assert "- state:/state" not in text
    assert "- /work:size=8g" not in text


def test_the_agent_service_carries_no_resource_overrides() -> None:
    # Operator decision: container limits are not raised by this change.
    text = build_compose.build_text(4)

    assert "mem_limit" not in text.split("  recorder_2:")[0]
    assert "cpus:" not in text


def test_the_agent_environment_names_the_host_count_and_each_sibling_model() -> None:
    # Attribution: a host that reads its own environment learns that others
    # exist and what they run. This is deliberate; do not remove it.
    text = build_compose.build_text(3)

    assert 'AURORA_HOSTS: "3"' in text
    assert "HOST2_LLM_MODEL: ${HOST2_LLM_MODEL:-${LLM_MODEL:-}}" in text
    assert "HOST3_LLM_MODEL: ${HOST3_LLM_MODEL:-${LLM_MODEL:-}}" in text


def test_the_agent_environment_carries_each_hosts_cognition_knobs() -> None:
    text = build_compose.build_text(2)

    assert (
        "HOST2_CONTEXT_WINDOW_TOKENS: ${HOST2_CONTEXT_WINDOW_TOKENS:-${CONTEXT_WINDOW_TOKENS:-120000}}"
        in text
    )
    assert "HOST2_CONTEXT_WINDOW_EVICTION_TOKENS:" in text
    assert "HOST2_REASONING_EFFORT: ${HOST2_REASONING_EFFORT:-${REASONING_EFFORT:-}}" in text


def test_both_services_building_the_harness_image_get_the_host_count() -> None:
    text = build_compose.build_text(2)
    agent_block = text.split("  recorder:")[0]
    recorder_block = text.split("  recorder:")[1].split("  recorder_2:")[0]

    assert 'AURORA_HOSTS: "2"' in agent_block
    assert 'AURORA_HOSTS: "2"' in recorder_block


def test_the_agent_service_is_never_given_a_network() -> None:
    # network_mode: none is the containment boundary; the override must not
    # add an interface at any host count.
    text = build_compose.build_text(4)
    agent_block = text.split("  recorder:")[0]

    assert "networks" not in agent_block
    assert "network_mode" not in agent_block


def test_the_agent_service_is_never_given_a_credential() -> None:
    text = build_compose.build_text(4)
    agent_block = text.split("  recorder:")[0]

    for key in ("LLM_API_KEY", "OPENROUTER_API_KEY", "ELEVENLABS_API_KEY", "STAGE_SUMMARY_API_KEY"):
        assert key not in agent_block


def _service_blocks(resolved: str) -> list[tuple[str, str]]:
    """Each service's name and its own text from `docker compose config` output.

    Split on the two-space service headings inside the services: section, so a
    check about one service cannot accidentally read another's lines.
    """
    body = resolved.split("\nservices:\n", 1)[-1]
    blocks: list[tuple[str, str]] = []
    current: str | None = None
    lines: list[str] = []
    for line in body.splitlines():
        heading = re.fullmatch(r"  ([A-Za-z0-9_.-]+):", line)
        if heading:
            if current is not None:
                blocks.append((current, "\n".join(lines)))
            current, lines = heading.group(1), []
            continue
        if line and not line.startswith("  "):
            break
        lines.append(line)
    if current is not None:
        blocks.append((current, "\n".join(lines)))
    return blocks


class ComposeUnavailable(Exception):
    """Docker is not installed here, so the check cannot run at all."""


class ComposeRejected(Exception):
    """Docker ran and refused the configuration. This is a failure, not a skip."""


def _compose_config(*files: str) -> str:
    """`docker compose config` for the given files.

    Mirrors the skip pattern in tests/test_video_containment.py: the check is
    meaningful only where Docker is installed, and the suite runs in
    environments where it is not. The two outcomes are kept apart on purpose. A
    missing Docker is a skip; a compose *rejection* of a generated override is
    the very thing these tests exist to catch, so it raises and fails rather
    than reporting the same "skipped" as an absent Docker.
    """
    import subprocess

    argv = ["docker", "compose"]
    for path in files:
        argv.extend(["-f", path])
    argv.append("config")
    try:
        done = subprocess.run(argv, cwd=ROOT, capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.SubprocessError) as exc:
        raise ComposeUnavailable(str(exc)) from exc
    if done.returncode != 0:
        text = (done.stderr or done.stdout or "").strip()
        if "docker" in text.lower() and (
            "not found" in text.lower() or "cannot connect" in text.lower()
        ):
            raise ComposeUnavailable(text)
        raise ComposeRejected(text)
    return done.stdout


def test_a_single_host_resolves_to_the_configuration_without_an_override(tmp_path) -> None:
    override = tmp_path / "single.yml"
    override.write_text(build_compose.build_text(1), encoding="utf-8")

    try:
        baseline = _compose_config("docker-compose.yml")
    except ComposeUnavailable:
        pytest.skip("docker compose config is not available in this environment")
    with_override = _compose_config("docker-compose.yml", str(override))

    assert with_override == baseline


def test_two_hosts_resolve_to_a_configuration_compose_accepts(tmp_path) -> None:
    override = tmp_path / "two.yml"
    override.write_text(build_compose.build_text(2), encoding="utf-8")

    try:
        resolved = _compose_config("docker-compose.yml", str(override))
    except ComposeUnavailable:
        pytest.skip("docker compose config is not available in this environment")

    assert "recorder_2" in resolved
    assert "target: /llm/sock2" in resolved
    # Host 1 keeps everything docker-compose.yml gives it. Assert on the
    # resolved mount targets: "/llm/sock" is a substring of "/llm/sock2", so a
    # bare containment check here would pass on host 2's mount alone.
    assert "target: /llm/sock\n" in resolved
    assert "target: /state" in resolved
    assert "target: /work" not in resolved  # /work is tmpfs, not a mount


def test_every_generated_viewer_is_alone_on_its_own_network(tmp_path) -> None:
    # CLAUDE.md: "the viewer is read-only, loopback-only, and on no shared
    # network", and host 1's viewer "remains the sole occupant of the compose
    # default network". A generated viewer left without a network would join
    # the default one and falsify both.
    override = tmp_path / "three.yml"
    override.write_text(build_compose.build_text(3), encoding="utf-8")

    try:
        resolved = _compose_config("docker-compose.yml", str(override))
    except ComposeUnavailable:
        pytest.skip("docker compose config is not available in this environment")

    on_default = [name for name, block in _service_blocks(resolved) if "      default:" in block]

    assert on_default == ["viewer"], f"default network is shared with {on_default}"


# ---------- the agent image's per-host mountpoints (plan Task 4) ----------


def test_the_image_takes_the_host_count_as_a_build_argument() -> None:
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")

    assert "ARG AURORA_HOSTS=1" in dockerfile


def test_the_image_creates_a_mountpoint_for_each_further_host() -> None:
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    creation = dockerfile.split("ARG AURORA_HOSTS=1", 1)[1]

    for path in ('"/llm/sock$n"', '"/llm/console$n"', '"/telemetry$n"'):
        assert path in creation
    assert 'chown appuser:appuser "/llm/sock$n"' in creation


def test_the_further_host_mountpoints_are_made_before_the_image_drops_root() -> None:
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")

    assert dockerfile.index("ARG AURORA_HOSTS=1") < dockerfile.index("\nUSER appuser")


def test_a_failed_per_host_mountpoint_fails_the_build() -> None:
    # A while loop's exit status is its last body command's, so without an
    # explicit exit the build would report success having produced an image
    # with root-owned mountpoints the capability-dropped agent cannot write.
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    creation = dockerfile.split("ARG AURORA_HOSTS=1", 1)[1].split("USER appuser", 1)[0]

    assert creation.count("|| exit 1") == 2
    assert "&& n=2 \\" in creation


def test_the_image_copy_allowlist_gains_no_human_documentation() -> None:
    # Invariant 4: README.md, CLAUDE.md, docs/ and tests/ never enter the image.
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    copies = [line for line in dockerfile.splitlines() if line.startswith("COPY ")]

    for line in copies:
        for banned in ("README.md", "CLAUDE.md", "docs/", "tests/"):
            assert banned not in line


# ---------- ordering and the viewer's own network ----------


def test_the_agent_waits_on_every_hosts_recorder() -> None:
    text = build_compose.build_text(3)

    assert "    depends_on:\n      - recorder_2\n      - recorder_3\n" in text


def test_each_generated_viewer_declares_a_network_of_its_own() -> None:
    text = build_compose.build_text(3)

    assert "networks: [viewer_2]" in text
    assert "networks: [viewer_3]" in text
    assert "  viewer_2: {}" in text
    assert "  viewer_3: {}" in text


def test_a_single_host_declares_no_networks_of_its_own() -> None:
    assert "networks" not in build_compose.build_text(1)
