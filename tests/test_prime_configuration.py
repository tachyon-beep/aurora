from pathlib import Path
import sys
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import build_console_seed  # noqa: E402
import recorder_streams  # noqa: E402
import prepare_prime  # noqa: E402


def test_prime_configuration_precedes_ordinary_dotenv(tmp_path, monkeypatch):
    monkeypatch.delenv("AURORA_PRIME_ENV_FILE", raising=False)
    (tmp_path / ".env").write_text("STREAM_MODEL_ALLOW_TEXT=unrelated/model\n")
    example = tmp_path / "prime.env.example"
    example.write_text("STREAM_MODEL_ALLOW_TEXT=gpt-6-luna\n")
    assert build_console_seed.source_path(tmp_path) == example
    operator = tmp_path / "prime.env"
    operator.write_text("STREAM_MODEL_ALLOW_TEXT=gpt-5.6-terra\n")
    assert build_console_seed.source_path(tmp_path) == operator


def test_prime_seed_matches_selected_subset_without_unsupported_token_cap(tmp_path, monkeypatch):
    source = tmp_path / "prime.env"
    source.write_text(
        "LLM_BACKEND=codex\n"
        "STREAM_MODEL_ALLOW_TEXT=gpt-5.6-terra,gpt-6-luna\n"
        "STREAM_MODEL_ALLOW_VISION=\n"
    )
    seed = build_console_seed.build(dest=tmp_path / "seed.json", source=source)
    monkeypatch.setenv("LLM_BACKEND", "codex")
    monkeypatch.setenv("OPENROUTER_API_KEY", "")
    monkeypatch.setenv("STREAM_MODEL_ALLOW_TEXT", "gpt-5.6-terra,gpt-6-luna")
    monkeypatch.setenv("STREAM_MODEL_ALLOW_VISION", "")
    accepted, rejected = recorder_streams.evaluate_console(seed["streams"], True)
    assert not rejected
    assert {v["model"] for v in accepted.values()} == {"gpt-5.6-terra", "gpt-6-luna"}
    assert all("max_tokens" not in v for v in accepted.values())


@pytest.mark.parametrize("assignment", ["", "STREAM_MODEL_ALLOW_TEXT=\n"])
def test_empty_prime_allow_list_remains_empty_in_seed_and_overlay(tmp_path, assignment):
    source = tmp_path / "prime.env"
    source.write_text("LLM_BACKEND=codex\n" + assignment)
    seed = build_console_seed.build(dest=tmp_path / "seed.json", source=source)
    assert seed["streams"] == {}
    assert "STREAM_MODEL_ALLOW_TEXT: ${STREAM_MODEL_ALLOW_TEXT:-}\n" in prepare_prime.overlay(1)
