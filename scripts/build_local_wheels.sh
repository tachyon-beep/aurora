#!/bin/sh
# Build the filigree wheel from the operator's local source tree into
# vendor/wheels/, where the agent Dockerfile installs it ahead of
# requirements-agent.txt. The local tree carries fixes not yet on PyPI.
set -eu

REPO_DIR=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
OUT="$REPO_DIR/vendor/wheels"
FILIGREE_SRC="${FILIGREE_SRC:-$HOME/filigree}"

rm -rf "$OUT"
mkdir -p "$OUT"
pip wheel -q --no-deps -w "$OUT" "$FILIGREE_SRC"
ls -l "$OUT"
