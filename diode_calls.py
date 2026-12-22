"""The tool names the diode answers, and the private socket the recorder reaches it on."""

import json
import socket
import struct

SOCKET = "/diode_call/call.sock"
PREFIX = "diode_"
REQUEST_LIMIT = 256 * 1024
RESPONSE_LIMIT = 16 * 1024 * 1024
FILE_LIMIT = 8 * 1024 * 1024
TEXT_LIMIT = 512 * 1024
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


def command_line(name, arguments):
    """The diode command for a listed tool call. Raises ValueError with the tool's usage."""
    command, parameters, _ = TOOLS[name]
    values = {k: v for k, v in arguments.items() if v is not None and v != ""}
    if len(parameters) == 1 and len(values) == 1:
        # One parameter leaves no doubt about which value is meant, whatever its name.
        values = {parameters[0]: next(iter(values.values()))}
    usable = all(type(v) in (str, int, float) for v in values.values())
    required = parameters[:1]
    if not usable or not values.keys() <= set(parameters) or not values.keys() >= set(required):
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


def ask(name, arguments, timeout, path=SOCKET):
    """Send one call to the diode and return its answer."""
    payload = pack_message({"name": name, "arguments": arguments}, REQUEST_LIMIT)
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
        conn.settimeout(timeout)
        conn.connect(path)
        conn.sendall(payload)
        with conn.makefile("rb") as stream:
            return read_message(stream, RESPONSE_LIMIT)
