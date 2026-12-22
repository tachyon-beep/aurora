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


def test_observer_mounts_evidence_without_a_network():
    body = compose_text.services(_read("docker-compose.yml"))["observer"]
    assert body["network_mode"] == "none" and "ports" not in body
    for name in ("telemetry", "transcripts"):
        assert (_image(name), f"/evidence/agent-1/{name}", True) in _mounts("observer")
    assert (_image("diode"), "/evidence/shared/diode", True) in _mounts("observer")


def test_agent_image_precreates_telemetry_mountpoint():
    text = _read("Dockerfile")
    assert "/telemetry" in text


def test_env_example_documents_private_services():
    text = _read(".env.example")
    for name in ("AURORA_SECRET_DIR", "OBSERVER_LAN_IP", "AURORA_LAN_CIDR", "AURORA_EDGE_DATA"):
        assert name in text and name in _read("docker-compose.yml")
    assert "TUNNEL_TOKEN" not in text


def test_verify_script_checks_private_services():
    text = _read("scripts/verify_container.sh")
    assert "observer" in text and "reviewer" in text and "gateway" in text
    assert "stage_console" not in text


def test_speech_credential_is_declared_only_on_the_diode_service():
    compose = _read("docker-compose.yml")
    diode_block = compose.split("\n  diode:\n")[1].split("\n  sense:\n")[0]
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


def test_no_file_the_agent_can_edit_runs_as_the_first_process():
    # A first process that asks to be traced leaves a container Docker cannot stop.
    assert "\n    init: true\n" in _agent_block(_read("docker-compose.yml"))
    for name in ("solo", "external-storage", "qwen-loopback"):
        assert "init: false" not in _read(f"docker-compose.{name}.yml")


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
    return text.split("\n  sense:\n")[1].split("\n  video:\n")[0]


def test_the_agent_mounts_sense_read_only():
    assert (SENSE_SOURCE, "/sense", True) in _mounts("agent")
    assert "/sense" in _read("Dockerfile")


def test_observer_mounts_sense_read_only():
    assert (SENSE_SOURCE, "/evidence/shared/sense", True) in _mounts("observer")


def test_sense_mounts_only_its_ring_and_the_camera_socket():
    assert _mounts("sense") == [
        (SENSE_SOURCE, "/sense", False),
        (SENSE_SOURCE.removesuffix("sense") + "diode_camera", "/diode_camera", True),
    ]


def test_sense_environment_holds_no_credential():
    sense = _sense_block(_read("docker-compose.yml"))
    for marker in ("_KEY", "_TOKEN", "_SECRET"):
        assert marker not in sense


def test_sense_capture_tools_stay_out_of_the_agent_manifest():
    assert "yt-dlp" not in _read("requirements-agent.txt")


def test_sense_is_offline():
    text = _read("docker-compose.yml")
    sense = _sense_block(text)
    assert "network_mode: none" in sense
    assert "networks:" not in sense
    assert "sense_egress" not in text


def test_sense_runs_under_an_init_process():
    assert "init: true" in _sense_block(_read("docker-compose.yml"))


def test_verify_script_covers_sense_volume_network_and_liveness():
    text = _read("scripts/verify_container.sh")
    # The run's sense directory sits in its scratch root; the host helper
    # would prepare the live one.
    assert "create_sense_volume.sh" not in text
    assert 'mkdir -m 0755 "$AURORA_VOLUMES_DIR/sense"' in text
    assert "status.json" in text
    assert ".HostConfig.NetworkMode" in text


def test_the_agent_image_precreates_the_socket_mountpoints():
    # Docker copies image-mountpoint ownership into each newly created empty
    # volume, so both paths must appear on the chown as well as the mkdir. A
    # mkdir-only mountpoint arrives root-owned and the recorder cannot bind.
    text = _read("Dockerfile")
    chown_line = next(line for line in text.splitlines() if "chown appuser:appuser /" in line)
    for path in ("/llm/sock", "/llm/console"):
        assert path in text
        assert path in chown_line


def test_four_distinct_networks_and_no_public_broadcast():
    text = _read("docker-compose.yml")
    assert set(compose_text.networks(text)) == {"egress", "diode_egress", "review_egress", "edge"}
    services = compose_text.services(text)
    assert set(services) == {
        "agent",
        "recorder",
        "diode",
        "diode_net",
        "sense",
        "video",
        "gateway",
        "observer",
        "reviewer",
    }
    gateway = services["gateway"]
    assert gateway["image"] == "aurora-gateway"
    image = _read("Dockerfile.gateway")
    assert re.fullmatch(r"FROM caddy:[\d.]+-alpine@sha256:[a-f0-9]{64}", image.splitlines()[0])
    assert "setcap -r /usr/bin/caddy" in image
    assert gateway["ports"] == [
        "127.0.0.1:${OBSERVER_LOCAL_PORT:-8088}:8088",
        "${OBSERVER_LAN_IP:-127.0.0.1}:${OBSERVER_HTTPS_PORT:-8089}:8089",
    ]
    assert "TUNNEL_TOKEN" not in text and "STAGE_SUMMARY_API_KEY" not in text


def test_reviewer_image_has_only_the_edition_writer_protocol_and_scheduler():
    text = _read("Dockerfile.reviewer")
    assert (
        "COPY review/__init__.py review/protocol.py review/editions.py review/model.py review/residents.py review/biographer.py review/reviewer.py ./review/"
        in text
    )
    assert "stage/" not in text and "aurora_history" not in text
    assert "review/model.py" not in _read("Dockerfile.observer")
    assert "biographer" not in _read("Dockerfile.observer")
