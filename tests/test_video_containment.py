import json
import os
import re
import subprocess

import pytest

import diode_calls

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


def test_video_dockerfile_runs_as_a_non_root_user():
    text = read("Dockerfile.video")
    assert "USER videouser" in text


def test_diode_carries_the_capture_toolchain():
    assert "ffmpeg" not in read("Dockerfile.video")
    assert "ffmpeg" not in read("Dockerfile.sense")
    text = read("Dockerfile.diode")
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
    body = re.split(r"\n\w[\w.-]*:", text[start:], maxsplit=1)[0]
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
    ends.append(len(re.split(r"\n\w[\w.-]*:", after, maxsplit=1)[0]))
    return after[: min(ends)]


def test_service_block_splitting_is_sound():
    # A block must contain its own image and not the next service's.
    assert "aurora-video" in service_block("video")
    assert "aurora-observer" not in service_block("video")
    assert "aurora-observer" in service_block("observer")
    assert "review_key" not in SERVICE_NAMES and "observer_password" not in SERVICE_NAMES


# The agent reaches the diode and the video service only through a recorder. Compose's own parser
# gives the sources, so a mount at another path is found too.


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


@pytest.mark.parametrize("owner", ["diode", "video"])
def test_only_the_recorder_reaches_a_services_calls(compose_config, owner):
    holders = {
        name: bool(mount.get("read_only"))
        for name, service in compose_config["services"].items()
        for mount in service.get("volumes", [])
        if os.path.basename(mount["source"]) == f"{owner}_call"
    }
    assert holders == {owner: False, "recorder": True}


def test_the_agent_mounts_nothing_of_either_service(compose_config):
    for mount in compose_config["services"]["agent"]["volumes"]:
        for text in (mount["source"].removeprefix(ROOT), mount["target"]):
            assert not re.search(r"diode|video", text), mount


def test_the_agent_image_holds_no_mountpoint_for_either_service():
    assert not re.search(r"/diode|/video", read("Dockerfile") + read("entrypoint.sh"))


def test_the_verifiers_check_the_private_calls():
    block = _verify_script_video_block()
    assert "for path in /diode /video /diode_call /video_call" in block
    assert "for svc in recorder $further_recorders" in block
    assert "169.254.169.254" in block and "os.W_OK" in block
    assert "scripts/verify_private.py" in read("scripts/verify_container.sh")
    assert "assert holders == {owner: True, **recorders}" in read("scripts/verify_private.py")


# self-tests for the mount-source helpers: prove they catch both compose
# mount syntaxes at a relocated container path — the two live evasions a
# reviewer demonstrated against an earlier, literal-string version of these
# tests (`- video:/srv/video` in the stage service, and the long-form
# mount `docker compose config` itself emits). Run against synthetic text,
# not the real file, so they hold regardless of `docker compose`
# availability and regardless of what docker-compose.yml says today.


# the service


def test_the_video_service_holds_no_credential():
    block = service_block("video")
    for line in block.splitlines():
        key = line.partition("#")[0].split(":")[0].strip()
        assert not re.search(r"(KEY|TOKEN|SECRET|PASSWORD)", key.upper()), line


def test_the_video_service_is_offline():
    block = service_block("video")
    assert "network_mode: none" in block
    assert "networks:" not in block
    assert "video_egress" not in read("docker-compose.yml")


def test_only_diode_joins_the_diode_network():
    occupants = {name for name in SERVICE_NAMES if "diode_egress" in service_block(name)}
    assert occupants == {"diode_net"}
    assert "network_mode: service:diode_net" in service_block("diode")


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
    for name in diode_calls.HOURLY_LIMITS.keys() - {"DIODE_HOURLY_MAX", "SPEECH_HOURLY_MAX"}:
        assert name in block


def test_env_example_documents_the_ceilings():
    text = read(".env.example")
    for name in diode_calls.HOURLY_LIMITS.keys() - {"DIODE_HOURLY_MAX", "SPEECH_HOURLY_MAX"}:
        assert name in text


def test_env_example_does_not_document_a_dead_variable():
    # VIDEO_STILL_KEEP is a hardcoded module constant in video.py, never
    # read from os.environ or passed through compose's environment: block.
    # A documented knob that does nothing is worse than no knob.
    text = read(".env.example")
    assert "VIDEO_STILL_KEEP" not in text


# live-stack verification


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
    start = text.index('echo "==> the diode and the video service answer every recorder')
    end = text.index('echo "==> cargo builds a new project offline against /vendor"')
    return text[start:end]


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


def test_verify_script_checks_both_media_services_are_offline():
    script = read("scripts/verify_container.sh")
    assert "for pair in sense:camera video:video" in script
    assert ".HostConfig.NetworkMode" in script
    assert 'test -S "$socket_dir/media.sock"' in script
    assert 'agent test ! -e "$socket_dir"' in script


# the garden sentence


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
    # actually reads, which is the page built from the service's table of tools.
    import video
    from scripts import build_garden

    rendered = build_garden.render_video() + " ".join(video.COMMANDS)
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
    call = source.split("def resolve_binding(", 1)[1].split("timeout=RESOLVE_TIMEOUT_SECONDS", 1)[0]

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


def test_yt_dlp_never_loads_a_configuration_file_or_plugin():
    for name in ("video.py", "sense.py"):
        source = read(name)
        assert source.count('"yt-dlp"') == 1
        assert '"yt-dlp", "--ignore-config", "--no-plugin-dirs"' in source
