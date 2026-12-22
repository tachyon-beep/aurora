"""The tool names the diode and the video service answer, and the private protocol they share."""

import base64
import json
import os
import socket
import socketserver
import stat
import struct
import sys

PREFIX = "diode_"
# Requests in an hour for all agents together. The environment can set each one.
HOURLY_LIMITS = {
    "DIODE_HOURLY_MAX": 20,
    "SPEECH_HOURLY_MAX": 4,
    "VIDEO_HOURLY_MAX": 1,
    "VIDEO_MISSING_HOURLY_MAX": 5,
    "VIDEO_STILL_HOURLY_MAX": 10,
    "VIDEO_TEXT_HOURLY_MAX": 8,
}
VIDEO_PREFIX = "video_"
REQUEST_LIMIT = 256 * 1024
RESPONSE_LIMIT = 16 * 1024 * 1024
FILE_LIMIT = 8 * 1024 * 1024
TEXT_LIMIT = 512 * 1024
# The most bytes of an address or a query that leave the container in one call.
QUERY_LIMIT = 2000
LENGTH = struct.Struct("!I")

# Tool name: diode command, parameters in the command's order, what the answer is.
TOOLS = {
    "diode_fetch": ("fetchhttp", ("url",), "the main content of a web page, as markdown"),
    "diode_links": ("fetchlinks", ("url",), "the links on a web page"),
    "diode_feed": ("fetchrss", ("url",), "the titles and links in an rss or atom feed"),
    "diode_news": ("", ("source",), "current headlines from one source"),
    "diode_wikipedia": ("wikipedia", ("title",), "the wikipedia summary for a title"),
    "diode_arxiv": ("arxiv", ("query",), "recent paper titles and summaries"),
    "diode_weather": ("weather", ("coordinates",), "current weather conditions"),
    "diode_airquality": ("airquality", ("coordinates",), "current air quality"),
    "diode_tides": ("tides", ("coordinates",), "the state of the sea"),
    "diode_nearby": ("nearby", ("coordinates", "radius_m"), "named features around a point"),
    "diode_time": ("time", (), "the current utc time"),
    "diode_entropy": ("entropy", ("count",), "random bytes as hex, from 1 to 256 of them"),
    "diode_quakes": ("quakes", (), "recent earthquakes"),
    "diode_solarwind": ("solarwind", (), "current solar wind conditions"),
    "diode_booksearch": ("gutensearch", ("query",), "public domain book titles and ids"),
    "diode_book": ("gutenberg", ("id",), "a public domain book, as a text file"),
    "diode_commons": ("commons", ("title",), "a wikimedia commons media file"),
    "diode_clone": ("clone", ("repository", "ref"), "a public github repository, as a tar.gz file"),
    "diode_publish": ("publish", ("text",), "makes text available outside the container"),
    "diode_post": ("post", ("markdown",), "makes an article available outside the container"),
    "diode_speak": ("speak", ("text",), "makes text available outside the container as audio"),
}

VIDEO_TOOLS = {
    "video_search": ("search", ("query",), "ids, durations, channels and titles of videos"),
    "video_transcript": ("transcript", ("id", "start", "end"), "the timed transcript of a video"),
    "video_watch": ("watch", ("id",), "selects a video and returns its duration"),
    "video_still": ("still", ("seconds",), "one frame of the selected video, as a jpg file"),
}


def command_line(name, arguments, tools=TOOLS):
    """The service's command for a listed call. Raises ValueError with the tool's usage."""
    command, parameters, _ = tools[name]
    values = {k: v for k, v in arguments.items() if v is not None and v != ""}
    if len(parameters) == 1 and len(values) == 1:
        # One parameter leaves no doubt about which value is meant, whatever its name.
        values = {parameters[0]: next(iter(values.values()))}
    usable = all(type(v) in (str, int, float) for v in values.values())
    # Commands take their values by position, so a value cannot follow an omitted one.
    count = max(len(values), min(len(parameters), 1))
    if not usable or values.keys() != set(parameters[:count]):
        raise ValueError(f"usage: {name}({', '.join(parameters)})")
    words = [str(values[p]) for p in parameters if p in values]
    return " ".join([command, *words] if command else words)


def read_message(stream, limit):
    """One length-prefixed JSON object of at most limit bytes."""
    header = stream.read(LENGTH.size)
    if len(header) != LENGTH.size:
        raise OSError("missing message")
    (size,) = LENGTH.unpack(header)
    if not 0 < size <= limit:
        raise ValueError("message size out of bounds")
    raw = stream.read(size)
    if len(raw) != size:
        raise OSError("incomplete message")
    message = json.loads(raw)
    if not isinstance(message, dict):
        raise TypeError("expected an object")
    return message


def pack_message(message, limit):
    raw = json.dumps(message, ensure_ascii=True, allow_nan=False).encode()
    if len(raw) > limit:
        raise ValueError("message too large")
    return LENGTH.pack(len(raw)) + raw


def hourly_limit(name, environ=os.environ):
    """One of HOURLY_LIMITS, as the environment sets it."""
    try:
        return max(0, int((environ.get(name) or "").strip()))
    except ValueError:
        return HOURLY_LIMITS[name]


def ask(name, arguments, timeout, path):
    """Send one call to a service and return its answer."""
    payload = pack_message({"name": name, "arguments": arguments}, REQUEST_LIMIT)
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
        conn.settimeout(timeout)
        conn.connect(path)
        conn.sendall(payload)
        with conn.makefile("rb") as stream:
            return read_message(stream, RESPONSE_LIMIT)


def answered(name, command, text, files=()):
    """The answer to one call: bounded text that names the tool, and at most one file."""
    text = text.replace(f"usage: {command.split(None, 1)[0]} ", f"usage: {name} ", 1)
    file = None
    if files:
        filename, data = files[0]
        if len(data) > FILE_LIMIT:
            text = f"refused: file exceeds {FILE_LIMIT} bytes"
        else:
            file = {"name": filename, "data": base64.b64encode(data).decode("ascii")}
    raw = text.encode("utf-8", "replace")
    if len(raw) > TEXT_LIMIT:
        text = raw[:TEXT_LIMIT].decode("utf-8", "ignore") + "\n[truncated]"
    return {"handled": True, "text": text, "file": file}


class CallRequest(socketserver.StreamRequestHandler):
    timeout = 10

    def handle(self):
        try:
            message = read_message(self.rfile, REQUEST_LIMIT)
            name, arguments = message["name"], message["arguments"]
            if not isinstance(name, str) or not isinstance(arguments, dict):
                raise TypeError("expected a name and arguments")
            reply = self.server.answer(name, arguments)
        except Exception as e:
            print(f"call fault: {type(e).__name__}: {e!r}", file=sys.stderr, flush=True)
            reply = {"handled": True, "text": "Error: the call failed.", "file": None}
        try:
            self.wfile.write(pack_message(reply, RESPONSE_LIMIT))
        except (OSError, ValueError) as e:
            print(f"call reply fault: {type(e).__name__}", file=sys.stderr, flush=True)


class CallServer(socketserver.UnixStreamServer):
    """Answers one call at a time on a private socket. The recorders of all agents share it."""

    request_queue_size = 64

    def __init__(self, path, answer):
        try:
            if not stat.S_ISSOCK(os.lstat(path).st_mode):
                raise ValueError("expected a private socket path")
            os.unlink(path)
        except FileNotFoundError:
            pass
        self.answer = answer
        super().__init__(path, CallRequest)
        os.chmod(path, 0o600)
