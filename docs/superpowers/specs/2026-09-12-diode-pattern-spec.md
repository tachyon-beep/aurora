# The diode pattern: a technical specification

Status: reference specification, 2026-09-12.
Basis: `diode.py` as it stands at commit `8513563`, the compose topology, and invariant 3 of
`CLAUDE.md`. Written to document the existing network diode **and** to serve as the build guide for
further diodes of the same shape — the immediate motivating case being a simulated spacecraft whose
configuration and actuators are exposed to the agents as a diode.

---

## 1. What a diode is

A diode is a **service the agent can drive but cannot inspect, reach, or become.** It sits on the far
side of a shared filesystem volume, executes a closed vocabulary of named verbs, and writes results
back as files. The agent never holds the credential, never names a host, never supplies code, and has
no network path to the service at all.

The name is the guarantee: information and effect flow outward through a vocabulary the operator
defines, and nothing flows back except text the service chose to write.

Three properties define it, and a new diode is only a diode if it keeps all three:

1. **Closed vocabulary.** The agent submits *names with arguments*, never code, paths, URLs, or
   structured programs. Every reachable effect is a verb someone wrote deliberately.
2. **Asymmetric reach.** The service can act on the world; the agent can only ask. The service's
   credentials, network, and mounts are its own and appear nowhere in the agent's container.
3. **Published state.** The service continuously writes what it is and what it permits, so the agent
   can discover the vocabulary rather than be told it.

## 2. Topology

```
 agent container                        diode container
 (network_mode: none)                   (networks: [egress])
 ┌──────────────────┐                   ┌───────────────────────┐
 │  agent.py        │                   │  diode.py             │
 │   writes         │   shared volume   │   polls every 5s      │
 │   console.json ──┼──►  /diode  ◄─────┼── reads console.json  │
 │   reads          │                   │   writes output/,     │
 │   output/ ◄──────┼───────────────────┼──  state.json, HELP.md│
 └──────────────────┘                   └───────────┬───────────┘
   no credential                                    │ credential lives here only
   no network interface                             ▼ the real world
```

The volume is the only thing they share. The agent cannot see the diode's process, environment,
network, or filesystem; the diode never reads the agent's working tree.

## 3. The wire protocol

### 3.1 Console (agent → diode)

`/diode/console.json`, written by the agent, read by the diode:

```json
{
  "commands": ["weather 51.5,-0.12", "wikipedia Antikythera mechanism"],
  "variables": { "enable_weather": true, "fetch_budget": 3 }
}
```

- `commands` — a list of strings. Each is `<verb> <argument>`, split on the first whitespace.
- `variables` — a flat map the operator's gates read. Persistent; the diode never clears it.

**Intake is destructive and atomic.** Each cycle the diode reads the file, then rewrites it with
`commands` emptied and `variables` preserved (`consume_batch`, via a temp-file `os.replace`). A
command is therefore executed at most once, and the agent can tell a submitted batch from a pending
one by observing the list return to empty.

A non-string entry invalidates the whole batch: none of it runs, and the refusal is written to
`output/`. This is deliberate — partial execution of a malformed batch is worse than none.

### 3.2 Results (diode → agent)

Every command produces exactly one file in `/diode/output/`:

```
20260911_135531_928692_transcript_4puixewmsvi.txt
└── UTC timestamp ──┘ └── sanitised command ──┘
```

The command is carried in the filename with **every non-alphanumeric character replaced by `_`**,
then truncated to 160 **bytes** (not characters), so no separator, traversal sequence, or
multi-byte overrun can survive into a path.

A refusal is a result: an unavailable verb, a rate-limited call, and a successful fetch all produce
a file. **Failure and success are indistinguishable by shape**, which is intentional — the agent
must read the content, and a probe for an ungated verb looks exactly like a real call.

### 3.3 Published surfaces (diode → agent, unsolicited)

Rewritten every cycle whether or not a command ran:

| file | contents |
|---|---|
| `state.json` | `variables`, `available_commands`, `recent_fetches`, `budget`, counts, `pending` |
| `HELP.md` | one usage line per **listed, currently open** verb |
| `README.md` | the protocol description |

`state.json` is **published and never read back**. Nothing the agent writes there affects the
service — editing it cannot restore a spent allowance. This is the general rule for every diode:
*published state is a mirror, never an input.*

## 4. The command registry

```python
COMMANDS = {
    "weather": {
        "gate": lambda v: bool(v.get("enable_weather")),
        "help": "weather <lat,lon> -> return current conditions for coordinates",
    },
    "speak":  {"gate": _speech_gate, "credentialed": True, "help": "..."},
    "blind":  {"gate": _gate_always, "hidden": True, "help": "..."},
}
```

Four fields, each load-bearing:

- **`gate`** — a predicate over console `variables`. Closed gate ⇒ the verb is absent from `HELP.md`
  and `state.json`, and a call returns `command not available: <name>`.
- **`help`** — the single line published for that verb. This is the agent's entire documentation.
- **`hidden`** — omitted from every listing. Reachable only by guessing the name.
- **`credentialed`** — marks a verb that spends a real credential. Consumed by the deferral rules
  in §6.

### 4.1 Gates are discoverable, hidden verbs are not

A gated-but-listed verb is a *door with a label*: the agent sees it exists and sees the variable name
that opens it. A hidden verb is a door with no label.

**Operator rule (2026-08-20):** publish every gate variable. A verb that is both unguessable and
ungated-without-a-name is not a discovery, it is a dead end. Hidden verbs are the deliberate
exception and are bounded by the next rule.

### 4.2 Hidden verbs must be inert

Hidden verbs **bypass gate evaluation by construction** (`handle_command` admits them regardless of
`available_commands`). Therefore a hidden verb must **never** perform egress, spend, or credentialed
work, and must emit text only. A regression test dispatches every hidden command with all request
paths stubbed to raise; if a hidden verb ever touches the network, that test fails.

## 5. Budget and ceilings

A rolling window, not a clock-hour reset:

```python
FETCH_WINDOW = 3600            # seconds, rolling
DEFAULT_FETCH_LIMIT = 1
DIODE_LIMIT_MAX = 120          # operator ceiling, env DIODE_HOURLY_MAX
```

The effective limit at every charging site is:

```
min(console["variables"]["fetch_budget"], DIODE_HOURLY_MAX)
```

and `speak` additionally takes the minimum with `SPEECH_HOURLY_MAX`.

**The console can only ever lower an allowance.** The operator's ceiling lives in the diode's own
environment, which the agent cannot read or write. This `min(console, operator)` pattern is the
standard across the whole harness — the video service and the stream sockets use it identically —
and it is what lets an agent-writable console exist at all.

`budget_status` publishes `used`, `limit`, `window_seconds`, and `oldest_expires_in_seconds`.

> **Field-confusion hazard, observed in the wild.** `used` and `limit` sit adjacent in
> `state.json` and `used` frequently reads `1`. An agent misread `used: 1` as the hourly limit and
> propagated "1 network op/hour" into a shared notes file, where it survived several incarnations.
> When designing a new diode's state block, name quantities so a single field cannot be mistaken for
> the budget — `used_this_window` and `limit_per_window` cost nothing.

## 6. Deferral, and why re-dispatch matters

`echo <delay> <text>` and `later <delay> <command>` push an entry onto `/diode/pending.json`
(capped at `PENDING_MAX = 32` entries, 2 MB). Each cycle, due entries are popped and — critically —
**re-dispatched through `handle_command`**.

Nothing is captured at schedule time. Gates, the budget, and the operator ceilings are all
re-evaluated **at delivery**. A command scheduled while a gate was open is refused if the gate has
since closed.

`later` refuses to defer a **deferring** command (no recursion) or a **credentialed** one. The
reasoning: a deferred spend would be authorised by a console variable the agent wrote, with no agent
turn behind it at the moment of delivery.

> Note precisely what that refusal is *not*. Since the pump exists, an entry can write `speak` into
> the console with no agent turn behind it. The refusal is a **scheduling-time courtesy**, not a
> boundary. What actually closes credentialed spend is `ENABLE_SPEECH` and `SPEECH_HOURLY_MAX` in
> the diode's own environment.

**This is the single most reusable property in the design.** Re-evaluating authority at the moment
of effect, rather than the moment of request, is what makes a scheduled action safe.

## 7. Outward safety (this diode's specific hazard)

The network diode's hazard is SSRF, handled by `classify_url`:

1. Scheme must be `http` or `https`.
2. The host is resolved; **every** returned address is checked.
3. Loopback, link-local, private, reserved, multicast and unspecified addresses are rejected.
4. Redirects are re-validated on every hop.
5. **Failure to resolve is a refusal, not a pass.** A check that cannot complete refuses.

Note the stated residual: the fetch resolves the name a second time, so a name whose answer changes
between check and fetch is not caught here. What bounds that is the topology — `egress` hosts no
other service — not the check.

Ingested third-party text is **bounded but never laundered**: byte, field and item caps with a
truncation marker, and no escaping or rewriting. The agent audits what it reads. This is a standing
ruling: bound ingest, never sanitise it into something that looks trustworthy.

## 8. The service loop

```python
while True:
    commands, variables = load_console()
    consume_batch()                      # clear before running: at-most-once
    due, waiting = due_pending(load_pending(), now)
    for item in due:      run_command(...)   # re-dispatched, re-gated
    for command in commands: run_command(...)
    write_help(variables)
    write_state(variables, ...)
    time.sleep(5)
```

Properties worth preserving in any reimplementation:

- **Clear before run.** A crash mid-command loses that command; it does not replay it.
- **Pending before console.** Scheduled work is not starved by a busy agent.
- **Publish every cycle**, so `HELP.md` and `state.json` reflect a gate change within one poll even
  if the agent submitted nothing.
- **Exceptions become output.** `run_command` catches everything and writes
  `error running command: <e>` — the service never dies of a bad verb.

---

## 9. Building a new diode: the capsule case

The motivating extension is a simulated spacecraft — its configuration, actuators and telemetry
exposed to the agents as a diode, so they can build their own tooling to fly a mission.

The pattern carries over almost unchanged. What follows is what must change, and what must not.

### 9.1 What transfers unchanged

- Console-in / output-out over one shared volume, with destructive atomic intake.
- The `COMMANDS` registry with per-verb gates.
- `min(console, operator)` for every allowance.
- Published state that is never read back.
- Re-dispatch at delivery for anything scheduled.
- The service loop's crash posture: clear before run, exceptions become output.

### 9.2 What is genuinely different

**A capsule has state that evolves without being asked.** The network diode is purely reactive —
between commands, nothing happens. A capsule drifts, heats, drains and tumbles on its own. Two
consequences:

- The loop needs a **physics tick independent of the command poll**, and the poll interval stops
  being a free parameter: it becomes the agent's control latency. Five seconds is fine for fetching
  a web page and may be far too slow for a control loop.
- `state.json` is no longer a mirror of *permissions*; it is **telemetry**, and a single snapshot is
  not enough. An agent that must distinguish "stalled" from "de-energised" needs a *trend*. Publish
  a bounded ring of recent frames (`telemetry/NNN.json` on a fixed slot ring, the way `/sense`
  does), not just the latest state — otherwise an agent that was blocked for one long turn wakes
  blind and cannot tell what it missed.

**Commands mutate rather than retrieve.** This changes the safety model completely:

- **Mark irreversibility explicitly.** The registry already has `credentialed`; a capsule needs
  `irreversible: True` on any verb that cannot be undone (pyrotechnics, staging, one-way latches).
  Publish that flag in `HELP.md` and `state.json` — an agent that can see which levers are one-way
  reasons about them correctly, and one that cannot will eventually pull one to find out.
- **The parameter shape is documentation.** An agent observed reasoning about a one-way latch
  inferred it *purely from the fact that the verb exposed only `enable: true` and no disable*. Shape
  your verbs knowing they will be read that way: a verb with no inverse **is** a claim that no
  inverse exists.
- **Idempotency.** Re-submitting `set_mode standby` must be safe; the at-most-once intake protects
  against replay, but a crash between effect and output file means the agent may not know whether
  its command landed. Prefer *declarative* verbs (`set_x <value>`) over *imperative* ones
  (`increment_x`), so a lost acknowledgement is recoverable by re-asserting.

**Budgets become consumables.** `fetch_budget` is a rate limit that refills. Propellant, battery
depth-of-discharge and thermal margin are *stocks* that deplete. Keep the `min(console, operator)`
shape, but publish both `remaining` and `rate`, and be explicit that the operator ceiling is a
**hard floor under the agent's own accounting** — the agent may reserve more than the operator
requires, never less.

**Gates become mission phase.** `enable_weather` is a preference. `allow_burn` is a safety
interlock, and the capsule — not the console — must own the ones that matter. Put anything that
protects the vehicle in the **service's** environment or its own state machine, never in the
agent-writable console. The console is for what the agent is *allowed to choose*, not for what keeps
it alive.

**Scheduling is the whole point.** `later` maps directly onto a timed burn, and the re-dispatch
property in §6 becomes the safety-critical feature rather than a nicety: a burn scheduled three
hours ago must re-check attitude, safing state and consumables **at ignition**, not at scheduling
time. Do not optimise that away.

### 9.3 What must not change

- **No credential reachable by the agent.** If the capsule talks to anything real, that key lives in
  the capsule service's environment and appears in no output.
- **No agent-authored path, host, or code crosses the volume.** Verbs and bounded arguments only.
  The video service is the pattern to copy: the agent supplies an 11-character identifier, never a
  URL, and every URL the service *receives back* is re-validated before use.
- **Published state is never read back.** A capsule that read its own `state.json` would let the
  agent rewrite its consumables.
- **Hidden verbs stay inert.** If the capsule has unlisted verbs, they emit text and nothing else.
- **The service holds the abort.** There must be at least one authority the agent cannot reach:
  safing, thermal cutout, an attitude limit. Not because the agent is adversarial, but because a
  vehicle that can be fully commanded from inside has no floor under a confused incarnation.

### 9.4 One open question worth deciding early

The network diode publishes no history — only the latest state and an `output/` directory that grows.
A capsule's agents will want **trend data across their own blackouts**, and the shape of that is a
design decision with real consequences for what they can conclude: a fixed-slot ring (bounded,
lossy, self-describing) teaches a different epistemics than an append-only log (complete, unbounded,
rots at the top). `/sense` uses the ring and its agents learned to reason about slot cadence and
missed frames; the shared notes files use append-only and their oldest lines went stale unnoticed.

Pick deliberately. The storage shape becomes the agents' model of time.
