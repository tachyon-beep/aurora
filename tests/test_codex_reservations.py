import json

import pytest

import recorder_streams as rs


@pytest.fixture
def clock_registry(monkeypatch):
    monkeypatch.setenv("LLM_BACKEND", "codex")
    monkeypatch.setenv("STREAM_MODEL_ALLOW_TEXT", "gpt-6-luna")
    monkeypatch.setenv("STREAM_REASONING_ALLOWANCE", "0")
    monkeypatch.setenv("STREAM_TOKEN_HOURLY_MAX", "100")
    monkeypatch.setenv("STREAM_TOKEN_GLOBAL_HOURLY_MAX", "1000")
    now = [7199.0]
    registry = rs.StreamRegistry(clock=lambda: now[0])
    declarations = {
        name: {"model": "gpt-6-luna", "budget": 10, "token_budget": 100} for name in ("a", "b")
    }
    registry.apply(declarations, {})
    body = json.dumps({"model": "gpt-6-luna", "messages": []}).encode()
    return now, registry, declarations, body


@pytest.mark.parametrize("unknown", [None, True, -1, "0"])
@pytest.mark.parametrize("elapsed", [2, 3601, 7201])
def test_unknown_reservation_survives_hour_and_rolling_expiry(clock_registry, unknown, elapsed):
    now, registry, declarations, body = clock_registry
    _, refusal, ticket = registry.admit("a", body)
    assert refusal is None
    held = registry.state()["shared_tokens"]["used"]
    now[0] += elapsed
    registry.settle("a", ticket, unknown)
    registry.apply({}, {})
    registry.apply(declarations, {})
    state = registry.state()
    assert state["shared_tokens"]["used"] == held
    assert state["streams"]["a"]["tokens"]["used"] == held
    assert state["streams"]["a"]["tokens"]["oldest_expires_in_seconds"] is None
    _, refusal, _ = registry.admit("a", body)
    assert refusal[0] == 429
    assert "next available" not in refusal[1]


@pytest.mark.parametrize("tokens", [0, 14, 10000])
def test_late_known_usage_is_charged_in_settlement_window(clock_registry, tokens):
    now, registry, declarations, body = clock_registry
    _, refusal, ticket = registry.admit("a", body)
    assert refusal is None
    now[0] += 7201
    registry.apply(declarations, {})
    registry.settle("a", ticket, tokens)
    state = registry.state()
    assert state["shared_tokens"]["used"] == tokens
    assert state["streams"]["a"]["tokens"]["used"] == tokens
    now[0] += 3601
    state = registry.state()
    assert state["shared_tokens"]["used"] == 0
    assert state["streams"]["a"]["tokens"]["used"] == 0
    _, refusal, _ = registry.admit("a", body)
    assert refusal is None


def test_settling_one_concurrent_ticket_preserves_other_unknown_ticket(clock_registry):
    now, registry, _, body = clock_registry
    _, refusal, first = registry.admit("a", body)
    assert refusal is None
    _, refusal, second = registry.admit("b", body)
    assert refusal is None
    held = registry.state()["streams"]["b"]["tokens"]["used"]
    now[0] += 7201
    registry.settle("a", first, 14)
    registry.settle("b", second, None)
    assert registry.state()["shared_tokens"]["used"] == held + 14
    _, refusal, _ = registry.admit("b", body)
    assert refusal[0] == 429


def test_cli_readme_describes_pacing_and_restart_limits(clock_registry):
    text = rs.readme_text()
    assert "not a maximum spend" in text
    assert "survive this reset" in text
    assert "recorder restart clears" in text
    assert "max_tokens: unsupported" in text
    assert "Missing or invalid usage" in text


def test_restart_and_separate_recorder_still_have_no_durable_shared_ledger(clock_registry):
    _, registry, declarations, body = clock_registry
    _, refusal, _ = registry.admit("a", body)
    assert refusal is None
    other = rs.StreamRegistry()
    other.apply(declarations, {})
    assert other.state()["shared_tokens"]["used"] == 0
    _, refusal, _ = other.admit("a", body)
    assert refusal is None
