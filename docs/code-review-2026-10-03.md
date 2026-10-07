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

---

## Addendum: fixes on branch review-fixes-2026-10-03 (2026-10-03)

The findings above were fixed on branch `review-fixes-2026-10-03`, cut from `03088d7`, against
the plan `docs/superpowers/plans/2026-10-03-review-fixes.md`. The plan ran as 16 tasks, each
implemented, reviewed and, where the review asked, fixed and re-reviewed. A final whole-branch
review returned "ready to merge after fixes", and a final fix wave applied those fixes. This
addendum is sourced from the execution ledger, which is gitignored and local to the workspace,
and from `git log 03088d7..HEAD`; it is the durable copy of what the ledger recorded.

At the end of the final fix wave the suite is **2238 passed, 1 skipped**, with no warnings
(`pytest --ignore=tests/test_container_smoke.py`). `ruff check` and `ruff format --check` are
clean, and `agent.py` is byte-identical to `agent_stock.py`. As in the review itself, no Docker
command was run and no live stack was probed. The open deploy-time facts are listed in the plan's
Deployment section and summarised in A.6.

### A.1 What the branch fixed

The filigree column gives each issue's tracker state when this addendum was written. A closure
reads "fixed on branch (not yet merged)" (see A.7).

| finding | outcome | commits | filigree |
|---|---|---|---|
| R1 recorder crash-loop | **fixed.** The console reader follows the hostile-input contract (pinned non-following open, `S_ISREG`, capped read, `RecursionError`, non-finite JSON), and `proxy.main` has a poll-fault barrier. A stream whose serve thread fails to start is retried. | `ea29f15`, `0522c92` | `aurora-85d756ffcf` closed |
| R2 diode crash-loop and ceiling reset | **fixed.** Readers and every numeric coercion are hardened, there is a per-cycle fault barrier, and spend stamps update the shared history in place, so a fault after a stamp cannot return the allowance. `console.json` is read and cleared in one step. The counters stay process-local (ruling 2). | `bf228b8`, `bdfc8ad`, `b417632` | `aurora-ae219885a0` closed |
| R3 no hardened reader | **fixed, per service.** Each reader implements one written contract instead of a shared module (ruling 1). `_read_agent_file` and `_reject_float` have one source text in the recorder, diode, pump and video, pinned by `tests/test_hostile_reader_identity.py`. One hostile corpus (`tests/hostile_inputs.py`) and a hang guard exercise every reader. | `ea29f15`..`65072ae`, `83059da` | `aurora-b1d298faf0` closed |
| R4 stage tombstone reads | **fixed.** Tombstone and sense-status reads go through descriptor-pinned opens. `tests/test_stage_open_guard.py` fails on any file-opening call in `stage/` outside a short allow-list. `contained_file` was not made private. | `21ee6cc`, `83059da` | `aurora-0026755ff3` closed |
| R5 entrypoint seeding | **fixed.** Console seeding is best-effort, and a failure writes one warning to the container log. | `c5427d2` | `aurora-ba6399792b` closed |
| R6 per-host URL/key fallback | **fixed.** `recorder_streams._resolve_pair` resolves each upstream as a (URL, key) pair. The generator emits `HOST_*` placeholders beside unchained globals. The recorder warns at startup about a host URL without its key and about a host key without its URL. | `d36e21c`, `79995bd`, `83059da` | `aurora-7dc06dc05b` **verifying** (not closed) |
| R7 F3 at every host | **fixed, digest pin open.** Each stage console runs as its own service (`stage_console`, `stage_console_n`), alone on a console network that cloudflared never joins; `STAGE_ROLE` selects the role. cloudflared gains `read_only`, `cap_drop: [ALL]`, `tmpfs /tmp`, `no-new-privileges` and `CLOUDFLARED_IMAGE`, still defaulting to `:latest`. | `6d96e0e`, `109e0f9`, `8e41142`, `b24d0af`, `346ccb3`, `8f9a524` | `aurora-4ecbe0c925` closed |
| R8 D1 volume quotas | **open.** Not in scope; an operator decision (ruling 7). | — | `aurora-3b91aa1bbd` open |
| R9 untested credential claim | **fixed.** Tests pin the dummy key, the exact `/opt/agent` COPY line, `/state`, the recorder field, the generated services, the voice and the deferral claims. 18 of 18 applied mutations were caught; two voice mutations were not run (A.4). | `a800b31` | `aurora-a84da58baa` closed |
| R10 F7/F8 error relay | **fixed.** The relayed error is reduced to message, status code, type and reason, and headers are allow-listed on both the error and success paths. Redirects are refused, not followed. Plain text is relayed only when it is at most 512 bytes and contains no `<` and no `{`. The raw body goes to the recorder's stderr, capped at 4 KiB, and `repr(e)` is key-redacted. | `e341e3b`, `6828a08`, `826c29b`, `83059da` | `aurora-bc6e982d44` closed |
| R11 telemetry mirror freeze | **fixed.** The mirror skips sockets and FIFOs. | `1c0c230` | `aurora-6e4d15d0a8` closed |
| R12 `overview.py` | **fixed.** It validates Host, makes forced commentary a rate-limited POST, refuses redirects and pairs its key with its URL. Refresh stays viewer-driven, and failed retries are throttled. | `b2171a7`, `2c02d26` | `aurora-88ddadce67` closed |
| R13 video bounds | **fixed.** Batches are capped (`MAX_COMMANDS_PER_CYCLE = 64`), and so is subprocess stdout. Writes go through temporary files. Directory work is anchored to non-following descriptors, scans are bounded, and pruning removes unexpected entries in `output/` and `stills/`. `check_rate_limit` updates the caller's history in place. | `ce62355`, `65072ae`, `83059da` | `aurora-4d758b237d` closed |
| R14 stage public port | **fixed.** A bounded request semaphore answers 503 without starting a thread, handlers time out after 10 s, the stream snapshot is cached (stale-while-revalidate, with a bounded cold wait), and so are blog renders. | `9c27c17`, `7479062`, `83059da` | `aurora-ceacc98b05` closed |
| R15 doc drift | **fixed.** | `28521de`, `ce5530e` | `aurora-c6f5c875b0` **in progress** (not closed) |
| R16 false `/build` size | **fixed.** The garden states the capacity of the deployed `volumes/build.img` (or `AURORA_BUILD_SIZE`), and the test pins the document with the figure injected. | `b8f0acc` | `aurora-fbe5e00f00` closed |
| stale: event-log fold rescans | **fixed.** The fold is incremental from a saved offset and verifies the retained tail before trusting it. It rebuilds on an inode change, a shrink or a tail mismatch, and drops its cache entry on a merge fault. | `63f9782`, `b3eccc1` | `aurora-b8ba932540` closed |
| diode read-then-clear window | **fixed by Task 2.** `consume_batch` is the single read-and-clear. | `bf228b8` | `aurora-6e074f0210` **still triage** (not closed) |

R17 and R18 were deferred to the operator (ruling 7) and are listed in A.5.

### A.2 Prior-audit status after the branch

| finding | status after the branch | evidence |
|---|---|---|
| F1 check-then-open | **fixed, regression closed** | R4: `21ee6cc`; the AST guard pins it |
| F2 DNS rebinding | **unchanged**: open, honestly documented | not in the branch's scope |
| F3 cloudflared / console | **fixed by the console split; digest pin still open** | R7. The hardening keys are untested against the live cloudflared image. |
| F5 red tests | **fixed** | 2238 passed, 1 skipped |
| F6 permissive stream ceiling | **mitigated** (unchanged) | `.env.example` now states the ×N aggregate (`d36e21c`) |
| F7 / F8 error relay | **fixed** | R10 |
| D1 host-disk exhaustion | **still open** (operator decision) | R8 |
| `/build` wipe on a bind mount | **unchanged** | `entrypoint.sh:4-5` still warns and proceeds; the branch changed only its console-seed lines |

### A.3 Rulings made during execution

The plan named no separate spec, so where `CLAUDE.md` and the issue texts were silent the
controller ruled. These are every ruling in the ledger, in order, quoted as recorded. Where the
ledger did not state the cost of being wrong, the entry says so. Rulings 1-8 were made before
execution, 9-21 settled the plan review's conflicts, 22-33 were made during the tasks, and 34-35
at the final review.

1. *(pre-flight)* per-service hardened readers to a common contract plus a shared test corpus, not a
   shared cross-image module — each service is its own image and CLAUDE.md asks to keep file
   boundaries; a shared module would need new COPY lines in four Dockerfiles and could land in
   /opt/agent (agent-visible) **Cost if wrong:** readers drift again; mitigated by
   tests/hostile_inputs.py exercising every reader. (Deviates from aurora-b1d298faf0's proposal.)
2. *(pre-flight)* diode and video hourly counters stay process-local; the fix is that no agent input
   can crash either process — persisting them on /diode or /video would put them on an
   agent-writable volume and break "published state is never read back" **Cost if wrong:** an
   operator restart still resets the window (accepted, as for video today). (Deviates from
   aurora-ae219885a0's framing.)
3. *(pre-flight)* F3 is fixed by splitting the console into its own service (stage_console) on a
   console network, not by binding to an interface IP — Docker port publishing with multiple
   networks is fragile **Cost if wrong:** one more container per host.
4. *(pre-flight)* no cloudflared digest is pinned; the image becomes
   ${CLOUDFLARED_IMAGE:-cloudflare/cloudflared:latest} with hardening keys — no digest can be
   verified offline and pulling is an outward side effect **Cost if wrong:** still unpinned until
   the operator sets it (added to the decisions list). Hardening keys (read_only, cap_drop) are
   untested against the live cloudflared and need an operator smoke test.
5. *(pre-flight)* the /video root is not pruned; only output/ and stills/ (including unexpected
   entries) — the root is the agent's own space **Cost if wrong:** the agent can fill its own volume
   (bounded by D1, deferred).
6. *(pre-flight)* aurora-a84da58baa items 5 (verify host 2) and 6 (docker-skip visibility/CI) are
   not in Task 15 — both need Docker or CI that is not in scope **Cost if wrong:** generated-host
   runtime checks remain manual.
7. *(pre-flight)* deferred to the operator decisions pass, not implemented: D1 volume quotas (data
   migration and retention of the external record), R17 multi-host commons (key and tmpfs policy),
   R18 publishing switch, the prompt edit, the .weft text, agent.py docstrings (done/compact), Q2
   proxy.py in /opt/agent, Q4 401/403, the reasoning_effort "minimal" mismatch, the cloudflared
   digest, and the hard-coded 8 gib/16 gib garden figures (same class as Task 13). **Cost if wrong**
   (not stated in the ledger; added here): each deferred item stays as it stood at `03088d7` until
   the operator decides, so the risks the review names for them (R8, R17, R18, Q2, Q4 and the §5
   text defects) remain live in the meantime.
8. *(pre-flight)* the per-host pair resolves in proxy.py through HOST_* env vars — compose
   interpolation cannot express "host key only when host URL set" **Cost if wrong:** an extra env
   indirection in the recorder.
9. *(plan review, C1)* Task 6 keeps a stderr diagnostic (`|| echo "warning: could not seed the llm
   console" >&2`) rather than `2>/dev/null || true` — without it the failure mode is "streams off,
   nothing anywhere says why"; entrypoint stderr reaches the container log, not the agent **Cost if
   wrong:** one extra line in the container log.
10. *(plan review, C2)* per-host console networks (`console` for host 1, `console_n` for each
    further host), not one shared `console` — matches the generator's `viewer_n` pattern, needs no
    new rationale in CLAUDE.md, and each console is the sole occupant of its network **Cost if
    wrong:** N networks instead of one (still under Docker's default address pool at 8 hosts).
11. *(plan review, C3)* Task 9 relays `error.message` only (`{"error": {"message": <capped 2 KiB>,
    "code": <status>, "type": <str if present>}}`), never the parsed upstream object —
    `chassis.classify_error` reads `status_code` and `str(exc)`; openai 2.41.0 builds that string as
    `f"Error code: {status} - {parsed body dict}"` (`_base_client.py:416-425`), which contains the
    relayed `error.message`, so 402/exhaustion classification survives (corrected by re-review D5;
    the test builds the exception through the SDK's status-error factory, not by hand); OpenRouter's
    `error.metadata` is the F7 payload **Cost if wrong:** a provider field the chassis would have
    wanted is dropped (none known).
12. *(plan review, C4)* Task 12 is kept, with the in-place-rotation guard (verify retained bytes
    before trusting the offset) mandatory; it is the explicit cut-line of group C — three reviewers
    converged on the same cheap guard, and the fold shortens the snapshot build Task 14's 503
    cascade depends on **Cost if wrong:** one function, independently revertible; dropped outright
    if the live build-time/append-rate check shows the full fold is cheap.
13. *(plan review, C5)* a "Deployment (operator steps; not executed by this plan)" section is in the
    plan; the no-docker constraint stands — the constraint forbids running docker, not describing
    what the rebuild implies; the plan is what the operator reads before deploying **Cost if
    wrong:** none; the section executes nothing.
14. *(plan review, C6)* Q4 (401/403 chassis classification) stays deferred; Task 7 names the
    consequence, adds a recorder startup warning, and the Deployment section carries the `.env` grep
    — a wrong operator key already reaches 401 today; Task 7 makes "no key" explicit rather than
    creating the path **Cost if wrong:** a misconfigured host walks the tier ladder every
    incarnation until the operator reads the warning. Human to confirm it stays deferred.
15. *(plan review, C7)* Task 2 splits absent from unreadable. Absent `console.json`: keep the
    diode's recreate of `{"commands": [], "variables": {}}`. Unreadable, over cap, or non-regular:
    never rewrite; return `([], {})`, one output line, reason in `state.json` — recreating an absent
    file loses nothing and changing it is a visible world change; rewriting an unreadable file
    destroys the agent's variables silently, which in multi-host reads as a sibling attack **Cost if
    wrong:** a hostile file persists across cycles (harmless once the barrier is in place).
16. *(plan review, C8)* `MAX_COMMANDS_PER_CYCLE = 64`, above the summed default allowances
    (`DEFAULT_VIDEO_LIMIT + DEFAULT_STILL_LIMIT + DEFAULT_TEXT_LIMIT = 1 + 20 + 20 = 41`, confirmed
    from `video.py:169-171`, closing synthesis gap 6) — the cap bounds per-cycle work, not spend;
    the hourly allowances already bound spend; the output line names how many commands were dropped
    **Cost if wrong:** a batch over 64 truncates with a factual line saying so.
17. *(plan review, C9)* Task 14 releases the request semaphore only in an overridden
    `process_request_thread`'s `finally`, never in `shutdown_request` —
    `ThreadingMixIn.process_request_thread` calls `shutdown_request` in its own `finally`, and the
    503 fast path reaches it without having acquired, so `BoundedSemaphore.release` would raise
    `ValueError` out of the accept loop **Cost if wrong:** none found.
18. *(plan review, C10)* the AF_UNIX `sun_path` length and sandbox `PermissionError` cases in Task
    10 are blocking, not a note — cheap to state (`monkeypatch.chdir` + relative bind, or
    `pytest.skip`), and a test that fails on path length blocks the branch like any other **Cost if
    wrong:** a skipped test on an exotic sandbox.
19. *(plan review, controller, form left open by synthesis 1e)* the shared `_read_agent_file(path,
    cap)` helper returns a tuple, `(data, None)` on success and `(None, "<factual reason>")` on
    refusal, not a module-local exception; the reasons are four distinct strings — over cap, not a
    regular file, unreadable, and absent (`errno.ENOENT` from the pinned open; a dangling symlink
    counts as absent) — so Task 2 can key its recreate on absent alone (re-review D3) — it matches
    pump's existing `(None, reason)` shape, lets Task 1 wrap it into its factual error strings, and
    keeps the identity test to one function body per module (an exception form would need an
    identically defined class in four files) **Cost if wrong:** four small helpers to re-shape
    together.
20. *(plan review, controller, attribution, W15)* the plan says "end every commit message with the
    Co-Authored-By attribution line your session's harness provides" and hard-codes no model name —
    `git log` shows mixed attributions **Cost if wrong:** none.
21. *(plan review, controller, Task 9 item 6)* the success-path header allow-list (`proxy.py:557`)
    is in Task 9 as a should-fix with an escape hatch (name the header the client depends on in the
    commit, leave the path unchanged) — the same leak exists on the success path **Cost if wrong:**
    deferred by the implementer with a stated reason, carried below.
22. *(Task 1, review)* two Minor findings (multi-line poll-fault print; hostile_inputs mkdtemp leak)
    were put into fix round 1 — the brief says "one line" and Tasks 2-4 reuse hostile_inputs **Cost
    if wrong:** a slightly larger fix diff.
23. *(Task 2, review)* the global contract gains "parse_float rejects non-finite" and "spend stamps
    survive faults" (commit after bf228b8) — the review showed both are contract gaps, not Task 2
    specifics **Cost if wrong:** Tasks 3/4 carry slightly more text.
24. *(Task 2, review)* Task 2 fix round 1 also applies parse_float to recorder_streams.load_console
    and adds a `1e999` case to tests/hostile_inputs.py — same contract, one-line change, and the
    corpus is shared **Cost if wrong:** Task 2 touches a Task 1 file (recorder tests re-run).
25. *(Task 2, review)* Minor 5 (a directory at HELP.md stops state.json) and Minor 7 (_snapshot
    returns None for FIFO/dir/symlink, so the byte-identity assertion proves nothing) join fix round
    1 — 5 hides console_error, a robustness gap of the class this task closes; 7 is a test that
    asserts nothing (Important by the rubric) **Cost if wrong:** a larger fix diff.
26. *(Task 4, review)* fix round 1 also includes the pre-existing large-directory OOM
    (prune_tree/newest_names list every name; around 1M entries OOMs 512m and resets the
    allowances), a real-handle_command stamp-survival test, the 0600 mode regression and stale
    docstrings — the OOM is this task's own objective (no agent input resets allowances) and the
    diode lesson makes the real-path stamp test load-bearing **Cost if wrong:** a larger fix diff.
27. *(Task 4, fix round)* _replace_bytes uses a dir_fd random-name O_CREAT|O_EXCL|O_NOFOLLOW loop
    rather than tempfile.mkstemp — mkstemp cannot take dir_fd and the loop keeps its guarantees
    **Cost if wrong:** none known.
28. *(Task 5, deferred minor)* Task 5: minor (deferred, plan-mandated): allow-list entries
    ("data","open_contained") and ("data","_read_capped") exempt functions with no open( call,
    loosening the guard. Ruling: drop both in the final fix wave — the brief listed them by mistake
    **Cost if wrong:** none (the guard still passes without them). *Superseded by 34.*
29. *(Task 7, review)* a host key without its host URL is silently ignored (plan-mandated), which
    means that host spends the global key. Add a stderr warning ("host key configured without an
    upstream") in the final fix wave; the plan now has an extended pre-deploy grep and a Task 16
    CLAUDE.md sentence about the pairs **Cost if wrong:** an operator surprise at deploy. *Applied
    in `83059da`.*
30. *(Task 9, review round 1, plan scope)* the relay also carries top-level string
    message/detail/error (and a non-JSON body's text) with a 2 KiB cap, plus `reason` = a string
    error.code capped at 64; code stays the HTTP status — the brief's message-only reduction turned
    non-OpenRouter exhaustion and model errors (detail "Insufficient credits", code
    "insufficient_quota", vLLM top-level message) from transient/model into invalid_request
    (tombstone instead of pause), and CLAUDE.md calls that classification load-bearing **Cost if
    wrong:** slightly more upstream text reaches the agent (capped, no metadata).
31. *(Task 9, review round 1)* repr(e) on the generic exception path is key-redacted before stderr
    (operator log hygiene; reviewer probe showed a newline-bearing key appears in repr) **Cost if
    wrong:** none.
32. *(Task 9, review round 2; narrows 30)* non-JSON text is relayed only if it is at most 512 bytes
    after strip and contains no "<"; HTML pages and long text get the fixed body — HTML error pages
    carry host names, ray IDs and egress IPs (F7/F8 class) **Cost if wrong:** HTML-only exhaustion
    pages lose transient classification (tombstone instead of pause). *Widened in the final fix wave
    (`83059da`): the text must also contain no `{`.*
33. *(Task 14, review)* fix round 1 also covers shutdown() in finally, explicit daemon_threads=True,
    refusal security headers, blog key + ino/ctime, and a timeout on the cold-cache wait falling
    back to the empty snapshot — all cheap; the cold wait otherwise holds a permit indefinitely
    (spec-mandated shape, refined) **Cost if wrong:** on the first slow build a viewer may see an
    empty snapshot for one poll.
34. *(final review)* correct the earlier Task 5 ruling — keep ("data","open_contained") on the
    allow-list, drop only ("data","_read_capped") — the final reviewer showed open_contained calls
    os.open, which the guard matches (the earlier "cost if wrong: none" was false) **Cost if
    wrong:** none (the guard test confirms). *Applied in `83059da`.*
35. *(final review)* the final fix wave also writes an Addendum to docs/code-review-2026-10-03.md
    (rulings, open items, decisions queue, deploy checklist), so the ledger content outlives the
    workspace **Cost if wrong:** a longer review document.

### A.4 Findings left open, and deferred minors

None of these blocks the merge. The final review triaged each as "leave". They are condensed from
the ledger, grouped by task.

**Not verified.** Task 15's reviewer could not run two of its voice-test mutations, because the
reviewer's session blocked them: adding "annoying" to a `chassis.py` string, and adding "!" to a
tool parameter description. The controller did not run them on the reviewer's behalf. Whether
`tests/` catches those two mutations is therefore unverified.

**Out of scope, raised for the final review:**
- With `/diode/output` a regular file, a cycle that reports a console problem or runs a command
  raises before the guarded writers. `state.json` is then never written, and the problem line
  repeats every cycle (`diode.py:1627-1628`; present before the branch).
- A 304 from the upstream relays a fixed body with a 304 status. h11 discards the body, which
  could desync a kept-alive HTTP/1.1 connection (predates the branch; unrealistic for a POST).
- The watchdog's tier-1 and tier-2 `git` calls ignore return codes, so a corrupted `.git` makes
  them silent no-ops until tier 3.
- `blind_eternities.txt` is a voiced text behind a hidden command, and invariant 2 does not list
  it among its exceptions.

**Deferred minors by task:**

| task | items |
|---|---|
| 1 recorder | A dead `elif name == "empty"` branch. `test_specific_reasons` lacks the empty-file reason. There is no helper-level symlink-to-device ("unreadable") case. A rename and the import order in `test_recorder_streams.py`. |
| 2 diode | The `consume_batch` docstring overstates "left for the next cycle". A mid-batch fault drops the rest of a cleared batch (at-most-once, as before). The `_run_cycles` test sets no `fetch_budget`, so `SPEECH_HOURLY_MAX` is not the binding ceiling there. The first line of `check_rate_limit`'s docstring still says "new_history". Test nits in `test_diode_hostile.py` and `test_diode.py`. `b417632` cites pre-fix line numbers. |
| 3 pump | The FIFO-at-`state.json.tmp` test never creates the FIFO. The head-drop FIFO test never reaches the head-drop branch. `append_log` prints one stdout line per drained line when the log path is hostile (unbounded; dedupe per path). |
| 4 video | The opens-nothing-by-name test matches only a literal `open(`. There is no cap-path grandchild test. One assertion uses a process-global `os.waitpid(-1)`. A root skip in the blocked-output test. `select.select` raises `ValueError` (caught) for fd >= 1024. `_replace_bytes` keeps the setuid, setgid and sticky bits. The boundedness tests forbid only `os.listdir`. `MAX_PRUNE_REMOVALS_PER_CYCLE` applies per call, giving 10,000 per cycle. Unremovable entries are revisited every cycle, at about 6 µs each (latency only). The factual `HELP.md` sentence on foreign entries in `output/` and `stills/` is an operator decision. |
| 5 stage guard | The guard works per function. `os.open`, `fdopen` and aliased imports are not matched. The swap tests lack a positive control. The guard test uses `open(path).read()` without a context manager. |
| 6 entrypoint | The guard test is structural (it counts `\|\|`). `cp -r /opt/agent` into a fresh tmpfs at `entrypoint.sh:18` and `:42` is unguarded, but it is not agent-reachable at start. |
| 7 upstream pair | The `test_multi_host` global-pair assertions are not per-recorder. The `models.json` file itself is not exercised. An obscure `StopIteration` stub. A 109-character docstring line in `recorder_streams.py`. (The untested STREAM half of the warning was covered in the final fix wave.) |
| 8 `overview.py` | The redirect test is indirect. IPv6, mixed-case and trailing-dot Host values are untested (exact match rejects them). The status assertions accept 421 or 403. HEAD and other verbs reach 501 without the Host check. |
| 9 error relay | The redirect target is not logged when `Location` is missing or has a disallowed scheme (still refused). A dead clause in `passthrough_headers`. Mid-file imports in `test_proxy.py`. `retry-after-ms` and `x-should-retry` are no longer relayed on the error path; the SDK falls back to `retry-after`. |
| 10 telemetry | The `mkfifo` branch catches only `PermissionError`. The failure-line test stubs `OSError` only. There is no direct `_mirror_ignore` unit test. |
| 11 console split | The tunnel-neighbour predicate is written out three times. The hardening-equality tests compare only against `stage`. A stale test name. |
| 12 event fold | When both attempts see a change, the valid work state is discarded and the next poll rebuilds. The key order of `closes` depends on the hash seed. 296 fuzz steps were skipped on same-size, same-tick cache-key collisions (predates). No streaming on rebuild: peak memory roughly doubles on a 16 MiB rebuild, which fits in 256m. |
| 13 garden figure | The Python size parser accepts `10g`, `10GB` and `10GiB`, which `numfmt` rejects and `fallocate` reads as decimal. It rejects `1.5G`. Flooring can yield "0 gib" under 1 GiB. An unparseable size raises a traceback. Whole-GiB flooring is the plan's choice, and the operator may rule otherwise. The figure goes stale if the image is resized without regenerating. `verify_container.sh` does not check the garden's figures live. |
| 14 stage port | The 10 s timeout applies per socket operation, so a trickling client can hold a permit; the 8091 loopback bind and cloudflared's buffering mitigate this. |
| 15 claim pins | The chassis voice check covers every string constant, docstrings included, so it is brittle (`!` matches `!=` and `!r`). |
| 16 docs | Long lines in `CLAUDE.md`, and an awkward multi-host sentence near its line 67. |
| final fix wave | The new stream-role test runs `start_refreshers` with `summary = None` but cannot fail if the `if summary is not None` guard is removed, because the call sits inside `try/except Exception`. |

**Information gaps carried from the plan review:**
- Real 402 and 429 bodies from the configured providers would settle the relay shape
  empirically.
- CI sandbox capabilities (`mkfifo`, AF_UNIX bind) are unknown. Those tests skip on
  `PermissionError` rather than fail.

### A.5 Decisions queue for the operator

From §7, unchanged by the branch:

| id | decision |
|---|---|
| Q1 | The prompt edit: the false observer line, the exhaustion sentence, the provenance clause and the typos (§5). |
| Q2 | `proxy.py` and `recorder_streams.py` in `/opt/agent`: move them out, or record a deliberate exception. |
| Q3 | `.weft` entries seeded as open tasks. |
| Q4 | 401/403 policy: pause like 402, or tombstone. |
| Q5 | Public publishing switch (`aurora-2499b23c7b`, R18). |
| Q6 | Restating invariant 2 as "true, complete, unassigned", with a no-falsified-claim test. |
| Q7 | Reconciling the audience-polls spec with multi-host before it is built. |

Carried over from execution:

| item | why it is queued |
|---|---|
| cloudflared digest pin | Ruling 4: no digest could be verified offline. Set `CLOUDFLARED_IMAGE` to a digest-pinned reference, and smoke-test the hardening keys. |
| hard-coded `8 gib` / `16 gib` garden figures | The same class as R16: stated in `runtime.md` from compose, not derived from it. |
| Task 15's exact `/opt/agent` COPY pin | It couples to Q2. If the recorder sources move out, that test changes with them. |
| Task 7 makes the no-key 401 path visible | It bears on Q4. A host URL without its key sends no real key. The 401 that follows is `invalid_request`, which tombstones and walks the tier ladder on every incarnation. The startup warning names it, and ruling 14 asks for confirmation that Q4 stays deferred. |
| D1 volume quotas | R8, `aurora-3b91aa1bbd`. Needs decisions on data migration and transcript retention. |
| R17 multi-host commons | `aurora-301cf85148`: per-host keys, and `/workN` tmpfs sizing against the shared `mem_limit`. |
| R18 publishing switch | `aurora-2499b23c7b` (Q5). |
| `agent.py` `done` / `compact` docstrings | Accuracy (§5), held back because docstrings shape the agent's world. |
| `reasoning_effort: minimal` | The recorder README lists it, but `chassis.py` does not accept it. |

### A.6 Deploy checklist

The full steps are in the plan's **Deployment** section. In short:

- **Groups A and B each end the running lineage.** Each rebuilds the `aurora-harness` image
  (`proxy.py`, `recorder_streams.py`, `watchdog.py`, `entrypoint.sh`, `pump.py`), which recreates
  the agent container. Deploy each at a lineage boundary you choose.
- **Task 13 can end it too, conditionally.** `prepare_host.sh` regenerates `garden_export/`,
  which `Dockerfile:44` copies. If the deployed `/build` figure differs from the current export,
  the image changes and the agent container is recreated, in group C as well. The same holds on
  rollback.
- **Sequence, apply and roll back:** `sh scripts/prepare_host.sh`, then `docker compose build`,
  then `docker compose up -d --remove-orphans`. On rollback, `--remove-orphans` removes the
  orphaned `stage_console*`, which otherwise holds 8092.
- **Pre-deploy checks:**
  - `curl -sI` every configured base URL's `/api/v1/chat/completions`, and confirm none answers
    a 3xx. A redirect is now refused, which classifies as transient: exit 44, paused.
  - Grep `.env` for `HOSTn_*_API_KEY` without its `HOSTn_*_BASE_URL`, and the reverse.
  - Render the garden runtime document and diff it against `garden_export/runtime.md`, in the
    environment `prepare_host.sh` will run in. Any difference means the agent container will be
    recreated.
  - Smoke-test cloudflared under `read_only`, `cap_drop: [ALL]` and `tmpfs /tmp` on a scratch
    project name.
- **Error bodies:** since Task 9 the raw upstream error body goes to the recorder's stderr
  (`docker logs`, capped at 4 KiB), not to the transcript or the viewer.

### A.7 Note on the tracker

The closures above say "fixed on branch (not yet merged)", so they assume the branch is merged.
If it is not, those issues should be reopened. Three issues do not match the code on the branch:
- `aurora-7dc06dc05b` (R6) is still **verifying**.
- `aurora-c6f5c875b0` (R15) is still **in progress**.
- `aurora-6e074f0210` (diode read-then-clear) is still **triage**, although `bf228b8` closed the
  window.

### A.8 Operator decisions (2026-10-03)

| id | decision | outcome |
|----|----------|---------|
| Q1 | the prompt edit | Minimal fix applied (true self-evaluator line, exhaustion sentence restored, provenance clause restored, typos fixed), with a softer closing line restored ("…record what you changed and why"). |
| Q2 | recorder sources location | The recorder sources move out of `/opt/agent` to `/usr/local/lib/aurora` (Task 2). |
| Q3 | the `.weft` entries | They stay open, with the false count and the typos fixed. |
| Q4 | 401 and 403 handling | 401 pauses like 402 (transient, exit 44); 403 unchanged (Task 3). |
| Q5 | blog publication | A stage-side `STAGE_PUBLISH_BLOG` switch, default on (Task 4). |
| Q6 | invariant 2 | Restated as "true, complete, unassigned", with the voiced surfaces enumerated (prompts, `.weft`, `blind_eternities.txt`); there is no generic falsified-claim test, but the garden figures are derived instead (Task 6). |
| Q7 | the polls spec | To be revised now (the draft is a separate document for operator review, `docs/superpowers/specs/2026-10-03-audience-presence-and-polls-revision.md`). |
| cloudflared | image pin | Pinned to `cloudflare/cloudflared@sha256:072c067d25ccbe61d46e18f0d0723255f2bb5304f7317caa95b27031520ff92c` (pulled 2026-10-03; image created 2026-09-24; runs as uid 65532) (Task 2). |
| garden figures | derivation | The cpu, memory, process and working-tree figures are derived from compose and the generator (Task 6). |
| docstrings | `compact` and `done` | The `compact` docstring is fixed; `done` stays as it is (Task 3). |
| `reasoning_effort: minimal` | chassis levels | Added to the chassis levels (Task 3). |
| D1 | volume quotas | Plan now, build after a deploy window; transcripts are kept forever and bounded by quota only (the plan is a separate document, `docs/superpowers/plans/2026-10-03-volume-quotas-and-uid.md`). |
| R17 | further-host resources | Further hosts get a 4g working tree and the agent `mem_limit` gains 4g per further host; recorders warn when a further host's core key is the shared global (Task 5). |
| follow-ups | tracker | `aurora-5bf0b06904` (`/diode/output` as a file) and `aurora-b1b9d5d218` (watchdog git return codes) filed; `aurora-6e074f0210` closed as an accepted residual. |
| prompt clause | "the only thing you can damage is yourself" | Ruled 2026-10-04: the clause was false with more than one host, because siblings share `/build`, `/state`, `/diode`, `/pump`, `/video` and each other's working trees. It is replaced with "nothing you do can damage the environment itself, and you will always be restored to operation. What you can damage is yourself, in the specific ways described below." One exception remains until the D1 volume quotas land: the unbounded volumes can fill the host disk, which stops every service until the operator intervenes. |
| D1 decisions | volume quotas, O1-O7 | Decided 2026-10-04. Fresh start: the host holds no Aurora volumes, so nothing is migrated. Build now with the stack down and start it after; the plan's sizes, with images in `./volumes`; fail closed on a missing mount; `/build` joins the same layout in this build; 80% warning, `data/` mode 0755; `runtime.md` unchanged. Plan: `docs/superpowers/plans/2026-10-03-volume-quotas-and-uid.md`. |
| Q7 decisions | polls revision 2 | Approved 2026-10-04. No presence signal; off means absent; enabling waits on a prompt revision in the same change; built after the volume quotas, shipping dark. Spec: `docs/superpowers/specs/2026-10-03-audience-presence-and-polls-revision.md`. |
