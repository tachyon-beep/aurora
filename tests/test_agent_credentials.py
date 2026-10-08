"""Pins for the claims CLAUDE.md makes about the agent's credentials and image.

Invariant 3: no real credential is reachable by the agent. Invariant 4: the
agent image copies an explicit allow-list into /opt/agent.
"""

import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tests"))

import build_compose  # noqa: E402
import compose_text  # noqa: E402

# A variable whose NAME ends in a credential word, matched on the name boundary
# the way scripts/verify_container.sh matches `(KEY|TOKEN|SECRET|PASSWORD)=`.
# CONTEXT_WINDOW_TOKENS is a limit, not a credential, and does not match.
CREDENTIAL_REFERENCE = re.compile(
    r"\$\{?[A-Za-z0-9_]*(?:KEY|TOKEN|SECRET|PASSWORD)(?::?-|:?\?|\}|$)"
)


def _agent_environments():
    base = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    yield "docker-compose.yml", compose_text.services(base)["agent"]
    for count in range(2, build_compose.MAX_HOSTS + 1):
        override = compose_text.services(build_compose.build_text(count))
        yield f"build_text({count})", override["agent"]


def _environment(body):
    environment = body.get("environment") or {}
    if isinstance(environment, list):
        pairs = [item.partition("=")[::2] for item in environment]
        return {name: value for name, value in pairs}
    return environment


def test_the_credential_pattern_separates_limits_from_keys():
    for credential in (
        "${OPENROUTER_API_KEY}",
        "${LLM_API_KEY:-}",
        "${STAGE_CONSOLE_TOKEN:-x}",
        "${SOME_SECRET}",
        "${DB_PASSWORD:-}",
        "$OPENROUTER_API_KEY",
    ):
        assert CREDENTIAL_REFERENCE.search(credential), credential
    for limit in (
        "${CONTEXT_WINDOW_TOKENS:-120000}",
        "${CONTEXT_WINDOW_EVICTION_TOKENS:-}",
        "${HOST2_CONTEXT_WINDOW_TOKENS:-${CONTEXT_WINDOW_TOKENS:-120000}}",
        "${KEYBOARD:-}",
    ):
        assert not CREDENTIAL_REFERENCE.search(limit), limit


def test_the_agent_environment_interpolates_no_credential():
    for label, body in _agent_environments():
        assert body.get("env_file") is None, label
        for name, value in _environment(body).items():
            assert not CREDENTIAL_REFERENCE.search(str(value)), f"{label}: {name}={value}"


def test_the_agent_api_key_is_the_dummy_value():
    base = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    assert _environment(compose_text.services(base)["agent"])["OPENROUTER_API_KEY"] == "sk-dummy"
    for count in range(2, build_compose.MAX_HOSTS + 1):
        override = compose_text.services(build_compose.build_text(count))["agent"]
        assert "OPENROUTER_API_KEY" not in _environment(override), count


# The agent image's allow-list. A change here needs a CLAUDE.md invariant-4 review.
AGENT_IMAGE_FILES = [
    "agent.py",
    "chassis.py",
    "watchdog.py",
    "command_runtime.py",
    "system_prompt.txt",
    "user_prompt.txt",
]


def _copies_into_opt_agent():
    text = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    text = text.replace("\\\n", " ")
    copies = []
    for line in text.splitlines():
        if not line.startswith("COPY "):
            continue
        words = [word for word in line.split()[1:] if not word.startswith("--")]
        if words[-1].startswith("/opt/agent"):
            copies.append(words)
    return copies


def test_the_agent_image_copies_exactly_the_allow_list():
    copies = _copies_into_opt_agent()
    assert len(copies) == 1, "there is no other COPY into /opt/agent"
    *sources, destination = copies[0]
    assert destination == "/opt/agent/"
    assert sources == AGENT_IMAGE_FILES


def test_the_dockerignore_excludes_human_docs_and_the_books_marker():
    entries = {
        line.strip()
        for line in (ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.startswith("#")
    }
    for pattern in ("README.md", "CLAUDE.md", "docs", "tests", "books/.gitkeep"):
        assert pattern in entries, pattern


@pytest.mark.parametrize("name", ["README.md", "CLAUDE.md", "docs", "tests"])
def test_no_dockerfile_copy_names_a_human_doc(name):
    text = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    for line in text.splitlines():
        if line.startswith("COPY "):
            assert name not in re.split(r"[\s/]+", line)[1:], line


RECORDER_SOURCES = ["proxy.py", "recorder_streams.py", "codex_transport.py"]
RECORDER_DIRECTORY = "/usr/local/lib/aurora"


def test_the_recorder_sources_ship_outside_the_agent_workspace():
    # The entrypoint copies /opt/agent into /work, so a source placed there would
    # become a file in the agent's own tree. Both land in one directory because
    # proxy.py imports recorder_streams from its own.
    text = (ROOT / "Dockerfile").read_text(encoding="utf-8").replace("\\\n", " ")
    recorder_copies = []
    for line in text.splitlines():
        if not line.startswith("COPY "):
            continue
        words = [word for word in line.split()[1:] if not word.startswith("--")]
        sources, destination = words[:-1], words[-1]
        if any(name in sources for name in RECORDER_SOURCES):
            recorder_copies.append((sources, destination))
        if destination.startswith("/opt/agent"):
            for name in RECORDER_SOURCES:
                assert name not in sources, name
    assert recorder_copies == [(RECORDER_SOURCES, RECORDER_DIRECTORY + "/")]


def _entrypoint(body):
    return body["entrypoint"]


def test_every_recorder_entrypoint_runs_from_the_recorder_directory():
    expected = ["python", f"{RECORDER_DIRECTORY}/proxy.py"]
    base = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    assert _entrypoint(compose_text.services(base)["recorder"]) == expected
    for count in range(2, build_compose.MAX_HOSTS + 1):
        services = compose_text.services(build_compose.build_text(count))
        recorders = [name for name in services if name.startswith("recorder_")]
        assert len(recorders) == count - 1, count
        for name in recorders:
            assert _entrypoint(services[name]) == expected, (count, name)
