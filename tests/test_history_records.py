import hashlib
import json

import pytest

from aurora_history.records import (
    FIELD_PAGE_CHARS,
    arg_summary,
    bounded,
    entry_key,
    first_line,
    message_text,
    outcome_label,
    page,
    parse_line,
    split_key,
)


def _tool(name):
    return {"type": "function", "function": {"name": name, "parameters": {"type": "object"}}}


def _line(request, response, stream="core", timestamp="2026-09-28T12:00:00Z"):
    entry = {"timestamp": timestamp, "stream": stream, "request": request, "response": response}
    return json.dumps(entry).encode("utf-8")


def _reply(message):
    return {"choices": [{"index": 0, "message": message}]}


def test_parse_loop_entry_reads_reasoning_output_and_calls():
    request = {
        "model": "m",
        "messages": [
            {"role": "system", "content": "s"},
            {"role": "user", "content": "u"},
            {"role": "assistant", "content": "a"},
        ],
        "tools": [_tool("read_file"), _tool("write_file")],
    }
    message = {
        "role": "assistant",
        "reasoning_content": "Look at the listing first.",
        "content": "Listing the directory.",
        "tool_calls": [
            {
                "id": "call_1",
                "type": "function",
                "function": {"name": "list_dir", "arguments": '{"path": "."}'},
            },
            {
                "id": "call_2",
                "type": "function",
                "function": {"name": "validate", "arguments": '{"path": "agent.py"}'},
            },
        ],
    }
    raw = _line(request, _reply(message))
    r = parse_line(raw)
    assert r.kind == "loop"
    assert r.has_reply
    assert r.reasoning == "Look at the listing first."
    assert r.output == "Listing the directory."
    assert [c.name for c in r.calls] == ["list_dir", "validate"]
    assert r.calls[0].pos == 1
    assert r.calls[1].pos == 2
    assert r.calls[0].call_id == "call_1"
    assert r.calls[1].arguments == '{"path": "agent.py"}'
    assert r.tools == ["read_file", "write_file"]
    assert r.model == "m"
    assert len(r.messages) == 3
    assert r.sha == hashlib.sha256(raw).hexdigest()
    assert r.raw == raw
    assert r.epoch is not None
    assert r.stream == "core"
    assert outcome_label(r) == "Reply recorded"


def test_reasoning_field_falls_back_to_reasoning():
    request = {"messages": [{"role": "user", "content": "u"}], "tools": [_tool("done")]}
    r = parse_line(_line(request, _reply({"role": "assistant", "reasoning": "Only this."})))
    assert r.reasoning == "Only this."
    assert r.output is None
    assert r.calls == []


def test_error_entry_outcome_uses_error_code():
    request = {"messages": [{"role": "user", "content": "u"}], "tools": [_tool("done")]}
    r = parse_line(_line(request, {"error": {"message": "rate limited", "code": 429}}))
    assert r.has_reply is False
    assert r.status == 429
    assert r.error == "rate limited"
    assert outcome_label(r) == "HTTP 429"

    r = parse_line(_line(request, {"error": {"message": "bad request"}}))
    assert r.has_reply is False
    assert r.status is None
    assert outcome_label(r) == "Request error"

    r = parse_line(_line(request, {"error": {"message": "odd", "code": "429"}}))
    assert r.status is None
    assert outcome_label(r) == "Request error"

    r = parse_line(_line(request, {"id": "gen-1"}))
    assert r.has_reply is False
    assert r.error is None
    assert outcome_label(r) == "No reply recorded"


def test_subcall_and_stream_kinds():
    two = {"messages": [{"role": "system", "content": "s"}, {"role": "user", "content": "u"}]}
    reply = _reply({"role": "assistant", "content": "4"})
    assert parse_line(_line(two, reply)).kind == "subcall"
    assert parse_line(_line(two, reply, stream="scout")).kind == "stream"
    tooled = {"messages": [{"role": "user", "content": "u"}], "tools": [_tool("done")]}
    r = parse_line(_line(tooled, reply, stream="scout"))
    assert r.kind == "stream"
    assert r.stream == "scout"


def test_unreadable_lines_keep_distinct_keys():
    r = parse_line(b"not json")
    sha = hashlib.sha256(b"not json").hexdigest()
    assert r.kind == "unreadable"
    assert r.epoch is None
    assert r.sha == sha
    assert r.has_reply is False
    assert entry_key(sha, 1) == sha
    assert entry_key(sha, 2) == sha + "~2"
    assert split_key(sha) == (sha, 1)
    assert split_key(sha + "~2") == (sha, 2)
    for bad in ("zz", sha + "~1", sha + "~0", sha + "~", sha.upper(), sha + "~2~3"):
        with pytest.raises(ValueError):
            split_key(bad)


def test_non_object_and_requestless_records_are_unreadable():
    assert parse_line(b"[1, 2]").kind == "unreadable"
    r = parse_line(b'{"timestamp": "2026-09-28T12:00:00Z", "stream": "core"}')
    assert r.kind == "unreadable"
    assert r.epoch is not None


def test_truncated_record_keeps_prefix_timestamp():
    r = parse_line(b'{"timestamp": "2026-09-28T12:00:00Z", "stream": "core", "req')
    assert r.kind == "unreadable"
    assert r.epoch is not None


def test_message_text_reads_strings_and_text_parts():
    assert message_text({"role": "user", "content": "plain"}) == "plain"
    parts = [
        {"type": "text", "text": "one"},
        {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}},
        {"type": "text", "text": "two"},
    ]
    assert message_text({"role": "user", "content": parts}) == "one\ntwo"
    assert message_text({"role": "assistant", "content": None}) == ""
    assert message_text({"role": "assistant"}) == ""


def test_arg_summary_rules():
    assert (
        arg_summary("write_file", '{"mode":"replace","line_number":42,"text":"x"}')
        == "replace line 42"
    )
    quoted = arg_summary("count_words", '{"text":"THE THIRD CHAPTER of a long book"}')
    assert quoted.startswith('"THE THIRD CHAPTER')
    assert len(quoted) <= 62
    assert arg_summary("list_dir", '{"path":"."}') == "."
    assert arg_summary("x", "{bad").endswith(" (unparsed)")


def test_arg_summary_caps_and_falls_back():
    long = arg_summary("count_words", json.dumps({"text": "word " * 40}))
    assert long.startswith('"') and long.endswith('…"')
    assert len(long) == 62
    assert arg_summary("tool", '{"other": "first", "path": "/state"}') == "/state"
    assert arg_summary("tool", '{"n": 3, "label": "value"}') == "value"
    assert arg_summary("migrate", "{}") == ""
    unparsed = arg_summary("x", "{" + "y" * 100)
    assert unparsed == "{" + "y" * 39 + " (unparsed)"


def test_first_line_caps():
    assert first_line("\n\nfirst\nsecond") == "first"
    capped = first_line("x" * 200)
    assert len(capped) == 120 and capped.endswith("…")
    assert first_line("") == ""


def test_page_and_bounded():
    assert FIELD_PAGE_CHARS == 16_384
    text = "a" * 40000
    result = page(text, 2)
    assert {k: result[k] for k in ("page", "pages", "chars")} == {
        "page": 2,
        "pages": 3,
        "chars": 40000,
    }
    assert len(result["text"]) == 16_384
    assert page(text, 3)["text"] == "a" * (40000 - 2 * 16_384)
    assert page("", 1) == {"text": "", "page": 1, "pages": 1, "chars": 0}
    assert bounded("1\n2\n3", 2, 100) == {"text": "1\n2", "lines_shown": 2, "lines_total": 3}
    capped = bounded("abcdef\nghi", 5, 4)
    assert capped == {"text": "abc…", "lines_shown": 1, "lines_total": 2}
    assert bounded("", 5, 100) == {"text": "", "lines_shown": 0, "lines_total": 0}
