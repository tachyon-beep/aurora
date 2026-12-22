import http.server
import json
import os
import shutil
import socketserver
import subprocess
import sys
import threading
import time
from pathlib import Path

import httpx
import pytest

import chassis
import recorder_local
from scripts import build_compose, build_console_seed, local_episode

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def original(tmp_path):
    source = tmp_path / ".env"
    source.write_text(
        f"COMPOSE_PROJECT_NAME=saltmere-test\nAURORA_VOLUMES_DIR={tmp_path}/old\n"
        f"AURORA_ASSETS_DIR={tmp_path}/assets\nAURORA_SECRET_DIR={tmp_path}/private\n"
        f"AURORA_EDGE_DATA={tmp_path}/edge\nOBSERVER_LAN_IP=192.168.1.240\n"
        "AURORA_HOSTS=4\nAURORA_COLLECTION=saltmere\nHOST1_LLM_MODEL=fable\n"
        "HOST2_LLM_MODEL=opus\nLLM_API_KEY=old-provider\n"
        "STREAM_API_KEY=old-stream\nSTREAM_MODEL_ALLOW_TEXT=other\n"
        "SENSE_FEEDS=catalog\n"
        "REVIEW_BIOGRAPHIES=literal\n"
    )
    source.chmod(0o600)
    return source


@pytest.mark.parametrize(
    ("model", "profile", "capacity"),
    [
        ("bolt", "balanced", 98304),
        ("bolt", "speed", 65536),
        ("bolt", "long", 262144),
        ("qwen", "balanced", 131072),
        ("qwen", "speed", 65536),
        ("qwen", "long", 196608),
        ("qwen4", "balanced", 262144),
        ("qwen4", "speed", 131072),
        ("qwen4", "long", 393216),
        ("qwen-ft", "balanced", 262144),
        ("qwen-ft", "speed", 131072),
        ("qwen-ft", "long", 393216),
        ("muse", "balanced", 262144),
        ("muse", "long", 524288),
    ],
)
def test_local_model_profile(original, model, profile, capacity):
    target = original.parent / "aurora-test"
    content = local_episode.settings(original, target, model, profile)
    assert "old-provider" not in content and "old-stream" not in content
    assert "HOST2_" not in content and "saltmere" not in content
    original.write_text(content)

    def get(key):
        return build_console_seed.env_value(key, original)

    assert get("LLM_MODEL") == model
    assert get("AURORA_LOCAL_PROFILE") == profile
    assert get("AURORA_HOSTS") == "1"
    assert get("SENSE_FEEDS") == "catalog"
    assert get("REVIEW_BIOGRAPHIES") == "literal"
    assert get("OBSERVER_LAN_IP") == "192.168.1.240"
    assert int(get("CONTEXT_WINDOW_TOKENS")) == capacity * 3 // 4
    assert build_compose.host_count(original) == 1
    assert build_console_seed.build(target.with_suffix(".json"), original) == {
        "enable_streams": False,
        "streams": {},
    }


def test_reversible_switch_keeps_original_profile_and_uses_distinct_runs(original, monkeypatch):
    previous = original.read_bytes()
    created = []
    monkeypatch.setattr(local_episode, "require_down", lambda: None)
    monkeypatch.setattr(local_episode, "provision", created.append)
    monkeypatch.setattr(local_episode, "generate", lambda: None)
    local_episode.configure(original, "bolt", "balanced")
    local_episode.configure(original, "qwen", "speed")
    assert len(set(created)) == 2
    assert build_console_seed.env_value("LLM_MODEL", original) == "qwen"
    assert original.stat().st_mode & 0o777 == 0o600
    assert (original.parent / ".env.pre-local").stat().st_mode & 0o777 == 0o600
    local_episode.restore(original)
    assert original.read_bytes() == previous
    assert not (original.parent / ".env.pre-local").exists()


def test_switch_refuses_running_projects_and_preexisting_backups(original, monkeypatch):
    previous = original.read_bytes()
    monkeypatch.setattr(subprocess, "check_output", lambda *a, **kw: b"running")
    with pytest.raises(SystemExit, match="compose down"):
        local_episode.configure(original, "bolt", "long")
    saved = original.with_name(".env.pre-local")
    assert not saved.exists()
    saved.write_bytes(b"older")
    monkeypatch.setattr(local_episode, "require_down", lambda: None)
    with pytest.raises(SystemExit, match="overwritten"):
        local_episode.configure(original, "qwen", "speed")
    assert original.read_bytes() == previous
    assert saved.read_bytes() == b"older"


def test_invalid_config_restores_the_previous_generated_files(original, monkeypatch):
    previous = original.read_bytes()
    generated = []

    def generate():
        generated.append(build_compose.host_count(original))
        if len(generated) == 1:
            raise RuntimeError("invalid config")

    monkeypatch.setattr(local_episode, "require_down", lambda: None)
    monkeypatch.setattr(local_episode, "provision", lambda run: None)
    monkeypatch.setattr(local_episode, "generate", generate)
    with pytest.raises(RuntimeError, match="invalid config"):
        local_episode.configure(original, "bolt", "balanced")
    assert generated == [1, 4]
    assert original.read_bytes() == previous
    assert original.stat().st_mode & 0o777 == 0o600
    assert not original.with_name(".env.pre-local").exists()


def test_failed_rollback_never_discards_the_original(original, monkeypatch):
    previous = original.read_bytes()
    monkeypatch.setattr(local_episode, "require_down", lambda: None)
    monkeypatch.setattr(local_episode, "provision", lambda run: None)

    def fail_generation():
        def fail_replace(source, dest):
            raise OSError("could not restore")

        monkeypatch.setattr(os, "replace", fail_replace)
        raise RuntimeError("invalid config")

    monkeypatch.setattr(local_episode, "generate", fail_generation)
    with pytest.raises(OSError, match="could not restore"):
        local_episode.configure(original, "bolt", "long")
    saved = original.with_name(".env.pre-local")
    assert saved.read_bytes() == previous
    assert list(original.parent.glob(".env.*")) == [saved]


def test_serve_selects_the_profile_and_private_endpoint(original, monkeypatch):
    run = original.parent / "new"
    (run / "model").mkdir(parents=True)
    original.write_text(local_episode.settings(original, run, "qwen", "long"))
    launcher = original.parent / "start.sh"
    launcher.write_text("#!/bin/sh\n")
    with pytest.raises(SystemExit, match="AURORA_MODEL_SOCKET"):
        local_episode.serve(original, launcher)
    launcher.write_text('#!/bin/sh\necho "$AURORA_MODEL_SOCKET"\n')
    launcher.chmod(0o700)
    monkeypatch.setenv("CTX_SIZE", "100")
    monkeypatch.setenv("AURORA_MODEL_SOCKET", "/other/llama.sock")
    calls = []
    monkeypatch.setattr(os, "execve", lambda *args: calls.append(args))
    local_episode.serve(original, launcher)
    [(executable, args, env)] = calls
    assert executable == launcher
    assert args == [str(launcher), "qwen", "long"]
    assert env["AURORA_MODEL_SOCKET"] == str(run / "model/llama.sock")
    assert env["CTX_SIZE"] == "196608"
    original.write_text(original.read_text().replace("PROFILE=long", "PROFILE=unknown"))
    with pytest.raises(SystemExit, match="Unknown local model or profile"):
        local_episode.serve(original, launcher)


def test_local_compose_isolates_the_model_and_keeps_astra(original):
    if not shutil.which("docker"):
        pytest.skip("docker compose is unavailable")
    original.write_text(local_episode.settings(original, original.parent / "new", "qwen", "speed"))
    env = {
        "PATH": os.environ["PATH"],
        "LLM_API_KEY": "leftover",
        "OPENROUTER_API_KEY": "leftover",
        "STREAM_API_KEY": "leftover",
        "HOST1_LLM_MODEL": "stale",
        "AURORA_COLLECTION": "saltmere",
    }
    data = subprocess.check_output(
        ["docker", "compose", "--env-file", original, "config", "--format", "json"],
        cwd=ROOT,
        env=env,
    )
    services = json.loads(data)["services"]
    assert set(services) == {
        "agent",
        "recorder",
        "gateway",
        "observer",
        "reviewer",
        "diode",
        "diode_net",
        "sense",
        "video",
    }
    agent = services["agent"]
    recorder = services["recorder"]
    for service in [agent, recorder]:
        assert service["network_mode"] == "none"
        assert not service.get("networks") and not service.get("ports")
        assert "leftover" not in json.dumps(service)
        assert all(v["target"] != "/llm/console" for v in service["volumes"])
    assert agent["environment"]["LLM_MODEL"] == "qwen"
    assert "saltmere" not in json.dumps(agent)
    assert "HOST2_" not in json.dumps(agent)
    assert agent["build"]["args"]["AURORA_SOLO"] == "1"
    assert services["observer"]["environment"]["HOST1_LLM_MODEL"] == "qwen"
    assert services["observer"]["environment"]["AURORA_SOLO"] == "1"
    assert services["reviewer"]["environment"]["AURORA_HOSTS"] == "1"
    assert [s["source"] for s in services["reviewer"]["secrets"]] == ["review_key"]
    assert recorder["environment"]["AURORA_LOCAL_MODEL"] == "qwen"
    assert not recorder.get("dns") and not recorder.get("extra_hosts")
    assert not any(v["target"] == "/run/llama" for v in agent["volumes"])
    socket = next(v for v in recorder["volumes"] if v["target"] == "/run/llama")
    assert socket["read_only"] and not socket["bind"].get("create_host_path")
    private = {v["target"]: v for v in recorder["volumes"] if v["target"].endswith("_call")}
    assert set(private) == {"/diode_call", "/video_call"}
    assert all(v["read_only"] for v in private.values())
    assert {v["target"] for v in agent["volumes"]} == {
        "/state",
        "/pump",
        "/build",
        "/llm/sock",
        "/telemetry",
        "/books",
        "/corpus",
        "/vendor",
        "/sense",
    }


def test_solo_client_waits_longer_than_the_recorder(tmp_path, monkeypatch):
    path = tmp_path / "core.sock"
    path.touch()
    monkeypatch.setenv("LLM_SOCKET_PATH", str(path))
    monkeypatch.setenv("LLM_MODEL", "bolt")
    monkeypatch.setenv("LLM_BASE_URL", "http://localhost/api/v1")
    monkeypatch.setenv("AURORA_SOLO", "1")
    client, model = chassis.build_client()
    with client:
        assert model == "bolt"
        assert client.timeout > recorder_local.TIMEOUT


@pytest.mark.parametrize(
    "part",
    [
        {"type": "text", "text": "An ordinary URL in text is fine. https://example.org/"},
        {"type": "input_video", "input_video": {"url": "data:video/mp4;base64,YWJj"}},
        {"type": "input_audio", "input_audio": {"data": "YWJj", "format": "wav"}},
    ],
)
def test_local_chat_supports_inline_content(part):
    data = {"model": "qwen", "messages": [{"role": "user", "content": [part]}]}
    assert json.loads(recorder_local.request_body(data)) == data


def test_local_chat_rejects_alternate_inputs():
    with pytest.raises(ValueError):
        recorder_local.request_body({"model": "qwen", "messages": [], "prompt": "other"})


class LocalStub(http.server.BaseHTTPRequestHandler):
    def address_string(self):
        return "unix"

    def send_json(self, data, status=200):
        body = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/health":
            if self.server.ready:
                self.send_json({"status": "ok"})
            else:
                self.send_json({"error": {"message": "model loading"}}, 503)
                self.server.loading_seen.set()
            return
        if self.path == "/props":
            self.send_json({"default_generation_settings": {"n_ctx": self.server.context}})
            return
        assert self.path == "/v1/models"
        self.send_json({"data": [{"id": self.server.alias}]})
        self.server.alias_seen.set()

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.calls.append((self.path, self.headers.get("authorization"), body))
        if self.server.refuse:
            self.send_json({"error": {"message": "server busy"}}, 503)
            return
        self.send_json({"choices": [{"message": {"role": "assistant", "content": "Ready."}}]})


@pytest.fixture
def local_stub(tmp_path):
    with socketserver.UnixStreamServer(str(tmp_path / "model.sock"), LocalStub) as stub:
        stub.alias = "bolt"
        stub.context = 131072
        stub.ready = False
        stub.loading_seen = threading.Event()
        stub.alias_seen = threading.Event()
        stub.refuse = False
        stub.calls = []
        server = threading.Thread(target=stub.serve_forever, daemon=True)
        server.start()
        try:
            yield stub
        finally:
            stub.shutdown()
            server.join()


@pytest.mark.parametrize(
    "context, window, expected",
    [(131072, 98304, True), (98304, 98304, False), (4096, 0, True), (None, 98304, False)],
)
def test_the_recorder_waits_for_a_context_that_fits_the_window(
    tmp_path, local_stub, monkeypatch, context, window, expected
):
    import proxy
    import recorder_local

    local_stub.ready, local_stub.context = True, context
    monkeypatch.setattr(recorder_local, "SOCKET_PATH", str(tmp_path / "model.sock"))
    assert recorder_local.ready(proxy._LOCAL_OPENER, "bolt", window) is expected


def test_configure_names_the_profiles_of_the_chosen_model(tmp_path):
    with pytest.raises(SystemExit, match="muse has no speed profile. Choose from balanced, long."):
        local_episode.configure(tmp_path / ".env", "muse", "speed")


def test_the_recorder_accepts_exactly_the_models_that_can_be_configured():
    assert set(recorder_local.MODELS) == set(local_episode.CONTEXTS)


def test_local_recorder_waits_for_matching_alias_and_ignores_console(tmp_path, local_stub):
    sock = tmp_path / "sockets"
    sock.mkdir()
    core = sock / "core.sock"
    console = tmp_path / "console.json"
    console.write_text('{"enable_streams":true,"streams":{"friend":{"model":"bolt"}}}')
    env = {
        "AURORA_LOCAL_MODEL": "bolt",
        "AURORA_LOCAL_SOCKET": str(tmp_path / "model.sock"),
        "TRANSCRIPT_DIR": str(tmp_path),
        "LLM_SOCKET_PATH": str(core),
        "LLM_CONSOLE_FILE": str(console),
        "STREAM_MODEL_ALLOW_TEXT": "bolt",
        "STREAM_API_KEY": "ignored",
        "LLM_API_KEY": "ignored",
        "LLM_BASE_URL": "http://127.0.0.1:1",
        "HTTP_PROXY": "http://127.0.0.1:1",
    }
    with subprocess.Popen([sys.executable, "-B", ROOT / "proxy.py"], env=env) as proc:
        try:
            assert local_stub.loading_seen.wait(timeout=30)
            assert not local_stub.alias_seen.is_set() and not core.exists()
            local_stub.alias = "qwen"
            local_stub.ready = True
            assert local_stub.alias_seen.wait(timeout=30)
            assert not core.exists()
            local_stub.alias = "bolt"
            start = time.monotonic()
            while not core.exists() and time.monotonic() - start < 30:
                assert proc.poll() is None
                time.sleep(0.02)
            assert list(sock.iterdir()) == [core]
            with httpx.Client(
                transport=httpx.HTTPTransport(uds=str(core)), base_url="http://localhost"
            ) as client:
                endpoint = "/api/v1/chat/completions"
                body = {"model": "bolt", "messages": [{"role": "user", "content": "Begin."}]}
                assert client.post(endpoint, json=body | {"model": "qwen"}).status_code == 400
                result = client.post(endpoint, json=body, headers={"Authorization": "Bearer test"})
                assert result.json()["choices"][0]["message"]["content"] == "Ready."
                assert local_stub.calls == [("/v1/chat/completions", None, body)]
                for part in [
                    {"type": "image_url", "image_url": {"url": "https://example.org/image"}},
                    {"type": "input_video", "input_video": {"url": "file:///video"}},
                    {"type": "input_audio", "input_audio": {"data": "https://example.org/sound"}},
                    {"type": "unknown"},
                ]:
                    content = [{"role": "user", "content": [part]}]
                    assert (
                        client.post(endpoint, json=body | {"messages": content}).status_code == 400
                    )
                local_stub.alias = "qwen"
                assert client.post(endpoint, json=body).status_code == 503
                assert len(local_stub.calls) == 1
                local_stub.alias = "bolt"
                local_stub.ready = False
                assert client.post(endpoint, json=body).status_code == 503
                assert len(local_stub.calls) == 1
                local_stub.ready = True
                image = {"type": "image_url", "image_url": {"url": "data:image/png;base64,YWJj"}}
                vision = body | {"messages": [{"role": "user", "content": [image]}]}
                assert client.post(endpoint, json=vision).status_code == 200
                assert local_stub.calls[-1] == ("/v1/chat/completions", None, vision)
                local_stub.refuse = True
                assert client.post(endpoint, json=body).status_code == 503
        finally:
            proc.terminate()
            proc.wait(timeout=30)
    transcript = tmp_path / "agent_life_transcript.jsonl"
    assert all(json.loads(line)["stream"] == "core" for line in transcript.read_text().splitlines())


def test_qwen_profile_routes_core_and_three_astra_nodes(monkeypatch):
    import proxy
    import recorder_streams

    monkeypatch.setattr(proxy, "LOCAL_MODEL", "qwen")
    monkeypatch.setenv("STREAM_BASE_URL", "https://api.openai.com/v1")
    monkeypatch.setenv("STREAM_API_KEY", "stream-test")
    monkeypatch.setenv("STREAM_MODEL_ALLOW_VISION", "gpt-6.3-astra")
    console = json.loads((ROOT / "qwen-astra-console.json").read_text())
    nodes, rejected = recorder_streams.evaluate_console(
        console["streams"], console["enable_streams"]
    )
    assert not rejected
    assert set(nodes) == {"text_1", "text_2", "vision_1"}
    assert proxy.upstream_for("core") == ("http://localhost/v1/chat/completions", "")
    for name, settings in nodes.items():
        assert settings["model"] == "gpt-6.3-astra"
        assert settings["reasoning_effort"] == "medium"
        assert proxy.upstream_for(name) == (
            "https://api.openai.com/v1/chat/completions",
            "stream-test",
        )
