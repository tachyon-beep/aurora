import copy

import chassis


def _tool(name, content, call_id="c"):
    return {"role": "tool", "tool_call_id": call_id, "name": name, "content": content}


def test_new_duplicate_preserves_the_sent_prefix():
    long_content = "x" * 3000
    msgs = [
        _tool("read_file", long_content, "a"),
        {"role": "assistant", "content": "between"},
        _tool("read_file", long_content, "b"),
    ]
    previous = chassis.condense_duplicate_tool_results(msgs[:2])
    out = chassis.condense_duplicate_tool_results(msgs)
    assert out[:2] == previous
    assert out[0]["content"] == long_content
    assert out[2]["tool_call_id"] == "b"
    assert "read_file result #1" in out[2]["content"]


def test_short_duplicates_are_left_unchanged():
    short_content = "x" * 1999
    msgs = [
        _tool("read_file", short_content, "a"),
        _tool("read_file", short_content, "b"),
    ]
    out = chassis.condense_duplicate_tool_results(msgs)
    assert out[0]["content"] == short_content
    assert out[1]["content"] == short_content


def test_non_tool_messages_pass_through_untouched():
    long_content = "y" * 3000
    msgs = [
        {"role": "user", "content": long_content},
        {"role": "user", "content": long_content},
        {"role": "assistant", "content": long_content},
    ]
    out = chassis.condense_duplicate_tool_results(msgs)
    assert out == msgs


def test_input_list_and_dicts_are_not_mutated():
    long_content = "z" * 3000
    msgs = [
        _tool("read_file", long_content, "a"),
        _tool("read_file", long_content, "b"),
    ]
    snapshot = copy.deepcopy(msgs)
    out = chassis.condense_duplicate_tool_results(msgs)
    assert msgs == snapshot
    assert out is not msgs
    assert out[1] is not msgs[1]


def test_same_content_under_different_tool_names_is_not_a_duplicate():
    long_content = "w" * 3000
    msgs = [
        _tool("read_file", long_content, "a"),
        _tool("list_dir", long_content, "b"),
    ]
    out = chassis.condense_duplicate_tool_results(msgs)
    assert out[0]["content"] == long_content
    assert out[1]["content"] == long_content


def test_repeats_identify_the_matching_output_among_several_results():
    msgs = [
        _tool("read", "short", "a"),
        _tool("read", "x" * 2000, "b"),
        _tool("other", "x" * 2000, "c"),
        _tool("read", "y" * 2000, "d"),
        _tool("read", "x" * 2000, "e"),
        _tool("read", "x" * 2000, "f"),
    ]
    out = chassis.condense_duplicate_tool_results(msgs)
    assert out[:4] == msgs[:4]
    assert all("read result #2" in m["content"] for m in out[-2:])
    assert out[:5] == chassis.condense_duplicate_tool_results(msgs[:5])


def test_matching_truncated_outputs_do_not_imply_the_originals_were_identical():
    prefix = "a" * 2500 + "[tool output truncated]"
    messages = [_tool("read", prefix, "a"), _tool("read", prefix, "b")]
    assert chassis.condense_duplicate_tool_results(messages) == messages
