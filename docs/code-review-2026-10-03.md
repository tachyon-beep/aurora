# Aurora code and design review — 2026-10-03

Method: the same as the 2026-08-17 containment audit. CLAUDE.md is a **claims document**: for each
claim in scope, find the code or test that enforces it and check that the enforcement matches. Two
additions this time:

1. **Every invariant was also open to review.** The question was not only "does the code honour
   invariant N" but also "is invariant N still the right rule". Verdicts are in §6.
2. **Coverage is by boundary.** Nine reviewers ran in parallel, one per boundary: recorder, diode,
   agent runtime (chassis, watchdog, pump, entrypoint, Dockerfile), video and sense, stage, the
   multi-host topology, the agent-facing text, a claim-to-test map, and a design-level review. Each
   high-severity claim below was then re-checked by hand. **Repro'd** means it was reproduced at
   HEAD; **read-verified** means it was confirmed by reading the code.

**How much was actually run.** Several reviewers had no shell, so their findings are from reading
the code only, and they are marked read-verified. Every reproduction in this document was run by
hand against HEAD: the nested-JSON crash in the recorder, diode and pump; the diode
`OverflowError`s; the stale-issue regression test; and the `/build` image size. **No live stack
was probed and no Docker command was run**, unlike the 2026-08-17 audit's addendum. Figures carried
over from that audit (for example D1's "about 12 minutes to fill `/`") are its measurements, not
re-measured.

**Not covered:**
- The operator's uncommitted addition to `2026-08-20-gate-console-spec-review.md`.
- The pending specs (proprioception shell, audience polls, gate console), which were read only
  conceptually.
- The built image's `/opt/agent/.weft/filigree/context.md`, since the image was not built.
- The 250 MiB image-size rule.

Baseline: HEAD `03088d7`. Working tree: the operator's uncommitted edit to `system_prompt.txt`
(assessed in §5) and an uncommitted addition to the gate-console spec review. Suite: **1936 passed**,
none failing (`pytest --ignore=tests/test_container_smoke.py`). `ruff check` and `ruff format
--check` are clean, and `agent.py` is byte-identical to `agent_stock.py`. Prior-audit F5 (two red
tests) is therefore closed.

Every finding carries its filigree id (label `source:review-20261003`).

---

## 1. Headline

- **One theme accounts for both P1 findings. Files the agent writes are parsed with
  independently written readers, and each reader has a different subset of the defences it needs.**
  - One write of about 60 KB of `[` to `/llm/console/console.json` crash-loops the recorder, and
    `core.sock` goes down with it. The agent cannot think its way out, because its thinking runs on
    that socket. Any sibling host can do this to any other host.
  - `fetch_budget: Infinity` or a pending `due` of `10**400` crash-loops the diode for every host.
    Because the diode's budget lives in process memory, each restart also resets the speech and
    fetch ceilings that CLAUDE.md names as the real gate on credentialed spend.
  - `video.py` already catches `RecursionError`, so the lesson was learned once and never carried
    over to the other services.
- **The containment core still holds.** The agent has no network interface. The keys stay in the
  recorder. Logging is header-free. Declared streams can no longer reach the pump's credential
  (the upstream/key split is correct in the code). The stage's descriptor-pinned reads, CSP and
  escaping, and the console's fail-closed token were all verified. Multi-host adds no channel out
  of the agent container.
- **Three prior-audit findings with real reach are still open and have grown with multi-host:**
  - D1: no volume quotas. Each host adds five more unbounded volumes.
  - F3: the console is reachable from cloudflared's network. With N hosts there are N consoles on
    that network, and one global token opens all of them.
  - F7/F8: upstream error text is relayed to the agent unchanged.
- **Several things the agent reads are false, and one of them is pinned by a test.**
  - The garden says `/build` holds 10 GiB; the deployed image is 5 GiB (R16).
  - The `.weft` seed says "you can not 'brick' yourself".
  - The committed prompt says "nothing you do in here can harm it".
  - Under this review's restatement of invariant 2 (§6), falsehood, not voice, is the live risk
    to the agent's world.
- **The `.weft` seed's brick promise in particular is false today.**
  The recorder crash-loop and the entrypoint `set -e` seeding are both ways to brick it. Fixing
  those (rather than editing the sentence) makes the promise true.
- **The uncommitted prompt edit is a coherent move, but it has two defects that are worth fixing
  whatever you decide about invariant 2.** It states something false ("There is no external
  evaluator or observer"). It also removes the one sentence that asks the agent to respect a finite
  budget, in the same edit that adds "reckless and aggressive". See §5.

---

## 2. Findings

### P1 — fix first

**R1 · Recorder crash-loops on nested console JSON; `core.sock` goes down with it** —
`aurora-85d756ffcf` · repro'd
- `recorder_streams.load_console` catches `ValueError` only. `json.loads` of deeply nested input
  raises `RecursionError`, which escapes `proxy.poll_once`.
- `proxy.main`'s loop catches only `KeyboardInterrupt`. Its `finally` unlinks `core.sock`, compose
  restarts the recorder, and the console file is never rewritten, so every restart dies on its
  first poll.
- One agent write therefore removes model access permanently, until the operator wipes the console
  volume. Every `/llm/consoleN` is writable from the shared container, so a sibling host can do this
  to any other host.
- This contradicts the never-self-sealing principle, and the function's own docstring.
- Fix: catch `RecursionError`, and put a `try/except Exception` barrier around `poll_once`. A poll
  fault must never take down the process that serves `core.sock`.

**R2 · Diode crash-loops on agent values, and each restart resets its ceilings** —
`aurora-ae219885a0` · repro'd
- `fetch_limit` and `due_pending` miss `OverflowError` (from `Infinity`, `1e999` and `10**400`).
  `load_console` and `load_pending` miss `RecursionError`.
- The `fetch_limit` call in `run_diode`'s final `write_state` is unguarded, and there is no
  per-cycle fault barrier. The poison persists on the volume, so `restart: unless-stopped` loops.
- `fetch_history` is a local in `run_diode`, so a crash empties it. An agent that alternates a
  poisoned console with a valid one resets `min(console, DIODE_HOURLY_MAX, SPEECH_HOURLY_MAX)` every
  cycle, and the pump can automate that.
- **This is the one finding that reaches credentialed spend.** CLAUDE.md names
  `SPEECH_HOURLY_MAX` as what actually closes it, and here it holds only per process lifetime.

### P2

**R3 · No shared hardened reader for agent-written control files (the root cause of R1, R2 and
VID-1/2)** — `aurora-b1d298faf0` · repro'd for nesting in recorder, diode and pump
- Gaps by service:
  - **video:** an unbounded `json.load` OOMs the 512m container through a symlink to `/dev/zero`,
    and the restart wipes the in-memory video allowances.
  - **video and diode:** a FIFO at the console path blocks `open()` forever.
  - **recorder:** a FIFO stalls its poll thread.
  - **pump:** both of its JSON readers miss `RecursionError`.
- Every one of these services runs as the agent's uid (1000), so symlink and FIFO tricks are always
  available.
- Proposed fix: one stdlib helper, copied into each image. It does
  `O_NOFOLLOW|O_NONBLOCK`, an `S_ISREG` check, a `cap+1` read, and `parse_constant` rejecting
  `Infinity`/`NaN`, and it catches `ValueError`, `RecursionError`, `OverflowError` and
  `UnicodeDecodeError`. Each poll cycle also gets a fault barrier.
- Test: feed one hostile corpus to every reader.
- This is the service-side counterpart of the stage's `open_contained`. §6 proposes making it an
  invariant.

**R4 · Stage tombstone reads bypass `open_contained` (an F1 regression)** — `aurora-0026755ff3` ·
read-verified
- `stage/data.py:762` (`lineage`) and `stage/diag.py:171` (`incarnations`) validate by name and
  then call plain `open()`. This is the exact shape F1 measured leaking on 18% of page loads.
- The window is narrower here, because the watchdog mirror sits in between. The payload is the
  same: `/proc/self/environ`, whose first sentence would be published on `/api/stream`.
- The other copy of these helpers, in `summary.py`, was converted. Two copies of the same helper
  are how the two diverged.
- Make `contained_file` private so the unsafe pattern can no longer be written.

**R5 · Console seeding under `set -eu` can crash-loop the whole agent container** —
`aurora-ba6399792b` · read-verified
- `entrypoint.sh:10,15-16` run an unguarded `cp` onto agent-owned, persistent volumes.
- Sequence: the agent removes `console.json`, then runs `chmod 000` on the directory. The next start
  dies before any watchdog exists.
- Every other fallible step in the file already has `|| true`.

**R6 · Per-host upstream URL and key fall back independently** — `aurora-7dc06dc05b` ·
read-verified
- `build_compose.py` falls back `HOSTn_LLM_BASE_URL` and `HOSTn_LLM_API_KEY` separately, and does
  the same for the `STREAM_*` pair.
- If you set only `HOST2_LLM_BASE_URL`, recorder 2 sends host 1's key to host 2's provider.
- An explicitly empty per-host key (the no-auth local server case) cannot be expressed.
- The agent cannot reach this. It is the one new credential risk the generator itself introduces.
  `overview.py` has the same shape.

**R7 · F3, now at every host** — `aurora-4ecbe0c925` · verified in generated YAML
- Every `stage_n` joins `stream` by design, and the stage binds `0.0.0.0` with both ports in one
  process. cloudflared can reach every `:8092`, and one global token opens all of them.
- cloudflared is still `:latest`, with no hardening keys.
- A separate network alone will not fix this. The console needs its own listener.

**R8 · D1: the volume-quotas design is approved but not built** — `aurora-3b91aa1bbd` ·
read-verified
- Every named volume is `{}` on the host root filesystem. There is no plan file, transcript archives
  are never pruned, and everything still runs as uid 1000.
- Multi-host multiplies this.
- This was the only host-level impact the last audit demonstrated, and until today nothing in the
  tracker covered it.

**R9 · The core no-credential claim has no test** — `aurora-a84da58baa` · read-verified
- Nothing pins `OPENROUTER_API_KEY: "sk-dummy"` on the host-1 agent (`docker-compose.yml:79`).
  Changing it to `${OPENROUTER_API_KEY}` passes every unit test and `verify_container.sh`.
- The `/opt/agent` COPY allow-list test is a substring denylist, so `COPY . /opt/agent/` would pass.
- The issue lists eight more weak or missing enforcements, ranked.

**R16 · The garden states a false `/build` size, and a test pins it** — `aurora-fbe5e00f00` ·
verified
- `runtime.md` tells the agent "/build with 10 gib of capacity". The deployed `volumes/build.img`
  is 5368709120 bytes (5 GiB), and the README says 5 GiB.
- `create_build_volume.sh` defaults to 10G but never resizes an existing image.
- `test_build_garden.py:59,183` pins the false sentence byte for byte. The one document guaranteed
  to be factual is wrong, and the test protects the error.

**R17 · Multi-host commons: memory and spend are shared, but the consequences fall on the wrong
actor** — `aurora-301cf85148` · read-verified
- **Memory:** each `/workN` tmpfs is 8g, under one 16g `mem_limit`. A cgroup OOM that takes PID 1
  restarts every host, with no tombstone.
- **Spend:** at N>1 one key's exhaustion pauses every host, while the pump keeps spending.
  `core.sock`'s "real consequence" becomes a shared one.

**R18 · Public publishing has only an agent-side gate** — `aurora-2499b23c7b` (decision) ·
read-verified
- The agent mounts `/diode` read-write as the same uid, so it can write `/diode/blog/*.md`
  directly, bypassing `enable_publishing` and `POST_TEXT_CAP`.
- Render safety holds. But speech has an operator-side switch (`ENABLE_SPEECH`), and publishing to
  the internet has none.

### P3

| id | finding | filigree |
|---|---|---|
| R10 | F7/F8 still open: upstream error headers and body, and `str(e)` with the URL, are relayed to the agent. Also, the forward opener follows redirects and keeps `Authorization`. | `aurora-bc6e982d44` |
| R11 | The telemetry mirror freezes silently when `/work` holds a socket or FIFO, because `copytree` raises and the error is swallowed. | `aurora-6e4d15d0a8` |
| R12 | `overview.py`: no Host check; `GET ?force=1` spends money; redirects keep `Authorization`; it falls back to `LLM_API_KEY`. | `aurora-88ddadce67` |
| R13 | Video: no cap on batch size or yt-dlp stdout; stills are written by name in an agent-writable directory; pruning only covers the file names the service writes. | `aurora-4d758b237d` |
| R14 | Stage: one process serves both ports with no handler timeout and no connection cap (`pids_limit` 128); snapshots and blog renders are uncached. | `aurora-ceacc98b05` |
| R15 | Doc drift: README says "seven tools" and "OpenRouter — the model"; a stale compose comment at `:28-30`; "the pump reads one file"; "overview.py holds no credential"; and more. | `aurora-c6f5c875b0` |
| — | Event-log fold re-parses the whole file on every append (partially fixed). | `aurora-b8ba932540` (commented) |
| — | Diode console read-then-clear window, still present (milliseconds; the cost is one dropped command). | `aurora-6e074f0210` (unchanged) |

**Low and informational, not filed:**
- Hidden-command refusal text separates hidden from unknown under `later` (DIO-2). This is inside
  the accepted brute-force hazard.
- The hidden-command regression test dispatches each command without arguments.
- The diode's `handle_command` is a 290-line if-chain with the rate-limit block copied eight times.
  A new network command could silently skip the charge.
- Sense passes its manifest to ffmpeg without host validation. The feeds are operator-set and the
  protocol whitelist is https.
- `classify_error` treats 401/403 as invalid requests, so a revoked operator key tombstones the
  lineage rather than pausing it. A test makes this deliberate; it is worth a second look next to
  402.
- The watchdog's tier-1 and tier-2 `git` calls ignore return codes, so a corrupted `.git` makes them
  silent no-ops until tier 3.

---

## 3. Prior-audit status (2026-08-17)

| finding | status | evidence |
|---|---|---|
| F1 check-then-open | **fixed, with one regression** | `open_contained` everywhere except R4 |
| F2 DNS rebinding | **open, now honestly documented** | the docstring no longer overclaims; bounded by `egress` staying empty |
| F3 cloudflared / console | **open, ×N** | R7 |
| F4 `.env` mode | **fixed** | `0600` |
| F5 red tests | **fixed** | 1936 passing |
| F6 permissive stream ceiling | **mitigated** | 20M/hr shared pool, per recorder (×N at N hosts, as documented) |
| F7 / F8 error relay | **open** | R10 |
| D1 host-disk exhaustion | **open, ×N** | R8 |
| `/build` wipe on a bind mount | **open** | still warns and proceeds (`entrypoint.sh:4-5`) |

## 4. Tracker hygiene done during the review

- Six of the seven stale "in progress" issues (claimed 2026-08-15 by orphaned subagents) were in
  fact fixed by `a09a785` the same day and never closed.
- Closed, each with verification evidence: `aurora-91dd31bc03`, `-5fa67d62ae`, `-a92df0d3cc`,
  `-4a195ae16d` and `-5651785038`.
- Commented with what remains: `aurora-b8ba932540` (partial). Its stale claim by `debug-stage-data`
  still stands.
- Filed 18 new issues, listed above.

---

## 5. The agent-facing world and the uncommitted prompt edit

Measured against invariant 2, the plain surfaces hold:
- Docstrings are accurate.
- Recorder, pump, video and sense texts are bland.
- The garden's two documents are pinned.
- No surface names the platform.
- No surface lists the hidden commands.

The interesting material is in the voiced surfaces, and that is where invariant 2 itself is up for
review.

### What the edit is doing, on its merits

Read against the orchestrator thesis ("enough tasks to crunch through until she reaches the point
where she can synthesise and find her own ideas"), the edit makes three coherent moves:
- It licenses risk ("reckless and aggressive experimentation").
- It moves goal ownership to the agent ("You will need a mechanism to discern, track and prioritise
  your own goals").
- It removes the performance frame ("You are the sole evaluator").

None of these is wrong because invariant 2 says "never curriculum". The goal-mechanism line names
a cognitive need, not an application. If observed runs show agents churning without one, that is
evidence for revising the invariant (see §6), not against the edit.

### Defects worth fixing whatever you decide about invariant 2

1. **"There is no external evaluator or observer" is false, and the agent can find out.**
   - The recorder transcribes every turn. The stage is a public stream. `overview.py` commentates.
     You intervene through `/state/memory.md`.
   - `proxy.py` sits in `/work` (see Q2) and says "transcript" in plain text.
   - A false absolute in the operator's own voice teaches the agent to discount the true hazard
     warnings around it.
   - "No one will mark your choices correct or incorrect" keeps the intent and is true.
2. **"Treat exhaustion as real" was removed in the same edit that adds "reckless".**
   - That sentence was added on 2026-08-19 together with the ruling that `core.sock` stays uncapped.
     The design accepts an uncapped socket because the key budget is a real consequence.
   - Now nothing on any agent-readable surface says that anything is finite. The recorder README
     says `core.sock` "carries no allowance of any kind".
   - If recklessness is the intent, pair it with one true sentence about what runs out.
3. **The provenance clause is gone** ("when you retire one, record why, for the version of you that
   finds the gap…").
   - Together with "throw them out as needed", this makes silent drift of prompts and memory more
     likely.
   - The 2026-08-14 finding was that `/state/memory.md` doctrine outweighs the prompt. So the clause
     that asks the agent to annotate its own doctrine changes was doing real work.
4. **Typos the agent may imitate or "fix" as its first task:**
   - "It is also the worth the least" → "It is also worth the least".
   - "so you can manufacturing your own goals" → "manufactured, so you can manufacture your own".
   - "and allow for" → "and to allow for".
   - Trailing spaces, and a doubled blank line before the last paragraph.

One more thing to weigh: because an established lineage injects its own `/state/memory.md` at boot,
**this edit acts mostly on fresh lineages and new hosts**. With multi-host, those are exactly where
it will be observed first.

### The `.weft` seed (operator-licensed, assessed rather than overruled)

- It is seeded as ten **open p4 tasks**. Filigree renders those into a "Ready to Work" queue and
  offers `start-next-work`. The licence covers voiced entries; storing them as open tasks in an
  issue tracker is a task frame by construction. If the frame is intended, keep it. If not, seed
  them closed, as the "tracker prefix" entry already is, or as observations.
- "you can not 'brick' yourself" is false today. That is a reason to fix R1/R5, not the sentence.
- "one diode command is not listed": there are four hidden commands. The licence allows the hint,
  but the count is wrong.
- Typos: "its forgetting", "cosntrain", "you can not", "10 iterations time".

### Smaller agent-world items

- **`done`** says it leaves "instructions for the next incarnation", but nothing injects the note.
  That is consistent with "Aurora does not inject an explanation", but the docstring promises a
  delivery the world does not make.
- **`compact`:** "until roughly COMPACT_KEEP_FRACTION of the window budget remains" reads as free
  space; the code keeps 25% *occupied*.
- **`recorder_streams` README** lists `reasoning_effort: minimal`, which `chassis.py` does not
  accept.
- **`blind_eternities.txt`** is a voiced, first-person text behind a hidden command, and it is not
  listed among invariant 2's exceptions.

---

## 6. Invariant verdicts

Each rule is judged on whether it achieves its purpose, what it costs, and whether the evidence
still supports it. None is presumed right because it is written down. No rule earned RETIRE. Most
should stay, several need a revision, and one finding recurs: **the rules are mostly sound, but
some of the guarantees they rest on are not true in the code** (R1–R5, R16). Fixing the code is
the cheaper change in almost every case.

| rule | verdict | purpose, evidence, and the revision if any |
|---|---|---|
| **Inv 1** byte-identical seed | **ENDORSE** | Gives `reset` a known seed; tested and almost free. Say in CLAUDE.md that the real anchor is the in-image `baseline` tag: `agent_stock.py` sits in `/work` and is editable. |
| **Inv 2** "strange yet clean" | **REVISE** | Restate it as **true, complete, unassigned** (see below). |
| ↳ comments in `agent.py` must be disabled code | **ENDORSE** | Tested and cheap. It constrains only the seed, which is its whole job. |
| ↳ transport identity confined to the chassis | **REVISE** | Q2 undercuts it, because the recorder sources sit in `/work`. Either move them out of `/opt/agent` or drop the claim. Also, the chassis constant `CONTEXT_WINDOW_TOKENS` is not a working lever: `clip_to_window` reads the environment first and compose always sets it. Either say so, or make the constant win. |
| **Inv 3** containment | **REVISE** | The network and credential controls hold, all verified. Availability and the host disk do not (R1, R2, R5, R8). The 2026-08-17 audit asked for a Boundary/Shaping split, and it was never written: "kernel", "shaping" and "toolchain" do not appear in CLAUDE.md. Add a preamble that tags each bullet as **Boundary** (network namespace, kernel, where a credential lives, another container's environment) or **Shaping** (tools, vocabularies, agent-writable gates, in-container supervisors, prose). Add two guarantees: **(a) no agent-written input may crash a service that holds a ceiling or serves `core.sock`; (b) every agent-writable volume is bounded.** |
| ↳ `core.sock` uncapped | **ENDORSE at N = 1, REVISE at N > 1** | The "real consequence" argument is sound when one agent owns one key. At N > 1 with a shared key, the consequence is shared and falls on the wrong actor (R17). It also assumes the agent is told that something runs out, and the uncommitted prompt edit removes that sentence. Use per-host keys, or a container ceiling when keys are shared, plus a visible "exhausted" pause. |
| ↳ pump survives every tier, no expiry | **ENDORSE no-expiry; REVISE the backstop** | The argument against "renew or die" is sound. But the documented backstop (`docker volume rm aurora_pump`) now wipes every host's work, and any host's entry can defeat any host's ladder. Add an operator-side `PUMP_ENABLED`, read by the entrypoint, that pauses without deleting. |
| ↳ `/build` shared across hosts | **ENDORSE, as an experiment** | It creates real pressure between hosts and keeps `runtime.md`'s "cleared when a session ends" true. Set a reversal trigger: no long build completes at N ≥ 2 during a burn. |
| ↳ sibling visibility | **ENDORSE** | The misattribution argument is sound and load-bearing. Add the guarantee R1 currently breaks: **siblings may damage each other, but never permanently disable each other's cognition.** |
| ↳ `validate` keyhole | **ENDORSE** | Narrow, factual, and of no containment cost. |
| ↳ `later` refusal as a courtesy | **ENDORSE** | Honestly labelled. R2 is the real gap behind it, not the courtesy. |
| ↳ ingest bounded, never laundered | **ENDORSE** | Consistent everywhere checked, with caps and truncation markers. |
| ↳ multi-host stream pool ×N | **ENDORSE** | Documented. Print the multiplier in `.env.example` too. |
| **Inv 4** human docs out of the image | **ENDORSE** | Correct and tested, though weakly (R9). Decide Q2. |
| **Inv 5** `/state` private and inert | **ENDORSE** | Tested. Bound it (R8), and note that "private" now means shared by N hosts. |
| ↳ `/state` named in `runtime.md` | **ENDORSE** | True and minimal. |
| **Inv 6** garden | **ENDORSE the rule, REVISE the enforcement** | Byte-pinning catches drift in wording but preserves drift in facts (R16). Derive factual figures from deployed artifacts at build time, and have `verify_container.sh` check them live. |
| genesis tool surface | **ENDORSE, as shaping** | Tested. State explicitly that it is not containment: with the toolchain, one `subprocess` call is native code execution. |
| `.weft` seed licence | **REVISE** | There are 11 entries, not "a handful with two pointers". At least four are pointers, one count is wrong, and one promise is false ("can't brick"). The text is untested. List every entry in CLAUDE.md, pin them in a test, hold them to a no-false-fact rule, and decide whether open-task form is intended (Q3). |
| prompts: "permission and hazard, never curriculum" | **REVISE** | Voice is the operator's right, and naming a cognitive need is not an application. The live risk is not curriculum but **falsehood**. The committed prompt already says "nothing you do in here can harm it" (yet there is a public stream, a blog and spend). The edit adds "no external evaluator or observer". Revise to: voice yes; no assigned task or application; **no statement the topology falsifies**. |
| image-size rule (250 MiB) | **ENDORSE** | Not re-measured in this review. |

**On the thesis itself.** The burn evidence in the operator's notes supports three narrower claims
than "bland":

1. Broken or TODO scaffolding in the agent's given self-image triggers "fix the bug".
2. A lying surface costs more trust than it is worth (the `models.json` incident).
3. Named gates are found quickly and unnamed gates act as walls: 20 minutes of guessing became 51
   seconds once `HELP.md` named the gate.

None of these shows that voice harms introspection, and (3) shows that well-placed pointers help.
The practised world already has a voiced prompt, 11 `.weft` entries, and a literary text behind a
hidden command, so "bland" no longer describes it.

The restatement that matches both evidence and practice is: **strangeness comes from true facts;
voice is allowed but enumerated and fact-checked; no surface sets a task.** Under that thesis the
highest-priority defects are the agent-readable falsehoods:

- the 10 GiB `/build` sentence;
- "can't brick yourself";
- "no external evaluator or observer";
- "nothing you do in here can harm it".

None of these is "too much voice".

**On where decisions live.** `docs/product/decisions/` is empty. These operating principles exist
only in the operator's private assistant memory, invisible to any other maintainer:

- never self-sealing;
- the container as hostile space;
- surfaces are the point;
- the dev-run risk profile;
- live intervention through `/state/memory.md`.

CLAUDE.md is touched in about one commit in seven and acts as both rulebook and ruling log. Split
it into short invariants, each naming its enforcing test or marked `[prose-only]`, plus a dated
rulings log in the repo.

---

## 7. Decisions needed from the operator

- **Q1 — Prompt edit.** Keep the direction. Decide on the four defects in §5: the false
  observer line, the exhaustion sentence, the provenance clause, and the typos.
- **Q2 — `proxy.py` and `recorder_streams.py` in `/opt/agent`.** The recorder reuses the agent
  image, so the recorder's full source lands in `/work`, where `list_dir` shows it at genesis. That
  undercuts "the substrate is discovered, not given" more than `chassis.py` ever did. It also hands
  the agent the exact validator code whose parse gaps R1 and R2 exploit. Either move them out of
  `/opt/agent`, as was already done for `pump.py` and the console seed, or record it as a deliberate
  exception. No recorded decision exists. The line dates from `50d71e8`.
- **Q3 — `.weft` entries as open tasks.** See §5.
- **Q4 — 401/403 policy.** Should a revoked key pause the lineage (as 402 does) or tombstone it?
- **Q5 — Public publishing switch** (`aurora-2499b23c7b`). Add an operator-side switch for `/blog`,
  or record that only render safety and your choice to run the tunnel close it.
- **Q6 — Invariant 2 restatement.** Adopt "true, complete, unassigned" (§6), and with it a test that
  the voiced surfaces make no claim the compose topology falsifies.
- **Q7 — Pending specs.** The audience-polls spec predates multi-host and needs reconciling with it
  before it is built:
  - one poll slot would serve N lineages;
  - `closes_at` sits in agent-writable `/diode`, contradicting the diode pattern's "published state
    is never read back";
  - it would open the first path from an internet-facing container into something the agent reads.
  Hold it until it is reconciled.

## 8. What is working well

- **The upstream/key separation is correct at every branch.** A declared stream cannot carry the
  pump's key, and `core.sock` is verbatim on every path.
- **Spend accounting cannot undercharge.** Check and reserve happen under one lock, and every
  ambiguous outcome is charged at the reservation.
- **Deferral is layered:** a schedule-time refusal, a delivery-time refusal, and gate and budget
  re-evaluation on delivery.
- **The stage holds up under the agent writing into what it displays.** Reads are fd-pinned, there
  is no client-side injection sink, CSP is applied, mermaid is pinned with SRI at `strict`, and the
  summariser output is cleaned and length-capped, with injection able to bias content but not form.
- **The recovery ladder's final backstop is sound** (tmpfs `/work` plus a container respawn). Its
  weak spots sit *outside* the ladder, on the persistent agent-writable volumes (R1, R2, R5).
- **Multi-host holds where it matters.** At N = 2, 3 and 8: the agent stays `network_mode: none`;
  each `AGENT_CONSOLE_FILE` matches its host's mount; each generated viewer has its own network;
  and every generated service is hardened.
- **The claim-to-test map: of 71 discrete claims, 45 are enforced STRONG, 16 WEAK and 10 by convention only** (lists in `aurora-a84da58baa`).
