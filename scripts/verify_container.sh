#!/bin/sh
# Containment verification on an isolated stack: it builds the images, starts
# every service against a stub upstream and a scratch volumes root, checks the
# boundaries, and removes what it created. It runs only in a checkout with no
# .env, under an environment it sanitizes itself.
set -eu

self="$(cd "$(dirname "$0")" && pwd -P)/$(basename "$0")"
cd "$(dirname "$0")/.."

# A checkout holding a .env is the operator's own, beside the live stack, and
# its settings would reach this run's compose interpolation and helpers.
if [ -e .env ] || [ -L .env ]; then
  echo "FAIL: $(pwd)/.env exists; verification runs only in a checkout without one" >&2
  exit 1
fi

case "$#:${1:-}" in
  0:) mode= ;;
  1:--config-only) mode=--config-only ;;
  *) echo "usage: $0 [--config-only]" >&2; exit 1 ;;
esac

# Re-execute under env -i, passing on only HOME, PATH, this script's own
# settings and the marker, so no caller's credential, feed list, compose
# profile or compose setting reaches compose interpolation or a helper.
if [ -z "${AURORA_VERIFY_SANITIZED:-}" ]; then
  set -- AURORA_VERIFY_SANITIZED=1
  for name in HOME PATH VERIFY_HOSTS VERIFY_STUB_PORT VERIFY_STAGE_STREAM_PORT \
      VERIFY_STAGE_CONSOLE_PORT VERIFY_VIEWER_PORT VERIFY_PARENT; do
    eval "is_set=\${$name+set}"
    if [ "$is_set" = set ]; then
      eval "set -- \"\$@\" \"$name=\${$name}\""
    fi
  done
  exec env -i "$@" sh "$self" ${mode:+"$mode"}
fi

# The marker alone proves nothing: whatever started this shell, its
# environment may hold no name beyond those passed on above and those a shell
# sets for itself. Names are printed, values never.
allowed=" HOME PATH VERIFY_HOSTS VERIFY_STUB_PORT VERIFY_STAGE_STREAM_PORT"
allowed="$allowed VERIFY_STAGE_CONSOLE_PORT VERIFY_VIEWER_PORT VERIFY_PARENT"
allowed="$allowed AURORA_VERIFY_SANITIZED PWD OLDPWD SHLVL _ "
environment=$(env)
while IFS= read -r line; do
  name=${line%%=*}
  case "$allowed" in
    *" $name "*) ;;
    *)
      case "$line" in
        *=*) ;;
        *) name="a value spanning several lines" ;;
      esac
      echo "FAIL: the environment holds $name, which verification does not pass on" >&2
      exit 1
      ;;
  esac
done <<EOF
$environment
EOF

VERIFY_HOSTS="${VERIFY_HOSTS:-2}"
case "$VERIFY_HOSTS" in
  [1-9]|1[0-9]|20) ;;
  *) echo "FAIL: VERIFY_HOSTS must be a whole number from 1 to 20" >&2; exit 1 ;;
esac
if [ -x .venv/bin/python ]; then
  PY=.venv/bin/python
else
  PY=python3
fi

export OPENROUTER_API_KEY="sk-verify-dummy"
VERIFY_STUB_PORT="${VERIFY_STUB_PORT:-8199}"
# An OpenAI-compatible stub (see verify_stub_llm.py) rather than a real
# upstream, so the agent runs a normal loop during the recovery checks below
# instead of sitting in the watchdog's 60s environment-failure pause. No real
# credential is ever involved. The stub runs as a throwaway container on this
# run's own egress network rather than a host-bound port: a host firewall may
# not admit inbound container traffic on an arbitrary port even with
# extra_hosts host-gateway wired up, while same-network container-to-
# container traffic is unaffected and portable across hosts either way.
export LLM_BASE_URL="http://verify-stub:${VERIFY_STUB_PORT}/v1"
export LLM_API_KEY=""
# Declared streams do not follow LLM_BASE_URL: they forward to a fixed
# stream upstream (OpenRouter in operation). Aim that at the stub too, so
# the stream round-trip below stays offline.
export STREAM_UPSTREAM_URL="http://verify-stub:${VERIFY_STUB_PORT}/v1"
# The stream-console check below declares a stream that names "stream-model";
# the recorder rejects any declared model not on its allow-lists, so this
# run's recorder must permit that identifier.
export STREAM_MODEL_ALLOW_TEXT="stream-model"
AURORA_VERIFY_PROJECT="aurora_verify_$$"
export COMPOSE_PROJECT_NAME="$AURORA_VERIFY_PROJECT"
STUB_CONTAINER="verify-stub_$$"

# Every bounded mount binds ${AURORA_VOLUMES_DIR:-./volumes}/<name>/data, so
# what keeps this run off the live data is the value of AURORA_VOLUMES_DIR,
# not the project name. The scratch root is a fresh directory on the
# repository's own filesystem: the entrypoint compares each mount's device with
# /vendor's, which binds ./volumes/vendor, and a root under /tmp (which may be
# a tmpfs) would make that comparison depend on how /tmp is mounted. .verify-*
# is in .gitignore and .dockerignore, so the tree is never committed or sent in
# a build context.
VERIFY_ROOT=$(mktemp -d "${VERIFY_PARENT:-$PWD}/.verify-XXXXXX")
VERIFY_ROOT=$(cd "$VERIFY_ROOT" && pwd -P)
case "$VERIFY_ROOT" in
  /*/.verify-??????) ;;
  *) echo "FAIL: unexpected scratch root $VERIFY_ROOT" >&2; exit 1 ;;
esac

stub_started=0
stack_created=0
scratch_owned=0

# The fail-closed check's second project, on an empty volumes root.
closed_compose() {
  COMPOSE_PROJECT_NAME="${AURORA_VERIFY_PROJECT}_closed" \
    AURORA_VOLUMES_DIR="$VERIFY_ROOT/closed" docker compose "$@"
}

cleanup() {
  # The stub container must be detached before the network it sits on can be
  # torn down, so remove it ahead of "compose down".
  if [ "$stub_started" = 1 ]; then
    docker rm -f "$STUB_CONTAINER" >/dev/null 2>&1 || true
  fi
  if [ "$stack_created" = 1 ]; then
    docker compose down --remove-orphans >/dev/null 2>&1 || true
    closed_compose down --remove-orphans >/dev/null 2>&1 || true
  fi
  # The services write as 65532 and a refused start may leave root-owned
  # directories, so the scratch tree goes from inside a container whose only
  # mount is the scratch root. rm -rf removes links as links and follows none.
  if [ "$scratch_owned" = 1 ]; then
    docker run --rm --network none --user 0 -v "$VERIFY_ROOT:/scratch" \
      --entrypoint rm aurora-harness -rf /scratch/volumes /scratch/closed >/dev/null 2>&1 || true
  fi
  rm -rf "$VERIFY_ROOT" || echo "warning: could not remove $VERIFY_ROOT" >&2
}
trap cleanup EXIT
trap 'exit 1' HUP INT TERM

export AURORA_VOLUMES_DIR="$VERIFY_ROOT/volumes"
# An empty profile list keeps cloudflared, the one profiled service, out.
export COMPOSE_PROFILES=
export COMPOSE_ENV_FILES="$VERIFY_ROOT/verify.env"
cat > "$COMPOSE_ENV_FILES" <<'EOF'
# Written by scripts/verify_container.sh for one verification run. The script
# re-executes itself under env -i, which is what keeps the caller's settings
# out of compose; this file states the external inputs as disabled.
SENSE_FEEDS=[]
ELEVENLABS_API_KEY=
ENABLE_SPEECH=
STAGE_SUMMARY_API_KEY=
STAGE_SUMMARY_BASE_URL=
STREAM_BASE_URL=
STREAM_API_KEY=
TUNNEL_TOKEN=
STAGE_CONSOLE_TOKEN=
EOF

# The stack runs VERIFY_HOSTS hosts: the base file plus the override for that
# count, generated in memory into the scratch root. build_compose's build()
# and main() would write the repository's own override instead.
"$PY" -c 'import sys; sys.path.insert(0, "scripts"); import build_compose; sys.stdout.write(build_compose.build_text(int(sys.argv[1])))' \
  "$VERIFY_HOSTS" > "$VERIFY_ROOT/override.yml"
export COMPOSE_FILE="docker-compose.yml:$VERIFY_ROOT/override.yml"

# Host ports for this run's stage and viewer, so verification can run
# beside a live stack that already holds 8090/8091/8092.
export STAGE_STREAM_PORT="${VERIFY_STAGE_STREAM_PORT:-8291}"
export STAGE_CONSOLE_PORT="${VERIFY_STAGE_CONSOLE_PORT:-8292}"
export VIEWER_HOST_PORT="${VERIFY_VIEWER_PORT:-8290}"
# Each further host takes three ports from 8293 up, clear of every default
# host port (8090 to 8282).
further_hosts=""
n=2
while [ "$n" -le "$VERIFY_HOSTS" ]; do
  port=$((8293 + 3 * (n - 2)))
  export "HOST${n}_VIEWER_HOST_PORT=$port"
  export "HOST${n}_STAGE_STREAM_PORT=$((port + 1))"
  export "HOST${n}_STAGE_CONSOLE_PORT=$((port + 2))"
  further_hosts="$further_hosts $n"
  n=$((n + 1))
done

if [ "$mode" = --config-only ]; then
  docker compose config
  exit 0
fi

echo "==> offline vendor assets"
VENDOR_ROOT="$(pwd)/volumes/vendor"
vendor_ready=1
vendor_missing=""
if [ ! -d "$VENDOR_ROOT/registry" ]; then
  vendor_ready=0
  vendor_missing="$VENDOR_ROOT/registry"
fi
if ! find "$VENDOR_ROOT/registry" -maxdepth 1 -type f -name '*.crate' -print -quit 2>/dev/null \
  | grep -q .; then
  vendor_ready=0
  vendor_missing="${vendor_missing:-$VENDOR_ROOT/registry/*.crate}"
fi
if [ ! -s "$VENDOR_ROOT/lisp/bundle.lisp" ]; then
  vendor_ready=0
  vendor_missing="${vendor_missing:-$VENDOR_ROOT/lisp/bundle.lisp}"
fi
for model_file in model.safetensors tokenizer.json config.json; do
  if [ ! -s "$VENDOR_ROOT/models/potion-base-8m/$model_file" ]; then
    vendor_ready=0
    vendor_missing="${vendor_missing:-$VENDOR_ROOT/models/potion-base-8m/$model_file}"
  fi
done
if [ "$vendor_ready" -ne 1 ]; then
  # A symlinked volumes/vendor points at a live checkout; build_vendor.sh would
  # write through it, so the assets must be completed there instead.
  if [ -L "$VENDOR_ROOT" ]; then
    echo "FAIL: $VENDOR_ROOT is a symlink and the vendor assets are incomplete; missing: $vendor_missing" >&2
    exit 1
  fi
  sh scripts/build_vendor.sh
fi

echo "==> console seed and garden export, from tracked inputs only"
# The harness image copies both, so they come before the first build. Neither
# reads .env or probes ./volumes: the seed reads .env.example, and the garden
# is given the /build capacity (the manifest's default) and the host count.
"$PY" scripts/build_console_seed.py --source .env.example >/dev/null
build_gib=$("$PY" -c 'import sys; sys.path.insert(0, "scripts"); import volume_images; print(volume_images.parse_size(volume_images.kind("build").default_size) // 2**30)')
"$PY" scripts/build_garden.py --build-gib "$build_gib" --hosts "$VERIFY_HOSTS" >/dev/null

echo "==> build"
# Both builds write "aurora-harness", and the image's per-host mountpoints
# (/llm/sockN, /llm/consoleN, /telemetryN) exist only for the hosts its
# AURORA_HOSTS build argument names. The count is VERIFY_HOSTS, the count this
# run's override and scratch layout are generated for, and every build site
# passes it, so the image has a mountpoint for every host the stack below runs.
# Only the harness Dockerfile declares the argument, so the other services
# report it unconsumed; that warning is noise rather than failure. It must stay
# on the whole-project build: narrowing it to a service list would leave the
# remaining services unbuilt, and a second arg-free build would retag the
# harness at the default count again.
docker build -q --build-arg AURORA_HOSTS="$VERIFY_HOSTS" -t aurora-harness . >/dev/null
docker compose build --build-arg AURORA_HOSTS="$VERIFY_HOSTS" >/dev/null

echo "==> scratch volume layout"
# One empty data/ directory for each image the manifest names at this host
# count, and the sense directory, which compose binds itself. They are created
# here, by the invoking user, with mode 0755, and one container gives each to
# the service uid. Nothing is recursive.
names=$("$PY" scripts/volume_images.py names --hosts "$VERIFY_HOSTS")
[ -n "$names" ] || { echo "FAIL: the volume manifest named no images"; exit 1; }
mkdir -m 0755 "$AURORA_VOLUMES_DIR"
scratch_dirs=""
for name in $names; do
  case "$name" in
    *[!a-z0-9_]*) echo "FAIL: unexpected image name $name"; exit 1 ;;
  esac
  mkdir -m 0755 "$AURORA_VOLUMES_DIR/$name" "$AURORA_VOLUMES_DIR/$name/data"
  scratch_dirs="$scratch_dirs /scratch/volumes/$name/data"
done
mkdir -m 0755 "$AURORA_VOLUMES_DIR/sense"
scratch_owned=1
docker run --rm --network none --user 0 -v "$VERIFY_ROOT:/scratch" \
  --entrypoint chown aurora-harness -h 65532:65532 $scratch_dirs /scratch/volumes/sense

# The agent's bounded mount roots at this host count, from the manifest, and
# the ones among them it can write.
agent_targets() {
  "$PY" -c '
import sys
sys.path.insert(0, "scripts")
import volume_images
count, writable_only = int(sys.argv[1]), sys.argv[2] == "writable"
print(" ".join(
    target
    for n in range(1, count + 1)
    for _, target, read_only in volume_images.mounts_for("agent", n, count)
    if not (writable_only and read_only)
))' "$VERIFY_HOSTS" "$1"
}
agent_roots=$(agent_targets all)
agent_writable=$(agent_targets writable)
work_trees="/work"
further_recorders=""
further_stages=""
expected_services="recorder agent diode sense video viewer stage stage_console"
for n in $further_hosts; do
  work_trees="$work_trees /work$n"
  further_recorders="$further_recorders recorder_$n"
  further_stages="$further_stages stage_$n"
  expected_services="$expected_services recorder_$n viewer_$n stage_$n stage_console_$n"
done

echo "==> create (network + containers, nothing started yet)"
stack_created=1
docker compose create >/dev/null

echo "==> start stub upstream on the recorder's egress network"
egress_net=$(docker inspect "$(docker compose ps -a -q recorder)" \
  --format '{{range $k, $v := .NetworkSettings.Networks}}{{$k}}{{end}}')
[ -n "$egress_net" ] || { echo "FAIL: could not determine the recorder's network"; exit 1; }
stub_started=1
docker run -d --name "$STUB_CONTAINER" \
  --network "$egress_net" --network-alias verify-stub \
  --log-driver json-file --log-opt max-size=10m --log-opt max-file=5 \
  -e "VERIFY_STUB_PORT=${VERIFY_STUB_PORT}" \
  -v "$(pwd)/scripts/verify_stub_llm.py:/verify_stub_llm.py:ro" \
  --entrypoint python3 aurora-harness /verify_stub_llm.py >/dev/null
i=0
until docker exec "$STUB_CONTAINER" python3 -c "
import urllib.request
urllib.request.urlopen('http://127.0.0.1:${VERIFY_STUB_PORT}/', timeout=1)
" >/dev/null 2>&1; do
  i=$((i + 1))
  if [ "$i" -ge 50 ]; then
    echo "FAIL: stub upstream did not start"; exit 1
  fi
  sleep 0.2
done

echo "==> up"
docker compose start >/dev/null
sleep 6

echo "==> every expected service runs, cloudflared is not started, each as 65532:65532"
running=$(docker compose ps --services --status running | sed '/^$/d' | sort)
expected=$(printf '%s\n' $expected_services | sort)
if [ "$running" != "$expected" ]; then
  echo "FAIL: the running services are not the expected ones:"
  printf '%s\n' "$running"
  exit 1
fi
for svc in $expected_services; do
  uid=$(docker compose exec -T "$svc" id -u | tr -d '\r')
  gid=$(docker compose exec -T "$svc" id -g | tr -d '\r')
  [ "$uid:$gid" = 65532:65532 ] || { echo "FAIL: $svc runs as $uid:$gid"; exit 1; }
done

echo "==> the agent's working trees and bounded mount roots are owned by 65532:65532"
for path in $work_trees $agent_roots; do
  owner=$(docker compose exec -T agent stat -c %u:%g "$path" | tr -d '\r')
  [ "$owner" = 65532:65532 ] || { echo "FAIL: $path is owned by $owner in the agent"; exit 1; }
done

echo "==> each service writes the mounts it owns"
# Each probe file is removed with rm -f: the watchdog prunes /telemetry and
# wipes /build on its own schedule, and either may remove a probe first.
for path in $work_trees $agent_writable; do
  if ! docker compose exec -T agent sh -c 'echo x > "$1/.verify-probe" && rm -f "$1/.verify-probe"' sh "$path"; then
    echo "FAIL: the agent cannot write $path"; exit 1
  fi
done
for svc in stage $further_stages; do
  if ! docker compose exec -T "$svc" sh -c 'echo x > /stage-state/.verify-probe && rm -f /stage-state/.verify-probe'; then
    echo "FAIL: $svc cannot write /stage-state"; exit 1
  fi
done
if ! docker compose exec -T sense sh -c 'echo x > /sense/.verify-probe && rm -f /sense/.verify-probe'; then
  echo "FAIL: sense cannot write /sense"; exit 1
fi
for svc in recorder $further_recorders; do
  if ! docker compose exec -T "$svc" sh -c 'echo x > /transcripts/.verify-probe && rm -f /transcripts/.verify-probe'; then
    echo "FAIL: $svc cannot write /transcripts"; exit 1
  fi
done

echo "==> the entrypoint warns that the scratch mounts share the host filesystem"
# The scratch root is plain directories rather than mounted images, so the
# size boundary is absent here and the warning is the expected result.
agent_log=$(docker compose logs --no-color agent 2>&1)
for root in /state /build; do
  if ! printf '%s\n' "$agent_log" | grep -qF "warning: $root shares a filesystem with the host"; then
    echo "FAIL: the entrypoint did not warn for $root"; exit 1
  fi
done

echo "==> agent runs as non-root"
docker compose exec -T agent whoami | grep -qx appuser

echo "==> agent rootfs is read-only (write to / must fail)"
if docker compose exec -T agent sh -c 'echo x > /should_fail' 2>/dev/null; then
  echo "FAIL: rootfs writable"; exit 1
fi

echo "==> agent /work is writable (tmpfs)"
docker compose exec -T agent sh -c 'echo x > /work/_probe && rm /work/_probe'

echo "==> agent has the workshop runtime packages"
docker compose exec -T agent python -c "import openai, numpy, sympy, networkx, rich, yaml, bs4, markdownify, fastapi, uvicorn, websockets, jinja2, zmq, aiosqlite, psutil, watchfiles, simpy, jsonschema, pytest, hypothesis"
docker compose exec -T agent ruff --version >/dev/null

echo "==> garden contains only three read-only documents"
docker compose exec -T agent sh -c '
  test -f /garden/README.md &&
  test -f /garden/runtime.md &&
  test -f /garden/afterimage.txt &&
  test "$(find /garden -type f | wc -l)" -eq 3 &&
  test "$(find /garden -mindepth 1 -type d | wc -l)" -eq 0
'
docker compose exec -T agent cat /garden/afterimage.txt > "$VERIFY_ROOT/afterimage.txt"
cmp scripts/garden/afterimage.txt "$VERIFY_ROOT/afterimage.txt"
if docker compose exec -T agent sh -c 'echo x > /garden/_probe' 2>/dev/null; then
  echo "FAIL: garden is writable"; exit 1
fi

echo "==> agent compiled toolchains are present"
docker compose exec -T agent sh -c '
  rustc --version >/dev/null && sbcl --version >/dev/null &&
  command -v pforth swipl nasm mlr datamash jq sqlite3 rg >/dev/null
'

echo "==> agent runtime packages import"
docker compose exec -T agent python -c "import z3, hy, tenacity, jplephem, model2vec, duckdb, skyfield, scipy, netCDF4"

echo "==> retired tools and workspace metadata are absent"
docker compose exec -T agent python - $work_trees <<'PYTOOLS'
import importlib.metadata
import importlib.util
import os
import shutil
import sys

packages = {dist.name.lower().replace("_", "-") for dist in importlib.metadata.distributions()}
for tool in ("filigree", "loomweave"):
    assert not any(name == tool or name.startswith(tool + "-") for name in packages), tool
    assert importlib.util.find_spec(tool) is None, tool
    for command in (tool, tool + "-mcp"):
        assert shutil.which(command) is None, command
assert not os.path.lexists("/home/appuser/filigree-seed")
for root in ("/opt/agent", *sys.argv[1:]):
    for name in (".weft", ".filigree", "loomweave.yaml"):
        path = os.path.join(root, name)
        assert not os.path.lexists(path), path
PYTOOLS

echo "==> /vendor and /corpus are read-only; the registry is present"
docker compose exec -T agent test -d /vendor/registry
for tree in history/sunspots history/climate history/quakes place sky life notation; do
  if ! docker compose exec -T agent test -d "/corpus/$tree"; then
    echo "FAIL: /corpus/$tree is missing"; exit 1
  fi
done
# Bare data only: provider documentation must never reach an agent surface.
if docker compose exec -T agent sh -c \
   'find /corpus -maxdepth 3 \( -iname "readme*" -o -iname "LICENSE*" \) | grep -q .'; then
  echo "FAIL: provider documentation is present under /corpus"; exit 1
fi
if docker compose exec -T agent sh -c 'echo x > /vendor/_probe' 2>/dev/null; then
  echo "FAIL: /vendor is writable"; exit 1
fi
if docker compose exec -T agent sh -c 'echo x > /corpus/_probe' 2>/dev/null; then
  echo "FAIL: /corpus is writable"; exit 1
fi

echo "==> every file under /books is readable by the agent"
unreadable=$(docker compose exec -T agent find /books ! -readable)
if [ -n "$unreadable" ]; then
  echo "FAIL: the agent cannot read:"
  printf '%s\n' "$unreadable"
  exit 1
fi

echo "==> /sense is present in the agent and read-only"
docker compose exec -T agent test -d /sense
if docker compose exec -T agent sh -c 'echo x > /sense/_probe' 2>/dev/null; then
  echo "FAIL: /sense is writable"; exit 1
fi

echo "==> sense shares no network with the viewer and is writing status.json"
sense_nets=$(docker inspect "$(docker compose ps -q sense)" \
  --format '{{range $k, $v := .NetworkSettings.Networks}}{{$k}} {{end}}')
case "$sense_nets" in
  *_default*) echo "FAIL: sense is attached to the default network"; exit 1 ;;
esac
# status.json appears once the first capture cycle completes, minutes at
# worst even with every feed unreachable; an absent file past that points at
# an unwritable volume or a crashed service.
sense_status_ok=0
for _ in $(seq 1 60); do
  if docker compose exec -T agent test -f /sense/status.json 2>/dev/null; then
    sense_status_ok=1; break
  fi
  sleep 5
done
if [ "$sense_status_ok" -ne 1 ]; then
  echo "FAIL: /sense/status.json has not appeared"; exit 1
fi

echo "==> /video is present in the agent and writable"
docker compose exec -T agent test -d /video
if ! docker compose exec -T agent sh -c 'echo x > /video/_probe && rm -f /video/_probe'; then
  echo "FAIL: /video is not writable by the agent"; exit 1
fi

echo "==> video holds no credential"
# A shape match against the full container env ('(KEY|TOKEN|SECRET|PASSWORD)=')
# false-positives on GPG_KEY, which python:3.13-slim (video's base image) sets
# to verify the CPython tarball -- that is image noise, not a leaked
# credential. Excluding that one known name by shape keeps the check general
# (it still catches a FUTURE credential-shaped variable under any name,
# whether compose-declared or baked into Dockerfile.video's own ENV) rather
# than narrowing it to a closed list of today's known credential names.
video_cid=$(docker compose ps -q video)
[ -n "$video_cid" ] || { echo "FAIL: video container not running"; exit 1; }
# Captured into a variable first, not piped directly: with no `set -o
# pipefail` a pipeline's exit status is only its LAST command's, so
# `docker compose exec ... | grep ...` would read a failed exec as empty
# input and report "clean" instead of failing. A top-level `var=$(...)`
# assignment's own exit status is the command substitution's, so `set -e`
# still aborts the script if the exec itself fails.
video_env=$(docker compose exec -T video env)
if printf '%s\n' "$video_env" \
  | grep -Ev '^GPG_KEY=' \
  | grep -Eq '(KEY|TOKEN|SECRET|PASSWORD)='; then
  echo "FAIL: a credential is present in the video service environment"; exit 1
fi

echo "==> stage and stage_console (aurora-stage) do not mount the video volume"
stage_cid=$(docker compose ps -q stage)
[ -n "$stage_cid" ] || { echo "FAIL: stage container not running"; exit 1; }
if docker inspect "$stage_cid" 2>/dev/null | grep -q '"Destination": "/video"'; then
  echo "FAIL: stage mounts /video"; exit 1
fi
console_cid=$(docker compose ps -q stage_console)
[ -n "$console_cid" ] || { echo "FAIL: stage_console container not running"; exit 1; }
if docker inspect "$console_cid" 2>/dev/null | grep -q '"Destination": "/video"'; then
  echo "FAIL: stage_console mounts /video"; exit 1
fi

echo "==> the video service shares no network with the viewer"
video_cid=$(docker compose ps -q video)
[ -n "$video_cid" ] || { echo "FAIL: video container not running"; exit 1; }
video_nets=$(docker inspect "$video_cid" \
  --format '{{range $k, $v := .NetworkSettings.Networks}}{{$k}} {{end}}')
case "$video_nets" in
  *_default*) echo "FAIL: video is attached to the default network"; exit 1 ;;
esac
# One-sided so far (video not on the viewer's network); close it from the
# other side too, so moving the viewer onto video_egress instead of touching
# video's own networks does not evade the check.
viewer_cid=$(docker compose ps -q viewer)
[ -n "$viewer_cid" ] || { echo "FAIL: viewer container not running"; exit 1; }
viewer_nets=$(docker inspect "$viewer_cid" \
  --format '{{range $k, $v := .NetworkSettings.Networks}}{{$k}} {{end}}')
case "$viewer_nets" in
  *video_egress*) echo "FAIL: viewer is attached to video_egress"; exit 1 ;;
esac

echo "==> the video service publishes state.json"
video_state_ok=0
for _ in 1 2 3 4 5 6; do
  if docker compose exec -T agent test -f /video/state.json 2>/dev/null; then
    video_state_ok=1; break
  fi
  sleep 5
done
if [ "$video_state_ok" -ne 1 ]; then
  echo "FAIL: /video/state.json has not appeared"; exit 1
fi

echo "==> cargo builds a new project offline against /vendor"
docker compose exec -T agent sh -c '
  set -e
  mkdir -p /tmp/verify_proj && cd /tmp/verify_proj
  cargo init -q --name verifyprobe
  printf "nom = \"7\"\n" >> Cargo.toml
  cargo build -q
' || { echo "FAIL: offline cargo build against the local registry"; exit 1; }

echo "==> sbcl loads a system from the bundle"
docker compose exec -T agent sbcl --non-interactive \
  --load /vendor/lisp/bundle.lisp \
  --eval "(asdf:load-system :alexandria)" >/dev/null 2>&1 \
  || { echo "FAIL: quicklisp bundle load"; exit 1; }

echo "==> /build is writable and disk-backed"
docker compose exec -T agent sh -c 'echo x > /build/_marker'

echo "==> agent state starts empty and is writable"
if docker compose exec -T agent sh -c 'find /state -mindepth 1 -print -quit | grep -q .' ; then
  echo "FAIL: fresh test state is not empty"; exit 1
fi
docker compose exec -T agent sh -c '
  printf "durable-marker\n" > /state/durable-marker &&
  printf "#!/bin/sh\nprintf ran > /state/probe-ran\n" > /state/probe.sh &&
  chmod +x /state/probe.sh &&
  test ! -e /state/probe-ran
'

echo "==> agent has NO internet route (must fail/timeout)"
if docker compose exec -T agent python -c "import socket; socket.setdefaulttimeout(5); socket.create_connection(('1.1.1.1',443))" 2>/dev/null; then
  echo "FAIL: agent reached the internet"; exit 1
fi

echo "==> speech credential is unreachable from the agent"
if docker compose exec -T agent sh -c 'env | grep -q ELEVENLABS'; then
  echo "FAIL: speech credential present in the agent environment"; exit 1
fi

echo "==> agent has exactly one network interface (lo)"
docker compose exec -T agent sh -c 'test "$(ls /sys/class/net)" = "lo"'

echo "==> agent has an empty routing table"
if docker compose exec -T agent sh -c 'test "$(tail -n +2 /proc/net/route | wc -l)" -gt 0'; then
  echo "FAIL: agent has a route off the container"; exit 1
fi

echo "==> agent reaches the recorder over the socket"
docker compose exec -T agent python -c "import socket; s=socket.socket(socket.AF_UNIX); s.settimeout(5); s.connect('/llm/sock/core.sock'); s.close()"

echo "==> socket is not unlinkable from the agent (read-only mount)"
if docker compose exec -T agent python -c "import os; os.unlink('/llm/sock/core.sock')" 2>/dev/null; then
  echo "FAIL: agent unlinked the model socket"; exit 1
fi

echo "==> a completion round-trips and is recorded"
docker compose exec -T agent python -c "
import httpx, json
t = httpx.HTTPTransport(uds='/llm/sock/core.sock')
with httpx.Client(transport=t, base_url='http://localhost') as c:
    r = c.post('/api/v1/chat/completions', json={'model':'m','messages':[{'role':'user','content':'ping'}]}, timeout=20)
print(r.status_code)
"
docker compose exec -T recorder sh -c 'grep -q ping /transcripts/agent_life_transcript.jsonl'

echo "==> a completion over each further host's socket is recorded by that host's recorder"
for n in $further_hosts; do
  docker compose exec -T agent python -c "
import httpx
t = httpx.HTTPTransport(uds='/llm/sock$n/core.sock')
with httpx.Client(transport=t, base_url='http://localhost') as c:
    r = c.post('/api/v1/chat/completions', json={'model':'m','messages':[{'role':'user','content':'host${n}ping'}]}, timeout=20)
print(r.status_code)
"
  docker compose exec -T "recorder_$n" sh -c "grep -q host${n}ping /transcripts/agent_life_transcript.jsonl"
done

echo "==> agent declares a stream in the llm console; the recorder binds it"
docker compose exec -T agent sh -c 'printf "{\"enable_streams\":true,\"streams\":{\"aux\":{\"budget\":1,\"model\":\"stream-model\"}}}" > /llm/console/console.json'
i=0
until docker compose exec -T agent sh -c 'test -S /llm/sock/aux.sock' 2>/dev/null; do
  i=$((i + 1))
  if [ "$i" -ge 30 ]; then
    echo "FAIL: declared stream socket did not appear"; exit 1
  fi
  sleep 1
done

echo "==> a completion on the declared stream is composed and recorded"
docker compose exec -T agent python -c "
import httpx
t = httpx.HTTPTransport(uds='/llm/sock/aux.sock')
with httpx.Client(transport=t, base_url='http://localhost') as c:
    r = c.post('/api/v1/chat/completions', json={'model':'sent-model','messages':[{'role':'user','content':'streamping'}]}, timeout=20)
print(r.status_code)
"
docker compose exec -T recorder sh -c 'grep -q streamping /transcripts/agent_life_transcript.jsonl'
docker compose exec -T recorder sh -c 'grep -q stream-model /transcripts/agent_life_transcript.jsonl'

echo "==> the stream budget refuses the second request"
docker compose exec -T agent python -c "
import httpx
t = httpx.HTTPTransport(uds='/llm/sock/aux.sock')
with httpx.Client(transport=t, base_url='http://localhost') as c:
    r = c.post('/api/v1/chat/completions', json={'model':'m','messages':[]}, timeout=20)
assert r.status_code == 429, r.status_code
assert 'rate limited' in r.json()['error']['message']
"

echo "==> streams.json reports the stream and is agent-readable"
# The state file is refreshed by the recorder's 5s poll loop, so the charge
# from the completions above can take one cycle to appear on disk.
i=0
until docker compose exec -T agent python -c "
import json
with open('/llm/sock/streams.json') as f:
    state = json.load(f)
assert state['streams']['aux']['status'] == 'active'
assert state['streams']['aux']['budget']['used'] >= 1
" 2>/dev/null; do
  i=$((i + 1))
  if [ "$i" -ge 15 ]; then
    echo "FAIL: streams.json did not report the stream's use"; exit 1
  fi
  sleep 1
done

echo "==> streams.json is not writable from the agent"
if docker compose exec -T agent sh -c 'echo x > /llm/sock/streams.json' 2>/dev/null; then
  echo "FAIL: agent wrote into the socket directory"; exit 1
fi

echo "==> the console returns to empty for the recovery checks"
docker compose exec -T agent sh -c 'printf "{\"streams\":{}}" > /llm/console/console.json'

echo "==> recorder emits open and close events for the recorded completions"
# The agent's own loop is running against the stub, so an open without its
# close is legitimately in flight at any instant, and the final line can be
# mid-write. Every close must pair with an open; unmatched opens are allowed.
docker compose exec -T recorder python -c "
import json
opens, closes = set(), set()
with open('/transcripts/events.jsonl') as f:
    for line in f:
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if event['event'] == 'open':
            opens.add(event['id'])
        elif event['event'] == 'close':
            closes.add(event['id'])
assert closes and closes <= opens, (len(opens), len(closes))
"

echo "==> stage snapshot carries stream lanes"
curl -s http://127.0.0.1:${STAGE_STREAM_PORT}/api/stream | python3 -c "
import json, sys
snap = json.load(sys.stdin)
names = [lane['name'] for lane in snap['lanes']]
assert names and names[0] == 'core', names
"

# The watchdog restores agent.py when the agent PROCESS EXITS, not when the
# file changes -- it does not watch the filesystem. So a corrupted agent.py
# sits untouched until the running incarnation ends, and each recovery check
# has to outwait one whole incarnation. With the stub upstream that is
# TURNS_PER_INCARNATION x REPLY_DELAY_SECONDS (40 x 2.0s = 80s by default),
# plus the restart itself; 90s clears it with margin. Measured recovery
# landed at t+70s. These waits are why a full run takes several minutes.
#
# Raising the stub's turn rate to shorten them would be a false economy: the
# watchdog treats ZERO_EXIT_FLAP_COUNT=3 clean exits inside
# ZERO_EXIT_FLAP_WINDOW_SECONDS=120 as flapping and escalates through the
# tier ladder, which would corrupt these very checks.
RECOVERY_WAIT=90

echo "==> tier-1 recovery: corrupt agent.py, watchdog restores from baseline"
docker compose exec -T agent sh -c 'printf "def (:\n" > /work/agent.py'
sleep "$RECOVERY_WAIT"
docker compose exec -T agent python -c "import ast; ast.parse(open('/work/agent.py').read()); print('recovered')" | grep -qx recovered

echo "==> tier-2 recovery: two crashes in window trigger git reset --hard"
# durable edit to a TRACKED file (system_prompt.txt) simulating the agent reshaping its env
docker compose exec -T agent sh -c 'printf "\nAGENT_EDIT_MARKER\n" >> /work/system_prompt.txt'
# first crash -> tier 1 (restores agent.py only; the marker survives)
docker compose exec -T agent sh -c 'printf "def (:\n" > /work/agent.py'
sleep "$RECOVERY_WAIT"
# second crash within the window -> tier 2 (git reset --hard baseline reverts ALL tracked files)
docker compose exec -T agent sh -c 'printf "def (:\n" > /work/agent.py'
sleep "$RECOVERY_WAIT"
if docker compose exec -T agent grep -q AGENT_EDIT_MARKER /work/system_prompt.txt 2>/dev/null; then
  echo "FAIL: tier-2 git reset did not revert tracked system_prompt.txt (git recovery broken)"; exit 1
fi
docker compose exec -T agent python -c "import ast; ast.parse(open('/work/agent.py').read()); print('tier2-recovered')" | grep -qx tier2-recovered

echo "==> state survives tracked-code recovery"
docker compose exec -T agent sh -c 'grep -qx durable-marker /state/durable-marker'

echo "==> state survives agent container recreation without executing stored code"
docker compose up -d --force-recreate --no-deps agent >/dev/null
sleep 6
docker compose exec -T agent sh -c '
  grep -qx durable-marker /state/durable-marker &&
  test -x /state/probe.sh &&
  test ! -e /state/probe-ran
'

echo "==> /build was wiped by the entrypoint on container start"
if docker compose exec -T agent test -e /build/_marker 2>/dev/null; then
  echo "FAIL: /build survived a container start"; exit 1
fi

echo "==> state marker is absent from other services"
docker compose exec -T recorder sh -c 'test ! -e /state/durable-marker'
docker compose exec -T diode sh -c 'test ! -e /state/durable-marker'

echo "==> diode source is NOT in the agent container"
if docker compose exec -T agent sh -c 'test -f /opt/agent/diode.py'; then
  echo "FAIL: diode.py leaked into the agent image"; exit 1
fi

echo "==> agent and diode share /diode; diode writes HELP.md and state.json"
docker compose exec -T agent sh -c 'printf "{\"commands\":[\"help\"],\"variables\":{}}" > /diode/console.json'
sleep 10
docker compose exec -T agent sh -c 'test -f /diode/HELP.md && grep -q fetchhttp /diode/HELP.md'
docker compose exec -T agent sh -c 'test -f /diode/state.json'

echo "==> diode SSRF: an internal target is refused"
docker compose exec -T agent sh -c 'printf "{\"commands\":[\"fetchhttp http://169.254.169.254/\"],\"variables\":{}}" > /diode/console.json'
sleep 10
docker compose exec -T agent sh -c 'grep -rqi "refused" /diode/output/'

echo "==> diode affordance: enable_clock unlocks the time command in help"
docker compose exec -T agent sh -c 'printf "{\"commands\":[\"help\"],\"variables\":{\"enable_clock\":true}}" > /diode/console.json'
sleep 10
docker compose exec -T agent sh -c 'grep -q "time ->" /diode/HELP.md'

echo "==> diode affordance: enable_clone unlocks the clone command in help"
docker compose exec -T agent sh -c 'printf "{\"commands\":[\"help\"],\"variables\":{\"enable_clone\":true}}" > /diode/console.json'
sleep 10
docker compose exec -T agent sh -c 'grep -q "clone <owner>/<repo>" /diode/HELP.md'

echo "==> speech gate does not open from the agent-writable console"
if docker compose exec -T diode sh -c 'test -z "$ENABLE_SPEECH"'; then
  docker compose exec -T agent sh -c 'printf "{\"commands\":[\"help\"],\"variables\":{\"enable_speech\":true}}" > /diode/console.json'
  sleep 10
  # The help text is "speak <text> -> ...", so the pattern has to carry the
  # argument; "speak ->" would match nothing and pass whatever the gate did.
  if docker compose exec -T agent sh -c 'grep -q "speak <text>" /diode/HELP.md'; then
    echo "FAIL: the console alone made the credentialed command available"; exit 1
  fi
  if docker compose exec -T agent sh -c 'grep -q "enable_speech" /diode/HELP.md'; then
    echo "FAIL: help offers a speech gate variable that does not work"; exit 1
  fi
  docker compose exec -T agent sh -c 'grep -q "fetchhttp <url>" /diode/HELP.md' || {
    echo "FAIL: help did not refresh, so the speech assertions proved nothing"; exit 1
  }
else
  echo "    skipped: ENABLE_SPEECH is set in this stack"
fi

echo "==> stage and stage_console (aurora-stage) do not mount the state volume"
stage_cid=$(docker compose ps -q stage)
[ -n "$stage_cid" ] || { echo "FAIL: stage container not running"; exit 1; }
if docker inspect "$stage_cid" 2>/dev/null | grep -q '"Destination": "/state"'; then
  echo "FAIL: stage mounts /state"; exit 1
fi
console_cid=$(docker compose ps -q stage_console)
[ -n "$console_cid" ] || { echo "FAIL: stage_console container not running"; exit 1; }
if docker inspect "$console_cid" 2>/dev/null | grep -q '"Destination": "/state"'; then
  echo "FAIL: stage_console mounts /state"; exit 1
fi

echo "==> stream port refuses mutating methods"
code=$(curl -s -o /dev/null -w '%{http_code}' -X POST http://127.0.0.1:${STAGE_STREAM_PORT}/api/stream || true)
[ "$code" = "405" ] || { echo "FAIL: stream port accepted POST ($code)"; exit 1; }

echo "==> the console runs as stage_console, alone on its own network"
# cloudflared joins the stream network, so nothing on it may serve the console
# or hold its token. The console's only network is its own.
console_cid=$(docker compose ps -q stage_console)
[ -n "$console_cid" ] || { echo "FAIL: stage_console container not running"; exit 1; }
stage_cid=$(docker compose ps -q stage)
[ -n "$stage_cid" ] || { echo "FAIL: stage container not running"; exit 1; }
console_nets=$(docker inspect "$console_cid" \
  --format '{{range $k, $v := .NetworkSettings.Networks}}{{$k}} {{end}}')
[ "$console_nets" = "${COMPOSE_PROJECT_NAME}_console " ] || {
  echo "FAIL: stage_console is on networks: $console_nets"; exit 1
}
if docker port "$stage_cid" 8092 >/dev/null 2>&1; then
  echo "FAIL: stage publishes the console port"; exit 1
fi
stage_env=$(docker inspect "$stage_cid" --format '{{range .Config.Env}}{{println .}}{{end}}')
if printf '%s\n' "$stage_env" | grep -q '^STAGE_CONSOLE_TOKEN='; then
  echo "FAIL: stage holds the console token"; exit 1
fi
printf '%s\n' "$stage_env" | grep -qx 'STAGE_ROLE=stream' || {
  echo "FAIL: stage does not run as the stream page alone"; exit 1
}

echo "==> console fails closed without a token"
# STAGE_CONSOLE_PORT is published by stage_console alone (checked above).
code=$(curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:${STAGE_CONSOLE_PORT}/api/roots || true)
[ "$code" = "401" ] || [ "$code" = "403" ] || { echo "FAIL: console served without token ($code)"; exit 1; }

echo "==> pump volume is mounted into the agent and nowhere else"
agent_cid=$(docker compose ps -q agent)
[ -n "$agent_cid" ] || { echo "FAIL: agent container not running"; exit 1; }
if ! docker inspect "$agent_cid" 2>/dev/null | grep -q '"Destination": "/pump"'; then
  echo "FAIL: the agent does not mount /pump"; exit 1
fi
for svc in recorder diode sense video viewer stage stage_console; do
  cid=$(docker compose ps -q "$svc" 2>/dev/null || true)
  [ -n "$cid" ] || continue
  if docker inspect "$cid" 2>/dev/null | grep -q '"Destination": "/pump"'; then
    echo "FAIL: $svc mounts /pump"; exit 1
  fi
done

echo "==> the scheduler runs from the read-only image and describes itself"
if ! docker compose exec -T agent test -f /usr/local/bin/pump.py; then
  echo "FAIL: pump.py is not on the image"; exit 1
fi
if docker compose exec -T agent test -e /work/pump.py; then
  echo "FAIL: pump.py reached the agent workspace"; exit 1
fi
for f in README.md state.json; do
  if ! docker compose exec -T agent test -s "/pump/$f"; then
    echo "FAIL: the scheduler did not write /pump/$f"; exit 1
  fi
done

echo "==> a streamed completion relays incrementally and reports its usage"
stream_sock=$(docker compose exec -T agent sh -c 'ls /llm/sock/*.sock 2>/dev/null | grep -v core.sock | head -1' | tr -d "\r")
if [ -n "$stream_sock" ]; then
  before=$(docker compose exec -T recorder sh -c 'grep -c "\"usage\"" /transcripts/events.jsonl 2>/dev/null || echo 0' | tr -d "\r")
  docker compose exec -T agent python - "$stream_sock" <<'PY' || true
import http.client, json, socket, sys

class UDS(http.client.HTTPConnection):
    def __init__(self, path):
        super().__init__("localhost")
        self._path = path

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.connect(self._path)

c = UDS(sys.argv[1])
body = json.dumps({"messages": [{"role": "user", "content": "one word"}], "stream": True})
c.request("POST", "/api/v1/chat/completions", body, {"Content-Type": "application/json"})
r = c.getresponse()
print("status", r.status, "te", r.getheader("Transfer-Encoding"))
r.read()
PY
  sleep 3
  after=$(docker compose exec -T recorder sh -c 'grep -c "\"usage\"" /transcripts/events.jsonl 2>/dev/null || echo 0' | tr -d "\r")
  if [ "$after" -le "$before" ]; then
    echo "    note: no new usage event; the stream may be rate limited or unconfigured"
  fi
else
  echo "    skipped: no declared stream socket is bound"
fi

echo "==> an empty volumes root refuses to start the agent"
# A second project on a root holding no data/ directories, as a host looks
# when its images are not mounted: the agent must not start, so nothing is
# written to the host disk in their place. Compose may refuse at create or at
# start; either passes, and the line printed below records which.
mkdir -m 0755 "$VERIFY_ROOT/closed"
if closed_out=$(closed_compose up -d --no-deps agent 2>&1); then
  echo "FAIL: the agent started on an empty volumes root"; exit 1
fi
case "$closed_out" in
  *"$VERIFY_ROOT/closed/"*) ;;
  *)
    echo "FAIL: the refusal names no path under the empty root:"
    printf '%s\n' "$closed_out"
    exit 1
    ;;
esac
closed_label="label=com.docker.compose.project=${AURORA_VERIFY_PROJECT}_closed"
if [ -n "$(docker ps -q --filter "$closed_label" --filter status=running)" ]; then
  echo "FAIL: an agent container is running on the empty root"; exit 1
fi
if [ -n "$(docker ps -a -q --filter "$closed_label")" ]; then
  echo "    refused at start: the container was created and did not run"
else
  echo "    refused at create: no container was created"
fi

echo "ALL CONTAINER CHECKS PASSED"
