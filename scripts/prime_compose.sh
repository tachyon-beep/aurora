#!/bin/sh
# Give the fork its own project/configuration, without inherited provider keys.
set -eu
cd "$(dirname "$0")/.."
config=prime.env.example
if [ -f prime.env ]; then config=prime.env; fi
exec env -i PATH="$PATH" HOME="$HOME" \
    docker compose --project-name aurora_prime --env-file "$config" \
    -f docker-compose.yml -f docker-compose.override.yml \
    -f compose.codex.yml -f compose.prime.generated.yml "$@"
