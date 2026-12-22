"""One recorded transcript line, parsed into the fields the history index stores.

The recorder writes one JSON object per line: ``timestamp``, ``stream``,
``request`` and ``response``. Any line that does not have that shape is still an
entry: it keeps its key and its place, and is reported as unreadable rather than
dropped, so the index never silently loses a line it was given.
"""

import hashlib
import json
import math
import re
from dataclasses import dataclass

from stage.data import _timestamp_from_record_prefix, classify_entry_kind, parse_epoch

FIELD_PAGE_CHARS = 16_384
ARG_SUMMARY_CHARS = 60
UNPARSED_ARG_CHARS = 40
ARG_KEYS = ("path", "file", "name", "query", "command", "url", "message", "text")
ELLIPSIS = "…"

_KEY = re.compile(r"([0-9a-f]{64})(?:~([2-9]|[1-9][0-9]+))?")


@dataclass(frozen=True)
class Call:
    pos: int
    call_id: str | None
    name: str
    arguments: str


@dataclass(frozen=True)
class Record:
    sha: str
    raw: bytes
    timestamp: str | None
    epoch: float | None
    stream: str
    kind: str
    model: str | None
    messages: list[dict]
    tools: list[str]
    reasoning: str | None
    output: str | None
    calls: list[Call]
    has_reply: bool
    error: str | None
    status: int | None
    usage: dict | None


def entry_key(sha: str, occ: int) -> str:
    """The key of the occ-th occurrence of a line; the first is the bare digest."""
    if occ < 1:
        raise ValueError(f"occurrence must be 1 or more, not {occ}")
    return sha if occ == 1 else f"{sha}~{occ}"


def split_key(key: str) -> tuple[str, int]:
    """The digest and occurrence an entry key names; the inverse of entry_key."""
    match = _KEY.fullmatch(key) if isinstance(key, str) else None
    if match is None:
        raise ValueError("not an entry key")
    occ = match.group(2)
    return match.group(1), int(occ) if occ else 1


def message_text(message: dict) -> str:
    """A message's text: string content, or its text parts joined by newlines."""
    content = message.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(
            part["text"]
            for part in content
            if isinstance(part, dict)
            and part.get("type") == "text"
            and isinstance(part.get("text"), str)
        )
    return ""


def unreadable(raw: bytes) -> Record:
    """The record of a line that cannot be used, with its time when the line shows one."""
    text = raw.decode("utf-8", errors="replace")
    return _unreadable(
        raw, hashlib.sha256(raw).hexdigest(), None, _timestamp_from_record_prefix(text)
    )


def _unreadable(raw: bytes, sha: str, timestamp: str | None, epoch: float | None) -> Record:
    return Record(
        sha=sha,
        raw=raw,
        timestamp=timestamp,
        epoch=epoch,
        stream="",
        kind="unreadable",
        model=None,
        messages=[],
        tools=[],
        reasoning=None,
        output=None,
        calls=[],
        has_reply=False,
        error=None,
        status=None,
        usage=None,
    )


def _tool_names(tools) -> list[str]:
    names = []
    for tool in tools if isinstance(tools, list) else []:
        function = tool.get("function") if isinstance(tool, dict) else None
        name = function.get("name") if isinstance(function, dict) else None
        if isinstance(name, str):
            names.append(name)
    return names


def _calls(tool_calls) -> list[Call]:
    """Calls in response order; pos stays the 1-based index into tool_calls."""
    calls = []
    for index, tc in enumerate(tool_calls if isinstance(tool_calls, list) else [], start=1):
        if not isinstance(tc, dict):
            continue
        function = tc.get("function") if isinstance(tc.get("function"), dict) else {}
        name = function.get("name")
        arguments = function.get("arguments")
        if arguments is None:
            arguments = ""
        elif not isinstance(arguments, str):
            arguments = json.dumps(arguments)
        call_id = tc.get("id")
        calls.append(
            Call(
                pos=index,
                call_id=call_id if isinstance(call_id, str) else None,
                name=name if isinstance(name, str) else "",
                arguments=arguments,
            )
        )
    return calls


def _error(response: dict) -> tuple[str | None, int | None]:
    """The upstream error's message and HTTP-range code, when the response is an error."""
    err = response.get("error")
    if not err:
        return None, None
    if isinstance(err, str):
        return err, None
    status = None
    message = None
    if isinstance(err, dict):
        code = err.get("code")
        if type(code) is int and 100 <= code <= 599:
            status = code
        if isinstance(err.get("message"), str) and err["message"]:
            message = err["message"]
    return message if message is not None else json.dumps(err), status


def _first_text(*values) -> str | None:
    for value in values:
        if isinstance(value, str) and value:
            return value
    return None


def parse_line(raw: bytes) -> Record:
    """Parse one transcript line, given without its trailing newline."""
    sha = hashlib.sha256(raw).hexdigest()
    text = raw.decode("utf-8", errors="replace")
    try:
        entry = json.loads(text)
        if "\\ud" in text or "\\uD" in text:
            # An escape can name half of a character, which the index cannot store.
            whole = json.dumps(entry, ensure_ascii=False).encode("utf-8", errors="replace")
            entry = json.loads(whole)
    except (ValueError, RecursionError):
        return unreadable(raw)
    if not isinstance(entry, dict):
        return _unreadable(raw, sha, None, None)
    timestamp = entry.get("timestamp") if isinstance(entry.get("timestamp"), str) else None
    epoch = parse_epoch(timestamp)
    request = entry.get("request")
    if not isinstance(request, dict):
        return _unreadable(raw, sha, timestamp, epoch)

    stream = entry.get("stream")
    stream = stream if isinstance(stream, str) and stream else "core"
    kind = "stream" if stream != "core" else classify_entry_kind(request)
    messages = request.get("messages")
    messages = [m for m in messages if isinstance(m, dict)] if isinstance(messages, list) else []
    model = request.get("model")

    response = entry.get("response")
    response = response if isinstance(response, dict) else {}
    error, status = _error(response)
    message = None
    choices = response.get("choices")
    if isinstance(choices, list) and choices and isinstance(choices[0], dict):
        if isinstance(choices[0].get("message"), dict):
            message = choices[0]["message"]
    reply = message if message is not None else {}
    usage = response.get("usage")

    return Record(
        sha=sha,
        raw=raw,
        timestamp=timestamp,
        epoch=epoch,
        stream=stream,
        kind=kind,
        model=model if isinstance(model, str) else None,
        messages=messages,
        tools=_tool_names(request.get("tools")),
        reasoning=_first_text(reply.get("reasoning_content"), reply.get("reasoning")),
        output=message_text(reply) or None,
        calls=_calls(reply.get("tool_calls")),
        has_reply=message is not None and error is None,
        error=error,
        status=status,
        usage=usage if isinstance(usage, dict) else None,
    )


def outcome_label(record: Record) -> str:
    """What came back for a request, in the page's fixed vocabulary."""
    if record.has_reply:
        return "Reply recorded"
    if record.status is not None:
        return f"HTTP {record.status}"
    if record.error is not None:
        return "Request error"
    return "No reply recorded"


def _clip(text: str, cap: int) -> str:
    return text if len(text) <= cap else text[: cap - 1] + ELLIPSIS


def _display_value(value: str) -> str:
    value = _clip(" ".join(value.split()), ARG_SUMMARY_CHARS)
    return f'"{value}"' if " " in value else value


def arg_summary(name: str, arguments: str, show=_display_value) -> str:
    """The most identifying argument of a call, short enough for one action row."""
    try:
        args = json.loads(arguments)
    except (ValueError, TypeError, RecursionError):
        return f"{str(arguments)[:UNPARSED_ARG_CHARS]} (unparsed)"
    if isinstance(args, dict):
        mode = args.get("mode")
        line_number = args.get("line_number")
        if name == "write_file" and isinstance(mode, str) and type(line_number) is int:
            return f"{mode} line {line_number}"
        for key in ARG_KEYS:
            value = args.get(key)
            if isinstance(value, str) and value.strip():
                return show(value)
        values = list(args.values())
    elif isinstance(args, list):
        values = args
    else:
        values = [args]
    for value in values:
        if isinstance(value, str) and value.strip():
            return show(value)
    return ""


def first_line(text: str, cap: int = 120) -> str:
    """The first non-blank line of a text, at most cap characters."""
    for line in text.splitlines():
        if line.strip():
            return _clip(line.rstrip(), cap)
    return ""


def page(text: str, n: int) -> dict:
    """Page n (1-based, clamped to the range) of a field split into fixed-size pages."""
    pages = max(1, math.ceil(len(text) / FIELD_PAGE_CHARS))
    n = min(max(n, 1), pages)
    start = (n - 1) * FIELD_PAGE_CHARS
    return {
        "text": text[start : start + FIELD_PAGE_CHARS],
        "page": n,
        "pages": pages,
        "chars": len(text),
    }


def _lines(text: str) -> list[str]:
    lines = text.split("\n")
    if lines[-1] == "":
        lines.pop()
    return lines


def bounded(text: str, max_lines: int, max_chars: int) -> dict:
    """The head of a text within a line and a character limit, with what was shown."""
    lines = _lines(text)
    shown = _clip("\n".join(lines[:max_lines]), max_chars)
    return {
        "text": shown,
        "lines_shown": shown.count("\n") + 1 if shown else 0,
        "lines_total": len(lines),
    }
