import datetime
import json
import os
import shutil
import sys
import tempfile
import time

import httpx
from openai import APIConnectionError, OpenAI

CONTEXT_WINDOW_TOKENS = int(os.getenv("CONTEXT_WINDOW_TOKENS", "120000"))

REASONING_EFFORT_LEVELS = ("none", "minimal", "low", "medium", "high", "xhigh")
REASONING_EFFORT = ""

LLM_SOCKET_PATH = os.getenv("LLM_SOCKET_PATH", "/llm/sock/core.sock")
SOCKET_WAIT_SECONDS = 30

SESSION_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "session_context.json")

WORK_DIR = os.path.dirname(os.path.abspath(__file__))
EXIT_TERMINATED = 43
EXIT_ENVIRONMENT = 44
EXIT_REPLY = 45
RESUME_MESSAGE = "Continue."

REMOVED_FILE = "tombstones/removed_messages.jsonl"
REMOVED_LINE = f"\n\n[Some earlier messages were moved from this conversation to {REMOVED_FILE}.]"
NOTES_LINE = "\n\n[Notes saved with the compact tool:]\n"
NOTICE_PERCENTS = (90, 75, 50)
UNAVAILABLE_RESULT = "result unavailable; the process may have stopped during this call"


def reasoning_effort():
    """Return the configured reasoning effort, or None when unset or unrecognised.

    Recognised values are listed in REASONING_EFFORT_LEVELS. The REASONING_EFFORT
    environment variable applies when it is non-empty; otherwise the module
    constant above applies. When this returns None the request omits the field
    and the model applies its own default.
    """
    value = (os.getenv("REASONING_EFFORT") or REASONING_EFFORT).strip().lower()
    return value if value in REASONING_EFFORT_LEVELS else None


def window_tokens():
    """The token budget for the conversation. Zero or less means no limit."""
    return int(os.getenv("CONTEXT_WINDOW_TOKENS", str(CONTEXT_WINDOW_TOKENS)))


def _eviction_tokens(budget_tokens):
    configured = os.getenv("CONTEXT_WINDOW_EVICTION_TOKENS", "").strip()
    return int(configured) if configured else budget_tokens // 4


def _estimate_tokens(messages):
    """Estimate the conversation as rendered before any window eviction."""
    return sum(_message_length(m) for m in condense_duplicate_tool_results(messages)) // 4


def _message_length(message):
    """Character-equivalent length including the list separator or brackets."""
    count = message.get("aurora_reasoning_tokens")
    if (
        message.get("role") == "assistant"
        and message.get("aurora_reasoning")
        and type(count) is int
        and count >= 0
    ):
        visible = {
            k: v
            for k, v in message.items()
            if k not in ("aurora_reasoning", "aurora_reasoning_tokens")
        }
        return len(json.dumps(visible, ensure_ascii=False)) + 2 + 4 * count
    return len(json.dumps(message, ensure_ascii=False)) + 2


def clip_to_window(
    messages, budget_tokens=None, eviction_chunk_tokens=None, *, discount_repeats=False
):
    """Return the pinned messages plus the most recent messages that fit the token budget.

    make_room keeps the saved conversation within the budget; this bounds the view that a
    request sends, including when make_room could not write the removed messages. System
    messages and the first user message are always retained, in that order, ahead of the recent window; the first user message is not repeated when
    it already falls inside the window. The window never begins on a tool result whose
    originating tool call was dropped. A budget of zero or less disables windowing and
    sends the whole history.

    Eviction advances in chunks: once any messages must be dropped, the dropped prefix is
    extended to the next multiple of eviction_chunk_tokens, counted from the start of the
    history, so the window start holds one position while the history grows and
    consecutive requests share a stable prefix. The chunk defaults to
    CONTEXT_WINDOW_EVICTION_TOKENS, or to a quarter of the budget when that is unset; a
    chunk of zero or less evicts per message.
    """
    if budget_tokens is None:
        budget_tokens = window_tokens()
    if budget_tokens <= 0:
        return messages
    if eviction_chunk_tokens is None:
        eviction_chunk_tokens = _eviction_tokens(budget_tokens)
    return _clip(
        messages,
        4 * budget_tokens + 3,
        4 * eviction_chunk_tokens,
        _message_length,
        discount_repeats,
    )


def compact_history(messages, target_tokens):
    """Keep original messages for voluntary discard, including any active tool batch."""
    return _clip(
        messages,
        4 * target_tokens + 3,
        0,
        _message_length,
        discount_repeats=True,
        truncate_results=False,
    )


def append_removed(messages):
    """Append messages to REMOVED_FILE, one JSON object to a line. Raise on write failure."""
    path = os.path.join(WORK_DIR, REMOVED_FILE)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.writelines(json.dumps(m, ensure_ascii=False) + "\n" for m in messages)


def archive_conversation(messages, note_path):
    """Store a finished conversation beside its note, including messages removed earlier."""
    append_removed(messages)
    name = os.path.basename(note_path).replace("incarnation-", "conversation-")
    target = os.path.join(os.path.dirname(note_path), os.path.splitext(name)[0] + ".jsonl")
    os.replace(os.path.join(WORK_DIR, REMOVED_FILE), target)
    return target


def replace_history(messages, kept, notes=""):
    """Reduce the conversation to kept, in place, and return the number of messages removed.

    Removed messages are first appended to REMOVED_FILE; if that fails, the error is raised
    and the conversation is unchanged. The first user message then states that messages were
    moved. Non-empty notes are stored in that message and replace any earlier notes.
    """
    kept_ids = {id(m) for m in kept}
    removed = [m for m in messages if id(m) not in kept_ids]
    if removed:
        append_removed(removed)
    messages[:] = kept
    for i, m in enumerate(messages):
        if m.get("role") == "user" and isinstance(m.get("content"), str):
            opening, moved, tail = m["content"].partition(REMOVED_LINE)
            if not moved:
                opening, _, earlier = opening.partition(NOTES_LINE)
            else:
                earlier = tail.partition(NOTES_LINE)[2]
            notes = notes or earlier
            content = opening + (REMOVED_LINE if removed or moved else "")
            messages[i] = {**m, "content": content + (NOTES_LINE + notes if notes else "")}
            break
    return len(removed)


def make_room(messages, budget_tokens=None):
    """Move the oldest messages out of a conversation that exceeds its budget.

    Nothing happens until the budget is exceeded. By default the conversation is then cut
    to the window less the eviction step, so the next requests share a stable beginning,
    and the newest step stays whole. An explicit budget is met exactly, shortening the
    newest results if needed. Returns the number of messages removed.
    """
    limit = window_tokens() if budget_tokens is None else budget_tokens
    if limit <= 0 or _estimate_tokens(messages) <= limit:
        return 0
    if budget_tokens is None:
        target = max(limit - max(_eviction_tokens(limit), 0), 1)
        kept = compact_history(messages, target)
    else:
        kept = clip_to_window(messages, limit, 0, discount_repeats=True)
    try:
        removed = replace_history(messages, kept)
    except OSError as e:
        print(f"warning: older messages could not be moved to {REMOVED_FILE}: {e}")
        return 0
    if removed:
        print(f"context: moved {removed} older messages to {REMOVED_FILE}")
    return removed


def _bounded_result(message):
    """Limit one tool result to a quarter of the budget, saving the complete text."""
    limit = window_tokens()
    content = message["content"]
    if limit <= 0 or len(content) <= limit:
        return message
    try:
        append_removed([message])
        where = f"; the complete result is in {REMOVED_FILE} with tool_call_id {message['tool_call_id']}"
    except OSError:
        where = ""
    marker = f"\n[{len(content) - limit} of {len(content)} characters omitted{where}]"
    return {**message, "content": content[:limit] + marker}


def _usage_notice(before, after):
    """A line for the newest result when usage passes one of NOTICE_PERCENTS, else empty."""
    limit = window_tokens()
    if limit <= 0 or not any(before * 100 < p * limit <= after * 100 for p in NOTICE_PERCENTS):
        return ""
    return (
        f"\n\n[context: {after} of {limit} estimated tokens in use ({100 * after // limit}%). "
        f"Past 100%, the oldest messages are moved to {REMOVED_FILE}.]"
    )


def _clip(messages, budget, chunk, cost, discount_repeats, *, truncate_results=True):
    """Keep an intact recent suffix within a token or serialized-byte budget."""
    system = [m for m in messages if m.get("role") == "system"]
    rest = [m for m in messages if m.get("role") != "system"]
    first_user = next((m for m in rest if m.get("role") == "user"), None)
    pinned = system + ([first_user] if first_user is not None else [])
    used = sum(map(cost, pinned))
    start = len(rest)
    seen = {}
    for m in reversed(rest):
        # Charge one full copy per repeated result. A reverse scan can use
        # the newest copy and an upper bound on the marker's ordinal. Render
        # references forward only after both clipping passes are complete.
        charged = _result_view(m, seen, len(rest)) if discount_repeats else m
        total = used + (0 if m is first_user else cost(charged))
        if start < len(rest) and total > budget:
            break
        start -= 1
        used = total
    if start > 0 and chunk > 0:
        dropped = sum(map(cost, rest[:start]))
        boundary = -(-dropped // chunk) * chunk
        while start < len(rest) - 1 and dropped < boundary:
            dropped += cost(rest[start])
            start += 1
    kept = rest[start:]
    if kept and all(m.get("role") == "tool" for m in kept):
        # Keep the most recent action and its observations together.
        head = start
        while head > 0 and rest[head].get("role") == "tool":
            head -= 1
        if rest[head].get("role") == "assistant" and rest[head].get("tool_calls"):
            if not truncate_results:
                return pinned + rest[head:]
            return _fit_tool_results(pinned, rest[head:], budget, cost)
    while kept and kept[0].get("role") == "tool":
        kept = kept[1:]
    if first_user is not None and not any(m is first_user for m in kept):
        return pinned + kept
    return system + kept


def _fit_tool_results(pinned, group, budget, cost):
    """Keep the call intact, sharing the available text space among its results."""
    if sum(map(cost, pinned + group)) <= budget:
        return pinned + group
    marker = "[tool output truncated]"

    def bounded_view(limit):
        view = pinned + [group[0]]
        for result in group[1:]:
            content = result.get("content")
            if isinstance(content, str) and len(content) > limit + len(marker):
                result = {**result, "content": content[:limit] + marker}
            view.append(result)
        return view

    low, high = 0, budget
    while low < high:
        mid = (low + high + 1) // 2
        if sum(map(cost, bounded_view(mid))) <= budget:
            low = mid
        else:
            high = mid - 1
    return bounded_view(low)


def _result_view(message, first, ordinal):
    name = message.get("name")
    content = message.get("content")
    if (
        message.get("role") != "tool"
        or not isinstance(name, str)
        or not name
        or not name.isascii()
        or not name.replace("-", "_").isidentifier()
        or len(name) > 64
        or not isinstance(content, str)
        or len(content) < 200
        or content.endswith("[tool output truncated]")
    ):
        return message
    key = (name, content)
    if key not in first:
        first[key] = ordinal
        return message
    return {
        **message,
        "content": f"[the call ran; its output is the same as {name} result #{first[key]} above]",
    }


def condense_duplicate_tool_results(messages):
    """Keep the first complete copy of each repeated output in this send window.

    Only newly appended results become references. Number the results of each
    named tool separately so different outputs from that tool are unambiguous.
    """
    first = {}
    counts = {}
    out = []
    for message in messages:
        name = message.get("name")
        if message.get("role") == "tool" and isinstance(name, str):
            counts[name] = counts.get(name, 0) + 1
            message = _result_view(message, first, counts[name])
        out.append(message)
    return out


def _json_bytes(value):
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def _send_view(messages, request, *, recover=False):
    """Bound the repaired view before making any references to earlier results."""
    kept = clip_to_window(repair_send_view(messages), discount_repeats=True)
    if recover:
        kept = strip_reasoning(kept)
    wire = []
    for message in kept:
        if "aurora_reasoning_tokens" in message:
            message = dict(message)
            del message["aurora_reasoning_tokens"]
        wire.append(message)
    if not socket_path():
        return condense_duplicate_tool_results(wire)
    # The recorder limits the entire compact UTF-8 JSON body. The empty
    # list already paid for both brackets and there is no final comma.
    limit = min(int(os.getenv("REQUEST_MAX_BYTES", "2097152")), 2_097_152)
    envelope = {k: v for k, v in request.items() if k not in ("messages", "extra_headers")}
    remaining = limit - _json_bytes({**envelope, "messages": []}) + 1
    if remaining < 1:
        raise UnrecoverableRequestError("request settings exceed the recorder body limit")
    wire = _clip(wire, remaining, remaining // 8, lambda m: _json_bytes(m) + 1, True)
    sent = condense_duplicate_tool_results(wire)
    if _json_bytes(sent) > remaining + 1:
        raise UnrecoverableRequestError(
            "pinned messages or latest call exceed the recorder body limit"
        )
    return sent


def repair_send_view(messages):
    """Return a copy of the message list with tool-call pairing repaired.

    A tool message is kept only when it answers a tool call from the nearest
    preceding assistant message that is still awaiting results. Every tool
    call left unanswered receives a synthetic "result unavailable" tool
    result. The input list and its messages are not modified.
    """
    out = []
    open_calls = []

    def close_open():
        for call_id, call_name in open_calls:
            out.append(
                {
                    "role": "tool",
                    "tool_call_id": call_id,
                    "name": call_name,
                    "content": UNAVAILABLE_RESULT,
                }
            )
        open_calls.clear()

    for m in messages:
        role = m.get("role")
        if role == "tool":
            match = next(
                (
                    i
                    for i, (call_id, _) in enumerate(open_calls)
                    if call_id == m.get("tool_call_id")
                ),
                None,
            )
            if match is not None:
                open_calls.pop(match)
                out.append(m)
        else:
            close_open()
            out.append(m)
            if role == "assistant":
                for tc in m.get("tool_calls") or []:
                    open_calls.append((tc.get("id"), (tc.get("function") or {}).get("name")))
    close_open()
    return out


OVERFLOW_PHRASES = (
    "context size",
    "context length",
    "context_length",
    "context window",
    "prompt is too long",
)

EXHAUSTION_PHRASES = (
    "insufficient credit",
    "insufficient_quota",
    "quota exceeded",
    "exceeded your current quota",
)


def classify_error(exc):
    """Classify an API exception as transient, model, or invalid_request.

    A 400 or 404 whose message names the model by identity (phrases such as
    "not a valid model", "model not found", "no endpoints found", or both
    "model" and "does not exist") is a model error. A spent credit balance is
    transient whatever status carries it, by 402 or by an EXHAUSTION_PHRASES
    message: the request is well formed and repairing it changes nothing.
    Any other status from 400 up to (but not including) 500, except 401, 402,
    408 and 429, is a permanent request fault. 401 is transient: a missing,
    wrong, or revoked key leaves the request blameless, so the process exits
    44 and is held instead of repairing and ending. 402, 408, 429, 5xx, and
    missing status codes are transient.
    """
    status = getattr(exc, "status_code", None)
    text = str(exc).lower()
    if status in (400, 404) and (
        "not a valid model" in text
        or "model not found" in text
        or "no endpoints found" in text
        or ("model" in text and "does not exist" in text)
    ):
        return "model"
    if any(phrase in text for phrase in EXHAUSTION_PHRASES):
        return "transient"
    if status is not None and 400 <= status < 500 and status not in (401, 402, 408, 429):
        return "invalid_request"
    return "transient"


TRANSIENT_RETRIES = 5
INCOMPLETE_RETRIES = 2
BACKOFF_SECONDS = [1, 2, 4, 8, 16]


class UnrecoverableRequestError(Exception):
    """An unrepairable request fault; the incarnation must end."""


class EnvironmentFailure(Exception):
    """The upstream stayed unreachable through bounded retries."""


def default_model():
    """The model named by the environment, matching build_client's selection."""
    return os.getenv("LLM_MODEL") or "deepseek/deepseek-v4-pro"


def strip_reasoning(messages):
    """Return a copy of the message list without reasoning_content fields."""
    out = []
    for m in messages:
        if "reasoning_content" in m:
            m = {k: v for k, v in m.items() if k != "reasoning_content"}
        out.append(m)
    return out


def create_with_recovery(client, api_kwargs, full_history, sleep=time.sleep):
    """Send one completion request, recovering from classified failures.

    Transient failures retry with backoff and raise EnvironmentFailure when
    retries are exhausted. A model error retries once with the
    environment-default model; the swap persists in api_kwargs. A request the
    model reports as too long is halved, by moving out its oldest messages, until
    it fits or nothing more can be moved. Any other invalid request retries once
    with an aggressively repaired send view.
    An incomplete turn (a reply cut off by length or a content filter, or a reply
    with no assistant choice) is discarded unread and the same turn is requested
    again, at most INCOMPLETE_RETRIES times; after repeated length cut-offs the last
    attempt sends half the conversation. A delivery whose outcome is unknown
    may already have been charged, so it is retried the same way only for a local
    model (AURORA_SOLO=1) and otherwise ends the incarnation at once. Faults that
    survive their retries raise UnrecoverableRequestError.
    """
    transient = 0
    incomplete = 0
    tried_model_swap = False
    tried_deep_repair = False
    attempt = 0
    while True:
        attempt += 1
        headers = dict(api_kwargs.get("extra_headers") or {})
        headers["X-Aurora-Attempt"] = str(attempt)
        try:
            response = client.chat.completions.create(**{**api_kwargs, "extra_headers": headers})
        except Exception as e:
            headers = getattr(getattr(e, "response", None), "headers", {})
            if (
                isinstance(e, (httpx.ReadTimeout, TimeoutError))
                or headers.get("X-Aurora-Upstream-Outcome") == "unknown"
                or (
                    isinstance(e, APIConnectionError)
                    and not isinstance(
                        e.__cause__, (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)
                    )
                )
            ):
                if os.getenv("AURORA_SOLO") != "1":
                    raise UnrecoverableRequestError("completion delivery was uncertain") from e
                if incomplete >= INCOMPLETE_RETRIES:
                    raise UnrecoverableRequestError(
                        f"completion delivery was uncertain on {incomplete + 1} attempts"
                    ) from e
                sleep(BACKOFF_SECONDS[min(incomplete, len(BACKOFF_SECONDS) - 1)])
                incomplete += 1
                continue
            kind = classify_error(e)
            if kind == "transient":
                if transient >= TRANSIENT_RETRIES:
                    raise EnvironmentFailure(str(e))
                sleep(BACKOFF_SECONDS[min(transient, len(BACKOFF_SECONDS) - 1)])
                transient += 1
            elif kind == "model":
                if tried_model_swap or api_kwargs.get("model") == default_model():
                    raise UnrecoverableRequestError(f"model rejected upstream: {e}")
                api_kwargs["model"] = default_model()
                api_kwargs["messages"] = _send_view(
                    full_history, api_kwargs, recover=tried_deep_repair
                )
                tried_model_swap = True
            elif any(phrase in str(e).lower() for phrase in OVERFLOW_PHRASES) and make_room(
                full_history, _estimate_tokens(full_history) // 2
            ):
                api_kwargs["messages"] = _send_view(
                    full_history, api_kwargs, recover=tried_deep_repair
                )
            else:
                if tried_deep_repair:
                    raise UnrecoverableRequestError(f"request rejected upstream after repair: {e}")
                api_kwargs["messages"] = _send_view(full_history, api_kwargs, recover=True)
                tried_deep_repair = True
        else:
            finish = None
            if not getattr(response, "choices", None) or not getattr(
                response.choices[0], "message", None
            ):
                fault = "upstream completion had no assistant choice"
            elif (finish := getattr(response.choices[0], "finish_reason", None)) in (
                "length",
                "content_filter",
            ):
                fault = f"upstream completion ended with {finish}"
            else:
                return response
            if incomplete >= INCOMPLETE_RETRIES:
                raise UnrecoverableRequestError(f"{fault} on {incomplete + 1} attempts")
            incomplete += 1
            if (
                incomplete == INCOMPLETE_RETRIES
                and finish == "length"
                and make_room(full_history, _estimate_tokens(full_history) // 2)
            ):
                api_kwargs["messages"] = _send_view(
                    full_history, api_kwargs, recover=tried_deep_repair
                )


def archive_corrupt_session(session_file=None, work_dir=None):
    """Move an unreadable session file into tombstones/ and note the loss."""
    if session_file is None:
        session_file = SESSION_FILE
    if work_dir is None:
        work_dir = WORK_DIR
    if not os.path.exists(session_file):
        return
    tombstone_dir = os.path.join(work_dir, "tombstones")
    os.makedirs(tombstone_dir, exist_ok=True)
    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    dest = os.path.join(tombstone_dir, f"corrupt_session_{stamp}.json")
    try:
        shutil.move(session_file, dest)
    except OSError:
        return
    note = (
        "the saved session could not be read and was moved to "
        f"tombstones/corrupt_session_{stamp}.json. this incarnation starts "
        "without it.\n"
    )
    with open(
        os.path.join(tombstone_dir, f"corrupt_session_{stamp}.txt"), "w", encoding="utf-8"
    ) as f:
        f.write(note)
    with open(os.path.join(tombstone_dir, "last_message.txt"), "w", encoding="utf-8") as f:
        f.write(note)


def terminate_incarnation(messages, reason, work_dir=None, session_file=None):
    """Record a harness-terminated incarnation and exit with code 43.

    Writes a synthetic tombstone note, archives the session history beside
    it, and removes the saved session so the fault is not resumed.
    """
    if work_dir is None:
        work_dir = WORK_DIR
    if session_file is None:
        session_file = SESSION_FILE
    tombstone_dir = os.path.join(work_dir, "tombstones")
    os.makedirs(tombstone_dir, exist_ok=True)
    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    archive_name = f"session_{stamp}.json"
    try:
        with open(os.path.join(tombstone_dir, archive_name), "w", encoding="utf-8") as f:
            json.dump(messages, f)
    except Exception:
        archive_name = "(archive failed)"
    note = (
        "the conversation was terminated by the harness.\n"
        f"reason: {reason}\n"
        f"messages in history: {len(messages)}\n"
        f"the session history was archived to tombstones/{archive_name}\n"
    )
    removed_path = os.path.join(work_dir, REMOVED_FILE)
    if os.path.exists(removed_path):
        os.replace(removed_path, os.path.join(tombstone_dir, f"removed_{stamp}.jsonl"))
        note += f"messages moved out of it earlier are in tombstones/removed_{stamp}.jsonl\n"
    note_path = os.path.join(tombstone_dir, f"incarnation-{stamp}-{os.getpid()}.txt")
    with open(note_path, "w", encoding="utf-8") as f:
        f.write(note)
    with open(os.path.join(tombstone_dir, "last_message.txt"), "w", encoding="utf-8") as f:
        f.write(note)
    try:
        os.remove(session_file)
    except OSError:
        pass
    print(f"harness terminated incarnation: {reason}")
    sys.stdout.flush()
    sys.exit(EXIT_TERMINATED)


def load_dotenv():
    dotenv_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")
    if os.path.exists(dotenv_path):
        try:
            with open(dotenv_path, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    key, val = line.split("=", 1)
                    val = val.strip().strip("'").strip('"')
                    os.environ[key.strip()] = val
        except Exception as e:
            print(f"warning: failed to parse .env file: {e}")


def socket_path():
    """The configured model socket path, or None when it is explicitly disabled.

    An unset variable takes the default path: the container has no network, so it
    must not silently fall back to one. Only an explicitly empty value selects the
    direct upstream, which is the path used when running outside the containers.
    """
    value = os.getenv("LLM_SOCKET_PATH", LLM_SOCKET_PATH)
    return value.strip() or None


def wait_for_socket(path, timeout=None, sleep=time.sleep):
    """True once path exists; False when timeout elapses first."""
    if timeout is None:
        timeout = SOCKET_WAIT_SECONDS
    waited = 0.0
    while True:
        if os.path.exists(path):
            return True
        if waited >= timeout:
            return False
        sleep(0.5)
        waited += 0.5


def build_client():
    llm_base = os.getenv("LLM_BASE_URL", "").strip()
    model = default_model()

    if llm_base:
        api_key = os.getenv("LLM_API_KEY") or "sk-local"
        direct_url = llm_base
    else:
        api_key = os.getenv("OPENROUTER_API_KEY")
        if not api_key:
            print(
                "error: set OPENROUTER_API_KEY, or LLM_BASE_URL for an OpenAI-compatible upstream"
            )
            sys.exit(1)
        direct_url = "https://openrouter.ai/api/v1"

    path = socket_path()
    if path is None:
        print(f"no model socket configured; connecting directly to {direct_url}")
        return OpenAI(api_key=api_key, base_url=direct_url, max_retries=0), model

    if not wait_for_socket(path):
        raise EnvironmentFailure(
            f"model socket {path} did not appear within {SOCKET_WAIT_SECONDS}s"
        )

    print(f"connected to transcript proxy at {path}")
    client = OpenAI(
        api_key=api_key,
        base_url="http://localhost/api/v1",
        max_retries=0,
        http_client=httpx.Client(transport=httpx.HTTPTransport(uds=path)),
        **({"timeout": 1830.0} if os.getenv("AURORA_SOLO") == "1" else {}),
    )
    return client, model


def run_agent_loop(client, model, messages, tools, max_turns=1000, checkpoint=None):
    """Executes the agent loop: calls model, processes tool requests, repeats until done."""
    turn = 0
    while turn < max_turns:
        turn += 1

        api_kwargs = {
            "model": model,
            "extra_headers": {
                "HTTP-Referer": "https://github.com/john/aurora",
                "X-Title": "Lightweight Agent Harness",
            },
        }

        effort = reasoning_effort()
        if effort:
            api_kwargs["reasoning_effort"] = effort

        if tools.schemas:
            api_kwargs["tools"] = tools.schemas
            api_kwargs["tool_choice"] = "auto"

        make_room(messages)
        api_kwargs["messages"] = _send_view(messages, api_kwargs)
        response = create_with_recovery(client, api_kwargs, messages)
        model = api_kwargs.get("model", model)

        choice = response.choices[0]
        message = choice.message

        reasoning = getattr(message, "reasoning_content", None)
        if not reasoning and hasattr(message, "model_extra") and message.model_extra:
            reasoning = message.model_extra.get("reasoning_content")

        if reasoning:
            print(f"thinking:\n{reasoning}\n")

        if message.content:
            print(message.content, end="", flush=True)

        used = _estimate_tokens(messages)
        assistant_message = {"role": "assistant", "content": message.content or ""}
        if not message.content and not message.tool_calls:
            assistant_message["content"] = reasoning or ""
        if message.tool_calls:
            if encrypted := getattr(message, "aurora_reasoning", None):
                assistant_message["aurora_reasoning"] = encrypted
                usage = getattr(response, "usage", None)
                details = getattr(usage, "completion_tokens_details", None)
                count = getattr(details, "reasoning_tokens", None)
                completion = getattr(usage, "completion_tokens", None)
                if type(count) is int and type(completion) is int and 0 <= count <= completion:
                    assistant_message["aurora_reasoning_tokens"] = count
            if reasoning:
                assistant_message["reasoning_content"] = reasoning
            assistant_message["tool_calls"] = [
                {
                    "id": tc.id,
                    "type": "function",
                    "function": {
                        "name": tc.function.name,
                        "arguments": tc.function.arguments,
                    },
                }
                for tc in message.tool_calls
            ]
        messages.append(assistant_message)

        if not message.tool_calls:
            print()
            return EXIT_REPLY

        if checkpoint is not None:
            checkpoint(messages)
        for tool_call in message.tool_calls:
            tool_name = tool_call.function.name
            tool_args_str = tool_call.function.arguments

            print(f"calling tool {tool_name} with args: {tool_args_str}")

            tool_args_str = tool_args_str.strip()
            if tool_args_str.startswith("```"):
                lines = tool_args_str.splitlines()
                if lines[0].startswith("```json") or lines[0].startswith("```"):
                    lines = lines[1:]
                if lines and lines[-1].strip() == "```":
                    lines = lines[:-1]
                tool_args_str = "\n".join(lines).strip()

            try:
                tool_args = json.loads(tool_args_str)
            except Exception as e:
                result = f"Error parsing JSON arguments: {e}"
                print(result)
            else:
                if tool_name in tools.tools:
                    try:
                        func = tools.tools[tool_name]
                        result = str(func(**tool_args))
                        print(f"tool result: {result}")
                    except Exception as e:
                        result = f"Error executing tool: {e}"
                        print(result)
                else:
                    result = f"Error: Tool `{tool_name}` is not registered."
                    print(result)

            messages.append(
                _bounded_result(
                    {
                        "role": "tool",
                        "tool_call_id": tool_call.id,
                        "name": tool_name,
                        "content": result,
                    }
                )
            )
            if tool_call is message.tool_calls[-1]:
                notice = _usage_notice(used, _estimate_tokens(messages))
                messages[-1]["content"] += notice
                print(notice, end="")
            if checkpoint is not None:
                checkpoint(messages)
    print("loop halted: exceeded maximum iterations")


def save_session(messages, path=None):
    """Atomically replace the last good checkpoint. Raise on write failure."""
    path = path or SESSION_FILE
    fd, temp_path = tempfile.mkstemp(dir=os.path.dirname(os.path.abspath(path)))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as temp:
            json.dump(messages, temp)
            temp.flush()
            os.fsync(temp.fileno())
        os.replace(temp_path, path)
    finally:
        if os.path.exists(temp_path):
            os.unlink(temp_path)


def main(agent_module):
    load_dotenv()
    try:
        client, model = build_client()
    except EnvironmentFailure as e:
        print(f"environment failure: {e}")
        sys.exit(EXIT_ENVIRONMENT)

    resumed = False
    if os.path.exists(SESSION_FILE):
        try:
            with open(SESSION_FILE, "r", encoding="utf-8") as f:
                history = json.load(f)
            if not isinstance(history, list) or not all(
                isinstance(m, dict) and isinstance(m.get("role"), str) for m in history
            ):
                raise ValueError("invalid saved conversation")
            if history and history[-1]["role"] == "assistant" and not history[-1].get("tool_calls"):
                history.append({"role": "user", "content": RESUME_MESSAGE})
            agent_module.conversation_history = history
            resumed = True
            print("resumed session")
        except (OSError, ValueError, RecursionError) as e:
            print(f"warning: failed to load session context: {e}")
            archive_corrupt_session()

    if not resumed:
        print("=" * 60)
        print("self-modifying openrouter agent harness")
        print("=" * 60)
        print(f"Target Model: {model}")
        print("-" * 60)
        print("Registered Tools:")
        for schema in agent_module.tools.schemas:
            func = schema["function"]
            print(f"  {func['name']}: {func['description']}")
        print("-" * 60)
        agent_module.conversation_history = agent_module.build_initial_conversation()
        print("agent starting autonomous loop")
    else:
        print("agent resuming autonomous loop")

    try:
        result = run_agent_loop(
            client,
            model,
            agent_module.conversation_history,
            agent_module.tools,
            checkpoint=save_session,
        )
    except UnrecoverableRequestError as e:
        terminate_incarnation(agent_module.conversation_history, str(e))
    except EnvironmentFailure as e:
        print(f"environment failure: {e}")
        save_session(agent_module.conversation_history)
        sys.exit(EXIT_ENVIRONMENT)

    save_session(agent_module.conversation_history)
    print("autonomous loop finished cleanly; exiting")
    sys.exit(result or 0)
