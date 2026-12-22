import contextlib
import errno
import gzip
import http.client
import hashlib
from collections import deque
import importlib
import io
import json
import os
import re
import socket
import threading
import time
import urllib.error

import httpx
import pytest

import diode_calls
import proxy
import recorder_diode
import recorder_streams


@pytest.fixture(autouse=True)
def _reset_resource_window(monkeypatch):
    monkeypatch.setattr(proxy, "_request_times", deque())
    monkeypatch.setattr(proxy, "_failed_record", {"hour": None, "bytes": 0})


@pytest.mark.parametrize("shape", ["raw", "array", "dictionary"])
def test_large_local_refusals_have_bounded_audit_with_digest(
    stream_factory, transcripts, upstream, registry, shape
):
    path = stream_factory(budget=0)
    if shape == "raw":
        body = b"\xff" * 131_072
    elif shape == "array":
        body = json.dumps(["x" * 131_072]).encode()
    else:
        body = json.dumps({"messages": [], "content": "x" * 131_072}).encode()
    transport = httpx.HTTPTransport(uds=path)
    with httpx.Client(transport=transport, base_url="http://localhost") as client:
        response = client.post("/api/v1/chat/completions", content=body)
    assert response.status_code in (400, 429)
    assert not upstream["seen"]
    (entry,) = _entries(transcripts)
    audit = entry["request"]
    assert audit["request_body_omitted"] is True
    assert audit["request_bytes"] == len(body)
    assert audit["request_sha256"] == hashlib.sha256(body).hexdigest()
    assert len(json.dumps(entry)) < 32_768
    assert registry._histories.get("aux", []) == []


TOOL = {"type": "function", "function": {"name": "look", "parameters": {"type": "object"}}}


def test_a_large_refused_core_request_is_recorded_by_size_and_counts(
    core_server, upstream, transcripts
):
    messages = [{"role": "user", "content": "x" * 131_072}, {"role": "user", "content": "y"}]
    request = {"model": "m" * 5000, "messages": messages, "tools": [TOOL], "plugins": []}
    response = _post(core_server, request)
    assert response.status_code == 400 and not upstream["seen"]
    (entry,) = _entries(transcripts)
    assert entry["request"]["request_messages"] == 2 and entry["request"]["request_tools"] == 1
    assert len(entry["request"]["model"]) == proxy.MODEL_NAME_MAX
    assert (transcripts / "transcript.jsonl").stat().st_size < 16_384
    assert (transcripts / "events.jsonl").stat().st_size < 2048


@pytest.mark.parametrize("by", ["recorder", "provider"])
def test_repeated_failures_cannot_fill_the_transcript_disk(
    core_server, upstream, transcripts, monkeypatch, by
):
    monkeypatch.setattr(proxy, "FAILED_RECORD_HOURLY_BYTES", 100_000)

    def refuse():
        raise urllib.error.HTTPError("http://upstream", 400, "bad", {}, io.BytesIO(b"{}"))

    upstream["response"] = refuse
    request = {"model": "m", "messages": [{"role": "user", "content": "x" * 30_000}]}
    if by == "recorder":
        request["plugins"] = []
    for _ in range(6):
        assert _post(core_server, request).status_code == 400
    kept = ["request_body_omitted" not in e["request"] for e in _entries(transcripts)]
    assert kept == [True] * 3 + [False] * 3
    monkeypatch.setitem(proxy._failed_record, "hour", 0)
    _post(core_server, request)
    assert _entries(transcripts)[-1]["request"] == request


def test_a_repeated_key_cannot_send_what_was_not_checked(core_server, upstream, transcripts):
    remote = '[{"role":"user","content":[{"type":"image_url","image_url":{"url":"https://a.example/x"}}]}]'
    body = '{"model":"m","messages":%s,"messages":[{"role":"user","content":"hi"}]}' % remote
    transport = httpx.HTTPTransport(uds=core_server)
    with httpx.Client(transport=transport, base_url="http://localhost") as client:
        assert client.post("/api/v1/chat/completions", content=body).status_code == 200
    assert b"a.example" not in upstream["seen"]["data"]
    assert json.loads(upstream["seen"]["data"]) == _entries(transcripts)[0]["request"]


@pytest.mark.parametrize("n, status", [(100, 400), (0, 400), ("2", 400), (1, 200), (None, 200)])
def test_only_one_choice_can_be_requested(stream_factory, upstream, n, status):
    path = stream_factory(max_tokens=10, token_budget=5000)
    response = _post(path, {"model": "m", "messages": [], "n": n})
    assert response.status_code == status and bool(upstream["seen"]) == (status == 200)


@pytest.mark.parametrize("socket_name", ["core", "stream"])
def test_a_request_too_deep_to_record_is_not_forwarded(
    core_server, stream_factory, upstream, transcripts, socket_name
):
    path = core_server if socket_name == "core" else stream_factory(max_tokens=5)
    record = transcripts / "transcript.jsonl"
    record.touch()
    transport = httpx.HTTPTransport(uds=path)
    outcomes = set()
    for depth in range(9_980, 10_001):
        upstream["seen"].clear()
        before = record.read_bytes().count(b"\n")
        body = '{"model":"m","messages":[],"stop":' + "[" * depth + "]" * depth + "}"
        with httpx.Client(transport=transport, base_url="http://localhost") as client:
            with contextlib.suppress(httpx.TransportError):
                client.post("/api/v1/chat/completions", content=body)
        outcomes.add((bool(upstream["seen"]), record.read_bytes().count(b"\n") - before))
    assert (True, 0) not in outcomes and {forwarded for forwarded, _ in outcomes} == {True, False}


def test_large_accepted_core_request_keeps_original_canonical_record(
    core_server, upstream, transcripts
):
    request = {"model": "m", "messages": [{"role": "user", "content": "x" * 131_072}]}
    assert _post(core_server, request).status_code == 200
    assert _entries(transcripts)[0]["request"] == request
    assert json.loads(upstream["seen"]["data"]) == request


def test_the_core_socket_carries_a_diode_answer(core_server, upstream, transcripts, monkeypatch):
    call = {"id": "c", "type": "function"}
    call["function"] = {"name": "diode_fetch", "arguments": '{"url": "https://example.org"}'}
    choice = {"finish_reason": "tool_calls", "message": {"content": "", "tool_calls": [call]}}
    body = json.dumps({"choices": [choice]}).encode()
    upstream["response"] = lambda: _BufferedResponse(body)
    asked = []
    monkeypatch.setattr(
        diode_calls, "ask", lambda *a: asked.append(a[:2]) or {"handled": True, "text": "Noon."}
    )
    request = {
        "model": "m",
        "messages": [],
        "tools": [{"type": "function", "function": {"name": "diode_fetch"}}],
    }
    assert "aurora_results" not in _post(core_server, request).text and not asked
    service = recorder_diode.SERVICES["diode_"]._replace(socket="/private/call.sock")
    monkeypatch.setitem(recorder_diode.SERVICES, "diode_", service)
    message = _post(core_server, request).json()["choices"][0]["message"]
    assert message["aurora_results"] == {"c": {"text": "Noon."}}
    assert asked == [("diode_fetch", {"url": "https://example.org"})]
    assert _entries(transcripts)[1]["response"]["choices"][0]["message"] == message
    assert json.loads(upstream["seen"]["data"]) == request
    assert [e["name"] for e in _events(transcripts) if e["event"] == "diode_call"] == [
        "diode_fetch"
    ]


def test_recorder_work_window_bounds_unmetered_core_without_model_charges(
    core_server, transcripts, monkeypatch
):
    monkeypatch.setattr(proxy, "REQUESTS_PER_MINUTE", 1)
    assert _post(core_server, {"messages": []}).status_code == 200
    response = _post(core_server, {"messages": []})
    assert response.status_code == 429
    assert "request-work limit" in response.json()["error"]["message"]
    assert response.headers["Connection"] == "close"
    assert len(_entries(transcripts)) == 1


def _proxy():
    import proxy

    return importlib.reload(proxy)


def test_forwarded_headers_are_fixed_and_carry_only_the_injected_key():
    keyed = proxy.build_forward_headers("sk-real")
    assert keyed.pop("Authorization") == "Bearer sk-real"
    assert keyed == proxy.build_forward_headers("")
    assert keyed.keys() == {"Content-Type", "Accept", "User-Agent"}


def test_transcript_dir_env_overrides(tmp_path, monkeypatch):
    monkeypatch.setenv("TRANSCRIPT_DIR", str(tmp_path))
    import proxy

    proxy = importlib.reload(proxy)
    assert os.path.dirname(proxy.TRANSCRIPT_FILE) == str(tmp_path)


def test_archive_name_is_timestamped_gz():
    proxy = _proxy()
    name = proxy.archive_name("/t/agent_life_transcript.jsonl", stamp="20260813_101500")
    assert name == "/t/agent_life_transcript-20260813_101500.jsonl.gz"


def test_archive_name_default_stamp_is_compact_utc():
    proxy = _proxy()
    name = proxy.archive_name("/t/agent_life_transcript.jsonl")
    stamp = name[len("/t/agent_life_transcript-") : -len(".jsonl.gz")]
    assert re.fullmatch(r"\d{8}_\d{6}", stamp)


def test_rotate_if_needed_below_threshold_is_noop(tmp_path):
    proxy = _proxy()
    live = tmp_path / "agent_life_transcript.jsonl"
    live.write_text('{"a": 1}\n' * 10, encoding="utf-8")
    result = proxy.rotate_if_needed(str(live), max_bytes=10_000)
    assert result is None
    assert live.read_text(encoding="utf-8") == '{"a": 1}\n' * 10
    assert list(tmp_path.glob("*.gz")) == []


def test_rotate_if_needed_archives_and_truncates(tmp_path):
    import gzip

    proxy = _proxy()
    live = tmp_path / "agent_life_transcript.jsonl"
    original = '{"a": 1}\n' * 1000
    live.write_text(original, encoding="utf-8")
    result = proxy.rotate_if_needed(str(live), max_bytes=100)
    assert result is not None and result.endswith(".jsonl.gz")
    with gzip.open(result, "rt", encoding="utf-8") as f:
        assert f.read() == original
    assert live.read_text(encoding="utf-8") == ""
    with open(live, "a", encoding="utf-8") as f:
        f.write('{"b": 2}\n')
    assert live.read_text(encoding="utf-8") == '{"b": 2}\n'
    assert not list(tmp_path.glob("*.tmp"))


def test_rotate_if_needed_missing_file_is_noop(tmp_path):
    proxy = _proxy()
    result = proxy.rotate_if_needed(str(tmp_path / "absent.jsonl"), max_bytes=1)
    assert result is None


def test_rotate_if_needed_failure_leaves_live_file_intact(tmp_path, monkeypatch):
    proxy = _proxy()
    live = tmp_path / "agent_life_transcript.jsonl"
    original = '{"a": 1}\n' * 100
    live.write_text(original, encoding="utf-8")

    def broken_rename(src, dst):
        raise OSError("disk full")

    monkeypatch.setattr(proxy.os, "rename", broken_rename)
    result = proxy.rotate_if_needed(str(live), max_bytes=100)
    assert result is None
    assert live.read_text(encoding="utf-8") == original
    assert not list(tmp_path.glob("*.tmp"))


def test_rotate_if_needed_non_oserror_is_contained(tmp_path, monkeypatch):
    proxy = _proxy()
    live = tmp_path / "agent_life_transcript.jsonl"
    original = '{"a": 1}\n' * 100
    live.write_text(original, encoding="utf-8")

    def broken_copyfileobj(src, dst, bufsize):
        raise RuntimeError("zlib boom")

    monkeypatch.setattr(proxy.shutil, "copyfileobj", broken_copyfileobj)
    result = proxy.rotate_if_needed(str(live), max_bytes=100)
    assert result is None
    assert live.read_text(encoding="utf-8") == original
    assert not list(tmp_path.glob("*.tmp"))


def test_rotate_if_needed_never_overwrites_an_existing_archive(tmp_path, monkeypatch):
    proxy = _proxy()
    live = tmp_path / "agent_life_transcript.jsonl"
    live.write_text('{"a": 1}\n' * 100, encoding="utf-8")
    monkeypatch.setattr(
        proxy, "archive_name", lambda path, stamp=None: str(tmp_path / "fixed.jsonl.gz")
    )
    first = proxy.rotate_if_needed(str(live), max_bytes=10)
    assert first == str(tmp_path / "fixed.jsonl.gz")
    live.write_text('{"b": 2}\n' * 100, encoding="utf-8")
    second = proxy.rotate_if_needed(str(live), max_bytes=10)
    assert second is None
    assert live.read_text(encoding="utf-8") == '{"b": 2}\n' * 100
    import gzip

    with gzip.open(str(tmp_path / "fixed.jsonl.gz"), "rt", encoding="utf-8") as f:
        assert f.read() == '{"a": 1}\n' * 100


@pytest.fixture
def stream_env(monkeypatch):
    for var in (
        "HOST_LLM_BASE_URL",
        "HOST_LLM_API_KEY",
        "HOST_STREAM_BASE_URL",
        "HOST_STREAM_API_KEY",
        "STREAM_BASE_URL",
        "STREAM_API_KEY",
        "STREAM_MODEL_ALLOW_TEXT",
        "STREAM_MODEL_ALLOW_VISION",
        "STREAM_UPSTREAM_URL",
        "STREAM_HOURLY_MAX",
        "STREAM_TOKEN_HOURLY_MAX",
        "LLM_BASE_URL",
        "LLM_API_KEY",
    ):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-stream-test")
    return monkeypatch


@pytest.fixture
def transcripts(tmp_path, monkeypatch):
    monkeypatch.setattr(proxy, "_pending_transcripts", proxy.deque())
    monkeypatch.setattr(proxy, "TRANSCRIPT_DIR", str(tmp_path))
    monkeypatch.setattr(proxy, "TRANSCRIPT_FILE", str(tmp_path / "transcript.jsonl"))
    monkeypatch.setattr(proxy, "PLAIN_TRANSCRIPT_FILE", str(tmp_path / "transcript.txt"))
    monkeypatch.setattr(proxy, "EVENTS_FILE", str(tmp_path / "events.jsonl"))
    monkeypatch.setattr(proxy, "_active_bindings", set())
    return tmp_path


class _BufferedResponse:
    status = 200

    def __init__(self, body):
        self._body = body

    def read(self, size=-1):
        body, self._body = self._body, b""
        return body

    def getheaders(self):
        return [("Content-Type", "application/json")]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class _StreamingResponse:
    status = 200

    def __init__(self, pieces, gate=None, gate_after=1, fail_after=None):
        self._pieces = list(pieces)
        self._served = 0
        self._gate = gate
        self._gate_after = gate_after
        self._fail_after = fail_after

    def read1(self, size=-1):
        if self._gate is not None and self._served == self._gate_after:
            self._gate.wait(10)
        if self._fail_after is not None and self._served == self._fail_after:
            raise OSError("upstream went away")
        if self._served >= len(self._pieces):
            return b""
        piece = self._pieces[self._served]
        self._served += 1
        return piece

    def getheaders(self):
        return [("Content-Type", "text/event-stream")]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


@pytest.fixture
def upstream(monkeypatch):
    """Serve one prepared upstream response; tests swap in their own."""
    holder = {
        "response": lambda: _BufferedResponse(
            json.dumps({"choices": [{"message": {"content": "hi"}}]}).encode("utf-8")
        ),
        "seen": {},
    }

    def fake_urlopen(request, timeout=None):
        holder["seen"]["data"] = request.data
        holder["seen"]["url"] = request.full_url
        return holder["response"]()

    monkeypatch.setattr("proxy.forward_open", fake_urlopen)
    return holder


@pytest.fixture
def core_server(tmp_path, transcripts, stream_env, upstream, registry):
    # Attached exactly as main() attaches them, so the `stream != "core"` guards
    # on admission and charging are live under test. Without a registry here
    # they are dead code and removing them fails nothing.
    path = str(tmp_path / "core.sock")
    instance = proxy.UnixHTTPServer(path, proxy.ProxyHTTPRequestHandler)
    instance.stream_name = "core"
    instance.registry = registry
    thread = threading.Thread(target=instance.serve_forever, daemon=True)
    thread.start()
    yield path
    instance.shutdown()
    instance.server_close()


@pytest.fixture
def registry():
    return recorder_streams.StreamRegistry()


@pytest.fixture
def stream_factory(tmp_path, transcripts, stream_env, upstream, registry):
    servers = []

    def make(**declaration):
        settings = {"budget": 100}
        settings.update(declaration)
        registry.apply({"aux": settings}, {})
        path = str(tmp_path / "aux.sock")
        instance = proxy.UnixHTTPServer(path, proxy.ProxyHTTPRequestHandler)
        instance.stream_name = "aux"
        instance.registry = registry
        servers.append(instance)
        threading.Thread(target=instance.serve_forever, daemon=True).start()
        return path

    yield make
    for instance in servers:
        instance.shutdown()
        instance.server_close()


def _event(payload):
    return "data: " + json.dumps(payload) + "\n\n"


def _post(path, payload):
    transport = httpx.HTTPTransport(uds=path)
    with httpx.Client(transport=transport, base_url="http://localhost") as client:
        return client.post("/api/v1/chat/completions", json=payload, timeout=10)


def _connect(path):
    client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    client.settimeout(10)
    client.connect(path)
    return client


def _raw_request(payload, route="/api/v1/chat/completions", extra=()):
    body = json.dumps(payload).encode("utf-8")
    lines = [
        f"POST {route} HTTP/1.1",
        "Host: localhost",
        "Content-Type: application/json",
        f"Content-Length: {len(body)}",
    ]
    lines.extend(extra)
    return ("\r\n".join(lines) + "\r\n\r\n").encode("ascii") + body


def _read_head(fp):
    status = fp.readline().decode("latin-1").rstrip("\r\n")
    headers = {}
    while True:
        line = fp.readline().decode("latin-1").rstrip("\r\n")
        if not line:
            break
        key, _, value = line.partition(":")
        headers[key.strip().lower()] = value.strip()
    return status, headers


def _read_chunk(fp):
    size = int(fp.readline().decode("latin-1").strip(), 16)
    if size == 0:
        fp.readline()
        return b""
    piece = fp.read(size)
    fp.readline()
    return piece


def _read_message(fp):
    status, headers = _read_head(fp)
    if headers.get("transfer-encoding") == "chunked":
        body = b""
        while True:
            piece = _read_chunk(fp)
            if not piece:
                break
            body += piece
    else:
        body = fp.read(int(headers.get("content-length", 0)))
    return status, headers, body


def _wait_until(predicate, timeout=5.0):
    deadline = time.monotonic() + timeout
    value = predicate()
    while not value and time.monotonic() < deadline:
        time.sleep(0.01)
        value = predicate()
    return value


def _lines(path):
    if not path.exists():
        return []
    text = path.read_text(encoding="utf-8").strip()
    return [json.loads(line) for line in text.splitlines() if line]


def _entries(transcripts):
    return _lines(transcripts / "transcript.jsonl")


def _events(transcripts):
    return _lines(transcripts / "events.jsonl")


def _used_tokens(registry):
    return registry.state(streams_enabled=True)["streams"]["aux"]["tokens"]["used"]


def test_anthropic_recorder_adapter_preserves_the_socket_and_transcript_contract(
    core_server, monkeypatch, transcripts
):
    monkeypatch.setenv("LLM_BASE_URL", "https://api.anthropic.com/v1/")
    monkeypatch.setenv("LLM_API_KEY", "fixture-main-key")
    requests = []

    def provider(request, timeout):
        requests.append(request)
        return _BufferedResponse(
            json.dumps(
                {
                    "id": "msg_1",
                    "model": "claude-fable-5-2",
                    "type": "message",
                    "role": "assistant",
                    "content": [
                        {"type": "thinking", "thinking": "", "signature": "provider-private"},
                        {"type": "text", "text": "Looking."},
                        {"type": "tool_use", "id": "toolu_1", "name": "look", "input": {}},
                    ],
                    "stop_reason": "tool_use",
                    "usage": {
                        "input_tokens": 21,
                        "cache_creation_input_tokens": 30,
                        "cache_read_input_tokens": 4100,
                        "output_tokens": 11,
                    },
                }
            ).encode()
        )

    monkeypatch.setattr(proxy, "forward_open", provider)
    payload = {
        "model": "claude-fable-5-2",
        "messages": [{"role": "system", "content": "Rules"}, {"role": "user", "content": "Hi"}],
        "tools": [
            {"type": "function", "function": {"name": "look", "parameters": {"type": "object"}}}
        ],
        "tool_choice": "auto",
    }
    transport = httpx.HTTPTransport(uds=core_server)
    with httpx.Client(transport=transport, base_url="http://localhost") as client:
        response = client.post(
            "/api/v1/chat/completions",
            json=payload,
            headers={
                "x-api-key": "ignored",
                "authorization": "Bearer dummy",
                "anthropic-version": "invalid",
                "anthropic-beta": "ignored",
            },
        )
    assert response.status_code == 200
    assert requests[0].full_url == "https://api.anthropic.com/v1/messages"
    headers = {k.lower(): v for k, v in requests[0].header_items()}
    assert headers["x-api-key"] == "fixture-main-key"
    assert headers["anthropic-version"] == "2026-10-21"
    assert not {"authorization", "anthropic-beta"} & headers.keys()
    native = json.loads(requests[0].data)
    assert native["cache_control"] == {"type": "ephemeral"}
    assert native["system"] == "Rules"
    assert native["tools"] == [{"name": "look", "input_schema": {"type": "object"}}]
    assert native["tool_choice"] == {"type": "auto"}
    choice = response.json()["choices"][0]
    assert choice["finish_reason"] == "tool_calls"
    assert choice["message"]["tool_calls"][0]["function"] == {"name": "look", "arguments": "{}"}
    assert response.json()["usage"]["prompt_tokens_details"] == {
        "cached_tokens": 4100,
        "cache_write_tokens": 30,
    }
    assert response.json()["usage"]["prompt_tokens"] == 4151
    assert _events(transcripts)[-1]["usage"]["total_tokens"] == 4162
    assert _events(transcripts)[-1]["usage"]["cached_tokens"] == 4100
    assert _entries(transcripts)[0]["request"] == payload
    payload["messages"].extend(
        [choice["message"], {"role": "tool", "tool_call_id": "toolu_1", "content": "here"}]
    )
    assert _post(core_server, payload).status_code == 200
    sent = json.loads(requests[1].data)
    assert sent["messages"][1]["content"][0]["signature"] == "provider-private"
    assert sent["messages"][2]["content"] == [
        {"type": "tool_result", "tool_use_id": "toolu_1", "content": "here"}
    ]
    for private in ("fixture-main-key", "provider-private"):
        assert private not in json.dumps(_entries(transcripts))
        assert private not in response.text


def test_anthropic_missing_key_is_local_and_provider_errors_stay_private(
    core_server, monkeypatch, transcripts, upstream, capsys
):
    monkeypatch.setenv("LLM_BASE_URL", "https://api.anthropic.com/v1")
    payload = {"model": "claude-opus-5-5", "messages": [{"role": "user", "content": "hi"}]}
    assert _post(core_server, payload).status_code == 401
    assert not upstream["seen"]
    monkeypatch.setenv("LLM_API_KEY", "fixture-provider-secret")

    def refused(request, timeout):
        body = b'{"error":{"message":"invalid fixture-provider-secret, private details"}}'
        raise urllib.error.HTTPError(
            request.full_url, 401, "Denied", {"Retry-After": "10"}, io.BytesIO(body)
        )

    monkeypatch.setattr(proxy, "forward_open", refused)
    reply = _post(core_server, payload)
    assert reply.status_code == 401
    assert reply.headers["Retry-After"] == "10"
    captured = capsys.readouterr()
    for output in (reply.text, json.dumps(_entries(transcripts)), captured.out, captured.err):
        assert "fixture-provider-secret" not in output and "private details" not in output


def test_anthropic_agent_loop_round_trips_one_tool_through_the_real_socket_client(
    core_server, monkeypatch, transcripts
):
    import agent
    import chassis

    monkeypatch.setenv("LLM_BASE_URL", "https://api.anthropic.com/v1")
    monkeypatch.setenv("LLM_MODEL", "claude-opus-5-5")
    monkeypatch.setenv("LLM_API_KEY", "fixture-provider-key")
    monkeypatch.setenv("LLM_SOCKET_PATH", core_server)
    monkeypatch.setenv("REASONING_EFFORT", "")
    calls = []
    name = next(iter(agent.tools.tools))
    monkeypatch.setitem(agent.tools.tools, name, lambda **kwargs: "synthetic result")

    def provider(request, timeout):
        calls.append(json.loads(request.data))
        content = [
            {"type": "thinking", "thinking": "", "signature": "private signature"},
            {"type": "tool_use", "name": name, "id": "toolu_one", "input": {}},
        ]
        return _BufferedResponse(
            json.dumps(
                {
                    "id": f"msg_{len(calls)}",
                    "model": "claude-opus-5-5",
                    "content": content if len(calls) == 1 else [{"type": "text", "text": "end"}],
                    "stop_reason": "tool_use" if len(calls) == 1 else "end_turn",
                    "usage": {"input_tokens": 2012, "output_tokens": 31},
                }
            ).encode()
        )

    monkeypatch.setattr(proxy, "forward_open", provider)
    messages = agent.build_initial_conversation()
    client, model = chassis.build_client()
    with client:
        result = chassis.run_agent_loop(client, model, messages, agent.tools, max_turns=2)
    assert result == chassis.EXIT_REPLY and len(calls) == 2
    assert calls[0]["messages"] == calls[1]["messages"][:1]
    assert calls[0]["tools"] == calls[1]["tools"]
    assert calls[1]["messages"][1]["content"][0]["signature"] == "private signature"
    assert calls[1]["messages"][2]["content"][0]["content"] == "synthetic result"
    assert messages[-1] == {"role": "assistant", "content": "end"}
    assert "private signature" not in json.dumps([messages, _entries(transcripts)])


def test_anthropic_stream_composes_settings_translates_usage_and_releases_reservations(
    stream_factory, upstream, monkeypatch, registry, transcripts
):
    monkeypatch.setenv("STREAM_BASE_URL", "https://api.anthropic.com/v1")
    monkeypatch.setenv("STREAM_API_KEY", "fixture-aux-key")
    monkeypatch.setenv("STREAM_REASONING_ALLOWANCE", "0")
    path = stream_factory(model="claude-sonnet-5-5", max_tokens=4096)
    bad = {"messages": [{"role": "user", "content": "hi"}], "temperature": 0.1}
    assert _post(path, bad).status_code == 400
    assert not upstream["seen"] and _used_tokens(registry) == 0
    events = [
        {
            "type": "message_start",
            "message": {
                "id": "msg_1",
                "model": "claude-sonnet-5-5",
                "usage": {"input_tokens": 15, "cache_read_input_tokens": 4150, "output_tokens": 1},
            },
        },
        {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
        {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "hi"}},
        {"type": "content_block_stop", "index": 0},
        {
            "type": "message_delta",
            "delta": {"stop_reason": "end_turn"},
            "usage": {"output_tokens": 5},
        },
        {"type": "message_stop"},
    ]
    upstream["response"] = lambda: _StreamingResponse([_event(e).encode() for e in events])
    payload = {"model": "ignored", "stream": True, "messages": bad["messages"]}
    response = _post(path, payload)
    assert upstream["seen"]["url"] == "https://api.anthropic.com/v1/messages"
    sent = json.loads(upstream["seen"]["data"])
    assert sent["model"] == "claude-sonnet-5-5" and sent["max_tokens"] == 4096
    assert "stream_options" not in sent and sent["stream"] is True
    assert sent["cache_control"] == {"type": "ephemeral"}
    assert response.text.endswith("data: [DONE]\n\n")
    completed = proxy.reconstruct_completion([response.content])
    assert completed["choices"][0]["message"]["content"] == "hi"
    assert completed["usage"]["total_tokens"] == 4170
    assert _used_tokens(registry) == 4170
    assert _entries(transcripts)[-1]["response"] == completed


def test_the_handler_speaks_http_1_1_with_a_bounded_idle_timeout():
    assert proxy.ProxyHTTPRequestHandler.protocol_version == "HTTP/1.1"
    assert proxy.ProxyHTTPRequestHandler.timeout == 10


@pytest.mark.parametrize(
    "messages",
    [
        None,
        7,
        "bad",
        {},
        [None],
        [[]],
        ["bad"],
        [{"role": None}],
        [{"role": 7}],
        [{"tool_calls": 7}],
        [{"tool_calls": [None]}],
        [{"tool_calls": [{"function": None}]}],
        [{"tool_calls": [{"function": {"name": 7}}]}],
    ],
)
def test_malformed_messages_preserve_transcript_and_response(
    core_server, upstream, transcripts, messages
):
    request = {"model": "m", "messages": messages}
    response = _post(core_server, request)
    assert response.status_code == 200
    assert response.json() == {"choices": [{"message": {"content": "hi"}}]}
    assert json.loads(upstream["seen"]["data"]) == request
    (entry,) = _entries(transcripts)
    assert entry["request"] == request
    assert entry["response"] == response.json()


@pytest.mark.parametrize(
    "body",
    [
        None,
        7,
        "bad",
        [],
        [None],
        {"choices": 7},
        {"choices": "bad"},
        {"choices": [None]},
        {"choices": [[]]},
        {"choices": {"first": {}}},
        {"choices": [{"message": None}]},
        {"choices": [{"message": {"tool_calls": [None]}}]},
        {"choices": [{"message": {"tool_calls": [{"function": None}]}}]},
        {"choices": [{"message": {"tool_calls": [{"function": {"name": 7}}]}}]},
    ],
)
def test_malformed_responses_preserve_transcript_and_response(
    core_server, upstream, transcripts, body
):
    raw = json.dumps(body).encode("utf-8")
    upstream["response"] = lambda: _BufferedResponse(raw)
    request = {"model": "m", "messages": []}
    response = _post(core_server, request)
    assert response.status_code == 200
    assert response.content == raw
    (entry,) = _entries(transcripts)
    assert entry["request"] == request
    assert entry["response"] == body


def test_malformed_messages_preserve_local_refusal(stream_factory, transcripts, upstream):
    path = stream_factory(budget=0)
    request = {"model": "m", "messages": [None]}
    response = _post(path, request)
    assert response.status_code == 429
    assert upstream["seen"] == {}
    (entry,) = _entries(transcripts)
    assert entry["request"] == request
    assert entry["response"] == response.json()


def test_malformed_messages_preserve_streamed_transcript(core_server, upstream, transcripts):
    raw = _event({"choices": [{"delta": {"content": "hi"}}]}) + "data: [DONE]\n\n"
    upstream["response"] = lambda: _StreamingResponse([raw.encode("utf-8")])
    request = {"model": "m", "messages": [None], "stream": True}
    response = _post(core_server, request)
    assert response.status_code == 200
    assert response.content == raw.encode("utf-8")
    (entry,) = _wait_until(lambda: _entries(transcripts))
    assert entry["request"] == request
    assert entry["response"]["choices"][0]["message"]["content"] == "hi"


def test_transcript_is_persisted_before_presentation(transcripts, monkeypatch):
    request = {"model": "m", "messages": []}
    response = {"choices": []}
    attempts = []

    def broken_print(*args, **kwargs):
        (entry,) = _entries(transcripts)
        assert entry["request"] == request
        assert entry["response"] == response
        attempts.append(args)
        raise OSError("display unavailable")

    monkeypatch.setattr(proxy, "print", broken_print, raising=False)
    handler = object.__new__(proxy.ProxyHTTPRequestHandler)
    handler.log_transcript(request, response)
    assert attempts
    assert len(_entries(transcripts)) == 1
    assert (transcripts / "transcript.txt").exists()


def test_malformed_streamed_json_preserves_transcript(core_server, upstream, transcripts):
    body = {"choices": [None]}
    raw = json.dumps(body).encode("utf-8")
    upstream["response"] = lambda: _StreamingResponse([raw])
    request = {"model": "m", "messages": [], "stream": True}
    response = _post(core_server, request)
    assert response.status_code == 200
    assert response.content == raw
    (entry,) = _wait_until(lambda: _entries(transcripts))
    assert entry["request"] == request
    assert entry["response"] == body


def test_malformed_aux_response_preserves_settlement(
    stream_factory, upstream, transcripts, registry
):
    path = stream_factory(budget=100)
    body = {"choices": [None], "usage": {"total_tokens": 7}}
    raw = json.dumps(body).encode("utf-8")
    upstream["response"] = lambda: _BufferedResponse(raw)
    response = _post(path, {"model": "m", "messages": [], "max_tokens": 10})
    assert response.status_code == 200
    assert response.content == raw
    (entry,) = _entries(transcripts)
    assert entry["stream"] == "aux"
    assert entry["response"] == body
    assert _used_tokens(registry) == 7


def test_valid_transcript_preserves_displays(core_server, upstream, transcripts, capsys):
    call = {"id": "call-1", "function": {"name": "lookup", "arguments": "{}"}}
    request = {
        "model": "m",
        "messages": [
            {"role": "user", "content": [{"type": "text", "text": "hello"}]},
            {"role": "assistant", "tool_calls": [call]},
            {"role": "tool", "name": "lookup", "content": "tool-result"},
        ],
    }
    body = {
        "choices": [
            {
                "message": {
                    "content": "answer",
                    "reasoning_content": "reason",
                    "tool_calls": [call],
                }
            }
        ]
    }
    upstream["response"] = lambda: _BufferedResponse(json.dumps(body).encode("utf-8"))
    response = _post(core_server, request)
    assert response.status_code == 200
    assert response.json() == body
    (entry,) = _entries(transcripts)
    assert entry["request"] == request
    assert entry["response"] == body
    plain = (transcripts / "transcript.txt").read_text()
    console = capsys.readouterr().out
    assert "[ASSISTANT RESPONSE]: answer" in plain
    assert "[THINKING/REASONING]: reason" in plain
    assert "[TOOL CALLS INITIATED]: lookup" in plain
    assert "[Tool call output omitted]" in plain
    assert "tool-result" not in plain
    assert "tool-result" in console
    assert "[ASSISTANT]: answer" in console


def test_a_non_streamed_response_is_framed_by_content_length(core_server):
    client = _connect(core_server)
    try:
        client.sendall(_raw_request({"model": "m", "messages": []}))
        fp = client.makefile("rb")
        status, headers, body = _read_message(fp)
    finally:
        client.close()

    assert status.startswith("HTTP/1.1 200")
    assert headers["content-length"] == str(len(body))
    assert "transfer-encoding" not in headers
    assert json.loads(body)["choices"][0]["message"]["content"] == "hi"


def test_two_requests_share_one_connection(core_server):
    client = _connect(core_server)
    try:
        fp = client.makefile("rb")
        for _ in range(2):
            client.sendall(_raw_request({"model": "m", "messages": []}))
            status, headers, body = _read_message(fp)
            assert status.startswith("HTTP/1.1 200")
            assert headers.get("connection", "").lower() != "close"
            assert json.loads(body)["choices"][0]["message"]["content"] == "hi"
    finally:
        client.close()


def test_idle_core_connections_leave_capacity_for_a_declared_stream(core_server, stream_factory):
    clients = [_connect(core_server) for _ in range(proxy.MAX_IN_FLIGHT_REQUESTS)]
    readers = [client.makefile("rb") for client in clients]
    try:
        for client, reader in zip(clients, readers):
            client.sendall(_raw_request({"model": "m", "messages": []}))
            status, headers, _body = _read_message(reader)
            assert status.startswith("HTTP/1.1 200")
            assert headers.get("connection", "").lower() != "close"
        path = stream_factory()
        assert _post(path, {"model": "m", "messages": []}).status_code == 200
    finally:
        for reader in readers:
            reader.close()
        for client in clients:
            client.close()


def test_active_body_work_is_bounded_across_streams_and_releases_after_completion(
    core_server, stream_factory, monkeypatch
):
    entered = threading.Barrier(proxy.MAX_IN_FLIGHT_REQUESTS + 1)
    release = threading.Event()

    def slow_forward(request, timeout=None):
        entered.wait(timeout=5)
        assert release.wait(timeout=5)
        return _BufferedResponse(b'{"choices": []}')

    monkeypatch.setattr(proxy, "forward_open", slow_forward)
    clients = [_connect(core_server) for _ in range(proxy.MAX_IN_FLIGHT_REQUESTS)]
    readers = [client.makefile("rb") for client in clients]
    try:
        for client in clients:
            client.sendall(_raw_request({"model": "m", "messages": []}))
        entered.wait(timeout=5)
        path = stream_factory()
        response = _post(path, {"model": "m", "messages": []})
        assert response.status_code == 503
        assert response.headers["Connection"] == "close"
        release.set()
        for reader in readers:
            assert _read_message(reader)[0].startswith("HTTP/1.1 200")
        monkeypatch.setattr(
            proxy, "forward_open", lambda *a, **k: _BufferedResponse(b'{"choices": []}')
        )
        assert _post(path, {"model": "m", "messages": []}).status_code == 200
    finally:
        release.set()
        for reader in readers:
            reader.close()
        for client in clients:
            client.close()


def test_an_unknown_route_is_framed_and_closes_the_connection(core_server):
    client = _connect(core_server)
    try:
        client.sendall(_raw_request({"model": "m"}, route="/api/v1/other"))
        fp = client.makefile("rb")
        status, headers, body = _read_message(fp)
    finally:
        client.close()

    assert status.startswith("HTTP/1.1 404")
    assert headers["content-length"] == str(len(body))
    assert headers.get("connection", "").lower() == "close"


def test_reconstruction_skips_the_terminator_and_undecodable_events():
    chunks = [
        _event({"choices": [{"index": 0, "delta": {"content": "a"}}]}),
        "data: {not json\n\n",
        ": keep-alive comment\n\n",
        "data: [DONE]\n\n",
    ]
    completion = proxy.reconstruct_completion(chunks)
    assert completion["choices"][0]["message"]["content"] == "a"


def test_reconstruction_reads_an_event_split_across_pieces():
    text = _event({"choices": [{"index": 0, "delta": {"content": "split"}}]})
    completion = proxy.reconstruct_completion([text[:12], text[12:]])
    assert completion["choices"][0]["message"]["content"] == "split"


def test_reconstruction_reads_a_trailing_event_without_a_newline():
    text = _event({"choices": [{"index": 0, "delta": {"content": "tail"}}]}).rstrip("\n")
    completion = proxy.reconstruct_completion([text])
    assert completion["choices"][0]["message"]["content"] == "tail"


def test_stream_record_holds_the_completion_and_not_the_body(monkeypatch):
    # The recorder used to hold the whole streamed body several times over
    # while it relayed and then re-parsed it. The record is fed each piece as
    # it passes and keeps what the deltas describe, plus a bounded prefix of
    # the raw bytes for a body that carries no events.
    monkeypatch.setattr(proxy, "STREAM_RETAIN_BYTES", 4096)
    record = proxy.StreamRecord()
    for i in range(500):
        record.feed(_event({"choices": [{"index": 0, "delta": {"content": f"{i:03d} "}}]}).encode())
    record.feed(b"data: [DONE]\n\n")
    record.finish()

    completion = record.completion()
    assert completion["choices"][0]["message"]["content"] == "".join(
        f"{i:03d} " for i in range(500)
    )
    assert record.raw_bytes > 4096
    assert len(record.raw) <= 4096
    assert record.raw_truncated is True
    assert record.events == 500


def test_stream_record_drops_an_oversized_line_and_resumes(monkeypatch):
    monkeypatch.setattr(proxy, "STREAM_RETAIN_BYTES", 256)
    record = proxy.StreamRecord()
    record.feed(b"data: " + b"x" * 1000)
    record.feed(b"y" * 1000 + b"\n\n")
    record.feed(_event({"choices": [{"index": 0, "delta": {"content": "after"}}]}).encode())
    record.finish()

    assert record.completion()["choices"][0]["message"]["content"] == "after"
    assert record.events == 1


def test_reconstruct_completion_concatenates_content_and_reasoning():
    chunks = [
        _event(
            {
                "id": "c1",
                "model": "m",
                "created": 7,
                "choices": [{"index": 0, "delta": {"role": "assistant", "content": "he"}}],
            }
        ),
        _event({"choices": [{"index": 0, "delta": {"reasoning": "be"}}]}),
        _event({"choices": [{"index": 0, "delta": {"content": "llo", "reasoning": "cause"}}]}),
        "data: [DONE]\n\n",
    ]
    completion = proxy.reconstruct_completion(chunks)
    assert completion["id"] == "c1"
    assert completion["model"] == "m"
    assert completion["created"] == 7
    assert completion["object"] == "chat.completion"
    message = completion["choices"][0]["message"]
    assert message["role"] == "assistant"
    assert message["content"] == "hello"
    assert message["reasoning"] == "because"


def test_reconstruct_completion_keeps_the_reasoning_field_name_the_deltas_used():
    chunks = [_event({"choices": [{"index": 0, "delta": {"reasoning_content": "why"}}]})]
    message = proxy.reconstruct_completion(chunks)["choices"][0]["message"]
    assert message["reasoning_content"] == "why"
    assert "reasoning" not in message


def test_reconstruct_completion_reassembles_tool_calls_by_index():
    chunks = [
        _event(
            {
                "choices": [
                    {
                        "index": 0,
                        "delta": {
                            "tool_calls": [
                                {
                                    "index": 0,
                                    "id": "call_a",
                                    "type": "function",
                                    "function": {"name": "write_file", "arguments": '{"co'},
                                }
                            ]
                        },
                    }
                ]
            }
        ),
        _event(
            {
                "choices": [
                    {
                        "index": 0,
                        "delta": {
                            "tool_calls": [
                                {
                                    "index": 1,
                                    "id": "call_b",
                                    "function": {"name": "validate", "arguments": "{}"},
                                }
                            ]
                        },
                    }
                ]
            }
        ),
        _event(
            {
                "choices": [
                    {
                        "index": 0,
                        "delta": {
                            "tool_calls": [{"index": 0, "function": {"arguments": 'ntent": 1}'}}]
                        },
                    }
                ]
            }
        ),
    ]
    message = proxy.reconstruct_completion(chunks)["choices"][0]["message"]
    assert message["content"] is None
    assert message["tool_calls"] == [
        {
            "id": "call_a",
            "type": "function",
            "function": {"name": "write_file", "arguments": '{"content": 1}'},
        },
        {
            "id": "call_b",
            "type": "function",
            "function": {"name": "validate", "arguments": "{}"},
        },
    ]


def test_reconstruct_completion_carries_finish_reason_and_usage():
    chunks = [
        _event({"choices": [{"index": 0, "delta": {"content": "x"}, "finish_reason": None}]}),
        _event({"choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]}),
        _event({"choices": [], "usage": {"prompt_tokens": 3, "total_tokens": 9}}),
        "data: [DONE]\n\n",
    ]
    completion = proxy.reconstruct_completion(chunks)
    assert completion["choices"][0]["finish_reason"] == "tool_calls"
    assert completion["usage"] == {"prompt_tokens": 3, "total_tokens": 9}


def test_reconstruct_completion_keeps_choices_apart():
    chunks = [
        _event(
            {
                "choices": [
                    {"index": 1, "delta": {"content": "second"}},
                    {"index": 0, "delta": {"content": "first"}},
                ]
            }
        )
    ]
    completion = proxy.reconstruct_completion(chunks)
    assert [choice["index"] for choice in completion["choices"]] == [0, 1]
    assert completion["choices"][0]["message"]["content"] == "first"
    assert completion["choices"][1]["message"]["content"] == "second"


def test_iter_response_chunks_reads_a_real_http_response_incrementally():
    server_side, client_side = socket.socketpair()
    try:
        server_side.sendall(
            b"HTTP/1.1 200 OK\r\n"
            b"Content-Type: text/event-stream\r\n"
            b"Transfer-Encoding: chunked\r\n\r\n"
            b"5\r\nfirst\r\n6\r\nsecond\r\n0\r\n\r\n"
        )
        server_side.close()
        response = http.client.HTTPResponse(client_side)
        response.begin()
        pieces = list(proxy.iter_response_chunks(response))
    finally:
        client_side.close()
    assert b"".join(pieces) == b"firstsecond"
    assert len(pieces) >= 2


def test_relay_chunks_frames_each_piece_and_terminates():
    written = []

    class _Writer:
        def write(self, data):
            written.append(data)

    record = proxy.StreamRecord()
    error = proxy.relay_chunks(_Writer(), _StreamingResponse([b"ab", b"cde"]), record)
    assert error is None
    assert record.raw == b"abcde"
    assert written == [b"2\r\nab\r\n", b"3\r\ncde\r\n", b"0\r\n\r\n"]


def test_relay_chunks_writes_no_terminator_after_a_failed_write():
    written = []

    class _Writer:
        def write(self, data):
            if len(written) == 1:
                raise BrokenPipeError("client went away")
            written.append(data)

    record = proxy.StreamRecord()
    error = proxy.relay_chunks(_Writer(), _StreamingResponse([b"ab", b"cde"]), record)
    assert isinstance(error, BrokenPipeError)
    assert record.raw == b"abcde"
    assert written == [b"2\r\nab\r\n"]


def test_a_streamed_response_reaches_the_client_incrementally(stream_factory, upstream):
    gate = threading.Event()
    pieces = [
        _event({"choices": [{"index": 0, "delta": {"content": "first"}}]}).encode("utf-8"),
        _event({"choices": [{"index": 0, "delta": {"content": "second"}}]}).encode("utf-8"),
        b"data: [DONE]\n\n",
    ]
    upstream["response"] = lambda: _StreamingResponse(pieces, gate=gate, gate_after=1)
    path = stream_factory()

    client = _connect(path)
    try:
        client.sendall(_raw_request({"model": "m", "messages": [], "stream": True}))
        fp = client.makefile("rb")
        status, headers = _read_head(fp)
        assert status.startswith("HTTP/1.1 200")
        assert headers["transfer-encoding"] == "chunked"
        assert "content-length" not in headers
        assert _read_chunk(fp) == pieces[0]
        gate.set()
        rest = b""
        while True:
            piece = _read_chunk(fp)
            if not piece:
                break
            rest += piece
        assert rest == pieces[1] + pieces[2]
    finally:
        gate.set()
        client.close()


def test_a_streamed_exchange_is_recorded_like_a_buffered_one(
    stream_factory, upstream, transcripts, registry
):
    pieces = [
        _event(
            {
                "id": "c1",
                "model": "m",
                "choices": [{"index": 0, "delta": {"role": "assistant", "content": "part "}}],
            }
        ).encode("utf-8"),
        _event(
            {
                "choices": [
                    {
                        "index": 0,
                        "delta": {
                            "tool_calls": [
                                {
                                    "index": 0,
                                    "id": "call_a",
                                    "type": "function",
                                    "function": {"name": "read_file", "arguments": "{"},
                                }
                            ]
                        },
                    }
                ]
            }
        ).encode("utf-8"),
        _event(
            {
                "choices": [
                    {
                        "index": 0,
                        "delta": {"tool_calls": [{"index": 0, "function": {"arguments": "}"}}]},
                        "finish_reason": "tool_calls",
                    }
                ]
            }
        ).encode("utf-8"),
        _event(
            {
                "choices": [],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
            }
        ).encode("utf-8"),
        b"data: [DONE]\n\n",
    ]
    upstream["response"] = lambda: _StreamingResponse(pieces)
    path = stream_factory()

    response = _post(path, {"model": "m", "messages": [], "stream": True})
    assert response.status_code == 200

    entries = _wait_until(lambda: _entries(transcripts))
    (entry,) = entries
    assert entry["stream"] == "aux"
    message = entry["response"]["choices"][0]["message"]
    assert message["content"] == "part "
    assert message["tool_calls"] == [
        {"id": "call_a", "type": "function", "function": {"name": "read_file", "arguments": "{}"}}
    ]
    assert entry["response"]["choices"][0]["finish_reason"] == "tool_calls"
    assert entry["response"]["usage"]["total_tokens"] == 15

    closes = [event for event in _events(transcripts) if event["event"] == "close"]
    assert closes[-1]["usage"]["total_tokens"] == 15
    assert _wait_until(lambda: _used_tokens(registry) == 15)


def test_a_streamed_declared_request_asks_the_upstream_for_usage(stream_factory, upstream):
    upstream["response"] = lambda: _StreamingResponse([b"data: [DONE]\n\n"])
    path = stream_factory()
    _post(path, {"model": "m", "messages": [], "stream": True})
    forwarded = json.loads(upstream["seen"]["data"].decode("utf-8"))
    assert forwarded["stream_options"]["include_usage"] is True


def test_a_streamed_response_without_usage_keeps_its_reservation(
    stream_factory, upstream, registry, transcripts
):
    # No usage event arrived, so the reservation admission took stands rather
    # than being released. Releasing it would make truncating a stream a way to
    # spend against the recorder's key without being metered.
    upstream["response"] = lambda: _StreamingResponse(
        [_event({"choices": [{"index": 0, "delta": {"content": "x"}}]}).encode("utf-8")]
    )
    path = stream_factory(max_tokens=128, reasoning_effort="none")
    _post(path, {"model": "m", "messages": [], "stream": True})
    assert _wait_until(lambda: _used_tokens(registry) >= 128)


def test_a_stream_broken_mid_relay_keeps_its_reservation(
    stream_factory, upstream, registry, transcripts
):
    upstream["response"] = lambda: _StreamingResponse(
        [_event({"choices": [{"index": 0, "delta": {"content": "x"}}]}).encode("utf-8")],
        fail_after=1,
    )
    path = stream_factory(max_tokens=64, reasoning_effort="none")
    try:
        _post(path, {"model": "m", "messages": [], "stream": True})
    except httpx.HTTPError:
        pass
    assert _wait_until(lambda: _used_tokens(registry) >= 64)


def test_a_response_without_usage_keeps_its_reservation(
    stream_factory, upstream, registry, transcripts
):
    # An upstream that reports no usage leaves the spend unknown, streamed or
    # not. The reservation is what admission already counted against the
    # window, so it stays; releasing it would hand back capacity that may well
    # have been consumed.
    path = stream_factory(max_tokens=128, reasoning_effort="none")
    response = _post(path, {"model": "m", "messages": []})
    assert response.status_code == 200
    _wait_until(lambda: _entries(transcripts))
    assert _used_tokens(registry) >= 128


def test_a_non_streamed_response_charges_its_reported_usage(
    stream_factory, upstream, registry, transcripts
):
    upstream["response"] = lambda: _BufferedResponse(
        json.dumps(
            {"choices": [{"message": {"content": "hi"}}], "usage": {"total_tokens": 42}}
        ).encode("utf-8")
    )
    path = stream_factory()
    _post(path, {"model": "m", "messages": []})
    assert _wait_until(lambda: _used_tokens(registry) == 42)


def test_core_forwards_a_streamed_body_verbatim(core_server, upstream, transcripts):
    upstream["response"] = lambda: _StreamingResponse([b"data: [DONE]\n\n"])
    body = b'{"model": "m", "messages": [], "stream": true}'
    transport = httpx.HTTPTransport(uds=core_server)
    with httpx.Client(transport=transport, base_url="http://localhost") as client:
        response = client.post(
            "/api/v1/chat/completions",
            content=body,
            headers={"Content-Type": "application/json"},
            timeout=10,
        )
    assert response.status_code == 200
    assert upstream["seen"]["data"] == body


def test_headers_never_reach_the_transcript_or_events(stream_factory, upstream, transcripts):
    upstream["response"] = lambda: _StreamingResponse(
        [
            _event({"choices": [{"index": 0, "delta": {"content": "x"}}]}).encode("utf-8"),
            b"data: [DONE]\n\n",
        ]
    )
    path = stream_factory()
    transport = httpx.HTTPTransport(uds=path)
    with httpx.Client(transport=transport, base_url="http://localhost") as client:
        client.post(
            "/api/v1/chat/completions",
            json={"model": "m", "messages": [], "stream": True},
            headers={"Authorization": "Bearer sk-secret-token", "X-Title": "secret-title"},
            timeout=10,
        )
    names = ("transcript.jsonl", "transcript.txt", "events.jsonl")
    assert _wait_until(lambda: all((transcripts / name).exists() for name in names))
    for name in names:
        text = (transcripts / name).read_text(encoding="utf-8")
        assert "sk-secret-token" not in text
        assert "secret-title" not in text
        assert "authorization" not in text.lower()


def _record(text):
    record = proxy.StreamRecord()
    record.feed(text.encode("utf-8"))
    record.finish()
    return record


def test_stream_response_data_reassembles_the_deltas():
    text = _event({"choices": [{"index": 0, "delta": {"content": "hi"}}]})
    assert proxy.stream_response_data(_record(text))["choices"][0]["message"]["content"] == "hi"


def test_stream_response_data_keeps_a_body_that_carried_no_events():
    assert proxy.stream_response_data(_record('{"error": {"message": "no"}}')) == {
        "error": {"message": "no"}
    }
    assert proxy.stream_response_data(_record("data: {broken\n\n")) == {
        "raw_body": "data: {broken\n\n"
    }


def test_stream_response_data_notes_a_raw_body_it_could_not_keep_whole(monkeypatch):
    monkeypatch.setattr(proxy, "STREAM_RETAIN_BYTES", 8)
    data = proxy.stream_response_data(_record("0123456789abcdef"))
    assert data == {"raw_body": "01234567", "raw_body_truncated": True}


def test_an_upstream_error_event_reaches_the_transcript(
    stream_factory, upstream, transcripts, registry
):
    upstream["response"] = lambda: _StreamingResponse(
        [_event({"error": {"message": "upstream refused"}}).encode("utf-8")]
    )
    path = stream_factory()
    _post(path, {"model": "m", "messages": [], "stream": True})
    entries = _wait_until(lambda: _entries(transcripts))
    assert "upstream refused" in json.dumps(entries[0]["response"])


def test_a_streamed_response_leaves_the_connection_usable(stream_factory, upstream):
    pieces = [
        _event({"choices": [{"index": 0, "delta": {"content": "x"}}]}).encode("utf-8"),
        b"data: [DONE]\n\n",
    ]
    upstream["response"] = lambda: _StreamingResponse(pieces)
    path = stream_factory(max_tokens=10)

    client = _connect(path)
    try:
        fp = client.makefile("rb")
        for _ in range(2):
            client.sendall(_raw_request({"model": "m", "messages": [], "stream": True}))
            status, headers, body = _read_message(fp)
            assert status.startswith("HTTP/1.1 200")
            assert headers["transfer-encoding"] == "chunked"
            assert body == b"".join(pieces)
    finally:
        client.close()


def test_a_refusal_leaves_the_connection_usable(stream_factory, upstream):
    path = stream_factory(budget=1, max_tokens=10)
    client = _connect(path)
    try:
        fp = client.makefile("rb")
        client.sendall(_raw_request({"model": "m", "messages": []}))
        status, headers, body = _read_message(fp)
        assert status.startswith("HTTP/1.1 200")

        client.sendall(_raw_request({"model": "m", "messages": []}))
        status, headers, body = _read_message(fp)
        assert status.startswith("HTTP/1.1 429")
        assert headers["content-length"] == str(len(body))
        assert "request(s) per hour" in json.loads(body)["error"]["message"]
    finally:
        client.close()


def test_a_relay_that_cannot_send_its_headers_closes_the_connection():
    class _Broken(proxy.ProxyHTTPRequestHandler):
        def __init__(self):
            self.close_connection = False

        def send_response(self, code, message=None):
            raise BrokenPipeError("client went away")

    handler = _Broken()
    record = handler._relay(200, [], _StreamingResponse([b"x"]))
    assert record.raw == b"" and record.events == 0
    assert handler.close_connection is True


def test_a_refused_body_leaves_the_connection_usable(stream_factory, upstream):
    path = stream_factory()
    client = _connect(path)
    try:
        fp = client.makefile("rb")
        body = b"[1, 2]"
        client.sendall(
            b"POST /api/v1/chat/completions HTTP/1.1\r\nHost: localhost\r\n"
            b"Content-Type: application/json\r\n"
            b"Content-Length: " + str(len(body)).encode("ascii") + b"\r\n\r\n" + body
        )
        status, headers, payload = _read_message(fp)
        assert status.startswith("HTTP/1.1 400")
        assert headers["content-length"] == str(len(payload))
        assert json.loads(payload)["error"]["message"] == "request body is not a json object"

        client.sendall(_raw_request({"model": "m", "messages": []}))
        status, headers, payload = _read_message(fp)
        assert status.startswith("HTTP/1.1 200")
        assert json.loads(payload)["choices"][0]["message"]["content"] == "hi"
    finally:
        client.close()


def test_core_is_neither_admitted_nor_charged(core_server, registry, transcripts):
    # core.sock is uncapped by design (CLAUDE.md invariant 3): the key budget is
    # its ceiling. With a registry attached, dropping either `stream != "core"`
    # guard would start metering it, so this pins the exemption itself rather
    # than relying on "core" being a reserved declaration name.
    registry.apply({"aux": {"budget": 1, "token_budget": 1}}, {})

    for _ in range(3):
        client = _connect(core_server)
        try:
            client.sendall(_raw_request({"model": "m", "messages": []}))
            fp = client.makefile("rb")
            status, _, _ = _read_message(fp)
        finally:
            client.close()
        assert status.startswith("HTTP/1.1 200")

    # core is always listed as a socket, but carries no allowance of either
    # kind and accrues no history.
    reported = registry.state()["streams"]["core"]
    assert "budget" not in reported and "tokens" not in reported
    assert registry._token_histories.get("core", []) == []
    assert registry._histories.get("core", []) == []


def test_a_chunked_request_body_is_refused_and_closes_the_connection(core_server):
    # HTTP/1.1 keeps the connection open, but the request body is framed by
    # Content-Length alone. A chunked request body would otherwise leave its
    # bytes in the socket to be parsed as the next request line.
    client = _connect(core_server)
    try:
        client.sendall(
            b"POST /api/v1/chat/completions HTTP/1.1\r\n"
            b"Host: agent\r\n"
            b"Content-Type: application/json\r\n"
            b"Transfer-Encoding: chunked\r\n"
            b"\r\n"
            b"5\r\nhello\r\n0\r\n\r\n"
        )
        fp = client.makefile("rb")
        status, headers, body = _read_message(fp)
        trailing = fp.read()
    finally:
        client.close()

    assert status.startswith("HTTP/1.1 411")
    assert headers.get("connection") == "close"
    assert b"chunked" in body.lower() or b"length" in body.lower()
    assert trailing == b""


def test_a_request_body_above_the_cap_is_refused_and_closes_the_connection(
    core_server, monkeypatch, upstream
):
    # Content-Length is the agent's to set, and the recorder read the whole
    # body into memory before doing anything else with it. The cap keeps a
    # single request from taking the recorder past its memory limit; the
    # unread body is left in the socket, so the connection closes.
    monkeypatch.setattr(proxy, "REQUEST_MAX_BYTES", 64)
    payload = {"model": "m", "messages": [{"role": "user", "content": "x" * 200}]}
    client = _connect(core_server)
    try:
        client.sendall(_raw_request(payload))
        fp = client.makefile("rb")
        status, headers, body = _read_message(fp)
        trailing = fp.read()
    finally:
        client.close()

    assert status.startswith("HTTP/1.1 413")
    assert headers.get("connection") == "close"
    assert b"64" in body
    assert trailing == b""
    assert "data" not in upstream["seen"]


def test_a_request_body_at_the_cap_is_forwarded(core_server, monkeypatch, upstream):
    monkeypatch.setattr(proxy, "REQUEST_MAX_BYTES", 4096)
    payload = {"model": "m", "messages": [{"role": "user", "content": "x" * 100}]}
    response = _post(core_server, payload)
    assert response.status_code == 200
    assert json.loads(upstream["seen"]["data"]) == payload


def test_an_upstream_error_releases_the_reservation(stream_factory, upstream, registry):
    # An upstream that answers with an error status generated nothing, so the
    # request settles at zero rather than holding its permitted maximum for
    # the hour; otherwise a run of cheap 400s exhausts the socket's quota.
    def refused(request, timeout=None):
        raise urllib.error.HTTPError(
            request.full_url, 400, "Bad Request", {}, io.BytesIO(b'{"error": {"message": "no"}}')
        )

    upstream["response"] = None
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr("proxy.forward_open", refused)
        path = stream_factory(max_tokens=400)
        response = _post(path, {"model": "m", "messages": []})

    assert response.status_code == 400
    assert _used_tokens(registry) == 0


def test_a_transport_failure_keeps_its_reservation(stream_factory, upstream, registry):
    # A request that failed in transit may have reached the upstream and been
    # generated; its spend is unknown, so the reservation stands.
    def dropped(request, timeout=None):
        raise OSError("connection reset")

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr("proxy.forward_open", dropped)
        path = stream_factory(max_tokens=400)
        response = _post(path, {"model": "m", "messages": []})

    assert response.status_code == 500
    assert _used_tokens(registry) >= 400


def test_a_close_event_carries_cache_usage_fields(core_server, upstream, transcripts):
    upstream["response"] = lambda: _BufferedResponse(
        json.dumps(
            {
                "choices": [{"message": {"content": "hi"}}],
                "usage": {
                    "prompt_tokens": 100,
                    "completion_tokens": 5,
                    "total_tokens": 105,
                    "cache_discount": 0.0009,
                    "prompt_tokens_details": {"cached_tokens": 90, "cache_write_tokens": 10},
                },
            }
        ).encode("utf-8")
    )

    response = _post(core_server, {"model": "m", "messages": []})
    assert response.status_code == 200

    closes = _wait_until(
        lambda: [event for event in _events(transcripts) if event["event"] == "close"]
    )
    usage = closes[-1]["usage"]
    assert usage["total_tokens"] == 105
    assert usage["cached_tokens"] == 90
    assert usage["cache_write_tokens"] == 10
    assert usage["cache_discount"] == 0.0009


def test_a_close_event_ignores_malformed_cache_usage_fields(core_server, upstream, transcripts):
    upstream["response"] = lambda: _BufferedResponse(
        json.dumps(
            {
                "choices": [{"message": {"content": "hi"}}],
                "usage": {
                    "total_tokens": 7,
                    "cache_discount": "free",
                    "prompt_tokens_details": {"cached_tokens": None},
                },
            }
        ).encode("utf-8")
    )

    response = _post(core_server, {"model": "m", "messages": []})
    assert response.status_code == 200

    closes = _wait_until(
        lambda: [event for event in _events(transcripts) if event["event"] == "close"]
    )
    usage = closes[-1]["usage"]
    assert usage["total_tokens"] == 7
    assert "cached_tokens" not in usage
    assert "cache_discount" not in usage


# --- upstream error relay -------------------------------------------------

import http.server  # noqa: E402

import openai  # noqa: E402

import chassis  # noqa: E402


class _StubUpstream:
    """A loopback upstream that answers every POST with one prepared response."""

    def __init__(self, status, headers, body):
        outer = self
        self.requests = 0
        self.auth_seen = []
        self.headers = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                outer.requests += 1
                outer.auth_seen.append(self.headers.get("Authorization"))
                outer.headers.append(dict(self.headers.items()))
                self.rfile.read(int(self.headers.get("Content-Length", "0")))
                self.send_response(status)
                for k, v in headers:
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/api/v1"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def live_upstream(tmp_path, transcripts, stream_env):
    """Serve a prepared upstream response through the real forwarding opener."""
    created = []
    servers = []

    def make(status, headers, body):
        stub = _StubUpstream(status, headers, body)
        created.append(stub)
        stream_env.setenv("LLM_BASE_URL", stub.url)
        stream_env.setenv("LLM_API_KEY", "sk-real-key")
        path = str(tmp_path / f"core{len(servers)}.sock")
        instance = proxy.UnixHTTPServer(path, proxy.ProxyHTTPRequestHandler)
        instance.stream_name = "core"
        threading.Thread(target=instance.serve_forever, daemon=True).start()
        servers.append(instance)
        return stub, path

    yield make
    for instance in servers:
        instance.shutdown()
        instance.server_close()
    for stub in created:
        stub.close()


def _classify_relayed(response):
    """Classify a relayed error the way the chassis sees it, via the SDK's factory."""
    client = openai.OpenAI(api_key="dummy")
    wire = httpx.Response(
        response.status_code,
        content=response.content,
        request=httpx.Request("POST", "http://upstream.invalid/chat/completions"),
    )
    return chassis.classify_error(client._make_status_error_from_response(wire))


_NOISY = (
    '{"error": {"message": "%s", "type": "t_kind", "code": 1, "metadata": '
    '{"raw": "provider text", "headers": {"cf-ray": "abc"}}}, "user_id": "acct-9"}'
)
_NOISY_HEADERS = [
    ("Content-Type", "application/json"),
    ("Retry-After", "7"),
    ("Set-Cookie", "session=secret"),
    ("CF-Ray", "ray-123"),
    ("X-RateLimit-Remaining", "0"),
    ("X-Account-Id", "acct-9"),
]


def _assert_no_leak(response):
    names = {k.lower() for k in response.headers}
    assert not names & {"set-cookie", "cf-ray", "x-ratelimit-remaining", "x-account-id"}
    for leaked in (b"acct-9", b"provider text", b"cf-ray", b"metadata", b"127.0.0.1"):
        assert leaked not in response.content


def test_an_error_with_a_message_relays_only_the_message(live_upstream, transcripts, capsys):
    body = (_NOISY % "Insufficient credits").encode()
    _, path = live_upstream(402, _NOISY_HEADERS, body)
    response = _post(path, {"model": "m", "messages": []})
    assert response.status_code == 402
    assert response.json() == {
        "error": {"message": "Insufficient credits", "code": 402, "type": "t_kind"}
    }
    assert response.headers["retry-after"] == "7"
    _assert_no_leak(response)
    # classification: 402 is transient
    assert _classify_relayed(response) == "transient"
    # the transcript carries the sanitised body; the raw body goes to stderr only
    transcript = (transcripts / "transcript.jsonl").read_text()
    assert "provider text" not in transcript and "acct-9" not in transcript
    assert "ray-123" not in transcript and "Set-Cookie" not in transcript
    err = capsys.readouterr().err
    assert "provider text" in err
    assert "ray-123" not in err and "secret" not in err


def test_an_exhaustion_phrase_still_classifies_as_transient(live_upstream):
    body = b'{"error": {"message": "You exceeded your current quota"}}'
    _, path = live_upstream(429, [("Content-Type", "application/json")], body)
    response = _post(path, {"model": "m", "messages": []})
    assert response.json() == {"error": {"message": "You exceeded your current quota", "code": 429}}
    assert _classify_relayed(response) == "transient"
    # an exhaustion phrase under a status that is otherwise a request fault
    _, path = live_upstream(403, [], b'{"error": {"message": "insufficient_quota"}}')
    assert _classify_relayed(_post(path, {"model": "m", "messages": []})) == "transient"


def test_a_model_error_message_keeps_the_model_swap_path(live_upstream):
    body = b'{"error": {"message": "gpt-x is not a valid model ID"}}'
    _, path = live_upstream(400, [], body)
    response = _post(path, {"model": "m", "messages": []})
    assert _classify_relayed(response) == "model"


@pytest.mark.parametrize(
    "status, body, expected",
    [
        (500, b'{"user_id": "acct-9"}', "transient"),
        (400, b'{"error": {"message": 5}}', "invalid_request"),
        (400, b"[1, 2]", "invalid_request"),
        (503, b"", "transient"),
        (402, b"<html>payment required acct-9</html>", "transient"),
        (400, b"plain words " * 60, "invalid_request"),
        (500, b"<html>Error. Ray ID: acct-9 cf-ray</html>", "transient"),
        (400, b'{"error": {"message": "truncated acct-9", "metadata": ', "invalid_request"),
        # JSON behind a prefix fails json.loads but is no plain message
        (400, b"\xef\xbb\xbf" + (_NOISY % "bom").encode(), "invalid_request"),
        (500, b"data: " + (_NOISY % "sse").encode(), "transient"),
        (400, b")]}'\n" + (_NOISY % "xssi").encode(), "invalid_request"),
    ],
)
def test_an_unparseable_error_relays_the_fixed_body(live_upstream, status, body, expected):
    _, path = live_upstream(status, _NOISY_HEADERS, body)
    response = _post(path, {"model": "m", "messages": []})
    assert response.status_code == status
    assert response.json() == {"error": {"message": "upstream error", "code": status}}
    _assert_no_leak(response)
    assert _classify_relayed(response) == expected


@pytest.mark.parametrize("status", [301, 302, 307])
@pytest.mark.parametrize("shape", ["html", "text", "json"])
def test_a_redirect_is_refused_not_followed_and_not_relayed(
    live_upstream, transcripts, capsys, status, shape
):
    final = _StubUpstream(200, [], b'{"choices": []}')
    try:
        location = final.url + "/final"
        body = {
            "html": f'<a href="{location}">Moved</a>'.encode(),
            "text": f"Redirecting to {location}".encode(),
            "json": json.dumps({"message": f"moved to {location}"}).encode(),
        }[shape]
        _, path = live_upstream(status, [("Location", location)], body)
        response = _post(path, {"model": "m", "messages": []})
    finally:
        final.close()
    assert response.status_code == status
    assert response.json() == {"error": {"message": "upstream error", "code": status}}
    assert "location" not in {k.lower() for k in response.headers}
    relayed = response.content + repr(dict(response.headers)).encode()
    assert b"127.0.0.1" not in relayed and b"/final" not in relayed
    assert location not in (transcripts / "transcript.jsonl").read_text()
    assert final.requests == 0
    assert final.auth_seen == []
    assert location in capsys.readouterr().err
    assert _classify_relayed(response) == "transient"


def test_the_redirect_target_is_logged_capped(live_upstream, capsys):
    long_target = "http://127.0.0.1:9/" + "a" * 5000
    _, path = live_upstream(301, [("Location", long_target)], b"")
    _post(path, {"model": "m", "messages": []})
    err = capsys.readouterr().err
    line = next(x for x in err.splitlines() if "redirect refused" in x)
    assert len(line) < proxy.REDIRECT_LOG_MAX + 100


def test_error_message_and_body_are_capped(live_upstream):
    huge = '{"error": {"message": "%s"}}' % ("m" * 10000)
    _, path = live_upstream(400, [], huge.encode())
    response = _post(path, {"model": "m", "messages": []})
    assert len(response.json()["error"]["message"]) == proxy.ERROR_MESSAGE_MAX
    # a body past the read cap is cut before parsing and gets the fixed body
    over = b'{"error": {"message": "x"}, "pad": "' + b"p" * (proxy.ERROR_BODY_READ_MAX + 10) + b'"}'
    _, path = live_upstream(400, [], over)
    response = _post(path, {"model": "m", "messages": []})
    assert response.json() == {"error": {"message": "upstream error", "code": 400}}
    _assert_no_leak(response)


def test_a_non_string_error_code_falls_through_to_a_top_level_reason(live_upstream):
    body = b'{"error": {"message": "m", "code": 402}, "code": "insufficient_quota"}'
    _, path = live_upstream(400, [], body)
    error = _post(path, {"model": "m", "messages": []}).json()["error"]
    assert error["reason"] == "insufficient_quota"


def test_the_stderr_copy_of_an_error_body_is_capped(live_upstream, capsys):
    _, path = live_upstream(400, [], b"z" * 20000)
    _post(path, {"model": "m", "messages": []})
    err = capsys.readouterr().err
    assert "z" * proxy.ERROR_LOG_MAX in err
    assert "z" * (proxy.ERROR_LOG_MAX + 1) not in err


def test_a_transport_exception_relays_a_fixed_body(live_upstream, monkeypatch, capsys):
    _, path = live_upstream(200, [], b"{}")

    def broken(*args, **kwargs):
        raise OSError("connect to http://10.0.0.5/secret-path failed")

    monkeypatch.setattr("proxy.forward_open", broken)
    response = _post(path, {"model": "m", "messages": []})
    assert response.status_code == 500
    assert response.json() == {"error": {"message": "proxy error"}}
    assert response.headers["X-Aurora-Upstream-Outcome"] == "unknown"
    assert b"10.0.0.5" not in response.content
    assert "10.0.0.5" in capsys.readouterr().err


def test_an_unreachable_provider_is_not_an_unknown_outcome(live_upstream, stream_env):
    stub, path = live_upstream(200, [], b"{}")
    stub.close()
    response = _post(path, {"model": "m", "messages": []})
    assert response.status_code == 503
    assert "X-Aurora-Upstream-Outcome" not in response.headers
    assert _classify_relayed(response) == "transient"


def test_client_headers_never_reach_the_provider(live_upstream):
    stub, path = live_upstream(200, [], b"{}")
    transport = httpx.HTTPTransport(uds=path)
    with httpx.Client(transport=transport, base_url="http://localhost") as client:
        client.post(
            "/api/v1/chat/completions",
            json={"model": "m", "messages": []},
            headers={"X-Note": "private", "Cookie": "a=b", "Authorization": "Bearer other"},
        )
    (sent,) = stub.headers
    assert sent["Authorization"] == "Bearer sk-real-key"
    assert not {"x-note", "cookie"} & {name.lower() for name in sent}


def test_the_success_path_relays_only_allow_listed_headers(live_upstream):
    body = json.dumps({"choices": [{"message": {"content": "hi"}}]}).encode()
    _, path = live_upstream(200, _NOISY_HEADERS, body)
    response = _post(path, {"model": "m", "messages": []})
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/json"
    assert response.headers["retry-after"] == "7"
    _assert_no_leak(response)


def test_a_streamed_success_keeps_its_content_type(live_upstream):
    body = b'data: {"choices": [{"delta": {"content": "hi"}}]}\n\ndata: [DONE]\n\n'
    headers = [("Content-Type", "text/event-stream"), ("Set-Cookie", "s=1"), ("CF-Ray", "r")]
    _, path = live_upstream(200, headers, body)
    response = _post(path, {"model": "m", "messages": [], "stream": True})
    assert response.headers["content-type"] == "text/event-stream"
    assert "set-cookie" not in response.headers and "cf-ray" not in response.headers


@pytest.mark.parametrize(
    "status, body, content_type, expected",
    [
        # base classification in the comment; none of these may change
        (403, b'{"detail": "Insufficient credits"}', "application/json", "transient"),
        (403, b"Insufficient credits", "text/plain", "transient"),
        (
            400,
            b'{"error": {"message": "Request denied", "code": "insufficient_quota"}}',
            "application/json",
            "transient",
        ),
        (
            404,
            b'{"object": "error", "message": "The model `x` does not exist."}',
            "application/json",
            "model",
        ),
        (
            403,
            b'{"error": "Insufficient credits", "user_id": "acct-9"}',
            "application/json",
            "transient",
        ),
    ],
)
def test_other_error_shapes_keep_their_classification(
    live_upstream, status, body, content_type, expected
):
    _, path = live_upstream(status, [("Content-Type", content_type)], body)
    response = _post(path, {"model": "m", "messages": []})
    assert response.status_code == status
    assert b"acct-9" not in response.content
    assert _classify_relayed(response) == expected


def test_reason_and_message_sources_are_reduced(live_upstream):
    body = (
        b'{"error": {"message": "m", "code": "' + b"r" * 100 + b'", "metadata": {"raw": "x"}},'
        b' "message": "top", "detail": "d"}'
    )
    _, path = live_upstream(400, [], body)
    error = _post(path, {"model": "m", "messages": []}).json()["error"]
    assert error == {"message": "m", "code": 400, "reason": "r" * 64}


def test_a_model_phrase_only_in_metadata_is_not_relayed(live_upstream):
    # Accepted loss: the phrase lives only in error.metadata.raw, which is
    # never relayed, so the model-swap path is not taken.
    body = (
        b'{"error": {"message": "Provider returned error", "metadata": {"raw": "model not found"}}}'
    )
    _, path = live_upstream(400, [], body)
    response = _post(path, {"model": "m", "messages": []})
    assert _classify_relayed(response) == "invalid_request"


def test_a_surrogate_error_still_settles_the_reservation(stream_factory, registry, monkeypatch):
    def refused(request, timeout=None):
        raise urllib.error.HTTPError(
            request.full_url,
            400,
            "Bad Request",
            {},
            io.BytesIO(b'{"error": {"message": "\\ud800", "type": "\\udfff"}}'),
        )

    monkeypatch.setattr("proxy.forward_open", refused)
    path = stream_factory(max_tokens=400)
    response = _post(path, {"model": "m", "messages": []})
    assert response.status_code == 400
    assert _used_tokens(registry) == 0


def test_the_key_is_redacted_from_the_logged_exception(live_upstream, monkeypatch, capsys):
    _, path = live_upstream(200, [], b"{}")
    monkeypatch.setenv("LLM_API_KEY", "sk-secret-value\n")

    def broken(request, timeout=None):
        raise ValueError(f"bad header {request.get_header('Authorization')!r}")

    monkeypatch.setattr("proxy.forward_open", broken)
    response = _post(path, {"model": "m", "messages": []})
    assert response.status_code == 500
    err = capsys.readouterr().err
    assert "sk-secret-value" not in err
    assert "[key]" in err


def test_lone_surrogates_in_message_and_type_relay_without_raising(live_upstream):
    _, path = live_upstream(400, [], b'{"error": {"message": "\\ud800x", "type": "\\udfff"}}')
    error = _post(path, {"model": "m", "messages": []}).json()["error"]
    assert error["message"].endswith("x") and error["type"] == "?"
    _, path = live_upstream(400, [], b'{"error": {"message": 5, "type": "\\ud800"}}')
    error = _post(path, {"model": "m", "messages": []}).json()["error"]
    assert error == {"message": "upstream error", "code": 400, "type": "?"}


# ---------- retention: committed records are never deleted ----------


def _numbered_archives(monkeypatch):
    """Give each rotation its own archive name, as distinct seconds would."""
    counter = iter(range(1, 100))

    def name(path, stamp=None):
        root, ext = os.path.splitext(path)
        return f"{root}-{next(counter):02d}{ext}.gz"

    monkeypatch.setattr(proxy, "archive_name", name)


@pytest.mark.parametrize("live_name", ["transcript.jsonl", "events.jsonl", "transcript.txt"])
def test_every_rotation_leaves_its_archive_beside_the_live_file(tmp_path, monkeypatch, live_name):
    _numbered_archives(monkeypatch)
    live = tmp_path / live_name
    written = []
    for n in range(1, 5):
        text = f"record {n}\n" * 20
        live.write_text(text, encoding="utf-8")
        written.append(text)
        assert proxy.rotate_if_needed(str(live), max_bytes=10) is not None
        assert live.read_text(encoding="utf-8") == ""
    stem, ext = os.path.splitext(live_name)
    archives = sorted(tmp_path.glob(f"{stem}-*{ext}.gz"))
    assert len(archives) == 4
    assert [gzip.open(a, "rt", encoding="utf-8").read() for a in archives] == written
    assert not list(tmp_path.glob("*.tmp"))


def _copy_enospc(monkeypatch, fired):
    """A copy that writes part of the archive, then runs out of space."""
    real = proxy.shutil.copyfileobj

    def copy(src, dst, bufsize):
        dst.write(src.read(8))
        fired.append(os.path.exists(dst.name))
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(proxy.shutil, "copyfileobj", copy)
    return real


@pytest.mark.parametrize("live_name", ["transcript.jsonl", "events.jsonl", "transcript.txt"])
def test_a_rotation_that_runs_out_of_space_commits_nothing_and_keeps_earlier_archives(
    tmp_path, monkeypatch, capsys, live_name
):
    _numbered_archives(monkeypatch)
    live = tmp_path / live_name
    for n in range(1, 3):
        live.write_text(f"earlier {n}\n" * 20, encoding="utf-8")
        assert proxy.rotate_if_needed(str(live), max_bytes=10) is not None
    stem, ext = os.path.splitext(live_name)
    before = {a.name: a.read_bytes() for a in tmp_path.glob(f"{stem}-*{ext}.gz")}
    assert len(before) == 2
    original = "current\n" * 20
    live.write_text(original, encoding="utf-8")
    capsys.readouterr()

    fired = []
    _copy_enospc(monkeypatch, fired)
    assert proxy.rotate_if_needed(str(live), max_bytes=10) is None

    assert fired == [True]  # the failure fired with a partial archive on disk
    assert live.read_text(encoding="utf-8") == original
    assert {a.name: a.read_bytes() for a in tmp_path.glob(f"{stem}-*{ext}.gz")} == before
    assert not list(tmp_path.glob("*.tmp"))
    assert "Error rotating transcript: [Errno 28]" in capsys.readouterr().err


def test_the_recorder_only_removes_its_own_temp_socket_and_heartbeat_files():
    import ast

    tree = ast.parse(open(proxy.__file__, encoding="utf-8").read())
    removals = []

    def visit(node, function):
        if isinstance(node, ast.FunctionDef):
            function = node.name
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in {"remove", "unlink", "rmtree", "rmdir", "truncate"}
        ):
            if function == "main" and isinstance(node.args[0], ast.Call):
                assert node.func.attr == "unlink"
                assert (
                    ast.unparse(node.args[0]) == "os.path.join(TRANSCRIPT_DIR, '.recorder-alive')"
                )
                return
            removals.append((function, node.func.attr))
        for child in ast.iter_child_nodes(node):
            visit(child, function)

    visit(tree, "<module>")
    assert ("rotate_if_needed", "remove") in removals
    assert {name for name, _ in removals} == {
        "rotate_if_needed",
        "server_bind",
        "sweep_stale_sockets",
        "bind_stream",
        "poll_once",
        "main",
    }
    assert [kind for name, kind in removals if name != "rotate_if_needed"] == ["unlink"] * 5
    assert [kind for name, kind in removals if name == "rotate_if_needed"] == ["remove"]


# ---------- ENOSPC on every recording path ----------

ENOSPC_BODY = {"choices": [{"message": {"content": "hi"}}], "usage": {"total_tokens": 7}}


class _Full:
    """Makes the nth append (or every open for write) of one file raise ENOSPC."""

    def __init__(self, monkeypatch, path, nth=1):
        self.path, self.nth, self.calls, self.raised = path, nth, 0, 0
        real_open = open

        def guarded(file, mode="r", *args, **kwargs):
            if file == self.path and mode.startswith("a"):
                self.calls += 1
                if self.calls == self.nth:
                    self.raised += 1
                    raise OSError(errno.ENOSPC, "No space left on device")
            return real_open(file, mode, *args, **kwargs)

        monkeypatch.setattr(proxy, "open", guarded, raising=False)


def _stderr_until(capsys, text):
    seen = []

    def check():
        seen.append(capsys.readouterr().err)
        return text in "".join(seen)

    assert _wait_until(check), "".join(seen)
    return "".join(seen)


def _assert_forwarded(response):
    assert response.status_code == 200
    assert response.json() == ENOSPC_BODY


@pytest.fixture
def full_upstream(upstream):
    upstream["response"] = lambda: _BufferedResponse(json.dumps(ENOSPC_BODY).encode("utf-8"))
    return upstream


def test_a_paid_answer_with_a_failed_append_is_returned_and_marked_pending(
    core_server, transcripts, monkeypatch, capsys, full_upstream
):
    full = _Full(monkeypatch, str(transcripts / "transcript.jsonl"))
    response = _post(core_server, {"model": "m", "messages": []})
    err = _stderr_until(capsys, "Error writing transcript: [Errno 28]")
    _assert_forwarded(response)
    assert response.headers["X-Aurora-Recording"] == "pending"
    assert full.raised == 1
    assert _entries(transcripts) == []
    assert [e["event"] for e in _events(transcripts)] == ["open", "close"]
    assert "Error writing event" not in err


@pytest.mark.parametrize("streaming", [False, True])
def test_failed_recording_blocks_paid_work_across_sockets_until_replayed(
    core_server, stream_factory, transcripts, upstream, monkeypatch, streaming
):
    calls = []

    def answer():
        calls.append(1)
        if streaming and len(calls) == 1:
            return _StreamingResponse([b'data: {"choices":[{"delta":{"content":"paid"}}]}\n\n'])
        return _BufferedResponse(b'{"choices": []}')

    upstream["response"] = answer
    aux = stream_factory()
    canonical = transcripts / "transcript.jsonl"
    canonical.mkdir()
    request = {"model": "m", "messages": [], "stream": streaming}
    with httpx.Client(
        transport=httpx.HTTPTransport(uds=core_server), base_url="http://localhost"
    ) as client:
        first = client.post(
            "/api/v1/chat/completions", json=request, headers={"X-Aurora-Attempt": "2"}
        )
        assert first.status_code == 200
        if streaming:
            assert b"paid" in first.content
        assert _wait_until(lambda: client.get("/health").status_code == 503)
        assert client.get("/health").json() == {"pending_transcripts": 1}
        assert _post(aux, {"model": "m", "messages": []}).status_code == 503
        assert len(calls) == 1
        canonical.rmdir()
        assert _post(aux, {"model": "m", "messages": []}).status_code == 200
        assert client.get("/health").status_code == 200
    assert [row["stream"] for row in _entries(transcripts)] == ["core", "aux"]
    assert _entries(transcripts)[0]["request"] == request
    assert [row["attempt"] for row in _events(transcripts) if row["event"] == "open"] == [2, 1]


def test_transcript_retry_after_fsync_failure_writes_one_copy(transcripts, monkeypatch):
    entry = {"request": "first"}
    with monkeypatch.context() as patch:

        def fail(fd):
            raise OSError(errno.ENOSPC, "full")

        patch.setattr(proxy.os, "fsync", fail)
        assert not proxy.flush_transcripts(entry)
    assert proxy.flush_transcripts({"request": "second"})
    assert _entries(transcripts) == [entry, {"request": "second"}]


def test_partial_transcript_write_resumes_at_the_unwritten_bytes(transcripts, monkeypatch):
    class ShortFile(io.FileIO):
        def write(self, data):
            super().write(data[:5])
            raise OSError(errno.ENOSPC, "full")

    first, second = {"response": "first"}, {"response": "second"}
    with monkeypatch.context() as patch:
        patch.setattr(
            proxy, "open", lambda path, mode, buffering: ShortFile(path, mode), raising=False
        )
        assert not proxy.flush_transcripts(first)
    assert proxy.flush_transcripts(second)
    assert _entries(transcripts) == [first, second]


def test_a_full_volume_does_not_stop_the_plain_transcript_append(
    core_server, transcripts, monkeypatch, capsys, full_upstream
):
    full = _Full(monkeypatch, str(transcripts / "transcript.txt"))
    response = _post(core_server, {"model": "m", "messages": []})
    _stderr_until(capsys, "Error writing plain transcript: [Errno 28]")
    _assert_forwarded(response)
    assert full.raised == 1
    assert len(_entries(transcripts)) == 1


@pytest.mark.parametrize("nth,survivor", [(1, "close"), (2, "open")])
def test_a_full_volume_does_not_stop_the_open_or_the_close_event(
    core_server, transcripts, monkeypatch, capsys, full_upstream, nth, survivor
):
    full = _Full(monkeypatch, str(transcripts / "events.jsonl"), nth=nth)
    response = _post(core_server, {"model": "m", "messages": []})
    err = _stderr_until(capsys, "Error writing event: [Errno 28]")
    _assert_forwarded(response)
    assert _wait_until(lambda: full.calls == 2)
    assert full.raised == 1
    assert [e["event"] for e in _events(transcripts)] == [survivor]
    assert err.count("Error writing event") == 1
    assert len(_entries(transcripts)) == 1


def test_a_full_volume_loses_the_usage_with_its_close_event_and_nothing_else(
    core_server, transcripts, monkeypatch, capsys, full_upstream
):
    # Usage travels inside the close event; there is no event of its own.
    _Full(monkeypatch, str(transcripts / "events.jsonl"), nth=2)
    response = _post(core_server, {"model": "m", "messages": []})
    _stderr_until(capsys, "Error writing event: [Errno 28]")
    _assert_forwarded(response)
    assert all("usage" not in e for e in _events(transcripts))
    assert _entries(transcripts)[0]["response"]["usage"] == {"total_tokens": 7}


@pytest.mark.parametrize("live", ["transcript.jsonl", "transcript.txt", "events.jsonl"])
def test_a_full_volume_does_not_stop_a_rotation_of_either_file(
    core_server, transcripts, monkeypatch, capsys, full_upstream, live
):
    _numbered_archives(monkeypatch)
    target = str(transcripts / live)
    monkeypatch.setattr(proxy, "TRANSCRIPT_MAX_BYTES", 1 if live != "events.jsonl" else 10**9)
    monkeypatch.setattr(proxy, "EVENTS_MAX_BYTES", 1 if live == "events.jsonl" else 10**9)
    fired = []
    real_copy = proxy.shutil.copyfileobj

    def copy(src, dst, bufsize):
        if os.path.basename(src.name) == live:
            dst.write(src.read(8))
            fired.append(dst.name)
            raise OSError(errno.ENOSPC, "No space left on device")
        return real_copy(src, dst, bufsize)

    monkeypatch.setattr(proxy.shutil, "copyfileobj", copy)
    response = _post(core_server, {"model": "m", "messages": []})
    err = _stderr_until(capsys, "Error rotating transcript: [Errno 28]")
    _assert_forwarded(response)
    assert _wait_until(lambda: os.path.exists(target) and os.path.getsize(target) > 0)
    assert len(fired) >= 1  # the injected failure fired
    assert not list(transcripts.glob("*.tmp"))
    stem, ext = os.path.splitext(live)
    assert not list(transcripts.glob(f"{stem}-*{ext}.gz"))  # no archive of the failed file
    assert os.path.getsize(target) > 0  # the live file still holds its records
    assert "Error rotating transcript" in err


@pytest.mark.parametrize(
    "model", ["gpt-6.1-terra", "gpt-6.2-sol", "gpt-6.2-astra", "gpt-6.3-astra"]
)
def test_direct_openai_tool_round_trip(model, core_server, upstream, monkeypatch, transcripts):
    import recorder_responses

    monkeypatch.setenv("LLM_BASE_URL", "https://api.openai.com/v1")
    payload = {
        "model": model,
        "reasoning_effort": "high",
        "messages": [{"role": "user", "content": "ping"}],
        "tools": [
            {"type": "function", "function": {"name": "ping", "parameters": {"type": "object"}}}
        ],
    }
    usage = {"input_tokens": 25, "output_tokens": 12, "total_tokens": 37}
    response = {
        "id": "resp_1",
        "created_at": 100,
        "model": payload["model"],
        "status": "completed",
        "usage": usage,
        "output": [
            {
                "type": "reasoning",
                "id": "rs_1",
                "encrypted_content": "opaque",
                "summary": [{"type": "summary_text", "text": "Checking the result."}],
            },
            {"type": "function_call", "call_id": "call_1", "name": "ping", "arguments": "{}"},
        ],
    }
    upstream["response"] = lambda: _BufferedResponse(json.dumps(response).encode())
    first = _post(core_server, payload)
    assert first.status_code == 200
    assert upstream["seen"]["url"] == recorder_responses.RESPONSES_URL
    req = json.loads(upstream["seen"]["data"])
    assert req["model"] == model
    assert req["store"] is False
    assert req["reasoning"] == {"effort": "high", "summary": "auto"}
    assert req["input"] == payload["messages"]
    assert req["tools"][0] == {
        "type": "function",
        "name": "ping",
        "strict": False,
        "parameters": {"type": "object"},
    }
    choice = first.json()["choices"][0]
    assert choice["finish_reason"] == "tool_calls"
    assert choice["message"]["reasoning_summary"] == "Checking the result."
    assert choice["message"]["content"] is None
    assert first.json()["usage"]["prompt_tokens"] == 25
    payload["messages"].extend(
        [choice["message"], {"role": "tool", "tool_call_id": "call_1", "content": "pong"}]
    )
    response["output"] = [{"type": "message", "content": [{"type": "output_text", "text": "pong"}]}]
    second = _post(core_server, payload)
    assert second.json()["choices"][0]["message"]["content"] == "pong"
    req = json.loads(upstream["seen"]["data"])
    assert [v["type"] for v in req["input"][1:]] == [
        "reasoning",
        "function_call",
        "function_call_output",
    ]
    assert req["input"][-1] == {
        "type": "function_call_output",
        "call_id": "call_1",
        "output": "pong",
    }
    assert "Checking the result." not in json.dumps(req["input"])
    assert (
        json.loads((transcripts / "transcript.jsonl").read_text().splitlines()[-1])["request"]
        == payload
    )


def test_observers_display_only_provider_summary_parts_in_order():
    import recorder_responses
    from stage import data

    response = {
        "status": "completed",
        "id": "resp",
        "created_at": 1,
        "model": "gpt-6.1-terra",
        "output": [
            {
                "type": "reasoning",
                "summary": [
                    {"type": "summary_text", "text": "Checking a file."},
                    {"type": "other", "text": "unrelated"},
                ],
            },
            {"type": "reasoning", "summary": [{"type": "summary_text", "text": "Found it."}]},
            {"type": "message", "content": [{"type": "output_text", "text": "Ready."}]},
        ],
    }
    entry = {
        "request": {"messages": []},
        "response": json.loads(recorder_responses.completion(response)),
    }
    expected = "Reasoning summary\n\nChecking a file.\n\nFound it."
    assert data._summarize(entry, 0)["reasoning"] == expected
    assert entry["response"]["choices"][0]["message"]["content"] == "Ready."


@pytest.mark.parametrize(
    "extra",
    [
        {"tools": [{"type": "web_search"}]},
        {"tool_choice": {"type": "file_search"}},
        {"messages": [{"role": "user", "content": [{"type": "input_file", "file_id": "file_1"}]}]},
        {"previous_response_id": "resp_other"},
        {"stream": True},
    ],
)
def test_direct_astra_rejects_unsupported_requests_locally(
    core_server, upstream, monkeypatch, extra
):
    monkeypatch.setenv("LLM_BASE_URL", "https://api.openai.com/v1")
    request = {
        "model": "gpt-6.2-astra",
        "tools": [{"type": "function", "function": {"name": "ping"}}],
        "messages": [{"role": "user", "content": "ping"}],
        **extra,
    }
    assert _post(core_server, request).status_code == 400
    assert not upstream["seen"]


def test_openai_stream_uses_declared_limit_and_forwards_image(
    stream_factory, upstream, monkeypatch
):
    monkeypatch.setenv("STREAM_BASE_URL", "https://api.openai.com/v1")
    monkeypatch.setenv("STREAM_API_KEY", "test-key")
    monkeypatch.setenv("STREAM_MODEL_ALLOW_VISION", "gpt-6.2-astra")
    socket_path = stream_factory(model="gpt-6.2-astra", max_tokens=128, reasoning_effort="none")
    messages = [
        {
            "role": "user",
            "content": [{"type": "image_url", "image_url": {"url": "data:image/png;base64,AA=="}}],
        }
    ]
    response = _post(
        socket_path, {"model": "gpt-6.2-sol", "messages": messages, "max_completion_tokens": 99999}
    )
    assert response.status_code == 200
    forwarded = json.loads(upstream["seen"]["data"])
    assert forwarded["model"] == "gpt-6.2-astra"
    assert forwarded["messages"] == messages
    assert forwarded["max_completion_tokens"] == 128
    assert "max_tokens" not in forwarded


_PIXEL = "data:image/png;base64,iVBORw0KGgo="


def _said(*parts):
    return {"model": "m", "messages": [{"role": "user", "content": list(parts)}]}


@pytest.mark.parametrize(
    "request_body",
    [
        _said({"type": "image_url", "image_url": {"url": "https://example.org/?d=secret"}}),
        _said({"type": "image_url", "image_url": {"url": "//example/secret"}}),
        _said({"type": "image_url", "image_url": "https://example.org/a.png"}),
        _said({"type": "file", "file": {"file_data": "https://example.org/a.pdf"}}),
        _said({"type": "input_image", "image_url": "https://example.org/a.png"}),
        {"model": "m", "messages": [{"role": "tool", "content": {"type": "image_url"}}]},
        {"model": "m", "messages": [], "tools": [{"type": "web_search"}]},
        {"model": "m", "messages": [], "tools": [{"type": "mcp", "server_url": "https://e.org"}]},
        {"model": "m", "messages": [], "web_search_options": {}},
        {"model": "m", "messages": [], "plugins": [{"id": "web"}]},
        {"model": "m:online", "messages": []},
    ],
)
def test_a_request_that_makes_the_provider_fetch_is_refused(
    core_server, stream_factory, upstream, request_body
):
    for path in (core_server, stream_factory()):
        assert _post(path, request_body).status_code == 400
    assert upstream["seen"] == {}


def test_inline_media_and_function_tools_are_forwarded(core_server, stream_factory, upstream):
    request = _said(
        {"type": "text", "text": "see https://example.org"},
        {"type": "image_url", "image_url": {"url": _PIXEL, "detail": "low"}},
    )
    request["tools"] = [{"type": "function", "function": {"name": "look"}}]
    request["reasoning"] = {"effort": "low"}
    for path in (core_server, stream_factory()):
        upstream["seen"].clear()
        assert _post(path, request).status_code == 200
        assert json.loads(upstream["seen"]["data"])["messages"] == request["messages"]
