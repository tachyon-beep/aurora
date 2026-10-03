"""First observation: which messages of a loop request the previous one had not sent.

Every loop request re-sends the agent's window, so one message appears in many entries.
The chassis only appends to the history, drops its oldest messages, keeps the system
messages and the first user message pinned at the front, and rewrites the text of some
messages in the send view (condensed duplicate results, repaired pairing). Equal text
cannot tell a carried-over message from an identical new one, so each message's status
is decided from evidence: the previous reply as an anchor, an in-order match against a
refused attempt, or a tool_call_id unique to both windows. A message the evidence cannot
place is reported as ambiguous instead of being guessed new or carried.
"""

import difflib
import json
from collections import Counter, defaultdict, deque
from dataclasses import asdict, dataclass, fields

from aurora_history.records import Record, message_text

NEW = "new"
CARRIED = "carried"
SHOWN_DIFFERENTLY = "shown_differently"
AMBIGUOUS = "ambiguous"
RESPONSE = "response"


@dataclass(frozen=True)
class Observed:
    """One message of a request; pos is its 0-based index in Record.messages."""

    pos: int
    role: str
    status: str
    tool_call_id: str | None
    name: str | None
    text: str
    first_text: str | None


@dataclass(frozen=True)
class Observation:
    messages: list[Observed]
    sent: int
    prev_sent: int | None
    new: int
    ambiguous: int
    shown_differently: int
    not_sent_again: int | None
    identical: bool

    def to_counts(self) -> dict:
        """Every field but the messages, for the entry's stored input counts."""
        return {f.name: getattr(self, f.name) for f in fields(self) if f.name != "messages"}

    def stored(self) -> list[dict]:
        """The messages this request is the first record of, or cannot be placed."""
        return [asdict(m) for m in self.messages if m.status not in (CARRIED, RESPONSE)]


def _key(message: dict) -> str:
    return json.dumps(message, sort_keys=True)


def _str(value) -> str | None:
    return value if isinstance(value, str) else None


def _role(message: dict) -> str:
    return _str(message.get("role")) or ""


def _result_id(message: dict) -> str | None:
    """The tool_call_id of a tool message; other messages answer no call."""
    if _role(message) != "tool":
        return None
    return _str(message.get("tool_call_id")) or None


def _call_ids(message: dict) -> set:
    tool_calls = message.get("tool_calls")
    return {
        tc.get("id")
        for tc in (tool_calls if isinstance(tool_calls, list) else [])
        if isinstance(tc, dict)
    }


def _results_by_id(messages: list[dict], window: list[int]) -> dict[str, list[int]]:
    found = defaultdict(list)
    for i in window:
        result_id = _result_id(messages[i])
        if result_id is not None:
            found[result_id].append(i)
    return found


def _reasoning_content(raw: bytes) -> str | None:
    """The reply's reasoning_content field alone; Record.reasoning also falls back to reasoning."""
    try:
        entry = json.loads(raw.decode("utf-8", errors="replace"))
    except (ValueError, RecursionError):
        return None
    response = entry.get("response") if isinstance(entry, dict) else None
    choices = response.get("choices") if isinstance(response, dict) else None
    choice = choices[0] if isinstance(choices, list) and choices else None
    message = choice.get("message") if isinstance(choice, dict) else None
    value = message.get("reasoning_content") if isinstance(message, dict) else None
    return value if isinstance(value, str) else None


def _anchor(prev: Record, messages: list[dict], window: list[int]) -> int | None:
    """The previous reply's position, which can only be the last assistant message.

    A reply without calls is matched by the content the chassis stores for it in the
    history: the response text, else its reasoning_content, else the empty string. The
    chassis reads no other reasoning field, so the text alone is accepted too.
    """
    last = next((i for i in reversed(window) if _role(messages[i]) == "assistant"), None)
    if last is None:
        return None
    ids = _call_ids(messages[last])
    if prev.calls:
        return last if ids == {call.call_id for call in prev.calls} else None
    if ids:
        return None
    stored = {prev.output or _reasoning_content(prev.raw) or "", prev.output or ""}
    return last if message_text(messages[last]) in stored else None


def observe(prev: Record | None, cur: Record) -> Observation:
    """Compare a loop request's window with the previous loop entry's, in index order.

    With no previous entry the whole window is first observed here. Assistant messages
    are earlier responses, already recorded as such, and never count as input.
    """
    cur_msgs = cur.messages
    prev_msgs = prev.messages if prev is not None else []
    cur_keys = [_key(m) for m in cur_msgs]
    prev_keys = [_key(m) for m in prev_msgs]
    status: list[str | None] = [RESPONSE if _role(m) == "assistant" else None for m in cur_msgs]
    first_text: list[str | None] = [None] * len(cur_msgs)

    def differently(i: int, j: int) -> None:
        status[i] = SHOWN_DIFFERENTLY
        first_text[i] = message_text(prev_msgs[j])

    # System messages are pinned and never evicted: a rise in a count is the only news.
    prev_system = Counter(k for m, k in zip(prev_msgs, prev_keys) if _role(m) == "system")
    cur_system = defaultdict(list)
    for i, m in enumerate(cur_msgs):
        if _role(m) == "system":
            cur_system[cur_keys[i]].append(i)
    for key, positions in cur_system.items():
        carried = min(len(positions), prev_system[key])
        for n, i in enumerate(positions):
            status[i] = CARRIED if n < carried else NEW
    cur_rest = [i for i, m in enumerate(cur_msgs) if _role(m) != "system"]
    prev_rest = [j for j, m in enumerate(prev_msgs) if _role(m) != "system"]

    cur_first = next((i for i in cur_rest if _role(cur_msgs[i]) == "user"), None)
    prev_first = next((j for j in prev_rest if _role(prev_msgs[j]) == "user"), None)
    if prev is not None and cur_first is not None and prev_first is not None:
        if cur_keys[cur_first] == prev_keys[prev_first]:
            status[cur_first] = CARRIED
        else:
            differently(cur_first, prev_first)
        cur_rest.remove(cur_first)
        prev_rest.remove(prev_first)

    not_sent_again = None
    if prev is None:
        for i in cur_rest:
            if status[i] is None:
                status[i] = NEW
    elif not prev.has_reply:
        # A refused attempt: the loop appended nothing, so match the windows in order.
        matcher = difflib.SequenceMatcher(
            a=[prev_keys[j] for j in prev_rest],
            b=[cur_keys[i] for i in cur_rest],
            autojunk=False,
        )
        prev_matched = [False] * len(prev_rest)
        cur_matched = [False] * len(cur_rest)
        for block in matcher.get_matching_blocks():
            for n in range(block.size):
                prev_matched[block.a + n] = True
                cur_matched[block.b + n] = True
        unmatched_results = defaultdict(deque)
        for x, j in enumerate(prev_rest):
            result_id = _result_id(prev_msgs[j])
            if not prev_matched[x] and result_id is not None:
                unmatched_results[result_id].append(x)
        for y, i in enumerate(cur_rest):
            if status[i] is not None:
                continue
            result_id = _result_id(cur_msgs[i])
            if cur_matched[y]:
                status[i] = CARRIED
            elif result_id is not None and unmatched_results[result_id]:
                x = unmatched_results[result_id].popleft()
                prev_matched[x] = True
                j = prev_rest[x]
                if message_text(prev_msgs[j]) != message_text(cur_msgs[i]):
                    differently(i, j)
                else:
                    status[i] = CARRIED
            else:
                status[i] = NEW
        # An occurrence shown differently was still sent; only input occurrences count.
        not_sent_again = sum(
            1
            for x, j in enumerate(prev_rest)
            if not prev_matched[x] and _role(prev_msgs[j]) != "assistant"
        )
    else:
        cur_results = _results_by_id(cur_msgs, cur_rest)
        prev_results = _results_by_id(prev_msgs, prev_rest)

        def unique_result(i: int) -> int | None:
            """The previous window's message for a tool result unique to both windows."""
            result_id = _result_id(cur_msgs[i])
            if result_id is None or len(cur_results[result_id]) != 1:
                return None
            matches = prev_results.get(result_id, [])
            return matches[0] if len(matches) == 1 else None

        def carry(i: int) -> None:
            j = unique_result(i)
            if j is not None and message_text(prev_msgs[j]) != message_text(cur_msgs[i]):
                differently(i, j)
            else:
                status[i] = CARRIED

        anchor = _anchor(prev, cur_msgs, cur_rest)
        if anchor is not None:
            for i in cur_rest:
                if status[i] is None:
                    if i > anchor:
                        status[i] = NEW
                    else:
                        carry(i)
            prev_input = sum(1 for j in prev_rest if _role(prev_msgs[j]) != "assistant")
            sent_again = sum(
                1 for i in cur_rest if i < anchor and status[i] in (CARRIED, SHOWN_DIFFERENTLY)
            )
            not_sent_again = max(0, prev_input - sent_again)
        else:
            for i in cur_rest:
                if status[i] is None:
                    if unique_result(i) is not None:
                        carry(i)
                    else:
                        status[i] = AMBIGUOUS

    messages = [
        Observed(
            pos=i,
            role=_role(m),
            status=status[i],
            tool_call_id=_str(m.get("tool_call_id")),
            name=_str(m.get("name")),
            text=message_text(m),
            first_text=first_text[i],
        )
        for i, m in enumerate(cur_msgs)
    ]
    counts = Counter(status)
    return Observation(
        messages=messages,
        sent=len(cur_msgs),
        prev_sent=len(prev_msgs) if prev is not None else None,
        new=counts[NEW],
        ambiguous=counts[AMBIGUOUS],
        shown_differently=counts[SHOWN_DIFFERENTLY],
        not_sent_again=not_sent_again,
        identical=prev is not None and prev_keys == cur_keys,
    )


def observe_whole(cur: Record) -> Observation:
    """A window with nothing before it to compare with, such as a life's first loop entry."""
    return observe(None, cur)
