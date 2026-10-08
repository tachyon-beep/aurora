import dataclasses
import json
from pathlib import Path
import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from codex_backend import Backend, BackendError, Config, MODELS, prepare_request, sse_completion
from codex_bridge import disconnected
import proxy


ROOT = Path(__file__).resolve().parent.parent
REQUEST = {"model": "gpt-6-luna", "messages": [{"role": "user", "content": "hello"}]}
FUNCTION = {
    "type": "function",
    "function": {
        "name": "run",
        "parameters": {
            "type": "object",
            "properties": {"command": {"type": "string"}},
            "required": ["command"],
        },
    },
}


def worker(tmp_path, before="", final=None, **settings):
    script = tmp_path / "fake-codex"
    final = final if final is not None else {"content": "hello", "tool_calls": []}
    script.write_text(
        "#!/usr/bin/python3\nimport json, os, sys, time, signal, subprocess\n"
        "request = sys.stdin.buffer.read()\n"
        + before
        + "\n"
        + "print(json.dumps({'type':'thread.started','thread_id':'fake'}))\n"
        + f"print(json.dumps({{'type':'item.completed','item':{{'type':'agent_message','text':{json.dumps(json.dumps(final))}}}}}))\n"
        + "print(json.dumps({'type':'turn.completed','usage':{'input_tokens':10,'cached_input_tokens':3,'output_tokens':4}}))\n"
    )
    script.chmod(0o700)
    auth = tmp_path / "separate-auth"
    auth.mkdir(exist_ok=True)
    config = Config(str(script), str(auth), str(ROOT / "codex_models.json"), **settings)
    return Backend(config)


def assert_empty(backend):
    assert not backend._processes
    assert backend._active.acquire(blocking=False)
    backend._active.release()
    assert backend._admitted.acquire(blocking=False)
    backend._admitted.release()


def test_repeated_requests_use_fresh_processes_workspaces_and_history(tmp_path, monkeypatch):
    capture = tmp_path / "captures"
    monkeypatch.setenv("OPENAI_API_KEY", "test-secret-never-inherit")
    monkeypatch.setenv("CODEX_HOME", "/main-account-must-not-inherit")
    before = f"""
with open({str(capture)!r}, 'a') as f:
    f.write(json.dumps({{'pid':os.getpid(),'cwd':os.getcwd(),'env':dict(os.environ),
                         'fds':len(os.listdir('/proc/self/fd')),'argv':sys.argv,
                         'prompt':request.decode()}})+'\\n')
"""
    backend = worker(tmp_path, before)
    for message in ("first", "second"):
        result = backend.complete({**REQUEST, "messages": [{"role": "user", "content": message}]})
        assert result["choices"][0]["message"]["content"] == "hello"
        assert result["usage"] == {
            "prompt_tokens": 10,
            "completion_tokens": 4,
            "total_tokens": 14,
            "prompt_tokens_details": {"cached_tokens": 3},
        }
    records = [json.loads(line) for line in capture.read_text().splitlines()]
    assert records[0]["pid"] != records[1]["pid"]
    assert records[0]["cwd"] != records[1]["cwd"]
    for record in records:
        assert not Path(record["cwd"]).exists()
        assert "OPENAI_API_KEY" not in record["env"]
        assert record["env"]["CODEX_HOME"] == str(tmp_path / "separate-auth")
        assert record["fds"] <= 5
        assert "--no-daemon" in record["argv"]
        assert "--ignore-user-config" in record["argv"]
        assert "--ignore-rules" in record["argv"]
        assert "--ephemeral" in record["argv"]
        assert "--strict-config" in record["argv"]
        assert "features.shell_tool=false" in record["argv"]
    assert '"content": "first"' in records[0]["prompt"]
    assert '"content": "second"' in records[1]["prompt"]
    assert_empty(backend)


def test_returned_functions_are_validated_data_and_stream_reconstructs(tmp_path):
    backend = worker(
        tmp_path,
        final={"content": None, "tool_calls": [{"name": "run", "arguments": '{"command":"pwd"}'}]},
    )
    result = backend.complete({**REQUEST, "tools": [FUNCTION], "tool_choice": "required"})
    call = result["choices"][0]["message"]["tool_calls"][0]
    assert call["function"] == {"name": "run", "arguments": '{"command":"pwd"}'}
    assert result["choices"][0]["finish_reason"] == "tool_calls"
    frames = sse_completion(result, include_usage=True)
    assert frames[-1] == b"data: [DONE]\n\n"
    reconstructed = proxy.reconstruct_completion(frames)
    assert reconstructed["choices"][0]["message"] == result["choices"][0]["message"]
    assert reconstructed["usage"] == result["usage"]


@pytest.mark.parametrize(
    "call",
    [
        {"name": "not_registered", "arguments": "{}"},
        {"name": "run", "arguments": '{"command":3}'},
        {"name": "run", "arguments": '{"command":"pwd","extra":1}'},
        {"name": "run", "arguments": "{}"},
        {"name": "run", "arguments": '{"command":NaN}'},
    ],
)
def test_bad_function_results_fail_closed(tmp_path, call):
    backend = worker(tmp_path, final={"content": None, "tool_calls": [call]})
    with pytest.raises(BackendError) as error:
        backend.complete({**REQUEST, "tools": [FUNCTION]})
    assert error.value.status == 502
    assert_empty(backend)


@pytest.mark.parametrize(
    "parameters",
    [
        {"max_tokens": 200},
        {"temperature": 0.3},
        {"top_p": 0.9},
        {"seed": 3},
        {"reasoning_effort": "minimal"},
        {"model": "made-up-luna"},
        {"n": 2},
        {"tool_choice": []},
        {"stream": "true"},
        {
            "messages": [
                {
                    "role": "user",
                    "content": [{"type": "image_url", "image_url": {"url": "file:///secret"}}],
                }
            ]
        },
    ],
)
def test_unsupported_request_semantics_rejected_before_spawn(tmp_path, parameters):
    backend = worker(tmp_path)
    with pytest.raises(BackendError) as error:
        backend.complete({**REQUEST, **parameters})
    assert error.value.status == 400
    assert_empty(backend)


def test_remote_schema_references_are_never_resolved():
    bad = {
        "type": "function",
        "function": {
            "name": "read",
            "parameters": {"type": "object", "$ref": "https://example.invalid/schema"},
        },
    }
    with pytest.raises(BackendError):
        prepare_request({**REQUEST, "tools": [bad]}, MODELS)


@pytest.mark.parametrize(
    "before, category",
    [
        ("print('not-json'); sys.exit(0)", "invalid CLI event"),
        (
            "print(json.dumps({'type':'turn.failed','error':{'message':'test-secret'}})); sys.exit(1)",
            "CLI turn failed",
        ),
        (
            "print(json.dumps({'type':'item.started','item':{'type':'command_execution'}})); sys.exit(0)",
            "native CLI tool activity refused",
        ),
        ("sys.exit(0)", "incomplete CLI completion"),
        ("print('x'*5000); sys.stdout.flush()", "CLI event limit"),
        ("sys.stderr.write('test-secret'*5000); sys.stderr.flush()", "CLI output limit"),
    ],
)
def test_failure_output_is_bounded_sanitized_and_reaped(tmp_path, before, category):
    backend = worker(tmp_path, before, output_bytes=4096, line_bytes=1024)
    with pytest.raises(BackendError) as error:
        backend.complete(REQUEST)
    # A stdout flood may cross the whole-output cap before the line cap.
    assert error.value.category == category or (
        category == "CLI event limit" and error.value.category == "CLI output limit"
    )
    assert "test-secret" not in str(error.value)
    assert_empty(backend)


def test_timeout_kills_process_group_including_descendant(tmp_path):
    pid_path = tmp_path / "child-pid"
    before = f"""
child = subprocess.Popen(['/usr/bin/python3','-c','import time; time.sleep(60)'])
open({str(pid_path)!r},'w').write(str(child.pid))
signal.signal(signal.SIGTERM, signal.SIG_IGN)
time.sleep(60)
"""
    backend = worker(tmp_path, before, timeout=0.2)
    with pytest.raises(BackendError) as error:
        backend.complete(REQUEST)
    assert error.value.status == 504
    pid = int(pid_path.read_text())
    status = Path(f"/proc/{pid}/stat")
    assert not status.exists() or status.read_text().split()[2] == "Z"
    assert_empty(backend)


def test_disconnect_and_shutdown_release_capacity(tmp_path):
    backend = worker(tmp_path, "time.sleep(60)")
    cancelled = threading.Event()
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(backend.complete, REQUEST, cancelled.is_set)
        deadline = time.monotonic() + 2
        while not backend._processes and time.monotonic() < deadline:
            time.sleep(0.01)
        cancelled.set()
        with pytest.raises(BackendError) as error:
            future.result(timeout=3)
        assert error.value.status == 499
    assert_empty(backend)
    backend.close()
    with pytest.raises(BackendError) as error:
        backend.complete(REQUEST)
    assert error.value.status == 503


def test_thirty_adjustable_workers_have_bounded_backpressure_and_cleanup(tmp_path):
    backend = worker(tmp_path, "time.sleep(0.5)", concurrency=30, waiting=0, timeout=5)
    barrier = threading.Barrier(30)

    def run():
        barrier.wait(timeout=3)
        return backend.complete(REQUEST)

    with ThreadPoolExecutor(max_workers=30) as pool:
        futures = [pool.submit(run) for _ in range(30)]
        deadline = time.monotonic() + 3
        while len(backend._processes) < 30 and time.monotonic() < deadline:
            time.sleep(0.005)
        assert len(backend._processes) == 30
        with pytest.raises(BackendError) as error:
            backend.complete(REQUEST)
        assert error.value.status == 429
        assert all(f.result(timeout=5)["choices"] for f in futures)
    assert_empty(backend)
    with pytest.raises(ValueError):
        dataclasses.replace(backend.config, concurrency=31)


def test_half_close_is_not_mistaken_for_caller_disconnection():
    left, right = socket.socketpair()
    try:
        right.shutdown(socket.SHUT_WR)
        assert not disconnected(left)
        right.close()
        assert disconnected(left)
    finally:
        left.close()
        right.close()


def test_live_gate_requires_explicit_operator_action(monkeypatch):
    monkeypatch.delenv("CODEX_LIVE_ENABLE", raising=False)
    with pytest.raises(BackendError) as error:
        Config.from_env()
    assert error.value.status == 503
