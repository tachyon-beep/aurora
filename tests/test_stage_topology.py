import re

import compose_text

SOURCE_ROOT = "${AURORA_VOLUMES_DIR:-./volumes}"
SENSE_SOURCE = f"{SOURCE_ROOT}/sense"


def _read(path):
    with open(path, "r", encoding="utf-8") as f:
        return f.read()


def _image(name):
    """The bind source of one bounded image's data/ directory."""
    return f"{SOURCE_ROOT}/{name}/data"


def _mounts(service):
    """One base service's (source, target, read_only) mounts."""
    return compose_text.mount_flags(compose_text.services(_read("docker-compose.yml"))[service])


def test_compose_defines_stage_service_and_telemetry_volume():
    text = _read("docker-compose.yml")
    assert (_image("telemetry"), "/telemetry", True) in _mounts("stage")
    assert (_image("telemetry"), "/telemetry", False) in _mounts("agent")
    assert '"127.0.0.1:${STAGE_STREAM_PORT:-8091}:8091"' in text
    assert '"127.0.0.1:${STAGE_CONSOLE_PORT:-8092}:8092"' in text
    assert "STAGE_CONSOLE_TOKEN" in text
    assert "aurora-prime-stage" in text
    assert "cloudflared" in text
    for service in ("stage", "stage_console"):
        for source, target, _ in _mounts(service):
            assert target != "/state", f"{service} mounts /state"
            assert source != _image("state"), f"{service} mounts the state image"


def test_stage_and_cloudflared_are_isolated_from_egress():
    text = _read("docker-compose.yml")
    stage_block = text.split("\n  stage:\n")[1].split("\n  cloudflared:\n")[0]
    cloudflared_block = text.split("\n  cloudflared:\n")[1].split("\n  stage_console:\n")[0]
    assert "networks: [stream]" in stage_block
    assert "egress" not in stage_block
    assert "networks: [stream]" in cloudflared_block
    assert "egress" not in cloudflared_block
    assert "stream: {}" in text


def test_agent_image_precreates_telemetry_mountpoint():
    text = _read("Dockerfile")
    assert "/telemetry" in text


def test_stage_dockerfile_copies_only_stage_package():
    text = _read("Dockerfile.stage")
    assert "COPY" in text and "stage" in text
    assert "agent.py" not in text


def test_env_example_documents_stage_settings():
    text = _read(".env.example")
    assert "STAGE_CONSOLE_TOKEN" in text
    assert "TUNNEL_TOKEN" in text
    compose = _read("docker-compose.yml")
    for name in (
        "STAGE_SUMMARY_API_KEY",
        "STAGE_SUMMARY_BASE_URL",
        "STAGE_SUMMARY_MODEL",
        "STAGE_SUMMARY_INTERVAL_SECONDS",
    ):
        assert name in text
        assert name in compose


def test_verify_script_checks_stage_containment():
    text = _read("scripts/verify_container.sh")
    assert "8091" in text and "8092" in text
    assert "aurora-prime-stage" in text


def test_speech_credential_is_declared_only_on_the_diode_service():
    compose = _read("docker-compose.yml")
    diode_block = compose.split("\n  diode:\n")[1].split("\n  viewer:\n")[0]
    assert "ELEVENLABS_API_KEY: ${ELEVENLABS_API_KEY:-}" in diode_block
    agent_block = compose.split("\n  agent:\n")[1].split("\n  diode:\n")[0]
    assert "ELEVENLABS" not in agent_block
    assert _read(".env.example").count("ELEVENLABS_API_KEY") >= 1


def test_speech_credential_is_absent_from_the_agent_image():
    assert "ELEVENLABS" not in _read("Dockerfile")


def test_agent_work_allocation_and_memory_move_together():
    # /work is RAM-backed and its pages count against the container's memory
    # cgroup, so a /work filled to its size must still leave room to run.
    # Asserted as the relationship rather than as two literals, so raising one
    # without the other fails here instead of drifting quietly.
    text = _read("docker-compose.yml")
    agent_block = text.split("\n  agent:\n")[1].split("\n  diode:\n")[0]

    work = re.search(r"/work:size=(\d+)g,uid=65532,gid=65532", agent_block)
    mem = re.search(r"mem_limit: (\d+)g", agent_block)

    assert work is not None, "agent /work tmpfs is not sized in gigabytes"
    assert mem is not None, "agent mem_limit is not set in gigabytes"
    assert int(work.group(1)) < int(mem.group(1))


def _agent_block(text):
    return text.split("\n  agent:\n")[1].split("\n  diode:\n")[0]


def _recorder_block(text):
    return text.split("\n  recorder:\n")[1].split("\n  agent:\n")[0]


def test_compose_no_longer_defines_an_internal_network():
    text = _read("docker-compose.yml")
    assert "internal: true" not in text
    assert "networks: [internal]" not in text
    assert "networks: [internal, egress]" not in text


def test_the_agent_has_no_network_interface():
    agent = _agent_block(_read("docker-compose.yml"))
    assert "network_mode: none" in agent
    assert "networks:" not in agent


def test_the_agent_resolves_its_own_hostname_without_dns():
    agent = _agent_block(_read("docker-compose.yml"))
    assert "hostname: agent" in agent
    assert '"agent:127.0.0.1"' in agent
    assert "dns:" in agent
    assert "- 127.0.0.1" in agent


def test_the_agent_mounts_the_socket_directory_read_only():
    assert (_image("llm_sock"), "/llm/sock", True) in _mounts("agent")
    assert (_image("llm_sock"), "/llm/sock", False) in _mounts("recorder")


def test_the_console_volume_is_writable_by_the_agent_only():
    assert (_image("llm_console"), "/llm/console", False) in _mounts("agent")
    assert (_image("llm_console"), "/llm/console", True) in _mounts("recorder")


def test_the_recorder_receives_the_operator_stream_ceiling():
    recorder = _recorder_block(_read("docker-compose.yml"))
    assert "STREAM_HOURLY_MAX: ${STREAM_HOURLY_MAX:-}" in recorder


def test_the_recorder_receives_the_operator_model_allow_lists():
    text = _read("docker-compose.yml")
    recorder = _recorder_block(text)
    assert "STREAM_MODEL_ALLOW_TEXT: ${STREAM_MODEL_ALLOW_TEXT:-}" in recorder
    assert "STREAM_MODEL_ALLOW_VISION: ${STREAM_MODEL_ALLOW_VISION:-}" in recorder
    assert "STREAM_UPSTREAM_URL: ${STREAM_UPSTREAM_URL:-}" in recorder
    agent = _agent_block(text)
    assert "STREAM_MODEL_ALLOW" not in agent
    assert "STREAM_UPSTREAM_URL" not in agent


def test_the_diode_receives_the_operator_budget_ceiling():
    text = _read("docker-compose.yml")
    diode_block = text.split("\n  diode:\n")[1].split("\n  sense:\n")[0]
    assert "DIODE_HOURLY_MAX: ${DIODE_HOURLY_MAX:-}" in diode_block
    agent = _agent_block(text)
    assert "DIODE_HOURLY_MAX" not in agent


def test_the_socket_volumes_are_bounded_images():
    # Each is the data/ directory of an image of its own, bound so that a
    # missing image refuses to start the service.
    services = compose_text.services(_read("docker-compose.yml"))
    for service in ("agent", "recorder"):
        sources = {target: source for source, target, _ in _mounts(service)}
        assert sources["/llm/sock"] == _image("llm_sock")
        assert sources["/llm/console"] == _image("llm_console")
        for entry in services[service]["volumes"]:
            if isinstance(entry, dict) and entry["target"].startswith("/llm/"):
                assert entry["bind"] == {"create_host_path": "false"}


def _sense_block(text):
    return text.split("\n  sense:\n")[1].split("\n  viewer:\n")[0]


def test_the_agent_mounts_sense_read_only():
    text = _read("docker-compose.yml")
    assert "- ${AURORA_VOLUMES_DIR:-./volumes}/sense:/sense:ro" in _agent_block(text)
    assert (SENSE_SOURCE, "/sense", True) in _mounts("agent")
    assert "/sense" in _read("Dockerfile")


def test_the_stage_mounts_sense_read_only():
    text = _read("docker-compose.yml")
    stage = text.split("\n  stage:\n")[1].split("\n  cloudflared:\n")[0]
    assert "- ${AURORA_VOLUMES_DIR:-./volumes}/sense:/sense:ro" in stage
    assert (SENSE_SOURCE, "/sense", True) in _mounts("stage")
    assert "SENSE_DIR: /sense" in stage


def test_the_console_mounts_sense_read_only():
    text = _read("docker-compose.yml")
    console = text.split("\n  stage_console:\n")[1].split("\nnetworks:\n")[0]
    assert "- ${AURORA_VOLUMES_DIR:-./volumes}/sense:/sense:ro" in console
    assert (SENSE_SOURCE, "/sense", True) in _mounts("stage_console")
    assert "SENSE_DIR: /sense" in console


def test_sense_mounts_only_its_own_volume_and_the_console_read_only():
    assert _mounts("sense") == [
        (SENSE_SOURCE, "/sense", False),
        (_image("sense_console"), "/sense-console", True),
    ]


def test_sense_environment_holds_no_credential():
    sense = _sense_block(_read("docker-compose.yml"))
    for marker in ("_KEY", "_TOKEN", "_SECRET"):
        assert marker not in sense


def test_sense_capture_tools_stay_out_of_the_agent_manifest():
    assert "yt-dlp" not in _read("requirements-agent.txt")


def test_sense_shares_no_network_with_the_viewer():
    # Without an explicit networks key, sense would join the implicit compose
    # default network alongside the viewer; the viewer must stay its default
    # network's sole occupant.
    text = _read("docker-compose.yml")
    sense = _sense_block(text)
    assert "networks: [sense_egress]" in sense
    assert "network_mode" not in sense
    assert "sense_egress: {}" in text
    viewer = text.split("\n  viewer:\n")[1].split("\n  stage:\n")[0]
    assert "networks" not in viewer
    assert "sense_egress" not in viewer
    # The only mentions of the sense network are its declaration and the
    # sense service's own attachment: no other service joins it.
    assert text.count("sense_egress") == 2


def test_sense_runs_under_an_init_process():
    assert "init: true" in _sense_block(_read("docker-compose.yml"))


def test_verify_script_covers_sense_volume_network_and_liveness():
    text = _read("scripts/verify_container.sh")
    # The run's sense directory sits in its scratch root; the host helper
    # would prepare the live one.
    assert "create_sense_volume.sh" not in text
    assert 'mkdir -m 0755 "$AURORA_VOLUMES_DIR/sense"' in text
    assert "status.json" in text
    assert "_default" in text


def test_the_agent_image_precreates_the_socket_mountpoints():
    # Docker copies image-mountpoint ownership into each newly created empty
    # volume, so both paths must appear on the chown as well as the mkdir. A
    # mkdir-only mountpoint arrives root-owned and the recorder cannot bind.
    text = _read("Dockerfile")
    chown_line = next(line for line in text.splitlines() if "chown appuser:appuser /" in line)
    for path in ("/llm/sock", "/llm/console"):
        assert path in text
        assert path in chown_line


# ---------- the console is its own service, off the tunnel network ----------
#
# The stage serves the public stream page and shares the stream network with
# cloudflared. The token-gated console runs as stage_console on a network of
# its own, so "never exposed through the tunnel" holds by topology rather than
# by a dashboard setting. These read docker-compose.yml's own text, so they
# hold where Docker is not installed.


def _services():
    return compose_text.services(_read("docker-compose.yml"))


def _tunnel_neighbours(services):
    """Every other service that shares a network with cloudflared."""
    tunnel = set(services["cloudflared"].get("networks") or [])
    return {
        name: body
        for name, body in services.items()
        if name != "cloudflared" and tunnel & set(body.get("networks") or [])
    }


def test_the_compose_reader_sees_every_service_and_network():
    # The checks below loop over what the reader returns; an empty result
    # would let every one of them pass without reading anything.
    services = _services()
    for name in ("recorder", "agent", "viewer", "stage", "cloudflared", "stage_console"):
        assert name in services
    assert services["stage"]["networks"] == ["stream"]
    assert "console" in compose_text.networks(_read("docker-compose.yml"))


def test_no_service_on_the_tunnel_network_serves_the_console():
    services = _services()
    neighbours = _tunnel_neighbours(services)
    assert "stage" in neighbours, "the stream page no longer shares a network with the tunnel"
    for name, body in {**neighbours, "cloudflared": services["cloudflared"]}.items():
        published = [compose_text.container_port(p) for p in body.get("ports") or []]
        assert "8092" not in published, f"{name} publishes the console port"
        environment = body.get("environment") or {}
        assert "STAGE_CONSOLE_TOKEN" not in environment, f"{name} holds the console token"
        if body.get("image") == "aurora-prime-stage":
            assert environment.get("STAGE_ROLE") == "stream", f"{name} serves the console"


def test_the_stage_serves_the_stream_page_alone():
    stage = _services()["stage"]
    assert stage["environment"]["STAGE_ROLE"] == "stream"
    assert "STAGE_CONSOLE_TOKEN" not in stage["environment"]
    assert stage["ports"] == ["127.0.0.1:${STAGE_STREAM_PORT:-8091}:8091"]
    assert stage["networks"] == ["stream"]


def test_the_stage_console_is_the_sole_occupant_of_a_network_of_its_own():
    services = _services()
    console = services["stage_console"]
    assert console["networks"] == ["console"]
    occupants = [
        name for name, body in services.items() if "console" in (body.get("networks") or [])
    ]
    assert occupants == ["stage_console"]
    assert services["cloudflared"]["networks"] == ["stream"]
    assert "network_mode" not in console


def test_the_stage_console_serves_the_console_on_loopback_from_the_stage_image():
    console = _services()["stage_console"]
    assert console["image"] == "aurora-prime-stage"
    assert "build" not in console
    assert console["environment"]["STAGE_ROLE"] == "console"
    assert console["ports"] == ["127.0.0.1:${STAGE_CONSOLE_PORT:-8092}:8092"]
    # The recreated stage releases host port 8092 before the console binds it.
    assert console["depends_on"] == ["stage"]


def test_the_stage_console_holds_only_the_console_token():
    environment = _services()["stage_console"]["environment"]
    assert set(environment) == {
        "STAGE_ROLE",
        "TRANSCRIPT_DIR",
        "DIODE_DIR",
        "TELEMETRY_DIR",
        "SENSE_DIR",
        "STAGE_CONSOLE_TOKEN",
        "AURORA_VOLUME_WARN_PERCENT",
    }
    assert environment["STAGE_CONSOLE_TOKEN"] == "${STAGE_CONSOLE_TOKEN:-}"
    assert environment["AURORA_VOLUME_WARN_PERCENT"] == "${AURORA_VOLUME_WARN_PERCENT:-}"


def test_the_stage_console_mounts_nothing_writable():
    mounts = compose_text.mount_flags(_services()["stage_console"])
    assert sorted(mounts) == [
        (_image("diode"), "/diode", True),
        (SENSE_SOURCE, "/sense", True),
        (_image("telemetry"), "/telemetry", True),
        (_image("transcripts"), "/transcripts", True),
    ]


def test_the_stage_console_is_hardened_like_the_stage():
    services = _services()
    for key in (
        "read_only",
        "tmpfs",
        "cap_drop",
        "security_opt",
        "pids_limit",
        "mem_limit",
        "restart",
    ):
        assert services["stage_console"].get(key) == services["stage"].get(key), key
    assert services["stage_console"]["read_only"] == "true"


def test_cloudflared_carries_the_hardening_keys():
    cloudflared = _services()["cloudflared"]
    assert cloudflared["image"] == (
        "${CLOUDFLARED_IMAGE:-cloudflare/cloudflared@sha256:"
        "072c067d25ccbe61d46e18f0d0723255f2bb5304f7317caa95b27031520ff92c}"
    )
    assert cloudflared["read_only"] == "true"
    assert cloudflared["cap_drop"] == ["ALL"]
    assert cloudflared["security_opt"] == ["no-new-privileges:true"]
    assert cloudflared["pids_limit"] == "64"
    assert cloudflared["mem_limit"] == "256m"
    assert cloudflared["tmpfs"] == ["/tmp"]
    assert cloudflared["networks"] == ["stream"]


def test_env_example_documents_the_cloudflared_digest_pin():
    text = _read(".env.example")
    lines = text.splitlines()
    assert "#CLOUDFLARED_IMAGE=" in lines, "the setting is not offered commented out"
    paragraph = text.split("#CLOUDFLARED_IMAGE=", 1)[0].rsplit("\n\n", 1)[-1]
    assert "pinned to a digest" in paragraph
    assert "pulled 2026-10-03" in paragraph
    assert "replace the digest" in paragraph


def test_the_viewer_is_the_sole_service_left_to_the_default_network():
    # A service with neither networks nor network_mode joins the compose
    # default network, which the viewer must occupy alone.
    services = _services()
    on_default = [
        name
        for name, body in services.items()
        if not body.get("networks") and not body.get("network_mode")
    ]
    assert on_default == ["viewer"]
