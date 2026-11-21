#!/bin/sh
set -eu
here=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
: "${OBSERVER_LAN_IP:?set the local interface address}"
export OBSERVER_FULLCHAIN="${OBSERVER_FULLCHAIN:-$HOME/.config/aurora-observer/tls/fullchain.pem}"
export OBSERVER_PRIVATE_KEY="${OBSERVER_PRIVATE_KEY:-$HOME/.config/aurora-observer/tls/privkey.pem}"
if [ -e "$OBSERVER_FULLCHAIN" ] || [ -e "$OBSERVER_PRIVATE_KEY" ]; then
    test -r "$OBSERVER_FULLCHAIN" && test -r "$OBSERVER_PRIVATE_KEY" || exit 1
    export OBSERVER_PUBLIC_CONFIG="$here/public.caddy.example"
else
    export OBSERVER_PUBLIC_CONFIG="$here/lan-only.caddy"
fi
exec "${CADDY_BIN:-caddy}" run --config "$here/Caddyfile" --adapter caddyfile
