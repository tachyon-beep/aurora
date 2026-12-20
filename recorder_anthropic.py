"""Translate Aurora's local chat protocol to Anthropic Messages inside the recorder."""

import hashlib
import json
import re
import time

BASE = "https://api.anthropic.com/v1"
URL = BASE + "/messages"
VERSION = "2026-10-21"
MAX_HISTORY_BYTES = 4 * 1024 * 1024
MAX_EVENT_BYTES = 1024 * 1024
DEFAULT_OUTPUT_TOKENS = 16384
EFFORT_LEVELS = ("low", "medium", "high", "xhigh")


def headers(key):
    # Neither client-supplied credentials nor optional API betas cross this boundary.
    return {"x-api-key": key, "anthropic-version": VERSION, "content-type": "application/json"}


def error_body(status, body):
    """Keep provider diagnostics that may quote credentials or private blocks off the socket."""
    message = {
        400: "Anthropic rejected the Messages request",
        401: "Anthropic authentication failed",
        403: "Anthropic access denied",
        404: "model not found",
        413: "Anthropic request too large",
        429: "Anthropic rate limit reached",
        529: "Anthropic overloaded",
    }.get(status, "Anthropic upstream error")
    if status == 400 and b"credit balance" in body.lower():
        message = "insufficient credit balance"
    return _encode({"error": {"message": message}})


def _encode(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()


def _content(value):
    if value is None or value == "":
        return []
    if isinstance(value, str):
        return [{"type": "text", "text": value}]
    if not isinstance(value, list):
        raise TypeError("expected text or content blocks")
    blocks = []
    for item in value:
        if item["type"] == "text" and isinstance(item["text"], str):
            blocks.append({"type": "text", "text": item["text"]})
        elif item["type"] == "image_url":
            # The diode owns network retrieval. Only already supplied images travel here.
            url = item["image_url"]["url"]
            head, separator, data = url.partition(",")
            mime = re.fullmatch(r"data:(image/(?:jpeg|png|gif|webp));base64", head)
            if not mime or not separator or not data:
                raise ValueError("expected an inline image")
            source = {"type": "base64", "media_type": mime[1], "data": data}
            blocks.append({"type": "image", "source": source})
        else:
            raise ValueError("unknown content block")
    return blocks


def _assistant(message):
    blocks = _content(message.get("content"))
    for call in message.get("tool_calls") or []:
        fn = call["function"]
        inputs = json.loads(fn["arguments"])
        if call["type"] != "function" or not isinstance(inputs, dict):
            raise ValueError("expected a function call with object arguments")
        blocks.append({"type": "tool_use", "id": call["id"], "name": fn["name"], "input": inputs})
    return {"role": "assistant", "content": blocks}


def _messages(messages):
    instructions, turns = [], []
    for message in messages:
        role, content = message["role"], message.get("content")
        if role in ("system", "developer") and not turns and isinstance(content, str):
            instructions.append(content)
        elif role == "assistant":
            assistant = _assistant(message)
            if assistant["content"]:
                turns.append(assistant)
        elif role == "user":
            turns.append({"role": "user", "content": _content(content)})
        elif role == "tool":
            result = {
                "type": "tool_result",
                "tool_use_id": message["tool_call_id"],
                "content": content if isinstance(content, str) else _content(content),
            }
            if turns and turns[-1]["role"] == "user":
                turns[-1]["content"].append(result)
            else:
                turns.append({"role": "user", "content": [result]})
        else:
            raise ValueError("unsupported message role")
    if not turns or turns[0]["role"] != "user" or turns[-1]["role"] != "user":
        raise ValueError("expected a user message")
    return "\n\n".join(instructions), turns


def _tool(tool):
    if tool["type"] != "function":
        raise ValueError("expected a local function")
    fn = tool["function"]
    result = {"name": fn["name"], "input_schema": fn.get("parameters", {"type": "object"})}
    if fn.get("description"):
        result["description"] = fn["description"]
    return result


def _request(body):
    supported = {
        "model",
        "messages",
        "tools",
        "tool_choice",
        "parallel_tool_calls",
        "reasoning_effort",
        "max_tokens",
        "max_completion_tokens",
        "stop",
        "stream",
        "stream_options",
        "n",
    }
    if set(body) - supported or body.get("n", 1) != 1:
        raise ValueError("unsupported Anthropic parameter")
    limits = [body[k] for k in ("max_tokens", "max_completion_tokens") if k in body]
    if any(type(n) is not int or n < 1 for n in limits):
        raise ValueError("invalid output limit")
    system, turns = _messages(body["messages"])
    request = {
        "model": body["model"],
        "max_tokens": min(limits, default=DEFAULT_OUTPUT_TOKENS),
        "cache_control": {"type": "ephemeral"},
        "stream": body.get("stream") is True,
    }
    if system:
        request["system"] = system
    if body.get("stop"):
        stop = body["stop"]
        request["stop_sequences"] = [stop] if isinstance(stop, str) else stop
    if effort := body.get("reasoning_effort"):
        if effort not in EFFORT_LEVELS:
            raise ValueError("unsupported adaptive effort")
        request["output_config"] = {"effort": effort}
    choice = body.get("tool_choice", "auto")
    if choice not in ("auto", "none"):
        raise ValueError("forced tool calls are unsupported")
    if body.get("tools"):
        request["tools"] = [_tool(t) for t in body["tools"]]
        request["tool_choice"] = {"type": choice}
        if choice == "auto" and body.get("parallel_tool_calls") is False:
            request["tool_choice"]["disable_parallel_tool_use"] = True
    return request, turns


def _usage(usage):
    reads = usage.get("cache_read_input_tokens")
    writes = usage.get("cache_creation_input_tokens")
    reads = 0 if reads is None else reads
    writes = 0 if writes is None else writes
    uncached = usage["input_tokens"]
    output = usage["output_tokens"]
    if any(type(n) is not int or n < 0 for n in (reads, writes, uncached, output)):
        raise ValueError("invalid Anthropic usage")
    prompt = uncached + reads + writes
    return {
        "prompt_tokens": prompt,
        "completion_tokens": output,
        "total_tokens": prompt + output,
        "prompt_tokens_details": {"cached_tokens": reads, "cache_write_tokens": writes},
    }


def _choice(blocks, stop):
    text, calls = [], []
    for block in blocks:
        if block["type"] == "text":
            text.append(block["text"])
        elif block["type"] == "tool_use" and stop == "tool_use":
            if not isinstance(block["input"], dict):
                raise ValueError("invalid Anthropic tool input")
            fn = {"name": block["name"], "arguments": _encode(block["input"]).decode()}
            calls.append({"type": "function", "id": block["id"], "function": fn})
    if stop == "tool_use" and not calls:
        raise ValueError("missing Anthropic tool call")
    message = {"role": "assistant", "content": "".join(text) or None}
    finish = {
        "max_tokens": "length",
        "model_context_window_exceeded": "length",
        "refusal": "content_filter",
    }.get(stop, "stop")
    if calls:
        message["tool_calls"] = calls
        finish = "tool_calls"
    return {"index": 0, "message": message, "finish_reason": finish}


class History:
    """One bounded, replace-on-success snapshot per socket. Never persisted or returned."""

    def __init__(self):
        self.blocks = {}


class Turn:
    def __init__(self, body, history):
        request, messages = _request(body)
        self.history = history
        self.created = int(time.time())
        # Changing tools, earlier messages or the trimmed window invalidates all subsequent
        # signed blocks. Match the exact visible prefix before restoring provider block order.
        context = {k: request.get(k) for k in ("model", "system", "tools", "tool_choice")}
        self.prefix = hashlib.sha256(_encode(context))
        self.retained = {}
        self.size = 0
        previous = history.blocks
        for i, message in enumerate(messages):
            self.prefix.update(_encode(message))
            if message["role"] == "assistant":
                key = self.prefix.digest()
                if key in previous:
                    blocks, size = previous[key]
                    messages[i] = {"role": "assistant", "content": blocks}
                    self.retained[key] = blocks, size
                    self.size += size
        self.body = _encode(request | {"messages": messages})

    def _finish(self, response):
        if not response.get("id") or not response.get("model") or not response.get("stop_reason"):
            raise ValueError("incomplete Anthropic response")
        blocks = response["content"]
        choice = _choice(blocks, response["stop_reason"])
        usage = _usage(response["usage"])
        if response["stop_reason"] in ("tool_use", "end_turn", "stop_sequence"):
            self.prefix.update(_encode(_assistant(choice["message"])))
            size = len(_encode(blocks))
            if self.size + size <= MAX_HISTORY_BYTES:
                self.retained[self.prefix.digest()] = blocks, size
        self.history.blocks = self.retained
        return choice, usage

    def completion(self, response):
        choice, usage = self._finish(response)
        return _encode(
            {
                "id": response["id"],
                "object": "chat.completion",
                "model": response["model"],
                "created": self.created,
                "choices": [choice],
                "usage": usage,
            }
        )

    def stream(self, pieces):
        """Relay text immediately. Only publish complete calls after a tool-use stop."""
        response = None
        partial = None
        fragments = []

        def chunk(delta, finish=None):
            return _event(
                base | {"choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}
            )

        for event in _events(pieces):
            kind = event["type"]
            if kind == "ping":
                continue
            if kind == "error":
                raise ValueError("Anthropic stream interrupted")
            if kind != "message_start" and response is None:
                raise ValueError("missing Anthropic message start")
            if kind in ("content_block_start", "content_block_delta", "content_block_stop") and (
                event["index"] != len(response["content"])
                or (kind == "content_block_start") != (partial is None)
            ):
                raise ValueError("out-of-order Anthropic content block")
            if kind == "message_start":
                if response is not None:
                    raise ValueError("duplicate Anthropic message start")
                response = event["message"]
                response.setdefault("content", [])
                base = {
                    "id": response["id"],
                    "model": response["model"],
                    "created": self.created,
                    "object": "chat.completion.chunk",
                }
                yield chunk({"role": "assistant"})
            elif kind == "content_block_start":
                partial = event["content_block"]
                fragments = []
                if partial["type"] == "text" and partial.get("text"):
                    yield chunk({"content": partial["text"]})
            elif kind == "content_block_delta":
                delta = event["delta"]
                if delta["type"] == "text_delta":
                    fragments.append(delta["text"])
                    yield chunk({"content": delta["text"]})
                elif delta["type"] == "input_json_delta":
                    fragments.append(delta["partial_json"])
                elif delta["type"] == "signature_delta":
                    partial["signature"] = delta["signature"]
                elif delta["type"] == "thinking_delta":
                    fragments.append(delta["thinking"])
            elif kind == "content_block_stop":
                block_type = partial["type"]
                if block_type == "tool_use" and fragments:
                    try:
                        partial["input"] = json.loads("".join(fragments) or "{}")
                    except json.JSONDecodeError:
                        # A max_tokens stop can truncate the argument object. Wait for
                        # the stop reason before deciding if this was a valid response.
                        partial["input"] = None
                elif block_type in ("text", "thinking"):
                    partial[block_type] += "".join(fragments)
                response["content"].append(partial)
                partial = None
            elif kind == "message_delta":
                response["usage"].update(event.get("usage") or {})
                response.update(event["delta"])
            elif kind == "message_stop":
                if partial is not None or not response.get("stop_reason"):
                    raise ValueError("incomplete Anthropic stream")
                choice, usage = self._finish(response)
                for i, call in enumerate(choice["message"].get("tool_calls", [])):
                    yield chunk({"tool_calls": [call | {"index": i}]})
                yield chunk({}, choice["finish_reason"])
                yield _event(base | {"choices": [], "usage": usage})
                yield b"data: [DONE]\n\n"
                return
        raise ValueError("Anthropic stream ended before message_stop")


def _event(value):
    return b"data: " + _encode(value) + b"\n\n"


def _events(pieces):
    tail = b""
    for piece in pieces:
        lines = (tail + piece).split(b"\n")
        tail = lines.pop()
        if len(tail) > MAX_EVENT_BYTES:
            raise ValueError("oversized Anthropic stream event")
        for line in lines:
            if len(line) > MAX_EVENT_BYTES:
                raise ValueError("oversized Anthropic stream event")
            if line.startswith(b"data:"):
                yield json.loads(line[5:])
