#!/bin/sh
# Provision only this fork's bounded source/build artifacts, using its own config.
set -eu
root=$(cd "$(dirname "$0")/.." && pwd -P)
config="$root/prime.env.example"
if [ -f "$root/prime.env" ]; then config="$root/prime.env"; fi
exec env -i PATH="$PATH" HOME="$HOME" \
    AURORA_PRIME_ENV_FILE="$config" sh "$root/scripts/prepare_host.sh"
