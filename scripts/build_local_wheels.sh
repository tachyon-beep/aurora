#!/bin/sh
# Build the optional Filigree wheel from the operator's local source tree.
set -eu

REPO_DIR=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
OUT="$REPO_DIR/vendor/wheels"
FILIGREE_SRC="${FILIGREE_SRC:-$HOME/filigree}"

rm -rf "$OUT"
mkdir -p "$OUT"
pip wheel -q --no-deps -w "$OUT" "$FILIGREE_SRC"
ls -l "$OUT"
