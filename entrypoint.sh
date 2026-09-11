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
    mkdir -p "/work$n" "/build/host$n"
    cp -r /opt/agent/. "/work$n/"
    eval "host_model=\${HOST${n}_LLM_MODEL:-}"
    eval "host_window=\${HOST${n}_CONTEXT_WINDOW_TOKENS:-}"
    eval "host_eviction=\${HOST${n}_CONTEXT_WINDOW_EVICTION_TOKENS:-}"
    eval "host_effort=\${HOST${n}_REASONING_EFFORT:-}"
    (
        export LLM_SOCKET_PATH="/llm/sock$n/core.sock"
        export TELEMETRY_DIR="/telemetry$n"
        export BUILD_DIR="/build/host$n"
        export CARGO_HOME="/build/host$n/.cargo"
        export CARGO_TARGET_DIR="/build/host$n/target"
        export XDG_CACHE_HOME="/build/host$n/.cache"
        if [ -n "$host_model" ]; then export LLM_MODEL="$host_model"; fi
        if [ -n "$host_window" ]; then export CONTEXT_WINDOW_TOKENS="$host_window"; fi
        if [ -n "$host_eviction" ]; then export CONTEXT_WINDOW_EVICTION_TOKENS="$host_eviction"; fi
        if [ -n "$host_effort" ]; then export REASONING_EFFORT="$host_effort"; fi
        while true; do
            cd "/work$n"
            python watchdog.py || true
            cd /
            find "/work$n" -mindepth 1 -maxdepth 1 -exec rm -rf {} +
            cp -r /opt/agent/. "/work$n/"
            sleep 5
        done
    ) &
    n=$((n + 1))
done
if [ "$AURORA_HOSTS" -gt 1 ]; then
    mkdir -p /build/host1
    export BUILD_DIR=/build/host1
    export CARGO_HOME=/build/host1/.cargo
    export CARGO_TARGET_DIR=/build/host1/target
    export XDG_CACHE_HOME=/build/host1/.cache
fi
cp -r /opt/agent/. /work/
cd /work
exec python watchdog.py
