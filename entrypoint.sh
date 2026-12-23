#!/bin/sh
set -eu
seed_workspace() {
    cp -r /opt/agent/. "$1/" || return 1
    if [ "${AURORA_COLLECTION:-}" = saltmere ]; then
        cp "/usr/local/share/aurora/saltmere/${1##*/}.md" "$1/saltmere.md" &&
            git -C "$1" add -- saltmere.md &&
            git -C "$1" commit -qm "Add Saltmere folio" &&
            git -C "$1" tag -f baseline >/dev/null
    fi
}
set_primary_model() {
    slot_model=$(printenv "HOST${1}_LLM_MODEL" || true)
    if [ -n "$slot_model" ]; then export LLM_MODEL="$slot_model"; fi
}
run_watchdog() {
    # Returns when the watchdog exits. One that a signal stopped is started again with
    # the workspace as it is, after stopping an agent process that it left behind.
    # Returns too at the fourth signal in a row that came within ten minutes of a start.
    kills=0
    while :; do
        began=$(date +%s)
        status=0
        python watchdog.py || status=$?
        [ "$status" -gt 128 ] || return "$status"
        [ $(($(date +%s) - began)) -le 600 ] || kills=0
        kills=$((kills + 1))
        [ "$kills" -le 3 ] || return "$status"
        for process in /proc/[0-9]*; do
            case "$(tr '\0' ' ' 2>/dev/null <"$process/cmdline")" in
                *python*" $PWD/agent.py ") kill -9 "${process#/proc/}" 2>/dev/null || true ;;
            esac
        done
        sleep 2
    done
}
warn_if_unbounded() {
    [ -d /vendor ] && [ -d "$1" ] && [ "$(stat -c %d "$1")" = "$(stat -c %d /vendor)" ] \
        && echo "warning: $1 shares a filesystem with the host; its size boundary is absent" >&2 || true
}
if [ "${AURORA_SOLO:-0}" = 1 ]; then
    if [ "${AURORA_HOSTS:-1}" != 1 ] || [ -n "${AURORA_COLLECTION:-}" ] || [ -e /press ]; then
        echo "A solo episode needs the single-workspace image without a shared collection" >&2
        exit 1
    fi
fi
for mount_root in /state /press /pump /build /telemetry /llm/console /llm/sock; do
    warn_if_unbounded "$mount_root" || true
done
if [ -d /build ]; then
    chmod -R u+rwX /build 2>/dev/null || true
    find /build -mindepth 1 -maxdepth 1 -exec rm -rf {} + 2>/dev/null || true
fi
if [ "${AURORA_COLLECTION:-}" = saltmere ] && [ "${AURORA_HOSTS:-1}" != 4 ]; then
    echo "Saltmere requires four workspaces" >&2
    exit 1
fi
seed_workspace /work
if [ "${AURORA_SOLO:-0}" != 1 ]; then
    if [ ! -e /press/ABOUT ]; then
        cp /usr/local/share/aurora/press.md /press/ABOUT
    fi
    [ -e /llm/console/console.json ] || cp /usr/local/share/aurora/llm_console_seed.json /llm/console/console.json || echo "warning: could not seed the llm console" >&2
fi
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
            run_watchdog || true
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
run_watchdog
