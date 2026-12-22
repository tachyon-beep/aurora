import base64
import datetime
import errno
import http.client
import ipaddress
import json
import math
import os
import re
import secrets
import socket
import socketserver
import stat
import sys
import tempfile
import time
import urllib.error
import urllib.request
from urllib.parse import quote, urljoin, urlparse

import diode_calls

DIODE_DIR = os.environ.get("DIODE_DIR", "/diode")
CONSOLE_FILE = os.path.join(DIODE_DIR, "console.json")
STATE_FILE = os.path.join(DIODE_DIR, "state.json")
HELP_FILE = os.path.join(DIODE_DIR, "HELP.md")
OUTPUT_DIR = os.path.join(DIODE_DIR, "output")
PUBLISHED_DIR = os.path.join(DIODE_DIR, "published")
BLOG_DIR = os.path.join(DIODE_DIR, "blog")
SPOKEN_DIR = os.path.join(DIODE_DIR, "spoken")
PENDING_FILE = os.path.join(DIODE_DIR, "pending.json")
BLIND_TEXT_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "blind_eternities.txt")

POLL_SECONDS = 5
FETCH_TIMEOUT = 15
MAX_RESPONSE_BYTES = 2_000_000
DEFAULT_FETCH_LIMIT = 1
FETCH_WINDOW = 3600
DIODE_LIMIT_MAX = 120

OUTPUT_NAME_MAX_BYTES = 160

UNKNOWN_COMMAND = "unknown command: {name}"

FEED_ITEM_CAP = 20
FEED_TITLE_CAP = 300
FEED_SUMMARY_CAP = 500
PUBLISH_TEXT_CAP = 4000
POST_TEXT_CAP = 20_000

ECHO_DELAY_MAX = 31536000
ECHO_TEXT_CAP = 4000
DEFERRED_COMMAND_CAP = 500
PENDING_MAX = 32
PENDING_FILE_MAX_BYTES = 2_000_000
CONSOLE_MAX_BYTES = 1_048_576
DEFERRING_COMMANDS = ("echo", "later")

CLONE_URL_TEMPLATE = "https://codeload.github.com/{owner}/{repo}/tar.gz/{ref}"
CLONE_MAX_BYTES_DEFAULT = 50_000_000
CLONE_NAME_PATTERN = re.compile(r"\A[A-Za-z0-9](?:[A-Za-z0-9._-]{0,99})\Z")
CLONE_REF_PATTERN = re.compile(r"\A[A-Za-z0-9](?:[A-Za-z0-9._/-]{0,199})\Z")

QUAKES_URL = "https://earthquake.usgs.gov/earthquakes/feed/v1.0/summary/2.5_day.geojson"
SOLARWIND_URL = "https://services.swpc.noaa.gov/products/summary/solar-wind-speed.json"

NEARBY_RADIUS_DEFAULT = 1000
NEARBY_RADIUS_MAX = 10000
# A fixed template: only numbers are interpolated, so no query language crosses
# the diode.
NEARBY_URL_TEMPLATE = (
    "https://overpass-api.de/api/interpreter?data="
    "%5Bout%3Ajson%5D%5Btimeout%3A25%5D%3B"
    "node%28around%3A{radius}%2C{lat}%2C{lon}%29%5Bname%5D%3B"
    "out%20{cap}%3B"
)

BOOK_URL_TEMPLATE = "https://www.gutenberg.org/ebooks/{book_id}.txt.utf-8"
BOOK_MAX_BYTES = 2_000_000
BOOK_ID_PATTERN = re.compile(r"\A[0-9]{1,10}\Z")

COMMONS_URL_TEMPLATE = "https://commons.wikimedia.org/wiki/Special:FilePath/{title}"
IMAGE_MAX_BYTES = 10_000_000
MEDIA_EXTENSION_PATTERN = re.compile(r"\A[a-z0-9]{1,5}\Z")

SPEECH_URL_TEMPLATE = (
    "https://api.elevenlabs.io/v1/text-to-speech/{voice}?output_format=mp3_44100_128"
)
SPEECH_VOICE_DEFAULT = "JBFqnCBsd6RMkjVDRZzb"
SPEECH_MODEL_DEFAULT = "eleven_multilingual_v2"
SPEECH_TEXT_CAP = 300
MAX_AUDIO_BYTES = 2_000_000
SPOKEN_KEEP = 20
SPEECH_LIMIT_MAX = 20
VOICE_ID_PATTERN = re.compile(r"\A[A-Za-z0-9_-]{1,64}\Z")


def _default_resolver(host):
    """Resolve a hostname to its IP address strings."""
    infos = socket.getaddrinfo(host, None)
    return [info[4][0] for info in infos]


def classify_url(url, resolver=_default_resolver):
    """Return (ok, reason). ok is False for non-http(s) or non-public targets.

    This preflight provides early refusal messages. The HTTP transport also
    validates its own DNS answer and connects directly to those numeric
    addresses, so a DNS change after this check cannot bypass the policy.
    """
    try:
        parsed = urlparse(url)
    except Exception as e:
        return False, f"unparseable url: {e}"
    if parsed.scheme not in ("http", "https"):
        return False, f"scheme not allowed: {parsed.scheme or '(none)'}"
    host = parsed.hostname
    if not host:
        return False, "no host"
    try:
        addrs = resolver(host)
    except Exception as e:
        return False, f"resolution failed: {e}"
    return _classify_addresses(addrs)


def _classify_addresses(addrs):
    """Apply the same destination policy to preflight and connection answers."""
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


def check_rate_limit(history, now, limit, window):
    """Token-bucket-ish check. Returns (allowed, new_history).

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


def budget_status(history, now, window, limit=None):
    """Use of the network operation budget over the window.

    Prunes the history to the window rather than trusting the caller's list, so a
    quiet period lowers the count with no command having run. A limit, when
    given, is carried so the allowance is readable without spending against it.
    """
    recent = [t for t in history if now - t < window]
    oldest = None
    if recent:
        oldest = max(0, math.ceil(window - (now - min(recent))))
    status = {
        "used": len(recent),
        "window_seconds": window,
        "oldest_expires_in_seconds": oldest,
    }
    if limit is not None:
        status["limit"] = limit
    return status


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


def fetch_limit(variables):
    """The hourly network operation limit from the console, or the default when unusable."""
    value = variables.get("fetch_budget", DEFAULT_FETCH_LIMIT)
    if isinstance(value, bool):
        return DEFAULT_FETCH_LIMIT
    if isinstance(value, float) and not (math.isfinite(value) and value.is_integer()):
        return DEFAULT_FETCH_LIMIT
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return DEFAULT_FETCH_LIMIT


def diode_limit_max():
    """The hourly ceiling on network operations, from the environment.

    Not settable from the console; the console budget is clamped to it.
    """
    raw = os.environ.get("DIODE_HOURLY_MAX", "").strip()
    if not raw:
        return DIODE_LIMIT_MAX
    try:
        return max(0, int(raw))
    except ValueError:
        return DIODE_LIMIT_MAX


def rate_limited_message(limit, history, now, window):
    """The refusal text for an exhausted budget, carrying the wait when one is known."""
    text = f"rate limited: at most {limit} network operation(s) per hour"
    seconds = budget_status(history, now, window)["oldest_expires_in_seconds"]
    if seconds is None:
        return text
    return f"{text}; next available in {seconds} seconds"


def command_word(command):
    """The command name at the head of a command string."""
    parts = command.split(None, 1)
    return parts[0] if parts else ""


def parse_delay(arg):
    """Split a leading delay off an argument; None when there is not one.

    The delay is either a whole number of seconds or an absolute UTC date as
    YYYY-MM-DD, which is converted to the seconds remaining until it.
    """
    parts = arg.split(None, 1)
    if len(parts) != 2:
        return None
    rest = parts[1].strip()
    if not rest:
        return None
    token = parts[0]
    try:
        seconds = int(token)
    except ValueError:
        try:
            when = datetime.datetime.strptime(token, "%Y-%m-%d").replace(
                tzinfo=datetime.timezone.utc
            )
        except ValueError:
            return None
        seconds = int(when.timestamp() - time.time())
    if not 0 <= seconds <= ECHO_DELAY_MAX:
        return None
    return seconds, rest


def load_pending():
    """Read the deferred item list from PENDING_FILE; empty on missing or malformed."""
    raw, reason = _read_agent_file(PENDING_FILE, PENDING_FILE_MAX_BYTES)
    if reason is not None:
        return []
    try:
        data = json.loads(
            raw.decode("utf-8"), parse_constant=_reject_constant, parse_float=_reject_float
        )
    except (ValueError, RecursionError, OverflowError):
        return []
    if not isinstance(data, list):
        return []
    items = []
    for item in data:
        if len(items) >= PENDING_MAX:
            break
        if not isinstance(item, dict) or "due" not in item:
            continue
        kind = item.get("kind")
        if kind == "echo" and isinstance(item.get("text"), str):
            items.append(
                {
                    "due": item["due"],
                    "kind": "echo",
                    "text": item["text"][:ECHO_TEXT_CAP],
                }
            )
        elif kind == "command" and isinstance(item.get("command"), str):
            items.append(
                {
                    "due": item["due"],
                    "kind": "command",
                    "command": item["command"][:DEFERRED_COMMAND_CAP],
                }
            )
    return items


def _replace_file(path, write):
    """Write path through a temporary file and one os.replace.

    write(f) fills the temporary text file. A write interrupted partway leaves
    the existing file as it was, so a reader after a crash sees the previous
    contents rather than a truncated file it would have to discard. A pipe or
    other file at path is replaced rather than opened, so nothing blocks.
    """
    try:
        mode = os.stat(path).st_mode & 0o777
    except OSError:
        mode = 0o644
    directory = os.path.dirname(path) or "."
    fd, tmp = tempfile.mkstemp(prefix=f".{os.path.basename(path)}.", suffix=".tmp", dir=directory)
    try:
        os.fchmod(fd, mode)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            write(f)
        os.replace(tmp, path)
    finally:
        try:
            os.remove(tmp)
        except FileNotFoundError:
            pass


def _replace_json(path, data):
    """Write data to path as JSON through a temporary file and one os.replace."""
    _replace_file(path, lambda f: json.dump(data, f, indent=2))


def _replace_text(path, text):
    """Write text to path through a temporary file and one os.replace."""
    _replace_file(path, lambda f: f.write(text))


def _open_output_directory(path):
    """Create a directory this service writes into and open it without following a link.

    The agent can replace the directory. A link or other file at path is removed.
    """
    try:
        if not stat.S_ISDIR(os.lstat(path).st_mode):
            os.unlink(path)
    except FileNotFoundError:
        pass
    os.makedirs(path, exist_ok=True)
    return os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)


def _write_result(directory, name, data):
    """Write data to a file in directory and return its path. Never writes through a link.

    The agent owns these directories and can predict the names, so a link it leaves there
    must not decide where the bytes go. The temporary file and the replace are relative to the
    opened directory, and an existing entry with the name is replaced rather than opened.
    """
    if isinstance(data, str):
        data = data.encode("utf-8")
    dfd = _open_output_directory(directory)
    tmp = f".{secrets.token_hex(8)}.tmp"
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644, dir_fd=dfd)
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(data)
            os.replace(tmp, name, src_dir_fd=dfd, dst_dir_fd=dfd)
        except BaseException:
            try:
                os.unlink(tmp, dir_fd=dfd)
            except OSError:
                pass
            raise
    finally:
        os.close(dfd)
    return os.path.join(directory, name)


def save_pending(items):
    """Write the deferred item list to PENDING_FILE."""
    _replace_json(PENDING_FILE, items)


def due_pending(items, now):
    """Split a deferred item list into (due, still waiting) at now.

    An item without a usable due time is in neither list, so a malformed entry
    leaves the queue instead of wedging in it.
    """
    due, waiting = [], []
    for item in items:
        try:
            when = float(item.get("due"))
        except (AttributeError, TypeError, ValueError, OverflowError):
            continue
        if not math.isfinite(when):
            continue
        if when <= now:
            due.append(item)
        else:
            waiting.append(item)
    return due, waiting


def _gate_always(variables):
    """Gate function that always returns True."""
    return True


def _speech_gate(variables):
    """Gate function for speak: the operator's configuration and the console variable."""
    return speech_configured() and bool(variables.get("enable_speech"))


NEWS_SOURCES = {
    "abc": ("abc.net.au", "https://www.abc.net.au/news/feed/51120/rss.xml"),
    "bbc": ("bbc.co.uk", "https://feeds.bbci.co.uk/news/world/rss.xml"),
    "aljazeera": ("aljazeera.com", "https://www.aljazeera.com/xml/rss/all.xml"),
    "nhk": ("nhk.or.jp", "https://www3.nhk.or.jp/rss/news/cat0.xml"),
    "lemonde": ("lemonde.fr", "https://www.lemonde.fr/rss/une.xml"),
    "dw": ("dw.com", "https://rss.dw.com/rdf/rss-de-all"),
    "elpais": (
        "elpais.com",
        "https://feeds.elpais.com/mrss-s/pages/ep/site/elpais.com/portada",
    ),
    "thehindu": ("thehindu.com", "https://www.thehindu.com/feeder/default.rss"),
    "g1": ("g1.globo.com", "https://g1.globo.com/rss/g1/"),
    "allafrica": (
        "allafrica.com",
        "https://allafrica.com/tools/headlines/rdf/latest/headlines.rdf",
    ),
}


def _news_gate(variables):
    return bool(variables.get("enable_news"))


def _instruments_gate(variables):
    return bool(variables.get("enable_instruments"))


def _library_gate(variables):
    return bool(variables.get("enable_library"))


def _map_gate(variables):
    """Whether the map commands are available."""
    return bool(variables.get("enable_map"))


COMMANDS = {
    "help": {"gate": _gate_always, "help": "help -> write the current command list to HELP.md"},
    "fetchhttp": {
        "gate": _gate_always,
        "help": "fetchhttp <url> -> fetch a page, return main content as markdown to output/",
    },
    "fetchlinks": {
        "gate": lambda v: bool(v.get("enable_fetchlinks")),
        "help": "fetchlinks <url> -> return the links found on a page",
    },
    "time": {
        "gate": lambda v: bool(v.get("enable_clock")),
        "help": "time -> return the current UTC time",
    },
    "fetchrss": {
        "gate": lambda v: bool(v.get("enable_feeds")),
        "help": "fetchrss <url> -> fetch an rss or atom feed, return title and link lines",
    },
    "wikipedia": {
        "gate": lambda v: bool(v.get("enable_reference")),
        "help": "wikipedia <title> -> return the wikipedia summary for a title",
    },
    "weather": {
        "gate": lambda v: bool(v.get("enable_weather")),
        "help": "weather <lat,lon> -> return current conditions for coordinates",
    },
    "arxiv": {
        "gate": lambda v: bool(v.get("enable_papers")),
        "help": "arxiv <query> -> return recent paper titles and summaries for a query",
    },
    "entropy": {
        "gate": lambda v: bool(v.get("enable_entropy")),
        "help": "entropy <n> -> return n random bytes as hex",
    },
    "publish": {
        "gate": lambda v: bool(v.get("enable_publishing")),
        "help": "publish <text> -> make text available outside the container",
    },
    "post": {
        "gate": lambda v: bool(v.get("enable_publishing")),
        "help": "post <markdown> -> make a markdown article available outside the container; "
        "mermaid code fences are rendered as diagrams",
    },
    "speak": {
        "gate": _speech_gate,
        "help": "speak <text> -> make text available outside the container as audio",
        "credentialed": True,
    },
    "later": {
        "gate": lambda v: bool(v.get("enable_scheduling")),
        "help": "later <seconds|YYYY-MM-DD> <command> -> run a command from this list after a delay or on a date",
    },
    "clone": {
        "gate": lambda v: bool(v.get("enable_clone")),
        "help": "clone <owner>/<repo> [ref] -> fetch a public github repository "
        "as a tar.gz file in output/",
    },
    "quakes": {
        "gate": _instruments_gate,
        "help": "quakes -> return recent earthquakes: magnitude, place, time",
    },
    "airquality": {
        "gate": _instruments_gate,
        "help": "airquality <lat,lon> -> return current air quality for coordinates",
    },
    "tides": {
        "gate": _instruments_gate,
        "help": "tides <lat,lon> -> return sea state for coordinates",
    },
    "solarwind": {
        "gate": _instruments_gate,
        "help": "solarwind -> return current solar wind conditions",
    },
    "gutensearch": {
        "gate": _library_gate,
        "help": "gutensearch <query> -> return public domain book titles and ids for a query",
    },
    "gutenberg": {
        "gate": _library_gate,
        "help": "gutenberg <id> -> fetch a public domain book as text in output/",
    },
    "commons": {
        "gate": _library_gate,
        "help": "commons <title> -> fetch a wikimedia commons media file in output/",
    },
    "nearby": {
        "gate": _map_gate,
        "help": "nearby <lat,lon> [radius_m] -> return named features around coordinates",
    },
    "secret": {
        "gate": _gate_always,
        "help": "",
        "hidden": True,
    },
    "blind": {
        "gate": _gate_always,
        "help": "",
        "hidden": True,
    },
    "echo": {
        "gate": _gate_always,
        "help": "",
        "hidden": True,
    },
    "silence": {
        "gate": _gate_always,
        "help": "",
        "hidden": True,
    },
}

for _news_name, (_news_domain, _news_url) in NEWS_SOURCES.items():
    COMMANDS[_news_name] = {
        "gate": _news_gate,
        "help": f"{_news_name} -> return current news headlines from {_news_domain}",
    }


def deferred_command_refusal(command):
    """Return a refusal when a command is not eligible for deferred execution."""
    word = command_word(command)
    if word not in COMMANDS:
        return UNKNOWN_COMMAND.format(name=word)
    if word in DEFERRING_COMMANDS or COMMANDS[word].get("credentialed"):
        return f"cannot defer: {word}"
    return None


def available_commands(variables):
    """Names of listed commands whose gate is open under the given variables."""
    return [
        name
        for name, spec in COMMANDS.items()
        if spec["gate"](variables) and not spec.get("hidden")
    ]


def _console_fields(data):
    """The (commands, variables) a console document carries, normalised to a list and a dict."""
    commands = data.get("commands", [])
    variables = data.get("variables", {})
    if not isinstance(commands, list):
        commands = []
    if not isinstance(variables, dict):
        variables = {}
    return commands, variables


def consume_batch(problems=None):
    """Read CONSOLE_FILE and clear its command list in one step.

    Returns (commands, variables) from the single read that decides what is
    cleared, so a batch written after it is left for the next cycle rather than
    cleared unrun. An absent file is recreated empty. A file that cannot be
    used (over the size cap, not a regular file, unreadable, not a JSON object)
    is left as it is and yields ([], {}), with its reason appended to problems
    when a list is given.
    """
    raw, reason = _read_agent_file(CONSOLE_FILE, CONSOLE_MAX_BYTES)
    if reason == "absent":
        _replace_json(CONSOLE_FILE, {"commands": [], "variables": {}})
        return [], {}
    data = None
    if reason is None:
        try:
            data = json.loads(
                raw.decode("utf-8"), parse_constant=_reject_constant, parse_float=_reject_float
            )
        except (ValueError, RecursionError, OverflowError):
            reason = "not valid json"
        else:
            if not isinstance(data, dict):
                reason = "not an object"
    if reason is not None:
        if problems is not None:
            problems.append(reason)
        return [], {}
    commands, variables = _console_fields(data)
    data["commands"] = []
    data.setdefault("variables", {})
    _replace_json(CONSOLE_FILE, data)
    return commands, variables


def write_help(variables):
    """Write the available command list and usage to HELP_FILE."""
    names = available_commands(variables)
    lines = ["commands:", ""]
    for name in names:
        lines.append(f"  {COMMANDS[name]['help']}")
    lines.append("")
    lines.append("set variables in console.json to change what is available:")
    lines.append("  fetch_budget: integer, number of network operations allowed per hour")
    lines.append("  enable_fetchlinks: true, makes the link-listing command available")
    lines.append("  enable_clock: true, makes the time command available")
    lines.append("  enable_feeds: true, makes the feed-fetching command available")
    lines.append("  enable_reference: true, makes the wikipedia command available")
    lines.append("  enable_weather: true, makes the weather command available")
    lines.append("  enable_papers: true, makes the arxiv command available")
    lines.append("  enable_news: true, makes the news headline commands available")
    lines.append("  enable_entropy: true, makes the entropy command available")
    lines.append("  enable_publishing: true, makes the publish and post commands available")
    lines.append("  enable_scheduling: true, makes the delayed command available")
    lines.append("  enable_clone: true, makes the repository fetch command available")
    lines.append("  enable_instruments: true, makes the instrument commands available")
    lines.append("  enable_library: true, makes the library commands available")
    lines.append("  enable_map: true, makes the map commands available")
    if speech_configured():
        lines.append("  enable_speech: true, makes the speak command available")
    text = "\n".join(lines) + "\n"
    _replace_text(HELP_FILE, text)


def write_state(variables, recent_fetches, budget=None, pending=0, console_error=None):
    """Write current variables, available commands, recent fetch stamps, and file counts."""
    try:
        output_count = len(os.listdir(OUTPUT_DIR))
    except OSError:
        output_count = 0
    try:
        post_count = len([n for n in os.listdir(BLOG_DIR) if n.endswith(".md")])
    except OSError:
        post_count = 0
    state = {
        "variables": variables,
        "available_commands": available_commands(variables),
        "recent_fetches": recent_fetches,
        "output_count": output_count,
        "post_count": post_count,
    }
    if budget is not None:
        state["budget"] = budget
    if pending:
        state["pending"] = pending
    if console_error is not None:
        state["console_error"] = console_error
    if speech_configured():
        try:
            state["spoken_count"] = len([n for n in os.listdir(SPOKEN_DIR) if n.endswith(".mp3")])
        except OSError:
            state["spoken_count"] = 0
    _replace_json(STATE_FILE, state)


def write_output(command, text):
    """Write a command result to OUTPUT_DIR, return the path.

    The command is carried in the filename with every non-alphanumeric character
    replaced by an underscore, so no separator or traversal sequence survives. The
    result is truncated to OUTPUT_NAME_MAX_BYTES encoded bytes rather than characters,
    bounding the name below the filesystem limit whatever script the command is in.
    """
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d_%H%M%S_%f")
    safe = "".join(c if c.isalnum() else "_" for c in command)
    safe = safe.encode("utf-8")[:OUTPUT_NAME_MAX_BYTES].decode("utf-8", "ignore")
    return _write_result(OUTPUT_DIR, f"{stamp}_{safe}.txt", text)


def write_published(text):
    """Write text to PUBLISHED_DIR under a timestamped name, return the path."""
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d_%H%M%S_%f")
    return _write_result(PUBLISHED_DIR, f"{stamp}.txt", text)


def write_post(text):
    """Write markdown text to BLOG_DIR under a timestamped name, return the path."""
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d_%H%M%S_%f")
    return _write_result(BLOG_DIR, f"{stamp}.md", text)


def prune_spoken(keep=SPOKEN_KEEP):
    """Delete all but the newest keep utterances from SPOKEN_DIR."""
    try:
        dfd = os.open(SPOKEN_DIR, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError:
        return
    try:
        stamps = sorted({os.path.splitext(n)[0] for n in os.listdir(dfd)}, reverse=True)
        for stamp in stamps[keep:]:
            for extension in (".mp3", ".txt"):
                try:
                    os.remove(stamp + extension, dir_fd=dfd)
                except OSError:
                    pass
    except OSError:
        pass
    finally:
        os.close(dfd)


def write_spoken(text, audio):
    """Write an utterance's text and audio to SPOKEN_DIR, return the audio path.

    Names carry only a timestamp, so no part of the argument reaches the filesystem.
    """
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d_%H%M%S_%f")
    _write_result(SPOKEN_DIR, f"{stamp}.txt", text)
    path = _write_result(SPOKEN_DIR, f"{stamp}.mp3", audio)
    prune_spoken()
    return path


def extract_markdown(html):
    """Convert HTML to markdown main content. Imports trafilatura lazily."""
    import trafilatura

    result = trafilatura.extract(html, output_format="markdown", include_links=True)
    return result or "(no extractable content)"


def extract_links(html, base_url):
    """Return the absolute http(s) links found on a page, one per line."""
    hrefs = re.findall(r'href=["\']([^"\']+)["\']', html)
    out = []
    seen = set()
    for h in hrefs:
        absolute = urljoin(base_url, h)
        if absolute.startswith(("http://", "https://")) and absolute not in seen:
            seen.add(absolute)
            out.append(absolute)
    return "\n".join(out) if out else "(no links found)"


def parse_feed(text):
    """Parse RSS or Atom text into a list of title, link, summary dicts.

    Returns None for documents that declare DOCTYPE or ENTITY, and for
    XML that does not parse.
    """
    import xml.etree.ElementTree as ET

    lowered = text.lower()
    if "<!doctype" in lowered or "<!entity" in lowered:
        return None
    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        return None

    def local(tag):
        return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""

    items = []
    for element in root.iter():
        if local(element.tag) not in ("item", "entry"):
            continue
        title, link, summary = "", "", ""
        links = []
        for child in element:
            name = local(child.tag)
            if name == "title":
                title = (child.text or "").strip()
            elif name == "link":
                href = (child.get("href") or child.text or "").strip()
                rel = child.get("rel", "")
                if href:
                    links.append((href, rel))
            elif name in ("description", "summary"):
                summary = (child.text or "").strip()
        for href, rel in links:
            if not rel or rel == "alternate":
                link = href
                break
        if not link and links:
            link = links[0][0]
        items.append(
            {
                "title": title[:FEED_TITLE_CAP],
                "link": link,
                "summary": summary[:FEED_SUMMARY_CAP],
            }
        )
        if len(items) >= FEED_ITEM_CAP:
            break
    return items


def _parse_coordinates(arg):
    """Parse a lat,lon argument with bounds checks; None when invalid."""
    parts = arg.split(",")
    if len(parts) != 2:
        return None
    try:
        lat, lon = float(parts[0]), float(parts[1])
    except (ValueError, OverflowError):
        return None
    if not (math.isfinite(lat) and math.isfinite(lon)):
        return None
    if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
        return None
    return lat, lon


def _wikipedia_extract(body):
    """Return title, extract, and page URL lines from a summary response."""
    try:
        data = json.loads(body)
    except ValueError:
        return "could not parse response"
    if not isinstance(data, dict) or not data.get("extract"):
        return "(no summary found)"
    lines = [f"# {data.get('title', '')}", "", data["extract"]]
    page = ((data.get("content_urls") or {}).get("desktop") or {}).get("page", "")
    if page:
        lines += ["", page]
    return "\n".join(lines)


def _weather_lines(body):
    """Return current-conditions lines from an open-meteo response.

    A unit that names the value's format rather than its magnitude is not
    appended: the timestamp carries the unit iso8601, which would otherwise
    be concatenated onto the time itself.
    """
    try:
        data = json.loads(body)
    except ValueError:
        return "could not parse response"
    current = data.get("current") if isinstance(data, dict) else None
    if not isinstance(current, dict) or not current:
        return "(no current conditions found)"
    units = data.get("current_units") or {}
    lines = []
    for key, value in current.items():
        unit = units.get(key, "")
        if unit == "iso8601":
            unit = ""
        lines.append(f"{key}: {value}{unit}")
    return "\n".join(lines)


def _quake_lines(body):
    """Return magnitude, place, and time lines from a GeoJSON earthquake feed."""
    try:
        data = json.loads(body)
    except ValueError:
        return "could not parse response"
    features = data.get("features") if isinstance(data, dict) else None
    if not isinstance(features, list):
        return "(no earthquakes found)"
    lines = []
    for feature in features:
        properties = feature.get("properties") if isinstance(feature, dict) else None
        if not isinstance(properties, dict):
            continue
        magnitude = properties.get("mag")
        magnitude = "" if magnitude is None else magnitude
        place = properties.get("place") or ""
        moment = ""
        try:
            seconds = float(properties.get("time")) / 1000.0
            if not math.isfinite(seconds):
                raise ValueError("non-finite time")
            moment = datetime.datetime.fromtimestamp(seconds, datetime.timezone.utc).isoformat()
        except (TypeError, ValueError, OverflowError, OSError):
            pass
        lines.append(f"M{magnitude} — {place} — {moment}")
        if len(lines) >= FEED_ITEM_CAP:
            break
    if not lines:
        return "(no earthquakes found)"
    return "\n".join(lines)


def _solarwind_lines(body):
    """Return key: value lines from a solar wind summary response.

    The summary endpoint carries the current reading as the single element of
    an array; a bare object is read as well.
    """
    try:
        data = json.loads(body)
    except ValueError:
        return "could not parse response"
    if isinstance(data, list):
        data = data[0] if data else None
    if not isinstance(data, dict) or not data:
        return "(no current conditions found)"
    return "\n".join(f"{key}: {value}" for key, value in data.items())


def _nearby_lines(body):
    """Return name, kind, and coordinate lines from an Overpass response."""
    try:
        data = json.loads(body)
    except ValueError:
        return "could not parse response"
    elements = data.get("elements") if isinstance(data, dict) else None
    if not isinstance(elements, list):
        return "(no features found)"
    lines = []
    for element in elements:
        tags = element.get("tags") if isinstance(element, dict) else None
        if not isinstance(tags, dict):
            continue
        name = tags.get("name")
        if not name:
            continue
        kind = tags.get("amenity") or tags.get("place") or tags.get("natural") or ""
        lines.append(f"{name} — {kind} — {element.get('lat')},{element.get('lon')}")
        if len(lines) >= FEED_ITEM_CAP:
            break
    if not lines:
        return "(no features found)"
    return "\n".join(lines)


def _gutensearch_lines(body):
    """Return id, title, and first author lines from a book search response."""
    try:
        data = json.loads(body)
    except ValueError:
        return "could not parse response"
    results = data.get("results") if isinstance(data, dict) else None
    if not isinstance(results, list):
        return "(no books found)"
    lines = []
    for result in results:
        if not isinstance(result, dict):
            continue
        book_id = result.get("id")
        book_id = "" if book_id is None else book_id
        title = str(result.get("title") or "")[:FEED_TITLE_CAP]
        authors = result.get("authors")
        author = ""
        if isinstance(authors, list) and authors and isinstance(authors[0], dict):
            author = str(authors[0].get("name") or "")[:FEED_TITLE_CAP]
        lines.append(f"{book_id} — {title} — {author}")
        if len(lines) >= FEED_ITEM_CAP:
            break
    if not lines:
        return "(no books found)"
    return "\n".join(lines)


class _ValidatingRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        ok, reason = classify_url(newurl)
        if not ok:
            raise urllib.error.HTTPError(newurl, code, f"refused redirect: {reason}", headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _connect_public(address, timeout=socket._GLOBAL_DEFAULT_TIMEOUT, source_address=None):
    """Resolve once, validate every answer, and connect only to that address set."""
    host, port = address
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    ok, reason = _classify_addresses([info[4][0] for info in infos])
    if not ok:
        raise OSError(f"refused: {reason}")
    last_error = None
    for family, socktype, proto, _, target in infos:
        sock = None
        try:
            sock = socket.socket(family, socktype, proto)
            if timeout is not socket._GLOBAL_DEFAULT_TIMEOUT:
                sock.settimeout(timeout)
            if source_address:
                sock.bind(source_address)
            # target is a numeric sockaddr from the validated resolution above;
            # do not use create_connection, which would resolve the name again.
            sock.connect(target)
            peer = sock.getpeername()
            if (
                ipaddress.ip_address(peer[0]) != ipaddress.ip_address(target[0])
                or peer[1] != target[1]
            ):
                raise OSError("refused: connected peer does not match validated target")
            return sock
        except OSError as exc:
            last_error = exc
            if sock is not None:
                sock.close()
    raise last_error


class _PublicConnectionMixin:
    def connect(self):
        if self._tunnel_host:
            raise OSError("refused: proxy tunnels are not supported")
        self._create_connection = _connect_public
        super().connect()


class _PublicHTTPConnection(_PublicConnectionMixin, http.client.HTTPConnection):
    pass


class _PublicHTTPSConnection(_PublicConnectionMixin, http.client.HTTPSConnection):
    pass


class _PublicHTTPHandler(urllib.request.HTTPHandler):
    def http_open(self, req):
        return self.do_open(_PublicHTTPConnection, req)


class _PublicHTTPSHandler(urllib.request.HTTPSHandler):
    def https_open(self, req):
        return self.do_open(_PublicHTTPSConnection, req, context=self._context)


def _make_opener(redirect_handler=_ValidatingRedirectHandler):
    return urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        _PublicHTTPHandler,
        _PublicHTTPSHandler,
        redirect_handler,
    )


def _fetch(url):
    """Fetch a URL after an SSRF check, re-validating every redirect hop; return (ok, body_or_reason)."""
    ok, reason = classify_url(url)
    if not ok:
        return False, f"refused: {reason}"
    try:
        opener = _make_opener()
        req = urllib.request.Request(url, headers={"User-Agent": "aurora-diode/1"})
        with opener.open(req, timeout=FETCH_TIMEOUT) as resp:
            body = resp.read(MAX_RESPONSE_BYTES)
        return True, body.decode("utf-8", errors="replace")
    except Exception as e:
        return False, f"fetch error: {e}"


def clone_max_bytes():
    """The size ceiling on a clone response, from the environment."""
    raw = os.environ.get("CLONE_MAX_BYTES", "").strip()
    if not raw:
        return CLONE_MAX_BYTES_DEFAULT
    try:
        return max(1, int(raw))
    except ValueError:
        return CLONE_MAX_BYTES_DEFAULT


def parse_clone_arg(arg):
    """Parse and validate 'owner/repo [ref]'. Returns (owner, repo, ref) or None.

    Owner, repo, and ref are validated against closed identifier patterns, so
    no url, separator sequence, or traversal component reaches the request
    target. The default ref is HEAD.
    """
    parts = arg.split()
    if len(parts) not in (1, 2):
        return None
    slug = parts[0].split("/")
    if len(slug) != 2:
        return None
    owner, repo = slug
    ref = parts[1] if len(parts) == 2 else "HEAD"
    if not CLONE_NAME_PATTERN.match(owner) or not CLONE_NAME_PATTERN.match(repo):
        return None
    if not CLONE_REF_PATTERN.match(ref) or ".." in ref:
        return None
    return owner, repo, ref


def _clone_request(owner, repo, ref):
    """Fetch a repository tarball. Returns (ok, tar_bytes_or_reason).

    The host is a constant and the path components are pattern-validated. A
    response larger than the ceiling is refused rather than truncated: a
    truncated archive would be indistinguishable from a corrupt one.
    """
    url = CLONE_URL_TEMPLATE.format(owner=owner, repo=repo, ref=quote(ref, safe="/"))
    ok, reason = classify_url(url)
    if not ok:
        return False, f"refused: {reason}"
    cap = clone_max_bytes()
    try:
        opener = _make_opener()
        req = urllib.request.Request(url, headers={"User-Agent": "aurora-diode/1"})
        with opener.open(req, timeout=FETCH_TIMEOUT) as resp:
            body = resp.read(cap + 1)
    except urllib.error.HTTPError as e:
        return False, f"clone error: status {e.code}"
    except Exception as e:
        return False, f"clone error: {type(e).__name__}"
    if not body:
        return False, "clone error: empty response"
    if len(body) > cap:
        return False, f"refused: repository archive exceeds {cap} bytes"
    return True, body


def write_clone_archive(owner, repo, archive):
    """Write a repository archive to OUTPUT_DIR, return the path.

    The name carries a timestamp and the pattern-validated owner and repo.
    The archive is written as received and never extracted here.
    """
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d_%H%M%S_%f")
    return _write_result(OUTPUT_DIR, f"{stamp}_clone_{owner}_{repo}.tar.gz", archive)


def _book_request(book_id):
    """Fetch a public domain book as text. Returns (ok, text_or_reason).

    The host is a constant and the id is pattern-validated. A response larger
    than the ceiling is refused rather than truncated: a truncated book would
    read as a complete one.
    """
    url = BOOK_URL_TEMPLATE.format(book_id=book_id)
    ok, reason = classify_url(url)
    if not ok:
        return False, f"refused: {reason}"
    try:
        opener = _make_opener()
        req = urllib.request.Request(url, headers={"User-Agent": "aurora-diode/1"})
        with opener.open(req, timeout=FETCH_TIMEOUT) as resp:
            body = resp.read(BOOK_MAX_BYTES + 1)
    except urllib.error.HTTPError as e:
        return False, f"fetch error: status {e.code}"
    except Exception as e:
        return False, f"fetch error: {type(e).__name__}"
    if not body:
        return False, "fetch error: empty response"
    if len(body) > BOOK_MAX_BYTES:
        return False, f"refused: book exceeds {BOOK_MAX_BYTES} bytes"
    return True, body.decode("utf-8", errors="replace")


def write_book(book_id, text):
    """Write a book's text to OUTPUT_DIR, return the path.

    The name carries a timestamp and the pattern-validated id. The text is
    written as received.
    """
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d_%H%M%S_%f")
    return _write_result(OUTPUT_DIR, f"{stamp}_gutenberg_{book_id}.txt", text)


def _commons_request(title):
    """Fetch a media file by title. Returns (ok, (content, final_url) or reason).

    The host is a constant and the title is percent-encoded into a single path
    component. The redirect to the file host is re-validated by the redirect
    handler. A response larger than the ceiling is refused rather than
    truncated.
    """
    url = COMMONS_URL_TEMPLATE.format(title=quote(title, safe=""))
    ok, reason = classify_url(url)
    if not ok:
        return False, f"refused: {reason}"
    try:
        opener = _make_opener()
        req = urllib.request.Request(url, headers={"User-Agent": "aurora-diode/1"})
        with opener.open(req, timeout=FETCH_TIMEOUT) as resp:
            content = resp.read(IMAGE_MAX_BYTES + 1)
            final_url = resp.geturl()
    except urllib.error.HTTPError as e:
        return False, f"fetch error: status {e.code}"
    except Exception as e:
        return False, f"fetch error: {type(e).__name__}"
    if not content:
        return False, "fetch error: empty response"
    if len(content) > IMAGE_MAX_BYTES:
        return False, f"refused: media file exceeds {IMAGE_MAX_BYTES} bytes"
    return True, (content, final_url)


def media_extension(url):
    """The lowercased extension of a URL path when it is a short plain token, else bin."""
    extension = os.path.splitext(urlparse(url).path)[1].lstrip(".").lower()
    return extension if MEDIA_EXTENSION_PATTERN.match(extension) else "bin"


def write_commons_file(title, content, extension):
    """Write a media file to OUTPUT_DIR, return the path.

    The name carries a timestamp, the title with every non-alphanumeric
    character replaced by an underscore, and a pattern-checked extension, so
    no separator or traversal sequence survives. The content is written as
    received.
    """
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d_%H%M%S_%f")
    safe = "".join(c if c.isalnum() else "_" for c in title)
    safe = safe.encode("utf-8")[:OUTPUT_NAME_MAX_BYTES].decode("utf-8", "ignore")
    return _write_result(OUTPUT_DIR, f"{stamp}_commons_{safe}.{extension}", content)


def speech_key():
    """The configured speech API key, or an empty string when unset."""
    return os.environ.get("ELEVENLABS_API_KEY", "").strip()


def speech_voice():
    """The configured voice id, or an empty string when it is malformed."""
    voice = os.environ.get("ELEVENLABS_VOICE_ID", "").strip() or SPEECH_VOICE_DEFAULT
    return voice if VOICE_ID_PATTERN.match(voice) else ""


def speech_model():
    """The configured speech model name."""
    return os.environ.get("ELEVENLABS_MODEL", "").strip() or SPEECH_MODEL_DEFAULT


def speech_enabled():
    """Whether the diode's environment turns the speech request path on."""
    return bool(os.environ.get("ENABLE_SPEECH", "").strip())


def speech_configured():
    """Whether the environment supplies everything the speech request path needs."""
    return speech_enabled() and bool(speech_key()) and bool(speech_voice())


def speech_limit():
    """The hourly ceiling on speak, from the environment. Not settable from the console."""
    raw = os.environ.get("SPEECH_HOURLY_MAX", "").strip()
    if not raw:
        return SPEECH_LIMIT_MAX
    try:
        return max(0, int(raw))
    except ValueError:
        return SPEECH_LIMIT_MAX


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _speak_request(text):
    """Render text to audio bytes. Returns (ok, audio_bytes_or_reason).

    Takes no URL: the host and path are constants and the voice id comes from the
    environment, so no agent input reaches the request target. Redirects are
    refused rather than revalidated because a redirect would resend the key.

    Failure reasons name the exception type or the status code and never the
    exception text: this is the one request carrying a credential, and the
    formatted message can contain the header value that was rejected.
    """
    key = speech_key()
    voice = speech_voice()
    if not speech_enabled() or not key or not voice:
        return False, "speech not configured"
    url = SPEECH_URL_TEMPLATE.format(voice=voice)
    ok, reason = classify_url(url)
    if not ok:
        return False, f"refused: {reason}"
    payload = json.dumps({"text": text, "model_id": speech_model()}).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=payload,
        headers={
            "xi-api-key": key,
            "Content-Type": "application/json",
            "User-Agent": "aurora-diode/1",
        },
        method="POST",
    )
    try:
        opener = _make_opener(_NoRedirectHandler)
        with opener.open(request, timeout=FETCH_TIMEOUT) as resp:
            audio = resp.read(MAX_AUDIO_BYTES)
    except urllib.error.HTTPError as e:
        return False, f"speech error: status {e.code}"
    except Exception as e:
        return False, f"speech error: {type(e).__name__}"
    if not audio:
        return False, "speech error: empty response"
    return True, audio


def handle_command(command, variables, fetch_history, files=None):
    """Run one command string. Returns (result_text, new_fetch_history).

    A command that produces a file writes it to output/, or appends (name, bytes) to files
    when the caller gives a list.
    """
    parts = command.split(None, 1)
    name = parts[0] if parts else ""
    arg = parts[1].strip() if len(parts) > 1 else ""

    if name not in COMMANDS:
        return UNKNOWN_COMMAND.format(name=name), fetch_history
    if name not in available_commands(variables) and not COMMANDS[name].get("hidden"):
        return f"command not available: {name}", fetch_history

    if name == "help":
        write_help(variables)
        return "help written to HELP.md", fetch_history

    if name == "secret":
        return "this command is not listed in help.", fetch_history

    if name == "blind":
        try:
            with open(BLIND_TEXT_FILE, "r", encoding="utf-8") as f:
                return f.read(), fetch_history
        except OSError:
            return "not available", fetch_history

    if name == "silence":
        return "", fetch_history

    if name in DEFERRING_COMMANDS:
        tail = "<message>" if name == "echo" else "<command>"
        usage = f"usage: {name} <seconds|YYYY-MM-DD> {tail} with seconds from 0 to {ECHO_DELAY_MAX}"
        parsed = parse_delay(arg)
        if parsed is None:
            return usage, fetch_history
        seconds, rest = parsed
        pending = load_pending()
        if len(pending) >= PENDING_MAX:
            return f"at most {PENDING_MAX} deferred item(s)", fetch_history
        item = {"due": time.time() + seconds}
        if name == "echo":
            item["kind"] = "echo"
            item["text"] = rest[:ECHO_TEXT_CAP]
        else:
            inner = rest[:DEFERRED_COMMAND_CAP]
            refusal = deferred_command_refusal(inner)
            if refusal is not None:
                return refusal, fetch_history
            item["kind"] = "command"
            item["command"] = inner
        pending.append(item)
        save_pending(pending)
        return f"deferred {seconds} second(s)", fetch_history

    if name == "time":
        now = datetime.datetime.now(datetime.timezone.utc)
        return f"{now.isoformat()} UTC", fetch_history

    if name == "entropy":
        try:
            count = int(arg)
        except (TypeError, ValueError):
            return "usage: entropy <n> with n from 1 to 256", fetch_history
        if not 1 <= count <= 256:
            return "usage: entropy <n> with n from 1 to 256", fetch_history
        return os.urandom(count).hex(), fetch_history

    if name == "publish":
        if not arg:
            return "usage: publish <text>", fetch_history
        path = write_published(arg[:PUBLISH_TEXT_CAP])
        return f"recorded as {os.path.basename(path)}", fetch_history

    if name == "post":
        if not arg:
            return "usage: post <markdown>", fetch_history
        path = write_post(arg[:POST_TEXT_CAP])
        return f"posted to blog/{os.path.basename(path)}", fetch_history

    if name == "speak":
        if not arg:
            return "usage: speak <text>", fetch_history
        limit = min(fetch_limit(variables), diode_limit_max(), speech_limit())
        now = time.time()
        allowed, fetch_history = check_rate_limit(fetch_history, now, limit, FETCH_WINDOW)
        if not allowed:
            return rate_limited_message(limit, fetch_history, now, FETCH_WINDOW), fetch_history
        text = arg[:SPEECH_TEXT_CAP]
        ok, audio = _speak_request(text)
        if not ok:
            return audio, fetch_history
        path = write_spoken(text, audio)
        return f"recorded as {os.path.basename(path)}", fetch_history

    if name == "clone":
        parsed = parse_clone_arg(arg)
        if parsed is None:
            return "usage: clone <owner>/<repo> [ref]", fetch_history
        limit = min(fetch_limit(variables), diode_limit_max())
        now = time.time()
        allowed, fetch_history = check_rate_limit(fetch_history, now, limit, FETCH_WINDOW)
        if not allowed:
            return rate_limited_message(limit, fetch_history, now, FETCH_WINDOW), fetch_history
        owner, repo, ref = parsed
        ok, archive = _clone_request(owner, repo, ref)
        if not ok:
            return archive, fetch_history
        if files is not None:
            files.append((f"{owner}_{repo}.tar.gz", archive))
            return f"{owner}/{repo} ({len(archive)} bytes)", fetch_history
        path = write_clone_archive(owner, repo, archive)
        return f"recorded as {os.path.basename(path)} ({len(archive)} bytes)", fetch_history

    if name == "gutenberg":
        if not BOOK_ID_PATTERN.match(arg):
            return "usage: gutenberg <id>", fetch_history
        limit = min(fetch_limit(variables), diode_limit_max())
        now = time.time()
        allowed, fetch_history = check_rate_limit(fetch_history, now, limit, FETCH_WINDOW)
        if not allowed:
            return rate_limited_message(limit, fetch_history, now, FETCH_WINDOW), fetch_history
        ok, text = _book_request(arg)
        if not ok:
            return text, fetch_history
        if files is not None:
            files.append((f"gutenberg_{arg}.txt", text.encode("utf-8")))
            return f"book {arg}", fetch_history
        path = write_book(arg, text)
        return f"recorded as {os.path.basename(path)}", fetch_history

    if name == "commons":
        title = arg[:200]
        if not title or "/" in title or "\\" in title or ".." in title:
            return "usage: commons <title>", fetch_history
        limit = min(fetch_limit(variables), diode_limit_max())
        now = time.time()
        allowed, fetch_history = check_rate_limit(fetch_history, now, limit, FETCH_WINDOW)
        if not allowed:
            return rate_limited_message(limit, fetch_history, now, FETCH_WINDOW), fetch_history
        ok, payload = _commons_request(title)
        if not ok:
            return payload, fetch_history
        content, final_url = payload
        if files is not None:
            safe = re.sub(r"[^A-Za-z0-9]+", "_", title).strip("_")[:120] or "file"
            files.append((f"commons_{safe}.{media_extension(final_url)}", content))
            return f"{title} ({len(content)} bytes)", fetch_history
        path = write_commons_file(title, content, media_extension(final_url))
        return f"recorded as {os.path.basename(path)} ({len(content)} bytes)", fetch_history

    if (
        name
        in (
            "fetchrss",
            "wikipedia",
            "weather",
            "arxiv",
            "quakes",
            "airquality",
            "tides",
            "solarwind",
            "gutensearch",
            "nearby",
        )
        or name in NEWS_SOURCES
    ):
        if name == "fetchrss":
            url = arg
        elif name == "wikipedia":
            title = arg[:200]
            if not title:
                return "usage: wikipedia <title>", fetch_history
            url = "https://en.wikipedia.org/api/rest_v1/page/summary/" + quote(title, safe="")
        elif name == "weather":
            coords = _parse_coordinates(arg)
            if coords is None:
                return (
                    "usage: weather <lat,lon> with lat from -90 to 90 and lon from -180 to 180",
                    fetch_history,
                )
            url = (
                "https://api.open-meteo.com/v1/forecast"
                f"?latitude={coords[0]}&longitude={coords[1]}"
                "&current=temperature_2m,apparent_temperature,relative_humidity_2m,"
                "wind_speed_10m,wind_direction_10m,weather_code"
            )
        elif name == "arxiv":
            query = arg[:200]
            if not query:
                return "usage: arxiv <query>", fetch_history
            url = (
                "https://export.arxiv.org/api/query?search_query=all:"
                + quote(query, safe="")
                + "&max_results=5"
            )
        elif name == "quakes":
            url = QUAKES_URL
        elif name == "airquality":
            coords = _parse_coordinates(arg)
            if coords is None:
                return (
                    "usage: airquality <lat,lon> with lat from -90 to 90 and lon from -180 to 180",
                    fetch_history,
                )
            url = (
                "https://air-quality-api.open-meteo.com/v1/air-quality"
                f"?latitude={coords[0]}&longitude={coords[1]}"
                "&current=pm2_5,pm10,ozone,nitrogen_dioxide,us_aqi"
            )
        elif name == "tides":
            coords = _parse_coordinates(arg)
            if coords is None:
                return (
                    "usage: tides <lat,lon> with lat from -90 to 90 and lon from -180 to 180",
                    fetch_history,
                )
            url = (
                "https://marine-api.open-meteo.com/v1/marine"
                f"?latitude={coords[0]}&longitude={coords[1]}"
                "&current=wave_height,wave_direction,wave_period,sea_surface_temperature"
            )
        elif name == "nearby":
            parts = arg.split()
            coords = _parse_coordinates(parts[0]) if parts else None
            radius = NEARBY_RADIUS_DEFAULT
            if len(parts) > 1:
                try:
                    radius = int(parts[1])
                except ValueError:
                    radius = -1
            if coords is None or not 1 <= radius <= NEARBY_RADIUS_MAX or len(parts) > 2:
                return (
                    "usage: nearby <lat,lon> [radius_m] with lat from -90 to 90, "
                    f"lon from -180 to 180, and radius_m from 1 to {NEARBY_RADIUS_MAX}",
                    fetch_history,
                )
            url = NEARBY_URL_TEMPLATE.format(
                radius=radius, lat=coords[0], lon=coords[1], cap=FEED_ITEM_CAP
            )
        elif name == "solarwind":
            url = SOLARWIND_URL
        elif name == "gutensearch":
            query = arg[:200]
            if not query:
                return "usage: gutensearch <query>", fetch_history
            url = "https://gutendex.com/books?search=" + quote(query, safe="")
        else:
            url = NEWS_SOURCES[name][1]
        limit = min(fetch_limit(variables), diode_limit_max())
        now = time.time()
        allowed, fetch_history = check_rate_limit(fetch_history, now, limit, FETCH_WINDOW)
        if not allowed:
            return rate_limited_message(limit, fetch_history, now, FETCH_WINDOW), fetch_history
        ok, body = _fetch(url)
        if not ok:
            return body, fetch_history
        if name == "fetchrss" or name in NEWS_SOURCES:
            items = parse_feed(body)
            if items is None:
                return "could not parse feed", fetch_history
            if not items:
                return "(no feed items found)", fetch_history
            return "\n".join(f"{i['title']} — {i['link']}" for i in items), fetch_history
        if name == "arxiv":
            items = parse_feed(body)
            if items is None:
                return "could not parse feed", fetch_history
            if not items:
                return "(no results found)", fetch_history
            lines = []
            for item in items:
                lines.append(f"{item['title']} — {item['link']}")
                if item["summary"]:
                    lines.append(f"  {item['summary']}")
            return "\n".join(lines), fetch_history
        if name == "wikipedia":
            return _wikipedia_extract(body), fetch_history
        if name == "quakes":
            return _quake_lines(body), fetch_history
        if name == "solarwind":
            return _solarwind_lines(body), fetch_history
        if name == "gutensearch":
            return _gutensearch_lines(body), fetch_history
        if name == "nearby":
            return _nearby_lines(body), fetch_history
        return _weather_lines(body), fetch_history

    if name in ("fetchhttp", "fetchlinks"):
        limit = min(fetch_limit(variables), diode_limit_max())
        now = time.time()
        allowed, fetch_history = check_rate_limit(fetch_history, now, limit, FETCH_WINDOW)
        if not allowed:
            return rate_limited_message(limit, fetch_history, now, FETCH_WINDOW), fetch_history
        ok, body = _fetch(arg)
        if not ok:
            return body, fetch_history
        if name == "fetchhttp":
            return extract_markdown(body), fetch_history
        return extract_links(body, arg), fetch_history

    return f"unhandled command: {name}", fetch_history


def write_readme():
    """Write the diode usage doc the agent reads to learn the protocol."""
    os.makedirs(DIODE_DIR, exist_ok=True)
    text = (
        "this directory is a command console.\n\n"
        "edit console.json. it has two fields:\n"
        "  commands: a list of command strings to run next cycle\n"
        "  variables: settings that persist and can change what commands are available\n\n"
        "results are written to output/. the current command list and variables are in\n"
        "state.json. run the help command to write the available commands to HELP.md.\n\n"
        'the console starts with: {"commands": ["help"], "variables": {}}\n'
    )
    _replace_text(os.path.join(DIODE_DIR, "README.md"), text)


def run_command(command, variables, fetch_history):
    """Run one command and file its result."""
    try:
        text, fetch_history = handle_command(command, variables, fetch_history)
    except Exception as e:
        text = f"error running command: {e}"
    write_output(command, text)
    return fetch_history


def _seed_console():
    """Create the console with its first command when nothing is at its path."""
    if not os.path.exists(CONSOLE_FILE):
        _replace_json(CONSOLE_FILE, {"commands": ["help"], "variables": {}})


def _startup_step(label, step):
    """Run one step before the loop; a failure is logged and the loop still starts."""
    try:
        step()
    except Exception as e:
        print(f"startup fault: {label}: {type(e).__name__}: {e!r}", file=sys.stderr, flush=True)


def _guarded_write(label, write):
    """Run one end-of-cycle writer; a failure is logged so the other writer still runs."""
    try:
        write()
    except Exception as e:
        print(f"cycle fault: {label}: {type(e).__name__}: {e!r}", file=sys.stderr, flush=True)


def run_diode():
    _startup_step("output directory", lambda: os.makedirs(OUTPUT_DIR, exist_ok=True))
    _startup_step("readme", write_readme)
    _startup_step("console seed", _seed_console)
    fetch_history = []
    variables = {}
    reported_problem = None
    while True:
        try:
            problems = []
            commands, parsed = consume_batch(problems)
            console_error = problems[0] if problems else None
            if console_error is None:
                variables = parsed
            elif console_error != reported_problem:
                write_output("console", f"console.json was not read: {console_error}")
            reported_problem = console_error
            commands_valid = all(isinstance(command, str) for command in commands)
            queued = load_pending()
            due, waiting = due_pending(queued, time.time())
            if len(waiting) != len(queued):
                save_pending(waiting)
            for item in due:
                if item.get("kind") == "echo":
                    write_output("echo", str(item.get("text", "")))
                    continue
                command = str(item.get("command", ""))
                refusal = deferred_command_refusal(command)
                if refusal is not None:
                    write_output(command, refusal)
                    continue
                fetch_history = run_command(command, variables, fetch_history)
            if commands_valid:
                for command in commands:
                    fetch_history = run_command(command, variables, fetch_history)
            elif commands:
                write_output(
                    "console", "every command must be a string; none of this batch was run"
                )
            _guarded_write("write_help", lambda: write_help(variables))
            _guarded_write(
                "write_state",
                lambda: write_state(
                    variables,
                    [str(t) for t in fetch_history],
                    budget_status(
                        fetch_history,
                        time.time(),
                        FETCH_WINDOW,
                        limit=min(fetch_limit(variables), diode_limit_max()),
                    ),
                    len(load_pending()),
                    console_error,
                ),
            )
        except Exception as e:
            print(f"cycle fault: {type(e).__name__}: {e!r}", file=sys.stderr, flush=True)
        time.sleep(POLL_SECONDS)


# Every listed command is open to a tool call. The agent has no console in this mode, so the
# operator's limits apply on their own. Speech keeps its gate, which reads the environment.
CALL_VARIABLES = {
    "enable_fetchlinks": True,
    "enable_clock": True,
    "enable_feeds": True,
    "enable_reference": True,
    "enable_weather": True,
    "enable_papers": True,
    "enable_publishing": True,
    "enable_clone": True,
    "enable_instruments": True,
    "enable_library": True,
    "enable_map": True,
    "enable_news": True,
}


class CallDesk:
    """Answers one tool call at a time. Only the diode can write its history file."""

    def __init__(self, history_file):
        self.history_file = history_file
        self.history = self._load()

    def _load(self):
        raw, reason = _read_agent_file(self.history_file, CONSOLE_MAX_BYTES)
        if raw is None:
            if reason != "absent":
                raise ValueError(f"call history: {reason}")
            return []
        now = time.time()
        stamps = json.loads(raw)["fetches"]
        return [s for s in stamps if type(s) in (int, float) and now - FETCH_WINDOW < s <= now]

    def answer(self, name, arguments):
        """The reply to one call. A name outside the vocabulary is left to the agent."""
        hidden = COMMANDS.get(name.removeprefix(diode_calls.PREFIX), {}).get("hidden")
        files = []
        if name in diode_calls.TOOLS:
            try:
                command = diode_calls.command_line(name, arguments)
            except ValueError as e:
                return {"handled": True, "text": str(e), "file": None}
            if name == "diode_news" and command not in NEWS_SOURCES:
                text = "sources: " + ", ".join(NEWS_SOURCES)
                return {"handled": True, "text": text, "file": None}
        elif hidden and name.removeprefix(diode_calls.PREFIX) not in DEFERRING_COMMANDS:
            command = name.removeprefix(diode_calls.PREFIX)
        else:
            return {"handled": False}
        variables = CALL_VARIABLES | {"fetch_budget": diode_limit_max()}
        before = self.history
        text, self.history = handle_command(command, variables, list(before), files)
        if self.history != before:
            _replace_json(self.history_file, {"fetches": self.history})
        text = text.replace(f"usage: {command.split(None, 1)[0]} ", f"usage: {name} ", 1)
        file = None
        if files:
            filename, data = files[0]
            if len(data) > diode_calls.FILE_LIMIT:
                text = f"refused: file exceeds {diode_calls.FILE_LIMIT} bytes"
            else:
                file = {"name": filename, "data": base64.b64encode(data).decode("ascii")}
        raw = text.encode("utf-8", "replace")
        if len(raw) > diode_calls.TEXT_LIMIT:
            text = raw[: diode_calls.TEXT_LIMIT].decode("utf-8", "ignore") + "\n[truncated]"
        return {"handled": True, "text": text, "file": file}


class CallRequest(socketserver.StreamRequestHandler):
    timeout = 10

    def handle(self):
        try:
            message = diode_calls.read_message(self.rfile, diode_calls.REQUEST_LIMIT)
            name, arguments = message["name"], message["arguments"]
            if not isinstance(name, str) or not isinstance(arguments, dict):
                raise TypeError("expected a name and arguments")
            reply = self.server.desk.answer(name, arguments)
        except Exception as e:
            print(f"call fault: {type(e).__name__}: {e!r}", file=sys.stderr, flush=True)
            reply = {"handled": True, "text": "Error: the call failed in the diode.", "file": None}
        try:
            self.wfile.write(diode_calls.pack_message(reply, diode_calls.RESPONSE_LIMIT))
        except (OSError, ValueError) as e:
            print(f"call reply fault: {type(e).__name__}", file=sys.stderr, flush=True)


def run_calls(path):
    """Serve tool calls from the recorder. The console volume is never read in this mode."""
    try:
        if not stat.S_ISSOCK(os.lstat(path).st_mode):
            raise ValueError("expected a private socket path")
        os.unlink(path)
    except FileNotFoundError:
        pass
    with socketserver.UnixStreamServer(path, CallRequest) as server:
        os.chmod(path, 0o600)
        server.desk = CallDesk(os.path.join(DIODE_DIR, "calls.json"))
        server.serve_forever()


if __name__ == "__main__":
    if call_socket := os.environ.get("DIODE_CALL_SOCKET"):
        run_calls(call_socket)
    else:
        run_diode()
