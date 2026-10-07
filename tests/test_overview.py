import http.client
import io
import json
import sys
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import overview  # noqa: E402


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


@pytest.fixture
def server(monkeypatch):
    clock = Clock()
    monkeypatch.setattr(overview, "monotonic", clock)
    calls = []
    monkeypatch.setattr(overview, "summarise", lambda results: {"ok": True})
    monkeypatch.setattr(overview, "collect", lambda count: [])
    commentator = overview.Commentator(2)
    monkeypatch.setattr(
        commentator, "maybe_refresh", lambda force=False: calls.append(force) or True
    )

    class TestHandler(overview.Handler):
        hosts = 2

    TestHandler.commentator = commentator
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), TestHandler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    httpd.clock = clock
    httpd.calls = calls
    httpd.port = httpd.server_address[1]
    yield httpd
    httpd.shutdown()
    httpd.server_close()
    thread.join(5)


def request(server, method, path, headers=None, host="default"):
    conn = http.client.HTTPConnection("127.0.0.1", server.port, timeout=5)
    conn.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
    if host == "default":
        conn.putheader("Host", f"127.0.0.1:{server.port}")
    elif host is not None:
        conn.putheader("Host", host)
    for key, value in (headers or {}).items():
        conn.putheader(key, value)
    conn.putheader("Content-Length", "0")
    conn.endheaders()
    response = conn.getresponse()
    body = response.read()
    conn.close()
    return response.status, body


def test_valid_hosts_accepted(server):
    assert request(server, "GET", "/api/all")[0] == 200
    assert request(server, "GET", "/api/all", host=f"localhost:{server.port}")[0] == 200


@pytest.mark.parametrize(
    "host",
    [None, "127.0.0.1", "localhost", "evil.example:{port}", "127.0.0.1:1", "127.0.0.1.evil:{port}"],
)
def test_bad_host_rejected_and_logged(server, host, capsys):
    if host is not None:
        host = host.format(port=server.port)
    status, body = request(server, "GET", "/api/commentary", host=host)
    assert status in (421, 403)
    assert body
    assert capsys.readouterr().err.count("overview: rejected") == 1


def test_origin_null_rejected(server, capsys):
    status, _ = request(server, "GET", "/api/all", headers={"Origin": "null"})
    assert status in (421, 403)
    assert capsys.readouterr().err.count("overview: rejected") == 1


def test_accepted_request_logs_nothing(server, capsys):
    request(server, "GET", "/api/all")
    assert capsys.readouterr().err == ""


def test_get_never_forces_and_query_is_ignored(server):
    status, _ = request(server, "GET", "/api/commentary?force=1")
    assert status == 200
    assert server.calls == [False]


def test_post_refresh_and_rate_limit(server):
    assert request(server, "POST", "/api/commentary/refresh")[0] == 200
    assert server.calls == [True]
    assert request(server, "POST", "/api/commentary/refresh")[0] == 429
    server.clock.now += 59
    assert request(server, "POST", "/api/commentary/refresh")[0] == 429
    server.clock.now += 1
    assert request(server, "POST", "/api/commentary/refresh")[0] == 200
    assert server.calls == [True, True]


def test_post_origin_checks(server):
    port = server.port
    for origin in (f"http://127.0.0.1:{port}", f"http://localhost:{port}"):
        server.clock.now += 100
        assert request(server, "POST", "/api/commentary/refresh", {"Origin": origin})[0] == 200
    for origin in ("http://evil.example", f"http://127.0.0.1:{port + 1}", "null"):
        server.clock.now += 100
        status, _ = request(server, "POST", "/api/commentary/refresh", {"Origin": origin})
        assert status in (421, 403)
    assert server.calls == [True, True]


def test_post_other_route_and_host_check(server):
    assert request(server, "POST", "/api/commentary")[0] == 404
    assert request(server, "POST", "/api/commentary/refresh", host="evil.example")[0] == 421
    assert server.calls == []


def test_page_uses_post(server):
    assert "force=1" not in overview.PAGE
    assert '"/api/commentary/refresh", {method:"POST"' in overview.PAGE


def test_model_opener_refuses_redirects(monkeypatch):
    handler = overview._NoRedirect()
    req = urllib.request.Request("https://a.example/x", headers={"Authorization": "Bearer k"})
    assert (
        handler.redirect_request(req, io.BytesIO(), 302, "Found", {}, "https://b.example/") is None
    )


def test_generate_uses_the_no_redirect_opener(monkeypatch):
    seen = {}

    class Reply(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def fake_open(request, timeout):
        seen["auth"] = request.get_header("Authorization")
        seen["body"] = json.loads(request.data)
        return Reply(json.dumps({"choices": [{"message": {"content": "hello"}}]}).encode())

    monkeypatch.setattr(overview, "open_model_request", fake_open)
    monkeypatch.setattr(overview, "_digest", lambda count: "digest")
    monkeypatch.setattr(overview, "summary_endpoint", lambda: ("https://u/chat", "k", "m"))
    commentator = overview.Commentator(3)
    commentator._generate()
    assert commentator.snapshot()["text"] == "hello"
    assert seen["auth"] == "Bearer k"
    assert "3 autonomous agents run" in seen["body"]["messages"][0]["content"]


def test_opener_is_a_real_no_redirect_opener(monkeypatch):
    built = {}
    monkeypatch.setattr(
        urllib.request,
        "build_opener",
        lambda *handlers: (
            built.setdefault("h", handlers) and type("O", (), {"open": lambda *a, **k: "r"})()
        ),
    )
    assert overview.open_model_request("req", 1) == "r"
    assert built["h"] == (overview._NoRedirect,)


@pytest.fixture
def env(monkeypatch):
    values = {}
    monkeypatch.setattr(overview, "_env", lambda name, default="": values.get(name, default))
    return values


def test_endpoint_stage_pair(env):
    env.update(
        STAGE_SUMMARY_BASE_URL="https://s/v1/",
        STAGE_SUMMARY_API_KEY="stage-key",
        LLM_BASE_URL="https://l/v1",
        LLM_API_KEY="llm-key",
        LLM_MODEL="m",
    )
    assert overview.summary_endpoint() == ("https://s/v1/chat/completions", "stage-key", "m")


def test_endpoint_stage_url_without_key_does_not_borrow_llm_key(env):
    env.update(
        STAGE_SUMMARY_BASE_URL="https://s/v1", LLM_BASE_URL="https://l/v1", LLM_API_KEY="llm-key"
    )
    env["STAGE_SUMMARY_MODEL"] = "sm"
    assert overview.summary_endpoint() == ("https://s/v1/chat/completions", "", "sm")


def test_endpoint_stage_key_alone_is_not_sent_to_llm_url(env):
    env.update(STAGE_SUMMARY_API_KEY="stage-key", LLM_BASE_URL="https://l/v1", LLM_MODEL="m")
    env["LLM_API_KEY"] = "llm-key"
    assert overview.summary_endpoint() == ("https://l/v1/chat/completions", "llm-key", "m")


def test_endpoint_unconfigured(env):
    assert overview.summary_endpoint() is None


@pytest.mark.parametrize("count", [1, 2, 4, 7])
def test_prompt_names_actual_host_count(count):
    prompt = overview.build_prompt(count)
    assert "Four" not in prompt
    assert str(count) in prompt.split("inside ONE")[0]


def test_busy_generation_returns_409_and_keeps_slot(server, monkeypatch):
    results = iter([False, True])
    monkeypatch.setattr(
        server.RequestHandlerClass.commentator,
        "maybe_refresh",
        lambda force=False: server.calls.append(force) or next(results),
    )
    assert request(server, "POST", "/api/commentary/refresh")[0] == 409
    assert request(server, "POST", "/api/commentary/refresh")[0] == 200
    assert request(server, "POST", "/api/commentary/refresh")[0] == 429


def test_failed_generation_retry_is_throttled(monkeypatch):
    clock = Clock()
    monkeypatch.setattr(overview, "monotonic", clock)
    started = []

    class Inline:
        def __init__(self, target, daemon=None):
            self.target = target

        def start(self):
            started.append(1)
            self.target()

    monkeypatch.setattr(overview.threading, "Thread", Inline)
    monkeypatch.setattr(overview, "summary_endpoint", lambda: ("https://u/chat", "k", "m"))
    monkeypatch.setattr(overview, "_digest", lambda count: "digest")
    model_calls = []

    def failing(request, timeout):
        model_calls.append(1)
        raise OSError("down")

    monkeypatch.setattr(overview, "open_model_request", failing)
    commentator = overview.Commentator(1)
    assert commentator.maybe_refresh() is True
    assert commentator.snapshot()["error"]
    clock.now += overview.COMMENTARY_INTERVAL - 1
    assert commentator.maybe_refresh() is False
    assert len(model_calls) == 1
    clock.now += 1
    assert commentator.maybe_refresh() is True
    assert len(model_calls) == 2


def test_main_starts_no_background_refresh_thread(monkeypatch):
    threads = []
    refreshes = []
    monkeypatch.setattr(overview.threading, "Thread", lambda *a, **k: threads.append(k))
    monkeypatch.setattr(overview, "summary_endpoint", lambda: None)
    monkeypatch.setattr(
        overview.Commentator, "maybe_refresh", lambda self, force=False: refreshes.append(force)
    )

    class FakeServer:
        def __init__(self, *args):
            pass

        def serve_forever(self):
            pass

        def server_close(self):
            pass

    monkeypatch.setattr(overview, "ThreadingHTTPServer", FakeServer)
    saved = (overview.Handler.hosts, overview.Handler.commentator)
    try:
        overview.main(["--port", "0", "--hosts", "2"])
    finally:
        overview.Handler.hosts, overview.Handler.commentator = saved
    assert threads == []
    assert refreshes == [False]
    assert not hasattr(overview, "_refresh_loop")
