"""A single llama.cpp chat endpoint over a fixed private Unix socket."""

import http.client
import json
import os
import re
import socket
import urllib.error
import urllib.request

BASE = "http://localhost/v1"
MODELS = ("bolt", "qwen", "qwen4", "qwen-ft", "muse")
SOCKET_PATH = os.environ.get("AURORA_LOCAL_SOCKET", "/run/llama/llama.sock")
TIMEOUT = 3600


class _Connection(http.client.HTTPConnection):
    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(SOCKET_PATH)


class Handler(urllib.request.HTTPHandler):
    def http_open(self, req):
        return self.do_open(_Connection, req)


def ready(opener, model, window=0):
    """llama.cpp can list its alias while the weights are still loading.

    A window is the agent's CONTEXT_WINDOW_TOKENS. It must fit in three quarters of the
    server's context, which leaves the rest for tools, estimation error and the reply.
    """
    try:
        with opener.open("http://localhost/health", timeout=3) as response:
            if json.loads(response.read(4096))["status"] != "ok":
                return False
        with opener.open(BASE + "/models", timeout=3) as response:
            models = json.loads(response.read(65536))
            if not any(item["id"] == model for item in models["data"]):
                return False
        if not window:
            return True
        with opener.open("http://localhost/props", timeout=3) as response:
            context = json.loads(response.read(2**20))["default_generation_settings"]["n_ctx"]
        if 4 * window <= 3 * context:
            return True
        print(
            f"The server's context of {context} tokens is too small for a window of {window}. "
            "Restart it with the configured context size.",
            flush=True,
        )
        return False
    except urllib.error.HTTPError as exc:
        exc.close()
        return False
    except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError):
        return False


# llama.cpp accepts remote URLs in media blocks. Only the diode retrieves media.
_MEDIA = {"image_url": "image", "input_video": "video", "input_audio": "audio"}
_CHAT_FIELDS = {
    "model",
    "messages",
    "tools",
    "tool_choice",
    "parallel_tool_calls",
    "response_format",
    "stream",
    "stream_options",
    "max_tokens",
    "max_completion_tokens",
    "temperature",
    "top_p",
    "top_k",
    "min_p",
    "seed",
    "stop",
    "reasoning_effort",
    "frequency_penalty",
    "presence_penalty",
    "logprobs",
    "top_logprobs",
    "logit_bias",
}


# Fields a cloud provider also accepts. Everything else is refused, because some fields make the
# provider fetch an address or run a search that the agent worded, past the diode and its limits.
_CLOUD_FIELDS = _CHAT_FIELDS | {
    "n",
    "reasoning",
    "include_reasoning",
    "repetition_penalty",
    "top_a",
    "usage",
    "verbosity",
}


def _check_part(part):
    kind = part["type"]
    if kind == "text" and isinstance(part["text"], str):
        return
    medium = _MEDIA[kind]
    source = part[kind]
    if not isinstance(source, dict) or len(source.keys() & {"url", "data"}) != 1:
        raise ValueError("expected a single inline media source")
    payload = source.get("url", source.get("data"))
    if not isinstance(payload, str):
        raise TypeError("expected base64 media")
    if payload.startswith("data:"):
        head, _, payload = payload.partition(",")
        if not re.fullmatch(rf"data:{medium}/[a-zA-Z0-9.+-]+;base64", head):
            raise ValueError("unexpected media type")
    if not re.fullmatch(r"[A-Za-z0-9+/]+={0,2}", payload):
        raise ValueError("expected base64 media")


def request_body(data):
    """Forward only the checked chat document, including inline vision input."""
    if data.keys() - _CHAT_FIELDS or not isinstance(data["messages"], list):
        raise ValueError("expected a chat request")
    for message in data["messages"]:
        if not isinstance(message, dict):
            raise TypeError("expected a chat message")
        content = message.get("content")
        if content is None or isinstance(content, str):
            continue
        if not isinstance(content, list):
            raise TypeError("expected text or content blocks")
        for part in content:
            _check_part(part)
    return json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()


def cloud_refusal(data):
    """Why a request to a cloud provider is not forwarded, or None when it is."""
    unknown = sorted(data.keys() - _CLOUD_FIELDS)
    if unknown:
        return f"unsupported request field: {unknown[0][:80]}"
    if data.get("n") not in (None, 1):
        # Each further choice adds output that the request's token limit does not count.
        return "n must be 1"
    model = data.get("model")
    if isinstance(model, str) and model.endswith(":online"):
        return "models with web search are not supported"
    messages = data.get("messages", [])
    tools = data.get("tools") or []
    if not isinstance(tools, list) or any(
        not isinstance(tool, dict) or tool.get("type") != "function" for tool in tools
    ):
        return "only function tools are supported"
    # A provider refuses messages that are not a list.
    for message in messages if isinstance(messages, list) else ():
        content = message.get("content") if isinstance(message, dict) else None
        if content is None or isinstance(content, str):
            continue
        try:
            for part in content:
                if part["type"] == "refusal":
                    continue
                _check_part(part)
                url = part["type"] != "text" and part[part["type"]].get("url")
                if url and not url.startswith("data:"):
                    raise ValueError("expected a data url")
        except (KeyError, ValueError, TypeError, AttributeError):
            return "content must be text or inline base64 media"
    return None
