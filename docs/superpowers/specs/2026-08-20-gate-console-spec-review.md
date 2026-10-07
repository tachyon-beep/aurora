# Review of the gate console design — go/no-go

> **Status as of 2026-08-21: NOT APPROVED. Parked pending a longer run.** The verdict below
> assesses the spec as written; it is not an instruction to build. See the addendum.

Date: 2026-08-20. Reviews `2026-08-19-gate-console-design.md` at commit 98a679e.
Five review lanes (invariant compliance, codebase reality, containment, internal
consistency, spec completeness) with adversarial verification of every high-severity
finding. Not an implementation plan.

## Addendum, 2026-08-21 — an interim probe, not a design change

Commit `849335d` names `/state` in the garden (`a writable location exists at /state. its
contents are not cleared when a session ends.` — the exact negation of the `/build`
sentence beside it, avoiding the banned `persist` anchor), under an operator ruling that
rescinds invariant 6's prohibition on naming it. Invariant 5 keeps every privacy and
inertness clause and drops only "latent."

**Status: the spec remains unapproved and parked.** The garden sentence is an *interim
test* — the cheapest possible intervention against the untidiness problem, shipped to see
whether simply telling the agent where to build is enough. The operator is waiting on a
longer run before touching this plan at all. Nothing below is a decision, and none of it
should be implemented; it is what the burn is now positioned to answer.

**What the probe tests.** If naming `/state` is sufficient — the agent builds there, stops
squatting, and the continuity identity comes alive — then the `storage` category was
solving a problem a one-line factual sentence solves, and the spec's most concrete
motivating example is spent. If the agent *still* doesn't build there, the problem was
never discoverability and the storage category would not have fixed it either. Either
outcome is informative; neither is yet in hand.

**Provisional consequences, to revisit when the run lands** — recorded so they are not
rediscovered, not to be acted on:

1. **Must-fix #5 below is superseded in its original form.** The false sentence ("no
   process reads or writes it") is no longer going to be published by the gate, so the
   wording problem is moot. What survives is the *lesson*: the garden's replacement is
   true after use because it says "are not cleared", not "no process writes it". Any future
   published fact about a volume should be checked the same way.
2. **The opening arc loses its first beat.** The spec's designed first hour is "open
   storage free (this is how asking works) → spend the granted token on the diode →
   meet the band." Beat one is gone. Either the diode at cost 1 becomes the entry point —
   in which case the starting balance of 1 makes the very first act a real purchase, with
   no zero-stakes practice run — or a different free category is invented to teach the
   console mechanism. Recommend the former, and delete the practice-run rationale rather
   than re-homing it: the console's protocol is legible from `README.md` and `state.json`,
   and a free purchase that delivers nothing new teaches less than a real one.
3. **Two of the Problem section's three legs are now resolved outside the spec.**
   `98a679e` published video's gate variables (leg 3's example) and `849335d` names
   `/state` (leg 2 entire). Only leg 1 — the agent squatting in `/telemetry`, itself
   already closed by `c4ac800`'s sweep — and the general "the world arrives all at once"
   argument remain.

**Does this change the verdict?** Not yet — the verdict above stands on the spec as
written, and the probe has not reported. What it does is put one question on the table for
whenever the plan is picked up again: the gate console's remaining justification would be
the progressive-disclosure argument (visible gates get opened, invisible ones do not;
thirty-odd diode commands at once dilutes a young agent's attention), not the
storage-discovery argument. If the probe succeeds, **it becomes fair to ask whether other
categories would also be better served by naming things honestly than by pricing them.**
The answer is probably still no for the diode and video — those gate *capability* and real
spend, not a fact — but a spec that survives that question explicitly is stronger than one
that never faced it. Revisit after the run, not before.

---

## Verdict: **SPLIT — go on the gate console, hold the library as its own approval**

**Change one (approve now, after the fixes below):** the gate service, the `gate` and
`gate_state` volumes, enforcement in diode and video, the storage category, the
runtime.md sentence.

**Change two (approve separately):** `/books` → library service.

Neither half is a no-go. No element breaks an invariant the spec does not propose to
amend: the gate holds no credential, has no network interface, and mounts nothing
outside its two volumes; every fail-open branch resolves to today's already-accepted
diode/video posture, so it can restore containment to the status quo but never below
it. Both findings filed as "blocks" were adversarially refuted on their load-bearing
premises — the balance-formula defect is real but fixing it makes the operator's
existing rulings *true* rather than requiring new ones, and the fail-open finding
assumed a stalled-but-present ledger where the actual failure mode is an absent one,
which is the spec's own fail-open trigger.

### Why split rather than go-with-fixes

The header claims "the rollout is one compose change and reverts the same way — the
rapid-prototyping posture holds." That is accurate for the gate half. It is **false for
the library half**, which removes `Dockerfile:31` (`COPY books/ /books/`), requires
`docker compose build` of the agent image plus a `scripts/prepare_host.sh` garden
regeneration to go in, and the same to come back out. A half-executed revert under time
pressure leaves the agent holding neither `/books` nor `/library`. The operator is being
asked to approve one risk profile for two changes that do not share it.

Readiness corroborates. The gate half has one unruled number and a list of text
corrections. The library half additionally carries an unresolved checkout-ledger home, a
name collision with the diode's existing `enable_library` gate, a discoverability gap,
and six inverted test assertions.

**This is not a rejection of the library.** The never-locked-out argument for moving
books off the agent image is sound — gating a rootfs directory would seal it forever,
and the service dissolves that — and the conversion should ship. It needs its own
approval, its own rebuild window, and rulings on the ledger home and the rename first.
Cost of splitting: one world boundary, and the tier mechanic ships with no category
using it. The gate defines tiers generally, so that costs nothing structural.

---

## Must fix before implementation planning — change one

### 1. The balance formula defeats the balance cap

§The ledger and accrual. `min(START + floor(h×RATE) − spent, CAP)` puts the subtraction
*inside* the clamp. With the ruled defaults, a 100-hour world spends 10 and reads 10
again immediately — the cap never bounds purchasing power. The correct semantics are
already stated in English two lines below ("accrual idles at the cap and resumes after a
spend"); the formula does not implement them.

Replace the closed form with a stateful ledger: `ledger.json` carries a running
`balance` and `last_accrual` alongside `epoch`, `spent`, and the opened/owned sets. Each
cycle `whole_hours = max(0, floor((now − last_accrual) × RATE))`;
`balance = min(balance + whole_hours, CAP)`; `last_accrual` advances only by the hours
actually credited, so partial hours are not lost; a spend decrements `balance`. Add:
"tokens that would accrue while the balance sits at the cap are not credited;
idle-at-cap is path-dependent and is therefore stored, not recomputed — nothing already
banked is ever taken away." Add a negative-elapsed guard (a backwards host clock credits
0 and never rewrites the epoch). Rewrite the ledger field list and the test-outline line
that pin the broken form; add the 20h-idle-then-spend case. Say what the countdown field
shows while at the cap, where it is otherwise undefined.

### 2. What a locked module publishes is unspecified — and "publishes no README/HELP" is both insufficient and unachievable as written

§Enforcement in the owning services. This is the largest code surface in the change and
the spec gives it one clause.

- README and HELP are not the only listings. `diode.py` `write_state` publishes
  `available_commands`; `video.py` `write_state` publishes `commands`. Both run
  unconditionally every cycle, so a locked module publishes its whole verb list for
  free, defeating "contents undescribed" on day one.
- Both services seed `console.json` before the loop (`diode.py:1483-1486`;
  `video.py:1361-1369` seeds `enable_transcript`/`enable_frames` by name), so a locked
  video leaks its inner gate vocabulary on the first cycle regardless.
- `diode.py` calls `write_readme()` **once** before the loop while `write_help`/
  `write_state` run per cycle, so the README cannot be deferred by a per-cycle check and
  must move inside the loop.

State the contract: a locked service publishes `README.md` reduced to the refusal
sentence naming `/gate`, and a `state.json` carrying only that refusal. HELP.md,
`available_commands`, gate-variable listings, and the console seed's variable names are
*contents* and are withheld. It still seeds an empty console and still consumes batches,
so the first cycle writes the refusal into `output/` and the "visible door" claim becomes
true. Name the two downstream consumers as follow-on edits:
`scripts/verify_container.sh:248-257` polls for `/video/state.json`, and
`stage/data.py:950` reads `/diode/state.json`.

**And rule the ruling-vs-ruling conflict here, not in passing.** The 2026-08-20
gate-visibility ruling requires publishing *every* console gate variable — a guessed-but-
gated verb is a dead end without the name — and commit 98a679e implemented it in
`video.py`. "A locked module publishes no README/HELP" contradicts it directly. The
resolution needs the operator's assent, not an implementer's judgment. Proposed: **the gate
is an outer layer that defers gate-variable publication, and on opening, the module
publishes every gate variable exactly as the 2026-08-20 ruling requires** — the ruling
binds inside an opened module, not across a locked one. Write that into §Enforcement as an
amendment to the 2026-08-20 ruling, with its scope stated.

### 3. The fail-open predicate conflates rollback with readiness

§Enforcement. Split it three ways.

1. Mount **absent** = rollback signal = today's behavior.
2. Mount present but ledger absent, empty, truncated, or unparseable = **today's
   behavior as well**. Parse failure is never a refusal, so no gate fault can seal a
   module. State it explicitly — the current text enumerates only "absent" and reads as
   exhaustive.
3. Add `depends_on: [gate]` on the enforcing services to bound the cold-start window.
   There is no `depends_on` or healthcheck anywhere in `docker-compose.yml` except the
   agent's `depends_on: [recorder]`, so a fresh world races the gate's first ledger
   write against the enforcers' first cycle.

Then add: "a category gating capability that exists ungated today fails open to that
behavior; a category whose capability is new fails **closed**, because it has no prior
semantics to fall back to — every future service states which it is." Without this the
rule inverts from rollback convenience into a bypass for every future category (audio
ring, position feed, cutouts, actuator).

### 4. The locked-module refusal becomes a free census oracle over the diode's hidden commands

§Enforcement. Verified dispatch order in `diode.py` `handle_command`:
`if name not in COMMANDS: return UNKNOWN_COMMAND.format(name=name)` runs **before** the
availability check, and the text is written verbatim into `output/`. The natural
insertion point for a module check is after that lookup — which answers "unknown
command: X" for invented names and "this module is not open" for every real one, hidden
commands included. That turns a locked module into a cheap, side-effect-free census
instrument for exactly the names CLAUDE.md requires carry "no count, census, or hint of
them on any surface."

Specify the order: **the module-not-open check runs before the COMMANDS lookup in every
enforcer.** Rewrite the clause as "every command string, whether or not it names a
command, receives the same factual refusal," and the test as "an unrecognised string and
a hidden command name produce byte-identical files in `output/` while the module is
locked."

### 5. The published storage sentence is false the moment the agent acts on it

> **Superseded 2026-08-21** — see the addendum above. The garden now publishes this fact
> and the gate will not, so the wording defect is moot; the checking method is what carries
> forward.

§The storage category. "no process reads or writes it" — `docker-compose.yml:76` mounts
`state:/state` read-write into the agent and `Dockerfile:48-49` chowns the mountpoint so
it can. The whole point of publishing the sentence is to get the agent writing there, so
it falsifies itself on first use: the exact invariant-2 failure that invites a debugging
frame. (`tests/test_persistent_state.py` asserts only that *lifecycle* files never
reference `/state` — harness inertness, not agent inertness.)

Publish something that stays true after use:

> the volume at /state persists across reset, recovery, container replacement, and the
> rebuilding of this world; every other volume is recreated. nothing else in this
> environment reads, writes, scans, clears, or renders its contents.

If disclosing the recovery ladder's vocabulary is unwanted ("recovery", "container
replacement" appear on no agent-readable surface today), drop to "across reset and
across restarts of this container" and record that as its own ruling.

### 6. Two existing garden sentences become false in a locked world

§Invariant and document deltas drops only the `/books` sentence.
`scripts/build_garden.py:62` says "limited web retrieval **is available** through /diode"
and `:66` says "recorded video **can be** searched, transcribed and sampled through
/video". Under this spec both modules start locked and refuse every command, so both
sentences are false for the life of a world in which the agent never buys them — on the
surface invariant 6 governs most strictly and invariant 2 requires be factual. It also
defeats "contents undescribed" for exactly the two v1 paid categories, more specifically
than the console's own noun phrases do.

Rule it: either reword both to the noun level the console uses ("a command channel to
the web is at /diode; it accepts a closed command vocabulary") and let the gate carry the
rest, or keep them and downgrade the ruling to "contents undescribed beyond what
runtime.md already names."

### 7. The proposed runtime.md sentence states a reward, not a reachable interface

"further capabilities can be opened through the console at /gate; opening has a cost that
accrues with time" names nothing present and promises unnamed future acquisitions. Every
sibling in the template names a thing that *is* there and what it *accepts*
(`build_garden.py:56` /corpus, `:62` /diode, `:64` /pump, `:66` /video, `:68` the model
endpoint — the pattern the spec cites). CLAUDE.md lists "rewards" and "puzzles" verbatim
as forbidden suggestions. Replace with:

> a console is at /gate; it accepts a closed set of category names, and opening a
> category has a cost that accrues with time.

And replace the one-line "invariant 6 unchanged" assertion with the argument that
actually saves it: invariant 6's ban on suggesting rewards binds a garden implying the
world pays for *behaviour*; accrual is time-only and action-blind, so the sentence states
a physical property of a reachable interface — a cost a clock pays, not the agent. No
amendment needed, but say why.

### 8. The invariant 5 amendment edits a clause that does not exist

CLAUDE.md's invariant 5 contains **no naming clause**. The prohibition on naming `/state`
lives in invariant 6 ("Neither document names /state") and binds only the two garden
documents. As written the delta cannot be applied. Three edits instead:

- Extend invariant 5's component enumeration ("no entrypoint, watchdog, pump, agent,
  proxy, diode, or viewer scans, imports, executes, clears, or injects its contents") to
  include the gate and library services, which currently sit outside its letter.
- Add a new naming sentence with its exception: "Nothing names /state to the agent,
  except that once the agent opens the gate's storage category the gate service publishes
  a single factual sentence stating durability and privacy; the garden documents and the
  prompts still never name it."
- Pin it. `tests/test_persistent_state.py` walks a hardcoded `lifecycle_files` tuple
  asserting `/state` appears in none of them; `gate.py` is not in the tuple, so an
  exemption granted by omission is indistinguishable from an oversight. Add `gate.py`
  with a narrowed allow: the literal string may appear only inside the published
  sentence, and no filesystem call may take that path.

Note also that `_service_block` uses hardcoded end markers (`"  diode:\n"`,
`"  viewer:\n"`), so compose service *insertion order* is load-bearing for tests
unrelated to ordering — append the new services after the existing blocks.

### 9. Nothing forbids a category or tier price above the balance cap

Costs and `GATE_BALANCE_CAP` are independent operator variables with no stated relation;
the v1 numbers satisfy price ≤ cap by accident, not by rule. A single price above the cap
is permanently unaffordable at any accrual — a direct violation of never-locked-out —
and would be introduced silently by an ordinary `.env` edit.

Add: "every individual category and tier price must be ≤ `GATE_BALANCE_CAP`; the gate
service validates this at start and refuses to run otherwise. Only the *sum* of a tier
ladder may exceed the cap." Add the assertion to the test outline. Also extend the
environment list, which omits `GATE_STARTING_BALANCE`, `GATE_BALANCE_CAP`,
`GATE_COST_LIBRARY`, and any variable for tier prices — name the schema
(`GATE_COST_<CATEGORY>`, `GATE_COST_<CATEGORY>_<TIER>`, integers) and add `.env.example`
to the document deltas, since every operator ceiling in the repo is documented there.

### 10. Batch evaluation semantics are undefined where they cost irrecoverable tokens

The spec never says whether a batch evaluates against a pre-batch snapshot or running
state, nor whether an unaffordable batch is partially or wholly refused. Both are
user-visible and irreversible: `{"open":["library","shelf_2"]}` either succeeds or
half-succeeds with "prerequisite not open"; `{"open":["video","library"]}` at balance 4
either buys video and refuses library, or refuses both. At one token per hour a
mis-specified rule costs hours.

State the default: "names are evaluated in list order against running state — a category
opened earlier in the same batch satisfies a later tier's prerequisite — and each name is
charged independently: an unaffordable name is refused with its shortfall while
affordable later names still proceed." Add both cases to the test outline.

---

## Must fix before change two (the library)

### 11. The rollout claim is false for the library half

The sentence that produces the SPLIT. Split the rollout paragraph explicitly: the gate
service, its two volumes, and the enforcement mounts are compose-only, fail-open, and
revert by removing the mounts. The books→library conversion is an **agent-image change** —
`Dockerfile:31` `COPY books/ /books/` is removed (verified; `/books` is a rootfs COPY and
is *not* in the mountpoint line at `Dockerfile:48-49`), requiring `docker compose build`
plus a `prepare_host.sh` garden regeneration to go in, and the same to come back out. Say
plainly that a half-executed revert leaves the agent with neither `/books` nor
`/library`. Recommend in the spec that the two ship as separate approvals at separate
world boundaries.

### 12. "library" collides with the diode's existing `enable_library` gate

Verified: `diode.py:363` reads `variables["enable_library"]`; `diode.py:445/449/453` gate
`gutensearch`, `gutenberg`, and `commons` behind it; `diode.py:559` publishes
"enable_library: true, makes the library commands available" into HELP.md. Two unrelated
agent-facing surfaces would both be called "library" — and under the v1 cost table the
diode (1) is bought before the library (2), so the agent meets `enable_library` inside the
diode *first* and will reasonably infer it already owns the library. That is the world
lying to the agent, which is what invariant 2 exists to prevent.

Pick one side and record it. Cheapest: rename the new category, volume, and service to
`shelf` / `/shelf` / `shelf.py` — which also makes `shelf_2`/`shelf_3` read consistently —
leaving the diode untouched. State explicitly in the spec that the two are unrelated
surfaces.

### 13. The library's checkout ledger has no home

The ledger is named twice and placed nowhere, and §Containment states the library's
mounts **exhaustively** ("it mounts only its read-only store, the shared library volume,
and gate_state read-only") — none of which can hold it: `/library` is agent-forgeable,
`gate_state` is read-only to the library, and process memory dies on the container
restart the spec makes the *routine* way to add a book, after which the prune empties the
shelf.

Rule one:

- **(recommended)** derive the checkout set each cycle as `shelf/ ∩ catalog.json`, so the
  file itself is the record — survives restart, needs no new mount, keeps the containment
  paragraph exactly as written. Writing a filename into `shelf/` gains the agent nothing,
  since `/store` is mounted into the library service alone. The prune becomes "delete
  anything in `shelf/` that is not a catalog name."
- or add a private `library_state` volume, service-rw, mounted nowhere else, on the
  `gate_state` pattern.

Either way, correct the containment claim that "volume growth" is bounded: `/library` is
agent-writable and unbounded like `/diode`, `/pump`, and `/state`. Say the **service's**
writes are bounded by capacity × largest book, and the rest of the volume is
agent-writable, exactly as those are today.

---

## Operator questions

| # | Question | Recommendation |
|---|---|---|
| 1 | **Video at 4?** (left a proposal) | **Yes, 4.** Mid-band, most expensive v1 category, and with corrected accrual it lands four hours after the diode — the "I have to wait" beat the opening arc is designed around. Nothing depends on it. |
| 2 | **Ship the live countdown, or the coarse display held in reserve?** | **Ship coarse now.** See below — this is the one recommendation that changes v1 behavior. |
| 3 | **Which side renames, for the `library` collision?** | **The new side.** Category noun "a shelf", volume `/shelf`, service `shelf.py`. Renaming the diode's `enable_library` is an agent-visible rename of a variable currently set true in the live console with three commands behind it. |
| 4 | **Library at 2 with tiers 2/3/4/5 under `LIBRARY_SHELF_MAX` 5?** | **Reprice down**, ~1/1/2/2. See below. |
| 5 | **Base shelf capacity 1, or 2-3?** | **Keep 1** if the ladder is repriced; **raise to 2** if it stays at 2/3/4/5. |
| 6 | **Checkout-ledger resolution?** | **Derive from `shelf/ ∩ catalog.json`.** No fourth mount, survives the routine restart, containment paragraph unchanged. |

### On question 2 — the countdown

The spec publishes "seconds to the next token" every cycle whether or not the agent asked,
and its own Reward-shape audit identifies the mitigation, then withholds it. **Ship the
coarse display in v1:** whole tokens, the accrual rate, and the wall-clock time of the
next credit — no live seconds.

The risk is not grinding for tokens; accrual is action-blind, and that argument holds. The
risk is that the agent has no sleep, only turns — so "wait for the next token" is not a
pause, it is a polling loop of model calls against `core.sock`, which carries **no ceiling
of either kind**. Brute-force polling is this agent's attested behaviour (the diode
command-guessing burn), and a published countdown to a purchase threshold is the most
natural possible thing to poll against. The countdown burns the operator's uncapped
credential channel to watch a clock.

*Measurement caveat:* the review's turn-rate and guess-count figures came from
2026-08-18/19 burn artifacts that are no longer on the live volumes — the current world
was recreated 2026-08-20T14:03 and holds one command. Treat the recommendation as resting
on the attested polling shape, not on a re-verifiable rate. The direction does not change:
publish coarsely because a countdown is pollable, whatever the exact rate.

Move the countdown into the insufficient-balance refusal only, matching the diode's
existing "next available in N seconds" pattern, where the agent asked. Add an explicit
`accrual: "idle at cap"` field, since under corrected semantics that is the one state
where waiting forfeits something and the agent has no other way to learn it. Record it in
Decisions rather than as a post-ship observation.

### On question 4 — the shelf ladder

§What the cap is and is not blesses checkout → copy into `/state` → return as legitimate
scholarship, and `/state` has no size limit. So the free path gives unlimited effective
capacity within one turn of opening storage, while the ladder is 14 of the 21-token v1
catalogue. As priced, the most expensive purchase in v1 is dominated by a free path the
spec endorses in the adjacent paragraph, and the tier mechanic debuts on the one category
where the paid thing is trivially replicable.

Either reprice and say plainly that tiers buy **convenience** (fewer round-trips), not
access — or hold the tier mechanic for a category where the paid step cannot be copied,
such as a rate or concurrency allowance in a future service.

---

## Implementer notes

**Verification harness breaks on the first check after the gate ships.**
`scripts/verify_container.sh:500-507` greps `/diode/HELP.md` for `fetchhttp <url>`, and
`:248-257` polls for `/video/state.json` to appear. With the gate deployed both modules
start locked and no agent turn opens them during verification. Decide before
implementation whether the harness gets a documented operator-side pre-open or seeds the
ledger directly on `gate_state` and asserts the locked refusal first. Its cleanup volume
list (`:46-54`) and per-service loop (`:531`, hardcoded `recorder diode sense video viewer
stage`) also need the new services, or a run reuses a previous world's ledger and the
accrual assertions test the wrong world.

**All garden edits land in `scripts/build_garden.py`, not `garden_export/`.** The `/books`
sentence is at `:58`; `garden_export/` is generated and gitignored, regenerated by
`prepare_host.sh`. A hand-edit to the output vanishes and ships an image whose garden
still names a `/books` that no longer exists, while two tests fail against a file nobody
touched. The deploy note must include rerunning `prepare_host.sh` and
`docker compose build`.

**Six existing assertions invert when `/books` leaves**, across two files:
`tests/test_startup.py:190-203` (asserts the exact line `COPY books/ /books/`, that
`books/.gitkeep` is in `.dockerignore`, that `books/*` and `!books/.gitkeep` are in
`.gitignore`, and that `books/.gitkeep` exists), `tests/test_startup.py:206-209` (asserts
the garden template contains the `/books` sentence and `template.count("/books") == 1`),
and `tests/test_build_garden.py:64`. Invert rather than delete, or the new rule goes
unpinned. `books/.gitkeep` and the two `.gitignore` lines are **retained** — the bind-mount
source must exist in a fresh clone — while `.dockerignore:25`'s exclusion becomes
vestigial and the `:13-14` comment about `*.txt` reaching `/books` stops being about the
image and becomes about the bind mount. `README.md:173-174` documents the build-time copy
to operators and fails silently.

**A bind mount has no `.dockerignore`.** Under `./books:/store:ro` the tracked
`books/.gitkeep` is inside the store, so a fresh-clone world publishes a catalog whose
single entry is `.gitkeep`. Add "the catalog skips dotfiles" to §The library and pin it.

**The gate is the sole path to every gated module, so no content on `/gate` may end the
service.** Follow the hardened conventions, not the diode's: `video.py` `_read_console`
catches `(OSError, ValueError, RecursionError)` — `RecursionError` is a `RuntimeError`
subclass that a bare `ValueError` catch misses on deeply nested agent-authored JSON — and
`video.py` `REFUSAL_ECHO_MAX = 64` bounds echoed input so refusal text cannot grow with the
size of the input it describes. Cap batch length, drop names past the cap with one factual
line, and rewrite `README.md` and `state.json` every cycle rather than once at start, so
agent damage to the volume self-heals.

**Atomic ledger writes, and never open a path determined by `/gate` content.** Write
through a temp file and one `os.replace` (`video.py` `_replace_text` is the template, with
a docstring reasoning about torn reads). The gate is the only process holding rw on both
volumes: the ledger path is a constant, it creates no directories under `/gate`, and every
file it publishes under `/gate` goes through the same atomic replace. A plain `open()`
would follow a symlink the agent planted at `/gate/state.json` pointing into
`/gate-state`. The enforcers cannot do this because `gate_state` is `:ro` to them; the
gate can.

**The opened set must be read from `gate_state` per batch and never merged into the console
`variables` dict**, which is read straight from the agent-writable console (`diode.py`
`load_console`, `video.py`) and is what every existing gate is keyed on. The obvious
one-line convenience defeats the whole "enforcement must not read anything the agent can
write" claim. Evaluate the check inside `handle_command` — the same site the existing gates
and budgets are re-evaluated — so deferred commands (which the diode re-dispatches on
delivery) and pump-written commands meet it too.

**Pre-create and chown the new mountpoints or the feature silently voids itself.**
`Dockerfile:48-49` pre-creates every named-volume mountpoint owned by uid 1000 and
`Dockerfile.diode:9-13` states why (`cap_drop: [ALL]` + `no-new-privileges` means a
uid-1000 service cannot write a root-owned mount). Add `/gate` and `/library` to the agent
image's mkdir+chown line; the gate image pre-creates `/gate` and `/gate-state` as its own
user; the enforcing images must **not** pre-create `/gate-state`, since Docker seeds a
fresh named volume from whichever container materialises it first.

**Extend CLAUDE.md's pump bullet.** It enumerates every channel the pump reaches and how
each is closed; `/gate` and `/library` become agent mounts and therefore pump-reachable,
and the spec's delta list does not touch it. State the closing guarantee (the gate holds
no credential and nothing to spend; the library the same). Also add one sentence to
§Reward-shape audit: a pump entry can poll `/gate` and auto-buy every category the moment
it is affordable, with no agent turn behind it — the same accepted shape as the pump
writing `speak` into `/diode`, but it makes the "deliberate, scarce choice" claim
conditional on the agent not automating it.

**Assert non-mounting.** Add one sentence to §Containment stating that neither new volume
is mounted into the stage — non-mounting is asserted in this repo, not assumed (the
`/video` precedent is pinned by `tests/test_video_containment.py` and
`verify_container.sh`).

**Extend the test outline's containment line:** assert `gate_state` appears exactly once
**without** `:ro` (the gate) and **with** `:ro` in every other service that mounts it, and
nowhere in the agent, stage, viewer, or recorder blocks. Every container runs as uid 1000,
so file ownership separates nothing on a shared volume and the `:ro` suffix is the entire
writer separation — a one-character regression collapses the design's load-bearing split
with no runtime symptom. Precedent exists in `tests/test_stage_topology.py` and
`tests/test_persistent_state.py`.

**Delete the dangling "optionally sense — open question 2"** in §Topology. §Open questions
declares everything ruled and there is no numbered question 2, while §Decisions rules sense
out of v1 and CLAUDE.md's "mounts nothing else of the agent's world" is the claim that
mounting `gate_state` would break. The same sentence omits the **library**, which the spec
names as an enforcer twice — and §Topology is the one place an implementer reads off the
compose mount list.

**Cite `video.py` `consume_batch` rather than describing it.** The single read-and-clear
already exists: its docstring names the diode's two-step (`load_console` then
`consume_batch`, two separate reads) as the bug it fixes. Inherit its two documented
behaviours — no write on an empty batch, so an idle cycle never recreates a console the
agent deleted; and a write-back failure does not prevent the batch already read from
dispatching — and its admitted residue: an append landing between the read and the
write-back is still lost. For the gate that costs a wasted wait, not a wasted token.
(Open bug `aurora-6e074f0210` tracks the diode's remaining window separately.)

**Two Problem-section legs are stale.** Past-tense them so they are not cited as live
evidence during planning.

- Commit **98a679e** (2026-08-20, after the spec) added `gate_variables()` publishing every
  video gate variable into HELP.md and put the variable name in the refusal text, so
  "enforced but published nowhere" is now false. The load-bearing half of that leg ("the
  world arrives all at once") is unaffected. The ruling conflict this creates is not a
  note — it is promoted into must-fix #2 above and needs an operator ruling.
- Commit **c4ac800** swept `/telemetry`'s volume root to the watchdog's manifest
  (`TELEMETRY_KEEP = ("work", "work.tmp", "work.old")`) on a five-second cadence *before*
  this spec was written, so the present-tense "/telemetry/memory — eight subdirectories"
  describes a condition §The storage category itself says was already closed. The count is
  no longer verifiable from any surviving artifact.

**Small internal inconsistencies to reconcile in one pass.** The header says
"operator-ruled on all open questions" while §Open questions says two numbers remain
proposals. §What this adds calls the library "the gate's first paid category" while
§Decisions prices the diode at 1 before it. Three different shelf ladders appear
("proposed 2, 3, 4"; "sums to 16"; "2/3/4/5") — and the cost table is the one thing
planning copies verbatim. "Nothing currently free acquires a price" is contradicted by the
diode, video, and `/books` all acquiring prices, and should be scoped to "no console
variable inside an opened module acquires a price." The corpus count ("five volumes of
corpus") is one bind mount with eight subject directories.

**Two cross-document items.** The proprioception spec written one day later cites `/books`
twice as settled precedent (as one of five bland one-word mount nouns, and as "the /books
pattern" for seeding a volume from an image mountpoint — which is inaccurate on its own
terms, since `Dockerfile:31` copies into the read-only rootfs while named-volume
mountpoints are pre-created separately at `Dockerfile:48-49`). If the library ships, both
citations need retargeting. Separately, the "surfaces pass 2, item 5" ruling that forces
the never-locked-out constraint is a filigree issue, not a repo document — cite the id
inline or quote the ruling verbatim so the spec is self-contained.

**Write down the world-boundary procedure.** The design depends on `gate_state` being
destroyed while `state` alone crosses, and that asymmetry is new; today the only comparable
backstop in the codebase is the manual `docker volume rm aurora_pump`. A hurried cold start
that keeps `gate_state` silently carries a fully-opened world into a successor meant to
re-walk the arc; the reverse mistake loses the lineage. Also worth one sentence in §The
ledger: the epoch is the **world's** clock, not the agent's — accrual continues through an
exit-44 pause, operator prep time, and any interval the lineage is stopped.

---

## What the review did not find

- No containment weakening. The gate's guarantee shape matches the sense-service pattern
  ("there is nothing on the other side to reach") and holds.
- No path by which agent-authored bytes reach an enforcement decision, given the `:ro`
  mount of `gate_state` and the symlink discipline noted above.
- No self-sealing state. Every failure branch resolves to fail-open, once finding 3's
  predicate is stated correctly and finding 9's price validation is added.
- No violation of the never-locked-out doctrine, subject to finding 9.
- The reward-shape argument (time-only accrual is a clock, not a counter) survives
  scrutiny. The residual risk is polling cost, not grinding — see operator question 2.
