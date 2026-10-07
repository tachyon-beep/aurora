"""The history page's HTTP server: the read-only JSON API over each host's index, and the
page itself.

It binds the loopback address only and answers GET alone. Every response carries the
same security headers, and JSON is never cached. A request reads its host's index through
its own connection inside one read transaction, so every query of a view sees one state
of the index while the indexer writes; nothing a request does indexes, calls a model or
enqueues a summary job. Indexing and summary writing run on background threads, two per
host, so a summary waiting on its model never holds back the host's index; only those
threads write.
"""

import functools
import json
import re
import sys
import threading
import urllib.parse
from dataclasses import dataclass
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from aurora_history import views
from aurora_history.indexer import Indexer
from aurora_history.store import Store
from aurora_history.views_common import WORKER_ENABLED
from aurora_history.worker import Worker

BIND = "127.0.0.1"
DEFAULT_PORT = 8098
SITE_DIR = Path(__file__).resolve().parent / "site"
JS = "text/javascript; charset=utf-8"
STATIC = {
    "/history": ("index.html", "text/html; charset=utf-8"),
    "/static/app.js": ("app.js", JS),
    "/static/live.js": ("live.js", JS),
    "/static/dom.js": ("dom.js", JS),
    "/static/stream.js": ("stream.js", JS),
    "/static/header.js": ("header.js", JS),
    "/static/navigator.js": ("navigator.js", JS),
    "/static/keyboard.js": ("keyboard.js", JS),
    "/static/preview.js": ("preview.js", JS),
    "/static/inspector.js": ("inspector.js", JS),
    "/static/overview.js": ("overview.js", JS),
    "/static/summary.js": ("summary.js", JS),
    "/static/style.css": ("style.css", "text/css; charset=utf-8"),
}
SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
        "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}
VIEWS = {
    "/api/revision": views.revision_view,
    "/api/lives": views.lives_view,
    "/api/turns": views.turns_view,
    "/api/stream": views.stream_view,
    "/api/entry": views.entry_view,
    "/api/preview": views.preview_view,
    "/api/field": views.field_view,
    "/api/compare": views.compare_view,
    "/api/find": views.find_view,
    "/api/coverage": views.coverage_view,
}
DOWNLOAD = "/api/download"
PARAMS = frozenset(
    (
        "host after around at before call entry field in key latest life limit page rev"
        " since start summaries turn unplaced"
    ).split()
)
MAX_FIELDS = 40
STEPS = ("tombstones", "archives", "live")
DETAIL_CHARS = 300
_URL = re.compile(r"[a-zA-Z][a-zA-Z0-9+.-]*://\S+")
_QUERY = re.compile(r"[A-Za-z0-9._~%&=+:-]*")
_HOST_NUMBER = re.compile(r"-?[0-9]{1,12}")


@dataclass
class HostRuntime:
    n: int
    store: Store
    indexer: Indexer | None
    worker: Worker | None
    status: dict


# Host status and the background threads.


def _clean(text: str) -> str:
    """A detail fit to show or log: nothing shaped like a URL, and bounded."""
    return _URL.sub("[url]", text)[:DETAIL_CHARS]


def _describe(step: str | None, error: dict) -> str:
    parts = [part for part in (step, error.get("reason"), error.get("detail")) if part]
    return _clean(": ".join(str(part) for part in parts))


def host_status(result: dict, ok_status: str = "ok") -> dict:
    """The host status a cycle result shows: ok (or demo), no_token, world_changed or
    unreachable.

    An index built from another world than the console now holds is reported as
    world_changed, with what to do. Otherwise only failures to list or read the
    tombstones folder, the archives or the live file count; a single tombstone note that
    cannot be read is a boundary, not a host fault. A missing token is reported as
    itself; every other failure, an unexpected index error included, is reported as
    unreachable, with the failing step named.
    """
    if result.get("world_changed"):
        detail = (result.get("error") or {}).get("detail") or ""
        return {"status": "world_changed", "detail": _clean(str(detail))}
    errors = result.get("errors")
    if errors is None:
        failures = [(None, result["error"])] if result.get("error") else []
    else:
        failures = [(step, errors[step]) for step in STEPS if errors.get(step)]
    if not failures:
        return {"status": ok_status, "detail": None}
    for _, error in failures:
        if error.get("reason") == "no_token":
            return {"status": "no_token", "detail": _clean(str(error.get("detail") or ""))}
    step, error = failures[0]
    return {"status": "unreachable", "detail": _describe(step, error)}


def _log(text: str) -> None:
    print(f"aurora-history: {text}", file=sys.stderr, flush=True)


def run_cycle(runtime: HostRuntime, ok_status: str = "ok") -> None:
    """One index poll of one host: index what is new and set the host's status."""
    try:
        result = runtime.indexer.cycle()
    except Exception as exc:
        result = {"error": {"reason": "index_error", "detail": f"{type(exc).__name__}: {exc}"}}
    errors = result.get("errors") or {None: result.get("error")}
    for step, error in errors.items():
        if error and error.get("reason") == "index_error":
            _log(f"host {runtime.n}: {_describe(step, error)}")
    runtime.status = host_status(result, ok_status)


def run_summary_cycle(runtime: HostRuntime) -> None:
    """One summary poll of one host: the worker keeps its jobs in step and runs one."""
    try:
        runtime.worker.cycle()
    except Exception as exc:
        _log(f"host {runtime.n}: summary worker: {_clean(f'{type(exc).__name__}: {exc}')}")


def _repeat(runtime: HostRuntime, name: str, step, poll_seconds: float, stop) -> None:
    """Run step every poll_seconds until stopped; no failure in one run, reporting it
    included, ends the thread."""
    while not stop.is_set():
        try:
            step()
        except Exception as exc:
            try:
                _log(f"host {runtime.n}: {name}: {_clean(type(exc).__name__)}")
            except Exception:
                pass
        stop.wait(poll_seconds)


def _thread(name: str, target, *args) -> threading.Thread:
    thread = threading.Thread(target=target, args=args, name=name, daemon=True)
    thread.start()
    return thread


def start_background(
    runtimes: dict[int, HostRuntime], poll_seconds: float, stop: threading.Event | None = None
) -> list[threading.Thread]:
    """Daemon threads for each host with an indexer, each polling every poll_seconds until
    stop: one indexes the host, and one runs its summary worker when it has one.

    The worker reads the index through its own connections and the indexer's state, so
    a model request that takes minutes delays no index cycle. A failed cycle keeps the
    last index readable and only changes the host's status. A demo host stays "demo"
    while its cycles succeed. A host without an indexer (no token, for one) keeps the
    status it was given and gets no thread.
    """
    stop = stop if stop is not None else threading.Event()
    threads = []
    for n, runtime in sorted(runtimes.items()):
        if runtime.indexer is None:
            continue
        ok = "demo" if (runtime.status or {}).get("status") == "demo" else "ok"
        index = functools.partial(run_cycle, runtime, ok)
        threads.append(
            _thread(f"aurora-history-host-{n}", _repeat, runtime, "poll", index, poll_seconds, stop)
        )
        if runtime.worker is not None:
            summarise = functools.partial(run_summary_cycle, runtime)
            threads.append(
                _thread(
                    f"aurora-history-summaries-{n}",
                    _repeat,
                    runtime,
                    "summaries",
                    summarise,
                    poll_seconds,
                    stop,
                )
            )
    return threads


# HTTP.


def _host_number(raw: str | None) -> int:
    """The host a request names; any whole number is a host, configured or not."""
    if raw is None or raw == "":
        raise views.BadRequest("host is required")
    if not _HOST_NUMBER.fullmatch(raw):
        raise views.BadRequest("host must be a whole number")
    return int(raw)


class _Handler(BaseHTTPRequestHandler):
    runtimes: dict[int, HostRuntime] = {}
    worker_enabled = False
    server_version = "aurora-history"
    sys_version = ""

    def log_message(self, format, *args):
        pass

    def __getattr__(self, name):
        # Every method other than GET, however it is spelled, is refused alike.
        if name.startswith("do_"):
            return self._not_allowed
        raise AttributeError(name)

    def _addressed_here(self) -> bool:
        """Whether the request names this server by a loopback name and its own port.

        The server has no authentication of its own, so a page on another site that
        rebinds its name to 127.0.0.1 must not be able to read it from the operator's
        browser; such a request carries that site's name, not one of these.
        """
        port = self.server.server_address[1]
        allowed = (f"127.0.0.1:{port}", f"localhost:{port}", f"[::1]:{port}")
        hosts = self.headers.get_all("Host") or []
        if len(hosts) == 1 and hosts[0].strip().lower() in allowed:
            return True
        self._json(421, {"error": "misdirected_request"})
        return False

    def _not_allowed(self):
        if self._addressed_here():
            self._json(405, {"error": "method_not_allowed"}, {"Allow": "GET"})

    def send_error(self, code, message=None, explain=None):
        self.close_connection = True
        try:
            phrase = HTTPStatus(code).phrase
        except ValueError:
            phrase = "error"
        self._json(code, {"error": phrase.lower().replace(" ", "_")})

    def _send(self, status: int, body: bytes, content_type: str, extra: dict | None = None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        for name, value in (SECURITY_HEADERS | (extra or {})).items():
            self.send_header(name, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, status: int, payload: dict, extra: dict | None = None):
        body = json.dumps(payload).encode("ascii")
        headers = {"Cache-Control": "no-store"} | (extra or {})
        self._send(status, body, "application/json", headers)

    def do_GET(self):
        if not self._addressed_here():
            return
        try:
            self._route()
        except Exception as exc:
            _log(f"{urllib.parse.urlsplit(self.path).path}: {_clean(type(exc).__name__)}")
            self._json(500, {"error": "internal_error"})

    def _route(self):
        parts = urllib.parse.urlsplit(self.path)
        route = parts.path
        if route == "/":
            query = parts.query if _QUERY.fullmatch(parts.query) else ""
            location = "/history" + (f"?{query}" if query else "")
            self._send(302, b"", "text/plain; charset=utf-8", {"Location": location})
        elif route in STATIC:
            self._static(*STATIC[route])
        elif route == "/api/hosts":
            self._hosts()
        elif route in VIEWS or route == DOWNLOAD:
            self._api(route, parts.query)
        else:
            self._json(404, {"error": "not_found"})

    def _static(self, name: str, content_type: str):
        try:
            body = (SITE_DIR / name).read_bytes()
        except OSError:
            self._json(404, {"error": "not_found"})
            return
        self._send(200, body, content_type, {"Cache-Control": "no-cache"})

    def _hosts(self):
        rows = []
        for n in sorted(self.runtimes):
            runtime = self.runtimes[n]
            conn = runtime.store.connect()
            try:
                conn.execute("BEGIN")
                rows.append(views.hosts_view(runtime, conn, {}))
            finally:
                conn.rollback()
                conn.close()
        self._json(200, {"hosts": rows, "worker": "on" if self.worker_enabled else "off"})

    def _params(self, query: str) -> dict:
        try:
            pairs = urllib.parse.parse_qsl(
                query, keep_blank_values=True, strict_parsing=False, max_num_fields=MAX_FIELDS
            )
        except ValueError:
            raise views.BadRequest("too many parameters") from None
        params = {}
        for name, value in pairs:
            if name in PARAMS and name not in params:
                params[name] = value
        params[WORKER_ENABLED] = bool(self.worker_enabled)
        return params

    def _api(self, route: str, query: str):
        try:
            params = self._params(query)
            n = _host_number(params.get("host"))
        except views.BadRequest as exc:
            self._json(400, {"error": "bad_request", "detail": str(exc)})
            return
        runtime = self.runtimes.get(n)
        if runtime is None:
            self._json(404, {"error": "host_unavailable"})
            return
        conn = runtime.store.connect()
        try:
            conn.execute("BEGIN")
            if route == DOWNLOAD:
                data = views.download_field(runtime, conn, params.get("key"), params.get("field"))
            else:
                body = {"host": n} | VIEWS[route](runtime, conn, params)
        except views.BadRequest as exc:
            self._json(400, {"error": "bad_request", "detail": str(exc)})
            return
        except views.NotFound as exc:
            self._json(404, {"error": exc.error})
            return
        except views.RevisionUnavailable as exc:
            self._json(409, {"error": "revision_unavailable", "revision": exc.newest})
            return
        except views.SourceFailed:
            self._json(503, {"error": "source_unavailable"})
            return
        finally:
            conn.rollback()
            conn.close()
        if route == DOWNLOAD:
            name = f"{params['key'][:16]}-{params['field'].replace(':', '-')}.txt"
            self._send(
                200,
                data,
                "text/plain; charset=utf-8",
                {
                    "Cache-Control": "no-store",
                    "Content-Disposition": f'attachment; filename="{name}"',
                },
            )
        else:
            self._json(200, body)


def make_server(
    port: int, runtimes: dict[int, HostRuntime], worker_enabled: bool
) -> ThreadingHTTPServer:
    """The page's server on the loopback address; serve_forever() starts it."""
    handler = type(
        "HistoryHandler",
        (_Handler,),
        {"runtimes": dict(runtimes), "worker_enabled": bool(worker_enabled)},
    )
    return ThreadingHTTPServer((BIND, port), handler)
