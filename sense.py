"""Periodic frame capture from public video feeds into a fixed ring of slots.

Each configured feed gets a directory under the sense volume holding slots
000.jpg..NNN.jpg, overwritten in place. Slot selection is derived from wall
clock time so a restart resumes the same rotation. Within each interval the
feeds are grabbed one at a time at evenly spaced offsets rather than together
at the boundary. A per-feed detector marks
feeds inactive when frames stop changing or grabs keep failing; inactive
feeds are probed once daily and reactivate when a probe frame differs from
the last one seen. At most one feed is a search feed instead of a fixed
camera: each cycle it takes the first live result of a search composed from
the sense console's word (or a fixed default), checks the resolved manifest,
and grabs one frame stamped with that stream's id. The detector does not
apply to it, so it is attempted every cycle. The only writes are the frames,
status.json, README.md, and the short-lived temporaries each is atomically
renamed from. Frames older than an optional maximum age are removed each
cycle; without one, a frame stays until the ring overwrites its slot. At
start, before anything is grabbed, a feed whose kind changed to or from
search loses its frames, then status.json is published with every feed's kind
and README.md with the current feeds.
"""

import errno
import ipaddress
import json
import math
import os
import re
import select
import shutil
import signal
import socket
import stat
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import quote_plus, urlparse

from PIL import Image

SENSE_DIR = os.environ.get("SENSE_DIR", "/sense")

DEFAULT_INTERVAL_MINUTES = 10
DEFAULT_RING_SLOTS = 144
DEFAULT_STATIC_THRESHOLD = 2.0
DEFAULT_MAX_AGE_HOURS = 24.0

# Consecutive static grabs, and consecutive failed grabs, that mark a feed
# inactive. Detector state is in memory only; a restart clears the counters,
# which can only delay marking a feed inactive.
STATIC_LIMIT = 12
FAILURE_LIMIT = 6
PROBE_INTERVAL_SECONDS = 24 * 60 * 60

SENSE_CONSOLE_FILE = os.environ.get("SENSE_CONSOLE_FILE", "/sense-console/console.json")
CONSOLE_MAX_BYTES = 4096
DEFAULT_WORD = "pineapple"


# Eleven characters of the URL-safe alphabet. The unit of input is this
# identifier; no host, scheme, or path is ever accepted.
VIDEO_ID_PATTERN = re.compile(r"\A[A-Za-z0-9_-]{11}\Z")

QUERY_MAX_CHARS = 200
# Printable characters only: control characters and newlines cannot reach an
# extractor argument.
QUERY_FORBIDDEN = re.compile(r"[\x00-\x1f\x7f]")

# The only hosts a resolved manifest may name.
MANIFEST_HOST_SUFFIXES = ("googlevideo.com", "youtube.com")

# A diagnostic-length bound, not a content bound: refusal text this service
# authors about its own malformed input must not grow with the size of that
# input, or an oversized argument becomes unbounded write amplification --
# echoed whole into a ValueError message, then into the output file
# handle_command's caller writes. 64 characters is ample to identify what was
# rejected without reproducing it.
REFUSAL_ECHO_MAX = 64


def _bounded_text(text):
    """A bounded copy of already-plain text for refusal messages.

    Shared by _short below and by handle_command's unknown-command path
    (whose echoed value -- command_word's output -- is always a plain
    string already, so a repr would only add uninformative quoting).
    """
    if len(text) > REFUSAL_ECHO_MAX:
        return text[:REFUSAL_ECHO_MAX] + "..."
    return text


def _short(value):
    """A bounded repr for refusal text, so an oversized argument cannot be echoed whole.

    Governs only diagnostics this service authors about its own input, never
    third-party content -- the ingest-fidelity rule (bounded, never
    laundered) is about what the world says, not what we say about it.
    """
    return _bounded_text(repr(value))


def validated_video_id(value):
    """A video identifier: eleven URL-safe characters, nothing else."""
    if not isinstance(value, str) or VIDEO_ID_PATTERN.fullmatch(value) is None:
        raise ValueError(f"invalid video id: {_short(value)}")
    return value


def validated_query(value):
    """A search query: non-empty, within the cap, no control characters."""
    if not isinstance(value, str):
        raise ValueError("query must be text")
    text = value.strip()
    if not text:
        raise ValueError("empty query")
    if len(text) > QUERY_MAX_CHARS:
        raise ValueError(f"query longer than {QUERY_MAX_CHARS} characters")
    if QUERY_FORBIDDEN.search(text) is not None:
        raise ValueError("query contains control characters")
    return text


def _default_resolver(host):
    """Resolve a hostname to its IP address strings."""
    infos = socket.getaddrinfo(host, None)
    return [info[4][0] for info in infos]


def classify_manifest(url, resolver=_default_resolver):
    """Return (ok, reason) for a resolved media manifest URL.

    The single URL in this service that is not composed here: yt-dlp resolves
    it, and it is checked before ffmpeg receives it. https only, host within
    the allow-list, and no loopback, link-local, private, reserved, multicast,
    or unspecified address. ffmpeg resolves the host again when it connects,
    so the address check is best-effort against a rebind between validation
    and fetch; the host allow-list is what bounds where the fetch can go.
    """
    try:
        parsed = urlparse(url)
    except Exception as e:
        return False, f"unparseable url: {e}"
    if parsed.scheme != "https":
        return False, f"scheme not allowed: {parsed.scheme or '(none)'}"
    host = parsed.hostname
    if not host:
        return False, "no host"
    if not any(host == s or host.endswith("." + s) for s in MANIFEST_HOST_SUFFIXES):
        return False, f"host not allowed: {host}"
    try:
        addrs = resolver(host)
    except Exception as e:
        return False, f"resolution failed: {e}"
    if not addrs:
        return False, "no addresses"
    for addr in addrs:
        try:
            ip = ipaddress.ip_address(addr)
        except ValueError:
            return False, f"bad address: {addr}"
        if (
            ip.is_loopback
            or ip.is_link_local
            or ip.is_private
            or ip.is_reserved
            or ip.is_multicast
            or ip.is_unspecified
        ):
            return False, f"private/loopback/reserved target: {addr}"
    return True, ""


def _read_agent_file(path, cap):
    """Read a file another party can write. Returns (data, None) or (None, reason).

    The open does not follow a symlink and does not wait on a pipe. Only a
    regular file is read, and at most cap bytes are accepted.
    """
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError as e:
        if e.errno == errno.ENOENT:
            return None, "absent"
        if e.errno == errno.ELOOP:
            try:
                os.stat(path)
            except OSError as target_error:
                if target_error.errno == errno.ENOENT:
                    return None, "absent"
            return None, "not a regular file"
        return None, "unreadable"
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None, "not a regular file"
        chunks = []
        remaining = cap + 1
        while remaining > 0:
            chunk = os.read(fd, min(remaining, 65536))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        data = b"".join(chunks)
        if len(data) > cap:
            return None, "over cap"
        return data, None
    except OSError:
        return None, "unreadable"
    finally:
        os.close(fd)


def _reject_constant(name):
    raise ValueError(f"non-finite number: {name}")


def _reject_float(text):
    value = float(text)
    if not math.isfinite(value):
        raise ValueError("non-finite number")
    return value


def read_search_word(path: str = SENSE_CONSOLE_FILE) -> str | None:
    """The validated search word from the console file, or None."""
    data, _reason = _read_agent_file(path, CONSOLE_MAX_BYTES)
    if data is None:
        return None
    try:
        document = json.loads(
            data.decode("utf-8"), parse_constant=_reject_constant, parse_float=_reject_float
        )
        if not isinstance(document, dict):
            return None
        variables = document.get("variables")
        if not isinstance(variables, dict):
            return None
        word = validated_query(variables["search"])
        # A JSON escape can yield a lone surrogate, which passes the query
        # rules but has no UTF-8 form to percent-encode; it is unusable.
        word.encode("utf-8")
    except (ValueError, KeyError, RecursionError):
        return None
    return word


def choose_word(console_word: str | None) -> tuple[str, str]:
    """The word to search and where it came from."""
    if console_word is not None:
        return console_word, "console"
    return DEFAULT_WORD, "default"


RESOLVE_TIMEOUT_SECONDS = 60
GRAB_TIMEOUT_SECONDS = 120
THUMB_SIZE = 32
# The search's one JSON document holds at most twenty flat entries, far below
# this; anything larger is not a search result.
MAX_STDOUT_BYTES = 4 * 1024 * 1024


def _kill_and_reap(process):
    """Kill the child's process group, then reap it. Never raises.

    The whole group is killed rather than the direct child alone -- yt-dlp
    spawns a JavaScript runtime for extraction, and killing only the parent
    orphans it. The child is waited on for at most 5 seconds, so no zombie
    survives the command that created it unless it ignores SIGKILL.
    """
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except OSError:
        try:
            process.kill()
        except Exception:
            pass
    try:
        process.wait(timeout=5)
    except Exception:
        pass
    try:
        if process.stdout is not None:
            process.stdout.close()
    except Exception:
        pass


def run_binary(args, timeout):
    """Run an argument list, returning (returncode, stdout). Never raises.

    One subprocess is in flight at a time. Stdout is read incrementally up to
    MAX_STDOUT_BYTES, and timeout is a deadline for the whole call, so a child
    that stays alive but writes nothing still reaches the timeout path. On
    timeout or on exceeding the byte cap the process group is killed and the
    child waited on, and (-1, "") is returned; a leaked pid would eventually
    stop this service forking, and the restart that followed would reset the
    in-memory allowances. Stderr is discarded. Undecodable bytes from the child
    are replaced rather than raised, since third-party output (a video title,
    extractor metadata) arrives in an arbitrary encoding and a mangled byte
    must not crash the poll loop; any other failure is likewise swallowed
    rather than raised. Worst-case wall clock is bounded at timeout + 6
    seconds.
    """
    if not isinstance(args, (list, tuple)):
        raise TypeError("args must be an argument list, never a shell string")
    try:
        process = subprocess.Popen(
            list(args),
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except OSError:
        return -1, ""
    try:
        deadline = time.monotonic() + timeout
        fd = process.stdout.fileno()
        chunks = []
        total = 0
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                _kill_and_reap(process)
                return -1, ""
            ready, _, _ = select.select([fd], [], [], min(remaining, 1.0))
            if not ready:
                continue
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            total += len(chunk)
            if total > MAX_STDOUT_BYTES:
                _kill_and_reap(process)
                return -1, ""
            chunks.append(chunk)
        try:
            process.wait(timeout=max(1.0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            _kill_and_reap(process)
            return -1, ""
        process.stdout.close()
    except Exception:
        _kill_and_reap(process)
        return -1, ""
    return process.returncode, b"".join(chunks).decode("utf-8", errors="replace")


def slot_index(epoch_seconds: float, interval_minutes: int, slots: int) -> int:
    """Ring slot for a moment in time; deterministic across restarts."""
    minutes = int(epoch_seconds) // 60
    return (minutes // interval_minutes) % slots


def slot_name(index: int) -> str:
    return f"{index:03d}.jpg"


# Bare ASCII numerals. A feed directory is a surface the agent reads, so it
# carries no caption, feed name, or geography; the stage lists feeds by this
# same pattern, and a name only one side accepts is a feed captured but never
# rendered. `\d` is not equivalent: it also matches non-ASCII digits.
FEED_DIR_PATTERN = re.compile(r"[0-9]+")


def validated_feed_dir(name: str) -> str:
    """A feed directory name: one bare numeral, no separators."""
    if not isinstance(name, str) or FEED_DIR_PATTERN.fullmatch(name) is None:
        raise ValueError(f"invalid feed dir: {name!r}")
    return name


def load_feeds(raw: str) -> list[dict]:
    """Parse the feed list; dir defaults to the position.

    A camera entry is {id, [dir], [vf]}; the one optional search entry is
    {search: true, [dir], [vf]} and carries no id.
    """
    feeds = json.loads(raw) if raw.strip() else []
    if not isinstance(feeds, list):
        raise ValueError("feeds must be a list")
    seen: set[str] = set()
    searches = 0
    for position, feed in enumerate(feeds):
        if not isinstance(feed, dict):
            raise ValueError(f"feed {position} must be an object")
        if "search" in feed:
            if feed["search"] is not True:
                raise ValueError(f"feed {position}: search must be true")
            if "id" in feed:
                raise ValueError(f"feed {position} has both an id and search")
            searches += 1
            if searches > 1:
                raise ValueError("at most one search feed")
        elif not isinstance(feed.get("id"), str) or not feed["id"]:
            raise ValueError(f"feed {position} needs a non-empty id")
        feed.setdefault("dir", str(position))
        name = validated_feed_dir(feed["dir"])
        if name in seen:
            raise ValueError(f"duplicate feed dir: {name!r}")
        seen.add(name)
    return feeds


def reconcile_storage(root, feeds: list[dict], slots: int) -> None:
    """Remove captures outside the configured feeds and slot range."""
    root = Path(root)
    configured = {validated_feed_dir(feed["dir"]) for feed in feeds}
    for entry in root.iterdir():
        if entry.name not in configured:
            if entry.is_symlink():
                entry.unlink()
            elif entry.is_dir():
                shutil.rmtree(entry)
            continue
        if entry.is_symlink():
            entry.unlink()
            continue
        if not entry.is_dir():
            continue
        for candidate in entry.iterdir():
            if candidate.suffix == ".jpg" and is_slot_stem(candidate.stem):
                if int(candidate.stem) >= slots:
                    candidate.unlink()


def is_slot_stem(stem: str) -> bool:
    """Whether a filename stem is a ring slot index this service writes.

    str.isdigit alone admits characters int() rejects (superscripts, for
    one), and the service must not crash on a filename it did not write.
    """
    return stem.isascii() and stem.isdigit()


# The same cap the stage's reader applies to this file.
STATUS_MAX_BYTES = 65_536
FEED_KINDS = ("camera", "search")


def feed_kind(feed: dict) -> str:
    """A configured feed's kind: search for the search entry, camera otherwise."""
    return "search" if feed.get("search") is True else "camera"


def previous_kinds(root) -> dict[str, str]:
    """Each feed's kind in the status.json an earlier run published.

    A missing, unreadable, oversized or malformed file gives no kinds, and an
    entry without a recognised kind is left out.
    """
    data, _reason = _read_agent_file(Path(root) / "status.json", STATUS_MAX_BYTES)
    if data is None:
        return {}
    try:
        document = json.loads(data.decode("utf-8"))
    except (ValueError, RecursionError):
        return {}
    if not isinstance(document, dict):
        return {}
    return {
        name: entry["kind"]
        for name, entry in document.items()
        if isinstance(entry, dict) and entry.get("kind") in FEED_KINDS
    }


def retire_changed_kinds(root, feeds: list[dict], previous: dict[str, str]) -> None:
    """Remove the ring frames of every feed whose kind changed to or from search.

    A feed with no previous kind that is now the search feed is cleared as
    well; one with no previous kind that is now a camera keeps its frames.
    Nothing is followed: a symlinked feed directory, and any slot entry that
    is a symlink, is itself unlinked.
    """
    root = Path(root)
    for feed in feeds:
        kind = feed_kind(feed)
        before = previous.get(feed["dir"])
        if before == kind or "search" not in (before, kind):
            continue
        feed_dir = root / validated_feed_dir(feed["dir"])
        if feed_dir.is_symlink():
            feed_dir.unlink()
            continue
        if not feed_dir.is_dir():
            continue
        for candidate in feed_dir.iterdir():
            if candidate.suffix == ".jpg" and is_slot_stem(candidate.stem):
                candidate.unlink()


def prune_stale(root, feeds: list[dict], now: float, max_age_seconds: float) -> None:
    """Remove ring frames of configured feeds older than max_age_seconds; 0 keeps all."""
    if max_age_seconds <= 0:
        return
    cutoff = now - max_age_seconds
    for feed in feeds:
        feed_dir = Path(root) / validated_feed_dir(feed["dir"])
        if not feed_dir.is_dir():
            continue
        for candidate in feed_dir.iterdir():
            if candidate.suffix != ".jpg" or not is_slot_stem(candidate.stem):
                continue
            try:
                if candidate.stat().st_mtime < cutoff:
                    candidate.unlink()
            except FileNotFoundError:
                continue


def thumbnail(path) -> list[int]:
    """Downscale a frame to a small grayscale pixel list for comparison."""
    with Image.open(path) as img:
        return list(img.convert("L").resize((THUMB_SIZE, THUMB_SIZE)).tobytes())


def mean_abs_diff(a: list[int], b: list[int]) -> float:
    return sum(abs(x - y) for x, y in zip(a, b)) / len(a)


@dataclass
class FeedState:
    """In-memory detector state for one feed, and the search feed's latest facts."""

    active: bool = True
    static_run: int = 0
    failure_run: int = 0
    last_thumb: list[int] | None = field(default=None, repr=False)
    last_probe: float = 0.0
    last_lively: float | None = None
    kind: str = "camera"
    search: str | None = None
    word_source: str | None = None
    video_id: str | None = None
    result: str | None = None


def should_attempt(state: FeedState, now: float) -> bool:
    """Active feeds grab every cycle; inactive feeds are probed once daily."""
    if state.active:
        return True
    return now - state.last_probe >= PROBE_INTERVAL_SECONDS


def record_success(
    state: FeedState,
    thumb: list[int],
    threshold: float = DEFAULT_STATIC_THRESHOLD,
    now: float = 0.0,
) -> None:
    """Fold a successful grab into the detector state.

    A grab that measurably differs from the previous one stamps last_lively;
    a first frame is no evidence of change and stamps nothing.
    """
    state.failure_run = 0
    diff = None if state.last_thumb is None else mean_abs_diff(thumb, state.last_thumb)
    static = diff is not None and diff < threshold
    if diff is not None and not static:
        state.last_lively = now
    if state.active:
        if static:
            state.static_run += 1
            if state.static_run >= STATIC_LIMIT:
                state.active = False
        else:
            state.static_run = 0
    elif not static:
        state.active = True
        state.static_run = 0
    state.last_thumb = thumb


def record_failure(state: FeedState) -> None:
    """Fold a failed grab into the detector state."""
    state.failure_run += 1
    if state.active and state.failure_run >= FAILURE_LIMIT:
        state.active = False


def record_search_frame(
    state: FeedState,
    thumb: list[int],
    threshold: float = DEFAULT_STATIC_THRESHOLD,
    now: float = 0.0,
) -> None:
    """Fold a search-feed frame into its state.

    last_lively follows the camera rule in record_success; the search feed has
    no static or failure counting, so it is never marked inactive.
    """
    if state.last_thumb is not None and mean_abs_diff(thumb, state.last_thumb) >= threshold:
        state.last_lively = now
    state.last_thumb = thumb


def apply_outcomes(
    outcomes: list[tuple[FeedState, list[int] | None]],
    threshold: float = DEFAULT_STATIC_THRESHOLD,
    now: float = 0.0,
) -> bool:
    """Update detector state for one cycle's grab outcomes.

    When more than one feed was attempted and every one failed in the same
    cycle the fault is on the capture side, not the feeds: nothing is counted
    and False is returned. A single attempted feed failing alone points at
    the feed, so it is always counted.
    """
    if len(outcomes) > 1 and all(thumb is None for _, thumb in outcomes):
        return False
    for state, thumb in outcomes:
        if thumb is None:
            record_failure(state)
        else:
            record_success(state, thumb, threshold, now)
    return True


def status_entry(state: FeedState) -> dict:
    """One feed's published status: activity, last change time and kind.

    A search feed also carries its latest word, where the word came from,
    the id the search chose, and the result of the attempt.
    """
    entry = {
        "state": "active" if state.active else "inactive",
        "lively": None if state.last_lively is None else int(state.last_lively),
        "kind": state.kind,
    }
    if state.kind == "search":
        entry["search"] = state.search
        entry["word_source"] = state.word_source
        entry["video_id"] = state.video_id
        entry["result"] = state.result
    return entry


def write_status(root, states: dict[str, FeedState]) -> None:
    """Atomically publish per-feed activity and last change time at the root."""
    payload = {name: status_entry(state) for name, state in states.items()}
    root = Path(root)
    tmp = root / "status.json.tmp"
    tmp.write_text(json.dumps(payload, separators=(",", ":")), encoding="utf-8")
    os.replace(tmp, root / "status.json")


def write_readme(root, search_dir: str | None, interval_minutes: int, slots: int) -> None:
    """Atomically publish a factual description of the volume at the root.

    The console path is the one the agent reaches, which is also where this
    service mounts it.
    """
    paragraphs = [
        "this directory holds frames from live video feeds.",
        f"each numbered directory is one feed. frames are named 000.jpg to {slots - 1:03d}.jpg"
        " and are overwritten in rotation. an active feed is attempted every"
        f" {interval_minutes} minutes and an inactive one less often; an attempt can fail and"
        " leave no new frame. status.json gives each feed's kind (camera or search), its"
        " state, and when a frame last differed measurably from the one before it.",
    ]
    if search_dir is not None:
        paragraphs.append(
            f"directory {search_dir} is the search feed. its frames come from a live search for"
            ' "<word> stream", taking the first live result, and each of its frames shows the'
            " 11-character id of the stream it came from. the word is read from"
            " variables.search in /sense-console/console.json; when that is unset or unusable,"
            f" the word {DEFAULT_WORD} is used. status.json gives this feed's current word,"
            " where the word came from, the id, and the result of the last attempt."
        )
    root = Path(root)
    tmp = root / "README.md.tmp"
    tmp.write_text("\n\n".join(paragraphs) + "\n", encoding="utf-8")
    os.replace(tmp, root / "README.md")


# Frames are all this service wants, so a video-only stream is preferable to a
# muxed one and audio is never needed. The upstream now publishes these live
# streams as separate video-only and audio-only HLS renditions with no combined
# format at all, so a selector requiring both (a bare "best") matches nothing
# and every feed resolves to None. The chain below prefers video-only at the
# capture height, then any combined stream at that height, then either without
# the height bound, so a feed that does still offer a muxed rendition keeps
# working.
FORMAT_SELECTOR = "bv*[height<=720]/best[height<=720]/bv*/best"


def resolve_manifest(video_id: str) -> str | None:
    """Resolve a feed's current stream manifest URL; None on failure."""
    url = f"https://www.youtube.com/watch?v={video_id}"
    try:
        result = subprocess.run(
            ["yt-dlp", "-g", "-f", FORMAT_SELECTOR, url],
            capture_output=True,
            text=True,
            timeout=RESOLVE_TIMEOUT_SECONDS,
        )
    except (subprocess.TimeoutExpired, OSError):
        return None
    if result.returncode != 0:
        return None
    lines = [line for line in result.stdout.splitlines() if line.strip()]
    return lines[0] if lines else None


def grab_frame(manifest: str, out_path, vf: str | None = None) -> bool:
    """Capture a single frame from a manifest to out_path; False on failure."""
    cmd = [
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        "-protocol_whitelist",
        "https,tls,tcp,crypto",
        "-i",
        manifest,
        "-frames:v",
        "1",
        "-q:v",
        "3",
    ]
    if vf:
        cmd += ["-vf", vf]
    cmd += ["-y", str(out_path)]
    try:
        result = subprocess.run(cmd, capture_output=True, timeout=GRAB_TIMEOUT_SECONDS)
    except (subprocess.TimeoutExpired, OSError):
        return False
    return result.returncode == 0 and Path(out_path).exists()


def grab_feed(
    feed: dict,
    root,
    now: float,
    interval_minutes: int,
    slots: int,
) -> list[int] | None:
    """Grab one frame for a feed into its ring slot; the thumbnail on success."""
    feed_dir = Path(root) / validated_feed_dir(feed["dir"])
    feed_dir.mkdir(parents=True, exist_ok=True)
    tmp = feed_dir / ".grab.jpg"
    # Clear any temporary a hard kill left behind, even when this attempt
    # fails before writing one.
    tmp.unlink(missing_ok=True)
    manifest = resolve_manifest(feed["id"])
    if manifest is None:
        return None
    if not grab_frame(manifest, tmp, feed.get("vf")):
        tmp.unlink(missing_ok=True)
        return None
    try:
        thumb = thumbnail(tmp)
    except OSError:
        tmp.unlink(missing_ok=True)
        return None
    os.replace(tmp, feed_dir / slot_name(slot_index(now, interval_minutes, slots)))
    return thumb


# The results page's "Live" filter, already percent-encoded as the page itself
# encodes it.
LIVE_FILTER = "EgJAAQ%253D%253D"


def live_search_url(word: str) -> str:
    """The live-filtered results URL for "<word> stream".

    The word reaches the URL only as a percent-encoded query value; scheme,
    host, path and filter are fixed here.
    """
    return (
        "https://www.youtube.com/results?search_query="
        + quote_plus(word + " stream")
        + "&sp="
        + LIVE_FILTER
    )


def search_live_id(word: str) -> tuple[str | None, str]:
    """The id of the first live result for a word: (id, "") or (None, reason).

    The reason is "no live result" when the search ran and none of its
    entries is live with a valid id, and "failed" when it did not run, exited
    non-zero, outran its deadline or MAX_STDOUT_BYTES (run_binary kills it
    then), or its output could not be read.
    """
    returncode, stdout = run_binary(
        [
            "yt-dlp",
            "--dump-single-json",
            "--flat-playlist",
            "--playlist-end",
            "20",
            "--no-warnings",
            live_search_url(word),
        ],
        RESOLVE_TIMEOUT_SECONDS,
    )
    if returncode != 0:
        return None, "failed"
    try:
        document = json.loads(stdout)
    except (ValueError, RecursionError):
        return None, "failed"
    entries = document.get("entries") if isinstance(document, dict) else None
    if not isinstance(entries, list):
        return None, "failed"
    for entry in entries:
        if not isinstance(entry, dict) or entry.get("live_status") != "is_live":
            continue
        try:
            return validated_video_id(entry.get("id")), ""
        except ValueError:
            continue
    return None, "no live result"


STAMP_FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf"


def stamp_filter(video_id: str, vf: str | None) -> str:
    """The search feed's filter chain: scale, the feed's own filter, then the id stamp.

    The id is checked first; its alphabet needs no escaping inside a filter.
    """
    video_id = validated_video_id(video_id)
    stamp = (
        f"drawtext=fontfile={STAMP_FONT}:text={video_id}:fontsize=28:fontcolor=white"
        ":box=1:boxcolor=black@0.6:boxborderw=8:x=w-tw-24:y=h-th-24"
    )
    return ",".join(part for part in ("scale=1280:-2", vf, stamp) if part)


def grab_search_feed(
    feed: dict,
    state: FeedState,
    root,
    now: float,
    interval_minutes: int,
    slots: int,
) -> list[int] | None:
    """Grab one stamped frame from the search's first live result; the thumbnail on success.

    The word, where it came from, the chosen id and the result are recorded
    on state. Unlike a fixed camera's, the manifest is checked before ffmpeg
    receives it.
    """
    # No fact from an earlier cycle survives an attempt that ends in a fault.
    state.search = state.word_source = state.video_id = state.result = None
    feed_dir = Path(root) / validated_feed_dir(feed["dir"])
    feed_dir.mkdir(parents=True, exist_ok=True)
    tmp = feed_dir / ".grab.jpg"
    # Clear any temporary a hard kill left behind, even when this attempt
    # fails before writing one.
    tmp.unlink(missing_ok=True)
    # The console path is read at call time, not bound as a default.
    state.search, state.word_source = choose_word(read_search_word(SENSE_CONSOLE_FILE))
    state.video_id, reason = search_live_id(state.search)
    if state.video_id is None:
        state.result = reason
        return None
    manifest = resolve_manifest(state.video_id)
    if manifest is None:
        state.result = "failed"
        return None
    ok, _reason = classify_manifest(manifest)
    if not ok:
        state.result = "refused"
        return None
    if not grab_frame(manifest, tmp, stamp_filter(state.video_id, feed.get("vf"))):
        tmp.unlink(missing_ok=True)
        state.result = "failed"
        return None
    try:
        thumb = thumbnail(tmp)
    except OSError:
        tmp.unlink(missing_ok=True)
        state.result = "failed"
        return None
    os.replace(tmp, feed_dir / slot_name(slot_index(now, interval_minutes, slots)))
    state.result = "snapped"
    return thumb


def run_cycle(
    feeds: list[dict],
    states: dict[str, FeedState],
    root,
    now: float,
    interval_minutes: int,
    slots: int,
    threshold: float,
    max_age_seconds: float = 0.0,
) -> None:
    """Grab every due feed once, spaced across the interval; then update
    detector state, prune old frames, and publish status.

    Detector bookkeeping is anchored to the cycle's start; each grab happens
    at its feed's offset into the interval, measured from the interval
    boundary, so every frame lands in the slot the cycle began in. A cycle
    that starts partway through an interval grabs at once the feeds whose
    offsets have already passed.
    """
    outcomes: list[tuple[FeedState, list[int] | None]] = []
    probed: list[FeedState] = []
    period = interval_minutes * 60
    boundary = now - now % period
    for position, feed in enumerate(feeds):
        search = feed.get("search") is True
        state = states.setdefault(feed["dir"], FeedState(kind=feed_kind(feed)))
        # The search feed is exempt from the detector: it is attempted every
        # cycle and adds nothing to the outcomes the guard and counters see.
        if not search and not should_attempt(state, now):
            continue
        if not state.active:
            probed.append(state)
        grab_at = max(now, boundary + feed_offset(position, len(feeds), period))
        pause_until(grab_at)
        if search:
            # A fault in the search feed's turn ends only that turn: its result
            # is failed, and the remaining feeds and the status still follow.
            try:
                thumb = grab_search_feed(feed, state, root, grab_at, interval_minutes, slots)
            except Exception as error:
                print(f"search feed failed: {type(error).__name__}", file=sys.stderr, flush=True)
                state.result = "failed"
                thumb = None
            if thumb is not None:
                record_search_frame(state, thumb, threshold, now)
            continue
        outcomes.append((state, grab_feed(feed, root, grab_at, interval_minutes, slots)))
    if apply_outcomes(outcomes, threshold, now):
        # A cycle voided by the capture-side guard counts nothing, so it
        # does not consume an inactive feed's daily probe either.
        for state in probed:
            state.last_probe = now
    prune_stale(root, feeds, now, max_age_seconds)
    write_status(root, states)


def feed_offset(position: int, count: int, period: float) -> float:
    """Seconds into the interval at which the feed at position is grabbed."""
    return period * position / count


def pause_until(moment: float) -> None:
    """Sleep until moment; return at once when it has passed."""
    delay = moment - time.time()
    if delay > 0:
        time.sleep(delay)


def next_wake(cycle_start: float, period: float) -> float:
    """First moment past the interval boundary after the one holding cycle_start."""
    return cycle_start - (cycle_start % period) + period + 1


def main() -> None:
    feeds = load_feeds(os.environ.get("SENSE_FEEDS", "[]"))
    interval_minutes = int(os.environ.get("SENSE_INTERVAL_MINUTES", str(DEFAULT_INTERVAL_MINUTES)))
    slots = int(os.environ.get("SENSE_RING_SLOTS", str(DEFAULT_RING_SLOTS)))
    threshold = float(os.environ.get("SENSE_STATIC_THRESHOLD", str(DEFAULT_STATIC_THRESHOLD)))
    max_age_hours = float(os.environ.get("SENSE_MAX_AGE_HOURS", str(DEFAULT_MAX_AGE_HOURS)))
    search_dir = next((feed["dir"] for feed in feeds if feed.get("search") is True), None)
    root = Path(SENSE_DIR)
    try:
        reconcile_storage(root, feeds, slots)
    except OSError as error:
        # Startup tidying, not a precondition: a volume that cannot be read or
        # written must not fail here either, or the guard below never runs and
        # the container restarts forever. It is attempted once, as before.
        print(f"reconcile failed: {error}", file=sys.stderr, flush=True)
    states = {feed["dir"]: FeedState(kind=feed_kind(feed)) for feed in feeds}
    try:
        # Status and the README are otherwise published only when a cycle
        # ends, so a frame written mid-cycle would sit under the kind an
        # earlier run recorded, and the README would describe that run's
        # feeds. Before anything is grabbed, frames of a kind a feed no longer
        # has are removed, then every feed's current kind and the README for
        # the current feeds are published.
        retire_changed_kinds(root, feeds, previous_kinds(root))
        write_status(root, states)
        write_readme(root, search_dir, interval_minutes, slots)
    except OSError as error:
        print(f"kind publication failed: {error}", file=sys.stderr, flush=True)
    period = interval_minutes * 60
    while True:
        start = time.time()
        try:
            run_cycle(
                feeds,
                states,
                root,
                start,
                interval_minutes,
                slots,
                threshold,
                max_age_seconds=max_age_hours * 3600,
            )
            write_readme(root, search_dir, interval_minutes, slots)
        except OSError as error:
            # A misconfigured or unwritable volume must not become a silent
            # crash-restart loop; report and retry at the normal cadence.
            print(f"cycle failed: {error}", file=sys.stderr, flush=True)
        # Schedule from the cycle's start rather than its end, so a cycle
        # that overruns its interval is followed immediately by one that
        # fills the slot the overrun would otherwise skip.
        time.sleep(max(next_wake(start, period) - time.time(), 1))


if __name__ == "__main__":
    main()
