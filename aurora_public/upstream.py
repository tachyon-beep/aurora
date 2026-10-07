"""Bounded GET-only access to the existing loopback history service."""

import http.client
import json
from contextlib import contextmanager
from urllib.parse import parse_qsl, urlencode, urlsplit

from aurora_history.server import DOWNLOAD, MAX_FIELDS, PARAMS, SECURITY_HEADERS, VIEWS

ROUTES = frozenset(VIEWS) | {DOWNLOAD, "/api/hosts"}
MAX_RESPONSE = 32 * 2**20
STREAM_CHUNK = 64 * 1024


class Unavailable(Exception):
    pass


class HistoryUpstream:
    def __init__(self, port):
        if type(port) is not int or not 1 <= port <= 65535:
            raise ValueError("Invalid history port")
        self.port = port

    @contextmanager
    def _response(self, target):
        parts = urlsplit(target)
        if parts.scheme or parts.netloc or parts.fragment or parts.path not in ROUTES:
            raise ValueError("Not a history API route")
        try:
            pairs = parse_qsl(parts.query, keep_blank_values=True, max_num_fields=MAX_FIELDS)
        except ValueError:
            raise ValueError("Too many history parameters") from None
        query = urlencode([(k, v) for k, v in pairs if k in PARAMS])
        path = parts.path + ("?" + query if query else "")
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=15)
        try:
            connection.request("GET", path, headers={"Accept": "application/json"})
            response = connection.getresponse()
            if 300 <= response.status < 400:
                raise Unavailable("History response unavailable")
            yield response
        except (OSError, http.client.HTTPException):
            raise Unavailable("History service unavailable") from None
        finally:
            connection.close()

    @staticmethod
    def _headers(response):
        kind = response.getheader("Content-Type", "application/octet-stream")
        if "\r" in kind or "\n" in kind:
            raise Unavailable("Invalid history content type")
        headers = {"Cache-Control": "no-store"}
        disposition = response.getheader("Content-Disposition")
        if disposition and "\r" not in disposition and "\n" not in disposition:
            headers["Content-Disposition"] = disposition
        return kind, headers

    def get(self, target):
        """Bounded metadata lookup used only to verify retained source links."""
        with self._response(target) as response:
            body = response.read(MAX_RESPONSE + 1)
            if len(body) > MAX_RESPONSE:
                raise Unavailable("History metadata unavailable")
            kind, headers = self._headers(response)
            return response.status, body, kind, headers

    def relay(self, target, handler):
        """Stream the existing API without reducing its download or comparison limits.

        History always supplies Content-Length. Only one chunk is held here, even for
        complete fields and diffs of two maximum-size records. Once headers have been
        sent, a short upstream response closes the connection rather than appending a
        second HTTP response to the source bytes.
        """
        started = False
        try:
            with self._response(target) as response:
                raw_length = response.getheader("Content-Length", "")
                if not raw_length.isascii() or not raw_length.isdecimal() or len(raw_length) > 20:
                    raise Unavailable("Invalid history content length")
                remaining = int(raw_length)
                kind, headers = self._headers(response)
                started = True
                handler.send_response(response.status)
                handler.send_header("Content-Type", kind)
                handler.send_header("Content-Length", raw_length)
                for name, value in (SECURITY_HEADERS | headers).items():
                    handler.send_header(name, value)
                handler.end_headers()
                while remaining:
                    chunk = response.read(min(STREAM_CHUNK, remaining))
                    if not chunk:
                        raise Unavailable("Incomplete history response")
                    handler.wfile.write(chunk)
                    remaining -= len(chunk)
        except (Unavailable, OSError, http.client.HTTPException):
            if not started:
                raise Unavailable("History service unavailable") from None
            handler.close_connection = True

    def verified_reader(self, source):
        """A source link is usable only when its exact pinned entry still resolves."""
        if source.get("kind") != "history" or not source.get("reader_href"):
            return None
        expected = f"/history?{urlencode({'host': source['host'], 'entry': source['key'], 'rev': source['revision']})}"
        if source["reader_href"] != expected:
            return None
        anchor = source.get("metadata", {}).get("anchor")
        if not isinstance(anchor, str):
            return None
        status, body, _, _ = self.get(
            "/api/entry?" + urlencode({"host": source["host"], "key": anchor})
        )
        try:
            first = json.loads(body)
        except (ValueError, UnicodeError):
            return None
        if (
            status != 200
            or first.get("key") != anchor
            or first.get("host") != source["host"]
            or first.get("seq") != 1
        ):
            return None
        query = urlencode({"host": source["host"], "key": source["key"], "rev": source["revision"]})
        status, body, _, _ = self.get("/api/entry?" + query)
        if status != 200:
            return None
        try:
            record = json.loads(body)
        except (ValueError, UnicodeError):
            return None
        if (
            record.get("key") != source["key"]
            or record.get("host") != source["host"]
            or record.get("seq") != source.get("metadata", {}).get("seq")
        ):
            return None
        return expected
