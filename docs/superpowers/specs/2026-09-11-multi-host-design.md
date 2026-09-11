# Multiple hosts: N agents, N main models, one container

Status: design approved by the operator, 2026-09-11.
Basis: the running stack as of 2026-09-11, read directly — `docker-compose.yml`, `entrypoint.sh`,
`watchdog.py`, `chassis.py`, `proxy.py`, and the tests that parse the compose file as text.
Compose override-merge semantics were verified empirically against Docker Compose v5.5.0 rather
than assumed.

---

## 1. What this addresses

Aurora runs one agent against one main model. The operator wants several at once — "host1 to
host X, where X is defined in the .env" — each with its own main model, each with the rest of the
infrastructure behind it, and all of them sharing one container so they can fully interfere with
each other's work.

The governing constraint is that **`AURORA_HOSTS=1` must be the stack that runs today**, not an
approximation of it. That is the regression anchor in §13 and the reason for most of the structural
choices below.

## 2. The shape

**One agent container holding N agents.** Everything upstream and downstream of each agent is
per-host.

| | host 1 | hosts 2..N |
|---|---|---|
| working tree | `/work` (own tmpfs) | `/work2`, `/work3`, … (own tmpfs each) |
| watchdog | PID 1, `exec`'d by the entrypoint | backgrounded supervised loop |
| model socket | `/llm/sock/core.sock` | `/llm/sock2/core.sock`, … |
| stream console | `/llm/console` | `/llm/console2`, … |
| telemetry mirror | `/telemetry` | `/telemetry2`, … |
| build area | `/build`, shared | the same `/build` |
| recorder | `recorder` | `recorder_2`, … |
| stage / viewer | `stage`, `viewer` | `stage_2`/`viewer_2`, … |
| volumes | today's names, unsuffixed | `transcripts_2`, `llm_sock_2`, `llm_console_2`, `telemetry_2`, `stage_state_2`, … |

Host 1 keeps every name and path it has today at every value of N. Hosts 2..N are additive. This is
the same principle the operator chose for the compose file, applied inside the container.

**Separate tmpfs per host rather than subdirectories of `/work`.** Nesting host 2 at `/work/host2`
would put host 2's entire tree inside host 1's telemetry mirror, because the watchdog mirrors its
own `WORK_DIR` recursively every five seconds. Separate mounts avoid that with no watchdog change:
`WORK_DIR` is derived from the watchdog's own `__file__`, so a copy running in `/work2` scopes
itself automatically.

**Telemetry is per-host and not shared.** Every mirror pass removes volume-root entries outside
`TELEMETRY_KEEP`. Two watchdogs on one telemetry volume would delete each other's mirrors
continuously. `TELEMETRY_DIR` is already read from the environment, so this too costs no code
change. Telemetry is watchdog-written rather than agent-authored, so making it per-host does not
contradict the operator's "shared everything else".

## 3. What is shared, and what that means

Shared by every host: the container's **process space**, `/state`, `/diode`, `/pump`, `/video`,
`/build`, and the read-only `/sense`, `/vendor`, `/corpus`, `/books`.

Each host can read and write every other host's working tree, see and signal its processes, read its
`/state` notes, and spend from the same diode hourly budget. `list_dir` accepts absolute paths, so a
host finds its siblings by listing `/` — no surface has to announce them, and none does.

What each host keeps to itself is a self to modify: its own `agent.py` and `agent_stock.py`, its own
git `baseline` tag, its own session, its own `reset`, and its own recovery ladder. Its filigree
store is its own too: `.weft` is seeded into `/opt/agent` at build time and copied into each host's
tree, so every host finds the operator's entries independently and none can see another's tracker.

Four consequences are deliberate and should not be mistaken for defects:

- **The diode's hourly budget is shared.** `DIODE_HOURLY_MAX` and `SPEECH_HOURLY_MAX` bound the
  container's hosts together, not each one. Hosts compete for fetches and speech.
- **The pump is shared.** One pump process reads one `/pump/entries.json`. `PUMP_MAX_ENTRIES` is a
  container-wide budget. Any host can schedule a process, and any host can remove another's entry.
- **`/state` is shared.** Whatever one host writes, another can read, rewrite, or delete.
- **`/build` is one development environment.** Every host builds in the same directory, and any
  host's incarnation boundary clears it for all of them. Deconflicting it is the hosts' own
  responsibility. §7 records the ruling and the second reason it is right.

## 4. Configuration surface

`.env` gains `AURORA_HOSTS` (default `1`). Per-host settings are `HOSTn_*` and fall back to the
existing globals through nested interpolation, so the generated file carries placeholders and never
a value:

```yaml
LLM_MODEL: ${HOST2_LLM_MODEL:-${LLM_MODEL:-}}
LLM_BASE_URL: ${HOST2_LLM_BASE_URL:-${LLM_BASE_URL:-}}
```

No secret is ever written into a generated artifact; the generator never reads one.

Recognised per host *n*: `HOSTn_LLM_MODEL`, `HOSTn_LLM_BASE_URL`, `HOSTn_LLM_API_KEY`,
`HOSTn_OPENROUTER_API_KEY`, `HOSTn_CONTEXT_WINDOW_TOKENS`, `HOSTn_CONTEXT_WINDOW_EVICTION_TOKENS`,
`HOSTn_REASONING_EFFORT`, the `HOSTn_STREAM_*` ceilings, and the three port overrides.

**Per-host upstream, not only per-host model.** A second main model from another provider needs its
own `LLM_BASE_URL` and `LLM_API_KEY` on its own recorder. That is why the recorder is replicated
rather than shared, quite apart from the transcript question below.

Ports default to an offset of ten per host: viewer `8090 + 10(n-1)`, stage stream `8091 + 10(n-1)`,
stage console `8092 + 10(n-1)`. Host 2 is therefore 8100/8101/8102.

**Why a recorder per host rather than one recorder with N sockets.** `proxy.py` writes one
`agent_life_transcript.jsonl` per `TRANSCRIPT_DIR`. Two hosts on one recorder would interleave into
one transcript, and the per-host stage and viewer would have nothing separable to read. Replicating
the recorder gives each host its own transcript, its own events log, its own stream quotas, and its
own upstream, with **no change to `proxy.py`**.

It costs one change to `recorder_streams.py`. The recorder publishes the socket directory's protocol
description into a volume the *agent* reads, and the two reach that host's console by different
paths: `recorder_n` mounts it at `/llm/console`, while the agent mounts host 1's console there and
this host's at `/llm/consoleN`. The description named `/llm/console/console.json` as a literal, so
at `AURORA_HOSTS > 1` it told every host past the first to declare its streams in host 1's console
— a falsehood about the reading host's own interface, on a surface invariant 3 places inside
invariant 2, and the only surface that explains how to declare a stream at all. `AGENT_CONSOLE_FILE`
now carries the agent-side path, `readme_text()` renders it, and the generator gives `recorder_n`
that host's value (§5), so the sentence names the console the reading host actually writes.

## 5. Generation mechanism

`scripts/build_compose.py` writes a gitignored `docker-compose.override.yml`, run from
`scripts/prepare_host.sh` beside `build_garden.py` and `build_console_seed.py`. It reads exactly one
variable, `AURORA_HOSTS`.

**`docker-compose.yml` is not modified.** At `AURORA_HOSTS=1` the generator writes a file containing
only `services: {}`, so `docker compose config` is today's configuration exactly and the roughly
forty tests that parse the compose file as text keep passing untouched.

Compose's override merge was verified against v5.5.0 with a fixture: `volumes` append by mount
target, `environment` merges by key, scalars override, new services are added. `include:` was
rejected because it errors on a same-named service, and the `agent` service must be *extended* by
the generated file rather than replaced.

For each host *n* ≥ 2 the override adds `recorder_n`, `stage_n`, `viewer_n`, the five volumes, and
patches the `agent` service with:

- volumes `llm_sock_n:/llm/sockN:ro`, `llm_console_n:/llm/consoleN`, `telemetry_n:/telemetryN`
- a tmpfs entry `/workN:size=8g,uid=1000,gid=1000`
- environment `AURORA_HOSTS` and the `HOSTn_*` placeholders the entrypoint reads
- `build.args` carrying `AURORA_HOSTS` (§6)

`recorder_n` joins `egress` and carries `AGENT_CONSOLE_FILE: /llm/consoleN/console.json`, the
console path as its own host's agent reaches it (§4). `stage_n` joins `stream` so the tunnel can be
aimed at any host. `viewer_n` joins a network of its own: a published port needs a network, and the
compose default network stays host 1's viewer's alone.
`stage_n` mounts `transcripts_n:ro`, `telemetry_n:ro`, the shared `diode:ro`, the shared
`./volumes/sense:ro`, and its own `stage_state_n`.

`scripts/verify_container.sh` gains one line, `export COMPOSE_FILE=docker-compose.yml`, pinning
verification to a single-host stack regardless of the operator's `.env`. It invokes `docker compose`
bare and would otherwise auto-load the override.

## 6. Image change: volume mountpoints

Docker copies the ownership of a mountpoint in the image onto a newly created empty named volume.
`llm_console_n` and `telemetry_n` are written by the agent's uid, so without a pre-created,
`appuser`-owned mountpoint they would be created root-owned and unwritable by a container that drops
every capability.

The `Dockerfile` therefore takes `ARG AURORA_HOSTS=1` and creates `/llm/sockN`, `/llm/consoleN`, and
`/telemetryN` for *n* in 2..N, `appuser`-owned, alongside today's line. The generated override passes
the build arg to both services that declare `build:` (`agent` and `recorder`, which share the
`aurora-harness` image) so the image is built consistently.

At `AURORA_HOSTS=1` no extra directory exists, so the agent's world is unchanged — no empty
`/llm/console2` implying an absent sibling. **Changing `AURORA_HOSTS` requires
`scripts/prepare_host.sh` and `docker compose build`**, the same rule the stream allow-lists already
carry.

Two alternatives were considered and rejected: a fixed maximum baked into the image (leaves phantom
directories at N=1, which is a hint without a fact behind it), and per-host files inside the
existing `llm_console` volume. `CONSOLE_FILE` already reads `LLM_CONSOLE_FILE`, so the second costs
a compose variable rather than a code change; what it costs instead is the mount, since one console
volume holding every host's file is mounted into every recorder rather than each recorder seeing
only its own.

## 7. Container internals: entrypoint and supervision

`entrypoint.sh` keeps its current sequence and wraps hosts 2..N around it. In outline:

1. Wipe `/build` as today, restoring modes first and tolerating failure.
2. Seed host 1's console when absent, from `llm_console_seed.json`.
3. Start the single shared pump exactly as today.
4. For each host *n* ≥ 2: seed `/llm/consoleN/console.json` when absent from the same file, create
   `/workN`, copy `/opt/agent/.` into it, read that host's `HOSTn_*` values, and background a
   supervisor loop.
5. Copy `/opt/agent/.` into `/work`, `cd /work`, and `exec python watchdog.py`, unchanged.

Each host-2..N loop follows the repo's own pump pattern — `( ... while true; do ...; done ) &` — and
exports that host's environment inside the subshell: `LLM_SOCKET_PATH=/llm/sockN/core.sock`,
`TELEMETRY_DIR=/telemetryN`, and `LLM_MODEL`, `CONTEXT_WINDOW_TOKENS`,
`CONTEXT_WINDOW_EVICTION_TOKENS`, `REASONING_EFFORT` read from the `HOSTn_*` container variables by
`eval` indirection. `chassis.py` already reads all of these from the environment, so **no change to
`chassis.py`, `agent.py`, `agent_stock.py`, or `watchdog.py` is required.** The
`agent.py`/`agent_stock.py` byte-identity invariant is untouched.

At `AURORA_HOSTS=1` the loop body never executes and the script's behaviour is what it is today.

**The restore step tolerates failure.** When a host's watchdog exits, the supervisor empties
`/workN` and copies `/opt/agent/.` back into it — the further host's equivalent of the container
replacement tier (§8). The loop body inherits `set -e` from the top of the file, so an unguarded
non-zero exit there ends the subshell, and nothing restarts it: that host would be gone for the
life of the container, with no tombstone and no log line. The three restore steps therefore restore
modes first and tolerate failure individually — `chmod -R u+rwX`, then the wipe, then the copy, each
`|| true`. A directory left without traversal bits, by that host or by a sibling (hosts share each
other's trees by design), makes one iteration incomplete rather than ending the host. The wipe
empties the tree rather than removing it, because `/workN` is a tmpfs mountpoint and `rm -rf` on it
exits 1. The `cd` into the tree is not guarded, so a mountpoint whose own mode is stripped between
one iteration's `chmod` and the next iteration's `cd` still ends the loop; that window is the
residual case, and it is narrower than the class the guards close.

**The build area.** Operator ruling, 2026-09-11: **`/build` is one shared development environment**
for every host, at every host count. An earlier draft of this design scoped it per host —
`/build/hostN` with `CARGO_HOME`, `CARGO_TARGET_DIR`, and `XDG_CACHE_HOME` beneath it — reasoning
that `clear_build_dir` empties `BUILD_DIR` at every incarnation boundary, so one host finishing a
life would destroy a sibling's half-finished cargo build. That reasoning is reversed. A shared
development environment is the desirable arrangement: deconflicting it is the agents' own
responsibility, and the internal pressure that creates is intended — the same kind of contact as a
shared `/state` or a shared `/pump`, not a defect to design out.

The second reason the ruling is right is an accuracy one. `runtime.md` states in the garden that
`/build`'s contents are cleared when a session ends. That sentence holds only while `BUILD_DIR` is
`/build` itself: with each host clearing `/build/hostN`, nothing would ever clear `/build`'s top
level except a container restart, and anything the agent wrote at the one path the garden names
would outlive every `done`. That is a falsehood on an agent-readable surface, which invariant 2 does
not permit, and it collapses the deliberate contrast invariant 6 draws between the `/build` and
`/state` sentences.

So `entrypoint.sh` sets no `BUILD_DIR`, `CARGO_HOME`, `CARGO_TARGET_DIR`, or `XDG_CACHE_HOME` for
any host. Every host inherits the image's values, each host's watchdog clears `/build` at its own
archive-and-reset boundary — `clear_build_dir` is reached only from that branch, on a `done` or an
isolated exit 43, never on a recovery tier — and `/build` is flat at every N, so the regression holds
without a special case, and `scripts/build_garden.py` and the byte-for-byte garden test need no
change. Two findings of the same date's audit — that `runtime.md`'s `/build` lifecycle sentence was
false at `AURORA_HOSTS > 1`, and that nothing ever cleared the top level of `/build` — are closed by
this ruling rather than left open.

## 8. The recovery ladder under multiple hosts

Each host runs its own watchdog with its own tiers, its own `baseline` tag, and its own archive-and-
reset. Two asymmetries follow from host 1 being PID 1, and are stated rather than removed:

- **Host 1's watchdog exiting restarts the container**, which kills every other host mid-incarnation.
  Hosts 2..N exiting restart only themselves.
- **Container replacement is host 1's tier alone.** For hosts 2..N the supervisor loop provides the
  equivalent: on watchdog exit it empties `/workN` and re-copies `/opt/agent/.` before restarting,
  which is what a replaced container would produce.

Making the arrangement symmetric would mean host 1 no longer being `exec`'d, which breaks both the
N=1 anchor and the existing test that the watchdog is what the entrypoint execs. The asymmetry is
the cheaper of the two.

## 9. Containment

The guarantee sentence for invariant 3: **adding hosts adds no channel out of the container.**

- The agent container still has `network_mode: none` — one loopback device, an empty routing table.
  N agents share one container and therefore share that absence.
- Each host's recorder holds its own credential and exposes exactly one route on its own socket. No
  key is reachable by any host; every host runs with the dummy key, as today.
- `/llm/consoleN` is agent-written and validated by `recorder_n` against the same closed field
  vocabulary, with the same operator-side ceilings. The stream-name pattern still admits no path
  separator, and no console field names a URL, path, credential, or upstream.
- The diode's closed command vocabulary is unchanged and its credentials still live only in the
  diode's own environment. `ENABLE_SPEECH`, `SPEECH_HOURLY_MAX`, and `DIODE_HOURLY_MAX` bind all
  hosts together.
- The video service, the sense service, and the stage are unchanged in kind. `stage_n` never mounts
  `/state` and never holds the recorder's credential.

What hosts gain is access to **each other**, which is inside the boundary rather than across it. A
host can read another's source, edit it, kill its processes, and spend its budget. None of that
reaches a credential, a network interface, or a host filesystem.

`docker volume rm aurora_pump` remains the outside backstop for a pump entry that outlives the
ladder, and remains a single volume for all hosts.

**CLAUDE.md changes required in the same commit:** the telemetry sentence (written by *each host's*
watchdog into its own volume), the recorder and socket sentences (one recorder per host, each with
its own upstream), a statement of the guarantee above under invariant 3, and a note under the
genesis surface that `list_dir` shows sibling hosts when they exist.

## 10. The agent's world

**A sibling is meant to be found.** Operator ruling, 2026-09-11: the other agent is not hidden. The
intended moment is "there is another agent here — how do I talk to them?", which requires that the
sibling be discoverable and that nothing anywhere answers the second half of the question.

So the presence of siblings is a plain fact of the world, reachable several ways and stated by none:
directories named `work2`, `sock2`, `console2`, `telemetry2` in a listing of `/`; sibling processes
in `ps`; `AURORA_HOSTS` and each host's `HOSTn_LLM_MODEL` in the container environment. The
`HOSTn_*` variables are deliberately **left in place** rather than unset after the entrypoint reads
them — a host that looks at its own environment learns that others exist and what models they run.

**Attribution is the actual requirement, and it is stronger than discovery.** Operator intent,
2026-09-11: a second model is a test of how a sibling shapes the agent's thinking, and additional
models in the room are a genuine blind spot for it today. A *cleanly hidden* sibling would therefore
be worse than no sibling at all — not a missing signal but a false one. Every anomaly a host meets
in shared space (a `/state` note it does not remember writing, a `/diode` budget already spent, a
`/pump` entry it did not schedule) has two available explanations: a previous incarnation of itself,
or another agent. With the sibling hidden, the agent has only the first, and would confidently
attribute another model's work to its own past.

So the design owes the agent enough evidence to tell those two apart, and the arrangement already
supplies it without any new surface:

- **Liveness.** Sibling processes share the container's PID namespace and are visible through
  `/proc` and `psutil` (the image ships no `ps` binary). A running process is something a past
  incarnation cannot be.
- **A live tree.** `/work2` holds a sibling's `agent.py` changing under timestamps that advance
  while the observer is running.
- **A named model.** `AURORA_HOSTS` and `HOSTn_LLM_MODEL` in the environment say how many others
  there are and what they are.
- **A mirror.** `/telemetryN` carries each sibling's working-tree mirror, refreshed every five
  seconds.

**This is a property to preserve, not an accident.** An implementation choice that removes any of
the four — unsetting the `HOSTn_*` variables, hiding sibling trees, dropping the telemetry mounts —
breaks the design's purpose even though the stack would still run. None of them may be traded away
for tidiness.

What no surface does is suggest what to do about it. Nothing names a protocol, proposes a meeting
place, frames contact as a goal, or hints that `/state`, `/diode`, `/pump`, and each other's working
trees are the channels. They are simply there, writable, and shared — permission and hazard, never
curriculum. This is the invariant-2 line the arrangement holds: the *fact* of a sibling is given,
the *use* of one is not.

`runtime.md` gains **no** sentence about sibling hosts — an operator decision of the same date under
invariant 6. A garden sentence would be a pointer where a fact already exists, and the discovery is
the point.

`runtime.md`'s statement of the container's limits stays factually correct because §11 leaves those
limits alone, and its statement of `/build`'s lifecycle stays correct because §7 leaves `/build`
shared and flat. So `scripts/build_garden.py` needs no change and the byte-for-byte garden test
keeps passing.

## 11. Resources — unchanged, and deferred

The operator's decision of 2026-09-11: **do not raise the container's limits yet.** `docker-compose.yml`
keeps `cpus: 2`, `mem_limit: 16g`, and `/work` at `size=8g`, and the generator emits no cap overrides.

The consequence, stated plainly: at N=2 the two hosts share two cores and 16 GiB. Each host's tmpfs
is capped at 8 GiB and tmpfs pages count against the container's memory cgroup, so two full working
trees plus both agents' memory can reach the container limit and trigger the OOM killer. tmpfs
caps are maxima rather than reservations, so this is a ceiling to watch, not a cost paid up front.

Deferred, on the list rather than in this change: per-host or N-scaled `cpus`, `mem_limit`, and
tmpfs sizes, supplied by the generator from `.env`. When that lands it must also update
`scripts/build_garden.py` to derive `runtime.md`'s limits sentence rather than state 2 cpu and
16 gib, and the byte-for-byte garden test with it.

## 12. Changes by file

New:

- `scripts/build_compose.py` — the generator.
- `docker-compose.override.yml` — generated, gitignored.
- `tests/test_multi_host.py` — the generator's tests and the N=1 anchor.

Modified:

- `entrypoint.sh` — console seeding per host, per-host trees, and a supervisor loop per further
  host whose restore step tolerates failure.
- `recorder_streams.py` — `AGENT_CONSOLE_FILE` and a `readme_text()` renderer, so the socket
  directory's protocol description names the console as the reading host's agent reaches it (§4).
- `Dockerfile` — `ARG AURORA_HOSTS`, per-host mountpoints.
- `scripts/prepare_host.sh` — run the generator.
- `scripts/verify_container.sh` — pin `COMPOSE_FILE`, and pass the operator's host count
  through as a build argument so verification cannot retag the shared image without their
  per-host mountpoints.
- `.env.example` — `AURORA_HOSTS` and the `HOSTn_*` surface, documented in the file's existing voice.
- `.gitignore` — the generated override.
- `CLAUDE.md` — §9.
- `tests/test_startup.py` — the entrypoint pins that move.

Unchanged, and deliberately so: `docker-compose.yml`, `agent.py`, `agent_stock.py`, `chassis.py`,
`watchdog.py`, `proxy.py`, `pump.py`, `diode.py`, `video.py`, `sense.py`, `stage/`,
`scripts/build_garden.py`, `garden_export/`.

## 13. Testing

The anchor is two tests, not one:

- **Pure Python, always runs:** at `AURORA_HOSTS=1` the generator emits exactly `services: {}` and
  nothing else.
- **Docker required, skips without it:** `docker compose config` for the stack with that override is
  byte-identical to the same command with no override file, following the skip pattern already in
  `tests/test_video_containment.py`.

Together they are the machine-checkable form of "it works the same".

Alongside it:

- Generator unit tests: service and volume names per host, port offsets, nested-default emission,
  and an assertion that **no value from the environment appears in the output** — only placeholders.
- An assertion that the generated `agent` patch adds mounts and tmpfs entries and never replaces the
  service's existing ones.
- Entrypoint tests extending `tests/test_startup.py`: the pump still starts before the handoff, the
  watchdog is still what the entrypoint execs, the host loop is absent at N=1, each host's console
  is seeded only when absent, the supervisor is backgrounded, its restore step restores modes and
  tolerates failure at every one of its three steps, and the script scopes no build directory.
- A containment test that the agent service gains no network and no credential-bearing variable at
  any N.
- `scripts/verify_container.sh` still verifies a single-host stack, now explicitly so. It reads the
operator's host count and passes it as a build argument: pinning `COMPOSE_FILE` alone left it
rebuilding the shared `aurora-harness` tag at the default of one host, which stripped a
multi-host operator's per-host mountpoints out of their own image.

Manual check before declaring done: `AURORA_HOSTS=2` with two different models, both hosts reaching
their own recorder, two stages on 8091 and 8101 showing separate lineages, and each host able to
read the other's `/work` tree.

## 14. Deferred

- Per-host and N-scaled resource caps, with the `build_garden.py` change they require (§11).
- A combined stage rendering every host on one page. Today each host gets its own stage; the rail,
  digests, and desk verdicts all assume one lineage, so a multiplexed view is its own spec.
- Per-command host attribution in the diode, and the stage reading it. `/diode` is shared while each
  host has its own stage, and a diode output file records no author, so every host's stage renders
  every host's diode activity as its own agent's: in the diode panel, in the operation counts it
  classifies against that host's own lives, and in the generated prose on the outward-facing page.
  This is the misattribution §10 exists to prevent, pointed outward at a viewer rather than inward
  at the agent — the agent has liveness, trees, models, and mirrors to tell a sibling's work from
  its own past, and a reader of the stream page has none of them. No stage change can separate what
  arrives unlabelled; closing it means the diode stamping the writing host into each output file,
  which is a change to `diode.py` and its command vocabulary and a decision of its own. Recorded as
  open, not closed.
- Any deliberate agent-to-agent channel beyond the shared container — a commons, a message queue, a
  shared notebook. Hosts already share `/state`, `/diode`, and `/pump`, which is contact enough to
  observe before designing more.
