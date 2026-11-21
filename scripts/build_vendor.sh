#!/bin/sh
# Build the offline package ecosystems served read-only to the agent at
# /vendor: a Rust local registry (index + .crate files) and a Quicklisp
# bundle (self-contained, loads through its own bundled ASDF setup).
#
# The lockfile is resolved by cargo 1.85 (the agent-side toolchain) so the
# MSRV-aware resolver picks versions the agent's compiler can build. The
# registry is then synced by cargo-local-registry inside rust:latest, which
# the tool needs to compile; the registry it produces has no such need.
set -eu

REPO_DIR=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
OUT="$REPO_DIR/volumes/vendor"
CACHE="$REPO_DIR/volumes/.vendor-cache"
LISP_SYSTEMS='"alexandria" "serapeum" "bordeaux-threads" "lparallel"
  "cl-ppcre" "iterate" "esrap" "trivia" "closer-mop" "usocket" "yason"
  "jsown" "fset" "local-time" "str" "fiveam" "cffi" "hunchentoot" "slynk"
  "sqlite"'

mkdir -p "$OUT" "$CACHE/cargo-home" "$CACHE/registry-tool"
STAGED=$(mktemp -d "$REPO_DIR/volumes/.vendor-build.XXXXXX")
chmod 0755 "$STAGED"
# Container-owned files need the same Docker user mapping for cleanup.
trap 'docker run --rm -v "$STAGED":/staged debian:trixie-slim find /staged -mindepth 1 -delete && rmdir "$STAGED"' EXIT

KITCHEN="$STAGED/kitchen"
cp -R "$REPO_DIR/vendor/kitchen" "$KITCHEN"

echo "== rust: resolving kitchen lockfile with cargo 1.85"
docker run --rm -v "$KITCHEN":/kitchen -v "$CACHE/cargo-home":/cargo-home \
    -e CARGO_HOME=/cargo-home -w /kitchen rust:1.85-slim \
    cargo generate-lockfile

echo "== rust: syncing local registry"
docker run --rm -v "$KITCHEN":/kitchen -v "$STAGED":/out \
    -v "$CACHE/registry-tool":/cargo-home -e CARGO_HOME=/cargo-home \
    -w /kitchen rust:latest sh -ec '
        command -v cargo-local-registry >/dev/null 2>&1 \
            || cargo install -q --locked cargo-local-registry
        export PATH="$CARGO_HOME/bin:$PATH"
        cargo local-registry --sync Cargo.lock /out/registry
        test -d /out/registry/index'
set -- "$STAGED"/registry/*.crate
[ -s "$1" ]
find "$STAGED/registry/index" -type f -print -quit | grep -q .

echo "== lisp: building quicklisp bundle"
docker run --rm -v "$STAGED":/out debian:trixie-slim sh -ec "
    apt-get update -qq >/dev/null
    DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends \
        sbcl curl ca-certificates >/dev/null
    curl -fsS -o /tmp/quicklisp.lisp https://beta.quicklisp.org/quicklisp.lisp
    sbcl --non-interactive --no-userinit \
        --load /tmp/quicklisp.lisp \
        --eval '(quicklisp-quickstart:install :path \"/tmp/ql/\")' \
        --eval '(ql:bundle-systems (list $LISP_SYSTEMS) :to \"/out/lisp/\")'
    test -s /out/lisp/bundle.lisp"

echo "== embeddings: static sentence embedding model"
MODEL_DIR="$STAGED/models/potion-base-8m"
mkdir -p "$MODEL_DIR"
for f in model.safetensors tokenizer.json config.json; do
    curl -fsSL --retry 3 -o "$MODEL_DIR/$f" \
        "https://huggingface.co/minishlab/potion-base-8M/resolve/main/$f"
    test -s "$MODEL_DIR/$f"
done

# Keep the vendor bind mount and any operator-added assets. Publish each
# independent ecosystem with a single rename on its Linux filesystem.
for component in registry lisp models/potion-base-8m; do
    python3 "$REPO_DIR/scripts/publish_directory.py" "$STAGED/$component" "$OUT/$component"
done

# Record the dependency resolution only after its assets have been published.
python3 - "$KITCHEN/Cargo.lock" "$REPO_DIR/vendor/kitchen/Cargo.lock" <<'PYTHON'
import os
import shutil
import sys
import tempfile
from pathlib import Path

source, destination = map(Path, sys.argv[1:])
with tempfile.TemporaryDirectory(dir=destination.parent) as temporary:
    staged = Path(temporary) / "Cargo.lock"
    shutil.copyfile(source, staged)
    staged.chmod(0o644)
    os.replace(staged, destination)
PYTHON

echo "== done: $OUT"
du -sh "$OUT"/registry "$OUT"/lisp "$OUT"/models
