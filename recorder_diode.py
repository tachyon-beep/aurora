"""Answer diode and video tool calls in a model reply before the reply reaches the agent.

The recorder decides nothing about a call beyond its name. Each service holds its own
vocabulary, checks and limits.
"""

import base64
import binascii
import hashlib
import json
import os
import re
import time
from typing import NamedTuple

import diode_calls


class Service(NamedTuple):
    label: str
    socket: str
    tools: dict
    timeout: int


SERVICES = {
    diode_calls.PREFIX: Service(
        "the diode", os.environ.get("DIODE_CALL_SOCKET", ""), diode_calls.TOOLS, 90
    ),
    # A frame can need a page, a stream address and a capture, one after the other.
    diode_calls.VIDEO_PREFIX: Service(
        "video", os.environ.get("VIDEO_CALL_SOCKET", ""), diode_calls.VIDEO_TOOLS, 210
    ),
}
FIELD = "aurora_results"
MAX_CALLS = 8
# All the calls of one reply together. The agent is waiting for the reply meanwhile.
REPLY_TIMEOUT = 240
REPLY_BYTES = 16 * 1024 * 1024
_FILE_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,179}")


def _declared(request):
    names = set()
    for tool in request.get("tools") or []:
        function = tool.get("function") if isinstance(tool, dict) else None
        if isinstance(function, dict) and isinstance(function.get("name"), str):
            names.add(function["name"])
    return names


def enabled():
    return any(service.socket for service in SERVICES.values())


def _service(name):
    """The configured service whose prefix a tool name carries."""
    for prefix, service in SERVICES.items():
        if service.socket and name.startswith(prefix):
            return service
    return None


def _answer(service, name, arguments, timeout):
    """The checked answer to one call, or None when the service does not know the name."""
    try:
        answer = diode_calls.ask(name, arguments, timeout, service.socket)
        if answer.get("handled") is not True:
            return None
        text = answer["text"]
        if not isinstance(text, str):
            raise TypeError("expected text")
        result = {"text": text}
        if (file := answer.get("file")) is not None:
            data = base64.b64decode(file["data"], validate=True)
            if not _FILE_NAME.fullmatch(file["name"]) or len(data) > diode_calls.FILE_LIMIT:
                raise ValueError("unexpected file")
            result["file"] = {"name": file["name"], "data": file["data"]}
        return result
    except TimeoutError:
        return {"text": f"Error: {service.label} did not answer in time."}
    except (OSError, ValueError, TypeError, KeyError, RecursionError, binascii.Error):
        # A tool of the agent's own may share the prefix. Leave that one to the agent.
        if name not in service.tools:
            return None
        return {"text": f"Error: {service.label} is not available."}


def _recorded(result):
    """The transcript keeps a file's size and digest, not its bytes."""
    if "file" not in result:
        return result
    data = base64.b64decode(result["file"]["data"])
    digest = hashlib.sha256(data).hexdigest()
    return result | {"file": {"name": result["file"]["name"], "bytes": len(data), "sha256": digest}}


def attach(request, response, log=lambda **fields: None):
    """Add the services' answers to a complete reply.

    Returns the reply for the agent, the reply for the transcript, and whether the agent's reply
    differs from what the upstream sent.
    """
    try:
        choice = response["choices"][0]
        message = choice["message"]
        calls = message.get("tool_calls") or []
        foreign = message.pop(FIELD, None) is not None
    except (KeyError, IndexError, TypeError, AttributeError):
        return response, response, False
    if choice.get("finish_reason") in ("length", "content_filter"):
        # The agent discards a cut reply without running it.
        return response, response, foreign
    declared = _declared(request)
    deadline = time.monotonic() + REPLY_TIMEOUT
    results = {}
    room = REPLY_BYTES
    for call in calls:
        try:
            name, call_id = call["function"]["name"], call["id"]
            arguments = json.loads(call["function"]["arguments"] or "{}")
        except (KeyError, TypeError, ValueError, RecursionError):
            continue
        if (
            not isinstance(name, str)
            or not isinstance(call_id, str)
            or not isinstance(arguments, dict)
            or name not in declared
            or call_id in results
            or (service := _service(name)) is None
        ):
            continue
        started = time.monotonic()
        if len(results) >= MAX_CALLS:
            result = {
                "text": f"Error: at most {MAX_CALLS} of these calls in one reply are answered."
            }
        elif started >= deadline:
            result = {"text": f"Error: {service.label} did not answer in time."}
        else:
            timeout = min(service.timeout, deadline - started)
            result = _answer(service, name, arguments, timeout)
        if result is not None:
            size = len(json.dumps(result))
            if size > room:
                result = {"text": "Error: the answers to this reply are too large."}
            else:
                room -= size
            results[call_id] = result
            log(name=name[:64], duration_seconds=round(time.monotonic() - started, 3))
    if not results:
        return response, response, foreign

    def with_results(found):
        first = choice | {"message": message | {FIELD: found}}
        return response | {"choices": [first, *response["choices"][1:]]}

    recorded = {call_id: _recorded(result) for call_id, result in results.items()}
    return with_results(results), with_results(recorded), True
