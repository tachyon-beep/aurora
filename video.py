"""A closed command vocabulary for searching, transcribing, and sampling recorded video.

A recorder relays the agent's video_* tool calls over a private socket and this
service answers them one at a time. Input is a video
identifier, an integer offset, or a bounded query -- never a URL. Every upstream
URL is composed here, and the one URL that is not (the media manifest yt-dlp
resolves) is validated before ffmpeg receives it. No credential is present in
this service's environment.
"""

import errno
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
STILLS_DIR = os.path.join(VIDEO_DIR, "stills")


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


def rate_limited_message(kind, limit, history, now, window):
    """The refusal text for an exhausted allowance, carrying the wait when known."""
    text = f"rate limited: at most {limit} {kind} operation(s) per hour"
    seconds = budget_status(history, now, window)["oldest_expires_in_seconds"]
    if seconds is None:
        return text
    return f"{text}; next available in {seconds} seconds"


def ensure_dirs():
    """Create the directory for finished frames. Never raises.

    An entry that is a symlink or not a directory is removed without being followed.
    """
    try:
        mode = os.lstat(STILLS_DIR).st_mode
    except OSError:
        mode = None
    if mode is not None and (stat.S_ISLNK(mode) or not stat.S_ISDIR(mode)):
        try:
            os.unlink(STILLS_DIR)
        except OSError:
            pass
    try:
        os.makedirs(STILLS_DIR, exist_ok=True)
    except OSError:
        pass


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
    entry at path itself (a link, a pipe) is replaced rather than opened. A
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


# No configuration file or plugin that some other process left on disk is loaded.
YT_DLP = ("yt-dlp", "--ignore-config", "--no-plugin-dirs")
RESOLVE_TIMEOUT_SECONDS = 60
STILL_TIMEOUT_SECONDS = 120
MAX_STDOUT_BYTES = 32 * 1024 * 1024
MAX_ERROR_BYTES = 4096
UNAVAILABLE = "video unavailable"
SERVICE_FAILED = "the video service could not complete the call. the video may still be available."
# The resolver's words for an id with no video to show. A refusal that asks for a later try or
# a sign-in check is about this service instead, and matches neither pattern as a whole.
NO_VIDEO = re.compile(
    r"\b(?:this video is (?:unavailable|private|not available)|video unavailable|private video"
    r"|this video has been removed)\b",
    re.IGNORECASE,
)
TRY_LATER = re.compile(r"try again later|rate.?limit|not a bot", re.IGNORECASE)


class NoVideo(OSError):
    """The id has no available video, as opposed to a lookup that failed."""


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
    for pipe in (process.stdout, process.stderr):
        try:
            if pipe is not None:
                pipe.close()
        except Exception:
            pass


def run_binary(args, timeout, errors=None):
    """Run an argument list, returning (returncode, stdout). Never raises.

    One subprocess is in flight at a time. Stdout is read incrementally up to
    MAX_STDOUT_BYTES, and timeout is a deadline for the whole call, so a child
    that stays alive but writes nothing still reaches the timeout path. On
    timeout or on exceeding the byte cap the process group is killed and the
    child waited on, and (-1, "") is returned; a leaked pid would eventually
    stop this service forking, and the restart that followed would reset the
    in-memory allowances. The first MAX_ERROR_BYTES of stderr are added to the
    errors list when one is given, and are discarded otherwise. Undecodable bytes from the child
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
            stderr=subprocess.STDOUT
            if args[0] == "ffmpeg"
            else subprocess.DEVNULL
            if errors is None
            else subprocess.PIPE,
            start_new_session=True,
        )
    except OSError:
        return -1, ""
    try:
        deadline = time.monotonic() + timeout
        fd = process.stdout.fileno()
        open_fds = [fd] if process.stderr is None else [fd, process.stderr.fileno()]
        chunks = []
        complaint = b""
        total = 0
        while open_fds:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                _kill_and_reap(process)
                return -1, ""
            ready, _, _ = select.select(open_fds, [], [], min(remaining, 1.0))
            if not ready:
                continue
            chunk = os.read(ready[0], 65536)
            if not chunk:
                open_fds.remove(ready[0])
                continue
            if ready[0] != fd:
                complaint = (complaint + chunk)[:MAX_ERROR_BYTES]
                continue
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
        if process.stderr is not None:
            process.stderr.close()
            errors.append(complaint.decode("utf-8", errors="replace"))
    except Exception:
        _kill_and_reap(process)
        return -1, ""
    return process.returncode, b"".join(chunks).decode("utf-8", errors="replace")


def look_up(args):
    """The JSON object a yt-dlp lookup prints, or None after logging why there is none.

    Raises NoVideo when the answer is that the id has no available video.
    """
    errors = []
    code, out = run_binary([*YT_DLP, *args], timeout=RESOLVE_TIMEOUT_SECONDS, errors=errors)
    reason = "".join(errors).strip()
    if code == 0 and out.strip():
        try:
            payload = json.loads(out)
        except (ValueError, RecursionError):
            payload = None
        if isinstance(payload, dict):
            return payload
        reason = "unexpected output"
    # Signed media URLs stay out of the log, and one failure is one line of it.
    logged = ascii(re.sub(r"https?://\S+", "[url]", reason)[:300])
    print(f"video lookup failed: exit {code}, {logged}", file=sys.stderr, flush=True)
    if NO_VIDEO.search(reason) and not TRY_LATER.search(reason):
        raise NoVideo(UNAVAILABLE)
    return None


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
    query = f"ytsearch{SEARCH_RESULT_COUNT}:{text}"
    payload = look_up(["--dump-single-json", "--flat-playlist", "--no-warnings", query])
    if payload is None:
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
    """Metadata plus caption events for a video, or None when the lookup failed."""
    address = f"https://www.youtube.com/watch?v={video_id}"
    payload = look_up(["--dump-single-json", "--skip-download", "--no-warnings", address])
    if payload is None:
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
    try:
        payload = _transcript_payload(vid)
    except NoVideo:
        return UNAVAILABLE
    if payload is None:
        return SERVICE_FAILED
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
    """Resolve a video to its duration and media manifest; None when the lookup failed.

    Raises NoVideo when the id has no available video.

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
    payload = look_up(
        [
            "--dump-single-json",
            "--skip-download",
            "--no-warnings",
            "-f",
            STILL_FORMAT_SELECTOR,
            f"https://www.youtube.com/watch?v={vid}",
        ]
    )
    if payload is None:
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
    on every path, so no path inside the output directory is opened by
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
            try:
                refreshed = resolve_binding(binding.video_id)
            except NoVideo:
                refreshed = None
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


COMMANDS = {command for command, _, _ in diode_calls.VIDEO_TOOLS.values()}
UNKNOWN_COMMAND = "unknown command: {name}"


@dataclass
class ServiceState:
    """The in-memory state one call carries into the next.

    binding is the currently bound video, if any. The histories are
    the rolling-window allowance counters check_rate_limit reads and writes.
    They live only in this process's memory and are lost on restart -- an
    operator action, not one the agent can reach.
    """

    binding: "Binding | None" = None
    video_history: list = field(default_factory=list)
    missing_history: list = field(default_factory=list)
    still_history: list = field(default_factory=list)
    text_history: list = field(default_factory=list)
    media_socket: str | None = None


def command_word(command):
    """The first token of a command string, or '' when there is none.

    A non-string command is treated the same as an empty one rather than raised on.
    """
    if not isinstance(command, str):
        return ""
    parts = command.strip().split()
    return parts[0] if parts else ""


def handle_command(command, state, now=None, files=None):
    """Run one command string. Returns (result_text, state).

    A captured frame is appended to files as (name, bytes). The vocabulary is an allow-list: an
    unrecognised word does nothing and causes no network activity. Charging happens at dispatch
    once a command validates, so malformed input costs nothing. now is wall-clock time, matching
    resolve_binding's resolved_at and capture_still's TTL comparison -- a monotonic clock here
    would silently break manifest re-resolution.
    """
    now = time.time() if now is None else now
    files = [] if files is None else files
    name = command_word(command)
    if name not in COMMANDS:
        return UNKNOWN_COMMAND.format(name=_bounded_text(name)), state
    argument = command.strip()[len(name) :].strip()

    if name == "search":
        limit = diode_calls.hourly_limit("VIDEO_TEXT_HOURLY_MAX")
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
        limit = diode_calls.hourly_limit("VIDEO_TEXT_HOURLY_MAX")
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
        limit = diode_calls.hourly_limit("VIDEO_HOURLY_MAX")
        allowed, history = check_rate_limit(state.video_history, now, limit, BUDGET_WINDOW)
        state.video_history = history
        if not allowed:
            return rate_limited_message("video", limit, history, now, BUDGET_WINDOW), state
        try:
            if state.media_socket:
                duration = json.loads(media_link.request(state.media_socket, "watch", vid))
                if duration == media_link.NO_VIDEO:
                    raise NoVideo(UNAVAILABLE)
                binding = Binding(vid, _valid_duration(duration), None, now)
            else:
                binding = resolve_binding(vid)
        except NoVideo:
            # The first few ids without a video in an hour leave the watch allowance as it was.
            free = diode_calls.hourly_limit("VIDEO_MISSING_HOURLY_MAX")
            if check_rate_limit(state.missing_history, now, free, BUDGET_WINDOW)[0]:
                state.video_history.pop()
            return UNAVAILABLE, state
        if binding is None:
            return SERVICE_FAILED, state
        state.binding = binding
        return f"{vid} is bound; {duration_phrase(binding.duration)}", state

    if name == "still":
        if state.binding is None:
            return "no video is bound", state
        try:
            seconds = validated_offset(argument, state.binding.duration)
        except ValueError as e:
            return str(e), state
        limit = diode_calls.hourly_limit("VIDEO_STILL_HOURLY_MAX")
        allowed, history = check_rate_limit(state.still_history, now, limit, BUDGET_WINDOW)
        state.still_history = history
        if not allowed:
            return rate_limited_message("still", limit, history, now, BUDGET_WINDOW), state
        if state.media_socket:
            vid = state.binding.video_id
            frame = media_link.request(state.media_socket, "still", vid, seconds)
            files.append((f"still_{vid}_{seconds}.jpg", frame))
            return f"frame at {seconds} seconds", state
        path, state.binding = capture_still(state.binding, seconds, now)
        if path is None:
            return "frame unavailable", state
        return f"frame written to stills/{os.path.basename(path)}", state

    raise AssertionError(f"unhandled command: {name}")


class CallDesk:
    """Answers one tool call at a time."""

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
        try:
            text, self.state = handle_command(command, self.state, files=files)
        except (OSError, ValueError) as e:
            print(f"video call failed: {type(e).__name__}", file=sys.stderr, flush=True)
            text = SERVICE_FAILED
        return diode_calls.answered(name, command, text, files)


if __name__ == "__main__":
    with diode_calls.CallServer(os.environ["VIDEO_CALL_SOCKET"], CallDesk().answer) as call_server:
        call_server.serve_forever()
