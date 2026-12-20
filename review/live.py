"""Read the running experiment through fixed loopback stage and console routes."""

import http.client
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import PurePosixPath
from urllib.error import HTTPError
from urllib.parse import quote, unquote, urlencode
from urllib.request import ProxyHandler, Request, build_opener

from aurora_history.sources import ConsoleSource, NoRedirect, SourceUnavailable
from review.records import HISTORY_ROUTES, MEDIA_TYPES, RecordResponse, Records
from scripts import overview
from stage import blog

_JSON_LIMIT = 16 * 1024 * 1024
_CONSOLE_ROOTS = {"telemetry", "transcripts", "diode"}
_DIAGNOSTICS = {
    "diag/streams": (),
    "diag/stream": ("name", "offset", "limit"),
    "diag/volumes": (),
    "diag/incarnations": (),
    "diag/incarnation": ("life", "offset", "limit"),
    "diag/entry": ("index",),
}


class StageError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


class _UnconfiguredConsole:
    def __getattr__(self, name):
        raise SourceUnavailable("no_token", "Private console credential unavailable")


def _source(agent):
    try:
        return ConsoleSource(overview.console_port(agent), overview.console_token(agent))
    except SourceUnavailable:
        return _UnconfiguredConsole()


def _open(agent, path, params, *, private):
    port = overview.console_port(agent) if private else overview.stream_port(agent)
    headers = {}
    if private:
        token = overview.console_token(agent)
        if not token or not all("!" <= ch <= "~" for ch in token):
            raise StageError(503, "Private console credential unavailable")
        headers["X-Console-Token"] = token
    url = f"http://127.0.0.1:{port}{path}"
    if params:
        url += "?" + urlencode(params)
    opener = build_opener(ProxyHandler({}), NoRedirect)
    try:
        return opener.open(Request(url, headers=headers), timeout=10)
    except HTTPError as exc:
        exc.close()
        raise StageError(404 if exc.code == 404 else 503, "Stage evidence unavailable") from None


def _size(response):
    raw = response.getheader("Content-Length", "")
    if not raw.isascii() or not raw.isdecimal() or len(raw) > 19:
        raise StageError(502, "Invalid stage response length")
    return int(raw)


def _read(agent, path, params=None, *, private=True):
    with _open(agent, path, params or {}, private=private) as response:
        size = _size(response)
        if size > _JSON_LIMIT:
            raise StageError(502, "Stage listing exceeds the read limit")
        body = response.read(size)
        if len(body) != size:
            raise StageError(502, "Incomplete stage response")
        return json.loads(body)


def _parts(path):
    if not isinstance(path, str) or "\\" in path or any(ord(c) < 32 or ord(c) == 127 for c in path):
        raise StageError(400, "Invalid evidence path")
    parts = path.split("/") if path else []
    if any(part in {"", ".", ".."} for part in parts):
        raise StageError(400, "Invalid evidence path")
    return parts


def _file_params(params):
    if params.get("root") not in _CONSOLE_ROOTS:
        raise StageError(404, "Unknown evidence root")
    path = params.get("path", "")
    _parts(path)
    return {"root": params["root"], "path": path}


def _binary(agent, route, params, mime, *, private, filename=None):
    response = _open(agent, route, params, private=private)
    try:
        size = _size(response)
    except StageError:
        response.close()
        raise
    headers = {"Content-Security-Policy": "default-src 'none'; sandbox"}
    if filename:
        headers["Content-Disposition"] = "attachment; filename*=UTF-8''" + quote(filename, safe="")
    return RecordResponse(200, mime, response, size, headers)


def _sense(agent):
    value = _read(agent, "/api/sense", private=False)
    for feed in value["feeds"]:
        url = feed.pop("url", None)
        feed.update(url=None, name=None, file=None, epoch=feed.get("captured_epoch"))
        if not url or not url.startswith("/frame/"):
            continue
        path = unquote(url[len("/frame/") :])
        parts = _parts(path)
        if len(parts) != 2 or feed.get("feed") != parts[0] or not parts[1].endswith(".jpg"):
            continue
        feed.update(
            name=parts[1],
            file=path,
            epoch=feed.get("captured_epoch"),
            url=f"/api/agent/{agent}/media?" + urlencode({"root": "sense", "path": path}),
        )
    return value


def _media(agent, params):
    parts = _parts(params.get("path", ""))
    root = params.get("root")
    if len(parts) == 2:
        feed, name = parts
        if root == "sense" and feed.isascii() and feed.isdigit() and name.endswith(".jpg"):
            return _binary(
                agent,
                "/frame/" + feed + "/" + quote(name, safe=""),
                {},
                "image/jpeg",
                private=False,
            )
        if root == "diode" and feed == "spoken" and name.endswith(".mp3"):
            return _binary(agent, "/audio/" + quote(name, safe=""), {}, "audio/mpeg", private=False)
    if root in _CONSOLE_ROOTS and parts:
        mime = MEDIA_TYPES.get(PurePosixPath(parts[-1]).suffix.lower())
        if mime:
            return _binary(agent, "/download", _file_params(params), mime, private=True)
    raise StageError(404, "Unknown media")


def _posts(agent, params):
    setting = overview._env(f"HOST{agent}_STAGE_PUBLISH_BLOG", "") if agent > 1 else ""
    if (setting or overview._env("STAGE_PUBLISH_BLOG", "1")).lower() in {"0", "no", "off", "false"}:
        raise StageError(404, "Publication disabled")
    try:
        page = int(params.get("page", "1"))
    except (ValueError, TypeError):
        raise StageError(400, "Invalid page") from None
    try:
        rows = _read(agent, "/api/browse", {"root": "diode", "path": "blog"})["entries"]
    except StageError as exc:
        if exc.status != 404:
            raise
        rows = []
    names = sorted(
        (
            r["name"]
            for r in rows
            if r.get("is_dir") is False and r["name"].endswith(".md") and "/" not in r["name"]
        ),
        reverse=True,
    )
    truncated = len(names) > blog.POSTS_MAX
    names = names[: blog.POSTS_MAX]
    span = blog.paginate(len(names), page)
    if not span:
        raise StageError(404, "Page out of range")
    start, end, pages = span
    posts = []
    for name in names[start:end]:
        path = "blog/" + name
        _parts(path)
        try:
            preview = _read(agent, "/api/file", {"root": "diode", "path": path})
        except StageError as exc:
            if exc.status == 404:
                continue
            raise
        if preview.get("binary"):
            continue
        raw = preview["content"].encode("utf-8")
        text = raw[: blog.POST_READ_BYTES].decode("utf-8", "replace")
        stem = name[:-3]
        epoch = blog._stamp_epoch(stem)
        stamp = blog._stamp_label(stem, epoch)
        posts.append(
            {
                "name": stem,
                "path": path,
                "text": text,
                "title": blog.first_heading(text) or stamp,
                "epoch": epoch,
                "stamp": stamp,
                "truncated": preview.get("truncated", False) or len(raw) > blog.POST_READ_BYTES,
            }
        )
    return {
        "posts": posts,
        "page": page,
        "pages": pages,
        "total": len(names),
        "truncated": truncated,
    }


class LiveRecords:
    def __init__(self, state_dir, agent_count):
        self.count = agent_count
        self.run_id = state_dir.name
        self.history = Records(state_dir, state_dir, agent_count, source_factory=_source)
        self._lock = threading.Lock()
        self._poller = None
        self._stopped = threading.Event()
        self._last_fleet = None
        self._fleet_time = 0

    def prepare(self):
        """Start the operator's local history indexer once, without any model worker."""
        with self._lock:
            if self._poller is None:
                self._poller = threading.Thread(target=self._index_loop, daemon=True)
                self._poller.start()

    def _index_loop(self):
        while not self._stopped.is_set():
            self.history.prepare()
            self._stopped.wait(15)

    def close(self):
        self._stopped.set()

    def fleet(self):
        def load(agent):
            row = {
                "agent": agent,
                "model": overview.configured_model(agent),
                "effort": overview.configured_effort(agent),
            }
            try:
                row["stage"] = _read(agent, "/api/stream", private=False)
            except (StageError, OSError, http.client.HTTPException, ValueError):
                row.update(stage=None, error="Stage unavailable")
            return row

        with self._lock:
            if self._last_fleet and time.monotonic() - self._fleet_time < 4:
                return self._last_fleet
            with ThreadPoolExecutor(max_workers=min(self.count, 10)) as pool:
                rows = list(pool.map(load, range(1, self.count + 1)))
            self._last_fleet = {
                "mode": "live",
                "run_id": self.run_id,
                "captured_at": time.time(),
                "agents": rows,
            }
            self._fleet_time = time.monotonic()
            return self._last_fleet

    def get(self, agent, route, params):
        if type(agent) is not int or not 1 <= agent <= self.count:
            return RecordResponse.json({"error": "Unknown agent"}, 404)
        try:
            if route in HISTORY_ROUTES:
                return self.history.get(agent, route, params)
            if route in _DIAGNOSTICS:
                query = {k: params[k] for k in _DIAGNOSTICS[route] if k in params}
                return RecordResponse.json(_read(agent, "/api/" + route, query))
            if route == "roots":
                return RecordResponse.json(
                    {"roots": sorted(_CONSOLE_ROOTS.intersection(_read(agent, "/api/roots")))}
                )
            if route in {"browse", "file", "download"}:
                query = _file_params(params)
                if route == "download":
                    if not query["path"]:
                        raise StageError(404, "File required")
                    return _binary(
                        agent,
                        "/download",
                        query,
                        "application/octet-stream",
                        private=True,
                        filename=PurePosixPath(query["path"]).name,
                    )
                if route == "file" and params.get("tail") == "1":
                    query["tail"] = "1"
                return RecordResponse.json(_read(agent, "/api/" + route, query))
            if route == "diff":
                return RecordResponse.json(_read(agent, "/api/diff"))
            if route in {"lineage", "snapshot"}:
                return RecordResponse.json(
                    _read(
                        agent,
                        "/api/lineage" if route == "lineage" else "/api/stream",
                        private=False,
                    )
                )
            if route == "sense":
                return RecordResponse.json(_sense(agent))
            if route == "media":
                return _media(agent, params)
            if route == "blog":
                return RecordResponse.json(_posts(agent, params))
            return RecordResponse.json({"error": "Unknown evidence route"}, 404)
        except StageError as exc:
            return RecordResponse.json({"error": str(exc)}, exc.status)
        except (OSError, http.client.HTTPException, SourceUnavailable):
            return RecordResponse.json({"error": "Evidence source unavailable"}, 503)
        except (TypeError, KeyError, ValueError):
            return RecordResponse.json({"error": "Invalid stage response"}, 502)
