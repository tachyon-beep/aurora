#!/bin/sh
# Prepare every host artifact the documented build and startup path needs: the
# bounded volume images, the sense directory, the vendor assets, the garden, the
# console seed and the compose override. Safe to rerun: an existing image is
# never reformatted, complete vendor assets are retained, and the generated
# files are replaced atomically.
#
# A volume helper that exits 2 has printed steps for the operator, most of them
# needing root. They are collected into one block, printed after every other
# step has run, followed by the /etc/fstab lines, and the script exits 2. Any
# other failure is fatal: the script prints the block collected so far and
# exits 1 at once. When nothing remains for the operator, volume_images.py
# check decides the exit status: 0 when every image is ready, 1 otherwise.
set -u

REPO_DIR=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
# External runs already have ordinary directories at the image mountpoints.
# Do not allocate loop images or rebuild the offline libraries for them.
if printf '%s\n' "${COMPOSE_FILE:-}" | grep -Fq 'docker-compose.external-storage.yml' ||
    { [ -f "$REPO_DIR/.env" ] &&
      grep -Eq '^[[:space:]]*(export[[:space:]]+)?COMPOSE_FILE=.*docker-compose\.external-storage\.yml' "$REPO_DIR/.env"; }; then
    echo "External storage selected. Use scripts/prepare_external_storage.py once for a fresh run." >&2
    exit 1
fi
REGISTRY="$REPO_DIR/volumes/vendor/registry"
LISP_BUNDLE="$REPO_DIR/volumes/vendor/lisp/bundle.lisp"
MODEL_WEIGHTS="$REPO_DIR/volumes/vendor/models/potion-base-8m/model.safetensors"
MODEL_TOKENIZER="$REPO_DIR/volumes/vendor/models/potion-base-8m/tokenizer.json"
MODEL_CONFIG="$REPO_DIR/volumes/vendor/models/potion-base-8m/config.json"

if [ -x "$REPO_DIR/.venv/bin/python" ]; then
    PYTHON="$REPO_DIR/.venv/bin/python"
else
    PYTHON=python3
fi
VOLUMES="$REPO_DIR/scripts/volume_images.py"

WORK=$(mktemp -d) || exit 1
trap 'rm -rf "$WORK"' EXIT
BLOCK="$WORK/block"
: >"$BLOCK"

print_block() {
    if [ -s "$BLOCK" ]; then
        echo
        echo "steps for the operator; run them, then rerun this script:"
        cat "$BLOCK"
    fi
}

fatal() {
    echo "prepare_host.sh: $*" >&2
    print_block
    exit 1
}

# Run one volume helper. Exit 0 shows its output; exit 2 adds its output to the
# operator's block; any other status is fatal.
volume_helper() {
    label=$1
    shift
    "$@" </dev/null >"$WORK/out" 2>&1
    status=$?
    case $status in
        0)
            cat "$WORK/out"
            ;;
        2)
            {
                echo "# $label"
                cat "$WORK/out"
            } >>"$BLOCK"
            echo "$label: steps added for the operator"
            ;;
        *)
            cat "$WORK/out" >&2
            fatal "$label failed with exit status $status"
            ;;
    esac
}

vendor_ready() {
    [ -d "$REGISTRY" ] \
        && find "$REGISTRY" -maxdepth 1 -type f -name '*.crate' -print -quit | grep -q . \
        && [ -s "$LISP_BUNDLE" ] \
        && [ -s "$MODEL_WEIGHTS" ] \
        && [ -s "$MODEL_TOKENIZER" ] \
        && [ -s "$MODEL_CONFIG" ]
}

"$PYTHON" "$VOLUMES" plan || fatal "the volume plan failed; no image was created"
"$PYTHON" "$VOLUMES" list >"$WORK/list" || fatal "the volume list failed"

# Every image is created before the garden is built, so the garden states the
# size of the real build image.
BUILD_IMG=
BUILD_SIZE=
while read -r name size img mnt; do
    volume_helper "$name" sh "$REPO_DIR/scripts/create_volume_image.sh" "$name" "$size" "$img" "$mnt"
    if [ "$name" = build ]; then
        BUILD_IMG=$img
        BUILD_SIZE=$size
    fi
done <"$WORK/list"
[ -n "$BUILD_IMG" ] || fatal "the volume list names no build image"

ROOT=$("$PYTHON" "$VOLUMES" root) || fatal "the volume root could not be resolved"
for dir in sense diode_camera diode_video diode_call video_call; do
    volume_helper "$dir" env AURORA_SENSE_DIR="$ROOT/$dir" sh "$REPO_DIR/scripts/create_sense_volume.sh"
done

if vendor_ready; then
    echo "vendor assets ready: $REPO_DIR/volumes/vendor"
else
    sh "$REPO_DIR/scripts/build_vendor.sh" || fatal "the vendor step failed"
fi

AURORA_BUILD_IMG=$BUILD_IMG AURORA_BUILD_SIZE=$BUILD_SIZE \
    "$PYTHON" "$REPO_DIR/scripts/build_garden.py" || fatal "the garden step failed"
"$PYTHON" "$REPO_DIR/scripts/build_console_seed.py" || fatal "the console seed step failed"
"$PYTHON" "$REPO_DIR/scripts/build_compose.py" || fatal "the compose override step failed"

"$PYTHON" "$REPO_DIR/scripts/prepare_observer.py" || fatal "the observer step failed"

FSTAB=$("$PYTHON" "$VOLUMES" fstab) || fatal "the fstab lines could not be listed"
print_block
echo
echo "/etc/fstab lines that mount the images at boot:"
echo "$FSTAB"
if [ -s "$BLOCK" ]; then
    exit 2
fi

echo
"$PYTHON" "$VOLUMES" check || exit 1
exit 0
