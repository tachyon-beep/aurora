#!/bin/sh
set -eu
seed_workspace() {
    cp -r /opt/agent/. "$1/" || return 1
    if [ "$1" != /work ]; then
        [ "$1/.weft/filigree" -ef /work/.weft/filigree ] && return 0
        ln -sT /work/.weft/filigree "$1/.weft/filigree"
    elif [ ! -d /work/.weft/filigree ]; then
        cp -rT /home/appuser/filigree-seed /work/.weft/filigree
    fi
}
set_primary_model() {
    slot_model=$(printenv "HOST${1}_LLM_MODEL" || true)
    if [ -n "$slot_model" ]; then export LLM_MODEL="$slot_model"; fi
}
warn_if_unbounded() {
    [ -d /vendor ] && [ -d "$1" ] && [ "$(stat -c %d "$1")" = "$(stat -c %d /vendor)" ] \
        && echo "warning: $1 shares a filesystem with the host; its size boundary is absent" >&2 || true
}
for mount_root in /state /diode /pump /video /build /telemetry /llm/console /llm/sock; do
    warn_if_unbounded "$mount_root" || true
done
if [ -d /build ]; then
    chmod -R u+rwX /build 2>/dev/null || true
    find /build -mindepth 1 -maxdepth 1 -exec rm -rf {} + 2>/dev/null || true
fi
seed_workspace /work
[ -e /llm/console/console.json ] || cp /usr/local/share/aurora/llm_console_seed.json /llm/console/console.json || echo "warning: could not seed the llm console" >&2
( while true; do python /usr/local/bin/pump.py || true; sleep 5; done ) &
AURORA_HOSTS="${AURORA_HOSTS:-1}"
n=2
while [ "$n" -le "$AURORA_HOSTS" ]; do
    for mount_root in "/telemetry$n" "/llm/console$n" "/llm/sock$n"; do
        warn_if_unbounded "$mount_root" || true
    done
    [ -e "/llm/console$n/console.json" ] \
        || cp /usr/local/share/aurora/llm_console_seed.json "/llm/console$n/console.json" || echo "warning: could not seed the llm console" >&2
    mkdir -p "/work$n"
    seed_workspace "/work$n"
    eval "host_window=\${HOST${n}_CONTEXT_WINDOW_TOKENS:-}"
    eval "host_eviction=\${HOST${n}_CONTEXT_WINDOW_EVICTION_TOKENS:-}"
    eval "host_effort=\${HOST${n}_REASONING_EFFORT:-}"
    (
        export LLM_SOCKET_PATH="/llm/sock$n/core.sock"
        export TELEMETRY_DIR="/telemetry$n"
        set_primary_model "$n"
        if [ -n "$host_window" ]; then export CONTEXT_WINDOW_TOKENS="$host_window"; fi
        if [ -n "$host_eviction" ]; then export CONTEXT_WINDOW_EVICTION_TOKENS="$host_eviction"; fi
        if [ -n "$host_effort" ]; then export REASONING_EFFORT="$host_effort"; fi
        while true; do
            cd "/work$n"
            python watchdog.py || true
            cd /
            while :; do
                chmod -R u+rwX "/work$n" 2>/dev/null || true
                find "/work$n" -mindepth 1 -maxdepth 1 -exec rm -rf {} + 2>/dev/null || true
                seed_workspace "/work$n" && break
                sleep 5
            done
            sleep 5
        done
    ) &
    n=$((n + 1))
done
cd /work
set_primary_model 1
exec python watchdog.py
