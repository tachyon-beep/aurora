"""Serve one read-only Aurora observer for a saved experiment or a live stack."""

import argparse
import base64
import hashlib
import hmac
import ipaddress
import json
import os
import re
import secrets
import signal
import socketserver
import sqlite3
import threading
import time
from collections import OrderedDict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

from review import cameras, editions, residents
from review.records import RecordResponse, Records

ASSETS = {
    "/": ("page.html", "text/html"),
    "/ui.css": ("ui.css", "text/css"),
    "/harbour.svg": ("harbour.svg", "image/svg+xml"),
    "/mark.svg": ("mark.svg", "image/svg+xml"),
    "/paper.js": ("paper.js", "text/javascript"),
    "/paper.css": ("paper.css", "text/css"),
    "/residents.js": ("residents.js", "text/javascript"),
    "/residents.css": ("residents.css", "text/css"),
    "/fleet.js": ("fleet.js", "text/javascript"),
    "/reading.js": ("reading.js", "text/javascript"),
    "/reading.css": ("reading.css", "text/css"),
    "/ui.js": ("ui.js", "text/javascript"),
}
PACKAGE = Path(__file__).parent
AGENT_ROUTE = re.compile(r"/api/agent/([1-9][0-9]?)/([a-z][a-z0-9/-]{0,50})")


def operator_password(path):
    try:
        with open(path, "x", opener=lambda name, flags: os.open(name, flags, 0o600)) as f:
            f.write(secrets.token_urlsafe(24) + "\n")
    except FileExistsError:
        pass
    password = path.read_text().strip()
    if not password:
        raise ValueError("Empty operator password file")
    return password


# The one page shown without a login. Its style travels with it, because every other file
# needs the login.
DOOR = (PACKAGE / "door.html").read_text()
DOOR_STYLE = base64.b64encode(
    hashlib.sha256(re.search(r"<style>(.*?)</style>", DOOR, re.S)[1].encode()).digest()
).decode()
POLICY = (
    "default-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; "
    "form-action 'none'"
)
SIGN_IN = (
    "Sign in to continue",
    "This site needs a name and a password. Reload the page to enter them.",
)
LOCKED = (
    "Please wait a minute",
    "There were too many wrong passwords from your connection. "
    "Wait one minute, then reload the page and try again.",
)


def visitor(peer):
    """The address wrong passwords are counted for. One IPv6 customer holds a whole /64."""
    try:
        address = ipaddress.ip_address(peer.partition("%")[0])
    except ValueError:
        return peer
    if address.version == 4:
        return str(address)
    if address.ipv4_mapped:
        return str(address.ipv4_mapped)
    return str(ipaddress.ip_network((address, 64), strict=False))


class SavedFleet:
    def __init__(self, snapshot):
        self.data = json.loads((snapshot / "fleet.json").read_bytes())
        agents = [a["agent"] for a in self.data["agents"]]
        if not agents or agents != list(range(1, len(agents) + 1)):
            raise ValueError("Invalid agents in fleet snapshot")
        self.data["mode"] = "paused"

    def prepare(self, records):
        records.prepare()
        agents = []
        for agent in self.data["agents"]:
            stage = agent["stage"] or {}
            stats = stage.get("stats") or {}
            ordinal = stats.get("incarnation")
            if not isinstance(ordinal, int) or ordinal < 1:
                agents.append(agent)
                continue
            latest = records.get(agent["agent"], "lives", {"before": str(ordinal), "limit": "1"})
            if latest.status == 200:
                lives = json.loads(latest.body)["lives"]
                if lives and lives[0]["open"] and not lives[0]["inexact"]:
                    life = lives[0]
                    if life["ordinal"] == ordinal:
                        # The stage census can finish before the recorders flush at shutdown.
                        stats = stats | {
                            "turns_this_life": life["turns"],
                            "turns_this_life_exact": True,
                            "self_edits_this_life": life["self_edits"],
                            "errors_this_life": life["errors"],
                            "count_source": "archived_transcript",
                        }
                        agent = agent | {"stage": stage | {"stats": stats}}
            agents.append(agent)
        self.data = self.data | {"agents": agents}

    def fleet(self):
        return self.data

    def completed_lives(self):
        """A saved run gets no new articles, so no completed life is waiting for one."""
        return []


class _Observer:
    """Bound worker use even when a client or an upstream stalls."""

    def __init__(self, *args):
        self.slots = threading.BoundedSemaphore(24)
        self.failures = OrderedDict()
        self.failure_lock = threading.Lock()
        super().__init__(*args)

    def process_request(self, request, address):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            request.settimeout(15)
            super().process_request(request, address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, request, address):
        try:
            super().process_request_thread(request, address)
        finally:
            self.slots.release()

    def auth_status(self, peer, presented):
        # A browser's first request never carries a password, so it is not an attempt.
        if not presented:
            return 401
        now = time.monotonic()
        with self.failure_lock:
            count, expires = self.failures.get(peer, (0, now + 60))
            if expires <= now:
                count, expires = 0, now + 60
            if count >= 12:
                return 429
            if hmac.compare_digest(self.auth, presented):
                self.failures.pop(peer, None)
                return 200
            self.failures[peer] = (count + 1, expires)
            self.failures.move_to_end(peer)
            if len(self.failures) > 8192:
                self.failures.popitem(last=False)
            return 401


class ObserverServer(_Observer, ThreadingHTTPServer):
    """Loopback listener for offline snapshots."""


class UnixObserverServer(_Observer, socketserver.ThreadingUnixStreamServer):
    """Private, group-readable transport. Only the gateway shares this directory."""

    daemon_threads = True
    request_queue_size = 24

    def serve_until_stopped(self):
        """Return on Compose stop so the socket and the run heartbeat can be removed."""
        stopping = False

        def stop(*_):
            nonlocal stopping
            stopping = True

        self.timeout = 0.5
        previous = signal.signal(signal.SIGTERM, stop)
        try:
            while not stopping:
                self.handle_request()
        finally:
            signal.signal(signal.SIGTERM, previous)

    def server_bind(self):
        path = Path(self.server_address)
        if path.is_socket() and not path.is_symlink():
            path.unlink()
        super().server_bind()
        path.chmod(0o660)

    def server_close(self):
        super().server_close()
        path = Path(self.server_address)
        if path.is_socket() and not path.is_symlink():
            path.unlink()


def send_file(source, dest, length):
    """An appending transcript must never exceed its advertised response length."""
    while length:
        chunk = source.read(min(length, 64 * 1024))
        if not chunk:
            break
        dest.write(chunk)
        length -= len(chunk)


class Handler(BaseHTTPRequestHandler):
    def reply(self, result, *, head=False):
        body = result.body
        try:
            self.send_response(result.status)
            self.send_header("Content-Type", result.mime)
            self.send_header("Content-Length", str(result.length))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            headers = {
                "Content-Security-Policy": POLICY,
                "Referrer-Policy": "no-referrer",
            }
            for name, value in (headers | result.headers).items():
                self.send_header(name, value)
            self.end_headers()
            if not head:
                if isinstance(body, bytes):
                    self.wfile.write(body)
                else:
                    send_file(body, self.wfile, result.length)
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            if not isinstance(body, bytes):
                body.close()

    def turned_away(self, status, error, message):
        """Say in words to a person, and in JSON to the page's own requests, why there is no record."""
        accepted = self.headers.get("Accept", "")
        if self.path.startswith("/api/") or "text/html" not in accepted:
            return RecordResponse.json({"error": error}, status)
        title, text = message
        body = DOOR.replace("{title}", title).replace("{text}", text).encode()
        result = RecordResponse(status, "text/html; charset=utf-8", body, len(body))
        result.headers["Content-Security-Policy"] = f"{POLICY}; style-src 'sha256-{DOOR_STYLE}'"
        return result

    def read_route(self, *, head=False):
        if self.headers.get("Host") not in self.server.authorities:
            return self.reply(RecordResponse.json({"error": "unexpected_host"}, 403), head=head)
        peer = self.client_address[0] if self.client_address else "gateway"
        if self.server.behind_proxy:
            # The gateway overwrites this header on the private socket.
            peer = self.headers.get("X-Aurora-Peer", peer)[:64]
        status = self.server.auth_status(
            visitor(peer), self.headers.get("Authorization", "").encode("latin-1")
        )
        if status == 429:
            result = self.turned_away(429, "too_many_attempts", LOCKED)
            result.headers["Retry-After"] = "60"
            return self.reply(result, head=head)
        if status == 401:
            denied = self.turned_away(401, "operator_sign_in_required", SIGN_IN)
            denied.headers["WWW-Authenticate"] = 'Basic realm="Aurora observer"'
            return self.reply(denied, head=head)
        try:
            url = urlsplit(self.path)
            params = dict(parse_qsl(url.query, max_num_fields=32))
            if url.netloc or url.scheme:
                raise ValueError("Expected a local path")
            if url.path in ASSETS:
                name, mime = ASSETS[url.path]
                data = (PACKAGE / name).read_bytes()
                result = RecordResponse(200, mime + "; charset=utf-8", data, len(data))
            elif url.path == "/api/fleet":
                result = RecordResponse.json(self.server.fleet.fleet())
            elif url.path == "/api/cameras":
                result = cameras.gallery(
                    self.server.records, self.server.fleet.fleet(), self.server.camera_preview
                )
            elif frame := cameras.FRAME_PATH.fullmatch(url.path):
                result = cameras.photo(self.server.camera_preview, *frame.groups())
            elif url.path == "/api/review":
                try:
                    report = editions.read(self.server.report_path, params.get("edition"))
                except FileNotFoundError:
                    result = RecordResponse.json({"error": "edition_not_found"}, 404)
                else:
                    result = RecordResponse.json(report | {"running": False, "error": None})
            elif url.path == "/api/residents":
                try:
                    found = residents.read(
                        residents.folder(self.server.report_path),
                        params.get("id"),
                        self.server.fleet.completed_lives(),
                    )
                except FileNotFoundError:
                    result = RecordResponse.json({"error": "resident_not_found"}, 404)
                else:
                    result = RecordResponse.json(found)
            elif match := AGENT_ROUTE.fullmatch(url.path):
                result = self.server.records.get(int(match[1]), match[2], params)
            else:
                result = RecordResponse.json({"error": "not_found"}, 404)
        except (ValueError, UnicodeError):
            result = RecordResponse.json({"error": "invalid_request"}, 400)
        except (OSError, sqlite3.Error):
            result = RecordResponse.json({"error": "unavailable"}, 503)
        return self.reply(result, head=head)

    def do_GET(self):
        self.read_route()

    def do_HEAD(self):
        self.read_route(head=True)

    def refuse(self):
        result = RecordResponse.json({"error": "read_only"}, 405)
        result.headers["Allow"] = "GET, HEAD"
        self.reply(result)

    do_POST = do_PUT = do_PATCH = do_DELETE = refuse

    def log_request(self, code="-", size="-"):
        pass


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--snapshot", type=Path)
    mode.add_argument("--live", action="store_true")
    parser.add_argument("--bind", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8088)
    parser.add_argument("--report", type=Path)
    parser.add_argument("--socket", type=Path)
    parser.add_argument("--password-file", type=Path)
    parser.add_argument("--state", type=Path)
    parser.add_argument("--evidence", type=Path, default=Path("/evidence"))
    parser.add_argument("--samples", type=Path)
    parser.add_argument(
        "--camera-preview", type=Path, help="Independent camera-only preview while paused"
    )
    args = parser.parse_args()
    if args.camera_preview and not args.snapshot:
        parser.error("Camera preview requires a paused snapshot")
    address = ipaddress.IPv4Address(args.bind)
    if address.is_unspecified:
        parser.error("Choose a LAN or loopback address")
    state = args.state or (
        Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "aurora-observer"
    )
    state.mkdir(parents=True, exist_ok=True, mode=0o700)
    if not address.is_loopback:
        parser.error(
            "Bind the observer to loopback and expose HTTPS through the observer Caddyfile"
        )
    if args.live and not (args.socket and args.password_file):
        parser.error("Live observation requires a private socket and a password file")
    if args.password_file:
        password = args.password_file.read_text().strip()
        if not password:
            parser.error("Empty observer password")
    else:
        password = operator_password(state / "https-password")
    auth = b"Basic " + base64.b64encode(("observer:" + password).encode())
    if args.snapshot:
        root = args.snapshot.resolve(strict=True)
        fleet = SavedFleet(root)
        identity = hashlib.sha256(str(root).encode()).hexdigest()[:24]
        records = Records(root, state / "snapshots" / identity, len(fleet.data["agents"]))
        report = args.report or root / "review.json"
        threading.Thread(target=fleet.prepare, args=(records,), daemon=True).start()
    else:
        from review.live import LiveRecords

        report = args.report or Path("/editions/review.json")
        samples = lives = None
        if args.samples and residents.STYLE != "off":
            from review.lives import LifeWriter

            lives = LifeWriter(args.samples, residents.folder(report))
        if args.samples:
            from review.samples import SampleWriter

            samples = SampleWriter(args.samples, report)
        records = fleet = LiveRecords(args.evidence, state, samples=samples, lives=lives)
        records.prepare()
    try:
        listener = (
            UnixObserverServer(str(args.socket), Handler)
            if args.socket
            else ObserverServer((str(address), args.port), Handler)
        )
        with listener as server:
            server.behind_proxy = bool(args.socket)
            server.camera_preview = args.camera_preview
            server.auth = auth
            if args.socket:
                server.authorities = {"observer.internal"}
            else:
                server.authorities = {
                    f"{address}:{server.server_port}",
                    f"localhost:{server.server_port}",
                }
            server.records = records
            server.fleet = fleet
            server.report_path = report
            if args.socket:
                server.serve_until_stopped()
            else:
                server.serve_forever()
    finally:
        if args.live:
            records.close()


if __name__ == "__main__":
    main()
