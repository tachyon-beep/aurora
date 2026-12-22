"""Every bounded mount is a bind of its image's data/ directory that fails closed.

The checks read docker-compose.yml and the generated override through
tests/compose_text.py, so they hold where Docker is not installed. A bounded
mount binds `${AURORA_VOLUMES_DIR:-./volumes}/<name>/data` in long syntax with
`create_host_path: false`: when the image is not mounted, data/ does not exist
and the service refuses to start instead of writing to the host disk.
"""

import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import build_compose  # noqa: E402
import compose_text  # noqa: E402
import volume_images  # noqa: E402

SOURCE_ROOT = "${AURORA_VOLUMES_DIR:-./volumes}"
COUNTS = (1, 2, 4, 8)

# The mounts that are not bounded images: two operator-provisioned read-only
# trees, the sense ring and the four private socket directories.
UNBOUNDED_TARGETS = {
    "/vendor",
    "/corpus",
    "/sense",
    "/diode_camera",
    "/diode_video",
    "/diode_call",
    "/video_call",
    "/run/observer",
    "/data",
    "/evidence/shared/sense",
}

BASE_TOPOLOGY = {
    ("agent", "/build", False),
    ("agent", "/corpus", True),
    ("agent", "/llm/console", False),
    ("agent", "/llm/sock", True),
    ("agent", "/pump", False),
    ("agent", "/sense", True),
    ("agent", "/state", False),
    ("agent", "/telemetry", False),
    ("agent", "/vendor", True),
    ("agent", "/press", False),
    ("diode", "/diode", False),
    ("diode", "/diode_call", False),
    ("diode", "/diode_camera", False),
    ("diode", "/diode_video", False),
    ("sense", "/diode_camera", True),
    ("video", "/diode_video", True),
    ("recorder", "/diode_call", True),
    ("recorder", "/video_call", True),
    ("recorder", "/llm/console", True),
    ("recorder", "/llm/sock", False),
    ("recorder", "/transcripts", False),
    ("sense", "/sense", False),
    ("observer", "/evidence/agent-1/transcripts", True),
    ("observer", "/evidence/agent-1/telemetry", True),
    ("observer", "/evidence/shared/sense", True),
    ("observer", "/evidence/shared/diode", True),
    ("observer", "/evidence/shared/press", True),
    ("observer", "/index", False),
    ("observer", "/run/observer", False),
    ("observer", "/samples", False),
    ("observer", "/editions", True),
    ("reviewer", "/samples", True),
    ("reviewer", "/editions", False),
    ("gateway", "/run/observer", True),
    ("gateway", "/data", False),
    ("video", "/video_call", False),
}
FURTHER_HOST_TOPOLOGY = (
    ("agent", "/llm/console{n}", False),
    ("agent", "/llm/sock{n}", True),
    ("agent", "/telemetry{n}", False),
    ("recorder_{n}", "/diode_call", True),
    ("recorder_{n}", "/video_call", True),
    ("recorder_{n}", "/llm/console", True),
    ("recorder_{n}", "/llm/sock", False),
    ("recorder_{n}", "/transcripts", False),
    ("observer", "/evidence/agent-{n}/transcripts", True),
    ("observer", "/evidence/agent-{n}/telemetry", True),
)


def _base() -> str:
    return (ROOT / "docker-compose.yml").read_text(encoding="utf-8")


def _stack(count: int) -> dict:
    """The base services with the override for count hosts merged in."""
    return compose_text.merged(_base(), build_compose.build_text(count))


def _topology(services: dict) -> list[tuple[str, str, bool]]:
    """Every (service, target, read_only), sorted, duplicates kept."""
    return sorted(
        (name, target, read_only)
        for name, body in services.items()
        for _, target, read_only in compose_text.mount_flags(body)
    )


def _expected_topology(count: int) -> list[tuple[str, str, bool]]:
    grown = {
        (service.format(n=n), target.format(n=n), read_only)
        for n in range(2, count + 1)
        for service, target, read_only in FURTHER_HOST_TOPOLOGY
    }
    return sorted(BASE_TOPOLOGY | grown)


# ---------- (a) the topology is unchanged ----------


def test_the_base_files_mounts_keep_their_services_targets_and_flags() -> None:
    assert _topology(compose_text.services(_base())) == sorted(BASE_TOPOLOGY)


@pytest.mark.parametrize("count", (2, 4, 8))
def test_the_merged_mounts_keep_their_services_targets_and_flags(count: int) -> None:
    assert _topology(_stack(count)) == _expected_topology(count)


# ---------- the reader understands both mount syntaxes ----------


def test_the_reader_parses_a_long_syntax_mount_and_its_bind_options() -> None:
    text = (
        "services:\n"
        "  a:\n"
        "    volumes:\n"
        "      - type: bind\n"
        "        source: ${AURORA_VOLUMES_DIR:-./volumes}/llm_sock/data\n"
        "        target: /llm/sock\n"
        "        read_only: true\n"
        "        bind:\n"
        "          create_host_path: false\n"
        "      # a comment between items\n"
        "      - ./volumes/vendor:/vendor:ro\n"
        "    tmpfs:\n"
        "      - /work:size=8g,uid=65532,gid=65532\n"
        "    ports:\n"
        '      - "127.0.0.1:${PORT:-8090}:8090"\n'
    )
    body = compose_text.services(text)["a"]

    assert body["volumes"] == [
        {
            "type": "bind",
            "source": "${AURORA_VOLUMES_DIR:-./volumes}/llm_sock/data",
            "target": "/llm/sock",
            "read_only": "true",
            "bind": {"create_host_path": "false"},
        },
        "./volumes/vendor:/vendor:ro",
    ]
    assert body["tmpfs"] == ["/work:size=8g,uid=65532,gid=65532"]
    assert body["ports"] == ["127.0.0.1:${PORT:-8090}:8090"]
    assert compose_text.mount_flags(body) == [
        ("${AURORA_VOLUMES_DIR:-./volumes}/llm_sock/data", "/llm/sock", True),
        ("./volumes/vendor", "/vendor", True),
    ]


def test_the_reader_keeps_a_short_named_volume_a_scalar() -> None:
    text = "services:\n  a:\n    volumes:\n      - state:/state\n      - pump:/pump:ro\n"
    body = compose_text.services(text)["a"]

    assert body["volumes"] == ["state:/state", "pump:/pump:ro"]
    assert compose_text.mount_flags(body) == [("state", "/state", False), ("pump", "/pump", True)]


def test_the_reader_attaches_eight_space_keys_to_list_items_alone() -> None:
    # Build arguments sit at eight spaces under a six-space mapping entry, not
    # under a list item; they stay ignored as before.
    text = (
        "services:\n"
        "  a:\n"
        "    build:\n"
        "      args:\n"
        '        AURORA_HOSTS: "2"\n'
        "    volumes:\n"
        "      - type: bind\n"
        "        target: /x\n"
    )
    body = compose_text.services(text)["a"]

    assert body["build"] == {"args": ""}
    assert body["volumes"] == [{"type": "bind", "target": "/x"}]


# ---------- (b) every bounded mount is a bind that never creates its source ----------


def _bounded(services: dict):
    """Each (service, entry) whose target is a bounded image's."""
    for name, body in services.items():
        for entry, (_, target, _) in zip(body.get("volumes") or [], compose_text.mount_flags(body)):
            if target not in UNBOUNDED_TARGETS:
                yield name, entry


@pytest.mark.parametrize("count", COUNTS)
def test_every_bounded_mount_binds_an_image_data_directory_that_must_exist(count: int) -> None:
    names = set(volume_images.names(count))
    found = list(_bounded(_stack(count)))

    assert found, "no bounded mount was read"
    for service, entry in found:
        assert isinstance(entry, dict), f"{service} mounts {entry!r} in short syntax"
        assert set(entry) <= {"type", "source", "target", "read_only", "bind"}, entry
        assert entry.get("type") == "bind", f"{service} {entry}"
        assert entry.get("bind") == {"create_host_path": "false"}, f"{service} {entry}"
        assert entry.get("read_only") in (None, "true"), f"{service} {entry}"
        match = re.fullmatch(r"\$\{AURORA_VOLUMES_DIR:-\./volumes\}/(\w+)/data", entry["source"])
        assert match, f"{service} binds {entry['source']}"
        assert match.group(1) in names, f"{service} binds {match.group(1)}, not an image"


# ---------- (c) the bounded sources are the planned images ----------


def _bounded_sources(services: dict) -> set[str]:
    return {
        source
        for body in services.values()
        for source, target, _ in compose_text.mount_flags(body)
        if target not in UNBOUNDED_TARGETS
    }


def _planned_sources(tmp_path: Path, count: int) -> set[str]:
    # An empty env file and environment: the operator's .env is never read.
    source = tmp_path / "empty.env"
    source.write_text("", encoding="utf-8")
    return {f"{SOURCE_ROOT}/{image.name}/data" for image in volume_images.plan(count, source, {})}


@pytest.mark.parametrize("count", COUNTS)
def test_the_bounded_sources_are_exactly_the_planned_images(tmp_path: Path, count: int) -> None:
    assert _bounded_sources(_stack(count)) == _planned_sources(tmp_path, count)


# ---------- (d) no named volume remains ----------


@pytest.mark.parametrize("count", COUNTS)
def test_only_the_dashboard_socket_uses_a_named_volume(count: int) -> None:
    shared = [
        (name, source, target, ro)
        for name, body in _stack(count).items()
        for source, target, ro in compose_text.mount_flags(body)
        if not source.startswith(("${", "./", "/"))
    ]
    assert sorted(shared) == [
        ("gateway", "observer_socket", "/run/observer", True),
        ("observer", "observer_socket", "/run/observer", False),
    ]


def test_the_base_file_no_longer_reads_the_old_build_directory_setting() -> None:
    assert "AURORA_BUILD_DIR" not in _base()


# ---------- (e) private targets are mounted only by their services ----------


@pytest.mark.parametrize("count", COUNTS)
@pytest.mark.parametrize(
    ("target", "allowed"),
    [
        ("/state", r"agent"),
        ("/pump", r"agent"),
        ("/press", r"agent"),
        ("/diode", r"diode"),
        ("/diode_call", r"diode|recorder(_\d+)?"),
        ("/video_call", r"video|recorder(_\d+)?"),
        ("/index", r"observer"),
        ("/samples", r"observer|reviewer"),
        ("/editions", r"observer|reviewer"),
        ("/run/observer", r"observer|gateway"),
        ("/data", r"gateway"),
    ],
)
def test_a_private_target_is_mounted_only_by_its_services(
    count: int, target: str, allowed: str
) -> None:
    holders = [
        name
        for name, body in _stack(count).items()
        if any(mounted == target for _, mounted, _ in compose_text.mount_flags(body))
    ]

    assert holders, f"nothing mounts {target}"
    strays = [name for name in holders if not re.fullmatch(allowed, name)]
    assert not strays, f"{strays} mount {target}"


# ---------- (f) the base file binds what the manifest gives each role ----------


def _in_base_sources() -> set[str]:
    return {f"{SOURCE_ROOT}/{kind.name}/data" for kind in volume_images.KINDS if kind.in_base}


def test_each_base_service_binds_what_the_manifest_gives_its_role() -> None:
    declared = _in_base_sources()
    services = compose_text.services(_base())
    binding = set()
    for name, body in services.items():
        bounded = sorted(
            mount for mount in compose_text.mount_flags(body) if mount[1] not in UNBOUNDED_TARGETS
        )
        expected = sorted(
            mount for mount in volume_images.mounts_for(name, 1) if mount[0] in declared
        )
        assert bounded == expected, f"{name} binds {bounded}, not {expected}"
        if bounded:
            binding.add(name)

    assert binding == {"agent", "recorder", "diode", "observer", "reviewer"}


# ---------- (g) a kind docker-compose.yml does not declare ----------

POLL = volume_images.Kind(
    "poll",
    "16M",
    "AURORA_POLL_SIZE",
    volume_images.PER_HOST,
    True,
    False,
    (("agent", "/poll{n}", False), ("recorder", "/poll", True), ("observer", "/poll{slot}", True)),
)
TALLY = volume_images.Kind(
    "tally",
    "16M",
    "AURORA_TALLY_SIZE",
    volume_images.SHARED,
    True,
    False,
    (("agent", "/tally", False), ("video", "/tally", True)),
)


def test_without_such_a_kind_one_host_generates_no_services() -> None:
    assert build_compose.build_text(1) == build_compose.HEADER + "services: {}\n"


@pytest.mark.parametrize("count", COUNTS)
def test_a_kind_the_base_file_lacks_reaches_its_roles_at_every_host(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, count: int
) -> None:
    monkeypatch.setattr(volume_images, "KINDS", volume_images.KINDS + (POLL, TALLY))
    services = _stack(count)

    for n in range(1, count + 1):
        image = volume_images.host_name("poll", n)
        suffix = "" if n == 1 else f"_{n}"
        agent_target = "/poll" if n == 1 else f"/poll{n}"
        source = f"{SOURCE_ROOT}/{image}/data"
        assert (source, agent_target, False) in compose_text.mount_flags(services["agent"])
        assert (source, "/poll", True) in compose_text.mount_flags(services["recorder" + suffix])
        assert (source, f"/poll{n}", True) in compose_text.mount_flags(services["observer"])

    tally = (f"{SOURCE_ROOT}/tally/data", "/tally", False)
    assert compose_text.mount_flags(services["agent"]).count(tally) == 1
    assert (tally[0], "/tally", True) in compose_text.mount_flags(services["video"])

    # Long syntax, failing closed, and one source per planned image.
    added = [
        entry for _, entry in _bounded(services) if entry["target"].startswith(("/poll", "/tally"))
    ]
    assert all(entry["bind"] == {"create_host_path": "false"} for entry in added)
    assert _bounded_sources(services) == _planned_sources(tmp_path, count)

    # Nothing else moves.
    rest = [m for m in _topology(services) if not m[1].startswith(("/poll", "/tally"))]
    assert rest == _expected_topology(count)


def test_a_kind_the_base_file_lacks_patches_only_volumes_at_one_host(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(volume_images, "KINDS", volume_images.KINDS + (POLL, TALLY))
    patched = compose_text.services(build_compose.build_text(1))

    assert sorted(patched) == ["agent", "observer", "recorder", "video"]
    for name, body in patched.items():
        assert list(body) == ["volumes"], f"{name} patches {sorted(body)}"


# ---------- (h) every writable source sits under the volumes root ----------


@pytest.mark.parametrize("count", COUNTS)
def test_only_static_assets_gateway_and_socket_sit_outside_the_run_root(
    count: int,
) -> None:
    elsewhere = {
        (name, source, target, read_only)
        for name, body in _stack(count).items()
        for source, target, read_only in compose_text.mount_flags(body)
        if not source.startswith(f"{SOURCE_ROOT}/")
    }

    assert elsewhere == {
        ("agent", "./volumes/vendor", "/vendor", True),
        ("agent", "./volumes/corpus", "/corpus", True),
        ("observer", "observer_socket", "/run/observer", False),
        ("gateway", "observer_socket", "/run/observer", True),
        ("gateway", "${AURORA_EDGE_DATA:-./volumes/edge}", "/data", False),
    }


@pytest.mark.parametrize("count", COUNTS)
def test_the_sense_directory_is_a_bind_under_the_volumes_root(count: int) -> None:
    sense = [
        (name, source, read_only)
        for name, body in _stack(count).items()
        for source, target, read_only in compose_text.mount_flags(body)
        if target in {"/sense", "/evidence/shared/sense"}
    ]

    assert sorted(sense) == sorted(
        [("sense", f"{SOURCE_ROOT}/sense", False), ("agent", f"{SOURCE_ROOT}/sense", True)]
        + [("observer", f"{SOURCE_ROOT}/sense", True)]
    )


@pytest.mark.parametrize("count", (1, 3))
def test_missing_sense_directory_cannot_be_created_on_the_wrong_disk(count):
    for body in _stack(count).values():
        for entry, (_, target, _) in zip(body.get("volumes") or [], compose_text.mount_flags(body)):
            if target in {"/sense", "/evidence/shared/sense"}:
                assert entry["bind"] == {"create_host_path": "false"}
