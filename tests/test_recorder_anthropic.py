"""Messages integration fixtures never call a model provider."""

import copy
import json

import pytest

import agent
import chassis
import proxy
import recorder_anthropic as native

MODELS = ("claude-fable-5-2", "claude-opus-5-5", "claude-sonnet-5-5")


def request(model=MODELS[0]):
    return {
        "model": model,
        "messages": [{"role": "system", "content": "A"}, {"role": "user", "content": "Start"}],
        "tools": [{"type": "function", "function": {"name": "ping", "description": "Ping"}}],
        "tool_choice": "auto",
    }


def response(stop="tool_use"):
    return {
        "id": "msg_1",
        "type": "message",
        "role": "assistant",
        "model": MODELS[0],
        "content": [
            {"type": "thinking", "thinking": "", "signature": "opaque"},
            {"type": "text", "text": "One."},
            {"type": "tool_use", "id": "toolu_1", "name": "ping", "input": {"n": 1}},
            {"type": "text", "text": "Two."},
            {"type": "tool_use", "id": "toolu_2", "name": "ping", "input": {"n": 2}},
        ],
        "stop_reason": stop,
        "usage": {"input_tokens": 200, "output_tokens": 100},
    }


def next_turn(history, body):
    native_reply = response()
    answer = json.loads(native.Turn(body, history).completion(native_reply))
    message = answer["choices"][0]["message"]
    assert "opaque" not in json.dumps(answer)
    assert message["content"] == "One.Two."
    assert [tc["id"] for tc in message["tool_calls"]] == ["toolu_1", "toolu_2"]
    body["messages"].append(message)
    for call in message["tool_calls"]:
        body["messages"].append({"role": "tool", "tool_call_id": call["id"], "content": "ok"})


@pytest.mark.parametrize("model", MODELS)
def test_all_current_slots_preserve_the_actual_opening_and_tools(model):
    opening = agent.build_initial_conversation()
    req = {"model": model, "messages": opening, "tools": agent.tools.schemas, "tool_choice": "auto"}
    sent = json.loads(native.Turn(req, native.History()).body)
    assert sent["system"] == opening[0]["content"]
    assert sent["messages"] == [
        {"role": "user", "content": [{"type": "text", "text": opening[1]["content"]}]}
    ]
    assert sent["model"] == model and sent["max_tokens"] > 0
    assert sent["cache_control"] == {"type": "ephemeral"}
    assert "temperature" not in sent and "output_config" not in sent
    for actual, local in zip(sent["tools"], agent.tools.schemas, strict=True):
        assert actual["name"] == local["function"]["name"]
        assert actual["description"] == local["function"]["description"]
        assert actual["input_schema"] == local["function"]["parameters"]


def test_native_target_is_selected_by_upstream_and_slot_not_a_model_name(monkeypatch):
    monkeypatch.delenv("STREAM_UPSTREAM_URL", raising=False)
    monkeypatch.delenv("HOST_LLM_BASE_URL", raising=False)
    monkeypatch.delenv("HOST_STREAM_BASE_URL", raising=False)
    monkeypatch.setenv("LLM_BASE_URL", native.BASE)
    monkeypatch.setenv("LLM_API_KEY", "first")
    monkeypatch.setenv("STREAM_BASE_URL", "https://example.test/v1")
    monkeypatch.setenv("STREAM_API_KEY", "second")
    assert proxy.upstream_for("core") == (native.URL, "first")
    assert proxy.upstream_for("text_1") == ("https://example.test/v1/chat/completions", "second")
    monkeypatch.setenv("HOST_LLM_BASE_URL", "https://example.test/v1")
    monkeypatch.setenv("HOST_LLM_API_KEY", "third")
    monkeypatch.setenv("HOST_STREAM_BASE_URL", native.BASE)
    monkeypatch.setenv("HOST_STREAM_API_KEY", "fourth")
    assert proxy.upstream_for("core") == ("https://example.test/v1/chat/completions", "third")
    assert proxy.upstream_for("vision_1") == (native.URL, "fourth")


def test_parallel_tool_results_and_signed_provider_order_survive_only_an_unchanged_prefix():
    body, history = request(), native.History()
    next_turn(history, body)
    old = copy.deepcopy(body)
    sent = json.loads(native.Turn(body, history).body)
    assert sent["messages"][1]["content"] == response()["content"]
    assert len(sent["messages"]) == 3
    assert [b["tool_use_id"] for b in sent["messages"][2]["content"]] == ["toolu_1", "toolu_2"]
    assert body == old
    # A different socket or restarted recorder has no hidden response state.
    assert b"opaque" not in native.Turn(body, native.History()).body
    for field in ("system", "user", "assistant", "tool", "model"):
        changed = copy.deepcopy(body)
        if field == "tool":
            changed["tools"][0]["function"]["description"] = "Updated"
        elif field == "model":
            changed["model"] = MODELS[-1]
        else:
            next(m for m in changed["messages"] if m["role"] == field)["content"] += "!"
        new = native.Turn(changed, history).body
        assert b"opaque" not in new
        assert b"toolu_2" in new


def test_repeated_prefix_after_context_trimming_drops_only_invalidated_blocks():
    body, history = request(), native.History()
    next_turn(history, body)
    next_turn(history, body)
    assert native.Turn(body, history).body.count(b"opaque") == 2
    body["messages"][-4]["content"] = "Changed tool result"
    assert native.Turn(body, history).body.count(b"opaque") == 1
    body["messages"] = body["messages"][:2] + body["messages"][-3:]
    body["messages"][2]["tool_calls"][0]["id"] = "toolu_3"
    body["messages"][3]["tool_call_id"] = "toolu_3"
    assert b"opaque" not in native.Turn(body, history).body


def test_history_capacity_limits_replay_without_losing_visible_conversation(monkeypatch):
    body, history = request(), native.History()
    monkeypatch.setattr(native, "MAX_HISTORY_BYTES", 1)
    next_turn(history, body)
    replay = native.Turn(body, history).body
    assert not history.blocks
    assert b"opaque" not in replay and b"toolu_2" in replay


def test_multimodal_input_is_inline_and_limits_can_only_reduce_the_composed_cap():
    body = request()
    body.update(max_tokens=121, max_completion_tokens=999, reasoning_effort="high")
    body["messages"][1]["content"] = [
        {"type": "text", "text": "view"},
        {"type": "image_url", "image_url": {"url": "data:image/png;base64,AA=="}},
    ]
    sent = json.loads(native.Turn(body, native.History()).body)
    assert sent["max_tokens"] == 121 and sent["output_config"] == {"effort": "high"}
    assert sent["messages"][0]["content"][1] == {
        "type": "image",
        "source": {"type": "base64", "media_type": "image/png", "data": "AA=="},
    }
    body["messages"][1]["content"][1]["image_url"]["url"] = "https://example.test/picture"
    with pytest.raises(ValueError):
        native.Turn(body, native.History())


@pytest.mark.parametrize(
    "invalid",
    [
        {"max_tokens": False},
        {"n": 2},
        {"temperature": 0.4},
        {"top_p": 0.8},
        {"tool_choice": "required"},
        {"reasoning_effort": "none"},
        {"tools": [{"type": "web_search"}]},
        {"messages": [{"role": "system", "content": "only"}]},
        {"cache_control": {"ttl": "1h"}},
    ],
)
def test_unsupported_options_fail_locally(invalid):
    with pytest.raises(ValueError):
        native.Turn(request() | invalid, native.History())


@pytest.mark.parametrize(
    "reason, finish",
    [
        ("max_tokens", "length"),
        ("model_context_window_exceeded", "length"),
        ("refusal", "content_filter"),
    ],
)
def test_incomplete_or_refused_output_never_initiates_a_tool_call(reason, finish):
    history = native.History()
    reply = json.loads(native.Turn(request(), history).completion(response(reason)))
    choice = reply["choices"][0]
    assert "tool_calls" not in choice["message"]
    assert choice["finish_reason"] == finish and not history.blocks


def test_automatic_continuations_preserve_text_only_turns():
    body, history = request(), native.History()
    payload = response("end_turn")
    payload["content"] = payload["content"][:2]
    result = json.loads(native.Turn(body, history).completion(payload))
    body["messages"].extend(
        [result["choices"][0]["message"], {"role": "user", "content": chassis.RESUME_MESSAGE}]
    )
    messages = json.loads(native.Turn(body, history).body)["messages"]
    assert messages[1]["content"] == payload["content"]
    assert messages[2]["content"][0]["text"] == chassis.RESUME_MESSAGE


def stream_events(stop="tool_use", final_fragment="3}"):
    start = response()
    start.update(content=[], stop_reason=None)
    start["usage"] = {
        "input_tokens": 10,
        "cache_read_input_tokens": 600,
        "cache_creation_input_tokens": 50,
        "output_tokens": 1,
    }
    yield {"type": "message_start", "message": start}
    yield {"type": "ping"}
    for index, (block, deltas) in enumerate(
        [
            (
                {"type": "thinking", "thinking": ""},
                [
                    {"type": "thinking_delta", "thinking": "private summary"},
                    {"type": "signature_delta", "signature": "opaque"},
                ],
            ),
            ({"type": "redacted_thinking", "data": "private bytes"}, []),
            ({"type": "text", "text": ""}, [{"type": "text_delta", "text": "café"}]),
            (
                {"type": "tool_use", "name": "ping", "id": "toolu_1", "input": {}},
                [
                    {"type": "input_json_delta", "partial_json": '{"n":'},
                    {"type": "input_json_delta", "partial_json": final_fragment},
                ],
            ),
        ]
    ):
        yield {"type": "content_block_start", "index": index, "content_block": block}
        for delta in deltas:
            yield {"type": "content_block_delta", "index": index, "delta": delta}
        yield {"type": "content_block_stop", "index": index}
    yield {"type": "message_delta", "delta": {"stop_reason": stop}, "usage": {"output_tokens": 7}}
    yield {"type": "message_stop"}


def chunks(events):
    for event in events:
        payload = json.dumps(event, ensure_ascii=False)
        data = f"event: {event['type']}\r\ndata: {payload}\r\n\r\n".encode()
        for i in range(len(data)):
            yield data[i : i + 1]


def test_streamed_calls_reassemble_fragmented_unicode_json_and_preserve_private_blocks():
    body, history = request() | {"stream": True}, native.History()
    output = list(native.Turn(body, history).stream(chunks(stream_events())))
    assert output[-1] == b"data: [DONE]\n\n"
    assert b"opaque" not in b"".join(output) and b"private" not in b"".join(output)
    result = proxy.reconstruct_completion(output)
    assert result["usage"]["total_tokens"] == 667
    assert result["usage"]["prompt_tokens_details"] == {
        "cached_tokens": 600,
        "cache_write_tokens": 50,
    }
    choice = result["choices"][0]
    assert choice["message"]["content"] == "café"
    assert choice["finish_reason"] == "tool_calls"
    assert choice["message"]["tool_calls"][0]["function"]["arguments"] == '{"n":3}'
    body["messages"].extend(
        [choice["message"], {"role": "tool", "tool_call_id": "toolu_1", "content": "here"}]
    )
    sent = json.loads(native.Turn(body, history).body)
    assert sent["messages"][1]["content"][0]["signature"] == "opaque"
    assert sent["messages"][1]["content"][1]["data"] == "private bytes"


def test_streamed_truncated_json_reports_length_without_publishing_calls():
    turn = native.Turn(request() | {"stream": True}, native.History())
    output = list(turn.stream(chunks(stream_events("max_tokens", ""))))
    assert b"tool_calls" not in b"".join(output)
    assert proxy.reconstruct_completion(output)["choices"][0]["finish_reason"] == "length"
    assert not turn.history.blocks


@pytest.mark.parametrize("failure", ["error", "missing_stop", "wrong_index", "bad_json"])
def test_interrupted_and_invalid_streams_cannot_publish_calls_or_replace_history(failure):
    body, history = request(), native.History()
    next_turn(history, body)
    previous = history.blocks
    events = list(stream_events(final_fragment="" if failure == "bad_json" else "1}"))
    if failure == "error":
        events[-1] = {"type": "error", "error": {"message": "private error"}}
    elif failure == "missing_stop":
        events.pop()
    elif failure == "wrong_index":
        events[-3]["index"] = 5
    output = []
    with pytest.raises(ValueError):
        output.extend(native.Turn(body | {"stream": True}, history).stream(chunks(events)))
    assert not any(b"tool_calls" in part or b"[DONE]" in part for part in output)
    assert history.blocks is previous


@pytest.mark.parametrize("field", ["input_tokens", "output_tokens", "cache_read_input_tokens"])
def test_invalid_usage_cannot_settle_a_reservation_or_replace_history(field):
    history = native.History()
    malformed = response()
    malformed["usage"][field] = -1
    with pytest.raises(ValueError):
        native.Turn(request(), history).completion(malformed)
    assert not history.blocks
