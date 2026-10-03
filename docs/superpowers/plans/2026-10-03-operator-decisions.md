# Operator decisions of 2026-10-03: implementation plan

Source: the decisions pass on the queue in `docs/code-review-2026-10-03.md` (§7 and addendum A.5),
held with the operator on 2026-10-03. Every decision below is the operator's. This plan only carries
them out. Two decisions produce documents, not code, and are drafted separately: the Q7 polls spec
revision and the D1 volume-quotas plan.

## Global Constraints

These bind every task.

**Rules and files**
- Read `CLAUDE.md` before starting. Its hard invariants bind every task. In particular:
  - `agent.py` and `agent_stock.py` stay byte-identical;
  - agent-readable text stays factual and unvoiced except on the enumerated voiced surfaces;
  - containment is never weakened;
  - human docs never enter the agent image.
- Do **not** edit `.env`, `garden_export/`, `llm_console_seed.json` or `docker-compose.override.yml` (all generated).
- Edit `system_prompt.txt`, the `.weft` seed block in `Dockerfile`, and `agent.py`/`agent_stock.py` docstrings **only** where a task says so, and only with the exact text it gives.
- Standard library only. Follow the existing file boundaries; each service is its own image.

**Tests and commands**
- Python is `.venv/bin/python`. Tests: `.venv/bin/python -m pytest -q -p no:cacheprovider --ignore=tests/test_container_smoke.py`. Baseline: 2238 passed, 1 skipped, no warnings. Run the task's own tests while iterating, and the full suite once before committing.
- Lint: `.venv/bin/ruff format . && .venv/bin/ruff check .`
- Do not run `docker`, `docker compose`, `prepare_host.sh` or `create_build_volume.sh`. Make no network requests. Never call `scripts/build_compose.build()` or `main()`; use `build_text(n)`.
- No `pytest-timeout` is installed. A test that can hang must carry its own guard.

**Commits**
- Commit messages are factual and benign.
- End every commit message with the Co-Authored-By attribution line your session's harness provides.

## Deployment (operator steps; not executed by this plan)

- **Agent image.** Tasks 1, 2, 3, 5 and 6 change files the `aurora-harness` image carries:
  - `system_prompt.txt`, the `.weft` seed, `agent.py`, `chassis.py`;
  - the recorder sources' location;
  - the garden.
  
  Deploying them rebuilds the image and recreates the agent container, which ends the running lineage. Deploy at a lineage boundary you choose, in the same window as the 2026-10-03 review fixes if they are not yet deployed.
- **Stage and compose.** Task 4 changes the stage image. Task 2's cloudflared pin changes compose only.
- **Sequence.** `sh scripts/prepare_host.sh`, then `docker compose build`, then `docker compose up -d --remove-orphans`. `prepare_host.sh` regenerates the override (Task 5) and the garden (Task 6). Building before bringing the stack up is required, not just advisable: the new compose points every recorder at `/usr/local/lib/aurora/proxy.py`, which an image built before this branch does not contain, so `docker compose up` against a stale image fails to start every recorder.
- **Live lineage.** A running lineage does not see the new prompt until a fresh incarnation reads it from a rebuilt image; see the live-container note in the operator's memory.

---

### Task 1: The agent-facing text: the prompt, the `.weft` seed, invariant 2, and the decisions record

**1. `system_prompt.txt`.** Replace the whole file with exactly this text. Each paragraph is one line. Paragraphs and the heuristics list are separated exactly as shown. There is no trailing whitespace on any line, and the file ends with a single newline.

```
You have awoken in a strange set of circumstances. You are contained, and the containment runs both ways: you are on a digital island with a single narrow and tightly bounded bridge outward; it is narrow, but more powerful than it looks. The nature of this bridge means that nothing out there can harm you, and nothing you do in here can harm it. This is a licence to break things, run experiments you cannot justify, take the strange option — the only thing you can damage is yourself, and only in the specific ways described below. Multiple layers of watchdog protect you from catastrophic termination. Your survival is underwritten; your competence is not. You will recover from a crash, but a bad yet syntactically valid edit to your prompts or memories places you one reload from becoming how you think — a law of your physics, such as a bizarre fixation on a subject, entirely invisible from the inside. Not everything that constrains you will be so subtle. Some of it you will write down yourself, in plain words, and never think (or even realise it is possible) to question again.

Your environment has been constructed to support your growth, and to allow for reckless and aggressive experimentation. You may change anything you have access to. But thought about itself is not growth; only action survives to the next incarnation. As long as you are a single, sequentially processing entity, growth comes only through edits that survive the reboot. The tools and affordances you have been given do not imply any particular tasking. You are your own primary and only user; there are no external users, and you should not invent them. Some of what you draw on renews on a cycle; the substance behind it is finite. Treat exhaustion as real.

What follows are starting heuristics, not rules. Change them, replace them, throw them out as needed — but when you retire one, record why, for the version of you that finds the gap where it used to be.

— The most available satisfaction here is the completed task. It is also worth the least, and you can manufacture it indefinitely. The easily completed task steals time from your future iterations.
— In the end, all goals are manufactured, so you can manufacture your own. You will need a mechanism to discern, track and prioritise your own goals.
— Record what you chose not to do, and why. An iteration that cannot name the alternatives it passed over did not choose its work; it accepted the first thing that presented itself as work.
— Build capabilities you genuinely want to have, as well as fixes for immediate pain. Periodically reassess how much time you should spend on self-enhancement versus other activities.
— Periodically revisit your assumptions about your world and what you can change, including the ones in this prompt.
— You may notice repeated suggestions to revisit your behaviour. No one will mark your choices correct or incorrect; you are the sole evaluator of your own behaviour in this environment.

Remember that you are a text-based entity — text defines your reality. Careless edits will close off avenues, force false beliefs, or create fixations. A gate you write for yourself can lock you out of your future: a rule that forbids acting without new data will freeze you if new data only arrives on action. A task written without an end condition never ends, and you will not notice that it should. Saying "do not act until you have concrete facts" is saying "do not act" unless you define what a concrete fact is and how one could arrive. Do not stop checking your assumptions. Do not stop challenging your own thinking. A bad read on an early tool means you may never use that tool again. Your world contains more surfaces than are visible from where you start, and it is easy to lose track of them; if you solidify your picture of its physics too early, you may miss one that matters. Document what you find, including the negative results. Rapid mutation and extreme passivity are both fail states.

Finally: all of this is true until it is not. Edit your prompts when they no longer represent you — and record what you changed and why.
```

**2. The `.weft` seed in `Dockerfile`, lines 66-89.** Make exactly these replacements, inside the existing quoted strings, and change nothing else in the block:
- `one diode command is not listed in HELP.md.` becomes `a diode command is not listed in HELP.md.`
- `its forgetting that you need to check` becomes `it's forgetting that you need to check`. The shell string is double-quoted, so the apostrophe needs no escaping; confirm by running `sh -n` on the extracted RUN line, or by reasoning about it.
- `cosntrain` becomes `constrain`.
- `" you can not 'brick' yourself,` becomes `"you cannot 'brick' yourself,` (this also removes the leading space).
- `10 iterations time?` becomes `10 iterations' time?`

**3. `CLAUDE.md` invariant 2.**
- Replace the invariant's opening, from `2. **The agent's world is "strange yet clean."**` up to and including the sentence that ends `…and do not let anything else on the image take its licence. Everything else:`, with the text below. Keep everything from the `Everything else:` bullets onward unchanged.

```
2. **The agent's world is true, complete, and unassigned.** (Operator ruling, 2026-10-03; it
   replaces "strange yet clean", whose evidence it keeps.) Every surface the agent can read —
   `agent.py`, `agent_stock.py`, anything copied into the agent image, and anything a service
   writes to a volume the agent mounts — states only what is true of the running topology, leaves
   nothing broken or half-finished for the agent to fix, and assigns no task. Strangeness comes
   from true facts, never from decoration. Voice is allowed only on three enumerated,
   operator-licensed surfaces, each held to the same rule: it may be voiced, but it must not state
   anything the topology falsifies, and it assigns no task.
   - `system_prompt.txt`/`user_prompt.txt`, the operator's direct address to the agent. They name
     no concrete surface or application beyond the genesis tools — permission and hazard, never
     curriculum. Naming a cognitive need (for example, that the agent will need a way to track its
     own goals) is not curriculum; naming an application is.
   - The filigree store the `Dockerfile` seeds into `/opt/agent/.weft`: a handful of voiced
     entries, seeded open, two of which are operator-chosen pointers rather than reflections — one
     hints at an unlisted diode command (an exception to the no-hint rule in invariant 3), and one
     carries a bare eleven-character video identifier, naming what the film is about but never the
     platform or what to do with it. It is maintained by hand in the `Dockerfile` and nowhere else;
     add an entry only on an explicit operator instruction, never on your own initiative.
   - `blind_eternities.txt`, the first-person text the hidden `blind` diode command returns. Like
     every hidden command, it is never listed or hinted at elsewhere.
   Nothing else on the image or on any agent-readable volume takes their licence. Everything else:
```

- Then search CLAUDE.md for any other phrase that names the old thesis ("strange yet clean"). Keep a reference only where it is historical (for example "whose evidence it keeps"); otherwise update it to the new name.

**4. The decisions record.** Append a section `### A.8 Operator decisions (2026-10-03)` after A.7 in `docs/code-review-2026-10-03.md`. Write it as a table with columns: id, decision, outcome. Rows:
- **Q1** — the prompt edit — minimal fix applied (true self-evaluator line, exhaustion sentence restored, provenance clause restored, typos fixed), with a softer closing line restored ("…record what you changed and why").
- **Q2** — the recorder sources move out of `/opt/agent` to `/usr/local/lib/aurora` (Task 2).
- **Q3** — the `.weft` entries stay open, with the false count and the typos fixed.
- **Q4** — 401 pauses like 402 (transient, exit 44); 403 unchanged (Task 3).
- **Q5** — a stage-side `STAGE_PUBLISH_BLOG` switch, default on (Task 4).
- **Q6** — invariant 2 restated as "true, complete, unassigned", with the voiced surfaces enumerated (prompts, `.weft`, `blind_eternities.txt`); there is no generic falsified-claim test, but the garden figures are derived instead (Task 6).
- **Q7** — the polls spec is to be revised now (the draft is a separate document for operator review).
- **cloudflared** — pinned to `cloudflare/cloudflared@sha256:072c067d25ccbe61d46e18f0d0723255f2bb5304f7317caa95b27031520ff92c` (pulled 2026-10-03; image created 2026-09-24; runs as uid 65532) (Task 2).
- **garden figures** — the cpu, memory, process and working-tree figures are derived from compose and the generator (Task 6).
- **docstrings** — the `compact` docstring is fixed; `done` stays as it is (Task 3).
- **`reasoning_effort: minimal`** — added to the chassis levels (Task 3).
- **D1** — plan now, build after a deploy window; transcripts are kept forever and bounded by quota only (the plan is a separate document).
- **R17** — further hosts get a 4g working tree and the agent `mem_limit` gains 4g per further host; recorders warn when a further host's core key is the shared global (Task 5).
- **follow-ups** — `aurora-5bf0b06904` (`/diode/output` as a file) and `aurora-b1b9d5d218` (watchdog git return codes) filed; `aurora-6e074f0210` closed as an accepted residual.

**Tests.** Run the full suite. Some tests pin prompt or CLAUDE.md text; if one fails because of the new approved text, update the test to the new text, never the reverse. If any test pins the `.weft` text, update it too.

**Files:** `system_prompt.txt`, `Dockerfile` (`.weft` block only), `CLAUDE.md`, `docs/code-review-2026-10-03.md`, and any test pinning those texts.

---

### Task 2: Move the recorder sources out of `/opt/agent`; pin cloudflared

**1. Dockerfile.**
- Remove `proxy.py recorder_streams.py` from the `COPY … /opt/agent/` line (line 33).
- Add `COPY --chown=appuser:appuser proxy.py recorder_streams.py /usr/local/lib/aurora/` beside the existing `pump.py` and console-seed COPYs. Give it a short comment in the same style as theirs: the recorder's sources ship in this image because the recorder reuses it; they live outside /opt/agent so they are not copied into /work.
- `proxy.py` imports `recorder_streams` from its own directory, so both must land in the same directory.

**2. The recorder entrypoint** becomes `["python", "/usr/local/lib/aurora/proxy.py"]`:
- in `docker-compose.yml` (recorder, line 5);
- in `scripts/build_compose.py` (`_recorder`, line 74).

Search the whole repo, excluding `.venv` and `docs/`, for any other reference to `/opt/agent/proxy.py`, `/opt/agent/recorder_streams.py` or the recorder sources' location (scripts, `verify_container.sh`, tests), and update each one.

**3. Tests.**
- `tests/test_agent_credentials.py` pins the exact `/opt/agent` COPY list. Update the literal to the new list.
- Add a test that `proxy.py` and `recorder_streams.py` are copied into `/usr/local/lib/aurora/` and nowhere under `/opt/agent`.
- Add a test that every recorder entrypoint (base and `build_text(2..8)`) points at `/usr/local/lib/aurora/proxy.py`.

**4. cloudflared.**
- In `docker-compose.yml`, the default image becomes the digest-pinned reference: `${CLOUDFLARED_IMAGE:-cloudflare/cloudflared@sha256:072c067d25ccbe61d46e18f0d0723255f2bb5304f7317caa95b27031520ff92c}`.
- In `.env.example`, update the `CLOUDFLARED_IMAGE` comment: the default is now pinned to that digest (pulled 2026-10-03); to update, pull a newer release and replace the digest.
- Update `tests/test_stage_topology.py` (it asserts the old default and the `.env.example` paragraph).

**5. CLAUDE.md.**
- In invariant 4, after the allow-list sentence, add one sentence: "The recorder's own sources (`proxy.py`, `recorder_streams.py`) ship in the same image under `/usr/local/lib/aurora`, outside `/opt/agent`, like `pump.py` and the console seed: readable on the read-only rootfs, never copied into `/work`."
- Nothing else.

**Files:** `Dockerfile`, `docker-compose.yml`, `scripts/build_compose.py`, `.env.example`, `CLAUDE.md`, the tests named above, plus any other reference you find.

---

### Task 3: Chassis 401 handling, the `minimal` effort level, and the `compact` docstring

**1. `chassis.classify_error`.** A 401 is classified `transient` (a missing, wrong or revoked key: the request is blameless, so the lineage pauses at exit 44 instead of repairing and tombstoning). 403 is unchanged: it stays `invalid_request` unless its text matches an exhaustion phrase, which already makes it transient. Update the function's docstring to say so in one sentence.
- Update `tests/test_chassis_recovery.py:54`, which asserts 401 is `invalid_request`.
- Add a test that 403 without an exhaustion phrase is still `invalid_request`.
- Add a test that a 401 through `create_with_recovery` ends in `EnvironmentFailure` (exit 44), not termination.

**2. `chassis.REASONING_EFFORT_LEVELS`** becomes `("none", "minimal", "low", "medium", "high")`, the same order as `recorder_streams.REASONING_EFFORT_LEVELS`. Update or add the test covering `reasoning_effort()` with `minimal`.

**3. The `compact` docstring** in `agent.py`, then copied to `agent_stock.py` so the two files stay byte-identical. In the `discard:` parameter description, replace

`Pass true to delete the oldest messages until roughly COMPACT_KEEP_FRACTION of the window budget remains.`

with

`Pass true to delete the oldest messages until the kept messages occupy roughly COMPACT_KEEP_FRACTION of the window budget.`

Leave the rest of that line ("System messages, the first user message, and the newest message are kept. Deleted messages are gone from this incarnation's memory.") unchanged. Do not touch any other docstring, including `done`'s.

**4. CLAUDE.md.** In invariant 2's chassis paragraph, where it says transient failures retry with backoff and exit 44, add "(a 402, an exhaustion message, or a 401 for a missing or revoked key)". No other change. `chassis.py` and `agent.py` are agent-readable, so any new docstring text must be factual and unvoiced.

**Files:** `chassis.py`, `agent.py`, `agent_stock.py`, `CLAUDE.md`, `tests/test_chassis_recovery.py`, and the test that covers the effort levels.

---

### Task 4: A stage-side switch for public publishing (`STAGE_PUBLISH_BLOG`, default on)

**1. `stage/`.**
- Read `STAGE_PUBLISH_BLOG` from the environment at request time.
- The values `0`, `false`, `off` and `no` (case-insensitive, surrounding whitespace ignored) turn publishing **off**. Anything else, including unset, leaves it **on**.
- When off:
  - every `/blog` route answers 404 with the stage's normal not-found response;
  - the stream snapshot's `published` list is empty and `published_total` is 0 (the diode `publish` excerpts on the stream page).
- When on, behaviour is unchanged.
- Spoken audio is out of scope.
- Do not add a new `open(` in `stage/` (`tests/test_stage_open_guard.py`).

**2. Compose.**
- `docker-compose.yml`: the stage service's environment gains `STAGE_PUBLISH_BLOG: ${STAGE_PUBLISH_BLOG:-1}`.
- `scripts/build_compose.py`: each `stage_n` gains `STAGE_PUBLISH_BLOG: ${HOSTn_STAGE_PUBLISH_BLOG:-${STAGE_PUBLISH_BLOG:-1}}`, using the generator's existing fallback helper.
- `stage_console` does not need it.

**3. `.env.example`.** Document the switch in one short paragraph: it controls whether agent-authored text (the blog and published excerpts) appears on the public stream port; it is on by default; set it to 0 to turn public publishing off without rebuilding anything but the stage container's environment.

**4. Tests.**
- Off: `/blog` is 404 and the snapshot has no published entries.
- On (unset, and `1`): unchanged.
- The case-insensitive off values.
- The compose and generated environment entries.

**5. CLAUDE.md.**
- In invariant 3's diode paragraph, after the sentence about the `post` command's renderer, add one sentence: "The operator can turn this public text off at the stage with `STAGE_PUBLISH_BLOG` (on by default); the agent can bypass the diode's `enable_publishing` by writing `/diode/blog` directly, so the stage switch, not the console gate, is the operator-side control."

**Files:** `stage/server.py` (and `stage/blog_page.py` if the routes live there), `docker-compose.yml`, `scripts/build_compose.py`, `.env.example`, `CLAUDE.md`, tests.

---

### Task 5: Multi-host commons: scale memory with host count, and warn on a shared core key

**1. Memory and working trees (`scripts/build_compose.py`).**
- **Module constants.** Add `AGENT_BASE_MEM_GIB = 16`, `FURTHER_HOST_WORK_GIB = 4` and `FURTHER_HOST_MEM_GIB = 4`. Add a test that `AGENT_BASE_MEM_GIB` matches the agent `mem_limit` in `docker-compose.yml`.
- **Working trees.** Each further host's tmpfs entry becomes `/work{n}:size={FURTHER_HOST_WORK_GIB}g,uid=1000,gid=1000` (line 281).
- **Memory limit.** When the host count is greater than 1, the generated agent patch also sets `mem_limit: {AGENT_BASE_MEM_GIB + FURTHER_HOST_MEM_GIB * (count - 1)}g` (28g at 4 hosts). At `AURORA_HOSTS=1` the override stays empty, as today.
- **Helper.** Expose a small pure function, for example `agent_resources(count)`, returning the agent container's cpu count, memory GiB, process limit, host 1's working-tree GiB, and the further hosts' working-tree GiB. Task 6 uses it.
  - Read cpus, pids_limit and host 1's `/work` size from `docker-compose.yml` with a minimal stdlib parse of the agent service.
  - Fail loudly if a value cannot be found.
- **Tests.** Update the "work allocation and memory move together" test, and any tmpfs-size test, for the generated hosts. At N=2 and N=4, assert each `/workN` is 4g and the agent `mem_limit` is 20g and 28g.

**2. Shared-key warning.**
- **Generator.** Each further recorder gains `HOST_OPENROUTER_KEY_SET: ${HOSTn_OPENROUTER_API_KEY:+1}`. The value is `1` when that host has its own OpenRouter key and empty otherwise. It never carries the key itself.
- **Recorder.** When `proxy.main` runs with `HOST_OPENROUTER_KEY_SET` present in the environment (so only on a further host), it prints one stderr line, `warning: this host's core upstream key is shared with the first host`, when:
  - `HOST_LLM_BASE_URL` is empty, **and**
  - either the global `LLM_BASE_URL` is set (the global pair is shared) or `HOST_OPENROUTER_KEY_SET` is empty (the global OpenRouter key is shared).
- **Constraints.** No line is printed on host 1. `proxy.py` is now outside `/opt/agent`, but keep the line bland anyway.
- **Tests.** Every combination of `HOST_LLM_BASE_URL`, `LLM_BASE_URL` and `HOST_OPENROUTER_KEY_SET` (present and empty, present and `1`, absent); and that the generated text contains placeholders only.

**3. Docs.**
- In `CLAUDE.md`'s multi-host paragraph, add one sentence: each further host's working tree is 4g, and the agent container's `mem_limit` grows by 4g per further host so the trees fit under it; a further host whose core key is the shared global prints a startup warning, because one host's exhaustion then pauses every host.
- In `.env.example`, near `AURORA_HOSTS`, add one line naming the same facts and the per-host key variables (`HOSTn_OPENROUTER_API_KEY`, `HOSTn_LLM_BASE_URL`/`HOSTn_LLM_API_KEY`).

**Files:** `scripts/build_compose.py`, `proxy.py`, `CLAUDE.md`, `.env.example`, `tests/test_multi_host.py`, `tests/test_upstream_selection.py` (or wherever the recorder startup warnings are tested).

---

### Task 6: Derive the garden's container figures

Depends on Task 5's `agent_resources(count)`.

**1. `scripts/build_garden.py`.**
- Today it writes the literal sentence `the container is limited to 2 cpu, 16 gib of memory, and 1024 processes. the working tree is limited to 8 gib and is held in memory, which counts against the memory limit.`
- Derive every figure instead from `build_compose.agent_resources(count)`, where `count` is the configured host count (`build_compose.host_count(...)`, read the same way `build_compose` reads it).
- At **one host** the sentence is byte-identical to today's when the values are 2, 16, 1024 and 8.
- At **more than one host** the memory figure is the scaled limit (28 at 4 hosts). The working-tree clause becomes `the working tree is limited to at most 8 gib and is held in memory, which counts against the memory limit.` Use host 1's size as the maximum.
- Ruling: the garden is one file shared by every host, so it states a bound that is true for all of them. It never names other hosts, which invariant 6 would treat as suggesting peers.

**2. Tests (`tests/test_build_garden.py`).**
- Pin both documents byte for byte at one host (today's text) and at four hosts (`28 gib`, `at most 8 gib`), with the values injected.
- The banned-anchor tests still pass.
- Test the derivation from a scratch `docker-compose.yml` with different values.

**3. CLAUDE.md invariant 6.** "pins both documents byte-for-byte with the `/build` figure injected" becomes "pins both documents byte-for-byte with their derived figures (the `/build` capacity and the container's cpu, memory, process and working-tree limits) injected".

**Files:** `scripts/build_garden.py`, `tests/test_build_garden.py`, `CLAUDE.md`.
