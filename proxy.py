import gzip
import http.server
import shutil
import signal
import socket
import socketserver
import threading
import time
import urllib.request
import urllib.error
import json
import os
import re
import sys
import datetime
import hashlib
from collections import deque

import recorder_anthropic
import recorder_diode
import recorder_local
import recorder_responses
import recorder_streams

SOCKET_PATH = os.environ.get("LLM_SOCKET_PATH", "/llm/sock/core.sock")
LOCAL_MODEL = os.environ.get("AURORA_LOCAL_MODEL", "")
TRANSCRIPT_DIR = os.environ.get("TRANSCRIPT_DIR", os.path.dirname(os.path.abspath(__file__)))
TRANSCRIPT_FILE = os.path.join(TRANSCRIPT_DIR, "agent_life_transcript.jsonl")
PLAIN_TRANSCRIPT_FILE = os.path.join(TRANSCRIPT_DIR, "agent_life_transcript.txt")
TRANSCRIPT_MAX_BYTES = int(os.environ.get("TRANSCRIPT_MAX_BYTES", str(134_217_728)))
EVENTS_FILE = os.path.join(TRANSCRIPT_DIR, "events.jsonl")
EVENTS_MAX_BYTES = 16_777_216
# The recorder holds a request body whole while it forwards and records it, so
# a body is refused above this size rather than read into memory. Resource
# hygiene inside the recorder, which runs under a memory limit; not a ceiling
# on what a stream may spend.
REQUEST_MAX_BYTES = min(int(os.environ.get("REQUEST_MAX_BYTES", str(2_097_152))), 2_097_152)
REJECTED_AUDIT_BYTES = 65_536
REJECTED_PREVIEW_BYTES = 4096
# A failed request costs its sender nothing, so the bodies of failed requests
# that are recorded whole are bounded in each clock hour. The rest are recorded
# as their size, digest and first bytes.
FAILED_RECORD_HOURLY_BYTES = 33_554_432
MODEL_NAME_MAX = 200
REQUESTS_PER_MINUTE = 120
MAX_IN_FLIGHT_REQUESTS = 2
MAX_CONNECTIONS = 32
# The most of a streamed body's raw bytes the recorder keeps, for a body that
# carries no events, and the longest single event line it parses. The
# reassembled completion is held whole; the body it came from is not.
STREAM_RETAIN_BYTES = 1_048_576

_transcript_lock = threading.Lock()
_pending_transcripts = deque()
_events_lock = threading.Lock()
_active_bindings = set()
_request_permits = threading.BoundedSemaphore(MAX_IN_FLIGHT_REQUESTS)
_connection_permits = threading.BoundedSemaphore(MAX_CONNECTIONS)
_request_times = deque()
_request_times_lock = threading.Lock()
_failed_record = {"hour": None, "bytes": 0}
_failed_record_lock = threading.Lock()


def admit_request_resources():
    """A shared request-work ceiling, independent of model-spend accounting."""
    now = time.monotonic()
    with _request_times_lock:
        while _request_times and _request_times[0] <= now - 60:
            _request_times.popleft()
        if len(_request_times) >= REQUESTS_PER_MINUTE:
            return False
        _request_times.append(now)
        return True


OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
FRAMING_HEADERS = ("content-length", "transfer-encoding", "connection", "content-encoding")
RELAYED_HEADERS = ("content-type", "retry-after")
ERROR_BODY_READ_MAX = 64 * 1024
ERROR_MESSAGE_MAX = 2048
ERROR_TYPE_MAX = 256
ERROR_REASON_MAX = 64
ERROR_PLAIN_TEXT_MAX = 512
ERROR_LOG_MAX = 4096
REDIRECT_LOG_MAX = 512
REASONING_DELTA_FIELDS = ("reasoning", "reasoning_content")


def _llm_pair():
    if LOCAL_MODEL:
        return recorder_local.BASE, ""
    return recorder_streams._resolve_pair(
        os.environ.get("HOST_LLM_BASE_URL"),
        os.environ.get("HOST_LLM_API_KEY"),
        os.environ.get("LLM_BASE_URL"),
        os.environ.get("LLM_API_KEY"),
        os.environ.get("OPENROUTER_API_KEY", ""),
    )


def _endpoint(base):
    if not base:
        return OPENROUTER_URL
    base = base.rstrip("/")
    if base == recorder_anthropic.BASE:
        return recorder_anthropic.URL
    return base + "/chat/completions"


def upstream_url():
    """Return the upstream completion URL.

    When HOST_LLM_BASE_URL or LLM_BASE_URL is set (the host value first), the
    recorder uses native Messages on Anthropic's direct API and the
    chat-completions endpoint elsewhere. The default is OpenRouter.
    """
    base, _ = _llm_pair()
    return _endpoint(base)


def upstream_api_key():
    """Return the API key injected into upstream requests.

    The key resolves together with the URL. HOST_LLM_BASE_URL, when set,
    takes HOST_LLM_API_KEY (possibly empty, for no-auth local servers).
    Otherwise LLM_API_KEY applies when LLM_BASE_URL is set, and
    OPENROUTER_API_KEY when it is not.
    """
    return _llm_pair()[1]


def stream_upstream_url():
    """Return the completion URL serving declared stream sockets.

    HOST_STREAM_BASE_URL or STREAM_BASE_URL (the host value first) aims
    declared streams at the selected provider; without either they
    forward to OpenRouter. Either way the target is never inherited from the
    LLM_BASE_URL pair, which governs core.sock alone: aiming both at one
    provider is an operator decision stated twice, never a silent default.
    STREAM_UPSTREAM_URL overrides all of them for the verification harness
    and tests; leave it unset in normal operation.
    """
    override = os.environ.get("STREAM_UPSTREAM_URL", "").strip()
    if override:
        return override.rstrip("/") + "/chat/completions"
    base, _ = recorder_streams.stream_pair()
    return _endpoint(base)


def stream_api_key():
    """Return the API key injected into declared streams' requests.

    The key resolves together with the URL. HOST_STREAM_BASE_URL, when set,
    takes HOST_STREAM_API_KEY (possibly empty, for a no-auth local server).
    Otherwise STREAM_API_KEY applies when STREAM_BASE_URL is set, and
    OPENROUTER_API_KEY when it is not. The pair is the streams' own, so a
    declared stream never reaches core.sock's credential and never carries
    one it was not given.
    """
    return recorder_streams.stream_pair()[1]


def upstream_for(stream):
    """Return the (url, api_key) pair a stream's requests forward to.

    core.sock follows the configured upstream with its key; every declared
    stream follows the stream upstream with the streams' own key.
    """
    if stream == "core":
        return upstream_url(), upstream_api_key()
    return stream_upstream_url(), stream_api_key()


def build_forward_headers(api_key):
    """The headers sent upstream. None comes from the client, because headers are not recorded."""
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": "agent-recorder",
    }
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    return headers


def keep_failed_body(size):
    """Whether a failed request of this size is still recorded whole in this clock hour."""
    hour = int(time.time() // 3600)
    with _failed_record_lock:
        if _failed_record["hour"] != hour:
            _failed_record.update(hour=hour, bytes=0)
        if _failed_record["bytes"] + size > FAILED_RECORD_HOURLY_BYTES:
            return False
        _failed_record["bytes"] += size
        return True


def model_name(data):
    """The requested model as recorded beside a request, or None."""
    model = data.get("model")
    return model[:MODEL_NAME_MAX] if isinstance(model, str) else None


def omitted_body(body, data):
    """What is recorded in place of a request body that is not kept."""

    def count(key):
        return len(data[key]) if isinstance(data.get(key), list) else 0

    return {
        "request_body_omitted": True,
        "request_bytes": len(body),
        "request_sha256": hashlib.sha256(body).hexdigest(),
        "request_preview": body[:REJECTED_PREVIEW_BYTES].decode("utf-8", "replace"),
        "request_messages": count("messages"),
        "request_tools": count("tools"),
        "model": model_name(data),
    }


def utc_timestamp():
    """The current UTC time as an ISO-8601 string with a trailing Z."""
    return datetime.datetime.now(datetime.timezone.utc).isoformat().replace("+00:00", "Z")


def archive_name(path, stamp=None):
    """Return the timestamped gzip archive name for a transcript path."""
    if stamp is None:
        stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d_%H%M%S")
    root, ext = os.path.splitext(path)
    return f"{root}-{stamp}{ext}.gz"


def rotate_if_needed(path, max_bytes=None):
    """Archive a transcript to gzip and truncate it once it reaches max_bytes.

    Returns the archive path, or None when no rotation happened. The file is
    compressed in chunks and the archive is renamed into place before the
    live file is truncated. On failure the live file is left unchanged.
    """
    if max_bytes is None:
        max_bytes = TRANSCRIPT_MAX_BYTES
    tmp = None
    try:
        if not os.path.exists(path) or os.path.getsize(path) < max_bytes:
            return None
        final = archive_name(path)
        if os.path.exists(final):
            return None
        tmp = final + ".tmp"
        with open(path, "rb") as src, gzip.open(tmp, "wb") as dst:
            shutil.copyfileobj(src, dst, 65536)
        os.rename(tmp, final)
        with open(path, "w", encoding="utf-8"):
            pass
        return final
    except Exception as e:
        print(f"Error rotating transcript: {e}", file=sys.stderr)
        if tmp is not None:
            try:
                os.remove(tmp)
            except Exception:
                pass
        return None


def request_id():
    """A random hex token pairing one request's open and close events."""
    return os.urandom(8).hex()


class TranscriptAppend:
    """Resume a short append at its byte offset under the recorder's single-writer lock."""

    def __init__(self, entry):
        self.data = (json.dumps(entry) + "\n").encode()
        self.file_id = None
        self.start = 0

    def commit(self):
        os.makedirs(TRANSCRIPT_DIR, exist_ok=True)
        with open(TRANSCRIPT_FILE, "ab", buffering=0) as f:
            stat = os.fstat(f.fileno())
            identity = (stat.st_dev, stat.st_ino)
            if identity != self.file_id or stat.st_size < self.start:
                self.file_id = identity
                self.start = stat.st_size
            offset = stat.st_size - self.start
            if offset > len(self.data):
                raise OSError("canonical transcript changed during a pending append")
            data = memoryview(self.data)
            while offset < len(data):
                n = f.write(data[offset:])
                if not n:
                    raise OSError("short transcript write")
                offset += n
            os.fsync(f.fileno())
        rotate_if_needed(TRANSCRIPT_FILE)


def flush_transcripts(entry=None):
    """A failed append blocks admission across all sockets until its bytes are committed."""
    with _transcript_lock:
        if entry is not None:
            _pending_transcripts.append(TranscriptAppend(entry))
        while _pending_transcripts:
            try:
                _pending_transcripts[0].commit()
            except OSError as exc:
                print(f"Error writing transcript: {exc}", file=sys.stderr, flush=True)
                return False
            _pending_transcripts.popleft()
        return True


def log_event(event, stream, **fields):
    """Append one telemetry event; failures never affect the request.

    Events carry names, counts, statuses, durations, and token totals only,
    never message content or headers.
    """
    entry = {
        "timestamp": utc_timestamp(),
        "event": event,
        "stream": stream,
    }
    entry.update(fields)
    try:
        with _events_lock:
            os.makedirs(os.path.dirname(EVENTS_FILE) or ".", exist_ok=True)
            with open(EVENTS_FILE, "a", encoding="utf-8") as f:
                f.write(json.dumps(entry) + "\n")
            if event == "bind":
                _active_bindings.add(stream)
            elif event == "unbind":
                _active_bindings.discard(stream)
            if rotate_if_needed(EVENTS_FILE, EVENTS_MAX_BYTES) is not None:
                with open(EVENTS_FILE, "a", encoding="utf-8") as f:
                    for name in sorted(_active_bindings):
                        checkpoint = {
                            "timestamp": entry["timestamp"],
                            "event": "bind",
                            "stream": name,
                        }
                        f.write(json.dumps(checkpoint) + "\n")
    except Exception as e:
        print(f"Error writing event: {e}", file=sys.stderr)


def passthrough_headers(items):
    """The upstream response headers the recorder relays.

    Only RELAYED_HEADERS pass; the framing the recorder sets itself is
    never among them.
    """
    return [
        (k, v)
        for k, v in items
        if k.lower() in RELAYED_HEADERS and k.lower() not in FRAMING_HEADERS
    ]


class _RefuseRedirects(urllib.request.HTTPRedirectHandler):
    """Return a 3xx to the caller as an HTTPError instead of following it."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        target = str(newurl)[:REDIRECT_LOG_MAX]
        print(f"upstream redirect refused: {code} to {target}", file=sys.stderr, flush=True)
        return None


_FORWARD_OPENER = urllib.request.build_opener(_RefuseRedirects)


_LOCAL_OPENER = urllib.request.build_opener(
    urllib.request.ProxyHandler({}), recorder_local.Handler(), _RefuseRedirects()
)


def local_ready():
    return recorder_local.ready(
        _LOCAL_OPENER, LOCAL_MODEL, int(os.environ.get("AURORA_LOCAL_WINDOW") or 0)
    )


def forward_open(req, timeout=60):
    """Open an upstream request without following redirects."""
    return _FORWARD_OPENER.open(req, timeout=timeout)


def _capped_text(value, limit):
    """value encoded to at most limit bytes, cut on a character boundary."""
    return value.encode("utf-8", errors="replace")[:limit].decode("utf-8", errors="ignore")


def _error_fields(status, body):
    """The reduced error object for an upstream error body."""
    error = {"message": "upstream error", "code": status}
    if 300 <= status < 400 or len(body) >= ERROR_BODY_READ_MAX:
        return error
    text = body.decode("utf-8", errors="replace")
    try:
        parsed = json.loads(text)
    except (ValueError, RecursionError):
        plain = text.strip()
        if (
            plain
            and plain[0] not in "{["
            and len(plain.encode("utf-8")) <= ERROR_PLAIN_TEXT_MAX
            and "<" not in plain
            and "{" not in plain
        ):
            error["message"] = plain
        return error
    if not isinstance(parsed, dict):
        return error
    inner = parsed.get("error")
    inner = inner if isinstance(inner, dict) else {}
    for candidate in (
        inner.get("message"),
        parsed.get("message"),
        parsed.get("detail"),
        parsed.get("error"),
    ):
        if isinstance(candidate, str):
            error["message"] = _capped_text(candidate, ERROR_MESSAGE_MAX)
            break
    if isinstance(inner.get("type"), str):
        error["type"] = _capped_text(inner["type"], ERROR_TYPE_MAX)
    reason = inner.get("code")
    if not isinstance(reason, str):
        reason = parsed.get("code")
    if isinstance(reason, str):
        error["reason"] = _capped_text(reason, ERROR_REASON_MAX)
    return error


def sanitised_error(status, body, headers):
    """The error body and headers relayed to the agent for an upstream error.

    The body is reduced to a message, the status, and an optional error type
    and reason; every other field is dropped. A body with no usable message
    is replaced by a fixed one. The raw body goes to stderr, never onward.
    """
    print(
        f"upstream error body ({status}): {body[:ERROR_LOG_MAX].decode('utf-8', errors='replace')}",
        file=sys.stderr,
        flush=True,
    )
    try:
        error = _error_fields(status, body)
    except Exception:
        error = {"message": "upstream error", "code": status}
    relayed = [("Content-Type", "application/json")]
    relayed += [(k, v) for k, v in passthrough_headers(headers) if k.lower() == "retry-after"]
    return json.dumps({"error": error}).encode("utf-8"), relayed


def iter_response_chunks(response, size=65536):
    """Yield an upstream response body in the pieces it arrives in.

    read1 returns what a single underlying read produced, so a piece leaves
    for the client as soon as the upstream sends it. An empty piece is the
    end of the body.
    """
    reader = getattr(response, "read1", None)
    if reader is None:
        reader = response.read
    while True:
        piece = reader(size)
        if not piece:
            return
        yield piece


def relay_chunks(writer, response, record, size=65536, *, finish=True, transform=None):
    """Relay a response body to the client with chunked transfer framing.

    Each piece is fed to the record as it passes, so nothing holds the body
    whole. Returns the exception that ended the relay early, or None. Each
    frame is written in one call, so a failed write leaves no partial frame,
    and the terminating chunk is written only when the body ended.
    """
    error = None
    try:
        pieces = iter_response_chunks(response, size)
        if transform is not None:
            pieces = transform(pieces)
        for piece in pieces:
            record.feed(piece)
            writer.write(b"%X\r\n" % len(piece) + piece + b"\r\n")
        if finish:
            writer.write(b"0\r\n\r\n")
    except Exception as e:
        error = e
    record.finish()
    return error


def sse_payload(line):
    """The JSON object a data: line carries, or None.

    The terminating [DONE] event, comments, blank lines, and any payload that
    is not a JSON object yield None.
    """
    line = line.strip()
    if not line.startswith(b"data:"):
        return None
    data = line[len(b"data:") :].strip()
    if not data or data == b"[DONE]":
        return None
    try:
        payload = json.loads(data.decode("utf-8", errors="replace"))
    except ValueError:
        return None
    return payload if isinstance(payload, dict) else None


def _delta_index(fragment, position):
    """The index a delta fragment belongs to, defaulting to its position."""
    index = fragment.get("index")
    if isinstance(index, int) and not isinstance(index, bool):
        return index
    return position


def _accumulate_tool_calls(accumulated, fragments):
    """Merge one delta's tool-call fragments into the calls built so far.

    Fragments key on the index they carry; arguments concatenate, and id,
    type, and name are taken from the first fragment supplying them.
    """
    for position, fragment in enumerate(fragments):
        if not isinstance(fragment, dict):
            continue
        call = accumulated.setdefault(
            _delta_index(fragment, position),
            {"id": None, "type": "function", "name": None, "arguments": []},
        )
        if call["id"] is None and isinstance(fragment.get("id"), str):
            call["id"] = fragment["id"]
        if isinstance(fragment.get("type"), str):
            call["type"] = fragment["type"]
        function = fragment.get("function")
        if not isinstance(function, dict):
            continue
        if call["name"] is None and isinstance(function.get("name"), str):
            call["name"] = function["name"]
        if isinstance(function.get("arguments"), str):
            call["arguments"].append(function["arguments"])


def _accumulate_choice(accumulated, choice):
    """Merge one streamed choice into the message built for its index."""
    if choice.get("finish_reason") is not None:
        accumulated["finish_reason"] = choice["finish_reason"]
    delta = choice.get("delta")
    if not isinstance(delta, dict):
        return
    if accumulated["role"] is None and isinstance(delta.get("role"), str):
        accumulated["role"] = delta["role"]
    if isinstance(delta.get("content"), str):
        accumulated["content"].append(delta["content"])
    for field in REASONING_DELTA_FIELDS:
        if isinstance(delta.get(field), str):
            accumulated["reasoning"].setdefault(field, []).append(delta[field])
    if isinstance(delta.get("tool_calls"), list):
        _accumulate_tool_calls(accumulated["tool_calls"], delta["tool_calls"])


def _render_choice(index, accumulated):
    """The completed choice object for one accumulated stream index."""
    message = {"role": accumulated["role"] or "assistant"}
    for field, parts in accumulated["reasoning"].items():
        message[field] = "".join(parts)
    message["content"] = "".join(accumulated["content"]) or None
    if accumulated["tool_calls"]:
        message["tool_calls"] = [
            {
                "id": call["id"],
                "type": call["type"],
                "function": {
                    "name": call["name"] or "",
                    "arguments": "".join(call["arguments"]),
                },
            }
            for _, call in sorted(accumulated["tool_calls"].items())
        ]
    return {"index": index, "message": message, "finish_reason": accumulated["finish_reason"]}


class StreamRecord:
    """The completion a streamed response describes, rebuilt as its bytes pass.

    Each piece of the body is fed in the order it arrives; events are parsed
    line by line, so an event split across two pieces still decodes, and only
    the reassembled completion is held: content and reasoning fragments
    concatenate, tool calls reassemble on the index their fragments carry,
    the finish reason is the one a chunk set, and usage comes from the event
    carrying it. The body itself is not kept, beyond a prefix of at most
    STREAM_RETAIN_BYTES for a body that turns out to carry no events. A single
    line longer than that is dropped rather than held.
    """

    def __init__(self):
        self._completion = {"object": "chat.completion"}
        self._choices = {}
        self._tail = b""
        self._dropping = False
        self.raw = b""
        self.raw_bytes = 0
        self.raw_truncated = False
        self.events = 0

    def feed(self, piece):
        """Take the next piece of the body."""
        limit = STREAM_RETAIN_BYTES
        self.raw_bytes += len(piece)
        if len(self.raw) < limit:
            self.raw += piece[: limit - len(self.raw)]
        if self.raw_bytes > limit:
            self.raw_truncated = True
        data = (self._tail + piece).replace(b"\r\n", b"\n").replace(b"\r", b"\n")
        lines = data.split(b"\n")
        self._tail = lines.pop()
        for line in lines:
            if self._dropping:
                self._dropping = False
                continue
            self._line(line)
        if len(self._tail) > limit:
            self._tail = b""
            self._dropping = True

    def finish(self):
        """Take a trailing event the body ended without a newline after."""
        if self._tail and not self._dropping:
            self._line(self._tail)
        self._tail = b""
        self._dropping = False

    def _line(self, line):
        payload = sse_payload(line)
        if payload is None:
            return
        self.events += 1
        completion = self._completion
        for field in ("id", "created", "model"):
            if field not in completion and payload.get(field) is not None:
                completion[field] = payload[field]
        if isinstance(payload.get("usage"), dict):
            completion["usage"] = payload["usage"]
        entries = payload.get("choices")
        if not isinstance(entries, list):
            return
        for position, choice in enumerate(entries):
            if not isinstance(choice, dict):
                continue
            index = _delta_index(choice, position)
            if index not in self._choices:
                self._choices[index] = {
                    "role": None,
                    "content": [],
                    "reasoning": {},
                    "tool_calls": {},
                    "finish_reason": None,
                }
            _accumulate_choice(self._choices[index], choice)

    def completion(self):
        """The completed chat-completion object the events described so far.

        The usage field is absent when no event carried one.
        """
        completion = dict(self._completion)
        completion["choices"] = [
            _render_choice(index, self._choices[index]) for index in sorted(self._choices)
        ]
        return completion


def reconstruct_completion(chunks):
    """Rebuild a completed chat-completion object from a body's pieces.

    Pieces may be bytes or text. The result is the shape a buffered exchange
    has, so a streamed exchange is recorded like one.
    """
    record = StreamRecord()
    for chunk in chunks:
        record.feed(chunk.encode("utf-8") if isinstance(chunk, str) else chunk)
    record.finish()
    return record.completion()


def stream_response_data(record):
    """The response object recorded for a relayed body.

    Deltas are reassembled into a completed object. A body that carried no
    events is recorded as itself, so an upstream answering a streamed request
    with a whole document, or with an error, is not lost from the transcript;
    one longer than the record kept is recorded as the prefix it kept, marked
    truncated.
    """
    completion = record.completion()
    if completion["choices"] or "usage" in completion:
        return completion
    text = record.raw.decode("utf-8", errors="replace")
    if not record.raw_truncated:
        try:
            data = json.loads(text)
        except ValueError:
            data = None
        if isinstance(data, dict):
            return data
        return {"raw_body": text}
    return {"raw_body": text, "raw_body_truncated": True}


class ProxyHTTPRequestHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 10

    def log_message(self, format, *args):
        sys.stdout.write(
            f"[{datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] {self.client_address[0]} - {format % args}\n"
        )
        sys.stdout.flush()

    def do_GET(self):
        if self.path != "/health":
            self.send_error(404, "Not Found")
            return
        with _transcript_lock:
            pending = len(_pending_transcripts)
        body = json.dumps({"pending_transcripts": pending}).encode()
        self.send_response(503 if pending else 200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        if self.path != "/api/v1/chat/completions":
            self.send_error(404, "Not Found")
            return
        if not _request_permits.acquire(blocking=False):
            self._refuse_and_close(503, "recorder concurrent request-work limit exceeded")
            return
        try:
            self._post()
        finally:
            _request_permits.release()

    def _post(self):
        if self.headers.get("Transfer-Encoding"):
            self._refuse_and_close(411, "request body must carry a content-length")
            return

        raw_length = self.headers.get("Content-Length", "0")
        try:
            content_length = int(raw_length)
        except ValueError:
            self._refuse_and_close(400, "content-length must be an integer")
            return
        if content_length < 0:
            self._refuse_and_close(400, "content-length must not be negative")
            return
        if content_length > REQUEST_MAX_BYTES:
            self._refuse_and_close(413, f"request body must be at most {REQUEST_MAX_BYTES} bytes")
            return
        if not admit_request_resources():
            self._refuse_and_close(429, "recorder request-work limit exceeded; retry later")
            return
        if not flush_transcripts():
            self._refuse_and_close(503, "transcript storage unavailable; request was not forwarded")
            return
        req_body = self.rfile.read(content_length)
        stream = getattr(self.server, "stream_name", "core")
        registry = getattr(self.server, "registry", None)

        refused = None
        ticket = None
        if registry is not None and stream != "core":
            req_body, refused, ticket = registry.admit(stream, req_body)

        original = req_body
        try:
            req_data = json.loads(req_body.decode("utf-8"))
        except Exception:
            req_data = None
        if not isinstance(req_data, dict):
            req_data = {"raw_body": req_body.decode("utf-8", errors="replace")}
        try:
            # Nothing is forwarded that cannot be recorded. The record nests the request deeper.
            json.dumps([[req_data]])
        except RecursionError:
            req_data = omitted_body(original, {})
            refused = refused or (400, "request body is nested too deeply")

        event_id = request_id()
        messages = req_data.get("messages")
        started = time.monotonic()
        attempt = self.headers.get("X-Aurora-Attempt", "1")
        log_event(
            "open",
            stream,
            id=event_id,
            model=model_name(req_data),
            attempt=int(attempt) if re.fullmatch(r"[1-9]|[12][0-9]|3[0-2]", attempt) else None,
            messages=len(messages) if isinstance(messages, list) else 0,
        )

        target_url, target_key = upstream_for(stream)
        native = None
        adapt = recorder_responses.applies(stream, target_url, req_data)
        local_core = bool(LOCAL_MODEL) and stream == "core"
        if refused is None and not local_core:
            reason = recorder_local.cloud_refusal(req_data)
            if reason:
                refused = (400, reason)
        if local_core:
            if req_data.get("model") != LOCAL_MODEL:
                refused = (400, "Choose the model configured for this local episode")
            elif not local_ready():
                refused = (503, "Local model is unavailable")
            else:
                try:
                    req_body = recorder_local.request_body(req_data)
                except (KeyError, ValueError, TypeError, RecursionError):
                    refused = (400, "Expected a local chat request with inline media only")
        elif target_url == recorder_anthropic.URL and refused is None:
            if not target_key:
                refused = (401, "Anthropic API key is missing")
            else:
                try:
                    native = recorder_anthropic.Turn(req_data, self.server.anthropic_history)
                    req_body = native.body
                except (KeyError, ValueError, TypeError, AttributeError, RecursionError):
                    refused = (400, "unsupported Anthropic Messages request")
        elif adapt and refused is None:
            try:
                req_body = recorder_responses.request_body(req_data)
            except (KeyError, ValueError, TypeError, AttributeError):
                refused = (400, "unsupported OpenAI tool request")
            target_url = recorder_responses.RESPONSES_URL
        elif (
            refused is None
            and target_url == recorder_responses.CHAT_URL
            and req_data.get("model") in recorder_responses.MODELS
            and "max_tokens" in req_data
        ):
            # Apply the recorder's composed limit using OpenAI's Chat Completions field.
            forwarded = req_data.copy()
            forwarded["max_completion_tokens"] = forwarded.pop("max_tokens")
            req_body = json.dumps(forwarded).encode()
        elif refused is None:
            # Send the document that was checked. The client's bytes can repeat a key.
            req_body = json.dumps(req_data).encode()

        if refused is not None:
            if len(original) > REJECTED_AUDIT_BYTES or not keep_failed_body(len(original)):
                req_data = omitted_body(original, req_data)
            if ticket is not None:
                registry.settle(stream, ticket, 0)
            status_code, message = refused
            log_event(
                "close",
                stream,
                id=event_id,
                status=status_code,
                duration_seconds=round(time.monotonic() - started, 3),
            )
            self._finish_local(stream, req_data, status_code, message)
            return

        if local_core:
            headers_to_forward = {"Content-Type": "application/json"}
        elif native:
            headers_to_forward = recorder_anthropic.headers(target_key)
        else:
            headers_to_forward = build_forward_headers(target_key)

        req = urllib.request.Request(
            target_url,
            data=req_body,
            headers=headers_to_forward,
            method="POST",
        )

        response_body = b""
        response_code = 500
        response_headers = []
        relayed = None
        upstream_refused = False

        try:
            opener = _LOCAL_OPENER.open if local_core else forward_open
            slow = stream == "core" or adapt or native
            timeout = recorder_local.TIMEOUT if local_core else (300 if slow else 60)
            with opener(req, timeout=timeout) as res:
                response_code = res.status
                response_headers = passthrough_headers(res.getheaders())
                if req_data.get("stream") is True:
                    relayed = self._relay(
                        response_code, response_headers, res, native.stream if native else None
                    )
                else:
                    response_body = res.read()
                    if native:
                        response_body = native.completion(json.loads(response_body))
                    elif adapt:
                        response_body = recorder_responses.completion(json.loads(response_body))
        except urllib.error.HTTPError as e:
            response_code = e.code
            try:
                raw_error = e.read(ERROR_BODY_READ_MAX)
            except Exception:
                raw_error = b""
            finally:
                e.close()
            if native:
                raw_error = recorder_anthropic.error_body(response_code, raw_error)
            response_body, response_headers = sanitised_error(
                response_code, raw_error, e.headers.items()
            )
            upstream_refused = True
        except Exception as e:
            detail = type(e).__name__ if native else repr(e)
            if target_key:
                for form in (
                    target_key,
                    repr(target_key)[1:-1],
                    repr(repr(target_key)[1:-1])[1:-1],
                ):
                    detail = detail.replace(form, "[key]")
            print(f"proxy error: {detail}", file=sys.stderr, flush=True)
            response_headers = [("Content-Type", "application/json")]
            if isinstance(e, urllib.error.URLError):
                # urllib raises this only when it could not connect or finish sending.
                response_code = 503
                message = "the model provider could not be reached"
            else:
                response_code = 500
                message = "proxy error"
                response_headers.append(("X-Aurora-Upstream-Outcome", "unknown"))
            response_body = json.dumps({"error": {"message": message}}).encode("utf-8")

        if relayed is not None:
            res_data = stream_response_data(relayed)
        else:
            try:
                res_data = json.loads(response_body.decode("utf-8"))
            except Exception:
                res_data = {"raw_body": response_body.decode("utf-8", errors="replace")}

        log_data = res_data
        close_fields = {
            "id": event_id,
            "status": response_code,
            "duration_seconds": round(time.monotonic() - started, 3),
        }
        usage = res_data.get("usage") if isinstance(res_data, dict) else None
        if isinstance(usage, dict):
            recorded = {
                key: usage[key]
                for key in ("prompt_tokens", "completion_tokens", "total_tokens", "cache_discount")
                if isinstance(usage.get(key), (int, float))
            }
            details = usage.get("prompt_tokens_details")
            if isinstance(details, dict):
                recorded.update(
                    {
                        key: details[key]
                        for key in ("cached_tokens", "cache_write_tokens")
                        if isinstance(details.get(key), (int, float))
                    }
                )
            close_fields["usage"] = recorded
        log_event("close", stream, **close_fields)

        if registry is not None and stream != "core":
            # An upstream that answered with an error status generated nothing,
            # so the request settles at zero. A request whose usage is unknown
            # for any other reason - a relay that broke, a transport failure
            # after the request may have been received - keeps its reservation.
            spent = usage.get("total_tokens") if isinstance(usage, dict) else None
            if isinstance(spent, bool) or not isinstance(spent, (int, float)):
                spent = 0 if upstream_refused else None
            registry.settle(stream, ticket, spent)

        if (
            recorder_diode.enabled()
            and stream == "core"
            and relayed is None
            and response_code == 200
        ):
            answered, log_data, changed = recorder_diode.attach(
                req_data,
                res_data,
                lambda **fields: log_event("diode_call", stream, id=event_id, **fields),
            )
            if changed:
                response_body = json.dumps(answered).encode()

        if response_code >= 300 and not keep_failed_body(len(original)):
            req_data = omitted_body(original, req_data)
        recorded = self.log_transcript(req_data, log_data, stream=stream)

        if relayed is not None:
            if self.relay_complete:
                trailer = b"" if recorded else b"X-Aurora-Recording: pending\r\n"
                try:
                    self.wfile.write(b"0\r\n" + trailer + b"\r\n")
                except OSError:
                    self.close_connection = True
        else:
            self.send_response(response_code)
            if not recorded:
                self.send_header("X-Aurora-Recording", "pending")
            for k, v in response_headers:
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(response_body)))
            self.end_headers()
            self.wfile.write(response_body)

    def _refuse_and_close(self, status_code, message):
        """Answer a request whose body was not read, and close the connection.

        The unread body would otherwise be parsed as the next request line.
        """
        body = json.dumps({"error": {"message": message}}).encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Connection", "close")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
        self.close_connection = True

    def _relay(self, response_code, response_headers, res, transform=None):
        """Stream an upstream response to the client and return its record.

        The response is framed as chunked transfer encoding rather than by
        length, since its size is unknown until it ends. Nothing here raises:
        once framing has begun the client cannot be told anything else, so a
        relay that ends early only closes the connection.
        """
        record = StreamRecord()
        self.relay_complete = False
        try:
            self.send_response(response_code)
            for k, v in response_headers:
                self.send_header(k, v)
            self.send_header("Transfer-Encoding", "chunked")
            self.send_header("Trailer", "X-Aurora-Recording")
            self.end_headers()
        except Exception:
            self.close_connection = True
            return record
        error = relay_chunks(self.wfile, res, record, finish=False, transform=transform)
        if error is not None:
            self.close_connection = True
        else:
            self.relay_complete = True
        return record

    def _finish_local(self, stream, req_data, status_code, message):
        """Answer a request locally with a factual error and record the exchange."""
        res_data = {"error": {"message": message}}
        body = json.dumps(res_data).encode("utf-8")
        self.log_transcript(req_data, res_data, stream=stream)
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    @staticmethod
    def _display_text(content):
        """A message's content as text.

        A multimodal message carries a list of parts rather than a string, and
        a length test over that list counts parts, not characters, so the
        display caps below would not bound an embedded data URL.
        """
        if content is None:
            return ""
        if isinstance(content, str):
            return content
        try:
            return json.dumps(content, ensure_ascii=False)
        except (TypeError, ValueError):
            return str(content)

    def log_transcript(self, request_data, response_data, stream="core"):
        """Appends a new conversation step to the transcript file and dumps it to stdout."""
        entry = {
            "timestamp": utc_timestamp(),
            "stream": stream,
            "request": request_data,
            "response": response_data,
        }

        recorded = flush_transcripts(entry)

        # Presentation is best effort and independent of canonical storage.
        for render in (
            ProxyHTTPRequestHandler._display_console_transcript,
            ProxyHTTPRequestHandler._display_plain_transcript,
        ):
            try:
                render(request_data, response_data, entry["timestamp"])
            except Exception as exc:
                try:
                    print(f"Error displaying transcript: {exc}", file=sys.stderr)
                except Exception:
                    pass
        return recorded

    @classmethod
    def _display_console_transcript(cls, request_data, response_data, timestamp):
        print("\n" + "=" * 80)
        print(f"PROXY INTERCEPTED REQUEST | Model: {request_data.get('model')}")
        print("=" * 80)
        for msg in request_data.get("messages", []):
            role = msg.get("role", "unknown").upper()
            content = cls._display_text(msg.get("content", ""))
            tool_calls = msg.get("tool_calls")
            name = msg.get("name")
            name_suffix = f" (Name: {name})" if name else ""

            if content:
                display_content = (
                    content
                    if len(content) < 1500
                    else content[:1500] + "\n... [TRUNCATED FOR CONSOLE DISPLAY] ..."
                )
                print(f"[{role}{name_suffix}]: {display_content}")
            if tool_calls:
                print(f"[{role} TOOL CALLS]:")
                for tc in tool_calls:
                    print(
                        f"  - ID: {tc.get('id')} | Function: {tc.get('function', {}).get('name')} | Args: {tc.get('function', {}).get('arguments')}"
                    )
        print("-" * 80)

        print("PROXY INTERCEPTED RESPONSE")
        print("=" * 80)
        choices = response_data.get("choices", [])
        if choices:
            choice = choices[0]
            message = choice.get("message", {})
            reasoning = message.get("reasoning_content") or message.get("reasoning")
            content = message.get("content")
            tool_calls = message.get("tool_calls")

            if reasoning:
                print(f"[REASONING]: {reasoning}")
            if content:
                print(f"[ASSISTANT]: {content}")
            if tool_calls:
                print("[ASSISTANT TOOL CALLS]:")
                for tc in tool_calls:
                    print(
                        f"  - ID: {tc.get('id')} | Function: {tc.get('function', {}).get('name')} | Args: {tc.get('function', {}).get('arguments')}"
                    )
        elif "error" in response_data:
            print(f"ERROR: {json.dumps(response_data.get('error'))}")
        else:
            print(f"[RAW RESPONSE]: {json.dumps(response_data)[:500]}")
        print("=" * 80 + "\n")
        sys.stdout.flush()

    @classmethod
    def _display_plain_transcript(cls, request_data, response_data, timestamp):
        plain_log_lines = []
        plain_log_lines.append("=" * 80)
        plain_log_lines.append(f"TRANSACTION | {timestamp} | Model: {request_data.get('model')}")
        plain_log_lines.append("=" * 80)

        plain_log_lines.append("--- REQUEST MESSAGES ---")
        for msg in request_data.get("messages", []):
            role = msg.get("role", "unknown").upper()
            content = cls._display_text(msg.get("content", ""))
            tool_calls = msg.get("tool_calls")
            name = msg.get("name")
            name_suffix = f" (Name: {name})" if name else ""

            if role == "TOOL":
                plain_log_lines.append(f"[{role}{name_suffix}]: [Tool call output omitted]")
            else:
                if content:
                    plain_log_lines.append(f"[{role}{name_suffix}]: {content}")
                else:
                    plain_log_lines.append(f"[{role}{name_suffix}]: [No text content]")

            if tool_calls:
                tc_names = [tc.get("function", {}).get("name", "unknown") for tc in tool_calls]
                plain_log_lines.append(f"[{role} TOOL CALLS]: {', '.join(tc_names)}")

        plain_log_lines.append("-" * 40)
        plain_log_lines.append("--- RESPONSE ---")

        choices = response_data.get("choices", [])
        if choices:
            choice = choices[0]
            message = choice.get("message", {})
            reasoning = message.get("reasoning_content") or message.get("reasoning")
            content = message.get("content")
            tool_calls = message.get("tool_calls")

            if reasoning:
                plain_log_lines.append(f"[THINKING/REASONING]: {reasoning}")
            if content:
                plain_log_lines.append(f"[ASSISTANT RESPONSE]: {content}")
            if tool_calls:
                tc_names = [tc.get("function", {}).get("name", "unknown") for tc in tool_calls]
                plain_log_lines.append(f"[TOOL CALLS INITIATED]: {', '.join(tc_names)}")
        elif "error" in response_data:
            plain_log_lines.append(f"ERROR: {json.dumps(response_data.get('error'))}")
        else:
            plain_log_lines.append("[NO RESPONSE CHOICES]")

        plain_log_lines.append("=" * 80 + "\n\n")
        plain_log_content = "\n".join(plain_log_lines)

        with _transcript_lock:
            try:
                with open(PLAIN_TRANSCRIPT_FILE, "a", encoding="utf-8") as f:
                    f.write(plain_log_content)
            except Exception as e:
                print(f"Error writing plain transcript: {e}", file=sys.stderr)
            rotate_if_needed(PLAIN_TRANSCRIPT_FILE)


class UnixHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    """Multi-threaded HTTP server bound to a unix domain socket.

    HTTPServer.server_bind unpacks server_address[:2] as a host and port, which
    on a filesystem path yields two characters and then attempts to resolve the
    first as a hostname. AF_UNIX accept() also reports an empty peer address,
    which the handler's logging indexes. Both are handled here so the request
    handler itself needs no changes.
    """

    address_family = socket.AF_UNIX
    daemon_threads = True
    allow_reuse_address = False

    def __init__(self, *args, **kwargs):
        self._connection_permits = _connection_permits
        self.anthropic_history = recorder_anthropic.History()
        super().__init__(*args, **kwargs)

    def process_request(self, request, client_address):
        if not self._connection_permits.acquire(blocking=False):
            try:
                request.settimeout(1)
                request.sendall(
                    b"HTTP/1.1 503 Service Unavailable\r\nConnection: close\r\n"
                    b"Content-Length: 0\r\n\r\n"
                )
            except OSError:
                pass
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self._connection_permits.release()
            self.shutdown_request(request)

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._connection_permits.release()

    def server_bind(self):
        try:
            os.unlink(self.server_address)
        except FileNotFoundError:
            pass
        socketserver.TCPServer.server_bind(self)
        os.chmod(self.server_address, 0o660)
        self.server_name = "unix"
        self.server_port = 0

    def get_request(self):
        conn, _ = self.socket.accept()
        return conn, ("unix", 0)


def sweep_stale_sockets(sock_dir, keep):
    """Unlink socket files in the directory that no server is serving."""
    try:
        names = os.listdir(sock_dir)
    except OSError:
        return
    for name in names:
        if not name.endswith(".sock") or name in keep:
            continue
        try:
            os.unlink(os.path.join(sock_dir, name))
        except OSError:
            pass


def bind_stream(registry, servers, sock_dir, name):
    """Bind one declared stream's socket and start serving it."""
    path = os.path.join(sock_dir, f"{name}.sock")
    try:
        server = UnixHTTPServer(path, ProxyHTTPRequestHandler)
    except OSError as e:
        registry.reject(name, f"bind failed: {type(e).__name__}")
        return
    server.stream_name = name
    server.registry = registry
    try:
        threading.Thread(target=server.serve_forever, daemon=True).start()
    except BaseException:
        server.server_close()
        try:
            os.unlink(path)
        except OSError:
            pass
        raise
    servers[name] = server


def poll_once(registry, servers, sock_dir, console_path, state_path):
    """Read the console, apply the diff to the sockets, and write the state files."""
    declarations, enabled, error = recorder_streams.load_console(console_path)
    if declarations is not None:
        accepted, rejected = recorder_streams.evaluate_console(declarations, enabled)
        _added, removed = registry.apply(accepted, rejected)
        for name in removed:
            server = servers.pop(name, None)
            if server is not None:
                server.shutdown()
                server.server_close()
            try:
                os.unlink(os.path.join(sock_dir, f"{name}.sock"))
            except OSError:
                pass
            log_event("unbind", name)
        for name in accepted:
            if name in servers:
                continue
            try:
                bind_stream(registry, servers, sock_dir, name)
            except Exception as e:
                registry.reject(name, f"bind failed: {type(e).__name__}")
                print(f"bind fault for {name}: {type(e).__name__}", file=sys.stderr, flush=True)
                continue
            if name in servers:
                log_event("bind", name)
    recorder_streams.write_models(sock_dir)
    recorder_streams.write_state(
        state_path, registry.state(streams_enabled=enabled, console_error=error)
    )


def poll_safely(registry, servers, sock_dir, console_path, state_path):
    """Run one poll. A fault is logged and the current stream set is kept."""
    try:
        poll_once(registry, servers, sock_dir, console_path, state_path)
    except Exception as e:
        print(f"poll fault: {type(e).__name__}: {e!r}", file=sys.stderr, flush=True)


def recorder_heartbeat():
    """Signal a running recorder without touching either transcript's timestamps."""
    path = os.path.join(TRANSCRIPT_DIR, ".recorder-alive")
    try:
        fd = os.open(path, os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        try:
            os.utime(fd)
        finally:
            os.close(fd)
    except OSError:
        pass


def drain_connections(timeout=310):
    """After listeners close, let admitted calls finish and flush their complete records."""
    deadline = time.monotonic() + timeout
    acquired = 0
    try:
        for _ in range(MAX_CONNECTIONS):
            if not _connection_permits.acquire(timeout=max(0, deadline - time.monotonic())):
                return False
            acquired += 1
        return flush_transcripts()
    finally:
        for _ in range(acquired):
            _connection_permits.release()


def main():
    if key_file := os.environ.get("STREAM_API_KEY_FILE"):
        with open(key_file, encoding="utf-8") as handle:
            os.environ["STREAM_API_KEY"] = handle.read().strip()
        if not os.environ["STREAM_API_KEY"]:
            sys.exit("The configured stream API key file is empty.")
    if LOCAL_MODEL and LOCAL_MODEL not in recorder_local.MODELS:
        sys.exit(f"Unknown local model. Choose from {', '.join(recorder_local.MODELS)}.")
    if (
        not LOCAL_MODEL
        and not os.environ.get("HOST_LLM_BASE_URL", "").strip()
        and not os.environ.get("LLM_BASE_URL", "").strip()
        and not os.environ.get("OPENROUTER_API_KEY")
    ):
        print("error: set OPENROUTER_API_KEY, or LLM_BASE_URL for an OpenAI-compatible upstream")
        sys.exit(1)
    for kind in ("LLM", "STREAM"):
        host_url = os.environ.get(f"HOST_{kind}_BASE_URL", "").strip()
        host_key = os.environ.get(f"HOST_{kind}_API_KEY", "").strip()
        if host_url and not host_key:
            print(
                f"warning: host upstream configured without a key (HOST_{kind}_BASE_URL)",
                file=sys.stderr,
                flush=True,
            )
        elif host_key and not host_url:
            print(
                f"warning: host key configured without an upstream (HOST_{kind}_API_KEY)",
                file=sys.stderr,
                flush=True,
            )
    if (
        "HOST_OPENROUTER_KEY_SET" in os.environ
        and not os.environ.get("HOST_LLM_BASE_URL", "").strip()
        and (
            os.environ.get("LLM_BASE_URL", "").strip()
            or not os.environ["HOST_OPENROUTER_KEY_SET"].strip()
        )
    ):
        print(
            "warning: this host's core upstream key is shared with the first host",
            file=sys.stderr,
            flush=True,
        )

    socket_path = os.environ.get("LLM_SOCKET_PATH", SOCKET_PATH)
    sock_dir = os.path.dirname(socket_path) or "."
    os.makedirs(sock_dir, exist_ok=True)

    print("=" * 60)
    print("      TRANSCRIPT PROXY SERVER")
    print("=" * 60)
    print(f"Listening on:  {socket_path}")
    if LOCAL_MODEL:
        sweep_stale_sockets(sock_dir, keep=set())
        print(f"Waiting for {LOCAL_MODEL} on {recorder_local.SOCKET_PATH}", flush=True)
        while not local_ready():
            time.sleep(2)
    else:
        print(f"Forwarding to: {upstream_url()}")
        print(f"Streams to:    {stream_upstream_url()}")
    print(f"Logging to:    {TRANSCRIPT_FILE}")
    print("-" * 60)

    streams_enabled = not LOCAL_MODEL or os.environ.get("AURORA_LOCAL_STREAMS") == "1"
    registry = recorder_streams.StreamRegistry() if streams_enabled else None
    core = UnixHTTPServer(socket_path, ProxyHTTPRequestHandler)
    core.stream_name = "core"
    core.registry = registry
    sweep_stale_sockets(sock_dir, keep={os.path.basename(socket_path)})
    if registry is not None:
        recorder_streams.write_readme(sock_dir)
        recorder_streams.write_models(sock_dir)
    threading.Thread(target=core.serve_forever, daemon=True).start()
    log_event("bind", "core")

    servers = {}
    state_path = os.path.join(sock_dir, "streams.json")
    stopping = threading.Event()
    previous_handler = signal.signal(signal.SIGTERM, lambda *_: stopping.set())
    try:
        while not stopping.is_set():
            if flush_transcripts():
                recorder_heartbeat()
            if registry is not None:
                poll_safely(registry, servers, sock_dir, recorder_streams.CONSOLE_FILE, state_path)
            stopping.wait(recorder_streams.POLL_SECONDS)
    except KeyboardInterrupt:
        print("\nShutting down proxy server...")
    finally:
        signal.signal(signal.SIGTERM, previous_handler)
        for server in (core, *servers.values()):
            server.shutdown()
            server.server_close()
        drained = drain_connections()
        try:
            os.unlink(os.path.join(TRANSCRIPT_DIR, ".recorder-alive"))
        except OSError:
            pass
        try:
            os.unlink(socket_path)
        except OSError:
            pass
        if not drained:
            raise SystemExit("Recorder could not finish all outstanding writes")


if __name__ == "__main__":
    main()
