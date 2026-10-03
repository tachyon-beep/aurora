import gzip
import json
from collections import Counter

import chassis
from aurora_history.fixtures import build_fixture
from aurora_history.observe import observe, observe_whole
from aurora_history.records import parse_line

SYSTEM = {
    "role": "system",
    "content": "A tool registry is attached. Each tool call returns a text result.",
}
USER = {"role": "user", "content": "Begin."}
NOTICE = {"role": "user", "content": "Session resumed after a restart."}
VALID = "agent.py: no syntax errors"
LISTING = "\n".join(f"[file] module_{n:02d}.py" for n in range(20))


def _tool(name):
    return {"type": "function", "function": {"name": name, "parameters": {"type": "object"}}}


def _calls(call_ids, name):
    return [
        {"id": call_id, "type": "function", "function": {"name": name, "arguments": "{}"}}
        for call_id in call_ids
    ]


def _assistant(*call_ids, content="", name="list_dir"):
    """An assistant message as the chassis appends it to the history."""
    message = {"role": "assistant", "content": content}
    if call_ids:
        message["tool_calls"] = _calls(call_ids, name)
    return message


def _result(call_id, content, name="list_dir"):
    return {"role": "tool", "tool_call_id": call_id, "name": name, "content": content}


def _record(
    messages,
    *call_ids,
    content=None,
    reasoning=None,
    reasoning_key="reasoning_content",
    refused=False,
    name="list_dir",
):
    """A loop entry sending messages; its reply makes the given calls, or it is refused."""
    request = {"model": "m", "messages": messages, "tools": [_tool("list_dir")]}
    if refused:
        response = {"error": {"message": "Rate limit exceeded", "code": 429}}
    else:
        reply = {"role": "assistant", "content": content}
        if reasoning is not None:
            reply[reasoning_key] = reasoning
        if call_ids:
            reply["tool_calls"] = _calls(call_ids, name)
        response = {"choices": [{"index": 0, "message": reply}]}
    entry = {
        "timestamp": "2026-09-28T12:00:00Z",
        "stream": "core",
        "request": request,
        "response": response,
    }
    return parse_line(json.dumps(entry).encode("utf-8"))


def _statuses(observation):
    return [m.status for m in observation.messages]


def test_anchor_marks_messages_after_previous_reply_new():
    window = [SYSTEM, USER, _assistant("c1"), _result("c1", LISTING)]
    prev = _record(window, "c2", name="validate")
    cur = _record(window + [_assistant("c2", name="validate"), _result("c2", VALID, "validate")])

    obs = observe(prev, cur)

    assert _statuses(obs) == ["carried", "carried", "response", "carried", "response", "new"]
    assert (obs.sent, obs.prev_sent, obs.new, obs.not_sent_again) == (6, 4, 1, 0)
    assert (obs.ambiguous, obs.shown_differently, obs.identical) == (0, 0, False)
    assert obs.stored() == [
        {
            "pos": 5,
            "role": "tool",
            "status": "new",
            "tool_call_id": "c2",
            "name": "validate",
            "text": VALID,
            "first_text": None,
        }
    ]


def test_reply_without_calls_anchors_by_content():
    window = [SYSTEM, USER, _assistant("c1"), _result("c1", LISTING)]
    prev = _record(window, content="Stopping here.")
    cur = _record(window + [_assistant(content="Stopping here."), NOTICE])

    obs = observe(prev, cur)

    assert _statuses(obs)[-2:] == ["response", "new"]
    assert (obs.new, obs.ambiguous, obs.not_sent_again) == (1, 0, 0)


def test_reply_with_only_reasoning_anchors_by_stored_reasoning():
    """The chassis stores content or reasoning or "" as the history message's content."""
    window = [SYSTEM, USER, _assistant("c1"), _result("c1", LISTING)]
    prev = _record(window, content="", reasoning="Nothing further to check.")
    assert prev.output is None
    cur = _record(window + [_assistant(content="Nothing further to check."), NOTICE])

    obs = observe(prev, cur)

    assert _statuses(obs)[-2:] == ["response", "new"]
    assert (obs.new, obs.ambiguous, obs.not_sent_again) == (1, 0, 0)


def test_reply_with_only_a_reasoning_field_anchors_on_empty_content():
    """The chassis keeps reasoning_content only, so a reasoning field leaves the content empty."""
    window = [SYSTEM, USER, _assistant("c1"), _result("c1", LISTING)]
    prev = _record(window, content="", reasoning="Nothing further.", reasoning_key="reasoning")
    assert prev.reasoning == "Nothing further."
    cur = _record(window + [_assistant(content=""), NOTICE])

    obs = observe(prev, cur)

    assert _statuses(obs)[-2:] == ["response", "new"]
    assert (obs.new, obs.ambiguous, obs.not_sent_again) == (1, 0, 0)


def test_reply_with_no_text_anchors_on_empty_content():
    window = [SYSTEM, USER, _assistant("c1"), _result("c1", LISTING)]
    prev = _record(window, content=None)
    cur = _record(window + [_assistant(content=""), NOTICE])

    obs = observe(prev, cur)

    assert _statuses(obs)[-2:] == ["response", "new"]
    assert (obs.new, obs.ambiguous) == (1, 0)


def test_identical_retry_observes_nothing():
    window = [SYSTEM, USER, _assistant("c1"), _result("c1", LISTING)]
    prev = _record(window, refused=True)
    cur = _record(window, "c2")

    obs = observe(prev, cur)

    assert _statuses(obs) == ["carried", "carried", "response", "carried"]
    assert (obs.new, obs.shown_differently, obs.ambiguous, obs.not_sent_again) == (0, 0, 0, 0)
    assert obs.identical is True
    assert obs.stored() == []


def test_repaired_retry_is_shown_differently():
    prev = _record([SYSTEM, USER, _assistant("c1"), _result("c1", "[file] agent.py")], refused=True)
    cur = _record([SYSTEM, USER, _assistant("c1"), _result("c1", "result unavailable")], "c2")

    obs = observe(prev, cur)

    assert (obs.shown_differently, obs.new, obs.not_sent_again) == (1, 0, 0)
    assert obs.identical is False
    [stored] = obs.stored()
    assert stored["pos"] == 3
    assert stored["status"] == "shown_differently"
    assert stored["text"] == "result unavailable"
    assert stored["first_text"] == "[file] agent.py"


def test_refused_retry_result_with_same_text_is_carried():
    """A result whose message changed shape but not text is the same occurrence, unchanged."""
    parts = {
        "role": "tool",
        "tool_call_id": "c1",
        "name": "list_dir",
        "content": [{"type": "text", "text": "[file] agent.py"}],
    }
    prev = _record([SYSTEM, USER, _assistant("c1"), parts], refused=True)
    cur = _record([SYSTEM, USER, _assistant("c1"), _result("c1", "[file] agent.py")], "c2")

    obs = observe(prev, cur)

    assert _statuses(obs) == ["carried", "carried", "response", "carried"]
    assert obs.messages[3].first_text is None
    assert (obs.new, obs.shown_differently, obs.not_sent_again, obs.identical) == (0, 0, 0, False)
    assert obs.stored() == []


def test_refused_retry_counts_messages_lost_from_the_front():
    prev = _record(
        [
            SYSTEM,
            USER,
            _assistant("c1"),
            _result("c1", LISTING),
            _assistant("c2"),
            _result("c2", "(empty directory)"),
        ],
        refused=True,
    )
    cur = _record([SYSTEM, USER, _assistant("c2"), _result("c2", "(empty directory)")], "c3")

    obs = observe(prev, cur)

    assert _statuses(obs) == ["carried", "carried", "response", "carried"]
    assert (obs.sent, obs.prev_sent, obs.new, obs.not_sent_again) == (4, 6, 0, 1)


def test_changed_first_user_message_is_shown_differently():
    window = [SYSTEM, USER, _assistant("c1"), _result("c1", LISTING)]
    prev = _record(window, "c2")
    resumed = {"role": "user", "content": "Begin again."}
    cur = _record(
        [SYSTEM, resumed, _assistant("c1"), _result("c1", LISTING)]
        + [_assistant("c2"), _result("c2", VALID)]
    )

    obs = observe(prev, cur)

    assert _statuses(obs) == [
        "carried",
        "shown_differently",
        "response",
        "carried",
        "response",
        "new",
    ]
    assert obs.messages[1].text == "Begin again."
    assert obs.messages[1].first_text == USER["content"]
    assert (obs.new, obs.shown_differently, obs.not_sent_again) == (1, 1, 0)


def test_note_added_to_refused_retry_is_new():
    window = [SYSTEM, USER, _assistant("c1"), _result("c1", LISTING)]
    prev = _record(window, refused=True)
    cur = _record(window + [NOTICE], "c2")

    obs = observe(prev, cur)

    assert _statuses(obs) == ["carried", "carried", "response", "carried", "new"]
    assert (obs.new, obs.not_sent_again, obs.identical) == (1, 0, False)


def test_condensed_earlier_result_is_shown_differently_not_new():
    assert len(LISTING) >= 200
    history = [
        SYSTEM,
        USER,
        _assistant("c1"),
        _result("c1", LISTING),
        _assistant("c2", name="validate"),
        _result("c2", VALID, "validate"),
    ]
    prev = _record(chassis.condense_duplicate_tool_results(history), "c3")
    history += [_assistant("c3"), _result("c3", LISTING)]
    cur = _record(chassis.condense_duplicate_tool_results(history))

    obs = observe(prev, cur)

    assert cur.messages[3]["content"] == "duplicate of a more recent list_dir result"
    assert obs.messages[3].status == "shown_differently"
    assert obs.messages[3].first_text == LISTING
    assert obs.messages[7].status == "new"
    assert obs.messages[7].text == LISTING
    assert (obs.new, obs.shown_differently, obs.not_sent_again) == (1, 1, 0)


def test_system_message_rise_is_first_observed_with_and_without_anchor():
    window = [SYSTEM, USER, _assistant("c1"), _result("c1", LISTING)]
    prev = _record(window, "c2")

    anchored = observe(
        prev,
        _record(
            [SYSTEM, SYSTEM, USER, _assistant("c1"), _result("c1", LISTING)]
            + [_assistant("c2"), _result("c2", "(empty directory)")]
        ),
    )
    assert _statuses(anchored) == [
        "carried",
        "new",
        "carried",
        "response",
        "carried",
        "response",
        "new",
    ]
    assert (anchored.new, anchored.ambiguous, anchored.not_sent_again) == (2, 0, 0)

    unanchored = observe(prev, _record([SYSTEM, SYSTEM, USER, NOTICE]))
    assert _statuses(unanchored) == ["carried", "new", "carried", "ambiguous"]
    assert (unanchored.new, unanchored.ambiguous) == (1, 1)
    assert unanchored.not_sent_again is None


def test_notice_after_anchor_is_new_but_ambiguous_without_anchor():
    window = [SYSTEM, USER, _assistant("c1"), _result("c1", LISTING)]
    prev = _record(window, "c2")

    kept = observe(prev, _record(window + [_assistant("c2"), _result("c2", LISTING), NOTICE]))
    assert kept.messages[-1].status == "new"
    assert kept.ambiguous == 0

    evicted = observe(prev, _record([SYSTEM, USER, NOTICE]))
    assert evicted.messages[-1].status == "ambiguous"
    assert evicted.messages[-1].text == NOTICE["content"]
    assert (evicted.ambiguous, evicted.new) == (1, 0)
    assert evicted.not_sent_again is None
    assert [m["status"] for m in evicted.stored()] == ["ambiguous"]


def test_no_anchor_matches_tool_results_by_unique_id():
    prev = _record(
        [
            SYSTEM,
            USER,
            _assistant("c1"),
            _result("c1", LISTING),
            _assistant("c2"),
            _result("c2", "(empty directory)"),
        ],
        "c3",
    )
    cur = _record(
        [
            SYSTEM,
            USER,
            _assistant("c1"),
            _result("c1", "result unavailable"),
            _assistant("c2"),
            _result("c2", "(empty directory)"),
            _result("c9", "(empty directory)"),
        ]
    )

    obs = observe(prev, cur)

    assert _statuses(obs) == [
        "carried",
        "carried",
        "response",
        "shown_differently",
        "response",
        "carried",
        "ambiguous",
    ]
    assert obs.messages[3].first_text == LISTING
    assert (obs.new, obs.ambiguous, obs.shown_differently) == (0, 1, 1)
    assert obs.not_sent_again is None


def test_counts_report_matched_not_sent_again():
    prev = _record(
        [
            SYSTEM,
            USER,
            _assistant("c1"),
            _result("c1", LISTING),
            _assistant("c2"),
            _result("c2", "(empty directory)"),
        ],
        "c3",
        "c4",
    )
    cur = _record(
        [
            SYSTEM,
            USER,
            _assistant("c2"),
            _result("c2", "(empty directory)"),
            _assistant("c3", "c4"),
            _result("c3", "[file] notes.md"),
            _result("c4", "[file] agent.py"),
        ]
    )

    obs = observe(prev, cur)

    assert obs.to_counts() == {
        "sent": 7,
        "prev_sent": 6,
        "new": 2,
        "ambiguous": 0,
        "shown_differently": 0,
        "not_sent_again": 1,
        "identical": False,
    }
    assert json.loads(json.dumps(obs.to_counts())) == obs.to_counts()
    assert json.loads(json.dumps(obs.stored())) == obs.stored()


def test_observe_whole_marks_every_input_new():
    cur = _record(
        [
            SYSTEM,
            USER,
            _assistant("c1"),
            _result("c1", LISTING),
            _assistant("c2"),
            _result("c2", "(empty directory)"),
        ]
    )

    obs = observe_whole(cur)

    assert _statuses(obs) == ["new", "new", "response", "new", "response", "new"]
    assert (obs.sent, obs.new, obs.ambiguous, obs.shown_differently) == (6, 4, 0, 0)
    assert obs.prev_sent is None
    assert obs.not_sent_again is None
    assert obs.identical is False
    assert [m["pos"] for m in obs.stored()] == [0, 1, 3, 5]
    assert observe(None, cur) == obs


def test_fixture_observes_each_tool_result_once(tmp_path):
    fixture = build_fixture(tmp_path)
    lines = []
    for path in sorted(fixture.transcripts.glob("*.gz")):
        lines += gzip.decompress(path.read_bytes()).splitlines()
    lines += (fixture.transcripts / "agent_life_transcript.jsonl").read_bytes().splitlines()
    loop = [r for r in map(parse_line, filter(None, lines)) if r.kind == "loop"]

    observations = [observe(prev, cur) for prev, cur in zip([None] + loop, loop)]

    assert all(obs.ambiguous == 0 for obs in observations)
    assert sum(obs.identical for obs in observations) == 1
    first_seen = Counter(
        m["tool_call_id"]
        for obs in observations
        for m in obs.stored()
        if m["role"] == "tool" and m["status"] == "new"
    )
    sent = {m.tool_call_id for obs in observations for m in obs.messages if m.role == "tool"}
    assert set(first_seen) == sent
    assert set(first_seen.values()) == {1}
