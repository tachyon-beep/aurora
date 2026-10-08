"""Offline accounting boundaries through the real backend, bridge, and recorder."""

import contextlib
import json
import threading
import time
import urllib.error

import httpx
import pytest

from codex_backend import BackendError
from codex_bridge import Server
import proxy
import recorder_streams
import codex_transport
import codex_backend
from test_codex_backend import FUNCTION, REQUEST, worker
from test_codex_bridge import client


EXECUTION_HEADER = "X-Aurora-Codex-Execution"
HEALTHY_USAGE = {"input_tokens": 10, "output_tokens": 4, "cached_input_tokens": 3}
MISSING = object()


@contextlib.contextmanager
def serving(server):
    thread = threading.Thread(target=lambda: server.serve_forever(poll_interval=0.01))
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
        assert not thread.is_alive()


def usage_worker(tmp_path, usage=MISSING, before="", **settings):
    final = json.dumps({"content": "hello", "tool_calls": []})
    event = {"type": "turn.completed"}
    if usage is not MISSING:
        event["usage"] = usage
    output = (
        before
        + "\n"
        + f"print(json.dumps({{'type':'item.completed','item':{{'type':'agent_message','text':{final!r}}}}}))\n"
        + f"print(json.dumps({event!r}))\n"
        + "sys.exit(0)\n"
    )
    return worker(tmp_path, output, **settings)


@contextlib.contextmanager
def accounting_route(tmp_path, monkeypatch, backend):
    monkeypatch.setenv("LLM_BACKEND", "codex")
    monkeypatch.setenv("CODEX_BRIDGE_SOCKET", str(tmp_path / "bridge.sock"))
    monkeypatch.setenv("STREAM_TOKEN_HOURLY_MAX", "10000")
    monkeypatch.setenv("STREAM_TOKEN_GLOBAL_HOURLY_MAX", "100000")
    monkeypatch.setattr(proxy.ProxyHTTPRequestHandler, "log_transcript", lambda *a, **kw: None)
    monkeypatch.setattr(proxy.ProxyHTTPRequestHandler, "log_message", lambda *a, **kw: None)
    monkeypatch.setattr(proxy, "log_event", lambda *a, **kw: None)
    registry = recorder_streams.StreamRegistry(clock=lambda: 1000)
    registry.apply(
        {
            name: {"model": REQUEST["model"], "budget": 100, "token_budget": 1000}
            for name in ("aux", "later")
        },
        {},
    )
    recorders = []
    with contextlib.ExitStack() as stack:
        stack.callback(backend.close)
        upstream = Server(tmp_path / "bridge.sock", backend)
        stack.enter_context(serving(upstream))
        for name in ("aux", "later"):
            server = proxy.UnixHTTPServer(
                str(tmp_path / f"{name}.sock"), proxy.ProxyHTTPRequestHandler
            )
            server.stream_name = name
            server.registry = registry
            stack.enter_context(serving(server))
            recorders.append(stack.enter_context(client(server.server_address)))
        yield registry, recorders[0], recorders[1], upstream


def used(registry, name="aux"):
    return registry.state()["streams"][name]["tokens"]["used"]


def wait_settled(registry, name="aux", expected=None):
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        amount = used(registry, name)
        settled = amount == expected if expected is not None else amount > 0
        if settled:
            return amount
        time.sleep(0.01)
    pytest.fail(f"reservation for {name} did not settle as expected")


def post(http, stream=False, **parameters):
    return http.post("/api/v1/chat/completions", json={**REQUEST, "stream": stream, **parameters})


def assert_held_and_later_refused(registry, later, backend):
    assert wait_settled(registry) >= 1000
    assert backend._operator_hold.is_set()
    assert not backend._processes
    refused = post(later)
    assert refused.status_code == 503
    assert wait_settled(registry, "later", 0) == 0
    assert used(registry) >= 1000
    assert not backend._processes


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("failure", ["error", "timeout"])
def test_postspawn_early_errors_retain_declared_reservation(tmp_path, monkeypatch, stream, failure):
    before = "print('not-json'); sys.exit(0)" if failure == "error" else "time.sleep(60)"
    backend = worker(tmp_path, before, timeout=0.2)
    with accounting_route(tmp_path, monkeypatch, backend) as (registry, http, later, _):
        response = http.post(
            "/api/v1/chat/completions",
            json={**REQUEST, "stream": stream},
            headers={EXECUTION_HEADER: "not-started"},
        )
        assert response.status_code == (502 if failure == "error" else 504)
        assert EXECUTION_HEADER not in response.headers
        assert b"[DONE]" not in response.content
        assert_held_and_later_refused(registry, later, backend)


@pytest.mark.parametrize("failure", ["error", "timeout"])
def test_pulse_started_error_retains_reservation_without_done(tmp_path, monkeypatch, failure):
    before = (
        "time.sleep(1.2); print('not-json'); sys.exit(0)"
        if failure == "error"
        else "time.sleep(60)"
    )
    backend = worker(tmp_path, before, timeout=1.4)
    with accounting_route(tmp_path, monkeypatch, backend) as (registry, http, later, _):
        chunks = []
        with http.stream(
            "POST", "/api/v1/chat/completions", json={**REQUEST, "stream": True}
        ) as response:
            assert response.status_code == 200
            assert EXECUTION_HEADER not in response.headers
            with pytest.raises(httpx.RemoteProtocolError):
                for chunk in response.iter_bytes():
                    chunks.append(chunk)
        raw = b"".join(chunks)
        assert b": CLI pending" in raw
        assert b'"error"' in raw
        assert b"[DONE]" not in raw
        assert_held_and_later_refused(registry, later, backend)


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize(
    "usage",
    [
        MISSING,
        None,
        {},
        {"input_tokens": 10},
        {"output_tokens": 4},
        {"input_tokens": True, "output_tokens": 4},
        {"input_tokens": 10, "output_tokens": False},
        {"input_tokens": 10.0, "output_tokens": 4},
        {"input_tokens": 10, "output_tokens": "4"},
        {"input_tokens": -1, "output_tokens": 4},
        {"input_tokens": 10, "output_tokens": -1},
        {"input_tokens": 10, "output_tokens": 4, "cached_input_tokens": True},
        {"input_tokens": 10, "output_tokens": 4, "cached_input_tokens": 3.0},
        {"input_tokens": 10, "output_tokens": 4, "cached_input_tokens": -1},
        {"input_tokens": 10, "output_tokens": 4, "cached_input_tokens": 11},
    ],
    ids=[
        "missing",
        "null",
        "empty",
        "missing-output",
        "missing-input",
        "bool-input",
        "bool-output",
        "float-input",
        "string-output",
        "negative-input",
        "negative-output",
        "bool-cache",
        "float-cache",
        "negative-cache",
        "excess-cache",
    ],
)
def test_unusable_usage_retains_reservation_and_holds_backend(tmp_path, monkeypatch, stream, usage):
    backend = usage_worker(tmp_path, usage)
    with accounting_route(tmp_path, monkeypatch, backend) as (registry, http, later, _):
        response = post(http, stream)
        assert response.status_code == 502
        assert EXECUTION_HEADER not in response.headers
        assert b"[DONE]" not in response.content
        assert_held_and_later_refused(registry, later, backend)


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize(
    "usage,total",
    [
        (HEALTHY_USAGE, 14),
        ({"input_tokens": 10, "output_tokens": 4}, 14),
        ({"input_tokens": 10, "output_tokens": 4, "cached_input_tokens": 10}, 14),
        ({"input_tokens": 0, "output_tokens": 0, "cached_input_tokens": 0}, 0),
    ],
    ids=["healthy", "optional-cache-absent", "full-cache", "exact-zero"],
)
def test_valid_usage_settles_declared_reservation(tmp_path, monkeypatch, stream, usage, total):
    backend = usage_worker(tmp_path, usage)
    with accounting_route(tmp_path, monkeypatch, backend) as (registry, http, later, _):
        response = post(http, stream)
        assert response.status_code == 200
        completion = proxy.reconstruct_completion([response.content]) if stream else response.json()
        assert completion["usage"]["total_tokens"] == total
        if stream:
            assert response.content.endswith(b"data: [DONE]\n\n")
        assert wait_settled(registry, expected=total) == total
        assert not backend._operator_hold.is_set()
        assert post(later).status_code == 200
        assert wait_settled(registry, "later", total) == total
        assert not backend._processes


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("refusal", ["invalid-request", "capacity", "popen"])
def test_proven_predispatch_refusal_refunds_and_carries_private_marker(
    tmp_path, monkeypatch, stream, refusal
):
    backend = worker(tmp_path, waiting=0)
    parameters = {"max_tokens": 20} if refusal == "invalid-request" else {}
    status = {"invalid-request": 400, "capacity": 429, "popen": 503}[refusal]
    capacity_held = refusal == "capacity"
    original_popen = codex_backend.subprocess.Popen
    if refusal == "capacity":
        assert backend._admitted.acquire(blocking=False)
    if refusal == "popen":

        def cannot_spawn(*args, **kwargs):
            raise OSError("offline fake spawn refusal")

        monkeypatch.setattr("codex_backend.subprocess.Popen", cannot_spawn)
    try:
        with accounting_route(tmp_path, monkeypatch, backend) as (registry, http, _, upstream):
            # The marker is consumed on the private hop and is never agent-visible.
            with client(upstream.server_address) as direct:
                response = post(direct, stream, **parameters)
                assert response.status_code == status
                assert response.headers[EXECUTION_HEADER] == "not-started"
            response = post(http, stream, **parameters)
            assert response.status_code == status
            assert EXECUTION_HEADER not in response.headers
            assert wait_settled(registry, expected=0) == 0
            assert not backend._operator_hold.is_set()
            assert not backend._processes
            if capacity_held:
                backend._admitted.release()
                capacity_held = False
            if refusal == "popen":
                monkeypatch.setattr(codex_backend.subprocess, "Popen", original_popen)
            assert post(http, stream).status_code == 200
            assert wait_settled(registry, expected=14) == 14
            assert not backend._operator_hold.is_set()
    finally:
        if capacity_held:
            backend._admitted.release()


def test_backend_error_does_not_claim_predispatch_by_default():
    assert not BackendError(502, "unproven").execution_not_started


def test_unused_backend_close_remains_predispatch_cancellation(tmp_path):
    backend = worker(tmp_path)
    backend.close()
    with pytest.raises(BackendError) as error:
        backend.complete(REQUEST)
    assert error.value.status == 499
    assert error.value.execution_not_started
    assert not backend._operator_hold.is_set()
    assert not backend._processes


def test_default_postdispatch_backend_error_cannot_refund(tmp_path, monkeypatch):
    backend = worker(tmp_path)

    def fail_after_dispatch(*args, **kwargs):
        raise BackendError(502, "unproven dispatch outcome")

    monkeypatch.setattr(backend, "_run", fail_after_dispatch)
    with accounting_route(tmp_path, monkeypatch, backend) as (registry, http, _, _):
        response = post(http)
        assert response.status_code == 502
        assert EXECUTION_HEADER not in response.headers
        assert wait_settled(registry) >= 1000


@pytest.mark.parametrize("stream", [False, True])
def test_missing_private_marker_retains_even_predispatch_error(tmp_path, monkeypatch, stream):
    backend = worker(tmp_path)
    original = codex_transport.forward

    @contextlib.contextmanager
    def without_execution_marker(*args, **kwargs):
        try:
            with original(*args, **kwargs) as response:
                yield response
        except urllib.error.HTTPError as error:
            del error.headers[EXECUTION_HEADER]
            raise

    monkeypatch.setattr(codex_transport, "forward", without_execution_marker)
    with accounting_route(tmp_path, monkeypatch, backend) as (registry, http, _, _):
        response = post(http, stream, max_tokens=20)
        assert response.status_code == 400
        assert wait_settled(registry) > 0
        assert not backend._operator_hold.is_set()
        assert not backend._processes


def test_predispatch_invalid_request_does_not_hold_healthy_backend(tmp_path, monkeypatch):
    backend = worker(tmp_path)
    with accounting_route(tmp_path, monkeypatch, backend) as (registry, http, _, _):
        assert post(http, max_tokens=20).status_code == 400
        assert wait_settled(registry, expected=0) == 0
        assert not backend._operator_hold.is_set()
        assert post(http).status_code == 200
        assert wait_settled(registry, expected=14) == 14


@pytest.mark.parametrize("stream", [False, True])
def test_duplicate_completion_usage_is_uncertain_and_keeps_reservation(
    tmp_path, monkeypatch, stream
):
    duplicate = f"print(json.dumps({{'type':'turn.completed','usage':{HEALTHY_USAGE!r}}}))"
    backend = usage_worker(tmp_path, HEALTHY_USAGE, before=duplicate)
    with accounting_route(tmp_path, monkeypatch, backend) as (registry, http, later, _):
        assert post(http, stream).status_code == 502
        assert_held_and_later_refused(registry, later, backend)


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize(
    "before",
    [
        "print(json.dumps({'type':'item.started','item':{'type':'command_execution'}})); sys.exit(0)",
        "print(json.dumps({'type':'item.completed','item':{'type':'mcp_tool_call'}})); sys.exit(0)",
        "print('x'*5000); sys.stdout.flush(); sys.exit(0)",
        "sys.stderr.write('offline-detail'*5000); sys.stderr.flush(); sys.exit(0)",
    ],
    ids=["native-command", "native-mcp", "stdout-flood", "stderr-flood"],
)
def test_native_events_and_output_floods_retain_accounting_and_hold(
    tmp_path, monkeypatch, stream, before
):
    backend = worker(tmp_path, before, output_bytes=4096, line_bytes=1024)
    with accounting_route(tmp_path, monkeypatch, backend) as (registry, http, later, _):
        response = post(http, stream)
        assert response.status_code == 502
        assert b"offline-detail" not in response.content
        assert b"[DONE]" not in response.content
        assert EXECUTION_HEADER not in response.headers
        assert_held_and_later_refused(registry, later, backend)


@pytest.mark.parametrize("stream", [False, True])
def test_invalid_final_after_valid_usage_keeps_reservation(tmp_path, monkeypatch, stream):
    backend = worker(tmp_path, final={"content": [], "tool_calls": []})
    with accounting_route(tmp_path, monkeypatch, backend) as (registry, http, later, _):
        assert post(http, stream).status_code == 502
        assert_held_and_later_refused(registry, later, backend)


@pytest.mark.parametrize("stream", [False, True])
def test_unproven_process_cleanup_retains_original_reservation_and_refuses_later_dispatch(
    tmp_path, monkeypatch, stream
):
    backend = worker(tmp_path)
    terminate = backend._terminate

    def cleanup_unconfirmed(process):
        # Reap the real fake worker, then simulate uncertainty in custody bookkeeping.
        assert terminate(process)
        return False

    monkeypatch.setattr(backend, "_terminate", cleanup_unconfirmed)
    with accounting_route(tmp_path, monkeypatch, backend) as (registry, http, later, _):
        response = post(http, stream)
        assert response.status_code == 503
        assert EXECUTION_HEADER not in response.headers
        assert b"[DONE]" not in response.content
        assert wait_settled(registry) >= 1000
        assert backend._operator_hold.is_set()
        assert backend._stopping.is_set()
        custody = tuple(backend._processes)
        assert len(custody) == 1
        assert all(process.poll() is not None for process in custody)
        refused = post(later)
        assert refused.status_code == 503
        assert wait_settled(registry, "later", 0) == 0
        assert tuple(backend._processes) == custody
        assert used(registry) >= 1000


@pytest.mark.parametrize("stream", [False, True])
def test_unexpected_postdispatch_exception_retains_reservation_and_holds(
    tmp_path, monkeypatch, stream
):
    backend = worker(tmp_path)

    def unexpected_failure(*args, **kwargs):
        raise RuntimeError("offline unexpected failure")

    monkeypatch.setattr(backend, "_collect", unexpected_failure)
    with accounting_route(tmp_path, monkeypatch, backend) as (registry, http, later, _):
        response = post(http, stream)
        assert response.status_code == 500
        assert b"offline unexpected failure" not in response.content
        assert EXECUTION_HEADER not in response.headers
        assert_held_and_later_refused(registry, later, backend)


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize(
    "parameters",
    [
        {"tools": [FUNCTION], "tool_choice": {"type": "function", "function": {"name": []}}},
        {"tools": [FUNCTION], "tool_choice": {"type": "function", "function": {"name": {}}}},
        {"messages": [{"role": [], "content": "hello"}]},
        {"messages": [{"role": {}, "content": "hello"}]},
    ],
    ids=["list-tool-name", "object-tool-name", "list-role", "object-role"],
)
def test_unhashable_request_fields_refund_without_false_operator_hold(
    tmp_path, monkeypatch, stream, parameters
):
    backend = worker(tmp_path)
    with accounting_route(tmp_path, monkeypatch, backend) as (registry, http, _, _):
        response = post(http, stream, **parameters)
        assert response.status_code == 400
        assert wait_settled(registry, expected=0) == 0
        assert not backend._operator_hold.is_set()
        assert not backend._processes
        assert post(http, stream).status_code == 200
        assert wait_settled(registry, expected=14) == 14
        assert not backend._operator_hold.is_set()
