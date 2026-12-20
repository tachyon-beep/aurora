"""Adapt Aurora's buffered reasoning-model tool turns to OpenAI's stateless Responses API."""

import json

CHAT_URL = "https://api.openai.com/v1/chat/completions"
RESPONSES_URL = "https://api.openai.com/v1/responses"
MODELS = (
    "gpt-6.3-astra",
    "gpt-6.1-terra",
    "gpt-6.2-sol",
    "gpt-6.2-astra",
    "gpt-6-luna",
    "gpt-5.6-luna",
)


def applies(stream, url, body):
    return (
        stream == "core" and url == CHAT_URL and body.get("model") in MODELS and body.get("tools")
    )


def _function(tool):
    if tool["type"] != "function":
        raise ValueError("only local function tools are supported")
    return tool["function"]


def _input(messages):
    items = []
    for msg in messages:
        role = msg["role"]
        content = msg.get("content")
        if role == "tool":
            if not isinstance(content, str):
                raise ValueError("expected text tool output")
            items.append(
                {"type": "function_call_output", "call_id": msg["tool_call_id"], "output": content}
            )
            continue
        if role not in ("user", "system", "developer", "assistant"):
            raise ValueError("unsupported message role")
        if role == "assistant":
            for item in msg.get("aurora_reasoning", []):
                items.append(
                    {
                        "type": "reasoning",
                        "id": item["id"],
                        "summary": [],
                        "encrypted_content": item["encrypted_content"],
                    }
                )
        if content is not None and content != "":
            if not isinstance(content, str):
                raise ValueError("expected text message content")
            items.append({"role": role, "content": content})
        if role == "assistant":
            for call in msg.get("tool_calls", []):
                function = _function(call)
                items.append(
                    {
                        "type": "function_call",
                        "call_id": call["id"],
                        "name": function["name"],
                        "arguments": function["arguments"],
                    }
                )
    return items


def request_body(body):
    if body.get("stream") or body.get("n", 1) != 1:
        raise ValueError("OpenAI tool requests require a single buffered completion")
    allowed = {
        "model",
        "messages",
        "tools",
        "tool_choice",
        "parallel_tool_calls",
        "reasoning_effort",
        "max_tokens",
        "max_completion_tokens",
        "stream",
        "n",
    }
    if set(body) - allowed:
        raise ValueError("unsupported OpenAI tool request parameter")
    request = {
        "model": body["model"],
        "input": _input(body["messages"]),
        "store": False,
        "include": ["reasoning.encrypted_content"],
        "reasoning": {"summary": "auto"},
        "tools": [],
    }
    for tool in body["tools"]:
        function = _function(tool)
        schema = {
            "type": "function",
            "name": function["name"],
            "strict": function.get("strict", False),
        }
        for field in ("description", "parameters"):
            if field in function:
                schema[field] = function[field]
        request["tools"].append(schema)
    choice = body.get("tool_choice", "auto")
    if isinstance(choice, dict):
        choice = {"type": "function", "name": _function(choice)["name"]}
    elif choice not in ("auto", "none", "required"):
        raise ValueError("unsupported tool choice")
    request["tool_choice"] = choice
    if "parallel_tool_calls" in body:
        request["parallel_tool_calls"] = body["parallel_tool_calls"]
    if "reasoning_effort" in body:
        request["reasoning"]["effort"] = body["reasoning_effort"]
    limit = body.get("max_completion_tokens", body.get("max_tokens"))
    if limit is not None:
        request["max_output_tokens"] = limit
    return json.dumps(request).encode()


def completion(response):
    status = response["status"]
    if status not in ("completed", "incomplete"):
        raise ValueError("upstream Responses request did not complete")
    calls, text, reasoning = [], [], []
    summaries = []
    for item in response["output"]:
        if item["type"] == "function_call":
            if status == "completed" and item.get("status") in (None, "completed"):
                calls.append(
                    {
                        "id": item["call_id"],
                        "type": "function",
                        "function": {"name": item["name"], "arguments": item["arguments"]},
                    }
                )
        elif item["type"] == "message":
            for part in item["content"]:
                if part["type"] == "output_text":
                    text.append(part["text"])
                elif part["type"] == "refusal":
                    text.append(part["refusal"])
        elif item["type"] == "reasoning":
            for part in item.get("summary") or []:
                if part.get("type") == "summary_text" and part.get("text"):
                    summaries.append(part["text"])
            if item.get("encrypted_content"):
                reasoning.append({"id": item["id"], "encrypted_content": item["encrypted_content"]})
    message = {"role": "assistant", "content": "".join(text) or None}
    if summaries:
        message["reasoning_summary"] = "\n\n".join(summaries)
    if calls:
        message["tool_calls"] = calls
        if reasoning:
            message["aurora_reasoning"] = reasoning
    finish = "tool_calls" if calls else "stop"
    if status == "incomplete":
        reason = (response.get("incomplete_details") or {}).get("reason")
        finish = "content_filter" if reason == "content_filter" else "length"
    result = {
        "object": "chat.completion",
        "id": response["id"],
        "created": response["created_at"],
        "model": response["model"],
        "choices": [{"index": 0, "message": message, "finish_reason": finish}],
    }
    if usage := response.get("usage"):
        result["usage"] = {
            "prompt_tokens": usage["input_tokens"],
            "completion_tokens": usage["output_tokens"],
            "total_tokens": usage["total_tokens"],
            "prompt_tokens_details": usage.get("input_tokens_details"),
            "completion_tokens_details": usage.get("output_tokens_details"),
        }
    return json.dumps(result).encode()
