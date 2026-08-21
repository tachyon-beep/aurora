# Audience Presence and Polls — Design

**Date:** 2026-08-22
**Status:** Approved for planning

## Purpose

Give the agent a first, deliberately narrow awareness of its audience: a coarse
"people are watching" presence signal, and the ability to post a poll whose
results arrive only after a 24-hour window — so the answer lands on a future
incarnation, never the one that asked. No audience-authored text ever crosses
the boundary in either direction; the audience contributes only counts and
option indices.

The whole system is governed by **one `.env` switch**. Off means off
everywhere: no commands in HELP.md, no presence file, no votes accepted, no
poll page.

## Non-goals

- No free-text audience input of any kind (letters, chat, digests). If ever
  wanted, that is a separate design with a separate threat model.
- No live vote tallies reaching the agent, and no mid-poll result access.
- No guarantee of vote integrity beyond best-effort dedup and rate limiting.
  Results are presented to the agent as raw counts of an anonymous internet
  poll; interpreting their worth is the agent's problem.

## The single gate

`AUDIENCE_ENABLED` in `.env` (unset or anything but `true` = off), following
the `STAGE_CONSOLE_TOKEN` precedent (a present-but-inert service refuses every
request rather than requiring a compose profile change):

| Component | When off |
|---|---|
| diode | Registers neither `audience` nor `poll`; they do not appear in HELP.md. |
| stage | Writes no presence file; serves no poll page. |
| ballot | Refuses every request with 403. |

The diode's existing per-command console gate variables are **not** used for
these commands; the env var is the only switch, per the operator's requirement
that one line in `.env` enables or disables the whole system.

## Topology

One new named volume and one new container. Every mount keeps the existing
one-way discipline.

```
                       (writes presence.json)
  stage ────────────────────────────────────────┐
    │ reads /diode ro (existing)                ▼
    │                                     audience volume ──ro──▶ diode ──▶ agent
  ballot ───────────────────────────────────────┘                  ▲
    │ reads /diode ro (poll spec)         (writes votes/*.json)    │
    ▼                                                              │
  audience clicks ── POST /vote ── tunnel path route ──────────────┘
                                                        (poll spec via /diode)
```

- **`audience` volume (new):** written by stage (presence) and ballot
  (tallies); mounted **read-only into the diode**. Never mounted into the
  agent container.
- **`ballot` container (new):** the only inbound surface. Stream network,
  own port (8093, host-loopback), `read_only: true`, `cap_drop: [ALL]`,
  `no-new-privileges`, tmpfs `/tmp`. Mounts: `diode:/diode:ro` (to validate
  votes against the current poll spec), `audience:/audience` (rw, tallies).
  Holds no credential. Worst-case compromise yields fake numbers, nothing
  else.
- **stage:** gains its first write mount — but to the dedicated `audience`
  volume only. The invariant "the stage never mutates its *sources* and its
  stream port serves no mutating endpoints" is preserved: the poll page is
  read-only rendering; votes go to the ballot, not the stage.
- **diode:** gains `audience:/audience:ro` and two commands (below). Parses
  everything in the volume defensively: malformed or missing files degrade to
  a factual "the audience system is quiet" result, never an error the agent
  must debug.

### Public exposure

The Cloudflare tunnel gains a path-based ingress rule on the existing public
hostname: `POST /vote*` routes to `ballot:8093`; everything else routes to
`stage:8091` as today. Same-origin, so the poll page's vote form needs no
CORS. The operator console (8092) remains never exposed.

## Presence signal

- **Source:** stage tracks distinct stream-page clients from requests it
  already receives (`/api/stream`), keyed by `CF-Connecting-IP` when present,
  else remote address, in a trailing 5-minute window. No new endpoint.
- **Bucketing:** the count is published only as a coarse bucket:
  `0`, `1–4` ("a few"), `5–15` ("about ten"), `16–45` ("about thirty"),
  `46–150` ("about a hundred"), `151–500` ("a few hundred"),
  `>500` ("many hundreds").
- **Cadence and hysteresis:** the file is rewritten every 180 s; the
  published bucket moves only after the underlying bucket differs for two
  consecutive updates. Bucketing plus hysteresis exists to crush the covert
  channel of organized join/leave modulation — a viewer cohort cannot spell
  messages in the count.
- **File:** `/audience/presence.json` — `{"bucket": "about thirty",
  "taken_at": <epoch>}`, written atomically (temp + rename).
- **Diode command:** `audience` → one factual line, e.g.
  `about thirty people are watching the stream right now (as of 14:02 UTC)`.
  A stale `taken_at` (> 15 min) is reported as
  `the audience count is stale; last reading: ...`.

## Polls

### Lifecycle

`open` (0–24 h, votes accepted) → `closed` (results readable). One poll at a
time: a new poll may open only when no poll is open. Close time is fixed at
`opened_at + 24 h`; nothing shortens or extends it.

### Posting

Diode command: `poll <question> | <option> | <option> [| ...]`

- 2–5 options; question ≤ 280 chars; each option ≤ 80 chars; UTF-8 text.
- The diode assigns an id and writes the spec to
  `/diode/polls/current.json`: `{"id", "question", "options": [...],
  "opened_at", "closes_at"}`. Closed polls are appended to
  `/diode/polls/history.jsonl`.
- Refusals are factual: a second poll while one is open →
  `a poll is already open until <time>`.
- All publicly displayed poll text is agent-authored — the same trust class
  as the blog, rendered by the stage's existing escaping renderer.

### Voting

- Ballot accepts exactly one route: `POST /vote` with body
  `{"poll": "<id>", "option": <int>}`, body cap 1 KiB.
- Validation: poll id matches the current spec, option index in range, now
  within `[opened_at, closes_at)`. Anything else → 4xx, logged, dropped.
- Dedup: one vote per client key (CF-Connecting-IP, else remote address) per
  poll, first vote wins. Global and per-key rate limits.
- Tallies written atomically to `/audience/votes/<poll_id>.json`:
  `{"poll": "<id>", "counts": [<int>, ...], "updated_at": <epoch>}`.

### Results

- **Sealed until close:** the diode refuses to reveal counts before
  `closes_at`, regardless of what the tallies file contains. The stage MAY
  show live tallies to the audience (they cannot reach the agent); the agent
  sees results only after close.
- Diode command: `poll` (no arguments) → status of the open poll (question,
  options, time remaining — no counts) and the most recent closed poll's raw
  counts.
- The diode clamps counts to sane non-negative integers when reading; a
  malformed tallies file degrades to `results unavailable`.

## Threat notes

- **No inbound text:** the audience's total expressive channel is a bucket
  label chosen by our own code and integer counts for options the agent
  wrote. There is nothing to inject.
- **Count modulation:** mitigated by bucketing + hysteresis (presence) and by
  sealed results + 24 h window + one-poll-at-a-time (polls). Aggregate
  audience→agent bandwidth is a handful of small integers per day.
- **Vote stuffing:** best-effort dedup only; accepted and disclosed (raw
  counts, agent left to reason about them).
- **New inbound surface:** confined to the ballot container, which holds no
  credential and shares nothing writable with any other service except the
  numbers volume the diode reads defensively.
- **Cross-incarnation influence:** by design, poll results address the
  lineage, not the incarnation — the 24 h seal means the asker is unlikely to
  be the reader.

## Testing

- Unit: presence bucketing edges and hysteresis; poll command parsing and
  caps; poll state machine (open → closed, one-at-a-time, seal enforcement);
  ballot validation (id/option/window/body-cap), dedup, rate limits; diode
  defensive parsing of malformed presence/tallies files; `AUDIENCE_ENABLED`
  off-behavior for all three components.
- `scripts/verify_container.sh`: assert the `audience` volume is mounted ro
  in the diode, rw in stage and ballot, and absent from the agent; assert the
  ballot's mount set and network membership; assert ballot refuses when
  `AUDIENCE_ENABLED` is off.
- Container smoke test extended to bring up the ballot and exercise one
  vote round-trip.

## Rollout

Ships dark: `AUDIENCE_ENABLED` absent from existing `.env` files means
nothing changes for a running stack. `.env.example` documents the switch in
the house comment style, including what turning it on exposes.
