"""Shared public shell over the unchanged history reader and its read-only API."""

from http.server import ThreadingHTTPServer
import json
import re
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from aurora_history.server import BIND, SITE_DIR, _QUERY, _Handler
from aurora_public import render
from aurora_public.editorial import SOURCES
from aurora_public.upstream import ROUTES, Unavailable

PUBLIC_DIR = Path(__file__).resolve().parent / "site"


def reader_html(fixture=True, world=None):
    html = (SITE_DIR / "index.html").read_text()
    title = "Content · Aurora preview" if fixture else "Content · Aurora"
    html = html.replace("<title>Agent history</title>", f"<title>{title}</title>")
    html = html.replace("</head>", '<link rel="stylesheet" href="/public/public.css">\n</head>')
    html = html.replace("<body>", '<body class="pub-reader" data-default-view="overview">')
    lines = html.splitlines()
    turns = next(i for i, line in enumerate(lines) if 'id="tab-turns"' in line)
    overview = next(i for i, line in enumerate(lines) if 'id="tab-ov"' in line)
    lines[turns], lines[overview] = lines[overview], lines[turns]
    html = "\n".join(lines)
    html = html.replace(
        '<div class="app" id="app">',
        render.header("Content", fixture, world)
        + '<div class="app" id="app" role="main" aria-label="Recorded content">',
    )
    html = html.replace(
        "Agent history<span>Aurora · operator</span>",
        "Content<span>The full recorded history</span>",
    )
    return html


class PublicHandler(_Handler):
    editorial = None

    def _html(self, body):
        self._send(
            200, body.encode("utf-8"), "text/html; charset=utf-8", {"Cache-Control": "no-store"}
        )

    def _route(self):
        parts = urlsplit(self.path)
        route = parts.path
        if route == "/" and parts.query and _QUERY.fullmatch(parts.query):
            self._send(
                302, b"", "text/plain; charset=utf-8", {"Location": "/history?" + parts.query}
            )
        elif route == "/":
            self._html(render.broadsheet(self.editorial.snapshot()))
        elif route in ("/history", "/content"):
            self._html(reader_html())
        elif route == "/about":
            self._html(render.about())
        elif route == "/outputs":
            self._html(
                render.outputs(
                    render.sources({"sources": [SOURCES["count_edit"]]}),
                    render.sources({"sources": [SOURCES["handover_note"]]}),
                )
            )
        elif route == "/archive":
            self._html(render.archive(self.editorial.snapshot()))
        elif route.startswith("/stories/"):
            story = self.editorial.story(route.removeprefix("/stories/"))
            if story is None:
                self._json(404, {"error": "not_found"})
            else:
                self._html(render.story_page(story))
        elif route == "/public/public.css":
            self._send(
                200,
                (PUBLIC_DIR / "public.css").read_bytes(),
                "text/css; charset=utf-8",
                {"Cache-Control": "no-cache"},
            )
        else:
            super()._route()


def make_server(port, runtimes, editorial):
    handler = type(
        "PreviewHandler",
        (PublicHandler,),
        {"runtimes": dict(runtimes), "worker_enabled": True, "editorial": editorial},
    )
    return ThreadingHTTPServer((BIND, port), handler)


class SiteHandler(PublicHandler):
    """Production shell: the existing history process still owns its index and APIs."""

    settings = None
    upstream = None
    feedback = None

    def _feedback_source(self, route):
        match = re.fullmatch(r"/api/outputs/([a-f0-9]{64})/feedback", route)
        if not match or self.feedback is None:
            return None
        source = self.editorial.source(match.group(1))
        return source if source and source.get("kind") == "output" else None

    def do_POST(self):
        if not self._addressed_here():
            return
        parts = urlsplit(self.path)
        if self.feedback is None or not parts.path.startswith("/api/outputs/"):
            self._json(405, {"error": "method_not_allowed"}, {"Allow": "GET"})
            return
        source = self._feedback_source(parts.path)
        if source is None or parts.query:
            self._json(404, {"error": "not_found"})
            return
        port = self.server.server_address[1]
        origins = {f"http://127.0.0.1:{port}", f"http://localhost:{port}", f"http://[::1]:{port}"}
        if self.settings.public_origin:
            origins.add(self.settings.public_origin)
        supplied = self.headers.get_all("Origin") or []
        if len(supplied) != 1 or supplied[0] not in origins:
            self._json(403, {"error": "origin_not_allowed"})
            return
        lengths = self.headers.get_all("Content-Length") or []
        types = self.headers.get_all("Content-Type") or []
        if (
            self.headers.get_all("Transfer-Encoding")
            or len(lengths) != 1
            or not lengths[0].isascii()
            or not lengths[0].isdecimal()
            or len(lengths[0]) > 3
            or not 1 <= int(lengths[0]) <= 256
            or len(types) != 1
            or types[0].split(";", 1)[0].strip().lower() != "application/json"
        ):
            self.close_connection = True
            self._json(400, {"error": "bad_request"})
            return
        try:
            self.connection.settimeout(5)
            body = self.rfile.read(int(lengths[0])).decode("utf-8")

            def unique(pairs):
                result = {}
                for key, value in pairs:
                    if key in result:
                        raise ValueError("Repeated field")
                    result[key] = value
                return result

            event = json.loads(body, object_pairs_hook=unique)
            if not isinstance(event, dict):
                raise ValueError
            if event.get("event") == "view":
                if set(event) != {"event"}:
                    raise ValueError
            elif event.get("event") == "reaction":
                if set(event) != {"event", "reaction"} or event["reaction"] not in (
                    "thumbsup",
                    "heart",
                    "thinking",
                    "surprised",
                ):
                    raise ValueError
            else:
                raise ValueError
        except (OSError, UnicodeError, ValueError):
            self.close_connection = True
            self._json(400, {"error": "bad_request"})
            return
        try:
            self._json(200, self.feedback.record(source, **event))
        except (OSError, ValueError):
            self._json(503, {"error": "feedback_unavailable"})

    def _route(self):
        parts = urlsplit(self.path)
        route = parts.path
        fixture, world = self.settings.fixture, self.settings.world
        if route.startswith("/api/outputs/"):
            source = self._feedback_source(route)
            if source is None:
                self._json(404, {"error": "not_found"})
                return
            try:
                self._json(200, self.feedback.read(source))
            except (OSError, ValueError):
                self._json(503, {"error": "feedback_unavailable"})
        elif route == "/public/feedback.js":
            self._send(
                200,
                (PUBLIC_DIR / "feedback.js").read_bytes(),
                "text/javascript; charset=utf-8",
                {"Cache-Control": "no-cache"},
            )
        elif route in ROUTES:
            try:
                self.upstream.relay(self.path, self)
            except ValueError:
                self._json(400, {"error": "bad_request"})
            except Unavailable:
                self._json(503, {"error": "source_unavailable"})
        elif route in ("/content", "/history"):
            self._html(reader_html(fixture, world))
        elif route == "/about":
            self._html(render.about(fixture, world))
        elif route == "/outputs":
            try:
                raw = parse_qs(parts.query, max_num_fields=4).get("page", ["1"])
                page_number = int(raw[0])
                if len(raw) != 1 or not 1 <= page_number <= 100000:
                    raise ValueError
            except ValueError:
                self._json(400, {"error": "bad_request"})
                return
            items = self.editorial.sources(kind="output", limit=21, offset=(page_number - 1) * 20)
            self._html(
                render.output_index(
                    items[:20],
                    fixture,
                    world,
                    page_number,
                    len(items) > 20,
                    self.editorial.snapshot().get("health"),
                )
            )
        elif route.startswith(("/sources/", "/outputs/", "/read/")):
            source = self.editorial.source(route.rsplit("/", 1)[-1])
            if source is None or (route.startswith("/outputs/") and source["kind"] != "output"):
                self._json(404, {"error": "not_found"})
                return
            if route.startswith("/read/"):
                try:
                    health = self.editorial.snapshot().get("health", {})
                    target = (
                        self.upstream.verified_reader(source)
                        if source["world"] == world
                        and health.get(f"host-{source['host']}", {}).get("status")
                        in ("ok", "empty")
                        and health.get(f"host-{source['host']}", {}).get("anchor")
                        else None
                    )
                except (ValueError, Unavailable):
                    target = None
                if target:
                    self._send(
                        302,
                        b"",
                        "text/plain; charset=utf-8",
                        {"Location": target, "Cache-Control": "no-store"},
                    )
                else:
                    self._html(render.source_page(source, fixture, world, unavailable=True))
            else:
                self._html(
                    render.source_page(source, fixture, world, feedback=self.feedback is not None)
                )
        elif route == "/editions":
            self._html(render.editions_page(self.editorial.editions(), fixture, world))
        elif route.startswith("/stories/"):
            story = self.editorial.story(route.removeprefix("/stories/"))
            try:
                versions = parse_qs(parts.query, max_num_fields=4).get("version")
                if versions is not None:
                    if len(versions) != 1 or not versions[0].isdecimal() or len(versions[0]) > 9:
                        raise ValueError
                    version = int(versions[0])
                    saved = next(
                        (s for s in (story or {}).get("versions", []) if s["version"] == version),
                        None,
                    )
                    story = saved | {"versions": [], "historical": True} if saved else None
            except ValueError:
                self._json(400, {"error": "bad_request"})
                return
            if story is None:
                self._json(404, {"error": "not_found"})
            else:
                self._html(render.story_page(story))
        elif route.startswith("/editions/"):
            number = route.rsplit("/", 1)[-1]
            edition = (
                self.editorial.edition(int(number))
                if number.isdecimal() and len(number) < 10
                else None
            )
            if edition is None:
                self._json(404, {"error": "not_found"})
            else:
                edition["historical"] = True
                self._html(render.broadsheet(edition))
        else:
            super()._route()


def make_site_server(settings, newsroom, upstream):
    feedback = None
    if settings.feedback_enabled:
        from aurora_public.feedback import Feedback

        feedback = Feedback(settings.outputs, settings.world)
    handler = type(
        "SiteHandler",
        (SiteHandler,),
        {
            "settings": settings,
            "editorial": newsroom,
            "upstream": upstream,
            "feedback": feedback,
        },
    )
    return ThreadingHTTPServer((BIND, settings.port), handler)
