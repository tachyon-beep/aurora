"""Window accounting for opaque reasoning and the recorder's wire limit."""

import json
from types import SimpleNamespace

import httpx
import pytest
from openai import OpenAI

import agent
import chassis


def _call(key, size=12_000):
    return {
        "role": "assistant",
        "content": "",
        "aurora_reasoning": [{"id": "opaque", "encrypted_content": "a" * size}],
        "tool_calls": [
            {"id": key, "type": "function", "function": {"name": "look", "arguments": "{}"}}
        ],
    }


def _result(key, text="ok"):
    return {"role": "tool", "name": "look", "content": text, "tool_call_id": key}


def _execute(history, replies, description="Read a file."):
    bodies = []

    def upstream(request):
        bodies.append(request.content)
        reply = replies.pop(0)
        if reply == "invalid":
            return httpx.Response(400, json={"error": {"message": "Invalid input"}})
        message, usage = reply
        return httpx.Response(
            200,
            json={
                "id": "test",
                "created": 1,
                "model": "fixture",
                "object": "chat.completion",
                "choices": [
                    {
                        "index": 0,
                        "message": message,
                        "finish_reason": "tool_calls" if message.get("tool_calls") else "stop",
                    }
                ],
                "usage": usage,
            },
        )

    tools = SimpleNamespace(
        schemas=[{"type": "function", "function": {"name": "look", "description": description}}],
        tools={"look": lambda: "ok"},
    )
    with OpenAI(
        api_key="local",
        http_client=httpx.Client(transport=httpx.MockTransport(upstream)),
        max_retries=0,
    ) as client:
        chassis.run_agent_loop(client, "fixture", history, tools, max_turns=len(replies))
    return bodies


FINAL = ({"role": "assistant", "content": "ready"}, None)


def test_known_reasoning_counts_preserve_history_across_tool_calls_and_resume(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("CONTEXT_WINDOW_TOKENS", "300")
    history = [{"role": "user", "content": "go"}, {"role": "assistant", "content": "earlier"}]
    call = _call("key")
    usage = {"completion_tokens": 75, "completion_tokens_details": {"reasoning_tokens": 60}}
    _, second = _execute(history, [(call, usage), FINAL])
    sent = json.loads(second)["messages"]
    assert sent == [*history[:2], call, _result("key")]
    saved = tmp_path / "session.json"
    chassis.save_session(history, saved)
    restored = json.loads(saved.read_text())
    restored.append({"role": "user", "content": "Next"})
    resumed = _execute(restored, [FINAL])
    assert json.loads(resumed[0])["messages"][:4] == sent
    assert json.loads(resumed[0])["messages"][-1]["content"] == "Next"


@pytest.mark.parametrize(
    "usage",
    [
        None,
        {},
        {"completion_tokens_details": None},
        *[
            {"completion_tokens": 50, "completion_tokens_details": {"reasoning_tokens": n}}
            for n in (-1, None, 12.5, "unknown", 51)
        ],
    ],
)
def test_missing_or_invalid_usage_keeps_conservative_estimate(usage, monkeypatch):
    monkeypatch.setenv("CONTEXT_WINDOW_TOKENS", "300")
    call = _call("a")
    history = [{"role": "user", "content": "go"}, {"role": "assistant", "content": "earlier"}]
    _, second = _execute(history, [(call, usage), FINAL])
    head, *kept = json.loads(second)["messages"]
    assert head["content"] == "go" + chassis.REMOVED_LINE
    assert kept[0] == call
    assert [m["tool_call_id"] for m in kept[1:]] == ["a"]
    assert history[-2]["content"].startswith("ok\n\n[context: ")


def test_compact_and_window_use_the_same_count_for_encrypted_reasoning(monkeypatch):
    call = _call("a")
    history = [
        {"role": "user", "content": "go"},
        call | {"aurora_reasoning_tokens": 60},
        _result("a"),
    ]
    bare = [{k: v for k, v in m.items() if not k.startswith("aurora_reasoning")} for m in history]
    expected = len(json.dumps(bare)) // 4 + 60
    monkeypatch.setattr(agent, "conversation_history", history)
    monkeypatch.setenv("CONTEXT_WINDOW_TOKENS", "1000")
    assert f"{expected} of 1000" in agent.context()
    assert chassis._estimate_tokens(history) == expected
    assert chassis.clip_to_window(history, expected) == history
    assert "Moved 0 messages" in agent.compact("")
    assert history[1]["aurora_reasoning"] == call["aurora_reasoning"]


def test_byte_limit_keeps_pinned_messages_and_latest_pair_on_initial_and_retry(monkeypatch):
    monkeypatch.setenv("CONTEXT_WINDOW_TOKENS", "120000")
    monkeypatch.setenv("LLM_SOCKET_PATH", "/fixture.sock")
    monkeypatch.setenv("REASONING_EFFORT", "high")
    head = [{"role": "system", "content": "safe"}, {"role": "user", "content": "go"}]
    call = _call("call", 1_100_000)
    history = [
        *head,
        _call("first", 1_100_000) | {"aurora_reasoning_tokens": 2},
        _result("first"),
        call | {"aurora_reasoning_tokens": 3},
        _result("call"),
    ]
    bodies = _execute(history, ["invalid", FINAL], description="⚓" * 10_000)
    assert len(bodies) == 2
    for body in bodies:
        assert len(body) <= 2_097_152
        assert json.loads(body)["messages"] == [*head, call, _result("call")]


@pytest.mark.parametrize("token_budget", ["120000", "0"])
def test_latest_batch_respects_utf8_body_limit_including_tools_and_json_escapes(
    monkeypatch, token_budget
):
    monkeypatch.setenv("CONTEXT_WINDOW_TOKENS", token_budget)
    monkeypatch.setenv("LLM_SOCKET_PATH", "/fixture.sock")
    call = _call("call", 1_100_000)
    call["tool_calls"].extend(_call("other")["tool_calls"])
    first = _result("call", '🌷"\n' * 160_000)
    last = _result("other", "ok")
    history = [
        {"role": "user", "content": "go"},
        call | {"aurora_reasoning_tokens": 3},
        first,
        last,
    ]
    (body,) = _execute(history, [FINAL], description="⚓" * 80_000)
    assert len(body) <= 2_097_152
    sent = json.loads(body)["messages"]
    assert sent[:2] == [history[0], call]
    assert sent[-1] == last
    assert sent[2]["tool_call_id"] == "call"
    assert sent[2]["content"].endswith("[tool output truncated]")
    assert len(sent[2]["content"]) > 100_000
    assert not first["content"].endswith("[tool output truncated]")


def test_impossible_request_is_never_sent_to_the_recorder(monkeypatch):
    monkeypatch.setenv("LLM_SOCKET_PATH", "/fixture.sock")
    history = [{"role": "user", "content": "go"}]
    with pytest.raises(chassis.UnrecoverableRequestError):
        _execute(history, [FINAL], description="x" * 2_097_152)


@pytest.mark.parametrize("constrain", ["tokens", "bytes"])
def test_large_repeated_outputs_count_once_and_never_lose_their_reference(monkeypatch, constrain):
    monkeypatch.setenv("CONTEXT_WINDOW_TOKENS", "2000" if constrain == "tokens" else "0")
    monkeypatch.setenv("CONTEXT_WINDOW_EVICTION_TOKENS", "0")
    monkeypatch.setenv("LLM_SOCKET_PATH", "/fixture.sock")
    monkeypatch.setenv("REQUEST_MAX_BYTES", "8000" if constrain == "bytes" else "2097152")
    text = "a" * 4100
    pinned = [{"role": "user", "content": "go"}]
    retained = [{"role": "assistant", "content": "earlier observation"}]
    for k in range(4):
        retained += [_call(str(k), 40), _result(str(k), text)]
    history = [*pinned, _call("old", 40), _result("old", text)]
    history += [{"role": "assistant", "content": "b" * 20_000}, *retained]
    (body,) = _execute(history, [FINAL])
    sent = json.loads(body)["messages"]
    moved = chassis.REMOVED_LINE if constrain == "tokens" else ""
    assert sent[0]["content"] == "go" + moved
    results = [m for m in sent if m["role"] == "tool"]
    assert [m["tool_call_id"] for m in results][-3:] == ["1", "2", "3"]
    assert results[0]["content"] == text
    assert all("look result #1" in result["content"] for result in results[1:])
    assert len(body) <= 8000
    assert chassis._estimate_tokens(sent) <= 2000
    assert all(m["content"] == text for m in history if m["role"] == "tool")


def test_current_tool_group_with_indistinguishable_truncated_results_keeps_both_outputs(
    monkeypatch,
):
    monkeypatch.setenv("CONTEXT_WINDOW_TOKENS", "200")
    first = _call("call", 35)
    first["tool_calls"].extend(_call("other")["tool_calls"])
    history = [first, _result("call", "a" * 5000 + "x"), _result("other", "a" * 5000 + "y")]
    (body,) = _execute(history, [FINAL])
    sent = json.loads(body)["messages"]
    assert [r["tool_call_id"] for r in sent[1:]] == ["call", "other"]
    assert all(r["content"].endswith("[tool output truncated]") for r in sent[1:])


def test_compact_charges_one_copy_for_repeated_results(monkeypatch):
    text = "r" * 3000
    history = [_call("a", 10), _result("a", text), _call("b", 10), _result("b", text)]
    monkeypatch.setattr(agent, "conversation_history", history)
    monkeypatch.setenv("CONTEXT_WINDOW_TOKENS", "5000")
    used = len(json.dumps(chassis.condense_duplicate_tool_results(history))) // 4
    assert f"{used} of 5000" in agent.context()
    assert "Moved 0 messages" in agent.compact("")
    assert history[-1]["content"] == text


def test_default_eviction_advances_by_quarters_and_respects_explicit_override(monkeypatch):
    history = [{"role": "assistant", "content": str(i) + "a" * 350} for i in range(85)]
    monkeypatch.delenv("CONTEXT_WINDOW_EVICTION_TOKENS", raising=False)
    default = chassis.clip_to_window(history, 8000)
    assert default == chassis.clip_to_window(history, 8000, 2000)
    monkeypatch.setenv("CONTEXT_WINDOW_EVICTION_TOKENS", "1000")
    configured = chassis.clip_to_window(history, 8000)
    assert configured == chassis.clip_to_window(history, 8000, 1000)
    assert configured != default


def test_compact_preserves_the_active_batch_even_when_it_exceeds_the_discard_target(monkeypatch):
    prompt = {"role": "user", "content": "go"}
    call = _call("a")
    call["tool_calls"].extend(_call("compact")["tool_calls"])
    first = _result("a", "new observation" * 1000)
    history = [prompt, {"role": "assistant", "content": "old"}, call, first]
    monkeypatch.setattr(agent, "conversation_history", history)
    monkeypatch.setenv("CONTEXT_WINDOW_TOKENS", "1000")
    assert "Moved 1 messages" in agent.compact("")
    assert history == [{**prompt, "content": "go" + chassis.REMOVED_LINE}, call, first]
    assert history[-1] is first and history[-1]["content"] == "new observation" * 1000
