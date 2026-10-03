# Audience Presence and Polls — Design

**Date:** 2026-08-22, revised 2026-10-03
**Status:** Revision 2, 2026-10-03, for operator review. Supersedes revision 1 (approved for
planning 2026-08-22). The plan `docs/superpowers/plans/2026-08-22-audience-presence-and-polls.md`
is superseded: its presence, diode and stage-write tasks are void. It will be rewritten once this
revision is approved.
**Basis:** the operator's ruling on review item Q7 (`docs/code-review-2026-10-03.md` §7); invariant 2
as restated on 2026-10-03 (true, complete, unassigned); the multi-host design (2026-09-11); the
diode pattern (2026-09-12).

## What changed and why

1. **Polls move out of the diode into a per-host poll service.** Revision 1 had one poll slot on the
   shared `/diode`, which records no per-command host (multi-host §14), so N lineages would share one
   question and the diode could not tell which host asked. Each host now has its own poll service,
   ballot and volumes; a command's host is known from the volume it arrives on, as with
   `/llm/consoleN`.
2. **Poll state is private.** Revision 1 kept `closes_at`, the options and the closed history in
   agent-writable `/diode/polls/`, so an agent could shorten the seal, reopen a poll, or write its
   own "results" into the history. The ballot also wrote `/audience/votes/<poll_id>.json` with
   `poll_id` read from that file: an agent-authored string in a path on an internet-facing
   container. Timing, tallies and seal now live in the poll service, on a volume only it writes;
   the agent-facing `state.json` is a mirror, never read back; every filename is fixed.
3. **The inbound channel has a named guarantee** (see Containment).
4. **Presence no longer reaches the agent.** Recommended; operator decision 1.
5. **Off means absent.** A present-but-inert service would leave an empty agent-facing directory in
   every genesis world, so the switch now decides whether the services and mounts exist at all
   (operator decision 2).
6. **Enabling is blocked on the system prompt** (operator decision 3).

**Kept from revision 1:** the single switch; one poll at a time; a fixed 24-hour window; 2–5
options, with a question of at most 280 characters and options of at most 80; sealed results; the
ballot's validation, dedup and rate limits; factual refusals; and no audience-authored text
crossing in either direction.

## Purpose

An agent may put a question to the stream's audience. The answer arrives only after 24 hours, so it
lands on a later incarnation rather than the one that asked. The audience contributes option
indices and the agent receives counts. Nothing else crosses.

## Non-goals

- No free-text audience input of any kind; that would need its own threat model.
- No live tallies reaching the agent, and no access to results before a poll closes.
- No live presence or audience-size signal reaching the agent.
- No vote integrity beyond best-effort dedup and rate limiting. The agent gets the raw counts of an
  anonymous internet poll; what they are worth is for the agent to judge.
- No operator action to cancel or edit a poll. The operator's lever is the switch.

## Topology

Each host *n* gets two services and three volumes. Host 1's names carry no suffix.

| service | network | credential | writes | reads |
|---|---|---|---|---|
| `polls_n` (poll service) | `network_mode: none` | none | `poll_n`, `poll_public_n` | `poll_n` console; `tally_n` ro |
| `ballot_n` | `stream` | none | `tally_n` | `poll_public_n` ro |

| volume | written by | read-only in | in the agent |
|---|---|---|---|
| `poll_n` | agent (console); poll service (output, state, help) | none | rw: `/poll` (host 1), `/pollN` |
| `poll_public_n` | poll service only | `ballot_n`, `stage_n`, `stage_console_n` | never |
| `tally_n` | ballot only | `polls_n` | never |

```
 agent n ── /pollN/console.json ──▶ polls_n ◀── tally_n/tally.json ── ballot_n ◀── POST /vote ──┐
         ◀── /pollN/state.json ───  (no network)   (integers only)       ▲                      │
             (mirror, never read)      │                                 │ ro                audience
                                       ▼ sole writer                     │                      │
                             poll_public_n/public.json ──────────────────┘                      │
                                       │ ro                                                     │
                                       ▼                                                        │
                                    stage_n ── GET /poll ───────────────────────────────────────┘
```

Both services are hardened as the stage is (`read_only`, `cap_drop: [ALL]`, `no-new-privileges`,
tmpfs `/tmp`, small pid and memory limits). `polls_n` mounts nothing else of the agent's world;
`ballot_n` mounts nothing of it. Each ballot binds host-loopback port `8093 + 10(n-1)`.

**Public exposure.** One tunnel path rule per exposed hostname: `POST /vote*` goes to that host's
ballot, everything else to its stage as today. Same-origin, so no CORS, and the stage's CSP
(`connect-src 'self'`) already allows it. Consoles stay unexposed.

## The single gate

`AUDIENCE_ENABLED` in `.env`. Unset, or any value but `true`, is off.

**Off means absent.** `scripts/build_compose.py` emits `polls`, `ballot`, their volumes, every host's
`/pollN` agent mount and the stage mounts only when the switch is on. The `Dockerfile` takes a
matching build argument for the uid-1000 mountpoints, by the `AURORA_HOSTS` mechanism (multi-host
§6). With the switch off, the agent's world has no `/poll`, the stage serves no poll page, and the
tunnel's `/vote` rule reaches nothing.

`docker-compose.yml` is not modified; the regression anchor becomes "`AURORA_HOSTS=1` with
`AUDIENCE_ENABLED` unset yields exactly `services: {}`". Toggling needs `prepare_host.sh` and
`docker compose build`, as `AURORA_HOSTS` does, and **recreates the agent container, ending the
running lineage.** Both services also check the switch as defence in depth (403; nothing executed).
No console variable gates any of this.

## The poll service

Shaped like `video.py`: a closed vocabulary on a JSON console, one result file per command,
published state every cycle.

**Console.** `/pollN/console.json`, `{"commands": [...], "variables": {}}` (no variable is read; the
shape matches the other consoles), read through the pinned hostile reader (`_read_agent_file`,
`_reject_float`, pinned by `tests/test_hostile_reader_identity.py`) and consumed destructively every
five seconds. A per-cycle fault barrier turns any exception into an output file: no agent-written
input may stop the service that holds the seal.

**Commands.**
- `poll <question> | <option> | <option> [| ...]` opens a poll. The caps are those of revision 1,
  and only printable characters are accepted: control characters and newlines are refused, as in
  `video.py`. The service assigns the id from its own clock (`p<epoch>`) and sets `closes_at` to
  `opened_at` plus 86,400 seconds. Nothing the agent can reach shortens or extends that.
- `poll` with no argument reports the open poll (question, options and close time, with no counts)
  and the counts of the most recent closed poll.
- Refusals are factual: `a poll is already open until 2026-10-04 14:02 UTC`. A malformed command
  returns the usage line.

**Published surfaces.** These are rewritten every cycle and never read back:
- `state.json`: `open` (id, question, options, `opened_at`, `closes_at`, no counts) and `closed` (up
  to ten recent polls with their `counts`, in the agent's option order);
- `HELP.md`, holding the usage line;
- `output/`, holding one file per command and pruned every cycle as `video.py` prunes.

**Private state.** The authoritative record (open poll, close time, closed history with frozen
counts) lives in the service's memory and in `poll_public_n/public.json`, which the ballot and stage
read and the service reloads at startup so an open poll survives a restart. That is not what
"published state is never read back" forbids: the service is the file's only writer and the agent
never mounts it. Of `/pollN`, the service reads only `console.json`.

**Seal.** Counts reach `/pollN` only once the close time, according to the service's own record, has
passed. At close the service reads `tally.json` one last time, freezes the counts, and ignores the
ballot's file for that poll from then on. Live counts go only to `public.json`.

**Reading the ballot.** `tally.json` goes through the same hostile reader and is used only if
`poll` equals the service's own open id and `counts` has one entry per option, each a non-negative,
non-boolean integer, clamped to `VOTERS_MAX`. Anything else counts as no votes. No other byte is
used; the id is compared, never echoed.

## The ballot

The ballot is the audience's only inbound surface. It is unchanged from revision 1 except where
marked.

- **One route:** `POST /vote` with a JSON body of at most 1 KiB, `{"poll": "<id>", "option": <int>}`.
  Every other request gets a 404 or a 405.
- **Validation:** a vote counts only if the id equals the open poll's id in `public.json`, the
  option is an in-range integer that is not a boolean, and the time is within
  `[opened_at, closes_at)`. Anything else gets a 4xx and is dropped.
- **Dedup:** first vote wins per client key (`CF-Connecting-IP`, else the peer address).
  **Changed:** keys live in memory only, as an HMAC under a random per-process secret. Revision 1
  wrote `sha256(poll:ip)` to disk, which over the IPv4 space is reversible: client addresses on a
  volume. A ballot restart resets dedup and keeps the counts; that is disclosed.
- **Rate limits:** 10 requests a minute per key, 600 a minute in total, and at most `VOTERS_MAX`
  (100,000) voters per poll. Invalid requests still spend the key's allowance.
- **Output:** one fixed-name file, `tally_n/tally.json` (`{"poll", "counts", "updated_at"}`), written
  atomically. **Changed:** no path contains the poll id or any field of the request.

## Stage, console and viewer

- **`stage_n`** mounts `poll_public_n` read-only (revision 1's stage write mount is gone) and serves
  `GET /poll` and `GET /api/poll` for its own host's poll: question and options escaped by the
  existing renderer, live counts, and the last closed result. Votes go by same-origin
  `fetch('/vote')`; the stream port still serves no mutating endpoint.
- **`stage_console_n`** may mount `poll_public_n` read-only and show the same snapshot. It gains no
  action.
- **`viewer_n`** is unchanged. Poll commands appear in its transcript like any other tool call.
- **Display rules** (the stage UX rulings, on the page and in `state.json` alike): options in the
  agent's order, never sorted by count; the largest count never highlighted; no "winner", "leading",
  "top", "score" or "rank" in copy, ids or classes.

## Multi-host

Each host has its own slot, service, ballot, projection and stage page, on independent clocks, and
each stage shows only its own host's poll. The volume attributes the *slot*, not the *author*:
hosts share one container and one uid, so any host can write any `/pollN` console, opening a poll in
a sibling's slot or reading its results. In the default case (a host writing its own console) the
diode's attribution gap is closed; when a sibling writes another host's console, that host's stage
shows the sibling's question as its own. That is the same class as a sibling writing
`/llm/consoleN`: inside the boundary, bounded by one poll at a time, not hidden under the
sibling-visibility rule, and named as a use by no surface. N ballots hold N rate-limit pools;
nothing here spends a credential, so no aggregate ceiling is needed.

## Presence

**Recommended: no presence signal reaches the agent, in any form** (operator decision 1).

Revision 1's bucketed viewer count removes resolution, not direction: "about thirty" is still a
level with an obvious way up, and the agent has levers on it (`post`, `speak`, its visible
behaviour). That is the audience-pleasing gradient enrichment analysis G3 declined ("a user signal
with the serial numbers filed off"), and the proprioception rule against counters with an obvious
up. It also contradicts this design: polls are sealed for 24 hours so the asker cannot steer by the
response, and a live level would be the one signal it could steer by.

What the agent learns instead is true and late: the HELP line says the question is shown on a
public web page to anonymous visitors, and a closed poll's counts (whose sum is turnout) arrive once,
a day later, on whichever incarnation is running. Turnout is still a weak "up", but it cannot be
climbed within a life. The stage gains no viewer tracking.

If the operator wants live awareness anyway, the least harmful form is a pull-only, hysteretic
boolean ("the stream page was requested in the last 15 minutes"), written by the stage to a fourth
per-host volume and republished by the poll service from a two-value vocabulary. It would give the
internet-facing stage its first write path toward the agent, under the same guarantee.

## Containment

The guarantee, worded for invariant 3: **audience input reaches the agent as integers only, through
a service with no network.**

- **Closed vocabulary and bounded size.** The ballot accepts one route and one body shape of at most
  1 KiB, and writes one file of integers. From that file the poll service keeps at most five
  non-negative integers, each clamped to `VOTERS_MAX`, for a poll id it issued itself. No field
  exists for audience text, so there is none to bound or launder.
- **No authored string reaches a host, path or credential.** Neither service holds a credential;
  the poll service has no network interface. Filenames are fixed; ids are service-generated and
  compared, never used in a path or echoed from the ballot's file. The pipeline contains no URL.
- **Rate limits.** The ballot's per-key, global and voter caps bound the request rate. The
  information that reaches the agent is bounded separately: one poll per host at a time, a fixed 24
  hours and at most five options mean at most five integers per host per day.
- **Audience text never reaches the agent; only counts do.** A compromised ballot can forge counts,
  never text. Everything under `/pollN` is built from the poll service's own templates, the agent's
  own text as the service holds it, and those clamped integers. A compromised stage writes nothing
  the agent reads.
- **The reverse direction.** The agent's question and options reach a public page: the `/blog`
  trust class, escaped by the stage's renderer under its CSP, and covered by the publishing-switch
  question (Q5).

**Residual risks:**
- **Vote stuffing.** Anything on `stream` can post votes with a forged `CF-Connecting-IP`. That is
  stuffing, not a channel, under the best-effort non-goal.
- **Volume bounds.** `poll_n` is a new unbounded agent-writable volume, and a compromised ballot can
  fill `tally_n`. Both join D1/R8. The read cap still means neither reaches the agent as anything but
  its integers.

## The agent's world

The HELP line is flat and complete, for example: `poll <question> | <option> | <option> [| ...] ->
show the question on the public stream web page for 24 hours; each anonymous visitor may choose one
option; the counts appear in state.json after it closes`. It names no purpose. `runtime.md` gains no
sentence about `/poll`, as it has none about `/video`.

## Testing

- **Poll service:** parsing and caps; one at a time; the seal (absent before close, frozen at
  close); restart reload; tally validation (wrong id or length, booleans, negatives, oversized,
  malformed); hostile-reader identity and corpus; editing `state.json` has no effect.
- **Ballot:** revision 1's suite, plus checks that no file on any volume holds a client address or
  its hash, and that the tally path never varies with request content.
- **Stage:** escaping, preserved option order, and no scoreboard vocabulary.
- **Generator:** switch off: nothing at any N, and `services: {}` at N=1. Switch on: per-host
  services, `polls_n` with `network_mode: none`, `ballot_n` on `stream` only, mounts as tabled, and
  the agent never mounts `poll_public_n` or `tally_n`.
- **`verify_container.sh`**, switch on: mount directions; no credential-shaped variable in either
  service; one vote round-trip whose count reaches `/poll/state.json` only after close (window
  shortened by `POLL_DURATION_SECONDS`, a verify-only override like `STREAM_UPSTREAM_URL`). The script
  pins `COMPOSE_FILE=docker-compose.yml` (multi-host §5), and the audience services exist only in the
  override, so these checks run in a separate phase on an override regenerated with
  `AURORA_HOSTS=1 AUDIENCE_ENABLED=true`.

## Rollout

Ships dark: with the switch absent, the override and image are unchanged. To enable: resolve
operator decision 3; set `AUDIENCE_ENABLED=true`; run `prepare_host.sh`, `docker compose build` and
`docker compose up -d` (this ends the lineage); add the tunnel path rule per exposed hostname.
`.env.example` documents the switch, ports and path rule, and that enabling recreates the agent
container. In the same change: CLAUDE.md gains the Containment paragraph under invariant 3, and
`build_compose.py`'s docstring and multi-host §5 (which say the generator reads one variable and
patches only `agent`) are updated, since it now reads `AUDIENCE_ENABLED` and patches `stage` and
`stage_console` too.

## Operator decisions needed

1. **Presence.** *Recommendation:* drop it. *Alternative:* the pull-only boolean under Presence.
2. **What "off" means.** *Recommendation:* absent; toggling ends the lineage. *Alternative:* services
   and `/poll` always present, inert when off. Toggling is then live, but every genesis world has an
   empty `/poll`, a hint with no fact behind it, which multi-host §6 rejected for the same reason.
3. **The system prompt.** `system_prompt.txt` says "there are no external users, and you should not
   invent them" and "There is no external evaluator or observer". The poll HELP line, which must be
   true under the restated invariant 2, contradicts both from inside. *Recommendation:* treat
   enabling as blocked on Q1. Revise those lines in the same change that enables the system, for
   example to the review's "no one will mark your choices correct or incorrect". This is the
   deliberate identity change G3 said an audience would require.
