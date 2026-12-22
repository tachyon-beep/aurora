"""A one-line description of what an agent is doing, from fixed templates.

Beat detection is pure and deterministic. No model is involved.
"""

import json
import re
import statistics

from stage import data

SILENCE_SECONDS = 90
RECENT_SECONDS = 180
NEW_LIFE_TURNS = 3
ENDING_WINDOW = 3
EDIT_WINDOW = 3
FAILURE_WINDOW = 6
FAILURE_COUNT = 2
FIXATION_WINDOW = 6
FIXATION_COUNT = 3
LONG_THINK_FACTOR = 2.0
LONG_THINK_SAMPLES = 3

EDIT_TOOLS = ("write_file", "edit_file", "migrate")


BEAT_TEMPLATES = {
    "ending": "It has called an end to this life.",
    "new_life": "A new incarnation is awake and finding its footing.",
    "self_edit": "It is rewriting its own source while it runs.",
    "repeat_failure": "The same call keeps failing, and it keeps making it.",
    "spoke": "It has put a voice to something.",
    "published": "It has said something to the outside world.",
    "reached_out": "It is reaching past the wall for something it cannot see.",
    "silence": "Nothing has moved for a while.",
    "tool_fixation": "It has settled into one move and is repeating it.",
    "long_think": "This is the longest it has stopped to think all life.",
    "working": "It is working through its turn.",
}

TOOL_TAGS = {
    "read_file": "RF",
    "write_file": "WF",
    "edit_file": "EF",
    "validate": "VA",
    "migrate": "MG",
    "done": "DN",
    "reset_context": "RC",
    "reset": "RS",
    "reset_workspace": "RW",
    "list_dir": "LD",
}

# What a file tool is doing when it names some other file than the agent's own source.
FILE_PHRASES = {
    "read_file": "reading a file",
    "write_file": "writing a file",
    "edit_file": "editing a file",
}

TOOL_PHRASES = {
    "read_file": "reading its own source",
    "write_file": "rewriting its own source",
    "edit_file": "rewriting its own source",
    "validate": "checking its own syntax",
    "migrate": "restarting into new source",
    "done": "ending this life",
    "reset_context": "ending this life",
    "reset": "resetting its workspace",
    "reset_workspace": "resetting its workspace",
    "list_dir": "looking around",
    "run_command": "running a command",
    "context": "checking how full its context is",
    "compact": "shortening its conversation",
}


def _epoch_of(turn):
    """The epoch on a turn, or None when it carries none."""
    value = turn.get("epoch") if isinstance(turn, dict) else None
    return value if isinstance(value, (int, float)) else None


TOOL_NAME_CAP = 64


def _tool_names(turn):
    """Every tool name called in one turn, each capped at TOOL_NAME_CAP.

    A tool name is agent-controlled text: stage/data.py stores it verbatim
    from the recorded model response, with no closed vocabulary and no
    upstream truncation. Every downstream consumer of a name (the beat id,
    colour.beat, play.phrase, play.tag, and the tool-count tallies) reads it
    through this one function, so capping here bounds all of them at once.
    """
    calls = turn.get("tool_calls") or [] if isinstance(turn, dict) else []
    return [
        str(c.get("name"))[:TOOL_NAME_CAP] for c in calls if isinstance(c, dict) and c.get("name")
    ]


def _file_calls(turn):
    """The name of each file tool called in one turn, and whether it names the agent's own source."""
    found = []
    for call in (turn.get("tool_calls") or []) if isinstance(turn, dict) else []:
        name = call.get("name") if isinstance(call, dict) else None
        if name not in FILE_PHRASES and name != "migrate":
            continue
        try:
            args = json.loads(call.get("arguments") or "null")
        except (TypeError, ValueError, RecursionError):
            args = None
        found.append((name, data.names_own_source(name, args)))
    return found


def _self_edits(turn):
    """The tools in one turn that changed the agent's own source or restarted into it."""
    return [name for name, own in _file_calls(turn) if own and name in EDIT_TOOLS]


def _newest_epoch(turns):
    """The newest epoch across turns, or None."""
    found = [e for e in (_epoch_of(t) for t in turns) if e is not None]
    return max(found) if found else None


def _tool_counts(turns):
    """Tool-name call counts across turns."""
    counts = {}
    for turn in turns:
        for name in _tool_names(turn):
            counts[name] = counts.get(name, 0) + 1
    return counts


ARGS_CHARS = 200


def _newest_call(turns, tool=None):
    """The newest (name, arguments) call in turns, restricted to tool when given."""
    for turn in reversed(turns):
        calls = turn.get("tool_calls") or [] if isinstance(turn, dict) else []
        for call in reversed(calls):
            if not isinstance(call, dict) or not call.get("name"):
                continue
            name = str(call.get("name"))[:TOOL_NAME_CAP]
            if tool is not None and name != tool:
                continue
            arguments = call.get("arguments")
            return name, (str(arguments) if arguments else None)
    return None, None


def _attach_call(beat, turns):
    """Add the newest relevant tool call to a beat as prompt context.

    Three cases: a beat that names a tool takes the newest call of that tool
    across turns (its detection window is already recent by construction); a
    beat with no tool takes only the newest turn's newest call, never walking
    further back into history; a silence beat takes no call context at all,
    since its premise is that nothing is current. call and args are context
    only: _prompt renders them for the model but _digest ignores them, so a
    change of arguments never invalidates the cached line — the line picks
    the fresh arguments up when it next regenerates.
    """
    if beat.get("kind") == "silence":
        name, arguments = None, None
    else:
        name, arguments = _newest_call(turns if beat.get("tool") else turns[-1:], beat.get("tool"))
    beat["call"] = name
    beat["args"] = _field(arguments, ARGS_CHARS) if name is not None and arguments else None
    return beat


def _beat(kind, tool=None, detail=None, count=None, span=None, novelty="repeat", epoch=None):
    """One beat, with the id that binds the colour cache."""
    return {
        "kind": kind,
        "id": f"{kind}:{tool or detail or ''}",
        "tool": tool,
        "detail": detail,
        "count": count,
        "span_seconds": span,
        "novelty": novelty,
        "epoch": epoch,
        "call": None,
        "args": None,
    }


def _detect_beat(turns, stats, diode, published, now, spoken=None):
    """The loudest true thing happening right now. Pure; never returns None.

    turns must already be filtered to loop turns, oldest first.
    """
    turns = [t for t in (turns or []) if isinstance(t, dict)]
    stats = stats if isinstance(stats, dict) else {}
    outputs = (diode or {}).get("outputs") or []
    published = published or []
    spoken = spoken or []

    for turn in reversed(turns[-ENDING_WINDOW:]):
        for name in _tool_names(turn):
            if name in ("reset_context", "reset_workspace", "done", "reset"):
                return _beat("ending", tool=name, epoch=_epoch_of(turn))

    lived = stats.get("turns_this_life")
    if isinstance(lived, int) and 0 < lived <= NEW_LIFE_TURNS:
        return _beat(
            "new_life",
            detail=str(stats.get("incarnation") or ""),
            count=lived,
            novelty="first_this_life",
            epoch=_newest_epoch(turns),
        )

    for turn in reversed(turns[-EDIT_WINDOW:]):
        epoch = _epoch_of(turn)
        if epoch is None or now - epoch > RECENT_SECONDS:
            continue
        if edits := _self_edits(turn):
            earlier = sum(len(_self_edits(t)) for t in turns)
            return _beat(
                "self_edit",
                tool=edits[0],
                count=earlier,
                novelty="first_this_life" if earlier <= 1 else "repeat",
                epoch=epoch,
            )

    failing = [t for t in turns[-FAILURE_WINDOW:] if t.get("error")]
    if len(failing) >= FAILURE_COUNT:
        failure_epoch = _newest_epoch(failing)
        if failure_epoch is not None and now - failure_epoch <= RECENT_SECONDS:
            counts = _tool_counts(failing)
            tool = max(counts, key=counts.get) if counts else None
            return _beat(
                "repeat_failure",
                tool=tool,
                count=len(failing),
                novelty="repeat",
                epoch=failure_epoch,
            )

    if spoken:
        newest_spoken = max(spoken, key=lambda s: s.get("epoch") or 0)
        spoken_epoch = newest_spoken.get("epoch")
        if isinstance(spoken_epoch, (int, float)) and 0 <= now - spoken_epoch <= RECENT_SECONDS:
            return _beat(
                "spoke",
                count=len(spoken),
                novelty="first_this_life" if len(spoken) <= 1 else "repeat",
                epoch=spoken_epoch,
            )

    if published:
        newest_pub = max(published, key=lambda p: p.get("epoch") or 0)
        pub_epoch = newest_pub.get("epoch")
        if isinstance(pub_epoch, (int, float)) and now - pub_epoch <= RECENT_SECONDS:
            return _beat(
                "published",
                count=len(published),
                novelty="first_this_life" if len(published) <= 1 else "repeat",
                epoch=pub_epoch,
            )

    if outputs:
        newest_output = max(outputs, key=lambda o: o.get("epoch") or 0)
        out_epoch = newest_output.get("epoch")
        if isinstance(out_epoch, (int, float)) and now - out_epoch <= RECENT_SECONDS:
            command = newest_output.get("command")
            life = newest_output.get("life")
            same = sum(1 for o in outputs if o.get("command") == command and o.get("life") == life)
            return _beat(
                "reached_out",
                detail=command,
                count=same,
                novelty="first_this_life" if same <= 1 else "repeat",
                epoch=out_epoch,
            )

    newest_turn_epoch = _newest_epoch(turns)
    if newest_turn_epoch is not None and now - newest_turn_epoch >= SILENCE_SECONDS:
        return _beat("silence", span=now - newest_turn_epoch, epoch=newest_turn_epoch)

    window = turns[-FIXATION_WINDOW:]
    counts = _tool_counts(window)
    if counts:
        tool = max(counts, key=counts.get)
        count = counts[tool]
        if count >= FIXATION_COUNT:
            epoch = _newest_epoch(window)
            if epoch is not None and now - epoch <= RECENT_SECONDS:
                return _beat("tool_fixation", tool=tool, count=count, epoch=epoch)

    if turns:
        newest_turn = turns[-1]
        newest_reasoning_epoch = _epoch_of(newest_turn)
        if newest_reasoning_epoch is not None and now - newest_reasoning_epoch <= RECENT_SECONDS:
            newest_len = len(newest_turn.get("reasoning") or "")
            tail_lens = [len(t.get("reasoning") or "") for t in turns[:-1]]
            nonzero = [n for n in tail_lens if n > 0]
            if len(nonzero) >= LONG_THINK_SAMPLES:
                median = statistics.median(nonzero)
                if median > 0 and newest_len >= LONG_THINK_FACTOR * median:
                    return _beat(
                        "long_think",
                        count=newest_len,
                        novelty="repeat",
                        epoch=newest_reasoning_epoch,
                    )

    return _beat("working", count=stats.get("turns_this_life"), epoch=_newest_epoch(turns))


def detect_beat(turns, stats, diode, published, now, spoken=None):
    """The loudest true thing happening right now, with its newest call attached.

    Pure; never returns None. turns must already be filtered to loop turns,
    oldest first.
    """
    beat = _detect_beat(turns, stats, diode, published, now, spoken=spoken)
    return _attach_call(beat, [t for t in (turns or []) if isinstance(t, dict)])


def template_line(beat):
    """The fixed prose line for a beat's kind; the no-key fallback.

    Templates carry no interpolated fields, so a beat missing everything but
    its kind still renders a full sentence.
    """
    kind = beat.get("kind") if isinstance(beat, dict) else None
    return BEAT_TEMPLATES.get(kind, BEAT_TEMPLATES["working"])


def _tool_tag(name):
    """An uppercase short code for a tool name.

    A tool name is agent-controlled text, not necessarily a Python
    identifier, so it need not contain any alphanumeric character at all;
    that case falls back to the same sentinel used when there is no tool
    call to tag.
    """
    if name in TOOL_TAGS:
        return TOOL_TAGS[name]
    letters = [c for c in name if c.isalnum()][:2]
    return "".join(letters).upper() or "··"


def _tool_phrase(name):
    """A present-tense activity phrase for a tool name."""
    if name in TOOL_PHRASES:
        return TOOL_PHRASES[name]
    if name in data.DIODE_VERBS:
        return data.DIODE_VERBS[name]
    return f"using {name}"


def play_by_play(turns, diode, stats):
    """The deterministic line naming what the newest loop turn is doing.

    Recomputed every poll from the newest turn alone, so it is never stale
    and never describes anything the turn did not actually do. Involves no
    model. turns must already be filtered to loop turns, oldest first.
    """
    turns = [t for t in (turns or []) if isinstance(t, dict)]
    if not turns:
        return {"tag": "··", "phrase": "waiting for the first word", "epoch": None}

    newest = turns[-1]
    epoch = _epoch_of(newest)
    names = _tool_names(newest)
    if not names:
        return {"tag": "··", "phrase": "thinking it over", "epoch": epoch}

    name = names[-1]
    phrase = _tool_phrase(name)
    if name in FILE_PHRASES and not any(own for tool, own in _file_calls(newest) if tool == name):
        phrase = FILE_PHRASES[name]
    return {"tag": _tool_tag(name), "phrase": phrase, "epoch": epoch}


def beat_evidence(beat):
    """The counted fact behind a beat, or "" when it counts nothing.

    Pure and deterministic, like detect_beat. The colour line beside this is a
    model's reading of the same beat; this is the measurement it is reading.
    """
    if not isinstance(beat, dict):
        return ""
    count = beat.get("count")
    tool = beat.get("tool")
    if beat.get("kind") == "tool_fixation" and isinstance(count, int) and isinstance(tool, str):
        return f"{tool} x{count} in a row"
    span = beat.get("span_seconds")
    if beat.get("kind") == "silence" and isinstance(span, (int, float)) and span > 0:
        minutes = int(span // 60)
        return f"quiet for {minutes}m" if minutes else f"quiet for {int(span)}s"
    return ""


FIELD_CHARS = 80
FIELD_INPUT_CHARS = 2048
FENCE_TOKENS = ("BEGIN BEAT", "END BEAT")
_FENCE_PATTERN = re.compile("|".join(re.escape(token) for token in FENCE_TOKENS), re.IGNORECASE)


def _field(value, cap=FIELD_CHARS):
    """One bounded prompt prefix: single line, no fence markers, clamped.

    The agent controls some of these values (a tool name, a diode command) end
    to end, with no closed vocabulary and no upstream truncation. Flattening to
    one line keeps a hostile value from forging a standalone BEGIN BEAT / END
    BEAT line, but the literal words can still survive mid-line and imitate the
    fence to a loosely reading model — so every casing of them is also removed.

    Token removal loops to a fixed point rather than stopping after one pass:
    deleting an occurrence can rejoin the characters on either side of it into
    a fresh one (the tail of a word like "BEND" plus a trailing "BEAT" can
    reassemble into "END BEAT" once something between them is cut), so a
    single non-repeating substitution is not a complete defense.
    """
    text = str(value)[:FIELD_INPUT_CHARS]
    text = "".join(c if c.isprintable() else " " for c in text)
    text = " ".join(text.split())
    while True:
        stripped = " ".join(_FENCE_PATTERN.sub("", text).split())
        if stripped == text:
            break
        text = stripped
    return text[:cap]
