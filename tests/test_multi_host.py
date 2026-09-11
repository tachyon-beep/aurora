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


def _compose_config(*files: str) -> str | None:
    """`docker compose config` for the given files, or None when unavailable.

    Mirrors the skip pattern in tests/test_video_containment.py: the check is
    meaningful only where Docker is installed, and the suite runs in
    environments where it is not.
    """
    import subprocess

    argv = ["docker", "compose"]
    for path in files:
        argv.extend(["-f", path])
    argv.append("config")
    try:
        done = subprocess.run(argv, cwd=ROOT, capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.SubprocessError):
        return None
    if done.returncode != 0:
        return None
    return done.stdout


def test_a_single_host_resolves_to_the_configuration_without_an_override(tmp_path) -> None:
    override = tmp_path / "single.yml"
    override.write_text(build_compose.build_text(1), encoding="utf-8")

    baseline = _compose_config("docker-compose.yml")
    if baseline is None:
        pytest.skip("docker compose config is not available in this environment")
    with_override = _compose_config("docker-compose.yml", str(override))

    assert with_override == baseline


def test_two_hosts_resolve_to_a_configuration_compose_accepts(tmp_path) -> None:
    override = tmp_path / "two.yml"
    override.write_text(build_compose.build_text(2), encoding="utf-8")

    resolved = _compose_config("docker-compose.yml", str(override))
    if resolved is None:
        pytest.skip("docker compose config is not available in this environment")

    assert "recorder_2" in resolved
    assert "/llm/sock2" in resolved
    # Host 1 keeps everything docker-compose.yml gives it.
    assert "/llm/sock" in resolved
    assert "target: /state" in resolved
