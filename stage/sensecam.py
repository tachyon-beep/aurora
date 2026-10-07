"""Read-only view over the sense service's frame ring for the stream page.

The ring is a set of digit-named feed directories under the sense mount, each
holding numbered .jpg slot files. Dot-prefixed names are the capture service's
short-lived temporaries and are never treated as frames. Every path handed
back resolves through data.contained_file, so a link out of the mount is
rejected before anything is read.
"""

import json
import os
import re

from stage import data

FRESH_SECONDS = 2700
FRAME_MAX_BYTES = 2_000_000
STATUS_MAX_BYTES = 65_536
STATUS_STATES = ("active", "inactive")
STATUS_KINDS = ("camera", "search")
STATUS_WORD_SOURCES = ("console", "default")
STATUS_RESULTS = ("snapped", "no live result", "refused", "failed")
SEARCH_CAP = 200
VIDEO_ID_PATTERN = re.compile(r"[A-Za-z0-9_-]{11}")

# A copy of the vocabulary sense.validated_feed_dir writes. The capture
# service and the stage are separate images and share no import, so the
# pattern is duplicated here rather than reached for; a test binds the two,
# because widening one side alone strands frames the other never serves.
# str.isdigit is not equivalent: it also admits non-ASCII digits.
FEED_DIR_PATTERN = re.compile(r"[0-9]+")


def _feed_names(sense_dir):
    """The numeral-named child directories of sense_dir, from its own listing."""
    try:
        listing = os.listdir(sense_dir)
    except OSError:
        return []
    feeds = []
    for name in sorted(listing):
        if FEED_DIR_PATTERN.fullmatch(name) is None:
            continue
        full = os.path.join(sense_dir, name)
        if os.path.isdir(full) and not os.path.islink(full):
            feeds.append(name)
    return feeds


def _is_frame_name(name):
    """Whether a listed name is a finished frame rather than a temporary."""
    return name.endswith(".jpg") and not name.startswith(".")


def frame_bytes_path(sense_dir, feed, name):
    """A servable path for one frame, or None.

    Both segments are matched against directory listings before any path is
    joined, so a request string never reaches the filesystem; the joined path
    still resolves through contained_file, and the size is capped.

    This is a pre-filter, not the boundary. The caller serves the frame through
    a descriptor opened by data.open_contained, which repeats the containment,
    regular-file and size tests against the object it actually holds, so a name
    swapped between this check and that open changes nothing.
    """
    if feed not in _feed_names(sense_dir):
        return None
    feed_dir = os.path.join(sense_dir, feed)
    try:
        names = os.listdir(feed_dir)
    except OSError:
        return None
    if not _is_frame_name(name) or name not in names:
        return None
    target = data.contained_file(sense_dir, os.path.join(feed_dir, name))
    if target is None:
        return None
    try:
        if os.path.getsize(target) > FRAME_MAX_BYTES:
            return None
    except OSError:
        return None
    return target


def _newest_in_feed(sense_dir, feed):
    """The newest frame in one feed directory, or None."""
    feed_dir = os.path.join(sense_dir, feed)
    try:
        names = os.listdir(feed_dir)
    except OSError:
        return None
    best = None
    for name in names:
        if not _is_frame_name(name):
            continue
        target = data.contained_file(sense_dir, os.path.join(feed_dir, name))
        if target is None:
            continue
        try:
            mtime = os.path.getmtime(target)
        except OSError:
            continue
        if best is None or mtime > best[1]:
            best = (name, mtime)
    if best is None:
        return None
    return {"name": best[0], "captured_epoch": best[1]}


def newest_frames(sense_dir):
    """The newest frame in every feed directory, keyed by feed name.

    No freshness bound: the senses page shows a stale feed as stale rather
    than dropping it, so the caller gets every feed's last capture and its
    age, and decides how to present it.
    """
    out = {}
    for feed in _feed_names(sense_dir):
        newest = _newest_in_feed(sense_dir, feed)
        if newest is not None:
            out[feed] = newest
    return out


def feed_status(sense_dir):
    """The capture service's per-feed status, validated field by field.

    status.json carries a closed vocabulary ({feed: {"state", "lively", "kind"}},
    and for the search slot "search", "word_source", "video_id", "result"),
    but the mount is treated as untrusted anyway: the file is size-capped,
    feed names must match the ring's own pattern, and each field is kept
    only in its published shape — anything else becomes None or is dropped.
    """
    handle = data.open_contained(sense_dir, os.path.join(sense_dir, "status.json"))
    if handle is None:
        return {}
    try:
        with handle:
            body = handle.read(STATUS_MAX_BYTES + 1)
        if len(body) > STATUS_MAX_BYTES:
            return {}
        raw = json.loads(body.decode("utf-8"))
    except (OSError, ValueError, UnicodeDecodeError, RecursionError):
        return {}
    if not isinstance(raw, dict):
        return {}
    out = {}
    for feed, entry in raw.items():
        if not isinstance(feed, str) or FEED_DIR_PATTERN.fullmatch(feed) is None:
            continue
        if not isinstance(entry, dict):
            continue
        state = entry.get("state")
        if state not in STATUS_STATES:
            state = None
        lively = entry.get("lively")
        if isinstance(lively, bool) or not isinstance(lively, (int, float)):
            lively = None
        kind = entry.get("kind")
        if kind not in STATUS_KINDS:
            kind = None
        row = {"state": state, "lively": lively, "kind": kind}
        if kind == "search":
            search = entry.get("search")
            if not isinstance(search, str) or len(search) > SEARCH_CAP:
                search = None
            word_source = entry.get("word_source")
            if word_source not in STATUS_WORD_SOURCES:
                word_source = None
            video_id = entry.get("video_id")
            if not isinstance(video_id, str) or VIDEO_ID_PATTERN.fullmatch(video_id) is None:
                video_id = None
            result = entry.get("result")
            if result not in STATUS_RESULTS:
                result = None
            row.update(
                {
                    "search": search,
                    "word_source": word_source,
                    "video_id": video_id,
                    "result": result,
                }
            )
        out[feed] = row
    return out


def search_feeds(status):
    """The feed names a validated status marks as the search slot."""
    return {feed for feed, entry in status.items() if entry.get("kind") == "search"}


def camera_feeds(status):
    """The feed names a validated status marks as fixed cameras.

    The stream port shows only these: a feed whose status is missing,
    unreadable or of any other kind is not listed.
    """
    return {feed for feed, entry in status.items() if entry.get("kind") == "camera"}
