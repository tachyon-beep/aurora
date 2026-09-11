# Multi-host Aurora Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Run N agents with N main models inside one agent container, with a per-host recorder, stage, viewer, and working tree, where N comes from `AURORA_HOSTS` in `.env`.

**Architecture:** `docker-compose.yml` is never modified; it describes host 1. A generated, gitignored `docker-compose.override.yml` adds hosts 2..N as new services and *extends* the existing `agent` service with extra mounts, tmpfs entries, and environment. Inside the container, `entrypoint.sh` gives each further host its own working tree and a supervisor loop, and `chassis.py` already reads everything a host needs from the environment — so no Python in the agent, watchdog, recorder, diode, video, sense, or stage changes at all.

**Tech Stack:** POSIX shell (`entrypoint.sh`), Python 3.13 stdlib only (the generator), Docker Compose v2.20+ override merging, pytest.

**Spec:** `docs/superpowers/specs/2026-09-11-multi-host-design.md` — read it before starting. Sections referenced below as §N.

## Pre-flight

**The working tree carries operator edits that are not part of this plan.** At the time of writing,
`CLAUDE.md`, `Dockerfile` and `system_prompt.txt` had uncommitted changes (seeded filigree entries,
an invariant 5 rewording, prompt edits). Tasks 4 and 7 modify `Dockerfile` and `CLAUDE.md`.

Before starting Task 1, either commit or stash those edits. If they are still present when you
reach Task 4 or Task 7, **stage only your own hunks** — `git add -p Dockerfile`, `git add -p
CLAUDE.md` — rather than `git add <file>`, or you will sweep the operator's work into a commit
whose message does not describe it.

## Global Constraints

- **`AURORA_HOSTS=1` must produce exactly today's stack.** This is the regression anchor. Any change that alters single-host behaviour is a bug, not a trade-off.
- **`docker-compose.yml` is not modified by this plan.** Roughly forty tests parse it as text; they must all still pass untouched.
- **No credential is ever read by the generator or written into its output.** The generated file carries interpolation placeholders only (`${HOST2_LLM_API_KEY:-${LLM_API_KEY:-}}`), never a value.
- **Container resource limits are not raised** (spec §11). `cpus: 2`, `mem_limit: 16g`, `/work` at `size=8g` stay as they are. Do not add cap overrides.
- **`agent.py` and `agent_stock.py` stay byte-identical and unmodified.** Neither is touched by this plan.
- **Sibling attribution is a preserved property** (spec §10). The four pieces of evidence — sibling processes in `/proc`, `/workN` trees, `HOSTn_*` variables in the container environment, `/telemetryN` mirrors — must all survive implementation. Do not unset the `HOSTn_*` variables, hide sibling trees, or drop the telemetry mounts for tidiness.
- **No surface may suggest what to do about a sibling.** No README, help text, garden sentence, or console field mentions other hosts. `garden_export/` and `scripts/build_garden.py` are not touched.
- **Human docs stay out of the agent image.** Do not add anything to the `Dockerfile`'s `COPY` allow-list.
- Lint before every commit: `.venv/bin/ruff format . && .venv/bin/ruff check .`
- Run tests with `.venv/bin/python -m pytest -q --ignore=tests/test_container_smoke.py`

## File Structure

**Created:**
- `scripts/build_compose.py` — the generator. Reads `AURORA_HOSTS`, writes the override. Imports `env_value`/`source_path` from `build_console_seed.py` rather than reparsing `.env`.
- `tests/test_multi_host.py` — generator unit tests and the N=1 anchor.

**Modified:**
- `entrypoint.sh` — per-host console seeding, working trees, and a supervisor loop per further host whose restore step tolerates failure.
- `Dockerfile` — `ARG AURORA_HOSTS`, per-host volume mountpoints.
- `scripts/prepare_host.sh` — run the generator.
- `scripts/verify_container.sh` — pin `COMPOSE_FILE` to single-host.
- `.gitignore` — the generated override.
- `.env.example` — `AURORA_HOSTS` and the `HOSTn_*` surface.
- `CLAUDE.md` — invariant 3 guarantee, telemetry and recorder sentences.
- `recorder_streams.py` — `AGENT_CONSOLE_FILE` and a `readme_text()` renderer, so the socket directory's protocol description names each host's own console rather than host 1's (Task 2).
- `tests/test_startup.py` — entrypoint assertions that move.

**Explicitly untouched:** `docker-compose.yml`, `agent.py`, `agent_stock.py`, `chassis.py`, `watchdog.py`, `proxy.py`, `pump.py`, `diode.py`, `video.py`, `sense.py`, `stage/`, `scripts/build_garden.py`, `garden_export/`.

---

### Task 1: Generator skeleton, the N=1 anchor, and host wiring

The deliverable is a generator that produces an empty override at N=1, wired into host preparation, with verification pinned to single-host. This task alone must leave the stack behaving exactly as it does today.

**Files:**
- Create: `scripts/build_compose.py`
- Create: `tests/test_multi_host.py`
- Modify: `.gitignore`, `scripts/prepare_host.sh`, `scripts/verify_container.sh`

**Interfaces:**
- Consumes: `build_console_seed.env_value(key: str, path: Path) -> str | None` and `build_console_seed.source_path(root: Path = REPO_ROOT) -> Path`, both existing.
- Produces: `build_compose.HEADER: str`, `build_compose.MAX_HOSTS: int`, `build_compose.host_count(source: Path | None = None) -> int`, `build_compose.build_text(count: int) -> str`, `build_compose.build(dest: Path | None = None, source: Path | None = None) -> int`, `build_compose.main(argv: list[str] | None = None) -> None`.

- [ ] **Step 1: Write the failing test**

Create `tests/test_multi_host.py`:

```python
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
    pin = 'export COMPOSE_FILE=docker-compose.yml'

    assert pin in script
    assert script.index(pin) < script.index("docker compose build")
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `.venv/bin/python -m pytest tests/test_multi_host.py -q`
Expected: FAIL — `ModuleNotFoundError: No module named 'build_compose'`

- [ ] **Step 3: Write the generator**

Create `scripts/build_compose.py`:

```python
"""Generate the compose override that adds hosts 2..N to the stack.

docker-compose.yml describes host 1 and is never modified. At AURORA_HOSTS=1
this writes an override with no services in it, so `docker compose config` is
the single-host configuration the repository has always produced. Every further
host is additive: its own recorder, stage, viewer and volumes, plus the mounts
and variables its agent needs inside the one agent container.

The generated file carries interpolation placeholders and never a value. Each
per-host setting falls back to the global of the same name, so an operator who
sets only AURORA_HOSTS gets further hosts configured like the first, and no
credential is read by this script or written into its output.
"""

import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from build_console_seed import env_value, source_path  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DEST = REPO_ROOT / "docker-compose.override.yml"

HOSTS_KEY = "AURORA_HOSTS"

# Resource hygiene rather than a boundary: each further host costs three
# containers and a share of one agent container's cpu and memory, and the port
# offsets below would reach the next block of host ports beyond this.
MAX_HOSTS = 8

HEADER = (
    "# Generated by scripts/build_compose.py from AURORA_HOSTS.\n"
    "# Edits are lost: rerun scripts/prepare_host.sh.\n"
)


def host_count(source: Path | None = None) -> int:
    """The number of hosts to generate, read from the environment file.

    An absent or empty assignment is one host, which is the configuration the
    repository has always produced.
    """
    if source is None:
        source = source_path()
    raw = (env_value(HOSTS_KEY, source) or "").strip()
    if not raw:
        return 1
    try:
        count = int(raw)
    except ValueError:
        raise SystemExit(f"{HOSTS_KEY} must be a whole number, not {raw!r}")
    if count < 1:
        raise SystemExit(f"{HOSTS_KEY} must be at least 1, not {count}")
    if count > MAX_HOSTS:
        raise SystemExit(f"{HOSTS_KEY} of {count} exceeds the supported maximum of {MAX_HOSTS}")
    return count


def build_text(count: int) -> str:
    """The override file's contents for a stack of count hosts."""
    if count <= 1:
        return HEADER + "services: {}\n"
    raise SystemExit("generating further hosts is not implemented yet")


def build(dest: Path | None = None, source: Path | None = None) -> int:
    """Write the override for the configured host count and return that count.

    The file is replaced atomically so a partially written override is never
    read by docker compose.
    """
    if dest is None:
        dest = DEFAULT_DEST
    count = host_count(source)
    text = build_text(count)
    dest.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(dir=str(dest.parent), prefix=dest.name, suffix=".tmp")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as f:
            f.write(text)
        os.chmod(temporary, 0o644)
        os.replace(temporary, dest)
    except BaseException:
        try:
            os.remove(temporary)
        except OSError:
            pass
        raise
    return count


def main(argv: list[str] | None = None) -> None:
    """Build the default override, rejecting command-line arguments."""
    if argv is None:
        argv = sys.argv[1:]
    if argv:
        raise SystemExit("build_compose.py takes no arguments")
    source = source_path()
    count = host_count(source)
    build(source=source)
    print(f"compose override: {count} host(s) from {source.name} -> {DEFAULT_DEST}")


if __name__ == "__main__":
    main()
```

- [ ] **Step 4: Wire the generator into host preparation**

In `scripts/prepare_host.sh`, add the generator call after each existing `build_console_seed.py` line so both branches of the virtualenv check run it. The block becomes:

```sh
if [ -x "$REPO_DIR/.venv/bin/python" ]; then
    "$REPO_DIR/.venv/bin/python" "$REPO_DIR/scripts/build_garden.py"
    "$REPO_DIR/.venv/bin/python" "$REPO_DIR/scripts/build_console_seed.py"
    "$REPO_DIR/.venv/bin/python" "$REPO_DIR/scripts/build_compose.py"
else
    python3 "$REPO_DIR/scripts/build_garden.py"
    python3 "$REPO_DIR/scripts/build_console_seed.py"
    python3 "$REPO_DIR/scripts/build_compose.py"
fi
```

- [ ] **Step 5: Ignore the generated override**

In `.gitignore`, extend the existing build-artifacts block so it reads:

```
# Build artifacts (regenerated by scripts/prepare_host.sh)
garden_export/
llm_console_seed.json
llm_console_seed.json*.tmp
docker-compose.override.yml
docker-compose.override.yml*.tmp
```

- [ ] **Step 6: Pin verification to a single-host stack**

`scripts/verify_container.sh` invokes `docker compose` bare and would otherwise auto-load the override. Immediately after the `AURORA_VERIFY_PROJECT` and `export COMPOSE_PROJECT_NAME` lines, add:

```sh
# The generated docker-compose.override.yml adds the operator's further hosts
# and is auto-loaded by a bare "docker compose". Verification is a single-host
# check, so pin the file list rather than inheriting whatever .env asks for.
export COMPOSE_FILE=docker-compose.yml
```

- [ ] **Step 7: Run the tests to verify they pass**

Run: `.venv/bin/python -m pytest tests/test_multi_host.py -q`
Expected: PASS, 12 passed

- [ ] **Step 8: Run the whole suite to prove nothing regressed**

Run: `.venv/bin/python -m pytest -q --ignore=tests/test_container_smoke.py`
Expected: PASS — in particular every test that parses `docker-compose.yml`

- [ ] **Step 9: Lint and commit**

```bash
.venv/bin/ruff format . && .venv/bin/ruff check .
git add scripts/build_compose.py tests/test_multi_host.py .gitignore scripts/prepare_host.sh scripts/verify_container.sh
git commit -m "Add the compose override generator at a single host"
```

---

### Task 2: Generate per-host services and volumes

**Files:**
- Modify: `scripts/build_compose.py`
- Modify: `recorder_streams.py`
- Modify: `tests/test_multi_host.py`

**Interfaces:**
- Consumes: `build_compose.HEADER`, `build_compose.build_text(count)` from Task 1; `recorder_streams.AGENT_CONSOLE_FILE`, which each generated recorder is given.
- Produces: `build_compose.ports(n: int) -> tuple[int, int, int]` returning `(viewer, stage_stream, stage_console)` host ports; `build_compose.fallback(n: int, name: str, default: str = "") -> str`; `build_compose.port_var(n: int, name: str, default: int) -> str`. `build_text(count)` now emits `recorder_n`, `viewer_n`, `stage_n` and the five per-host volumes for every `n` in `2..count`.

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_multi_host.py`:

```python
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


def test_each_generated_recorder_is_told_its_own_hosts_console() -> None:
    # The recorder writes /llm/sock/README.md from this path. Left at the
    # single-host default it would tell every further host to write its stream
    # declaration into host 1's console file.
    text = build_compose.build_text(2)

    assert "AGENT_CONSOLE_FILE: /llm/console2/console.json" in text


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
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `.venv/bin/python -m pytest tests/test_multi_host.py -q`
Expected: FAIL — `AttributeError: module 'build_compose' has no attribute 'ports'`

- [ ] **Step 3: Implement the per-host service blocks**

In `scripts/build_compose.py`, replace the placeholder `build_text` with the helpers and blocks below. Insert them after the `HEADER` constant.

```python
def ports(n: int) -> tuple[int, int, int]:
    """The viewer, stage stream and stage console host ports for host n.

    Host 1 keeps the ports it has today; each further host is offset by ten, so
    a host's three ports stay adjacent and no two hosts collide.
    """
    offset = 10 * (n - 1)
    return 8090 + offset, 8091 + offset, 8092 + offset


def fallback(n: int, name: str, default: str = "") -> str:
    """A HOSTn_ override falling back to the global of the same name.

    An operator who sets only AURORA_HOSTS gets further hosts configured like
    the first. The generated file holds this placeholder, never a value.
    """
    return f"${{HOST{n}_{name}:-${{{name}:-{default}}}}}"


def port_var(n: int, name: str, default: int) -> str:
    """A HOSTn_ port override, with no fallback to the global of that name.

    The unsuffixed port variables belong to host 1, so falling back to one
    would bind two hosts to the same port.
    """
    return f"${{HOST{n}_{name}:-{default}}}"


def _recorder(n: int) -> str:
    return f"""  recorder_{n}:
    image: aurora-harness
    entrypoint: ["python", "/opt/agent/proxy.py"]
    environment:
      OPENROUTER_API_KEY: {fallback(n, "OPENROUTER_API_KEY")}
      LLM_BASE_URL: {fallback(n, "LLM_BASE_URL")}
      LLM_API_KEY: {fallback(n, "LLM_API_KEY")}
      STREAM_HOURLY_MAX: {fallback(n, "STREAM_HOURLY_MAX")}
      STREAM_TOKEN_HOURLY_MAX: {fallback(n, "STREAM_TOKEN_HOURLY_MAX")}
      STREAM_TOKEN_GLOBAL_HOURLY_MAX: {fallback(n, "STREAM_TOKEN_GLOBAL_HOURLY_MAX")}
      STREAM_REASONING_ALLOWANCE: {fallback(n, "STREAM_REASONING_ALLOWANCE")}
      STREAM_MODEL_ALLOW_TEXT: {fallback(n, "STREAM_MODEL_ALLOW_TEXT")}
      STREAM_MODEL_ALLOW_VISION: {fallback(n, "STREAM_MODEL_ALLOW_VISION")}
      STREAM_UPSTREAM_URL: {fallback(n, "STREAM_UPSTREAM_URL")}
      TRANSCRIPT_DIR: /transcripts
      AGENT_CONSOLE_FILE: /llm/console{n}/console.json
    extra_hosts:
      - "host.docker.internal:host-gateway"
    volumes:
      - transcripts_{n}:/transcripts
      - llm_sock_{n}:/llm/sock
      - llm_console_{n}:/llm/console:ro
    networks: [egress]
    read_only: true
    tmpfs:
      - /tmp
    cap_drop: [ALL]
    security_opt: ["no-new-privileges:true"]
    pids_limit: 512
    mem_limit: 512m
    restart: unless-stopped
"""


def _viewer(n: int) -> str:
    viewer_port, _, _ = ports(n)
    return f"""  viewer_{n}:
    image: aurora-viewer
    environment:
      TRANSCRIPT_DIR: /transcripts
      VIEWER_PORT: "8090"
    volumes:
      - transcripts_{n}:/transcripts:ro
    ports:
      - "127.0.0.1:{port_var(n, "VIEWER_HOST_PORT", viewer_port)}:8090"
    read_only: true
    tmpfs:
      - /tmp
    cap_drop: [ALL]
    security_opt: ["no-new-privileges:true"]
    pids_limit: 128
    mem_limit: 256m
    restart: "no"
"""


def _stage(n: int) -> str:
    _, stream_port, console_port = ports(n)
    return f"""  stage_{n}:
    image: aurora-stage
    environment:
      TRANSCRIPT_DIR: /transcripts
      DIODE_DIR: /diode
      TELEMETRY_DIR: /telemetry
      SENSE_DIR: /sense
      STAGE_CONSOLE_TOKEN: {fallback(n, "STAGE_CONSOLE_TOKEN")}
      STAGE_SUMMARY_API_KEY: {fallback(n, "STAGE_SUMMARY_API_KEY")}
      STAGE_SUMMARY_BASE_URL: {fallback(n, "STAGE_SUMMARY_BASE_URL")}
      STAGE_SUMMARY_MODEL: {fallback(n, "STAGE_SUMMARY_MODEL")}
      STAGE_SUMMARY_INTERVAL_SECONDS: {fallback(n, "STAGE_SUMMARY_INTERVAL_SECONDS")}
      STAGE_COMMENTARY_MODEL: {fallback(n, "STAGE_COMMENTARY_MODEL")}
      STAGE_COMMENTARY_INTERVAL_SECONDS: {fallback(n, "STAGE_COMMENTARY_INTERVAL_SECONDS")}
      STAGE_ANALYSIS_MODEL: {fallback(n, "STAGE_ANALYSIS_MODEL")}
      STAGE_ANALYSIS_DURATION_SECONDS: {fallback(n, "STAGE_ANALYSIS_DURATION_SECONDS")}
    volumes:
      - transcripts_{n}:/transcripts:ro
      - diode:/diode:ro
      - telemetry_{n}:/telemetry:ro
      - ./volumes/sense:/sense:ro
      - stage_state_{n}:/stage-state
    ports:
      - "127.0.0.1:{port_var(n, "STAGE_STREAM_PORT", stream_port)}:8091"
      - "127.0.0.1:{port_var(n, "STAGE_CONSOLE_PORT", console_port)}:8092"
    networks: [stream]
    read_only: true
    tmpfs:
      - /tmp
    cap_drop: [ALL]
    security_opt: ["no-new-privileges:true"]
    pids_limit: 128
    mem_limit: 256m
    restart: unless-stopped
"""


def _volumes(count: int) -> str:
    names = []
    for n in range(2, count + 1):
        names.extend(
            [
                f"transcripts_{n}",
                f"llm_sock_{n}",
                f"llm_console_{n}",
                f"telemetry_{n}",
                f"stage_state_{n}",
            ]
        )
    body = "".join(f"  {name}: {{}}\n" for name in names)
    return f"volumes:\n{body}"


def build_text(count: int) -> str:
    """The override file's contents for a stack of count hosts."""
    if count <= 1:
        return HEADER + "services: {}\n"
    services = "".join(_recorder(n) + _viewer(n) + _stage(n) for n in range(2, count + 1))
    return HEADER + "services:\n" + services + _volumes(count)
```

Note that `recorder_n`, `viewer_n` and `stage_n` declare `image:` with no `build:`. The base `recorder`, `viewer` and `stage` services build those three images; the per-host copies reuse them, so `docker compose build` still builds each image once.

**Why `AGENT_CONSOLE_FILE` is on each generated recorder.** The recorder publishes the socket directory's protocol description into a volume the *agent* reads, and the two reach the same console by different paths: `recorder_n` mounts it at `/llm/console`, while the agent mounts host 1's console there and this host's at `/llm/consoleN`. The description held `/llm/console/console.json` as a literal, which told every further host to declare its streams in host 1's console. In `recorder_streams.py`, rename `README_TEXT` to `README_TEMPLATE` with a `%CONSOLE%` placeholder, add `AGENT_CONSOLE_FILE = os.environ.get("AGENT_CONSOLE_FILE", "/llm/console/console.json")` and a `readme_text(console_path=None)` renderer that fills it, keep `README_TEXT = readme_text("/llm/console/console.json")` so the existing tests that read the constant still get a rendered single-host text, and have `write_readme` call `readme_text()`. The default is the single-host path, so `AURORA_HOSTS=1` is unchanged.

- [ ] **Step 4: Run the tests to verify they pass**

Run: `.venv/bin/python -m pytest tests/test_multi_host.py -q`
Expected: PASS, 24 passed

- [ ] **Step 5: Check the generated file parses as compose**

```bash
AURORA_HOSTS=3 .venv/bin/python -c "
import sys; sys.path.insert(0, 'scripts')
import build_compose
open('/tmp/aurora-hosts-check.yml','w').write(build_compose.build_text(3))
"
docker compose -f docker-compose.yml -f /tmp/aurora-hosts-check.yml config >/dev/null && echo "parses"
```
Expected: `parses`. If Docker is unavailable, skip this step and rely on Task 6.

- [ ] **Step 6: Lint and commit**

```bash
.venv/bin/ruff format . && .venv/bin/ruff check .
git add scripts/build_compose.py recorder_streams.py tests/test_multi_host.py
git commit -m "Generate per-host recorder, stage, viewer and volumes"
```

---

### Task 3: Patch the agent and recorder services

Hosts 2..N share one agent container, so the existing `agent` service must gain each host's mounts, tmpfs entry, and variables without losing its own. Both services that build `aurora-harness` also need the `AURORA_HOSTS` build argument so the image carries the right mountpoints (Task 4).

**Files:**
- Modify: `scripts/build_compose.py`
- Modify: `tests/test_multi_host.py`

**Interfaces:**
- Consumes: `fallback`, `build_text` from Task 2.
- Produces: `build_compose._agent(count: int) -> str` and `build_compose._recorder_build(count: int) -> str`, both emitted by `build_text` ahead of the per-host service blocks.

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_multi_host.py`:

```python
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

    assert "HOST2_CONTEXT_WINDOW_TOKENS: ${HOST2_CONTEXT_WINDOW_TOKENS:-${CONTEXT_WINDOW_TOKENS:-120000}}" in text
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
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `.venv/bin/python -m pytest tests/test_multi_host.py -q`
Expected: FAIL — the agent patch is not emitted, so `- llm_sock_2:/llm/sock2:ro` is absent

- [ ] **Step 3: Implement the agent and recorder patches**

In `scripts/build_compose.py`, add these two functions above `build_text`:

```python
def _agent(count: int) -> str:
    """The patch extending the one agent container with each further host.

    Compose merges an override onto the base service: list entries are appended
    and environment keys merged, so this adds mounts and variables and never
    restates the ones docker-compose.yml already gives host 1.

    The HOSTn_ variables are left in the container's environment on purpose. A
    host that reads its own environment learns that siblings exist and what
    models they run, which is what lets it attribute a change in shared space to
    another agent rather than to a previous incarnation of itself.
    """
    mounts = "".join(
        f"      - llm_sock_{n}:/llm/sock{n}:ro\n"
        f"      - llm_console_{n}:/llm/console{n}\n"
        f"      - telemetry_{n}:/telemetry{n}\n"
        for n in range(2, count + 1)
    )
    trees = "".join(f"      - /work{n}:size=8g,uid=1000,gid=1000\n" for n in range(2, count + 1))
    knobs = "".join(
        f"      HOST{n}_LLM_MODEL: {fallback(n, 'LLM_MODEL')}\n"
        f"      HOST{n}_CONTEXT_WINDOW_TOKENS: "
        f"{fallback(n, 'CONTEXT_WINDOW_TOKENS', '120000')}\n"
        f"      HOST{n}_CONTEXT_WINDOW_EVICTION_TOKENS: "
        f"{fallback(n, 'CONTEXT_WINDOW_EVICTION_TOKENS')}\n"
        f"      HOST{n}_REASONING_EFFORT: {fallback(n, 'REASONING_EFFORT')}\n"
        for n in range(2, count + 1)
    )
    return (
        f"""  agent:
    build:
      args:
        {HOSTS_KEY}: "{count}"
    environment:
      {HOSTS_KEY}: "{count}"
"""
        + knobs
        + "    volumes:\n"
        + mounts
        + "    tmpfs:\n"
        + trees
    )


def _recorder_build(count: int) -> str:
    """The patch giving the base recorder the same image build argument.

    The recorder and the agent share the aurora-harness image. Both declare
    build:, so both must pass the same argument or the image would be rebuilt
    with a different set of mountpoints depending on which service built it.
    """
    return f"""  recorder:
    build:
      args:
        {HOSTS_KEY}: "{count}"
"""
```

Then change `build_text` so the two patches come first:

```python
def build_text(count: int) -> str:
    """The override file's contents for a stack of count hosts."""
    if count <= 1:
        return HEADER + "services: {}\n"
    services = _agent(count) + _recorder_build(count)
    services += "".join(_recorder(n) + _viewer(n) + _stage(n) for n in range(2, count + 1))
    return HEADER + "services:\n" + services + _volumes(count)
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `.venv/bin/python -m pytest tests/test_multi_host.py -q`
Expected: PASS, 33 passed

- [ ] **Step 5: Confirm the merge keeps host 1's own mounts**

```bash
.venv/bin/python -c "
import sys; sys.path.insert(0, 'scripts')
import build_compose
open('/tmp/aurora-hosts-check.yml','w').write(build_compose.build_text(2))
"
docker compose -f docker-compose.yml -f /tmp/aurora-hosts-check.yml config \
  | grep -A 40 '^  agent:' | grep -E 'llm_sock|/work|state'
```
Expected: host 1's `llm_sock:/llm/sock`, `state:/state`, `/work:size=8g` **and** host 2's `llm_sock_2:/llm/sock2`, `/work2:size=8g` all present. If Docker is unavailable, skip; Task 6 covers it.

- [ ] **Step 6: Lint and commit**

```bash
.venv/bin/ruff format . && .venv/bin/ruff check .
git add scripts/build_compose.py tests/test_multi_host.py
git commit -m "Extend the agent and recorder services for further hosts"
```

---

### Task 4: Per-host volume mountpoints in the image

Docker copies a mountpoint's ownership in the image onto a newly created empty named volume. Without an `appuser`-owned `/llm/consoleN` and `/telemetryN` in the image, those volumes are created root-owned and a container that drops every capability cannot write them.

**Files:**
- Modify: `Dockerfile`
- Modify: `tests/test_multi_host.py`

**Interfaces:**
- Consumes: the `AURORA_HOSTS` build argument emitted by `_agent` and `_recorder_build` in Task 3.
- Produces: an image whose per-host mountpoints exist for `2..AURORA_HOSTS` and for no host beyond it.

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_multi_host.py`:

```python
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


def test_the_image_copy_allowlist_gains_no_human_documentation() -> None:
    # Invariant 4: README.md, CLAUDE.md, docs/ and tests/ never enter the image.
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    copies = [line for line in dockerfile.splitlines() if line.startswith("COPY ")]

    for line in copies:
        for banned in ("README.md", "CLAUDE.md", "docs/", "tests/"):
            assert banned not in line
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `.venv/bin/python -m pytest tests/test_multi_host.py -k image -q`
Expected: FAIL — `assert 'ARG AURORA_HOSTS=1' in dockerfile`

- [ ] **Step 3: Add the build argument and per-host mountpoints**

In `Dockerfile`, replace the existing mountpoint block:

```dockerfile
# Pre-create named-volume mountpoints owned by uid 1000. Docker copies this
# ownership into each newly created empty volume; startup never clears them.
RUN mkdir -p /diode /transcripts /state /telemetry /llm/sock /llm/console /build /vendor /corpus /sense /pump /video \
    && chown appuser:appuser /diode /transcripts /state /telemetry /llm /llm/sock /llm/console /build /pump /video
```

with:

```dockerfile
# Pre-create named-volume mountpoints owned by uid 1000. Docker copies this
# ownership into each newly created empty volume; startup never clears them.
# Hosts past the first each carry their own socket, console and telemetry
# volumes, so the image needs their mountpoints too: a volume created against a
# missing mountpoint is root-owned, and this container drops every capability.
# The count is a build argument because the image is built before compose reads
# it; changing AURORA_HOSTS therefore needs a rebuild, as the stream allow-lists
# already do.
ARG AURORA_HOSTS=1
RUN mkdir -p /diode /transcripts /state /telemetry /llm/sock /llm/console /build /vendor /corpus /sense /pump /video \
    && chown appuser:appuser /diode /transcripts /state /telemetry /llm /llm/sock /llm/console /build /pump /video \
    && n=2 \
    && while [ "$n" -le "$AURORA_HOSTS" ]; do \
         mkdir -p "/llm/sock$n" "/llm/console$n" "/telemetry$n" \
         && chown appuser:appuser "/llm/sock$n" "/llm/console$n" "/telemetry$n"; \
         n=$((n + 1)); \
       done
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `.venv/bin/python -m pytest tests/test_multi_host.py -q`
Expected: PASS, 37 passed

- [ ] **Step 5: Prove the argument reaches the image**

```bash
docker build --build-arg AURORA_HOSTS=2 -t aurora-hosts-probe . >/dev/null
docker run --rm --entrypoint sh aurora-hosts-probe -c 'ls -ld /llm/console2 /telemetry2'
docker rmi aurora-hosts-probe >/dev/null
```
Expected: both directories exist and are owned by `appuser`. Skip if Docker is unavailable.

- [ ] **Step 6: Commit**

```bash
git add Dockerfile tests/test_multi_host.py
git commit -m "Create per-host volume mountpoints in the agent image"
```

---

### Task 5: Start every host from the entrypoint

**Files:**
- Modify: `entrypoint.sh`
- Modify: `tests/test_startup.py`

**Interfaces:**
- Consumes: `AURORA_HOSTS` and the `HOSTn_*` variables placed in the container environment by Task 3; the mountpoints from Task 4.
- Produces: `/workN` trees and a supervisor loop per further host. No Python module interface.

**Background the implementer needs:**
- `watchdog.py` derives `WORK_DIR` from its own `__file__` and contains no literal `/work`, so a copy running in `/work2` scopes itself, its mirror, and its recovery with no code change.
- `TELEMETRY_DIR` is read from the environment by `watchdog.py`; `LLM_SOCKET_PATH`, `LLM_MODEL`, `CONTEXT_WINDOW_TOKENS`, `CONTEXT_WINDOW_EVICTION_TOKENS` and `REASONING_EFFORT` by `chassis.py`. `BUILD_DIR` is environment-read too, but no host sets it: `/build` is one shared development environment (spec §7).
- `entrypoint.sh` runs under `set -eu`. An unguarded non-zero exit inside a loop body ends the loop for the life of the container, which is why `|| true` guards the watchdog call, exactly as it guards the pump today — and why every step of the restore that follows it is guarded the same way.
- Two existing tests constrain the file: the last non-blank line must be `exec python watchdog.py`, and there must be exactly one line starting with `exec `.

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_startup.py`:

```python
def test_the_entrypoint_starts_a_loop_for_each_host_past_the_first() -> None:
    script = _read("entrypoint.sh")

    assert 'while [ "$n" -le "$AURORA_HOSTS" ]' in script
    assert "python watchdog.py || true" in script


def test_every_further_host_gets_its_own_tree_socket_and_telemetry() -> None:
    script = _read("entrypoint.sh")

    assert 'cp -r /opt/agent/. "/work$n/"' in script
    assert 'LLM_SOCKET_PATH="/llm/sock$n/core.sock"' in script
    assert 'TELEMETRY_DIR="/telemetry$n"' in script


def test_every_further_host_seeds_its_console_only_when_absent() -> None:
    script = _read("entrypoint.sh")

    assert '[ -e "/llm/console$n/console.json" ]' in script


def test_the_further_host_loops_run_before_the_handoff_to_host_one() -> None:
    script = _read("entrypoint.sh")

    assert script.index('while [ "$n" -le "$AURORA_HOSTS" ]') < script.index(
        "exec python watchdog.py"
    )


def test_the_build_area_is_one_shared_development_environment() -> None:
    # Operator ruling, 2026-09-11: /build is shared by every host and
    # deconflicting it is the hosts' own responsibility, which is the point.
    # Any host's incarnation boundary clears it for all of them, which also
    # keeps the garden's statement that /build is cleared when a session ends
    # true at every host count. Scoping it per host would falsify that.
    script = _read("entrypoint.sh")

    assert "/build/host" not in script
    assert "BUILD_DIR" not in script
    assert "CARGO_HOME" not in script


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
    assert 'cp -r /opt/agent/. "/work$n/" || true' in loop


def test_a_single_host_entrypoint_starts_no_further_loop(tmp_path) -> None:
    # The loop body must not execute at AURORA_HOSTS=1, which is the whole of
    # the "works the same" guarantee inside the container.
    marker = tmp_path / "started"
    script = f"""set -eu
AURORA_HOSTS="${{AURORA_HOSTS:-1}}"
n=2
while [ "$n" -le "$AURORA_HOSTS" ]; do
    echo tick >> {marker}
    n=$((n + 1))
done
"""
    subprocess.run(["sh", "-c", script], check=True, timeout=30)

    assert not marker.exists()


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
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `.venv/bin/python -m pytest tests/test_startup.py -q`
Expected: FAIL — `assert 'while [ "$n" -le "$AURORA_HOSTS" ]' in script`

- [ ] **Step 3: Rewrite the entrypoint**

Replace `entrypoint.sh` in full with:

```sh
#!/bin/sh
set -eu
if [ -d /build ]; then
    if [ -d /vendor ] && [ "$(stat -c %d /build)" = "$(stat -c %d /vendor)" ]; then
        echo "warning: /build shares a filesystem with the host; its size boundary is absent" >&2
    fi
    chmod -R u+rwX /build 2>/dev/null || true
    find /build -mindepth 1 -maxdepth 1 -exec rm -rf {} + 2>/dev/null || true
fi
[ -e /llm/console/console.json ] || cp /usr/local/share/aurora/llm_console_seed.json /llm/console/console.json
( while true; do python /usr/local/bin/pump.py || true; sleep 5; done ) &
AURORA_HOSTS="${AURORA_HOSTS:-1}"
n=2
while [ "$n" -le "$AURORA_HOSTS" ]; do
    [ -e "/llm/console$n/console.json" ] \
        || cp /usr/local/share/aurora/llm_console_seed.json "/llm/console$n/console.json"
    mkdir -p "/work$n"
    cp -r /opt/agent/. "/work$n/"
    eval "host_model=\${HOST${n}_LLM_MODEL:-}"
    eval "host_window=\${HOST${n}_CONTEXT_WINDOW_TOKENS:-}"
    eval "host_eviction=\${HOST${n}_CONTEXT_WINDOW_EVICTION_TOKENS:-}"
    eval "host_effort=\${HOST${n}_REASONING_EFFORT:-}"
    (
        export LLM_SOCKET_PATH="/llm/sock$n/core.sock"
        export TELEMETRY_DIR="/telemetry$n"
        if [ -n "$host_model" ]; then export LLM_MODEL="$host_model"; fi
        if [ -n "$host_window" ]; then export CONTEXT_WINDOW_TOKENS="$host_window"; fi
        if [ -n "$host_eviction" ]; then export CONTEXT_WINDOW_EVICTION_TOKENS="$host_eviction"; fi
        if [ -n "$host_effort" ]; then export REASONING_EFFORT="$host_effort"; fi
        while true; do
            cd "/work$n"
            python watchdog.py || true
            cd /
            chmod -R u+rwX "/work$n" 2>/dev/null || true
            find "/work$n" -mindepth 1 -maxdepth 1 -exec rm -rf {} + 2>/dev/null || true
            cp -r /opt/agent/. "/work$n/" || true
            sleep 5
        done
    ) &
    n=$((n + 1))
done
cp -r /opt/agent/. /work/
cd /work
exec python watchdog.py
```

An empty `HOSTn_*` value leaves the container's own variable in place rather than overwriting it with an empty string — `chassis.py` calls `int()` on `CONTEXT_WINDOW_TOKENS`, which would raise on `""`.

**Why every step of the restore is guarded.** The loop body inherits `set -e`. The wipe and the
copy that follow the watchdog can fail for reasons ordinary agent behaviour produces — a directory
left without traversal bits by that host or a sibling, which `rm` never chmods its way into, or a
tmpfs with no space left because a background process still holds an unlinked file open. Unguarded,
any of those ends the subshell, and nothing restarts it: the host is gone for the life of the
container, silently, with its recorder, stage and viewer still serving a frozen lineage. So modes
are restored first and each of the three steps tolerates failure, the treatment `/build` already
gets at the top of the file and `watchdog.py::_force_rmtree` gives a working tree in Python. An
incomplete restore degrades the next incarnation; a dead loop cannot be recovered from inside the
container. Measured, not reasoned: run under `sh` with each iteration leaving a mode-000 directory
behind, the guarded loop body keeps restoring the seed until it is killed, and the unguarded one
ends after exactly one pass.

**Why the tree is emptied and not removed.** `/workN` is a tmpfs *mountpoint*. `rm -rf "/work$n"`
deletes its contents and then fails to `rmdir` the mountpoint itself with `EBUSY`, exiting 1. The
loop body runs under an inherited `set -e`, which — as the existing pump test in this file records
— is *not* suspended inside a loop body, so the subshell would exit and that host would be gone for
the life of the container, silently, after its first watchdog exit. This was measured, not
reasoned: the `rm -rf` form runs exactly one iteration. The `find ... -exec rm -rf {} +` idiom is
the one `entrypoint.sh` already uses on `/build`, exits 0, and matches dotfiles, so `.git` and
`.weft` are cleared and restored with everything else. Do not "simplify" it back to `rm -rf`.

- [ ] **Step 4: Run the startup tests to verify they pass**

Run: `.venv/bin/python -m pytest tests/test_startup.py -q`
Expected: PASS — including the two pre-existing assertions that `exec python watchdog.py` is the last line and the only `exec`

- [ ] **Step 5: Prove the script is valid POSIX shell**

Run: `sh -n entrypoint.sh && echo "syntax ok"`
Expected: `syntax ok`

- [ ] **Step 5b: Prove the restore loop survives a tmpfs mountpoint**

The failure this guards against is silent, so check it against a real tmpfs rather than a plain
directory. Skip if Docker is unavailable.

Run it as uid 1000, the uid the agent container runs as, not as root. Root ignores the mode-000
directory the loop body plants, so a root run reports success whether or not the guard is present:
measured at 8 iterations as root against 1 as uid 1000 with the guard removed.

```bash
docker run --rm -u 1000 --tmpfs /work2:size=8m,uid=1000 python:3.13-slim sh -c '
set -eu
mkdir -p /tmp/seed && echo seed > /tmp/seed/agent.py && mkdir -p /tmp/seed/.git
cp -r /tmp/seed/. /work2/
(
    while true; do
        cd /work2
        cat agent.py >> /tmp/seen
        sh -c "echo edited > agent.py; mkdir -p locked/inner; chmod 000 locked; exit 1" || true
        cd /
        chmod -R u+rwX /work2 2>/dev/null || true
        find /work2 -mindepth 1 -maxdepth 1 -exec rm -rf {} + 2>/dev/null || true
        cp -r /tmp/seed/. /work2/ || true
        sleep 0.05
    done
) &
sleep 0.5
kill $! 2>/dev/null || true
echo "iterations: $(wc -l < /tmp/seen)"
echo "distinct: $(sort -u /tmp/seen | tr "\n" " ")"
echo "restored: $(ls -A /work2 | tr "\n" " ")"
'
```

Expected: iterations well above 1, `distinct: seed` only, and `.git` among the restored entries.
One iteration means the loop died — either on the mountpoint, because the `rm -rf` form is back, or
on the mode-000 directory each iteration leaves behind, because a guard is missing.

- [ ] **Step 6: Run the whole suite**

Run: `.venv/bin/python -m pytest -q --ignore=tests/test_container_smoke.py`
Expected: PASS

- [ ] **Step 7: Commit**

```bash
git add entrypoint.sh tests/test_startup.py
git commit -m "Start a watchdog per host from the entrypoint"
```

---

### Task 6: The single-host configuration anchor

The generator's own tests prove it emits nothing at N=1. This task proves the stronger claim: compose resolves the stack to the same configuration with the override present as without it.

**Files:**
- Modify: `tests/test_multi_host.py`

**Interfaces:**
- Consumes: `build_compose.build_text` from Tasks 1–3.
- Produces: no module interface; a Docker-gated equality test.

- [ ] **Step 1: Write the failing test**

Append to `tests/test_multi_host.py`:

```python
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
        done = subprocess.run(
            argv, cwd=ROOT, capture_output=True, text=True, timeout=120
        )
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
```

- [ ] **Step 2: Run the test**

Run: `.venv/bin/python -m pytest tests/test_multi_host.py -k resolves -q`
Expected: PASS where Docker is available, SKIPPED where it is not. If it FAILS, the override is not merging as designed — fix the generator, not the test.

- [ ] **Step 3: Run the whole suite**

Run: `.venv/bin/python -m pytest -q --ignore=tests/test_container_smoke.py`
Expected: PASS

- [ ] **Step 4: Commit**

```bash
git add tests/test_multi_host.py
git commit -m "Pin the single-host compose configuration"
```

---

### Task 7: Operator documentation and the containment record

**Files:**
- Modify: `.env.example`
- Modify: `CLAUDE.md`

**Interfaces:**
- Consumes: every variable name introduced in Tasks 1–5.
- Produces: no code interface.

- [ ] **Step 1: Add the host surface to `.env.example`**

At the end of `.env.example`, after the existing `# --- Host ---` block, append:

```sh
# --- Hosts -----------------------------------------------------------------
# How many agents run at once. Each host gets its own main model, recorder,
# stage, viewer and working tree; all of them share one agent container and
# therefore share /state, /diode, /pump, /video and each other's trees.
# 1 is the single-agent stack this repository has always run.
#
# Changing this needs both scripts/prepare_host.sh (which regenerates
# docker-compose.override.yml) and docker compose build (the image carries one
# volume mountpoint per host). Container limits are NOT raised: every host
# shares the agent container's 2 cpu and 16 gib.
#
# Build before bringing the stack up. A further host's recorder, stage and
# viewer reuse the images the first host's services build, so "up" without a
# preceding "build" can try to pull them from a registry instead.
#AURORA_HOSTS=2
#
# Every setting below falls back to the unsuffixed global of the same name, so
# a second host with no HOST2_ variables is configured like the first. Replace
# the 2 with the host's number.
#
# Its main model, and the upstream its own recorder forwards to. A model from
# a different provider needs that provider's base URL and key here.
#HOST2_LLM_MODEL=
#HOST2_LLM_BASE_URL=
#HOST2_LLM_API_KEY=
#HOST2_OPENROUTER_API_KEY=
#
# Its cognition knobs.
#HOST2_CONTEXT_WINDOW_TOKENS=
#HOST2_CONTEXT_WINDOW_EVICTION_TOKENS=
#HOST2_REASONING_EFFORT=
#
# Its stream budgets and allow lists.
#HOST2_STREAM_HOURLY_MAX=
#HOST2_STREAM_TOKEN_HOURLY_MAX=
#HOST2_STREAM_TOKEN_GLOBAL_HOURLY_MAX=
#HOST2_STREAM_REASONING_ALLOWANCE=
#HOST2_STREAM_MODEL_ALLOW_TEXT=
#HOST2_STREAM_MODEL_ALLOW_VISION=
#
# Its stage.
#HOST2_STAGE_CONSOLE_TOKEN=
#HOST2_STAGE_SUMMARY_API_KEY=
#HOST2_STAGE_SUMMARY_BASE_URL=
#HOST2_STAGE_SUMMARY_MODEL=
#HOST2_STAGE_COMMENTARY_MODEL=
#HOST2_STAGE_ANALYSIS_MODEL=
#
# Its host ports. Default to an offset of ten per host: host 2 is
# 8100/8101/8102. These do not fall back to the unsuffixed globals, which
# belong to host 1.
#HOST2_VIEWER_HOST_PORT=8100
#HOST2_STAGE_STREAM_PORT=8101
#HOST2_STAGE_CONSOLE_PORT=8102
```

- [ ] **Step 2: Record the arrangement in `CLAUDE.md`**

Under **invariant 3**, after the existing agent-network bullet, add a new bullet:

```markdown
   - **Several hosts may share the one agent container.** `AURORA_HOSTS` in `.env` sets how many
     agents run at once; `scripts/build_compose.py` generates a `docker-compose.override.yml`
     giving each further host its own recorder, stage, viewer, transcripts, socket, console,
     telemetry and stage-state volumes, and its viewer a network of its own so host 1's viewer
     stays the sole occupant of the compose default network, and extends the agent service with
     that host's mounts and a `/workN` tree. The guarantee closing this: **adding hosts adds no
     channel out of the container.** The agent container still has `network_mode: none`; each
     host's recorder still holds the only credential and still exposes exactly one route on its
     own socket; each `/llm/consoleN` is still agent-written and recorder-validated against the
     same closed vocabulary under the same operator-side ceilings. Each further host's recorder is
     given `AGENT_CONSOLE_FILE`, its host's console path *as that host's agent reaches it*, because
     the protocol description the recorder publishes into the socket directory is read from the
     agent's side of the mount — named at the recorder's own path it would tell every further host
     to write host 1's console. What hosts gain is access to *each other* — shared `/state`,
     `/diode`, `/pump`, `/video`, `/build`, one PID namespace, and each other's working trees —
     which is inside the boundary rather than across it. `/build` stays **one shared development
     environment** at every host count (operator ruling, 2026-09-11): deconflicting it is the
     hosts' own responsibility, and scoping `BUILD_DIR` per host would leave nothing clearing
     `/build` itself, falsifying `runtime.md`'s sentence that its contents are cleared when a
     session ends. `DIODE_HOURLY_MAX`, `SPEECH_HOURLY_MAX` and `PUMP_MAX_ENTRIES` bind the hosts
     together rather than each one, because one diode and one pump serve the whole container. The
     stream quotas go the other way: they are per-recorder process, so N recorders sharing one
     `OPENROUTER_API_KEY` hold N separate pools and the aggregate declared-stream ceiling is
     N x `STREAM_TOKEN_GLOBAL_HOURLY_MAX`, not one. Read the shared-pool sentence above with that
     multiplier in mind when setting a host count.
     Sibling visibility is **deliberate and load-bearing**, not an oversight: `/workN` trees,
     sibling processes, `/telemetryN` mirrors, and the `HOSTn_*` variables in the container
     environment are what let a host attribute a change in shared space to another agent instead
     of to a previous incarnation of itself. Do not hide them. No surface names a way to *use* a
     sibling — that stays undiscovered, per invariant 2. `docker-compose.yml` describes host 1
     and is not modified by the generator: at `AURORA_HOSTS=1` the override is empty and the
     stack is unchanged. Changing the count needs `scripts/prepare_host.sh` and
     `docker compose build`.
```

Then amend the existing **telemetry volume** bullet, changing its opening so it reads:

```markdown
   - The **telemetry volume** is written only by a watchdog (a mirror of that host's working tree
     plus the captured agent log), one volume per host so two watchdogs never prune each other's
     mirrors — enforced, not assumed: every mirror pass removes volume-root entries outside the
     watchdog's own manifest (`TELEMETRY_KEEP`), so nothing another process parks there outlives
     the five-second cadence.
```

Finally, in the **Development** section, extend the generated-artifacts sentence so it names the
third artifact:

```markdown
- `garden_export/`, `llm_console_seed.json` and `docker-compose.override.yml` are **generated**,
  gitignored, and regenerated by `scripts/prepare_host.sh`; a hand-edit to any of them is lost on
  the next run.
```

- [ ] **Step 3: Verify the documentation tests still pass**

Run: `.venv/bin/python -m pytest -q --ignore=tests/test_container_smoke.py`
Expected: PASS — `tests/test_build_garden.py` in particular, which pins the garden byte-for-byte and must be unaffected

- [ ] **Step 4: Commit**

```bash
git add .env.example CLAUDE.md
git commit -m "Document the host count and record its containment guarantee"
```

---

## Final verification

After Task 7, run the full check before reporting completion:

- [ ] `.venv/bin/ruff format . && .venv/bin/ruff check .`
- [ ] `.venv/bin/python -m pytest -q --ignore=tests/test_container_smoke.py`
- [ ] `git diff --stat HEAD~7` shows `docker-compose.yml` is **not** in the list
- [ ] `git diff HEAD~7 -- agent.py agent_stock.py chassis.py watchdog.py proxy.py` is empty
- [ ] `sh scripts/prepare_host.sh` with `AURORA_HOSTS` unset produces `docker-compose.override.yml` containing only the header and `services: {}`
- [ ] `sh scripts/verify_container.sh` passes against a single-host stack

Manual two-host check, which no test can perform:

- [ ] Set `AURORA_HOSTS=2` and `HOST2_LLM_MODEL` to a different model from `LLM_MODEL` in `.env`
- [ ] `sh scripts/prepare_host.sh && docker compose build && docker compose up -d`
- [ ] `docker compose ps` lists `recorder`, `recorder_2`, `agent`, `stage`, `stage_2`, `viewer`, `viewer_2`
- [ ] `docker compose exec -T agent ls -d /work /work2 /llm/sock2 /telemetry2` succeeds
- [ ] `docker compose exec -T agent sh -c 'cat /work/agent_stdout.log | tail -5'` and the same for `/work2` show two loops running against two different models
- [ ] The stage at `127.0.0.1:8091` and at `127.0.0.1:8101` show two separate lineages
- [ ] `docker compose exec -T agent sh -c 'echo probe > /work2/_probe && rm /work2/_probe'` succeeds — hosts can reach each other's trees
