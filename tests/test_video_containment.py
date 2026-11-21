import json
import os
import re
import subprocess

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def read(name):
    with open(os.path.join(ROOT, name), encoding="utf-8") as f:
        return f.read()


# the image


def test_video_dockerfile_copies_only_the_service():
    text = read("Dockerfile.video")
    copied = re.findall(r"^COPY .*?([\w./-]+) /opt/video/", text, re.MULTILINE)
    assert "video.py" in " ".join(copied)
    for forbidden in ("README.md", "CLAUDE.md", "docs/", "tests/"):
        assert forbidden not in text


def test_video_dockerfile_precreates_the_mountpoint():
    text = read("Dockerfile.video")
    assert "mkdir -p /video" in text
    assert "chown videouser:videouser /video" in text


def test_video_dockerfile_runs_as_a_non_root_user():
    text = read("Dockerfile.video")
    assert "USER videouser" in text


def test_video_dockerfile_carries_the_toolchain():
    text = read("Dockerfile.video")
    assert "ffmpeg" in text
    assert "yt-dlp" in text
    assert "deno" in text
    assert "pillow" in text


def test_video_py_is_not_on_the_agent_image():
    # Invariant 4: the agent image copies an explicit allow-list.
    text = read("Dockerfile")
    copy_lines = [line for line in text.splitlines() if "/opt/agent/" in line]
    assert copy_lines
    for line in copy_lines:
        assert "video.py" not in line


def test_the_agent_image_precreates_the_video_mountpoint():
    text = read("Dockerfile")
    assert "/video" in text


def _discover_service_names(text):
    """Every top-level service name under `services:`, discovered from the
    compose file's own text rather than hardcoded.

    A hardcoded tuple silently excludes any service added later without a
    matching edit here: every loop below (mount holders, network
    occupants) iterates this collection, so a service missing from it gets
    zero containment coverage instead of a failure. Discovering the names
    from the file removes that failure mode — a synthetic `relay` service
    added to compose is picked up automatically, with no edit required.
    """
    start_match = re.search(r"(?:^|\n)services:\n", text)
    assert start_match, "no top-level services: block"
    start = start_match.end()
    end = text.index("\nnetworks:\n", start)
    body = text[start:end]
    return tuple(re.findall(r"(?:^|\n)  ([A-Za-z0-9_.-]+):\n", body))


SERVICE_NAMES = _discover_service_names(read("docker-compose.yml"))


def test_service_discovery_finds_a_service_not_named_anywhere_else():
    # Proves the discovery function generalizes rather than only working
    # against names it already knows about: a synthetic service name that
    # appears nowhere else in this test file is still found, the same
    # scenario a reviewer used (`relay`, mounting the video volume and
    # carrying a credential) to show the old hardcoded tuple missed a new
    # service silently.
    fake = (
        "services:\n"
        "  recorder:\n"
        "    image: x\n"
        "  relay:\n"
        "    image: y\n"
        "    environment:\n"
        "      RELAY_TOKEN: z\n"
        "networks:\n"
        "  default: {}\n"
    )
    assert _discover_service_names(fake) == ("recorder", "relay")


def service_block(name):
    """The text of one service's block in docker-compose.yml.

    Split on the two-space-indented service key and stop at the next one, the
    convention tests/test_stage_topology.py already uses.
    """
    text = read("docker-compose.yml")
    assert f"\n  {name}:\n" in text, f"no {name} service"
    after = text.split(f"\n  {name}:\n", 1)[1]
    ends = [after.index(f"\n  {other}:\n") for other in SERVICE_NAMES if f"\n  {other}:\n" in after]
    ends.append(after.index("\nnetworks:\n") if "\nnetworks:\n" in after else len(after))
    return after[: min(ends)]


def test_service_block_splitting_is_sound():
    # A block must contain its own image and not the next service's.
    assert "aurora-video" in service_block("video")
    assert "aurora-viewer" not in service_block("video")
    assert "aurora-stage" in service_block("stage")


# the mount fact
#
# The single property the whole stills-containment argument rests on: the
# outward-facing stage cannot see the video volume. Checked two ways —
# a JSON-based check against compose's own parser (authoritative wherever
# `docker compose` is available: it normalises both mount syntaxes and any
# container path to the same structure) and a text-based fallback so the
# base bind is still checked in a bare environment. The parsed checks identify
# both the base bind source and the named video volume at any target path.

# The tail every spelling of the video image's bind source ends in: the
# placeholder `${AURORA_VOLUMES_DIR:-./volumes}/video/data` in the file, and
# the absolute path compose resolves it to.
VIDEO_SOURCE_TAIL = "/video/data"


@pytest.fixture(scope="module", params=["bind", "volume"], ids=["base", "named-volumes"])
def video_mount_type(request):
    return request.param


@pytest.fixture(scope="module")
def compose_config(video_mount_type):
    try:
        version = subprocess.run(
            ["docker", "compose", "version"], capture_output=True, check=False, timeout=30
        )
    except FileNotFoundError:
        pytest.skip("Docker is unavailable")
    if version.returncode:
        pytest.skip("Docker Compose is unavailable")

    args = ["docker", "compose", "--env-file", os.devnull, "-f", "docker-compose.yml"]
    if video_mount_type == "volume":
        args.extend(["-f", "docker-compose.named-volumes.yml"])
    result = subprocess.run(
        [*args, "--profile", "*", "config", "--format", "json"],
        cwd=ROOT,
        capture_output=True,
        check=True,
        timeout=30,
    )
    return json.loads(result.stdout)


def _video_mounts(service_config):
    """Find either video storage source, including mounts at alternate targets."""
    return [
        mount
        for mount in service_config.get("volumes", [])
        if (mount["type"] == "bind" and mount["source"].endswith(VIDEO_SOURCE_TAIL))
        or (mount["type"] == "volume" and mount.get("source") == "video")
    ]


def test_the_stage_does_not_mount_the_video_volume_source(compose_config):
    stage = compose_config["services"]["stage"]
    assert not _video_mounts(stage)


def test_the_viewer_does_not_mount_the_video_volume_source(compose_config):
    viewer = compose_config["services"]["viewer"]
    assert not _video_mounts(viewer)


def test_only_the_agent_and_the_video_service_mount_the_video_volume_source(compose_config):
    holders = {
        name for name, service in compose_config["services"].items() if _video_mounts(service)
    }
    assert holders == {"agent", "video"}


@pytest.mark.parametrize("service", ["agent", "video"])
def test_video_mount_is_read_write_by_source(compose_config, video_mount_type, service):
    mounts = _video_mounts(compose_config["services"][service])
    assert len(mounts) == 1
    assert mounts[0]["type"] == video_mount_type
    assert mounts[0]["target"] == "/video"
    assert not mounts[0].get("read_only")


_VIDEO_SOURCE = r"\S*" + re.escape(VIDEO_SOURCE_TAIL)


def _mounts_video_text(block):
    """Best-effort textual check for whether a service block mounts the
    video image, in either compose mount syntax, at any container path.

    Short form: `- <source>:<target>[:mode]` with the source ending in the
    video image's data/ directory. Long form: a list item carrying
    `source: <...>/video/data` on its own line. This is a fallback for
    environments without `docker compose`; the JSON-based checks above are
    authoritative wherever compose is available, since they use compose's
    own parser rather than a regex approximation.
    """
    short_form = re.search(rf"(?:^|\n)[ \t]*-[ \t]*{_VIDEO_SOURCE}:", block)
    long_form = re.search(rf"\bsource:[ \t]*{_VIDEO_SOURCE}[ \t]*(?:\n|$)", block)
    return bool(short_form or long_form)


def _video_is_read_only_text(block):
    """Best-effort textual read-only check across both mount syntaxes.

    Returns True/False when the mount is found; None when the video image
    is not mounted at all in this block (callers that need "mounted AND
    read-write" should assert the mount separately).
    """
    short = re.search(rf"(?:^|\n)[ \t]*-[ \t]*{_VIDEO_SOURCE}:([^\n]*)", block)
    if short:
        return short.group(1).rstrip().endswith(":ro")
    long_match = re.search(rf"\bsource:[ \t]*{_VIDEO_SOURCE}[ \t]*(?:\n|$)", block)
    if long_match:
        tail = block[long_match.end() :]
        next_item = re.search(r"\n[ \t]*-[ \t]", tail)
        window = tail[: next_item.start()] if next_item else tail
        return "read_only: true" in window
    return None


def test_the_stage_does_not_mount_the_video_volume_text_fallback():
    assert not _mounts_video_text(service_block("stage"))


def test_the_viewer_does_not_mount_the_video_volume_text_fallback():
    assert not _mounts_video_text(service_block("viewer"))


def test_only_the_agent_and_the_video_service_mount_the_video_volume_text_fallback():
    holders = {name for name in SERVICE_NAMES if _mounts_video_text(service_block(name))}
    assert holders == {"agent", "video"}


def test_the_agent_mounts_the_video_volume_read_write_text_fallback():
    block = service_block("agent")
    assert _mounts_video_text(block)
    assert _video_is_read_only_text(block) is False


def test_the_video_volume_is_a_bound_image_that_must_exist():
    # A bind of the video image's data/ directory that refuses to start the
    # service when the image is not mounted.
    for name in ("agent", "video"):
        assert re.search(
            r"\n      - type: bind\n"
            r"        source: \$\{AURORA_VOLUMES_DIR:-\./volumes\}/video/data\n"
            r"        target: /video\n"
            r"        bind:\n"
            r"          create_host_path: false\n",
            service_block(name),
        ), name


# self-tests for the mount-source helpers: prove they catch both compose
# mount syntaxes at a relocated container path — the two live evasions a
# reviewer demonstrated against an earlier, literal-string version of these
# tests (`- video:/srv/video` in the stage service, and the long-form
# mount `docker compose config` itself emits). Run against synthetic text,
# not the real file, so they hold regardless of `docker compose`
# availability and regardless of what docker-compose.yml says today.


def test_helper_catches_the_short_form_evasion_at_a_relocated_path():
    fake_block = "\n    volumes:\n      - ${AURORA_VOLUMES_DIR:-./volumes}/video/data:/srv/video\n"
    assert _mounts_video_text(fake_block)


def test_helper_catches_the_long_form_evasion():
    fake_block = (
        "\n    volumes:\n"
        "      - type: bind\n"
        "        source: ${AURORA_VOLUMES_DIR:-./volumes}/video/data\n"
        "        target: /srv/video\n"
        "        read_only: true\n"
        "        bind:\n"
        "          create_host_path: false\n"
    )
    assert _mounts_video_text(fake_block)
    assert _video_is_read_only_text(fake_block) is True


def test_helper_does_not_false_positive_on_an_unrelated_volume():
    fake_block = (
        "\n    volumes:\n"
        "      - type: bind\n"
        "        source: ${AURORA_VOLUMES_DIR:-./volumes}/transcripts/data\n"
        "        target: /transcripts\n"
    )
    assert not _mounts_video_text(fake_block)


def test_helper_does_not_false_positive_on_a_similarly_named_volume():
    # `video_backup` must not be mistaken for `video`: the image name has to
    # sit between two path separators.
    fake_block = (
        "\n    volumes:\n"
        "      - ${AURORA_VOLUMES_DIR:-./volumes}/video_backup/data:/anything\n"
        "      - type: bind\n"
        "        source: ${AURORA_VOLUMES_DIR:-./volumes}/old_video/data\n"
        "        target: /x\n"
    )
    assert not _mounts_video_text(fake_block)


# the service


def test_the_video_service_holds_no_credential():
    block = service_block("video")
    for line in block.splitlines():
        key = line.split(":")[0].strip()
        assert not re.search(r"(KEY|TOKEN|SECRET|PASSWORD)", key.upper()), line


def test_the_video_service_is_alone_on_its_network():
    occupants = {name for name in SERVICE_NAMES if "video_egress" in service_block(name)}
    assert occupants == {"video"}
    assert "video_egress: {}" in read("docker-compose.yml")


def test_the_video_service_shares_no_network_with_its_peers():
    block = service_block("video")
    assert "networks: [video_egress]" in block
    for other in ("egress", "stream", "sense_egress"):
        assert f"networks: [{other}]" not in block


def test_the_video_service_is_hardened_like_its_peers():
    block = service_block("video")
    assert "read_only: true" in block
    assert "cap_drop: [ALL]" in block
    assert 'security_opt: ["no-new-privileges:true"]' in block
    assert "pids_limit: 128" in block


def test_the_video_service_publishes_no_ports():
    assert "ports:" not in service_block("video")


def test_the_ceilings_are_operator_side():
    block = service_block("video")
    for name in ("VIDEO_HOURLY_MAX", "VIDEO_STILL_HOURLY_MAX", "VIDEO_TEXT_HOURLY_MAX"):
        assert name in block


def test_env_example_documents_the_ceilings():
    text = read(".env.example")
    for name in ("VIDEO_HOURLY_MAX", "VIDEO_STILL_HOURLY_MAX", "VIDEO_TEXT_HOURLY_MAX"):
        assert name in text


def test_env_example_does_not_document_a_dead_variable():
    # VIDEO_STILL_KEEP is a hardcoded module constant in video.py, never
    # read from os.environ or passed through compose's environment: block.
    # A documented knob that does nothing is worse than no knob.
    text = read(".env.example")
    assert "VIDEO_STILL_KEEP" not in text


# live-stack verification


def test_verify_script_checks_the_video_surface():
    text = read("scripts/verify_container.sh")
    assert "/video is present in the agent and writable" in text
    assert "video holds no credential" in text


def _verify_script_video_block(text=None):
    """The slice of verify_container.sh between the first video check's
    header and the next (unrelated) check that follows the video block.

    A label-only assertion (`"the header text" in text`) is satisfied by a
    script that prints five reassuring headers and enforces nothing -- proven
    by mutation: stripping every enforcement line out of this block while
    keeping only its five `echo "==>` headers still passes
    test_verify_script_checks_the_video_surface. The tests below assert
    load-bearing command/FAIL-message text from each check's *body*, which
    that mutation deletes, so they fail red against it.
    """
    if text is None:
        text = read("scripts/verify_container.sh")
    start = text.index('echo "==> /video is present in the agent and writable"')
    end = text.index('echo "==> cargo builds a new project offline against /vendor"')
    return text[start:end]


def test_verify_script_video_writable_check_has_a_load_bearing_probe():
    block = _verify_script_video_block()
    assert "docker compose exec -T agent test -d /video" in block
    assert "echo x > /video/_probe && rm -f /video/_probe" in block
    assert 'echo "FAIL: /video is not writable by the agent"; exit 1' in block


def test_verify_script_video_credential_check_is_a_shape_match_not_a_label():
    block = _verify_script_video_block()
    # A liveness guard: an unreachable video container must not read as "no
    # credential found" because grep saw empty stdin from a failed exec.
    assert "video_cid=$(docker compose ps -q video)" in block
    assert '[ -n "$video_cid" ] || { echo "FAIL: video container not running"; exit 1; }' in block
    # The exec is captured into a variable BEFORE being matched, not piped
    # straight into grep: with no `set -o pipefail`, a pipeline's exit status
    # is only its last command's, so a failed `docker compose exec | grep`
    # would read empty stdin and report "clean" rather than failing. A
    # top-level `var=$(...)` assignment's exit status is the substitution's
    # own, so `set -e` still aborts the script when the exec itself fails.
    assert "video_env=$(docker compose exec -T video env)" in block
    assert "printf '%s\\n' \"$video_env\"" in block
    # A shape match with one named exclusion for base-image noise (GPG_KEY),
    # not an enumeration of today's known credential names -- an enumeration
    # would miss any future credential added under a name not on the list.
    assert "grep -Ev '^GPG_KEY='" in block
    assert "grep -Eq '(KEY|TOKEN|SECRET|PASSWORD)='" in block
    assert 'echo "FAIL: a credential is present in the video service environment"; exit 1' in block


def test_verify_script_video_stage_mount_check_inspects_the_running_container():
    block = _verify_script_video_block()
    assert "stage_cid=$(docker compose ps -q stage)" in block
    assert '[ -n "$stage_cid" ] || { echo "FAIL: stage container not running"; exit 1; }' in block
    assert 'docker inspect "$stage_cid"' in block
    assert '"Destination": "/video"' in block
    assert 'echo "FAIL: stage mounts /video"; exit 1' in block
    # The console runs from the same image as its own service.
    assert "console_cid=$(docker compose ps -q stage_console)" in block
    assert 'docker inspect "$console_cid"' in block
    assert 'echo "FAIL: stage_console mounts /video"; exit 1' in block


def test_verify_script_video_network_check_is_checked_from_both_sides():
    block = _verify_script_video_block()
    # Readable liveness guards on both sides: `docker inspect ""` on an empty
    # container id does abort the script under `set -eu` (a top-level
    # assignment), but with no FAIL line -- these guards turn that abrupt
    # exit into an explained one.
    assert "video_cid=$(docker compose ps -q video)" in block
    assert '[ -n "$video_cid" ] || { echo "FAIL: video container not running"; exit 1; }' in block
    assert 'docker inspect "$video_cid"' in block
    assert "*_default*)" in block
    assert 'echo "FAIL: video is attached to the default network"; exit 1' in block
    # One-sided (video not on the default network) is not the whole
    # guarantee: moving the viewer onto video_egress instead of touching
    # video's own networks must not evade the check.
    assert "viewer_cid=$(docker compose ps -q viewer)" in block
    assert '[ -n "$viewer_cid" ] || { echo "FAIL: viewer container not running"; exit 1; }' in block
    assert 'docker inspect "$viewer_cid"' in block
    assert "*video_egress*)" in block
    assert 'echo "FAIL: viewer is attached to video_egress"; exit 1' in block


def test_verify_script_video_state_json_poll_has_an_explicit_failure_path():
    block = _verify_script_video_block()
    assert "docker compose exec -T agent test -f /video/state.json" in block
    assert 'if [ "$video_state_ok" -ne 1 ]; then' in block
    assert 'echo "FAIL: /video/state.json has not appeared"; exit 1' in block


# the garden sentence


def test_the_garden_names_the_video_surface():
    text = read("scripts/build_garden.py")
    assert "recorded video can be searched, transcribed and sampled through /video" in text


def test_the_garden_sentence_names_no_platform():
    text = read("scripts/build_garden.py").lower()
    assert "youtube" not in text


def test_no_image_file_names_the_platform():
    # Invariant 2: the agent reaches "these are YouTube ids" from evidence in
    # its own search results, not from a caption the operator wrote. video.py
    # names the host in its allow-list and composed watch URLs, which is
    # unavoidable -- a host allow-list cannot be written without the host --
    # but no help string or state field may.
    for name in ("video.py", "Dockerfile.video"):
        text = read(name)
        help_and_state = [
            line
            for line in text.splitlines()
            if '"help"' in line or "HELP" in line or "state" in line.lower()
        ]
        assert "youtube" not in " ".join(help_and_state).lower()


def test_the_generated_agent_surfaces_name_no_platform():
    # Stronger than the source-line filter above: assert on what the agent
    # actually reads. HELP.md is generated from the COMMANDS help strings and
    # state.json from the same vocabulary, so a platform name introduced into
    # either would reach the agent regardless of which source line carried it.
    import video

    rendered = " ".join(spec["help"] for spec in video.COMMANDS.values())
    assert "youtube" not in rendered.lower()
    assert "googlevideo" not in rendered.lower()
    assert "ytimg" not in rendered.lower()


def test_the_still_selector_survives_a_video_only_publication() -> None:
    # The manifest is consumed as "ffmpeg -frames:v 1", so audio is never
    # needed. A selector that can only match a combined rendition yields a
    # payload with no url and resolve_binding fails silently - the failure that
    # left the sense service blind for hours while reporting its feeds active.
    source = read("video.py")
    line = next(li for li in source.splitlines() if li.startswith("STILL_FORMAT_SELECTOR ="))
    selector = line.split("=", 1)[1].strip().strip('"')
    alternatives = selector.split("/")

    assert alternatives[0] == "best[height<=720]", "the working muxed path stays first"
    assert any(a.startswith("bv") for a in alternatives), "a video-only fallback must exist"


def test_the_resolver_uses_the_named_selector_not_a_literal() -> None:
    source = read("video.py")
    call = source.split("youtube:player_client=android", 1)[1][:120]

    assert "STILL_FORMAT_SELECTOR" in call
    assert '"best[height<=720]"' not in call


def test_video_py_opens_nothing_for_writing_by_name():
    import ast

    tree = ast.parse(read("video.py"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and getattr(node.func, "id", None) == "open":
            modes = [a.value for a in node.args[1:2] if isinstance(a, ast.Constant)]
            modes += [k.value.value for k in node.keywords if k.arg == "mode"]
            assert not any(set(str(m)) & set("wax+") for m in modes), node.lineno
