import contextlib
import json
import socket
import threading
import time

import httpx
import pytest

from codex_bridge import Server
from codex_backend import BackendError, Config
import proxy
import recorder_streams
from test_codex_backend import REQUEST, worker


@contextlib.contextmanager
def serving(server):
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


@contextlib.contextmanager
def bridge(tmp_path, before="", **settings):
    backend = worker(tmp_path, before, **settings)
    server = Server(tmp_path / "bridge.sock", backend)
    try:
        with serving(server):
            yield backend, server
    finally:
        backend.close()


def client(path):
    return httpx.Client(
        transport=httpx.HTTPTransport(uds=str(path)), base_url="http://localhost", timeout=5
    )


def test_original_fd_route_and_recorder_roundtrip_with_buffered_sse(tmp_path, monkeypatch):
    monkeypatch.setenv("LLM_BACKEND", "codex")
    monkeypatch.setenv("CODEX_BRIDGE_SOCKET", str(tmp_path / "bridge.sock"))
    monkeypatch.setenv("OPENROUTER_API_KEY", "")
    monkeypatch.setattr(proxy, "TRANSCRIPT_DIR", str(tmp_path))
    monkeypatch.setattr(proxy, "TRANSCRIPT_FILE", str(tmp_path / "transcript.jsonl"))
    monkeypatch.setattr(proxy, "PLAIN_TRANSCRIPT_FILE", str(tmp_path / "transcript.txt"))
    monkeypatch.setattr(proxy, "EVENTS_FILE", str(tmp_path / "events.jsonl"))
    with bridge(tmp_path, "time.sleep(1.1)"):
        recorder = proxy.UnixHTTPServer(str(tmp_path / "core.sock"), proxy.ProxyHTTPRequestHandler)
        with serving(recorder), client(tmp_path / "core.sock") as http:
            response = http.post("/api/v1/chat/completions", json=REQUEST)
            assert response.status_code == 200
            assert response.json()["choices"][0]["message"]["content"] == "hello"
            with http.stream(
                "POST",
                "/api/v1/chat/completions",
                json={**REQUEST, "stream": True, "stream_options": {"include_usage": True}},
            ) as streamed:
                assert streamed.status_code == 200
                raw = b"".join(streamed.iter_bytes())
                assert b": CLI pending" in raw
                assert raw.endswith(b"data: [DONE]\n\n")
                result = proxy.reconstruct_completion([raw])
                assert result["choices"][0]["message"]["content"] == "hello"
                assert result["usage"]["total_tokens"] == 14
    transcripts = [
        json.loads(line) for line in (tmp_path / "transcript.jsonl").read_text().splitlines()
    ]
    assert len(transcripts) == 2
    assert all(record["response"]["usage"]["total_tokens"] == 14 for record in transcripts)


@pytest.mark.parametrize("stream", [False, True])
def test_original_caller_disconnect_cancels_cli_through_recorder(tmp_path, monkeypatch, stream):
    monkeypatch.setenv("LLM_BACKEND", "codex")
    monkeypatch.setenv("CODEX_BRIDGE_SOCKET", str(tmp_path / "bridge.sock"))
    monkeypatch.setattr(proxy.ProxyHTTPRequestHandler, "log_transcript", lambda *a, **kw: None)
    monkeypatch.setattr(proxy, "log_event", lambda *a, **kw: None)
    with bridge(tmp_path, "time.sleep(60)") as (backend, _):
        recorder = proxy.UnixHTTPServer(str(tmp_path / "core.sock"), proxy.ProxyHTTPRequestHandler)
        with serving(recorder):
            connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            connection.connect(str(tmp_path / "core.sock"))
            body = json.dumps({**REQUEST, "stream": stream}).encode()
            connection.sendall(
                b"POST /api/v1/chat/completions HTTP/1.1\r\nHost: unix\r\nContent-Type: application/json\r\nContent-Length: "
                + str(len(body)).encode()
                + b"\r\n\r\n"
                + body
            )
            deadline = time.monotonic() + 2
            while not backend._processes and time.monotonic() < deadline:
                time.sleep(0.01)
            assert backend._processes
            connection.close()
            deadline = time.monotonic() + 3
            while backend._processes and time.monotonic() < deadline:
                time.sleep(0.01)
            assert not backend._processes
            assert backend._operator_hold.is_set()


def test_closed_output_pipes_still_honor_cancellation_and_hold_future_calls(tmp_path):
    before = """
print(json.dumps({'type':'item.completed','item':{'type':'agent_message','text':'{\"content\":\"ok\",\"tool_calls\":[]}'}}))
print(json.dumps({'type':'turn.completed','usage':{'input_tokens':0,'output_tokens':0}}))
sys.stdout.flush()
os.close(1)
os.close(2)
time.sleep(60)
"""
    backend = worker(tmp_path, before)
    cancelled = threading.Event()
    result = []

    def run():
        try:
            backend.complete(REQUEST, cancelled.is_set)
        except BackendError as error:
            result.append(error.status)

    thread = threading.Thread(target=run)
    thread.start()
    time.sleep(0.15)
    cancelled.set()
    thread.join(timeout=2)
    try:
        assert not thread.is_alive()
        assert result == [499]
        assert not backend._processes
        with pytest.raises(BackendError) as error:
            backend.complete(REQUEST)
        assert error.value.status == 503
    finally:
        backend.close()


def test_bridge_refuses_body_and_unknown_parameter_before_launch(tmp_path):
    with (
        bridge(tmp_path, request_bytes=1024) as (backend, server),
        client(server.server_address) as http,
    ):
        large = http.post("/api/v1/chat/completions", content=b"x" * 1025)
        assert large.status_code == 413
        invalid = http.post("/api/v1/chat/completions", json={**REQUEST, "max_tokens": 20})
        assert invalid.status_code == 400
        assert not backend._processes
        assert not backend._operator_hold.is_set()


def test_bridge_preserves_existing_listener(tmp_path):
    path = tmp_path / "existing.sock"
    original = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    original.bind(str(path))
    original.listen()
    inode = path.stat().st_ino
    try:
        with pytest.raises(OSError):
            Server(path, worker(tmp_path))
        assert path.stat().st_ino == inode
    finally:
        original.close()


def test_cli_registry_is_keyless_text_only_and_refuses_unenforceable_caps(monkeypatch):
    monkeypatch.setenv("LLM_BACKEND", "codex")
    monkeypatch.setenv("STREAM_MODEL_ALLOW_TEXT", "gpt-6-luna")
    monkeypatch.setenv("STREAM_MODEL_ALLOW_VISION", "")
    monkeypatch.setenv("OPENROUTER_API_KEY", "")
    assert recorder_streams.stream_credential_present()
    accepted, rejected = recorder_streams.evaluate_console({"luna": {"model": "gpt-6-luna"}}, True)
    assert accepted == {"luna": {"model": "gpt-6-luna"}}
    assert not rejected
    for field in ("temperature", "top_p", "max_tokens"):
        settings, reason = recorder_streams.validate_declaration("luna", {field: 1})
        assert settings is None and "CLI backend" in reason
    assert "buffered" in recorder_streams.readme_text()
    with pytest.raises(ValueError):
        Config("relative", "/separate-auth", "/catalog")
