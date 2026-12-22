"""Answer diode tool calls in a model reply before the reply reaches the agent.

The recorder decides nothing about a call beyond its name. The diode holds the vocabulary, the
address checks and the limits.
"""

import base64
import binascii
import hashlib
import json
import os
import re
import time

import diode_calls

SOCKET = os.environ.get("DIODE_CALL_SOCKET", "")
FIELD = "aurora_results"
MAX_CALLS = 8
CALL_TIMEOUT = 90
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


def _answer(name, arguments, timeout):
    """The checked answer to one call, or None when the diode does not know the name."""
    try:
        answer = diode_calls.ask(name, arguments, timeout, SOCKET)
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
        return {"text": "Error: the diode did not answer in time."}
    except (OSError, ValueError, TypeError, KeyError, RecursionError, binascii.Error):
        # A tool of the agent's own may share the prefix. Leave that one to the agent.
        return {"text": "Error: the diode is not available."} if name in diode_calls.TOOLS else None


def _recorded(result):
    """The transcript keeps a file's size and digest, not its bytes."""
    if "file" not in result:
        return result
    data = base64.b64decode(result["file"]["data"])
    digest = hashlib.sha256(data).hexdigest()
    return result | {"file": {"name": result["file"]["name"], "bytes": len(data), "sha256": digest}}


def attach(request, response, log=lambda **fields: None):
    """Add the diode's answers to a complete reply.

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
            or not name.startswith(diode_calls.PREFIX)
            or name not in declared
            or call_id in results
        ):
            continue
        started = time.monotonic()
        if len(results) >= MAX_CALLS:
            result = {"text": f"Error: at most {MAX_CALLS} diode calls in one reply are answered."}
        elif started >= deadline:
            result = {"text": "Error: the diode did not answer in time."}
        else:
            result = _answer(name, arguments, min(CALL_TIMEOUT, deadline - started))
        if result is not None:
            size = len(json.dumps(result))
            if size > room:
                result = {"text": "Error: the diode's answers to this reply are too large."}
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
