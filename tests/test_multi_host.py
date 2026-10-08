import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import build_compose  # noqa: E402
import compose_text  # noqa: E402

SOURCE_ROOT = "${AURORA_VOLUMES_DIR:-./volumes}"


def _image(name: str) -> str:
    """The bind source of one bounded image's data/ directory."""
    return f"{SOURCE_ROOT}/{name}/data"


def _mounts(text: str, service: str) -> list[tuple[str, str, bool]]:
    """One service's (source, target, read_only) mounts, sorted."""
    return sorted(compose_text.mount_flags(compose_text.services(text)[service]))


def _write_env(tmp_path: Path, body: str) -> Path:
    source = tmp_path / ".env"
    source.write_text(body, encoding="utf-8")
    return source


def _override_block(text: str, service: str) -> str:
    """One service's own lines from the generated override text.

    A service heading sits at two spaces and its keys at four or more, so the
    block ends at the next heading or at a top-level key. Slicing first keeps a
    check about one service from being satisfied by another service's identical
    line: the generator emits the same host count as an agent build argument, an
    agent environment variable and a recorder build argument.
    """
    head = f"  {service}:\n"
    assert head in text, f"the override declares no {service} service"
    body = text.split(head, 1)[1]
    lines: list[str] = []
    for line in body.splitlines(keepends=True):
        if line.strip() and not line.startswith("    "):
            break
        lines.append(line)
    return "".join(lines)


def _indented_section(block: str, header: str, indent: str) -> str:
    """The entries of one mapping inside a service block.

    `header` is the key's own line; the section is the run of lines below it at
    `indent`. Build arguments sit at eight spaces and environment variables at
    six, so asking for one never returns the other.
    """
    assert header in block, f"the service declares no {header.strip()}"
    rest = block.split(header, 1)[1]
    lines: list[str] = []
    for line in rest.splitlines(keepends=True):
        if not line.startswith(indent):
            break
        lines.append(line)
    return "".join(lines)


def _build_args(text: str, service: str) -> str:
    """The service's `build.args` entries alone."""
    return _indented_section(_override_block(text, service), "    build:\n      args:\n", " " * 8)


def _environment(text: str, service: str) -> str:
    """The service's `environment` entries alone."""
    return _indented_section(_override_block(text, service), "    environment:\n", " " * 6)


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


def test_verification_runs_the_override_it_generates_into_its_scratch_root() -> None:
    script = (ROOT / "scripts/verify_container.sh").read_text(encoding="utf-8")
    pin = 'export COMPOSE_FILE="docker-compose.yml:$VERIFY_ROOT/override.yml"'

    assert pin in script
    assert script.index(pin) < script.index("docker compose build")
    assert "docker-compose.override.yml" not in script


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

    for service in ("  recorder_2:", "  viewer_2:", "  stage_2:", "  stage_console_2:"):
        assert service in text
    for absent in ("  recorder_3:", "  viewer_3:", "  stage_3:", "  stage_console_3:"):
        assert absent not in text


def test_two_hosts_bind_the_second_host_images() -> None:
    services = compose_text.services(build_compose.build_text(2))
    sources = {
        source for body in services.values() for source, _, _ in compose_text.mount_flags(body)
    }

    for image in ("transcripts_2", "llm_sock_2", "llm_console_2", "telemetry_2", "stage_state_2"):
        assert _image(image) in sources


def test_three_hosts_generate_both_further_hosts() -> None:
    text = build_compose.build_text(3)

    for service in (
        "  recorder_2:",
        "  recorder_3:",
        "  stage_3:",
        "  viewer_3:",
        "  stage_console_3:",
    ):
        assert service in text


def test_the_second_recorder_carries_its_own_upstream_and_transcripts() -> None:
    # Each mount is pinned with its flag. A source and target alone would also
    # match a read-only variant of the same mount, and a recorder that cannot
    # write its transcripts or bind its socket is a host that never reaches a
    # model.
    text = build_compose.build_text(2)
    block = _override_block(text, "recorder_2")

    assert "      LLM_BASE_URL: ${LLM_BASE_URL:-}\n" in block
    assert "      LLM_API_KEY: ${LLM_API_KEY:-}\n" in block
    assert "      HOST_LLM_BASE_URL: ${HOST2_LLM_BASE_URL:-}\n" in block
    assert "      HOST_LLM_API_KEY: ${HOST2_LLM_API_KEY:-}\n" in block
    assert _mounts(text, "recorder_2") == [
        (_image("llm_console_2"), "/llm/console", True),
        (_image("llm_sock_2"), "/llm/sock", False),
        (_image("transcripts_2"), "/transcripts", False),
    ]


def test_each_generated_recorder_is_told_its_own_hosts_console() -> None:
    # The recorder writes /llm/sock/README.md from this path. Left at the
    # single-host default it would tell every further host to write its stream
    # declaration into host 1's console file.
    text = build_compose.build_text(3)

    for n in (2, 3):
        environment = _environment(text, f"recorder_{n}")
        assert f"      AGENT_CONSOLE_FILE: /llm/console{n}/console.json\n" in environment


def test_the_second_stage_reads_its_own_lineage_and_the_shared_diode() -> None:
    text = build_compose.build_text(2)
    block = _override_block(text, "stage_2")

    assert _mounts(text, "stage_2") == [
        (_image("diode"), "/diode", True),
        (f"{SOURCE_ROOT}/sense", "/sense", True),
        (_image("stage_state_2"), "/stage-state", False),
        (_image("telemetry_2"), "/telemetry", True),
        (_image("transcripts_2"), "/transcripts", True),
    ]
    assert "      SENSE_DIR: /sense\n" in block


def test_the_second_stage_binds_its_ports_to_loopback_only() -> None:
    # Host ports are unchanged by the console split: host 2's console is still
    # on 8102, now published by stage_console_2 rather than by stage_2.
    text = build_compose.build_text(2)

    stage = _override_block(text, "stage_2")
    console = _override_block(text, "stage_console_2")
    assert '"127.0.0.1:${HOST2_STAGE_STREAM_PORT:-8101}:8091"' in stage
    assert '"127.0.0.1:${HOST2_STAGE_CONSOLE_PORT:-8102}:8092"' in console
    assert ":8092" not in stage
    assert '"127.0.0.1:${HOST2_VIEWER_HOST_PORT:-8100}:8090"' in _override_block(text, "viewer_2")


def test_each_generated_stage_serves_the_stream_page_alone() -> None:
    text = build_compose.build_text(3)

    for n in (2, 3):
        environment = _environment(text, f"stage_{n}")
        assert "      STAGE_ROLE: stream\n" in environment
        assert "STAGE_CONSOLE_TOKEN" not in _override_block(text, f"stage_{n}")
        assert "networks: [stream]" in _override_block(text, f"stage_{n}")


def test_each_generated_console_carries_its_hosts_token_and_warning_threshold_and_nothing_else() -> (
    None
):
    services = compose_text.services(build_compose.build_text(3))

    for n in (2, 3):
        environment = services[f"stage_console_{n}"]["environment"]
        assert environment == {
            "STAGE_ROLE": "console",
            "TRANSCRIPT_DIR": "/transcripts",
            "DIODE_DIR": "/diode",
            "TELEMETRY_DIR": "/telemetry",
            "SENSE_DIR": "/sense",
            "STAGE_CONSOLE_TOKEN": build_compose.fallback(n, "STAGE_CONSOLE_TOKEN"),
            "AURORA_VOLUME_WARN_PERCENT": build_compose.fallback(n, "AURORA_VOLUME_WARN_PERCENT"),
        }


def test_each_generated_console_reads_its_own_lineage_and_the_shared_diode_read_only() -> None:
    services = compose_text.services(build_compose.build_text(3))

    for n in (2, 3):
        mounts = compose_text.mount_flags(services[f"stage_console_{n}"])
        assert sorted(mounts) == [
            (_image("diode"), "/diode", True),
            (f"{SOURCE_ROOT}/sense", "/sense", True),
            (_image(f"telemetry_{n}"), "/telemetry", True),
            (_image(f"transcripts_{n}"), "/transcripts", True),
        ]


def test_each_generated_console_runs_from_the_stage_image_after_its_stage() -> None:
    services = compose_text.services(build_compose.build_text(3))

    for n in (2, 3):
        console = services[f"stage_console_{n}"]
        assert console["image"] == "aurora-prime-stage"
        assert "build" not in console
        assert console["depends_on"] == [f"stage_{n}"]


def test_no_generated_service_reaches_the_state_volume() -> None:
    # The stage never mounts /state; nor does any viewer.
    services = compose_text.services(build_compose.build_text(4))
    for name, body in services.items():
        for source, target, _ in compose_text.mount_flags(body):
            assert target != "/state", f"{name} mounts /state"
            assert source != _image("state"), f"{name} mounts the state image"


def test_the_generated_override_carries_no_environment_value(monkeypatch) -> None:
    # Placeholders only: the generator must never read a value, let alone a key.
    monkeypatch.setenv("LLM_API_KEY", "sk-should-never-appear")
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-also-never")
    monkeypatch.setenv("STAGE_CONSOLE_TOKEN", "token-never")

    text = build_compose.build_text(3)

    for secret in ("sk-should-never-appear", "sk-also-never", "token-never"):
        assert secret not in text


def test_the_agent_service_gains_each_further_host_mount() -> None:
    # Flag field included. The socket directory is read-only so the agent
    # cannot unlink or shadow another host's socket; the console and telemetry
    # mounts must stay writable, and a source and target alone would be
    # satisfied by a read-only variant of either.
    mounts = _mounts(build_compose.build_text(3), "agent")

    for n in (2, 3):
        assert (_image(f"llm_sock_{n}"), f"/llm/sock{n}", True) in mounts
        assert (_image(f"llm_console_{n}"), f"/llm/console{n}", False) in mounts
        assert (_image(f"telemetry_{n}"), f"/telemetry{n}", False) in mounts


def test_the_agent_service_gains_a_working_tree_for_each_further_host() -> None:
    text = build_compose.build_text(3)

    assert "- /work2:size=4g,uid=65532,gid=65532" in text
    assert "- /work3:size=4g,uid=65532,gid=65532" in text


def test_the_agent_service_does_not_restate_its_own_mounts() -> None:
    # Compose appends list entries, so restating host 1's mounts would duplicate
    # them. The override adds and never replaces.
    text = build_compose.build_text(2)
    base = compose_text.services((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    own = {target for _, target, _ in compose_text.mount_flags(base["agent"])}
    added = {target for _, target, _ in _mounts(text, "agent")}

    assert own, "the base agent mounts nothing"
    assert not own & added, f"the override restates {sorted(own & added)}"
    assert "- /work:size=8g" not in text


def test_the_agent_service_carries_only_a_memory_override() -> None:
    text = build_compose.build_text(4)

    block = _override_block(text, "agent")
    assert "    mem_limit: 28g\n" in block
    assert "cpus:" not in block
    assert "pids_limit: 1024" not in block


@pytest.mark.parametrize(("count", "mem"), [(2, 20), (3, 24), (4, 28)])
def test_agent_memory_and_trees_scale_with_hosts(count: int, mem: int) -> None:
    text = build_compose.build_text(count)
    assert f"    mem_limit: {mem}g\n" in _override_block(text, "agent")
    for n in range(2, count + 1):
        assert f"- /work{n}:size=4g,uid=65532,gid=65532" in text
    assert "size=8g" not in text
    resources = build_compose.agent_resources(count)
    assert resources.mem_gib == mem
    assert resources.further_work_gib == 4


def test_agent_base_memory_matches_the_compose_file() -> None:
    text = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    block = text.split("\n  agent:\n")[1].split("\n  diode:\n")[0]
    assert re.search(r"mem_limit: (\d+)g", block).group(1) == str(build_compose.AGENT_BASE_MEM_GIB)
    resources = build_compose.agent_resources(1)
    assert resources.mem_gib == build_compose.AGENT_BASE_MEM_GIB
    assert (resources.cpus, resources.pids_limit, resources.host1_work_gib) == (2, 1024, 8)


def test_agent_resources_fails_loudly_on_a_missing_value(tmp_path) -> None:
    broken = tmp_path / "docker-compose.yml"
    broken.write_text("services:\n  agent:\n    cpus: 2\n    pids_limit: 8\n")
    with pytest.raises(SystemExit):
        build_compose.agent_resources(2, broken)


def test_each_further_recorder_reports_whether_it_has_its_own_key() -> None:
    text = build_compose.build_text(3)
    for n in (2, 3):
        block = _override_block(text, f"recorder_{n}")
        assert f"      HOST_OPENROUTER_KEY_SET: ${{HOST{n}_OPENROUTER_API_KEY:+1}}\n" in block


def test_the_generated_text_holds_placeholders_only(monkeypatch) -> None:
    monkeypatch.setenv("HOST2_OPENROUTER_API_KEY", "sk-secret-value")
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-global-secret")
    text = build_compose.build_text(4)
    assert "sk-secret-value" not in text
    assert "sk-global-secret" not in text


def test_the_agent_environment_names_the_host_count_and_each_sibling_model() -> None:
    # Attribution: a host that reads its own environment learns that others
    # exist and what they run. This is deliberate; do not remove it.
    #
    # The count is asserted on the agent's environment section alone. The same
    # string is emitted as a build argument here and on the recorder, so a
    # whole-file check would pass with the environment variable deleted -- and
    # the entrypoint reads only the environment variable, so without it every
    # further host's services come up while only host 1 ever runs.
    text = build_compose.build_text(3)
    environment = _environment(text, "agent")

    assert '      AURORA_HOSTS: "3"\n' in environment
    assert "      HOST2_LLM_MODEL: ${HOST2_LLM_MODEL:-${LLM_MODEL:-}}\n" in environment
    assert "      HOST3_LLM_MODEL: ${HOST3_LLM_MODEL:-${LLM_MODEL:-}}\n" in environment


@pytest.mark.parametrize("count", [2, 3, build_compose.MAX_HOSTS])
def test_the_declared_host_count_matches_the_services_generated(count: int) -> None:
    # A count the entrypoint acts on that disagrees with the services compose
    # brings up is silent in both directions: idle further hosts, or a host
    # started with no recorder of its own.
    text = build_compose.build_text(count)
    environment = _environment(text, "agent")
    generated = re.findall(r"^  recorder_(\d+):$", text, re.M)

    declared = re.search(r'^      AURORA_HOSTS: "(\d+)"$', environment, re.M)
    assert declared is not None, "the agent environment declares no host count"
    assert int(declared.group(1)) == count
    assert sorted(int(n) for n in generated) == list(range(2, count + 1))


def test_the_agent_environment_carries_each_hosts_cognition_knobs() -> None:
    text = build_compose.build_text(2)

    assert (
        "HOST2_CONTEXT_WINDOW_TOKENS: ${HOST2_CONTEXT_WINDOW_TOKENS:-${CONTEXT_WINDOW_TOKENS:-120000}}"
        in text
    )
    assert "HOST2_CONTEXT_WINDOW_EVICTION_TOKENS:" in text
    assert "HOST2_REASONING_EFFORT: ${HOST2_REASONING_EFFORT:-${REASONING_EFFORT:-}}" in text


def test_both_services_building_the_harness_image_get_the_host_count() -> None:
    # The agent and the recorder share the aurora-prime-harness image and both
    # declare build:, so both must pass the same argument or whichever builds
    # last owns the tag. An image built at the wrong count lacks the per-host
    # mountpoints, and the capability-dropped entrypoint then dies seeding a
    # root-owned console directory -- taking host 1 down with it.
    #
    # Asserted on each service's build.args section alone: the count is also an
    # agent environment variable, so a check over the agent's whole block would
    # pass with the build argument deleted.
    text = build_compose.build_text(2)

    assert '        AURORA_HOSTS: "2"\n' in _build_args(text, "agent")
    assert '        AURORA_HOSTS: "2"\n' in _build_args(text, "recorder")


def test_the_agent_service_is_never_given_a_network() -> None:
    # network_mode: none is the containment boundary; the override must not
    # add an interface at any host count.
    text = build_compose.build_text(4)
    agent_block = _override_block(text, "agent")

    assert "networks" not in agent_block
    assert "network_mode" not in agent_block


def test_the_agent_service_is_never_given_a_credential() -> None:
    text = build_compose.build_text(4)
    agent_block = _override_block(text, "agent")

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


def _compose_run(files: tuple[str, ...], extra: tuple[str, ...] = ()) -> str:
    """`docker compose config` for the given files, with no environment file.

    Mirrors the skip pattern in tests/test_video_containment.py: the check is
    meaningful only where Docker is installed, and the suite runs in
    environments where it is not. The two outcomes are kept apart on purpose. A
    missing Docker is a skip; a compose *rejection* of a generated override is
    the very thing these tests exist to catch, so it raises and fails rather
    than reporting the same "skipped" as an absent Docker.

    `--env-file` is aimed at an empty file so the operator's own .env is never
    read. That keeps the resolved configuration identical on every machine and
    keeps real credential values out of the test process and out of pytest's
    failure output; these checks are about the shape of the configuration, and
    a variable a service should not have is visible by its name alone.
    """
    argv = ["docker", "compose", "--env-file", os.devnull]
    for path in files:
        argv.extend(["-f", path])
    argv.append("config")
    argv.extend(extra)
    try:
        done = subprocess.run(argv, cwd=ROOT, capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.SubprocessError) as exc:
        raise ComposeUnavailable(str(exc)) from exc
    if done.returncode != 0:
        text = (done.stderr or done.stdout or "").strip()
        lowered = text.lower()
        if ("docker" in lowered and ("not found" in lowered or "cannot connect" in lowered)) or (
            "unknown flag" in lowered or "unknown shorthand" in lowered
        ):
            raise ComposeUnavailable(text)
        raise ComposeRejected(text)
    return done.stdout


def _compose_config(*files: str) -> str:
    """The resolved configuration as compose's own YAML."""
    return _compose_run(files)


_RESOLVED: dict[int, dict] = {}


def _resolved_services(count: int) -> dict:
    """Every service of the resolved configuration for a stack of count hosts.

    Parsed from `docker compose config --format json`, so a check reads the
    value compose will actually act on rather than the text the generator
    happened to write. Cached: the checks below share one invocation per count.
    """
    if count not in _RESOLVED:
        directory = Path(tempfile.mkdtemp(prefix="aurora-compose-"))
        override = directory / f"hosts{count}.yml"
        override.write_text(build_compose.build_text(count), encoding="utf-8")
        document = json.loads(
            _compose_run(("docker-compose.yml", str(override)), ("--format", "json"))
        )
        _RESOLVED[count] = document["services"]
    return _RESOLVED[count]


def _stack(count: int) -> dict:
    """`_resolved_services`, skipping where Docker is not installed."""
    try:
        return _resolved_services(count)
    except ComposeUnavailable:
        pytest.skip("docker compose config is not available in this environment")


def _host_number(name: str) -> int:
    return int(name.rsplit("_", 1)[1])


def _generated(services: dict, kind: str) -> list[tuple[str, dict]]:
    """Every generated service of one kind, in host order."""
    found = [(name, body) for name, body in services.items() if re.fullmatch(rf"{kind}_\d+", name)]
    assert found, f"the resolved configuration has no generated {kind}"
    return sorted(found, key=lambda item: _host_number(item[0]))


def _targets(service: dict) -> dict[str, dict]:
    """Each mount of one service, by the path it appears at in the container."""
    return {mount.get("target"): mount for mount in service.get("volumes", [])}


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


# ---------- containment, over the services the generator writes ----------
#
# Every other compose containment check in this suite reads docker-compose.yml,
# which describes host 1 alone. The recorder, stage and viewer of each further
# host are written by scripts/build_compose.py and are invisible to all of
# them. These assert the same properties over the resolved configuration, so a
# generated service inherits the guarantees its base service is held to.

HOSTS = 3


def _all_generated(services: dict) -> list[tuple[str, dict]]:
    """Every service the generator adds, in name order."""
    found = [
        (name, body)
        for name, body in services.items()
        if re.fullmatch(r"(?:recorder|stage|stage_console|viewer)_\d+", name)
    ]
    assert found, "the resolved configuration has no generated services"
    return sorted(found, key=lambda item: item[0])


def _mount_flags(service: dict) -> dict[str, bool]:
    """Each mount path of one service and whether it is read-only."""
    return {target: mount.get("read_only") is True for target, mount in _targets(service).items()}


def test_no_generated_service_mounts_state_in_the_resolved_configuration() -> None:
    # Invariant 5: the state volume is mounted only into the agent.
    for name, body in _all_generated(_stack(HOSTS)):
        assert "/state" not in _targets(body), f"{name} mounts /state"


def test_no_generated_stage_mounts_the_video_or_pump_volume() -> None:
    # Invariant 3: /video is mounted into the agent and the video service and
    # nowhere else, in particular not the stage; the pump volume is the agent's
    # alone. A generated stage is outward-facing, so either would publish a
    # surface the invariants keep off an outward-facing page.
    for name, body in _generated(_stack(HOSTS), "stage"):
        mounted = _targets(body)
        assert "/video" not in mounted, f"{name} mounts /video"
        assert "/pump" not in mounted, f"{name} mounts /pump"


def test_every_generated_stage_is_on_the_stream_network_alone() -> None:
    # The stage is outward-facing and never holds the recorder's credential;
    # joining egress would put it on the credentialed recorder's network.
    for name, body in _generated(_stack(HOSTS), "stage"):
        networks = sorted(body.get("networks") or {})
        assert networks == ["stream"], f"{name} is on {networks}"


def test_every_generated_console_is_the_sole_occupant_of_its_network() -> None:
    # The console must share no network with cloudflared, which joins the
    # stream network; each console's network is its own.
    services = _stack(HOSTS)
    consoles = _generated(services, "stage_console")
    for name, body in consoles:
        n = _host_number(name)
        networks = sorted(body.get("networks") or {})
        assert networks == [f"console_{n}"], f"{name} is on {networks}"
        assert f"stage_{n}" in (body.get("depends_on") or {}), f"{name} does not wait on stage_{n}"

    own = {f"console_{_host_number(name)}" for name, _ in consoles} | {"console"}
    for name, body in services.items():
        if re.fullmatch(r"stage_console(?:_\d+)?", name):
            continue
        shared = own & set(body.get("networks") or {})
        assert not shared, f"{name} is on {sorted(shared)}"


def test_nothing_on_the_stream_network_publishes_or_serves_the_console() -> None:
    # cloudflared joins the stream network. It sits behind a profile, so the
    # resolved configuration may omit it; the network's other occupants are
    # what it could reach.
    on_stream = [
        (name, body)
        for name, body in _stack(HOSTS).items()
        if "stream" in (body.get("networks") or {})
    ]
    stages = sorted(name for name, _ in on_stream if re.fullmatch(r"stage(?:_\d+)?", name))
    assert len(stages) == HOSTS, f"stream-page services on the stream network: {stages}"
    for name, body in on_stream:
        targets = {str(port.get("target")) for port in body.get("ports") or []}
        assert "8092" not in targets, f"{name} publishes the console port"
        environment = body.get("environment") or {}
        assert "STAGE_CONSOLE_TOKEN" not in environment, f"{name} holds the console token"
        if body.get("image") == "aurora-prime-stage":
            assert environment.get("STAGE_ROLE") == "stream", f"{name} serves the console"


def test_every_generated_recorder_is_on_the_egress_network_alone() -> None:
    for name, body in _generated(_stack(HOSTS), "recorder"):
        networks = sorted(body.get("networks") or {})
        assert networks == ["egress"], f"{name} is on {networks}"


def test_every_generated_viewer_is_the_sole_occupant_of_its_network() -> None:
    services = _stack(HOSTS)
    viewers = _generated(services, "viewer")
    for name, body in viewers:
        networks = sorted(body.get("networks") or {})
        assert networks == [name], f"{name} is on {networks}"

    own = {name for name, _ in viewers}
    for name, body in services.items():
        if name in own:
            continue
        shared = own & set(body.get("networks") or {})
        assert not shared, f"{name} is on {sorted(shared)}"


def test_every_generated_service_publishes_only_on_loopback() -> None:
    # The viewer is loopback-only and the stage console is never exposed
    # through the tunnel; a published port with no host address binds every
    # interface on the machine.
    published = 0
    for name, body in _all_generated(_stack(HOSTS)):
        for port in body.get("ports") or []:
            published += 1
            address = port.get("host_ip")
            assert address == "127.0.0.1", f"{name} publishes {port.get('published')} on {address}"
    assert published == 3 * (HOSTS - 1), "a generated host stopped publishing its ports"


def test_every_generated_service_keeps_a_read_only_root_and_drops_capabilities() -> None:
    for name, body in _all_generated(_stack(HOSTS)):
        assert body.get("read_only") is True, f"{name} has a writable root filesystem"
        assert body.get("cap_drop") == ["ALL"], f"{name} does not drop every capability"
        options = body.get("security_opt") or []
        assert "no-new-privileges:true" in options, f"{name} allows privilege escalation"


def test_every_generated_recorder_carries_the_base_recorders_whole_environment() -> None:
    # The operator-side ceilings are the spend bound on every declared stream.
    # A generated recorder that loses one is uncapped on that host.
    services = _stack(HOSTS)
    base = set(services["recorder"].get("environment") or {})

    for name, body in _generated(services, "recorder"):
        keys = set(body.get("environment") or {})
        assert not base - keys, f"{name} is missing {sorted(base - keys)}"
        assert keys - base == {
            "AGENT_CONSOLE_FILE",
            "HOST_OPENROUTER_KEY_SET",
            "HOST_LLM_BASE_URL",
            "HOST_LLM_API_KEY",
            "HOST_STREAM_BASE_URL",
            "HOST_STREAM_API_KEY",
        }, f"{name} adds {sorted(keys - base)}"
        for ceiling in (
            "STREAM_HOURLY_MAX",
            "STREAM_TOKEN_HOURLY_MAX",
            "STREAM_TOKEN_GLOBAL_HOURLY_MAX",
            "STREAM_MODEL_ALLOW_TEXT",
            "STREAM_MODEL_ALLOW_VISION",
        ):
            assert ceiling in keys, f"{name} carries no {ceiling}"


def test_every_generated_stage_and_viewer_carry_their_base_services_environment() -> None:
    # The stage console requires STAGE_CONSOLE_TOKEN on every request; a
    # generated console that lost the variable would refuse every request, and
    # a generated stage that gained it would hold the token on the tunnel's
    # network.
    services = _stack(HOSTS)
    for kind in ("stage", "stage_console", "viewer"):
        base = set(services[kind].get("environment") or {})
        for name, body in _generated(services, kind):
            keys = set(body.get("environment") or {})
            assert keys == base, f"{name} differs from {kind} by {sorted(keys ^ base)}"


def test_each_recorder_is_pointed_at_its_own_console_in_the_resolved_configuration() -> None:
    # The recorder writes the console path into /llm/sock/README.md. Left at
    # the single-host default, host N's README would name host 1's console and
    # direct a further host to overwrite host 1's stream declarations.
    services = _stack(HOSTS)
    assert "AGENT_CONSOLE_FILE" not in (services["recorder"].get("environment") or {})

    for name, body in _generated(services, "recorder"):
        declared = (body.get("environment") or {}).get("AGENT_CONSOLE_FILE")
        expected = f"/llm/console{_host_number(name)}/console.json"
        assert declared == expected, f"{name} reads {declared}"


def test_every_generated_service_mounts_what_its_base_service_mounts() -> None:
    # Same paths, same writability. A generated service is a copy of one the
    # repository already guards, so it is held to that service's mounts.
    services = _stack(HOSTS)
    for kind in ("recorder", "stage", "stage_console", "viewer"):
        base = _mount_flags(services[kind])
        for name, body in _generated(services, kind):
            grown = _mount_flags(body)
            assert sorted(grown) == sorted(base), (
                f"{name} mounts {sorted(grown)}, not {sorted(base)}"
            )
            differing = sorted(path for path in base if grown[path] != base[path])
            assert not differing, f"{name} differs from {kind} in writability at {differing}"


def test_the_override_adds_no_service_the_containment_checks_do_not_see() -> None:
    # The checks above match recorder_N, stage_N and viewer_N. A further kind
    # of generated service would be invisible to every one of them, which is
    # the gap this section exists to close rather than to recreate.
    services = _stack(HOSTS)
    known = {name for name, _ in _all_generated(services)}
    unexpected = set(services) - set(_stack(1)) - known

    assert not unexpected, f"the override adds {sorted(unexpected)}, which no check above reads"


def test_the_agent_keeps_no_network_interface_at_any_host_count() -> None:
    agent = _stack(HOSTS)["agent"]

    assert agent.get("network_mode") == "none"
    assert not agent.get("networks"), f"the agent is on {sorted(agent.get('networks') or {})}"


def test_the_override_adds_only_host_variables_to_the_agent() -> None:
    # Asserted on names, never values: a credential reaching the agent is a new
    # key, and the check must not print what the operator's environment holds.
    base = _stack(1)["agent"].get("environment") or {}
    grown = _stack(HOSTS)["agent"].get("environment") or {}
    expected = {"AURORA_HOSTS"} | {
        f"HOST{n}_{name}"
        for n in range(2, HOSTS + 1)
        for name in (
            "LLM_MODEL",
            "CONTEXT_WINDOW_TOKENS",
            "CONTEXT_WINDOW_EVICTION_TOKENS",
            "REASONING_EFFORT",
        )
    }

    assert set(grown) - set(base) == expected
    assert not set(base) - set(grown), f"the override drops {sorted(set(base) - set(grown))}"
    changed = sorted(name for name in base if grown[name] != base[name])
    assert not changed, f"the override changes the agent's {changed}"


def test_the_agent_keeps_every_mount_the_base_configuration_gives_it() -> None:
    base = _mount_flags(_stack(1)["agent"])
    grown = _mount_flags(_stack(HOSTS)["agent"])

    assert not set(base) - set(grown), f"the override drops {sorted(set(base) - set(grown))}"
    differing = sorted(path for path in base if grown[path] != base[path])
    assert not differing, f"the override changes the agent's writability at {differing}"


def test_the_agents_further_host_mounts_are_writable_where_the_entrypoint_writes() -> None:
    # The entrypoint seeds /llm/consoleN/console.json and the watchdog mirrors
    # into /telemetryN, so both must be writable; the socket directory is
    # read-only so a host cannot unlink or shadow a sibling's socket.
    mounts = _mount_flags(_stack(HOSTS)["agent"])

    for n in range(2, HOSTS + 1):
        for path in (f"/llm/sock{n}", f"/llm/console{n}", f"/telemetry{n}"):
            assert path in mounts, f"the agent does not mount {path}"
        assert mounts[f"/llm/sock{n}"] is True, f"/llm/sock{n} is writable"
        assert mounts[f"/llm/console{n}"] is False, f"/llm/console{n} is read-only"
        assert mounts[f"/telemetry{n}"] is False, f"/telemetry{n} is read-only"


# ---------- the agent image's per-host mountpoints (plan Task 4) ----------


def test_the_image_takes_the_host_count_as_a_build_argument() -> None:
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")

    assert "ARG AURORA_HOSTS=1" in dockerfile


def _mountpoint_script() -> str:
    """The RUN command that follows ARG AURORA_HOSTS=1 in the Dockerfile.

    Located by that ARG and the next RUN line, then read to the end of its
    backslash continuations. A reformat that breaks the extraction raises here
    rather than quietly asserting nothing.
    """
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    lines = dockerfile.split("ARG AURORA_HOSTS=1", 1)[1].splitlines()
    start = next(index for index, line in enumerate(lines) if line.startswith("RUN "))
    body: list[str] = []
    for line in lines[start:]:
        body.append(line)
        if not line.rstrip().endswith("\\"):
            break
    return "\n".join(body)[len("RUN ") :]


def _rooted(script: str) -> str:
    """The same script with every absolute path under $AURORA_TEST_ROOT.

    A path opens either after whitespace or just inside a double quote; the
    rest of the command -- the loop, its condition, its exits -- is untouched,
    so what runs is the Dockerfile's own shell.
    """

    def under_root(match: re.Match[str]) -> str:
        if match.group(1) == '"':
            return '"${AURORA_TEST_ROOT}/'
        return match.group(1) + '"$AURORA_TEST_ROOT"/'

    return re.sub(r'([\s"])/', under_root, script)


def _run_mountpoints(root: Path, hosts: int, chown: str = "chown() { : ; }") -> int:
    """Run the Dockerfile's mountpoint command under root and return its status.

    `chown` replaces the real one: the test does not run as root, and what is
    under test is the loop rather than ownership. A stub that fails stands in
    for a chown the build could not make.
    """
    done = subprocess.run(
        ["sh", "-c", chown + "\n" + _rooted(_mountpoint_script())],
        env={
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "AURORA_TEST_ROOT": str(root),
            "AURORA_HOSTS": str(hosts),
        },
        capture_output=True,
        text=True,
        timeout=60,
    )
    return done.returncode


def _per_host_directories(root: Path) -> set[str]:
    """The directories the run made whose names end in a host number."""
    made = {path.relative_to(root).as_posix() for path in root.rglob("*") if path.is_dir()}
    return {name for name in made if name[-1].isdigit()}


def test_the_image_creates_a_mountpoint_for_each_further_host(tmp_path: Path) -> None:
    # The loop is run, not read: its condition is what decides which hosts get
    # a mountpoint, and a condition pinned by no assertion can be rewritten to
    # cover no host at all, or to stop at host 2, with every text check green.
    assert _run_mountpoints(tmp_path, 3) == 0

    assert _per_host_directories(tmp_path) == {
        "llm/sock2",
        "llm/console2",
        "telemetry2",
        "llm/sock3",
        "llm/console3",
        "telemetry3",
    }


def test_a_single_host_image_creates_no_further_host_mountpoint(tmp_path: Path) -> None:
    # AURORA_HOSTS=1 is the regression anchor: the image the repository has
    # always built.
    assert _run_mountpoints(tmp_path, 1) == 0

    assert _per_host_directories(tmp_path) == set()


def test_the_mountpoints_are_owned_by_the_agents_account() -> None:
    creation = _mountpoint_script()

    assert 'chown appuser:appuser "/llm/sock$n" "/llm/console$n" "/telemetry$n"' in creation


def test_the_further_host_mountpoints_are_made_before_the_image_drops_root() -> None:
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")

    assert dockerfile.index("ARG AURORA_HOSTS=1") < dockerfile.index("\nUSER appuser")


def test_a_failed_per_host_mountpoint_fails_the_build(tmp_path: Path) -> None:
    # A while loop's exit status is its last body command's, so without an
    # explicit exit the build would report success having produced an image
    # with root-owned mountpoints the capability-dropped agent cannot write.
    #
    # A regular file where host 2's socket directory belongs is what makes the
    # mkdir fail; the path host 1 shares with it is still created normally.
    (tmp_path / "llm").mkdir()
    (tmp_path / "llm" / "sock2").write_text("", encoding="utf-8")

    assert _run_mountpoints(tmp_path, 3) != 0
    assert "telemetry3" not in _per_host_directories(tmp_path)


def test_a_failed_per_host_ownership_change_fails_the_build(tmp_path: Path) -> None:
    # The second explicit exit. A mountpoint the agent's account does not own
    # is as unusable as one that was never made.
    refusing = 'chown() { case "$*" in *sock2*) return 1 ;; esac; }'

    assert _run_mountpoints(tmp_path, 3, chown=refusing) != 0
    assert "telemetry3" not in _per_host_directories(tmp_path)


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


def test_each_generated_console_declares_a_network_of_its_own() -> None:
    text = build_compose.build_text(3)

    assert "networks: [console_2]" in _override_block(text, "stage_console_2")
    assert "networks: [console_3]" in _override_block(text, "stage_console_3")
    assert compose_text.networks(text) == ["viewer_2", "console_2", "viewer_3", "console_3"]


def test_a_single_host_declares_no_networks_of_its_own() -> None:
    assert "networks" not in build_compose.build_text(1)


# ---------- the console split, at every host count, without Docker ----------
#
# The resolved-configuration checks above need `docker compose config`. These
# hold the same topology over the generated text merged onto
# docker-compose.yml, so they run wherever the suite does.

COUNTS = range(1, build_compose.MAX_HOSTS + 1)


def _merged(count: int) -> dict:
    base = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    return compose_text.merged(base, build_compose.build_text(count))


def _consoles(services: dict) -> dict:
    return {
        name: body
        for name, body in services.items()
        if re.fullmatch(r"stage_console(?:_\d+)?", name)
    }


@pytest.mark.parametrize("count", COUNTS)
def test_no_service_on_the_tunnel_network_serves_the_console(count: int) -> None:
    services = _merged(count)
    tunnel = set(services["cloudflared"]["networks"])
    neighbours = [
        (name, body) for name, body in services.items() if tunnel & set(body.get("networks") or [])
    ]
    stages = [name for name, _ in neighbours if re.fullmatch(r"stage(?:_\d+)?", name)]
    assert len(stages) == count, f"stream-page services on the tunnel network: {stages}"
    for name, body in neighbours:
        published = [compose_text.container_port(port) for port in body.get("ports") or []]
        assert "8092" not in published, f"{name} publishes the console port"
        environment = body.get("environment") or {}
        assert "STAGE_CONSOLE_TOKEN" not in environment, f"{name} holds the console token"
        if body.get("image") == "aurora-prime-stage":
            assert environment.get("STAGE_ROLE") == "stream", f"{name} serves the console"


@pytest.mark.parametrize("count", COUNTS)
def test_every_console_is_the_sole_occupant_of_its_own_network(count: int) -> None:
    services = _merged(count)
    consoles = _consoles(services)
    assert len(consoles) == count
    for name, body in consoles.items():
        networks = body.get("networks") or []
        assert len(networks) == 1, f"{name} is on {networks}"
        assert networks[0] not in ("stream", "default"), f"{name} is on {networks[0]}"
        occupants = [
            other for other, peer in services.items() if networks[0] in (peer.get("networks") or [])
        ]
        assert occupants == [name], f"{networks[0]} is shared by {occupants}"


@pytest.mark.parametrize("count", COUNTS)
def test_every_console_publishes_its_hosts_port_on_loopback_and_mounts_nothing_writable(
    count: int,
) -> None:
    for name, body in _consoles(_merged(count)).items():
        n = int(name.rsplit("_", 1)[1]) if name != "stage_console" else 1
        _, _, port = build_compose.ports(n)
        ports = body.get("ports") or []
        assert len(ports) == 1 and ports[0].startswith("127.0.0.1:"), f"{name} publishes {ports}"
        assert ports[0].endswith(f":-{port}}}:8092"), f"{name} publishes {ports[0]}"
        writable = [mount for mount in compose_text.mount_flags(body) if not mount[2]]
        assert not writable, f"{name} mounts {writable} writable"


@pytest.mark.parametrize("count", COUNTS)
def test_every_console_is_hardened_like_the_stage(count: int) -> None:
    services = _merged(count)
    for name, body in _consoles(services).items():
        for key in (
            "read_only",
            "tmpfs",
            "cap_drop",
            "security_opt",
            "pids_limit",
            "mem_limit",
            "restart",
        ):
            assert body.get(key) == services["stage"].get(key), f"{name} differs at {key}"


@pytest.mark.parametrize("count", COUNTS)
def test_no_generated_service_lands_on_the_default_network(count: int) -> None:
    services = _merged(count)
    on_default = [
        name
        for name, body in services.items()
        if not body.get("networks") and not body.get("network_mode")
    ]
    assert on_default == ["viewer"], f"default network is shared with {on_default}"


def test_each_generated_recorder_carries_its_own_stream_upstream() -> None:
    # Declared streams may be aimed at any OpenAI-compatible endpoint, per
    # host. The URL and key resolve as a pair in the recorder, so the host
    # values are passed beside the globals and never chained into them.
    text = build_compose.build_text(3)

    for n in (2, 3):
        assert "      STREAM_BASE_URL: ${STREAM_BASE_URL:-}\n" in text
        assert "      STREAM_API_KEY: ${STREAM_API_KEY:-}\n" in text
        assert f"      HOST_STREAM_BASE_URL: ${{HOST{n}_STREAM_BASE_URL:-}}\n" in text
        assert f"      HOST_STREAM_API_KEY: ${{HOST{n}_STREAM_API_KEY:-}}\n" in text
        assert f"${{HOST{n}_LLM_API_KEY:-${{" not in text
        assert f"${{HOST{n}_STREAM_API_KEY:-${{" not in text


def test_no_stream_credential_reaches_the_agent_service() -> None:
    text = build_compose.build_text(4)
    agent_block = text.split("  recorder:")[0]

    assert "STREAM_API_KEY" not in agent_block
    assert "STREAM_BASE_URL" not in agent_block


@pytest.mark.parametrize("count", [2, build_compose.MAX_HOSTS])
def test_every_generated_service_bounds_pids_and_memory(count: int) -> None:
    generated = compose_text.services(build_compose.build_text(count))
    assert len(generated) > 1
    for name, body in generated.items():
        if name in ("agent", "recorder"):
            continue  # patches onto base services, which carry their own limits
        assert body.get("pids_limit"), f"{name}: no pids_limit"
        assert body.get("mem_limit"), f"{name}: no mem_limit"


@pytest.mark.parametrize("count", [2, build_compose.MAX_HOSTS])
def test_the_agent_patch_extends_the_work_tmpfs_list(count: int) -> None:
    # Compose appends a tmpfs list from an override to the base list; it only
    # replaces one when the override restates the key as a scalar. The patch
    # uses the list form, so the base /work entry survives the merge.
    patch = compose_text.services(build_compose.build_text(count))["agent"]
    assert isinstance(patch["tmpfs"], list)
    assert patch["tmpfs"] == [f"/work{n}:size=4g,uid=65532,gid=65532" for n in range(2, count + 1)]
    merged = _merged(count)["agent"]["tmpfs"]
    assert "/work:size=8g,uid=65532,gid=65532" in merged
    assert "/tmp" in merged
    for n in range(2, count + 1):
        assert f"/work{n}:size=4g,uid=65532,gid=65532" in merged


@pytest.mark.parametrize("count", [2, 4, build_compose.MAX_HOSTS])
def test_work_allocation_and_memory_move_together_for_generated_hosts(count: int) -> None:
    # Every tree filled to its size must still leave room under the limit.
    resources = build_compose.agent_resources(count)
    trees = resources.host1_work_gib + resources.further_work_gib * (count - 1)
    assert trees < resources.mem_gib
