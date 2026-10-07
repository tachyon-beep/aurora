#!/bin/sh
# Create the host directory backing the sense volume with the ownership the
# sense service needs. The service runs as uid 65532 with cap_drop [ALL]; a
# missing bind source would be auto-created by Docker as root-owned, leaving
# the service unable to write and the agent's /sense permanently empty. The
# check reads the directory's owner rather than the caller's uid, so an
# existing directory owned by anyone else is corrected when this runs as root
# and reported with the remediation command otherwise. The sense frames are
# disposable, so a directory whose owner is corrected is emptied first; the
# chown applies to the directory only. Exit 2 means the remediation was
# printed for the operator to run; any other failure exits 1.
set -eu

REPO_DIR=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
DIR="${AURORA_SENSE_DIR:-$REPO_DIR/volumes/sense}"

QDIR="'$(printf '%s' "$DIR" | sed "s/'/'\\\\''/g")'"

if [ -L "$DIR" ]; then
    echo "refusing a symlinked sense directory: $DIR" >&2
    exit 1
fi
mkdir -p "$DIR"
OWNER=$(stat -c %u "$DIR")
if [ "$OWNER" -ne 65532 ]; then
    if [ "$(id -u)" -eq 0 ]; then
        find "$DIR" -mindepth 1 -delete
        chown -h 65532:65532 "$DIR"
    else
        echo "owned by uid $OWNER; the sense service writes as uid 65532. run:" >&2
        if [ -n "$(find "$DIR" -mindepth 1 -print -quit)" ]; then
            echo "  sudo find $QDIR -mindepth 1 -delete" >&2
        fi
        echo "  sudo chown -h 65532:65532 $QDIR" >&2
        exit 2
    fi
fi
echo "sense volume directory ready: $DIR"
