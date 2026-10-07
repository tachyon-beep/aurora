import hashlib
import http.client
import json
import socket
import threading
from http.server import ThreadingHTTPServer

import pytest

from stage import server

TOKEN = "sekrit"
LIVE = "agent_life_transcript.jsonl"


def serve(handler):
    """A server for handler on an ephemeral loopback port, and a function that stops it
    and closes its socket; the function's ``address`` is the address it bound."""
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()

    def stop():
        httpd.shutdown()
        httpd.server_close()

    stop.address = httpd.server_address
    return httpd.server_address[1], stop


@pytest.fixture()
def dirs(tmp_path, monkeypatch):
    telemetry = tmp_path / "telemetry"
    (telemetry / "work").mkdir(parents=True)
    transcripts = tmp_path / "transcripts"
    transcripts.mkdir()
    monkeypatch.setattr(server, "TELEMETRY_DIR", str(telemetry))
    monkeypatch.setattr(server, "TRANSCRIPT_DIR", str(transcripts))
    monkeypatch.setattr(server, "DIODE_DIR", str(tmp_path / "diode"))
    monkeypatch.setenv("STAGE_CONSOLE_TOKEN", TOKEN)
    return transcripts


@pytest.fixture()
def console(dirs):
    port, stop = serve(server.ConsoleHandler)
    yield port
    stop()


def _get(port, path, token=TOKEN):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    headers = {"X-Console-Token": token} if token is not None else {}
    conn.request("GET", path, headers=headers)
    resp = conn.getresponse()
    body = resp.read()
    headers = {k.lower(): v for k, v in resp.getheaders()}
    conn.close()
    return resp.status, headers, body


def _live(dirs, data: bytes):
    (dirs / LIVE).write_bytes(data)


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def test_live_route_requires_token(console, dirs):
    _live(dirs, b"a\n")

    for token in (None, "wrong"):
        status, _, body = _get(console, "/api/history/live?offset=0", token=token)
        assert status == 401
        assert b"a\n" not in body


def test_live_route_returns_complete_lines_and_headers(console, dirs):
    first = b"x" * (200 * 1024)
    data = first + b"\nbb\nccc\n"
    _live(dirs, data)

    status, headers, body = _get(console, "/api/history/live?offset=0")

    assert status == 200
    assert headers["content-type"] == "application/octet-stream"
    assert body == data
    assert headers["x-live-size"] == str(len(data))
    assert headers["x-live-head"] == _sha(first)
    assert headers["x-live-offset"] == "0"
    assert headers["x-live-next"] == str(len(data))
    assert headers["x-content-type-options"] == "nosniff"

    offset = len(first) + 1
    status, headers, body = _get(console, f"/api/history/live?offset={offset}")
    assert status == 200
    assert body == b"bb\nccc\n"
    assert headers["x-live-head"] == _sha(first)
    assert headers["x-live-offset"] == str(offset)
    assert headers["x-live-next"] == str(len(data))


def test_live_route_holds_back_partial_last_line(console, dirs):
    _live(dirs, b"a\nbb\ncc")

    status, headers, body = _get(console, "/api/history/live?offset=0")
    assert status == 200
    assert body == b"a\nbb\n"
    assert headers["x-live-size"] == "7"
    assert headers["x-live-next"] == "5"

    status, headers, body = _get(console, "/api/history/live?offset=5")
    assert status == 200
    assert body == b""
    assert headers["x-live-next"] == "5"

    _live(dirs, b"no newline yet")
    status, headers, body = _get(console, "/api/history/live?offset=0")
    assert status == 200
    assert body == b""
    assert headers["x-live-head"] == "none"
    assert headers["x-live-next"] == "0"


def test_live_route_cuts_at_the_last_newline_within_max(console, dirs):
    lines = [bytes([97 + i % 26]) * 300 + b"\n" for i in range(10)]
    _live(dirs, b"".join(lines))

    status, headers, body = _get(console, "/api/history/live?offset=0&max=1024")

    assert status == 200
    assert body == b"".join(lines[:3])
    assert headers["x-live-next"] == str(3 * 301)


def test_live_route_reads_a_line_longer_than_max(console, dirs):
    long_line = b"y" * 5000 + b"\n"
    _live(dirs, b"a\n" + long_line + b"tail\n")

    for query in ("offset=2&max=1024", "offset=2&max=0", "offset=2&max=1"):
        status, headers, body = _get(console, f"/api/history/live?{query}")
        assert status == 200
        assert body == long_line
        assert headers["x-live-next"] == str(2 + len(long_line))


def test_live_route_clamps_max(console, dirs, monkeypatch):
    monkeypatch.setattr(server, "HISTORY_LIVE_MAX_BYTES", 2048)
    lines = [b"z" * 999 + b"\n"] * 5
    _live(dirs, b"".join(lines))

    status, _, body = _get(console, f"/api/history/live?offset=0&max={10**12}")

    assert status == 200
    assert body == b"".join(lines[:2])


def test_live_route_refuses_a_line_over_the_limit(console, dirs, monkeypatch):
    monkeypatch.setattr(server, "HISTORY_LINE_MAX_BYTES", 4096)
    _live(dirs, b"a\n" + b"x" * 4095 + b"\n" + b"y" * 4096 + b"\n" + b"z" * 5000)

    status, _, body = _get(console, "/api/history/live?offset=2&max=1024")
    assert status == 200
    assert body == b"x" * 4095 + b"\n"

    status, headers, body = _get(console, "/api/history/live?offset=4098&max=1024")
    assert status == 413
    assert json.loads(body) == {"error": "line too long", "offset": 4098}
    assert "x-live-next" not in headers

    status, _, body = _get(console, "/api/history/live?offset=8195&max=1024")
    assert status == 413
    assert json.loads(body) == {"error": "line too long", "offset": 8195}


def test_live_route_head_stops_at_the_line_limit(console, dirs, monkeypatch):
    monkeypatch.setattr(server, "HISTORY_LINE_MAX_BYTES", 4096)

    _live(dirs, b"x" * 4095 + b"\nshort\n")
    status, headers, _ = _get(console, "/api/history/live?offset=4096")
    assert status == 200
    assert headers["x-live-head"] == _sha(b"x" * 4095)

    _live(dirs, b"x" * 4096 + b"\nshort\n")
    status, headers, body = _get(console, "/api/history/live?offset=4097")
    assert status == 200
    assert body == b"short\n"
    assert headers["x-live-head"] == "none"


def test_live_route_rejects_bad_offset(console, dirs):
    _live(dirs, b"a\n")

    for query in (
        "",
        "offset=",
        "offset=-1",
        "offset=abc",
        "offset=1.5",
        "offset=+1",
        "offset=%201",
        "offset=0&max=-1",
        "offset=0&max=abc",
        "offset=0&max=",
    ):
        status, _, body = _get(console, f"/api/history/live?{query}")
        assert status == 400, query
        assert b"a\n" not in body


def test_live_route_offset_past_end_is_empty(console, dirs):
    _live(dirs, b"a\nbb\n")

    for offset in (5, 6, 10**30):
        status, headers, body = _get(console, f"/api/history/live?offset={offset}")
        assert status == 200
        assert body == b""
        assert headers["x-live-size"] == "5"
        assert headers["x-live-head"] == _sha(b"a")
        assert headers["x-live-offset"] == str(offset)
        assert headers["x-live-next"] == str(offset)


def test_live_route_missing_file_is_404(console, dirs):
    status, _, body = _get(console, "/api/history/live?offset=0")

    assert status == 404
    assert json.loads(body) == {"error": "no live file"}


def test_live_route_does_not_follow_a_link_out_of_the_transcripts(console, dirs, tmp_path):
    outside = tmp_path / "outside.jsonl"
    outside.write_bytes(b"outside the transcripts\n")
    (dirs / LIVE).symlink_to(outside)

    status, headers, body = _get(console, "/api/history/live?offset=0")

    assert status == 404
    assert b"outside" not in body
    assert "x-live-head" not in headers


def test_live_route_rejects_post(console, dirs):
    _live(dirs, b"a\n")
    conn = http.client.HTTPConnection("127.0.0.1", console, timeout=5)
    conn.request("POST", "/api/history/live?offset=0", headers={"X-Console-Token": TOKEN})
    resp = conn.getresponse()
    resp.read()
    conn.close()

    assert resp.status == 405


def test_stream_port_does_not_serve_live_route(dirs):
    _live(dirs, b"a\n")
    port, stop = serve(server.StreamHandler)
    try:
        for token in (None, TOKEN):
            status, headers, body = _get(port, "/api/history/live?offset=0", token=token)
            assert status == 404
            assert b"a\n" not in body
            assert "x-live-head" not in headers
    finally:
        stop()


def test_serve_binds_loopback_and_stop_releases_the_port():
    port, stop = serve(server.StreamHandler)
    assert stop.address == ("127.0.0.1", port)

    stop()

    with pytest.raises(ConnectionRefusedError):
        socket.create_connection(("127.0.0.1", port), timeout=2).close()
