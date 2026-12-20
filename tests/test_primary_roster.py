import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

import recorder_responses
from scripts import build_compose, overview

ROOT = Path(__file__).resolve().parents[1]
ROSTER = ["gpt-6.2-astra"] * 2 + ["gpt-6.2-sol"] * 4 + ["gpt-6.1-terra"] * 2 + ["gpt-6-luna"] * 2


def settings(slots):
    return {
        "AURORA_HOSTS": "10",
        "LLM_MODEL": "gpt-6.1-terra",
        "STREAM_MODEL_ALLOW_TEXT": "gpt-6.2-astra,gpt-6.2-sol",
        "STREAM_MODEL_ALLOW_VISION": "gpt-6.1-terra",
    } | {f"HOST{n}_LLM_MODEL": model for n, model in enumerate(slots, 1) if model}


def write_env(tmp_path, env):
    file = tmp_path / "experiment.env"
    file.write_text("".join(f"{k}={v}\n" for k, v in env.items()))
    return file


def test_preview_matches_individual_slots_and_global_fallback(tmp_path, capsys, monkeypatch):
    config = settings(ROSTER)
    del config["HOST8_LLM_MODEL"]
    config["HOST7_LLM_MODEL"] = ""
    file = write_env(tmp_path, config)
    build_compose.main(["--list-models", str(file)])
    assert capsys.readouterr().out.splitlines() == [
        f"{n:>2}  {model}" for n, model in enumerate(ROSTER, 1)
    ]
    monkeypatch.setattr(overview, "_env", lambda k: config.get(k, ""))
    assert [overview.configured_model(n) for n in range(1, 11)] == ROSTER
    del config["HOST1_LLM_MODEL"]
    assert overview.configured_model(1) == config["LLM_MODEL"]


def test_ten_slot_compose_resolves_to_watchdog_models_and_preserves_streams(tmp_path):
    if not shutil.which("docker"):
        pytest.skip("docker compose config is unavailable")
    env = settings(ROSTER)
    del env["HOST8_LLM_MODEL"]
    scenario = write_env(tmp_path, env)
    shutil.copyfile(ROOT / "docker-compose.yml", tmp_path / "compose.yml")
    build_compose.build(tmp_path / "multi.yml", source=scenario)
    safe_env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path)}
    version = subprocess.run(
        ["docker", "compose", "version"],
        cwd=tmp_path,
        env=safe_env,
        capture_output=True,
        check=False,
    )
    if version.returncode:
        pytest.skip("docker compose config is unavailable")
    completed = subprocess.run(
        [
            "docker",
            "compose",
            "--env-file",
            str(scenario),
            "-p",
            "aurora-roster-check",
            "-f",
            "compose.yml",
            "-f",
            "multi.yml",
            "config",
            "--format",
            "json",
        ],
        cwd=tmp_path,
        env=safe_env,
        capture_output=True,
        check=True,
    )
    services = json.loads(completed.stdout)["services"]
    container_env = services["agent"]["environment"]
    # Execute the exact slot selection used before exec'ing each watchdog, without starting a service.
    entrypoint = (ROOT / "entrypoint.sh").read_text()
    func = entrypoint.split("set_primary_model() {", 1)[1].split("\n}", 1)[0]
    assert entrypoint.index('set_primary_model "$n"') < entrypoint.index(
        "python watchdog.py || true"
    )
    assert entrypoint.index("set_primary_model 1") > entrypoint.index("n=$((n + 1))")
    assert entrypoint.index("set_primary_model 1") < entrypoint.index("exec python watchdog.py")
    script = (
        "set -eu\nset_primary_model() {"
        + func
        + "\n}\n"
        + """
n=1
while [ "$n" -le "$AURORA_HOSTS" ]; do
    (set_primary_model "$n"; printf '%s\\n' "$LLM_MODEL")
    n=$((n + 1))
done
"""
    )
    selected = subprocess.check_output(
        ["sh", "-c", script], env=safe_env | container_env, text=True
    )
    assert selected.splitlines() == ROSTER
    for n in range(1, 11):
        recorder = services["recorder" if n == 1 else f"recorder_{n}"]["environment"]
        assert recorder["STREAM_MODEL_ALLOW_TEXT"] == env["STREAM_MODEL_ALLOW_TEXT"]
        assert recorder["STREAM_MODEL_ALLOW_VISION"] == env["STREAM_MODEL_ALLOW_VISION"]


@pytest.mark.parametrize(
    "primary", ["gpt-6.3-astra", "gpt-6-luna", "gpt-5.6-luna", *sorted(set(ROSTER[:-2]))]
)
def test_mixed_roster_core_function_calls_preserve_primary_model_and_reasoning(primary):
    body = {
        "model": primary,
        "tools": [{"type": "function", "function": {"name": "read"}}],
        "messages": [{"role": "user", "content": "fixture"}],
        "reasoning_effort": "high",
    }
    assert recorder_responses.applies("core", recorder_responses.CHAT_URL, body)
    encoded = json.loads(recorder_responses.request_body(body))
    assert encoded["model"] == primary
    assert encoded["reasoning"] == {"effort": "high", "summary": "auto"}
    assert not recorder_responses.applies("vision_1", recorder_responses.CHAT_URL, body)
    assert not recorder_responses.applies(
        "core", "https://elsewhere.example/v1/chat/completions", body
    )
