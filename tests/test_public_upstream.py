"""The public shell preserves large reader responses without buffering them."""

import http.client
from contextlib import contextmanager

import pytest

from aurora_public.upstream import STREAM_CHUNK, HistoryUpstream, Unavailable


class Response:
    status = 200

    def __init__(self, length, *, declared=None, fail=False):
        self.remaining = length
        self.headers = {
            "Content-Length": str(length) if declared is None else declared,
            "Content-Type": "application/octet-stream",
            "Content-Disposition": 'attachment; filename="record.txt"',
        }
        self.reads = []
        self.fail = fail

    def getheader(self, key, default=None):
        return self.headers.get(key, default)

    def read(self, size):
        self.reads.append(size)
        if self.fail:
            raise http.client.IncompleteRead(b"partial")
        count = min(size, self.remaining)
        self.remaining -= count
        return b"x" * count


class Handler:
    def __init__(self):
        self.headers = {}
        self.status = None
        self.wfile = self
        self.count = 0
        self.largest_write = 0
        self.close_connection = False

    def send_response(self, status):
        assert self.status is None, "Never append a second response to a started body"
        self.status = status

    def send_header(self, name, value):
        self.headers[name] = value

    def end_headers(self):
        pass

    def write(self, chunk):
        self.count += len(chunk)
        self.largest_write = max(self.largest_write, len(chunk))
        assert chunk == b"x" * len(chunk)


def upstream(monkeypatch, response):
    client = HistoryUpstream(8098)

    @contextmanager
    def serve(target):
        yield response

    monkeypatch.setattr(client, "_response", serve)
    return client


@pytest.mark.parametrize("route", ["/api/download", "/api/compare"])
def test_large_reader_responses_are_complete_and_chunk_bounded(monkeypatch, route):
    size = 65 * 2**20 + 7
    response = Response(size)
    handler = Handler()
    upstream(monkeypatch, response).relay(route, handler)
    assert handler.status == 200 and handler.count == size
    assert max(response.reads) <= STREAM_CHUNK and handler.largest_write <= STREAM_CHUNK
    assert handler.headers["Content-Length"] == str(size)
    assert handler.headers["Content-Disposition"].endswith('"record.txt"')
    assert handler.headers["Cache-Control"] == "no-store"
    assert "Content-Security-Policy" in handler.headers
    assert not handler.close_connection


@pytest.mark.parametrize("declared", ["", "-1", "999999999999999999999", "1\r\nX: bad", "４"])
def test_invalid_framing_fails_before_headers(monkeypatch, declared):
    handler = Handler()
    with pytest.raises(Unavailable):
        upstream(monkeypatch, Response(0, declared=declared)).relay("/api/download", handler)
    assert handler.status is None


@pytest.mark.parametrize("fail", [False, True])
def test_short_or_broken_stream_closes_without_second_response(monkeypatch, fail):
    handler = Handler()
    upstream(monkeypatch, Response(2, declared="10", fail=fail)).relay("/api/download", handler)
    assert handler.status == 200
    assert handler.close_connection
    assert handler.count < 10


def test_relay_keeps_fixed_get_target_and_rejects_redirects(monkeypatch):
    calls = []
    response = Response(0)
    response.status = 302

    class Connection:
        def __init__(self, host, port, timeout):
            calls.append((host, port, timeout))

        def request(self, method, target, headers):
            calls.append((method, target, headers))

        def getresponse(self):
            return response

        def close(self):
            calls.append("closed")

    monkeypatch.setattr(http.client, "HTTPConnection", Connection)
    client = HistoryUpstream(8098)
    handler = Handler()
    with pytest.raises(Unavailable):
        client.relay("/api/download?host=1&field=raw&secret=discard", handler)
    assert calls[0] == ("127.0.0.1", 8098, 15)
    assert calls[1][0:2] == ("GET", "/api/download?host=1&field=raw")
    assert calls[-1] == "closed" and handler.status is None
    with pytest.raises(ValueError):
        client.relay("https://other.example/api/download", handler)
