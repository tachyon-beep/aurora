"""The bounded view of one agent that the dashboard shows.

Every field is enumerated and capped, because the agent writes most of the text.
"""

from stage import commentary, data, records

DISPLAY_TURNS = 10
DISPLAY_SUBCALLS = 3
DISPLAY_OUTPUTS = 4
DISPLAY_PUBLISHED = 2
DISPLAY_SPOKEN = 2
TEXT_CAP = 8000
ARGUMENTS_CAP = 400
ERROR_CAP = 600
CODE_CAP = 40
MODEL_CAP = 60
NAME_CAP = 64
LANES_CAP = 9
LANE_NAME_CAP = 32
TIMESTAMP_CAP = 40
PROMPT_CAP = 160
LIVES_CAP = 200
LIFE_KINDS = ("declared", "harness", "unknown")


def _public_lane(lane):
    """A lane with every field enumerated and capped for public display."""
    since = lane.get("in_flight_since")
    last = lane.get("last_epoch")
    return {
        "name": _clip(str(lane.get("name") or ""), LANE_NAME_CAP),
        "bound": bool(lane.get("bound")),
        "in_flight": int(lane.get("in_flight") or 0),
        "in_flight_since": float(since) if isinstance(since, (int, float)) else None,
        "last_epoch": float(last) if isinstance(last, (int, float)) else None,
        "requests_hour": int(lane.get("requests_hour") or 0),
        "errors_hour": int(lane.get("errors_hour") or 0),
        "tokens_hour": int(lane.get("tokens_hour") or 0),
    }


def _lane_rank(lane):
    """Sort key ordering lanes by how much a viewer needs to see them.

    stream_lanes retains a recently active unbound lane for an hour and sorts the
    rest by name, so after a round of renaming the list can outrun the sockets that
    exist, with retired lanes sorted ahead of live ones. Bound lanes can never
    outnumber the sockets, so ranking them first means the cap only ever drops
    lanes that are already retired. last_epoch is None until a lane opens or closes
    a request, so it is ranked as older than any recorded epoch rather than
    compared with one.
    """
    last = lane.get("last_epoch")
    epoch = float(last) if isinstance(last, (int, float)) else float("-inf")
    return (
        lane.get("name") != "core",
        not lane.get("bound"),
        not (lane.get("in_flight") or 0),
        -epoch,
        str(lane.get("name") or ""),
    )


def _public_lanes(lanes):
    """The public lane list, ranked so the cap drops the least live lanes first."""
    return [_public_lane(lane) for lane in sorted(lanes, key=_lane_rank)[:LANES_CAP]]


def _lanes_omitted(lanes):
    """How many lanes the cap dropped, so the page can disclose them."""
    return max(0, len(lanes) - LANES_CAP)


def _clip(text, cap):
    """The first cap characters of text; falsy input yields an empty string."""
    if not text:
        return ""
    return text[:cap]


def _cap_subcall_runs(turns, cap):
    """Keep at most cap sub-calls in every run that follows a loop turn.

    A run's newest members, the ones nearest the loop turn that follows (or
    nearest now, for a run still in progress), are kept; its oldest are
    dropped from the front of the run. This bounds both payload size and
    on-screen sub-row count regardless of how many times a tool calls the
    model between one loop turn and the next.
    """
    out = []
    run_start = None
    for turn in turns:
        if turn.get("kind") == "subcall":
            if run_start is None:
                run_start = len(out)
            out.append(turn)
            continue
        if run_start is not None:
            out[run_start:] = out[run_start:][-cap:]
            run_start = None
        out.append(turn)
    if run_start is not None:
        out[run_start:] = out[run_start:][-cap:]
    return out


def select_display(turns, count=DISPLAY_TURNS, subcall_cap=DISPLAY_SUBCALLS):
    """The newest count loop turns, with the sub-calls that follow each of them.

    Sub-calls do not consume display slots: a tool that calls the model many
    times cannot push the agent's own turns out of the feed. Each parent's
    sub-calls are separately capped so neither the payload nor the on-screen
    sub-row count grows unbounded.
    """
    keep = []
    loops = 0
    for turn in reversed(turns):
        if turn.get("kind") != "subcall":
            if loops == count:
                break
            loops += 1
        keep.append(turn)
    keep.reverse()
    while keep and keep[0].get("kind") == "subcall":
        keep.pop(0)
    return _cap_subcall_runs(keep, subcall_cap)


def _clipped_field(value, cap):
    """(clipped text, true length, whether it was clipped) for one public text field."""
    text = value if isinstance(value, str) else ""
    return text[:cap], len(text), len(text) > cap


def _error_code(code):
    """An upstream error code as an int or a short string; other shapes yield None."""
    if isinstance(code, bool):
        return None
    if isinstance(code, int):
        return code
    if isinstance(code, str):
        return code[:CODE_CAP]
    return None


def _public_error(error):
    """An upstream error as a capped message and a code, whatever shape it arrived in."""
    if error is None:
        return None
    if isinstance(error, dict):
        return {
            "message": _clip(str(error.get("message", "")), ERROR_CAP),
            "code": _error_code(error.get("code")),
        }
    return {"message": _clip(str(error), ERROR_CAP), "code": None}


def _public_subcall(turn):
    """A sub-call's public dict: only what updateSubRows renders, nothing else.

    A sub-call has no reasoning, say, or tool-call blocks in the page, so its
    model's own reasoning and content text are dropped here rather than
    carried to the client unread.
    """
    return {
        "index": turn.get("index"),
        "kind": "subcall",
        "prompt": _clip(str(turn.get("prompt") or ""), PROMPT_CAP),
        "timestamp": _clip(str(turn.get("timestamp") or ""), TIMESTAMP_CAP) or None,
        "epoch": turn.get("epoch"),
        "life": turn.get("life"),
    }


def _public_turn(turn):
    """A turn summary with every field enumerated and capped for public display."""
    if turn.get("kind") == "subcall":
        return _public_subcall(turn)
    reasoning, reasoning_chars, reasoning_truncated = _clipped_field(
        turn.get("reasoning"), TEXT_CAP
    )
    content, content_chars, content_truncated = _clipped_field(turn.get("content"), TEXT_CAP)
    tool_calls = []
    names = []
    for tc in turn.get("tool_calls") or []:
        arguments, arguments_chars, arguments_truncated = _clipped_field(
            tc.get("arguments"), ARGUMENTS_CAP
        )
        name = _clip(str(tc.get("name") or ""), NAME_CAP) or None
        names.append(name)
        tool_calls.append(
            {
                "name": name,
                "arguments": arguments,
                "arguments_chars": arguments_chars,
                "arguments_truncated": arguments_truncated,
            }
        )
    return {
        "index": turn.get("index"),
        "kind": "loop",
        "prompt": _clip(str(turn.get("prompt") or ""), PROMPT_CAP),
        "timestamp": _clip(str(turn.get("timestamp") or ""), TIMESTAMP_CAP) or None,
        "epoch": turn.get("epoch"),
        "life": turn.get("life"),
        "reasoning": reasoning,
        "reasoning_chars": reasoning_chars,
        "reasoning_truncated": reasoning_truncated,
        "content": content,
        "content_chars": content_chars,
        "content_truncated": content_truncated,
        "tool_calls": tool_calls,
        "error": _public_error(turn.get("error")),
        "is_edit": any(name in ("write_file", "migrate") for name in names),
        "is_end": any(
            name in ("reset_context", "reset_workspace", "done", "reset") for name in names
        ),
    }


DIFF_EXCERPT_CAP = 1600
PULSE_BUCKET_COUNT = data.PULSE_WINDOW_SECONDS // data.PULSE_BUCKET_SECONDS


def _public_pulse(pulse):
    """The request pulse with every field enumerated and capped for public display."""
    pulse = pulse if isinstance(pulse, dict) else {}
    rows = []
    for row in (pulse.get("in_flight") or [])[: data.PULSE_INFLIGHT_ROWS]:
        since = row.get("since_epoch")
        rows.append(
            {
                "lane": _clip(str(row.get("lane") or ""), data.PULSE_LANE_CHARS),
                "since_epoch": float(since) if isinstance(since, (int, float)) else None,
            }
        )
    buckets = [int(n) for n in (pulse.get("buckets") or [])][:PULSE_BUCKET_COUNT]
    buckets += [0] * (PULSE_BUCKET_COUNT - len(buckets))
    last = pulse.get("last_close_epoch")
    return {
        "in_flight": rows,
        "buckets": buckets,
        "requests_window": int(pulse.get("requests_window") or 0),
        "tokens_window": int(pulse.get("tokens_window") or 0),
        "last_close_epoch": float(last) if isinstance(last, (int, float)) else None,
    }


def _public_edit(edit):
    """The latest observed change to the agent source, capped, or None."""
    if not isinstance(edit, dict):
        return None
    epoch = edit.get("epoch")
    return {
        "epoch": float(epoch) if isinstance(epoch, (int, float)) else None,
        "added": int(edit.get("added") or 0),
        "removed": int(edit.get("removed") or 0),
        "excerpt": _clip(str(edit.get("excerpt") or ""), DIFF_EXCERPT_CAP),
        "restored": bool(edit.get("restored")),
    }


def _public_records(book):
    """The record book with every field enumerated for public display."""
    book = book if isinstance(book, dict) else {}
    longest = book.get("longest_life")
    if isinstance(longest, dict) and isinstance(longest.get("seconds"), (int, float)):
        longest = {
            "ordinal": int(longest.get("ordinal") or 0),
            "seconds": float(longest["seconds"]),
        }
    else:
        longest = None
    gap = book.get("most_recent_gap_seconds")
    raw_lives = [life for life in (book.get("lives") or []) if isinstance(life, dict)]
    lives = []
    for life in raw_lives[-LIVES_CAP:]:
        kind = life.get("kind")
        seconds = life.get("seconds")
        ended = life.get("ended_epoch")
        try:
            ordinal = int(life.get("ordinal") or 0)
        except (TypeError, ValueError):
            ordinal = 0
        lives.append(
            {
                "ordinal": ordinal,
                "kind": kind if kind in LIFE_KINDS else "unknown",
                "seconds": float(seconds) if isinstance(seconds, (int, float)) else None,
                "ended_epoch": float(ended) if isinstance(ended, (int, float)) else None,
            }
        )
    return {
        "lives_ended": int(book.get("lives_ended") or 0),
        "chose": int(book.get("chose") or 0),
        "longest_life": longest,
        "most_recent_gap_seconds": float(gap) if isinstance(gap, (int, float)) else None,
        "lives": lives,
        "lives_omitted": max(0, len(raw_lives) - LIVES_CAP),
    }


NOTE_CAP = 320


def public_life(row):
    """One life, every field enumerated and capped.

    row is a census entry (or a bare {ordinal, current, ...} stand-in when the
    census has not run); counts absent from it are null rather than zero so
    the page can say "not counted yet" instead of "0".
    """
    row = row if isinstance(row, dict) else {}
    try:
        ordinal = int(row.get("ordinal") or 0)
    except (TypeError, ValueError):
        ordinal = 0
    current = bool(row.get("current"))
    began = row.get("began_epoch")
    ended = row.get("ended_epoch")
    began = (
        float(began) if isinstance(began, (int, float)) and not isinstance(began, bool) else None
    )
    ended = (
        float(ended) if isinstance(ended, (int, float)) and not isinstance(ended, bool) else None
    )
    lived = ended - began if began is not None and ended is not None and ended > began else None
    kind = row.get("ending_kind")
    kind = (
        kind if kind in LIFE_KINDS else ("unknown" if not current and ended is not None else None)
    )

    exact = bool(row.get("exact"))

    def count(name):
        value = row.get(name)
        if not exact or isinstance(value, bool) or not isinstance(value, int):
            return None
        return max(0, value)

    return {
        "ordinal": ordinal,
        "current": current,
        "began_epoch": began,
        "ended_epoch": ended,
        "lived_seconds": lived,
        "kind": None if current else kind,
        "turns": count("turns"),
        "subcalls": count("subcalls"),
        "errors": count("errors"),
        "edits": count("edits"),
        "note": "" if current else _clip(str(row.get("summary") or ""), NOTE_CAP),
    }


def _overlay_census(stats, row):
    """Replace the tail-derived life figures with the census's exact ones, in place.

    The census counts every core-stream entry the live transcript holds, so
    its turn count is exact and its self-edit count does not saturate at the
    event-list cap. Without a census row — or with one the census marks
    inexact, because a tombstone could not be dated or an entry could not be
    placed — the tail figures stand and the self-edit count is null, which the
    page reads as "count the events".
    """
    stats["self_edits_this_life"] = None
    stats["errors_this_life"] = None
    if not isinstance(row, dict) or not row.get("exact"):
        return stats
    turns = row.get("turns")
    if isinstance(turns, int) and not isinstance(turns, bool):
        stats["turns_this_life"] = turns
        stats["turns_this_life_exact"] = True
    edits = row.get("edits")
    if isinstance(edits, int) and not isinstance(edits, bool):
        stats["self_edits_this_life"] = edits
    errors = row.get("errors")
    if isinstance(errors, int) and not isinstance(errors, bool):
        stats["errors_this_life"] = errors
    return stats


def project_snapshot(now, *, work, transcript, events, diode_dir, publish, edit, life_counts):
    """Build one agent's current view from its recorded files."""
    turns, total = data.load_tail_turns(transcript)
    incarnation = len(data.tombstone_paths(work)) + 1
    deaths = data.tombstone_deaths(work, now=now)
    data.annotate_lives(turns, deaths, incarnation)
    display = select_display(turns)
    lineage = data.lineage(work, turns, limit=5, now=now)
    stats = data.incarnation_stats(
        turns,
        total,
        work,
        display_turns=data.loop_turns(display),
        lineage_entries=lineage,
        deaths=deaths,
        transcript_path=transcript,
        now=now,
    )
    stats["model"] = _clip(str(stats.get("model") or ""), MODEL_CAP) or None
    _overlay_census(stats, life_counts(stats))
    life = stats["incarnation"] if any(t.get("life") is not None for t in turns) else None
    lanes = data.stream_lanes(events, now=now)
    if diode_dir is None:
        diode = {"outputs": [], "operations_total": 0, "operations_life": 0}
        spoken, spoken_total = [], 0
    else:
        diode = data.diode_activity(diode_dir, deaths=deaths, incarnation=incarnation)
        spoken, spoken_total = data.diode_spoken(diode_dir, limit=DISPLAY_SPOKEN)
    if publish and diode_dir is not None:
        published, published_total = data.diode_published(diode_dir, limit=DISPLAY_PUBLISHED)
    else:
        published, published_total = [], 0
    beat = commentary.detect_beat(
        data.loop_turns(turns), stats, diode, published, now, spoken=spoken
    )
    return {
        "now": now,
        "stats": stats,
        "code": dict(
            data.code_stats(work),
            latest_edit=_public_edit(edit),
        ),
        "turns": [_public_turn(t) for t in display],
        "events": data.self_modification_events(turns, limit=6, life=life),
        "lanes": _public_lanes(lanes),
        "lanes_omitted": _lanes_omitted(lanes),
        "pulse": _public_pulse(data.request_pulse(events, now=now)),
        "records": _public_records(records.record_book(work, transcript_path=transcript, now=now)),
        "diode": {
            "outputs": diode["outputs"][:DISPLAY_OUTPUTS],
            "operations_total": diode["operations_total"],
            "operations_life": diode["operations_life"],
            "published": published,
            "published_total": published_total,
            "spoken": spoken,
            "spoken_total": spoken_total,
        },
        "lineage": lineage,
        "commentary": {
            "play": commentary.play_by_play(data.loop_turns(turns), diode, stats),
            "colour": {
                "text": commentary.template_line(beat),
                "generated": False,
                "beat": beat.get("id") or "",
                "evidence": commentary.beat_evidence(beat),
            },
        },
    }
