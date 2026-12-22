"""A closed command vocabulary for searching, transcribing, and sampling recorded video.

The agent writes commands to a JSON console on a shared volume; this service
executes them one at a time and writes each result to a file. Input is a video
identifier, an integer offset, or a bounded query -- never a URL. Every upstream
URL is composed here, and the one URL that is not (the media manifest yt-dlp
resolves) is validated before ffmpeg receives it. No credential is present in
this service's environment.
"""

import datetime
import errno
import heapq
import ipaddress
import json
import math
import os
import re
import secrets
import select
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from urllib.parse import urlparse

from PIL import Image

import diode_calls
import media_link

VIDEO_DIR = os.environ.get("VIDEO_DIR", "/video")
CONSOLE_FILE = os.path.join(VIDEO_DIR, "console.json")
STATE_FILE = os.path.join(VIDEO_DIR, "state.json")
HELP_FILE = os.path.join(VIDEO_DIR, "HELP.md")
OUTPUT_DIR = os.path.join(VIDEO_DIR, "output")
STILLS_DIR = os.path.join(VIDEO_DIR, "stills")

POLL_SECONDS = 5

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


def validated_offset(value, duration):
    """An offset in seconds: a non-negative integer, bounded by the duration when one is known."""
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        raise ValueError(f"invalid offset: {_short(value)}")
    try:
        seconds = int(value)
    except (TypeError, ValueError):
        raise ValueError(f"invalid offset: {_short(value)}") from None
    if seconds < 0:
        raise ValueError("offset before the start")
    if duration is not None and seconds > duration:
        raise ValueError("offset past the end")
    return seconds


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


BUDGET_WINDOW = 3600
DEFAULT_VIDEO_LIMIT = 1
DEFAULT_STILL_LIMIT = 20
DEFAULT_TEXT_LIMIT = 20


def check_rate_limit(history, now, limit, window):
    """Token-bucket-ish check. Returns (allowed, history).

    history is a list of prior timestamps, updated in place and returned. Drops
    entries older than window; allows if fewer than limit remain, appending now
    when allowed. Updating in place keeps a stamp recorded for an operation that
    then fails, so a later exception cannot return the allowance.
    """
    recent = [t for t in history if now - t < window]
    if len(recent) >= limit:
        history[:] = recent
        return False, history
    recent.append(now)
    history[:] = recent
    return True, history


def budget_status(history, now, window):
    """Use of an allowance over the window.

    Prunes the history to the window rather than trusting the caller's list, so
    a quiet period lowers the count with no command having run.
    """
    recent = [t for t in history if now - t < window]
    oldest = None
    if recent:
        oldest = max(0, math.ceil(window - (now - min(recent))))
    return {
        "used": len(recent),
        "window_seconds": window,
        "oldest_expires_in_seconds": oldest,
    }


def console_limit(variables, key, default):
    """An hourly limit from the console, or the default when unusable.

    variables normally comes from load_console, which already guarantees a
    dict; a direct caller can still hand this a malformed value (None, a
    list, a bare string), and .get would raise AttributeError rather than
    degrade -- so a non-dict is treated the same as a dict missing the key.
    Infinity and -Infinity are valid JSON as this module's own parser reads
    it (json.load's default allow_nan permits them), and int() raises
    OverflowError for either -- a type distinct from the malformed-string
    and wrong-type cases above. This is read from write_state on every
    cycle regardless of whether any command ran, so left uncaught it would
    end the poll loop from console content alone.
    """
    if not isinstance(variables, dict):
        return default
    try:
        return int(variables.get(key, default))
    except (TypeError, ValueError, OverflowError):
        return default


def env_limit(name, default):
    """An operator ceiling from the environment; not settable from the console."""
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return max(0, int(raw))
    except ValueError:
        return default


def effective_limit(variables, console_key, env_name, default):
    """min(console value, operator ceiling): the console may lower, never raise."""
    ceiling = env_limit(env_name, default)
    return max(0, min(console_limit(variables, console_key, default), ceiling))


def rate_limited_message(kind, limit, history, now, window):
    """The refusal text for an exhausted allowance, carrying the wait when known."""
    text = f"rate limited: at most {limit} {kind} operation(s) per hour"
    seconds = budget_status(history, now, window)["oldest_expires_in_seconds"]
    if seconds is None:
        return text
    return f"{text}; next available in {seconds} seconds"


OUTPUT_NAME_MAX_BYTES = 160
VIDEO_STILL_KEEP = 200
VIDEO_OUTPUT_KEEP = 200


def ensure_dirs():
    """Create the volume's service directories; safe to call on every cycle.

    /video is agent-writable, so a directory this service depends on can be
    replaced with a plain file, a pipe or a symlink to a directory elsewhere
    (os.makedirs(exist_ok=True) accepts the symlink, and would then let every
    later write and prune follow it). An entry that is a symlink or not a
    directory is removed without being followed, and the directory is created
    again. Never raises: a path this cannot (re)create as a directory is left
    as it is, and callers that write into it degrade on their own.
    """
    for path in (OUTPUT_DIR, STILLS_DIR):
        try:
            mode = os.lstat(path).st_mode
        except OSError:
            mode = None
        if mode is not None and (stat.S_ISLNK(mode) or not stat.S_ISDIR(mode)):
            try:
                os.unlink(path)
            except OSError:
                pass
        try:
            os.makedirs(path, exist_ok=True)
        except OSError:
            pass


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


def _open_directory(path):
    """A descriptor for a directory, never following a symlink at path itself."""
    return os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)


def _replace_bytes(path, data):
    """Write data to path through a temporary file and one os.replace.

    A write interrupted partway leaves the existing file as it was, so a
    reader after a crash sees the previous contents rather than a truncated
    file it would have to discard. The containing directory is opened once
    without following a symlink, and the temporary file, the mode lookup and
    the replace all work relative to that descriptor, so a directory swapped
    for a link while this runs is neither written through nor followed. An
    entry at path itself (a link, a pipe) is replaced rather than opened --
    /video is agent-writable, so those are ones the agent can create. A
    symlink's own permission bits are never inherited for the same reason;
    only a regular file's are. The temporary file is removed on failure.
    """
    directory = os.path.dirname(path) or "."
    name = os.path.basename(path)
    dfd = _open_directory(directory)
    try:
        try:
            info = os.lstat(name, dir_fd=dfd)
            mode = stat.S_IMODE(info.st_mode) if stat.S_ISREG(info.st_mode) else 0o644
        except OSError:
            mode = 0o644
        tmp = None
        for _ in range(10):
            candidate = f".{secrets.token_hex(6)}.tmp"
            try:
                fd = os.open(
                    candidate,
                    os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                    0o600,
                    dir_fd=dfd,
                )
            except FileExistsError:
                continue
            tmp = candidate
            break
        if tmp is None:
            raise FileExistsError(errno.EEXIST, "no unused temporary name")
        try:
            try:
                os.fchmod(fd, mode)
                with os.fdopen(fd, "wb") as f:
                    fd = None
                    f.write(data)
            finally:
                if fd is not None:
                    os.close(fd)
            os.replace(tmp, name, src_dir_fd=dfd, dst_dir_fd=dfd)
        finally:
            try:
                os.unlink(tmp, dir_fd=dfd)
            except OSError:
                pass
    finally:
        os.close(dfd)


def _replace_text(path, text):
    """Write text to path as UTF-8 through _replace_bytes.

    Encoding happens before any file is created.
    """
    _replace_bytes(path, text.encode("utf-8"))


def _replace_json(path, data):
    """Write data to path as JSON, through _replace_text's atomic replace.

    Serialising before the temporary file exists means data this cannot
    render raises without leaving one behind.
    """
    _replace_text(path, json.dumps(data, indent=2))


CONSOLE_MAX_BYTES = 64 * 1024


def _read_console():
    """The console's raw object, or {} when it is missing or unusable.

    console.json is agent-writable, so it is read as hostile input: through
    _read_agent_file (no symlink followed, no wait on a pipe, regular files
    only, at most CONSOLE_MAX_BYTES), and parsed with non-finite numbers
    rejected. Deeply nested JSON raises RecursionError, which is treated the
    same as any other unparseable content. This is the poll loop's own entry
    point for that file, so it degrades rather than raises.
    """
    raw, reason = _read_agent_file(CONSOLE_FILE, CONSOLE_MAX_BYTES)
    if reason is not None:
        return {}
    try:
        data = json.loads(
            raw.decode("utf-8"), parse_constant=_reject_constant, parse_float=_reject_float
        )
    except (ValueError, RecursionError, OverflowError):
        return {}
    return data if isinstance(data, dict) else {}


def _console_fields(data):
    """(commands, variables) from a console object, each coerced to its own type."""
    commands = data.get("commands", [])
    variables = data.get("variables", {})
    if not isinstance(commands, list):
        commands = []
    if not isinstance(variables, dict):
        variables = {}
    return commands, variables


def load_console():
    """Read (commands, variables) from CONSOLE_FILE; defaults on missing/malformed."""
    return _console_fields(_read_console())


def consume_batch():
    """Read the console and clear its command list in one pass; returns (commands, variables).

    The returned pair comes from the same single read that decides what to
    clear. run_cycle used to read once through load_console and again here,
    which left a window between the two reads: a command the agent appended
    inside it was cleared without ever being dispatched. One read closes
    that window. What remains is the read-modify-write residue every console
    on an agent-writable volume shares -- an append landing between this
    read and the write-back below is still lost.

    Nothing is written when there are no commands, so an idle cycle neither
    recreates a console the agent deleted nor rewrites the variables it set.
    Carries _read_console's RecursionError hazard for the same reason, and
    degrades the same way. The write-back can still fail on its own terms --
    a full volume or a permission change on VIDEO_DIR raises out of
    _replace_json -- and that failure must not propagate: the commands this
    call already returned still get dispatched this cycle regardless, and
    the file is simply left for the next read to contend with.
    """
    data = _read_console()
    commands, variables = _console_fields(data)
    if commands:
        data["commands"] = []
        data.setdefault("variables", {})
        try:
            _replace_json(CONSOLE_FILE, data)
        except OSError:
            pass
    return commands, variables


def _output_slug(command):
    """A filesystem-safe stem from a command string.

    command is normally a string from console.json's commands list, but
    load_console only checks that the list itself is a list, not that each
    item is a string -- a non-string item (a malformed console) is coerced
    to text rather than raised on, matching command_word's tolerance for
    the same input.
    """
    if not isinstance(command, str):
        command = str(command)
    slug = re.sub(r"[^A-Za-z0-9]+", "_", command).strip("_").lower()
    return slug or "result"


def write_output(command, text):
    """Write a command result into OUTPUT_DIR; returns the path written, or None on failure.

    /video is agent-writable. ensure_dirs repairs OUTPUT_DIR when it has been
    replaced with a file, pipe or symlink; where that cannot be repaired, or
    the directory is swapped again before the write, the write is refused and
    this returns None. The write goes through _replace_text, relative to a
    directory descriptor that does not follow a symlink. Text is not always
    safe to encode -- a lone UTF-16 surrogate reaching here from a command
    word (valid JSON) makes the UTF-8 encode raise UnicodeEncodeError, a
    ValueError this function does not itself catch. run_cycle calls this once
    per dispatched command and wraps the call in its own broader try/except,
    so a write that cannot land degrades to "nothing written" rather than
    ending the poll loop.
    """
    ensure_dirs()
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d_%H%M%S_%f")
    slug = _output_slug(command)
    name = f"{stamp}_{slug}.txt"
    while slug and len(name.encode("utf-8")) > OUTPUT_NAME_MAX_BYTES:
        slug = slug[:-1]
        name = f"{stamp}_{slug}.txt"
    path = os.path.join(OUTPUT_DIR, name)
    try:
        _replace_text(path, text)
    except OSError:
        return None
    return path


MAX_PRUNE_REMOVALS_PER_CYCLE = 5000
MAX_PRUNE_DEPTH = 32


def _remove_entry(dfd, name, budget):
    """Remove one entry of the directory dfd, never following a link.

    budget is a one-item list counting the removals still allowed this
    cycle. A directory is emptied depth-first through descriptors opened
    without following links, streaming each directory rather than listing it,
    and is left in place for a later cycle when the budget runs out or it is
    nested deeper than MAX_PRUNE_DEPTH.
    """

    def clear(parent_fd, child, depth):
        if budget[0] <= 0:
            return
        try:
            info = os.lstat(child, dir_fd=parent_fd)
        except OSError:
            return
        if not stat.S_ISDIR(info.st_mode):
            try:
                os.unlink(child, dir_fd=parent_fd)
                budget[0] -= 1
            except OSError:
                pass
            return
        if depth >= MAX_PRUNE_DEPTH:
            return
        try:
            fd = os.open(child, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent_fd)
        except OSError:
            return
        try:
            with os.scandir(fd) as entries:
                for entry in entries:
                    if budget[0] <= 0:
                        return
                    clear(fd, entry.name, depth + 1)
        except OSError:
            return
        finally:
            os.close(fd)
        try:
            os.rmdir(child, dir_fd=parent_fd)
            budget[0] -= 1
        except OSError:
            pass

    clear(dfd, name, 0)


def prune_tree(directory, keep, suffix):
    """Keep the newest `keep` files with `suffix`; remove everything else.

    Entries this service never writes (directories, symlinks, pipes, names
    with another suffix) are removed too. The directory is opened once without
    following a symlink and everything is done relative to that descriptor, so
    a directory swapped for a link is skipped for this cycle (ensure_dirs
    repairs it on the next) and a link inside it is unlinked, not followed.
    The listing is streamed and only `keep` candidates are held, and at most
    MAX_PRUNE_REMOVALS_PER_CYCLE entries are removed per call, so a directory
    the agent filled with a very large number of entries is cleared over
    several cycles without exhausting memory. Only the two service
    directories are ever passed here; the volume root is the agent's own
    space and is not pruned.

    Runs on the poll cycle regardless of console state. A cleanup command would
    be unreachable exactly when it is needed: an agent whose volume is full
    cannot write the command that would clean it.
    """
    try:
        dfd = _open_directory(directory)
    except OSError:
        return
    budget = [MAX_PRUNE_REMOVALS_PER_CYCLE]
    newest = []
    try:
        with os.scandir(dfd) as entries:
            for entry in entries:
                if budget[0] <= 0:
                    break
                try:
                    info = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                if stat.S_ISREG(info.st_mode) and entry.name.endswith(suffix):
                    item = (info.st_mtime, entry.name)
                    if len(newest) < keep:
                        heapq.heappush(newest, item)
                        continue
                    evicted = heapq.heappushpop(newest, item) if newest else item
                    try:
                        os.unlink(evicted[1], dir_fd=dfd)
                        budget[0] -= 1
                    except OSError:
                        pass
                    continue
                _remove_entry(dfd, entry.name, budget)
    except OSError:
        pass
    finally:
        os.close(dfd)


# No configuration file or plugin that some other process left on disk is loaded.
YT_DLP = ("yt-dlp", "--ignore-config", "--no-plugin-dirs")
RESOLVE_TIMEOUT_SECONDS = 60
STILL_TIMEOUT_SECONDS = 120
MAX_STDOUT_BYTES = 32 * 1024 * 1024
MAX_COMMANDS_PER_CYCLE = 64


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
    in-memory allowances. Other commands discard stderr. Undecodable bytes from the child
    are replaced rather than raised, since third-party output (a video title,
    extractor metadata) arrives in an arbitrary encoding and a mangled byte
    must not crash the poll loop; any other failure is likewise swallowed
    rather than raised. Worst-case wall clock is bounded at timeout + 6
    seconds. Decoder diagnostics use the same bounded pipe and stay inside the worker.
    """
    if not isinstance(args, (list, tuple)):
        raise TypeError("args must be an argument list, never a shell string")
    try:
        process = subprocess.Popen(
            list(args),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT if args[0] == "ffmpeg" else subprocess.DEVNULL,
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


SEARCH_RESULT_COUNT = 10
SEARCH_TITLE_CAP = 300
SEARCH_CHANNEL_CAP = 80
SEARCH_ID_CAP = 40
TRANSCRIPT_MAX_BYTES = 500_000
TRUNCATION_MARKER = "[truncated]"
CAPTION_FETCH_TIMEOUT = 30
CAPTION_MAX_BYTES = 5_000_000
# No real video runs longer than this; a value past it is malformed input,
# not a duration, and is rejected before it ever reaches integer formatting
# (Python raises rather than converts an integer of thousands of digits).
DURATION_MAX_SECONDS = 10**12


def format_duration(seconds):
    """Minutes and seconds, or a dash when the duration is unknown, non-finite, or absurd."""
    if not isinstance(seconds, (int, float)) or isinstance(seconds, bool):
        return "-"
    if isinstance(seconds, float) and not math.isfinite(seconds):
        return "-"
    total = int(seconds)
    if total < 0 or total > DURATION_MAX_SECONDS:
        return "-"
    return f"{total // 60}:{total % 60:02d}"


def duration_phrase(duration):
    """The duration clause of a binding message; 'unknown' when none was reported.

    A live stream carries no duration, so _valid_duration yields None for it,
    and interpolating that directly would put a Python None on a surface the
    agent reads. Seconds rather than format_duration's "M:SS" because the
    agent hands this figure straight back to `still` as an offset.
    """
    if duration is None:
        return "duration unknown"
    return f"duration {duration} seconds"


def _cap(value, limit):
    """A field as text, bounded in length. Content is never rewritten."""
    if not isinstance(value, str):
        return ""
    return value[:limit]


def search_lines(payload):
    """Result lines from a yt-dlp search payload: id, duration, channel, title."""
    entries = payload.get("entries") if isinstance(payload, dict) else None
    if not isinstance(entries, list):
        return []
    lines = []
    for entry in entries[:SEARCH_RESULT_COUNT]:
        if not isinstance(entry, dict):
            continue
        video_id = entry.get("id")
        if not isinstance(video_id, str) or not video_id:
            continue
        video_id = _cap(video_id, SEARCH_ID_CAP)
        duration = format_duration(entry.get("duration"))
        channel = _cap(entry.get("channel") or entry.get("uploader") or "", SEARCH_CHANNEL_CAP)
        title = _cap(entry.get("title") or "", SEARCH_TITLE_CAP)
        lines.append(f"{video_id}  {duration}  {channel}  {title}".rstrip())
    return lines


def search(query):
    """Search for videos; returns the result text."""
    try:
        text = validated_query(query)
    except ValueError as e:
        return f"invalid query: {e}"
    code, out = run_binary(
        [
            *YT_DLP,
            "--dump-single-json",
            "--flat-playlist",
            "--no-warnings",
            f"ytsearch{SEARCH_RESULT_COUNT}:{text}",
        ],
        timeout=RESOLVE_TIMEOUT_SECONDS,
    )
    if code != 0 or not out.strip():
        return "search unavailable"
    try:
        payload = json.loads(out)
    except (ValueError, RecursionError):
        return "search unavailable"
    lines = search_lines(payload)
    if not lines:
        return "no results"
    return "\n".join(lines)


def _caption_track(payload):
    """(url, language, kind) for the best available caption track, or None.

    Manual captions are preferred over automatic ones.
    """
    if not isinstance(payload, dict):
        return None
    for key, kind in (("subtitles", "manual"), ("automatic_captions", "automatic")):
        tracks = payload.get(key)
        if not isinstance(tracks, dict):
            continue
        for language, formats in tracks.items():
            if not isinstance(formats, list):
                continue
            for fmt in formats:
                if isinstance(fmt, dict) and fmt.get("ext") == "json3" and fmt.get("url"):
                    return fmt["url"], language, kind
    return None


class _ValidatingRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Re-validates every redirect hop against classify_manifest before following it."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        ok, reason = classify_manifest(newurl)
        if not ok:
            raise urllib.error.HTTPError(newurl, code, f"refused redirect: {reason}", headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _make_opener():
    return urllib.request.build_opener(_ValidatingRedirectHandler)


def _fetch_caption(url):
    """Fetch a caption track; returns the parsed payload or None.

    This is the one network call in the service that does not go through
    run_binary, so it carries its own SSRF check completely: the initial URL
    is validated before the opener is built, and the opener re-validates
    every redirect hop, since an unvalidated redirect would otherwise let a
    single accepted manifest host point the second request anywhere. The
    fetch itself is caught broadly: this function's contract is "payload or
    None", and nothing about a failed or truncated caption fetch (including
    a chunked response cut off mid-read) is worth propagating as an
    exception.
    """
    ok, _ = classify_manifest(url)
    if not ok:
        return None
    try:
        opener = _make_opener()
        with opener.open(url, timeout=CAPTION_FETCH_TIMEOUT) as response:
            raw = response.read(CAPTION_MAX_BYTES)
    except Exception:
        return None
    try:
        return json.loads(raw.decode("utf-8", "replace"))
    except (ValueError, RecursionError):
        return None


def _transcript_payload(video_id):
    """Metadata plus caption events for a video, or None when unavailable."""
    code, out = run_binary(
        [
            *YT_DLP,
            "--dump-single-json",
            "--skip-download",
            "--no-warnings",
            f"https://www.youtube.com/watch?v={video_id}",
        ],
        timeout=RESOLVE_TIMEOUT_SECONDS,
    )
    if code != 0 or not out.strip():
        return None
    try:
        payload = json.loads(out)
    except (ValueError, RecursionError):
        return None
    track = _caption_track(payload)
    if track is None:
        return payload
    url, language, kind = track
    fetched = _fetch_caption(url)
    if isinstance(fetched, dict):
        payload["_transcript_events"] = fetched.get("events") or []
        payload["_transcript_language"] = language
        payload["_transcript_kind"] = kind
    return payload


def transcript_lines(payload, start, end):
    """Timed transcript lines, optionally bounded to a window in seconds."""
    events = payload.get("_transcript_events") if isinstance(payload, dict) else None
    if not isinstance(events, list):
        return []
    lines = []
    for event in events:
        if not isinstance(event, dict):
            continue
        segs = event.get("segs")
        if not isinstance(segs, list):
            continue
        parts = []
        for s in segs:
            if not isinstance(s, dict):
                continue
            piece = s.get("utf8", "")
            if isinstance(piece, str):
                parts.append(piece)
        text = "".join(parts).strip()
        if not text:
            continue
        seconds = int(event.get("tStartMs", 0) // 1000)
        if start is not None and seconds < start:
            continue
        if end is not None and seconds > end:
            continue
        lines.append(f"[{format_duration(seconds)}] {text}")
    return lines


def transcript(video_id, start, end):
    """Fetch a timed transcript; returns the result text, bounded to TRANSCRIPT_MAX_BYTES."""
    try:
        vid = validated_video_id(video_id)
    except ValueError as e:
        return f"invalid video id: {e}"
    payload = _transcript_payload(vid)
    if payload is None:
        return "video unavailable"
    lines = transcript_lines(payload, start, end)
    if not lines:
        return "no transcript available"
    header = (
        f"{payload.get('_transcript_kind', 'unknown')} captions, "
        f"language {payload.get('_transcript_language', 'unknown')}"
    )
    body = "\n".join(lines)
    text = f"{header}\n{body}"
    encoded = text.encode("utf-8")
    if len(encoded) > TRANSCRIPT_MAX_BYTES:
        text = encoded[:TRANSCRIPT_MAX_BYTES].decode("utf-8", "ignore") + "\n" + TRUNCATION_MARKER
    return text


MANIFEST_TTL_SECONDS = 1800
STILL_MAX_WIDTH = 1280
# A header-only guard on claimed frame dimensions, checked before any pixel
# data is decoded. Set well under Pillow's own decompression-bomb threshold
# (roughly 179 million pixels by default) so a crafted header is rejected
# before it would be decoded at all, rather than after hundreds of megabytes
# of pixel buffer have already been allocated.
STILL_MAX_PIXELS = 4096 * 4096


@dataclass
class Binding:
    """The currently bound video and its resolved manifest."""

    video_id: str
    duration: int | None
    manifest: str | None
    resolved_at: float


def _valid_duration(value):
    """A duration in seconds within sane bounds, or None when malformed.

    Guards the same third-party JSON hazards as format_duration: absent,
    non-numeric, boolean, non-finite, negative, or absurdly large. A literal
    long enough to raise on parsing (Python refuses past 4300 digits) never
    reaches this function at all -- json.loads raises first, and the caller
    rejects the whole payload. DURATION_MAX_SECONDS catches everything
    shorter than that: any value from 13 digits up is already well past any
    real video's length.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if isinstance(value, float) and not math.isfinite(value):
        return None
    total = int(value)
    if total < 0 or total > DURATION_MAX_SECONDS:
        return None
    return total


# The manifest reaches ffmpeg as "-frames:v 1", so only a video stream is ever
# needed and audio is never used. The muxed rendition comes first because the
# android client this resolver asks still publishes one, which is the path in
# use; the video-only variants follow so that a video published as separate
# video-only and audio-only renditions - which is how the upstream now serves
# live streams, and which blinded the sense service - still resolves rather
# than yielding a payload with no url and failing silently.
STILL_FORMAT_SELECTOR = "best[height<=720]/bv*[height<=720]/best/bv*"


def resolve_binding(video_id):
    """Resolve a video to its duration and media manifest; None when unavailable.

    yt-dlp returns a manifest URL without transferring media. The video id is
    validated first, since it is composed directly into the watch URL passed
    to yt-dlp. A malformed or absent duration degrades to None rather than
    raising; a missing, non-string, or empty manifest URL means there is
    nothing to bind to, so the whole resolution fails.
    """
    try:
        vid = validated_video_id(video_id)
    except ValueError:
        return None
    code, out = run_binary(
        [
            *YT_DLP,
            "--dump-single-json",
            "--skip-download",
            "--no-warnings",
            "-f",
            STILL_FORMAT_SELECTOR,
            f"https://www.youtube.com/watch?v={vid}",
        ],
        timeout=RESOLVE_TIMEOUT_SECONDS,
    )
    if code != 0 or not out.strip():
        return None
    try:
        payload = json.loads(out)
    except (ValueError, RecursionError):
        return None
    if not isinstance(payload, dict):
        return None
    manifest = payload.get("url")
    if not isinstance(manifest, str) or not manifest:
        return None
    return Binding(
        video_id=vid,
        duration=_valid_duration(payload.get("duration")),
        manifest=manifest,
        resolved_at=time.time(),
    )


def still_path(video_id, seconds):
    """A path for one frame: id, offset, and a token carrying no ordering.

    seconds is validated here as well as by capture_still, since it is
    interpolated directly into a filename: an unvalidated value could
    otherwise carry a path separator out of STILLS_DIR, a control character
    into the filesystem call, or a magnitude past what str() can ever render.
    Raises ValueError for a malformed offset, the same contract
    validated_offset already carries elsewhere in this file.
    """
    seconds = validated_offset(seconds, DURATION_MAX_SECONDS)
    ensure_dirs()
    return os.path.join(STILLS_DIR, f"{video_id}_{seconds}_{secrets.token_hex(4)}.jpg")


def _reencode(path):
    """Re-encode a captured frame so what lands is a file this service produced.

    The claimed dimensions are read from the header before any pixel data is
    decoded: a header can claim a size far larger than the actual data, and
    decoding trusts the claim to size the whole pixel buffer. Pillow's own
    decompression-bomb guard does not help below roughly double its default
    warning threshold (it only warns there, never refuses, and does so
    without decoding either) -- this check rejects a claim between there and
    STILL_MAX_PIXELS before any decode is attempted, which Pillow's own guard
    would otherwise let straight through. This is the one place in the
    service that hands third-party bytes to a decoder outside the standard
    library, and its plugins are not guaranteed to stay inside a fixed set of
    exception types, so failure here is caught broadly, matching
    _fetch_caption's same "payload or sentinel" contract: a file that is not
    a valid image, one whose claimed size is rejected by either guard, or one
    whose aspect ratio would scale to a degenerate height at STILL_MAX_WIDTH,
    returns False rather than raising.
    """
    try:
        with Image.open(path) as img:
            width, height = img.size
            if width <= 0 or height <= 0 or width * height > STILL_MAX_PIXELS:
                return False
            frame = img.convert("RGB")
            if frame.width > STILL_MAX_WIDTH:
                scaled_height = int(frame.height * STILL_MAX_WIDTH / frame.width)
                if scaled_height <= 0:
                    return False
                frame = frame.resize((STILL_MAX_WIDTH, scaled_height))
            frame.save(path, "JPEG", quality=85)
    except Exception:
        return False
    return True


def _unlink_if_present(path):
    """Remove path if it exists; nothing to do when it is already gone."""
    try:
        os.unlink(path)
    except OSError:
        pass


def capture_still(binding, seconds, now):
    """Capture one frame from the bound video. Returns (path or None, binding).

    seconds is validated before it can reach either still_path's filename or
    the ffmpeg -ss argument; a malformed value returns (None, binding) rather
    than raising. This is an independent floor, not a substitute for
    dispatch-time validation against the video's actual duration -- it
    accepts any offset up to DURATION_MAX_SECONDS regardless of how long the
    bound video actually is.

    A manifest older than its TTL is re-resolved here and not charged: one
    watch was dispatched, and signed media URLs are short-lived by nature.
    ffmpeg and the re-encode work in a private temporary directory, removed
    on every path, so no path inside the agent-writable volume is opened by
    name for writing or re-encoding. Only a finished frame is published into
    STILLS_DIR, through a temporary file and os.replace, so a failed capture
    never leaves behind a file that looks like a captured frame.
    """
    if binding is None:
        return None, binding
    try:
        seconds = validated_offset(seconds, DURATION_MAX_SECONDS)
    except ValueError:
        return None, binding
    started = time.monotonic()
    needs_refresh = binding.manifest is None or now - binding.resolved_at > MANIFEST_TTL_SECONDS
    for attempt in range(2):
        if needs_refresh:
            refreshed = resolve_binding(binding.video_id)
            if refreshed is None:
                return None, binding
            binding = refreshed
        ok, _ = classify_manifest(binding.manifest)
        if not ok:
            return None, binding
        path, forbidden = _capture_manifest(binding, seconds)
        if not forbidden:
            return path, binding
        # Discard a rejected signed URL even when there is no time left to refresh it.
        binding = Binding(binding.video_id, binding.duration, None, binding.resolved_at)
        if attempt or needs_refresh or time.monotonic() - started > 5:
            break
        needs_refresh = True
    return None, binding


def _capture_manifest(binding, seconds):
    """Return the published frame path and whether the upstream rejected the media URL."""
    final = still_path(binding.video_id, seconds)
    work = tempfile.mkdtemp(prefix="still-")
    try:
        frame = os.path.join(work, "frame.jpg")
        code, diagnostic = run_binary(
            [
                "ffmpeg",
                "-hide_banner",
                "-loglevel",
                "error",
                "-protocol_whitelist",
                "https,tls,tcp,crypto",
                "-ss",
                str(seconds),
                "-i",
                binding.manifest,
                "-frames:v",
                "1",
                "-q:v",
                "3",
                "-y",
                frame,
            ],
            timeout=STILL_TIMEOUT_SECONDS,
        )
        if code != 0:
            return None, "403 Forbidden" in diagnostic
        if not os.path.exists(frame):
            return None, False
        if not _reencode(frame):
            return None, False
        try:
            with open(frame, "rb") as f:
                data = f.read()
            _replace_bytes(final, data)
        except OSError:
            return None, False
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return final, False


UNKNOWN_COMMAND = "unknown command: {name}"


@dataclass
class ServiceState:
    """The in-memory state one poll cycle carries into the next.

    binding is the currently bound video, if any. The three histories are
    the rolling-window allowance counters check_rate_limit reads and writes.
    Nothing here is ever written to /video: the agent can write that volume,
    and a counter stored there would be one it could reset by deleting a
    file, so the histories live only in this process's memory and are lost
    on restart -- an operator action, not one the agent can reach.
    """

    binding: "Binding | None" = None
    video_history: list = field(default_factory=list)
    still_history: list = field(default_factory=list)
    text_history: list = field(default_factory=list)
    media_socket: str | None = None


COMMANDS = {
    "help": {"variable": None, "help": "help -> write the current command list to HELP.md"},
    "search": {
        "variable": None,
        "help": "search <text> -> return video identifiers, durations, channels and titles",
    },
    "transcript": {
        "variable": "enable_transcript",
        "help": "transcript <id> [start] [end] -> return the timed transcript, "
        "optionally between two offsets in seconds",
    },
    "watch": {
        "variable": "enable_frames",
        "help": "watch <id> -> bind a video and return its duration",
    },
    "still": {
        "variable": "enable_frames",
        "help": "still <seconds> -> return one frame from the bound video at an offset",
    },
}


def gate_open(spec, variables):
    """Whether a command's gate is open under the given variables.

    Each command names the console variable that opens it, or None when it is
    ungated, rather than carrying a predicate: the name is then a fact the
    refusal text and HELP.md can both read off the table, and cannot drift
    from the gate it actually describes. A non-dict variables closes every
    gated command rather than raising, matching available_commands and
    handle_command, which both accept a malformed console.
    """
    variable = spec.get("variable")
    if variable is None:
        return True
    if not isinstance(variables, dict):
        return False
    return bool(variables.get(variable))


def gate_variables():
    """Each gate variable, in table order, with the commands it opens."""
    gated = {}
    for name, spec in COMMANDS.items():
        variable = spec.get("variable")
        if variable is not None:
            gated.setdefault(variable, []).append(name)
    return gated


def command_word(command):
    """The first token of a command string, or '' when there is none.

    A non-string command (malformed console content -- a number, a list, a
    dict) is treated the same as an empty one rather than raised on.
    """
    if not isinstance(command, str):
        return ""
    parts = command.strip().split()
    return parts[0] if parts else ""


def available_commands(variables):
    """Names of commands whose gate is open under the given variables.

    variables is normally a dict from load_console; a non-dict is treated
    as empty rather than raised on, since COMMANDS' gates call v.get(...)
    directly and a malformed console must not crash help or state
    publication.
    """
    if not isinstance(variables, dict):
        variables = {}
    return [name for name, spec in COMMANDS.items() if gate_open(spec, variables)]


def write_help(variables):
    """Write the currently available command list to HELP.md.

    Lists only open verbs, in COMMANDS' help-string form, then the variables
    that open the closed ones, then the three allowance ceilings. The gate
    lines are derived from COMMANDS rather than written out here, so a verb
    added behind an existing gate is named without a second edit. A closed
    verb is named in the variable block but never in usage form: which gate
    opens a verb is a fact about this surface, and a gate named on no surface
    the agent can read is one it can only brute-force. The diode publishes
    all of its gates the same way. No example or sample query appears --
    an example would be the operator planting an interest. Written through
    _replace_text, like every other file this service publishes, so a symlink
    the agent plants at HELP.md is replaced rather than written through.
    """
    lines = ["# commands", ""]
    for name in available_commands(variables):
        lines.append(COMMANDS[name]["help"])
    lines += [
        "",
        "# variables",
        "",
        "set these in console.json under variables to change what is available:",
    ]
    for variable, names in gate_variables().items():
        verbs = " and ".join(names)
        plural = "s" if len(names) > 1 else ""
        lines.append(f"  {variable}: true, makes the {verbs} command{plural} available")
    lines += [
        "  video_budget, still_budget, text_budget: integers, the operations",
        "    allowed per hour; a value lowers an allowance and never raises it",
        "",
        "# allowances",
        "",
        f"video: {effective_limit(variables, 'video_budget', 'VIDEO_HOURLY_MAX', DEFAULT_VIDEO_LIMIT)} per hour",
        f"still: {effective_limit(variables, 'still_budget', 'VIDEO_STILL_HOURLY_MAX', DEFAULT_STILL_LIMIT)} per hour",
        f"text: {effective_limit(variables, 'text_budget', 'VIDEO_TEXT_HOURLY_MAX', DEFAULT_TEXT_LIMIT)} per hour",
        "",
        "commands are written to console.json as a list under commands.",
        "results are written to output/ and stills/.",
        "",
    ]
    _replace_text(HELP_FILE, "\n".join(lines))


def newest_names(directory, count=10):
    """The newest `count` filenames in a directory, newest first.

    Ordered by mtime, the way prune_tree already decides what to keep, rather
    than by name: a name sort only tracks recency when the name leads with a
    timestamp, which write_output's stem does and still_path's (video id,
    offset, token) does not. Sorting on the filesystem's own answer keeps this
    listing correct for both, and for any later naming scheme. A file that
    disappears between the listing and its stat is dropped rather than raised
    on, and an unreadable directory (or one that is a symlink) degrades to
    empty. The listing is streamed, holding only `count` entries.
    """
    try:
        dfd = _open_directory(directory)
    except OSError:
        return []

    def stamped():
        with os.scandir(dfd) as entries:
            for entry in entries:
                try:
                    yield (entry.stat(follow_symlinks=False).st_mtime, entry.name)
                except OSError:
                    continue

    try:
        return [name for _, name in heapq.nlargest(count, stamped())]
    except OSError:
        return []
    finally:
        os.close(dfd)


def write_state(variables, state, now=None):
    """Publish the open vocabulary, the allowances, and the binding.

    Each allowance publishes its limit and budget_status's aggregate fields
    (used, window_seconds, oldest_expires_in_seconds) -- never the history
    list itself, which stays in ServiceState and is never written to disk.
    ensure_dirs is called first, so a missing OUTPUT_DIR/STILLS_DIR here
    means it could not be created (or was removed between the call and the
    listing below); either way newest_names degrades to empty rather than
    raising.
    """
    now = time.time() if now is None else now
    ensure_dirs()
    outputs = newest_names(OUTPUT_DIR)
    stills = newest_names(STILLS_DIR)
    data = {
        "commands": available_commands(variables),
        "allowances": {
            "video": {
                "limit": effective_limit(
                    variables, "video_budget", "VIDEO_HOURLY_MAX", DEFAULT_VIDEO_LIMIT
                ),
                **budget_status(state.video_history, now, BUDGET_WINDOW),
            },
            "still": {
                "limit": effective_limit(
                    variables, "still_budget", "VIDEO_STILL_HOURLY_MAX", DEFAULT_STILL_LIMIT
                ),
                **budget_status(state.still_history, now, BUDGET_WINDOW),
            },
            "text": {
                "limit": effective_limit(
                    variables, "text_budget", "VIDEO_TEXT_HOURLY_MAX", DEFAULT_TEXT_LIMIT
                ),
                **budget_status(state.text_history, now, BUDGET_WINDOW),
            },
        },
        "bound_video": state.binding.video_id if state.binding else None,
        "duration_seconds": state.binding.duration if state.binding else None,
        "outputs": outputs,
        "stills": stills,
    }
    _replace_json(STATE_FILE, data)


def handle_command(command, variables, state, now=None, files=None):
    """Run one command string. Returns (result_text, state).

    A captured frame is written to stills/, or appended to files as (name, bytes) when the
    caller gives a list.

    The vocabulary is an allow-list: an unrecognised word does nothing and
    causes no network activity. Charging happens at dispatch once a command
    validates, so malformed input, unknown verbs and closed gates cost
    nothing. now is wall-clock time (time.time()), matching resolve_binding's
    resolved_at and capture_still's TTL comparison -- a monotonic clock here
    would silently break manifest re-resolution. Neither a non-string
    command nor a non-dict variables raises: a non-string command reads as
    unrecognised, and a non-dict variables is treated as empty, so gated
    verbs close (help and search stay open, since their gate ignores
    variables entirely).
    """
    now = time.time() if now is None else now
    if not isinstance(variables, dict):
        variables = {}
    name = command_word(command)
    if name not in COMMANDS:
        return UNKNOWN_COMMAND.format(name=_bounded_text(name)), state
    spec = COMMANDS[name]
    if not gate_open(spec, variables):
        return (
            f"command not available: {name}; "
            f"set {spec['variable']} to true in console.json under variables",
            state,
        )
    argument = command.strip()[len(name) :].strip()

    if name == "help":
        write_help(variables)
        return "help written to HELP.md", state

    if name == "search":
        limit = effective_limit(
            variables, "text_budget", "VIDEO_TEXT_HOURLY_MAX", DEFAULT_TEXT_LIMIT
        )
        try:
            query = validated_query(argument)
        except ValueError as e:
            return f"invalid query: {e}", state
        allowed, history = check_rate_limit(state.text_history, now, limit, BUDGET_WINDOW)
        state.text_history = history
        if not allowed:
            return rate_limited_message("text", limit, history, now, BUDGET_WINDOW), state
        if state.media_socket:
            return media_link.request(state.media_socket, "search", query).decode(), state
        return search(query), state

    if name == "transcript":
        limit = effective_limit(
            variables, "text_budget", "VIDEO_TEXT_HOURLY_MAX", DEFAULT_TEXT_LIMIT
        )
        parts = argument.split()
        if not parts:
            return "usage: transcript <id> [start] [end]", state
        if len(parts) > 3:
            return "invalid argument: too many arguments", state
        try:
            vid = validated_video_id(parts[0])
            start = validated_offset(parts[1], None) if len(parts) > 1 else None
            end = validated_offset(parts[2], None) if len(parts) > 2 else None
        except ValueError as e:
            return str(e), state
        allowed, history = check_rate_limit(state.text_history, now, limit, BUDGET_WINDOW)
        state.text_history = history
        if not allowed:
            return rate_limited_message("text", limit, history, now, BUDGET_WINDOW), state
        if state.media_socket:
            result = media_link.request(state.media_socket, "transcript", vid, start, end)
            return result.decode(), state
        return transcript(vid, start, end), state

    if name == "watch":
        try:
            vid = validated_video_id(argument)
        except ValueError as e:
            return str(e), state
        if state.binding is not None and state.binding.video_id == vid:
            return f"{vid} is bound; {duration_phrase(state.binding.duration)}", state
        limit = effective_limit(variables, "video_budget", "VIDEO_HOURLY_MAX", DEFAULT_VIDEO_LIMIT)
        allowed, history = check_rate_limit(state.video_history, now, limit, BUDGET_WINDOW)
        state.video_history = history
        if not allowed:
            return rate_limited_message("video", limit, history, now, BUDGET_WINDOW), state
        if state.media_socket:
            duration = json.loads(media_link.request(state.media_socket, "watch", vid))
            binding = Binding(vid, _valid_duration(duration), None, now)
        else:
            binding = resolve_binding(vid)
        if binding is None:
            return "video unavailable", state
        state.binding = binding
        return f"{vid} is bound; {duration_phrase(binding.duration)}", state

    if name == "still":
        if state.binding is None:
            return "no video is bound", state
        try:
            seconds = validated_offset(argument, state.binding.duration)
        except ValueError as e:
            return str(e), state
        limit = effective_limit(
            variables, "still_budget", "VIDEO_STILL_HOURLY_MAX", DEFAULT_STILL_LIMIT
        )
        allowed, history = check_rate_limit(state.still_history, now, limit, BUDGET_WINDOW)
        state.still_history = history
        if not allowed:
            return rate_limited_message("still", limit, history, now, BUDGET_WINDOW), state
        if state.media_socket:
            vid = state.binding.video_id
            frame = media_link.request(state.media_socket, "still", vid, seconds)
            if files is not None:
                files.append((f"still_{vid}_{seconds}.jpg", frame))
                return f"frame at {seconds} seconds", state
            path = still_path(vid, seconds)
            _replace_bytes(path, frame)
        else:
            path, state.binding = capture_still(state.binding, seconds, now)
        if path is None:
            return "frame unavailable", state
        return f"frame written to stills/{os.path.basename(path)}", state

    # Every name in COMMANDS is handled by a branch above (help, search,
    # transcript, watch, still), so this point is never reached; there is
    # no fallthrough case to return for.


def run_cycle(state):
    """One pass: read the console, run each command, prune, publish state.

    Pruning and state publication run on every cycle regardless of console
    state -- an idle cycle and an unparseable console prune exactly as a
    busy one does, because a cleanup command would be unreachable exactly
    when the volume is full. consume_batch reads the console and clears the
    command list in one pass, before the loop below, so a command that
    crashes the process cannot run again on restart and no command can be
    cleared between two reads without being dispatched.

    Nothing the agent can write to /video may end this cycle: consume_batch
    and ensure_dirs already degrade rather than raise for the malformed
    inputs they are known to see (deeply nested JSON, a file where a
    directory belongs), on both the read and the write-back. A command that raises is caught per-command,
    recorded as "command failed: <ExceptionType>", and does not stop the
    commands after it. write_output's and write_state's own calls here are
    each wrapped as a second line of defense, broadly rather than narrowed
    to OSError, matching write_output's existing guard: this cycle's
    contract with the rest of /video is "never raise", and no exhaustive
    list of the ways console content or a blocked volume can misbehave
    underneath handle_command or write_state is trustworthy enough to
    narrow that to a single exception type.

    At most MAX_COMMANDS_PER_CYCLE commands run; the rest are dropped with the
    batch and one output line gives the count. The cap bounds the work of one
    cycle, the hourly allowances bound spend.
    """
    ensure_dirs()
    commands, variables = consume_batch()
    skipped = max(0, len(commands) - MAX_COMMANDS_PER_CYCLE)
    total = len(commands)
    commands = commands[:MAX_COMMANDS_PER_CYCLE]
    for command in commands:
        try:
            text, state = handle_command(command, variables, state)
        except Exception as e:
            text = f"command failed: {type(e).__name__}"
        try:
            write_output(command, text)
        except Exception:
            pass
    if skipped:
        try:
            write_output("batch", f"{skipped} of {total} commands in a batch were not run")
        except Exception:
            pass
    prune_tree(STILLS_DIR, VIDEO_STILL_KEEP, ".jpg")
    prune_tree(OUTPUT_DIR, VIDEO_OUTPUT_KEEP, ".txt")
    try:
        write_state(variables, state)
    except Exception:
        pass
    return state


def run_video():
    """Poll the console forever, one run_cycle per pass.

    The console is seeded once, only when absent, with a help command and
    both gate variables set false -- an existing console.json (from a prior
    incarnation, or hand-written) is never overwritten. The seeded help
    command means HELP.md exists from the first cycle rather than waiting
    for the agent to guess the verb that writes it, and the two false
    variables put the names that open the closed verbs in the file where
    they are set; false is the same closed state as absent. This follows
    the diode, whose console seeds a help command for the same reason. The
    seed write is wrapped rather than left to raise: it runs before the
    loop, so an unguarded failure here (an
    unwritable or full VIDEO_DIR) would keep run_cycle -- and the pruning
    inside it -- from ever running at all, which is exactly the self-sealing
    failure this service is built to avoid: the one thing that could
    relieve a full volume never gets to run because the volume is full.
    consume_batch already reads a missing file as ([], {}), so the loop
    starts and prunes regardless of whether the seed landed. The poll loop
    itself is not expected to exit; run_cycle carries the rest of that
    discipline.
    """
    try:
        ensure_dirs()
    except Exception:
        pass
    if not os.path.exists(CONSOLE_FILE):
        try:
            _replace_json(
                CONSOLE_FILE,
                {
                    "commands": ["help"],
                    "variables": {"enable_transcript": False, "enable_frames": False},
                },
            )
        except Exception:
            pass
    state = ServiceState(media_socket=media_link.VIDEO_SOCKET)
    while True:
        try:
            state = run_cycle(state)
        except Exception as e:
            print(f"video cycle failed: {type(e).__name__}", file=sys.stderr, flush=True)
        time.sleep(POLL_SECONDS)


class CallDesk:
    """Answers tool calls. The agent cannot reach the console, so only the ceilings apply."""

    def __init__(self):
        self.state = ServiceState(media_socket=media_link.VIDEO_SOCKET)

    def answer(self, name, arguments):
        """The reply to one call. A name outside the vocabulary is left to the agent."""
        if name not in diode_calls.VIDEO_TOOLS:
            return {"handled": False}
        try:
            command = diode_calls.command_line(name, arguments, diode_calls.VIDEO_TOOLS)
        except ValueError as e:
            return {"handled": True, "text": str(e), "file": None}
        files = []
        variables = {
            "enable_transcript": True,
            "enable_frames": True,
            "video_budget": env_limit("VIDEO_HOURLY_MAX", DEFAULT_VIDEO_LIMIT),
            "still_budget": env_limit("VIDEO_STILL_HOURLY_MAX", DEFAULT_STILL_LIMIT),
            "text_budget": env_limit("VIDEO_TEXT_HOURLY_MAX", DEFAULT_TEXT_LIMIT),
        }
        try:
            text, self.state = handle_command(command, variables, self.state, files=files)
        except (OSError, ValueError) as e:
            print(f"video call failed: {type(e).__name__}", file=sys.stderr, flush=True)
            text = "video unavailable"
        return diode_calls.answered(name, command, text, files)


if __name__ == "__main__":
    if call_socket := os.environ.get("VIDEO_CALL_SOCKET"):
        # The console volume is never read in this mode.
        with diode_calls.CallServer(call_socket, CallDesk().answer) as call_server:
            call_server.serve_forever()
    else:
        run_video()
