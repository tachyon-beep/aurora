# Review fixes — implementation plan (2026-10-03)

Source: `docs/code-review-2026-10-03.md` (in the main checkout, untracked) and the filigree issues
labelled `source:review-20261003`. There is no separate spec: the binding authority is
`CLAUDE.md`'s invariants, and each issue's text where CLAUDE.md is silent.

Review: five reviewers (reality, architecture, quality, systems, general) and a synthesizer
returned CHANGES_REQUESTED on 2026-10-03; their edits are applied below. The report is
`docs/superpowers/plans/2026-10-03-review-fixes.review.json`.

## Global Constraints

These bind every task.

**Rules and files**
- Read `CLAUDE.md` before starting. Its hard invariants bind every task. In particular:
  - `agent.py` and `agent_stock.py` stay byte-identical.
  - Agent-readable text stays bland and factual.
  - Containment is never weakened.
  - Human docs never enter the agent image.
- Do **not** edit any of the following. Each is an open operator decision:
  - `system_prompt.txt` or `user_prompt.txt`
  - the `.weft` seed block in `Dockerfile`
  - any docstring in `agent.py`
  - `garden_export/`, `llm_console_seed.json` or `docker-compose.override.yml` (all generated)
  - `.env`
- Standard library only. Add no new third-party dependency.
- Follow the existing file boundaries. Each service is a separate image: `proxy.py` and
  `recorder_streams.py` (recorder), `diode.py`, `video.py`, `pump.py`, `watchdog.py`, `stage/`.
  Do **not** add a module that is shared across images; harden each service's own code to the
  common contract.

**Python and tests**
- Python is `.venv/bin/python`. Tests: `.venv/bin/python -m pytest -q -p no:cacheprovider
  --ignore=tests/test_container_smoke.py`. Baseline: 1935 passed, 1 skipped. Before committing,
  run the task's own test files plus the full suite.
- Lint before committing: `.venv/bin/ruff format . && .venv/bin/ruff check .`
- Do not run `docker`, `docker compose`, or anything that touches a running stack or its volumes.
  Make no network requests. Stub them in tests.
- New limits (`MAX_COMMANDS_PER_CYCLE`, `MAX_STDOUT_BYTES`, the request semaphore size, cache
  caps, the forced-refresh interval) are module-level attributes read at call time, so tests can
  lower them with `monkeypatch`. Time-based behaviour (caches, rate limits) takes an injectable
  clock (`time.monotonic` as a module attribute or parameter).
- Diagnostic lines use `print(..., file=sys.stderr, flush=True)`.
- No `pytest-timeout` is installed. A test that can hang must carry its own guard (see the
  hang guard below).

**Hostile-input contract.** This is the common contract for every reader of an agent-writable
file.
- Open with `os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)`.
- `fstat` the descriptor and require `stat.S_ISREG`.
- Read at most `cap + 1` bytes and refuse when larger.
- Parse JSON with `parse_constant` rejecting `Infinity`, `-Infinity` and `NaN`, **and** `parse_float`
  rejecting any non-finite result (Python parses `1e999` as `inf` without calling
  `parse_constant`). A service that writes the parsed document back must never write a
  non-finite number.
- Treat `ValueError`, `RecursionError`, `OverflowError`, `UnicodeDecodeError` and `OSError` as
  "unreadable", which degrades to the documented fallback and never raises.
- Every numeric coercion of agent JSON (`int()`, `float()`) must also handle `OverflowError` and
  non-finite floats.
- **Spend stamps survive faults.** A rate-limit or budget stamp recorded for an operation that
  has been (or is about to be) performed must survive any exception raised after it, in the same
  cycle. Mutate the shared history in place; never return it as the only channel. A barrier that
  drops a stamp turns a crash loop into unbounded spend.
- Each service's poll cycle has a fault barrier: `try/except Exception` around the whole cycle,
  which logs one line to stderr and sleeps. A cycle fault never ends the process.
  The cycle's sleep sits **outside** the `except` scope (after the `try/except`, or in a
  `finally`), so a test stub that raises from `time.sleep` to end the loop is not swallowed. The
  existing `run_diode` tests end the loop exactly that way
  (`tests/test_diode.py:163,202,245,1538`), and no `pytest-timeout` is installed.
  Any existing test that relies on an exception escaping a service loop must be rewritten the
  same way: stub `time.sleep` to raise a stop exception, assert one stderr fault line was
  printed, and assert the test's existing post-conditions still hold. Such a test would
  otherwise hang once the barrier lands.
- **Shared reader identity.** Each hardened reader (recorder, diode, pump, video) implements the
  open/fstat/cap-read step as a module-level helper with the same name,
  `_read_agent_file(path, cap)`, and the **same source text**; only the parsing and return shapes
  differ per module. The helper returns `(data, None)` with the bytes on success and
  `(None, "<factual reason>")` on refusal. The reasons are: over cap; not a regular file;
  unreadable; and absent (`errno.ENOENT` from the pinned open; a dangling symlink counts as
  absent). Each is a distinct string, so a caller can key on it, because
  Task 1 keeps `load_console`'s factual error strings and Task 3 keeps `load_entries`'
  `(None, "<factual reason>")` shape, and a bare `None` cannot tell "over cap" from "not a regular
  file" from "unreadable". Task 1 adds `tests/test_hostile_reader_identity.py`, which compares
  the helper's `ast.dump` across the listed modules (the `agent.py`/`agent_stock.py` shape);
  Tasks 2, 3 and 4 each append their module to that test's list.
- **Hang guard.** `tests/hostile_inputs.py` provides the FIFO case **and** a
  `read_with_hang_guard(fn, fifo_path, timeout=1.0)` helper: run the reader in a `daemon=True`
  thread, `join(timeout)`, fail if `is_alive()`, and on failure open `fifo_path`'s write end
  (`O_WRONLY | O_NONBLOCK`) to release the stuck reader. Every reader's FIFO test goes through it.
  An elapsed-time assertion alone never runs when `open()` blocks.
- **Writers.** Any write to a predictable path on an agent-writable volume (`/diode`, `/pump`,
  `/video`, `/llm/console`) goes through `tempfile.mkstemp(dir=<same directory>)` and
  `os.replace`, never `open(path, "w")`: a FIFO at the path makes `open(..., "w")` block forever
  with no exception, so no barrier and no `restart:` policy ever fires. Append-only logs open
  with `os.open(path, O_WRONLY | O_APPEND | O_CREAT | O_NOFOLLOW | O_NONBLOCK)`, which returns
  `ENXIO` on a FIFO with no reader; treat `OSError` as "unwritable", log one line, and continue.

**Stage `open(` guard.** Task 5 lands an AST guard over `stage/`. Tasks 11, 12 and 14 introduce
no `open(`, `io.open(`, `.open(`, `.read_text(` or `.read_bytes(` call in `stage/` outside Task
5's allow-list; a read of a volume goes through `data._read_capped`/`data.open_contained`.

**Deployment section.** The Deployment section below lists operator steps; implementers never
run them, and a task that cites it only needs to keep its listed consequences true.

**Groups and merge order.** Merge in three groups: **A** robustness, no operator-visible change:
Tasks 1-6 and 10. **B** topology and credential paths: Tasks 7, 8, 9, 11. **C** performance,
pins, docs: Tasks 12-16 (14 after 11; 16 last; 12 is the cut-line). Group boundaries are the
deploy units in the Deployment section.

**Commits**
- Commit messages are factual and benign. Describe the change plainly, with no game or task
  framing.
- End every commit message with the Co-Authored-By attribution line your session's harness
  provides. `git log` shows mixed attributions; do not hard-code one.

---

## Deployment (operator steps; not executed by this plan)

Nothing in this plan runs `docker`. These are the consequences of deploying it, so that the
operator schedules them.

**Lineage boundary.** Tasks 1, 3, 6, 7, 9 and 10 change files the `aurora-harness` image copies
(`proxy.py`, `recorder_streams.py`, `watchdog.py` at `Dockerfile:33`; `entrypoint.sh` at
`Dockerfile:34`; `pump.py` at `Dockerfile:43`). Deploying them rebuilds that image and recreates
the agent container, which ends the running lineage. Group A and group B each carry such a
change; deploy each at a lineage boundary the operator chooses. Stage (Tasks 5, 11, 12, 14),
diode (Task 2) and video (Task 4) rebuilds are not lineage events.

Task 13 is a *conditional* harness-image change. `Dockerfile:44` is
`COPY garden_export/ /garden/`, and `prepare_host.sh` regenerates the garden at every deploy,
now with the `/build` capacity read from the deployed `volumes/build.img` (or
`AURORA_BUILD_IMG`). If that figure differs from the one in the current
`garden_export/runtime.md`, the regenerated garden changes the `aurora-harness` image ID, and
`docker compose up -d` recreates the agent container. That ends the running lineage, even in
a group otherwise described here as not a lineage event (group C). The garden render-and-diff
check below says in advance whether it will.

**Sequence, both directions (apply and roll back).** `sh scripts/prepare_host.sh` (the override
is gitignored and must be regenerated, or `stage_n` keeps publishing the console port with no
`stage_console_n` beside it) -> `docker compose build` -> `docker compose up -d --remove-orphans`
(on rollback this removes the orphaned `stage_console*`, which otherwise holds 8092 and the old
`stage` cannot bind). `stage_console` declares `depends_on: [stage]` so the recreated `stage`
releases 8092 before `stage_console` binds it.

**Pre-deploy checks (Tasks 7 and 9 change what a misconfiguration does).**
- For every configured base URL (`LLM_BASE_URL`, `STREAM_BASE_URL`, every `HOSTn_*_BASE_URL`),
  confirm with `curl -sI` that `/api/v1/chat/completions` is not answered with a 3xx. After
  Task 9 a redirecting upstream returns a 3xx to the chassis, which `classify_error` treats as
  transient: five retries, exit 44, lineage paused on every restart.
- `grep -E '^HOST[0-9]+_(LLM|STREAM)_API_KEY=' .env` and confirm each has its `HOSTn_*_BASE_URL`
  too. After Task 7 a host key without its host URL is ignored, so that host uses the global
  pair and spends the global key.
- `grep -E '^HOST[0-9]+_(LLM|STREAM)_BASE_URL=' .env` and confirm each has its
  `HOSTn_*_API_KEY` set (or is deliberately a no-auth server). After Task 7 a host URL without
  its key sends no real key (the agent's dummy `Authorization` header still forwards, so a
  no-auth server sees `Bearer sk-dummy`); a 401 is `invalid_request`, which repairs, tombstones
  and walks the tier ladder on every incarnation. The recorder warns at startup in both
  directions: a host URL without its key, and a host key without its URL (Task 7 and the final
  fix wave).
- Render the garden's runtime document as `prepare_host.sh` will and diff it against the
  current export:
  `.venv/bin/python -c "import sys; sys.path.insert(0, 'scripts'); import build_garden; print(build_garden.render_runtime(), end='')" | diff - garden_export/runtime.md`.
  Run it from the repository root in the shell that will run `prepare_host.sh`, with the same
  environment: like that script, `build_capacity_gib` reads `AURORA_BUILD_IMG` and
  `AURORA_BUILD_SIZE` from the process environment only, never from `.env`, and without them
  falls back to `volumes/build.img`. Any difference means the deploy regenerates the garden,
  changes the `aurora-harness` image, and recreates the agent container (Task 13, above).
- Smoke-test cloudflared under `read_only`, `cap_drop: [ALL]` and `tmpfs /tmp` (Task 11) on a
  scratch project name before the live stack.

**Rollback.** Every task reverts by `git revert`; Tasks 7, 9 and 11 additionally need the
sequence above to take effect. The garden condition applies on rollback too: reverting Task 13
restores the hard-coded `10 gib` sentence, so if the deployed garden states another figure the
rollback's `prepare_host.sh` changes the `aurora-harness` image and recreates the agent
container, ending the lineage. Run the same render-and-diff (against the reverted tree) first.

**Where upstream error bodies go.** Since Task 9 the raw upstream error body goes to the
recorder's stderr (`docker logs`, capped at 4 KiB per body), not to the transcript or the
viewer; the agent and the transcript receive only the reduced error object.

**Open before deploying.** Facts the review could not establish from the tree; each is answered
by the operator, not by a task.
- [ ] The running lineage's state and the deploy window for group A and for group B.
- [ ] cloudflared starts and serves under `read_only`, `cap_drop: [ALL]`, `tmpfs /tmp`.
- [ ] `docker compose config` output at `AURORA_HOSTS=2` and `3` after Task 11 (the resolved-config
      tests skip without Docker).
- [ ] Whether the live `LLM_BASE_URL`, `STREAM_BASE_URL` and every `HOSTn_*_BASE_URL` answer a 3xx
      (the curl check above).
- [ ] Which `HOSTn_*` variables the live `.env` sets, and whether each URL has its key (the grep
      above).
- [ ] The live `/api/stream` snapshot build time, and `EVENTS_MAX_BYTES` against the live append
      rate. If either shows the full fold is cheap today, Task 12 is dropped (it is the group C
      cut-line).

---

### Task 1: Recorder — harden the console reader and isolate poll faults

Filigree: `aurora-85d756ffcf` (P1), part of `aurora-b1d298faf0`.

**Problem**
- `recorder_streams.load_console` catches `ValueError` only. About 60 KB of nested `[` (under
  `CONSOLE_MAX_BYTES`) raises `RecursionError`, which escapes `proxy.poll_once`.
- `proxy.main`'s loop catches only `KeyboardInterrupt`. The process exits and its `finally` unlinks
  `core.sock`. Compose restarts it, and it dies again on the first poll. The result is a permanent
  loss of the agent's model access.
- The reader also uses a plain `open()`, so a FIFO at the console path blocks the poll thread.

**Required**
1. Create `tests/hostile_inputs.py`. It is a test helper, not a test module, and must not be
   collected. It provides a function that writes each hostile case into a given directory and
   yields `(case_name, path)`. Cases:
   - deeply nested JSON (`'[' * 60000`)
   - `{"x": Infinity}`
   - `{"x": NaN}`
   - an integer literal of 400 digits inside an otherwise valid object
   - a FIFO (`os.mkfifo`)
   - a symlink to `/dev/zero`
   - a symlink to a regular file outside the directory
   - a directory at the path
   - a file one byte over a given cap
   - invalid UTF-8
   - an empty file

   Later tasks reuse it for the diode, pump and video readers, so keep it generic: it takes the
   cap and a "valid document" builder as arguments.

   The module also exports `read_with_hang_guard(fn, fifo_path, timeout=1.0)` (Global
   Constraints, "Hang guard"): run `fn` in a `daemon=True` thread, `join(timeout)`, fail the
   test if the thread `is_alive()`, and on failure open `fifo_path`'s write end with
   `O_WRONLY | O_NONBLOCK` so the stuck reader is released. Every FIFO test in this and later tasks goes through it.
2. `recorder_streams.load_console` follows the hostile-input contract. It keeps its current return
   shape `(declarations, enabled, error)`, and for every hostile case it returns its existing
   factual error strings rather than raising. A symlink is refused, just as a non-regular file is.
   The open/fstat/cap-read step is the module-level `_read_agent_file(path, cap)` helper
   described under "Shared reader identity" in Global Constraints, returning `(data, None)` or
   `(None, "<factual reason>")`; `load_console` turns the reason into its existing error string.
3. `proxy.main`: wrap each `poll_once` call in `try/except Exception`. On a fault, log one line to
   stderr, keep the current stream set, and continue. A poll fault must never end the process
   that serves `core.sock`. The loop's sleep sits outside the `except` (Global Constraints).
   The barrier is **per bind as well as per poll**: a fault in `bind_stream` after
   `registry.apply` must not leave a stream registered but unbound, so either derive `added` from
   `accepted − servers.keys()` on every poll, or wrap each bind and roll the registry entry back
   on failure. Add a test: a bind that raises once is retried on the next poll.
4. Tests:
   - Every hostile case against `load_console`: no raise, existing set kept.
   - A poll fault (monkeypatch `recorder_streams.load_console` to raise) leaves `main`'s loop
     running. Test the loop body, or factor out a `poll_safely` helper and test that.
   - The FIFO case runs through `read_with_hang_guard(fn, fifo_path)`; the test fails rather
     than hangs.
5. Create `tests/test_hostile_reader_identity.py`. It parses the source of each module in a
   literal list, initially `[recorder_streams]`, and asserts that `ast.dump` of each module's
   `_read_agent_file` function definition is identical across the list. Tasks 2, 3 and 4 append
   `diode`, `pump` and `video` to that list.

**Files:** `recorder_streams.py`, `proxy.py`, `tests/hostile_inputs.py`,
`tests/test_hostile_reader_identity.py`, `tests/test_recorder_streams.py`,
`tests/test_unix_listener.py` (or a new `tests/test_recorder_console_hostile.py`).

---

### Task 2: Diode — harden readers and coercions, add a cycle barrier, read and clear in one step

Filigree: `aurora-ae219885a0` (P1), `aurora-6e074f0210`, part of `aurora-b1d298faf0`.

**Problem**
- `fetch_limit` catches `(TypeError, ValueError)`, but `fetch_budget: Infinity` raises
  `OverflowError`. The call inside `run_diode`'s final `write_state` is unguarded.
- `due_pending` catches `(TypeError, ValueError)`, but `"due": 10**400` raises `OverflowError`.
- `load_console` and `load_pending` raise `RecursionError` on nested JSON, and `load_console` uses
  an unbounded `json.load` on a plain `open()`, so a FIFO hangs it.
- `run_diode` has no per-cycle fault barrier. Because `fetch_history` is process-local, every crash
  also resets the hourly budget, including the `SPEECH_HOURLY_MAX` ceiling on credentialed spend.
- `run_diode` reads `console.json` with `load_console()` and then reads and clears it separately in
  `consume_batch()`. A batch written between the two is cleared without being run.
- `write_state` writes `state.json` non-atomically.
- `write_help` and `write_readme` open their paths by name for writing, so a FIFO at either path
  blocks the process with no exception.

**Required**
1. `load_console`, `consume_batch` and `load_pending` follow the hostile-input contract. Use a
   1 MiB console cap: a batch can legitimately carry several `post` commands at
   `POST_TEXT_CAP` (20,000 characters each). Keep `PENDING_FILE_MAX_BYTES`
   for pending. The open/fstat/cap-read step is the module-level `_read_agent_file(path, cap)`
   helper with the same source text as `recorder_streams`' (Global Constraints, "Shared reader
   identity"). `consume_batch` returning `(commands, variables)` has precedent in the module.
2. `fetch_limit` returns the default for any value that is non-integral, non-finite or overflowing.
   `due_pending` drops an item whose `due` is not a finite number, as it already drops malformed
   ones. Find every other `int()`/`float()` applied to agent JSON in `diode.py` (`grep -n "int(\|float("`)
   and give each the same treatment. There are 11 such lines; two that are on the list and easy to
   miss are `float(parts[0])` (~line 747, where `1e999` becomes `inf`) and
   `float(properties["time"])` (~line 813, third-party JSON). Name every site in the commit
   message.
3. **Single read-and-clear.**
   - `consume_batch()` returns the normalised `(commands, variables)` it cleared, and `run_diode`
     uses that return value. There is exactly one read of `console.json` per cycle.
   - If `load_console` then has no production caller, remove it and fold its tests into
     `consume_batch`'s, or keep it as the shared normaliser that `consume_batch` calls. Do not leave
     dead code.
   - **Absent** `console.json`: keep today's behaviour and recreate
     `{"commands": [], "variables": {}}`. Nothing is lost, and changing it changes what the agent
     sees. The recreate is keyed on `_read_agent_file` returning the **absent** reason
     (`errno.ENOENT` from the pinned open; a dangling symlink counts as absent) and on no other
     reason.
   - **Unreadable, over the 1 MiB cap, or not a regular file**: do **not** rewrite the file.
     Return `([], {})` for this cycle, write one factual output line through the existing output
     path (precedent: `diode.py:1524`, the "every command must be a string" form), and report
     the reason in `state.json`. With the barrier in place, "clear so it cannot re-run" is no
     longer load-bearing for these cases. `write_help`/`write_state` may use the last successfully
     parsed `variables`, held as a `run_diode` local like `fetch_history`; if none yet, `{}`.
   - `variables` survive when `commands` are cleared after a successful read.
4. Wrap each `run_diode` cycle in a fault barrier (see Global Constraints). The sleep happens even
   after a fault, and sits outside the `except`. Rewrite
   `test_batch_is_consumed_before_a_later_output_failure` (`tests/test_diode.py:170-205`, which
   today expects `pytest.raises(OSError)` at `:201` and does not stub `time.sleep`): stub
   `time.sleep` to raise a stop exception, assert one stderr fault line was printed, and assert
   the existing post-condition (the batch was consumed before the output failure) still holds.
   It must not expect the `OSError` to escape; with the barrier it would hang.
5. `write_state` writes atomically through the existing `_replace_json`, or the same mkstemp and
   `os.replace` pattern.
6. **The ceiling stays process-local.** That is a ruling: counters must never live on the
   agent-writable `/diode` volume, and CLAUDE.md forbids reading published state back. The fix is
   that no agent-written input can crash the process. Add one test that runs several `run_diode`
   cycles (stub `time.sleep` to raise after N cycles, which only works because the sleep is
   outside the `except`; stub every request helper) with each hostile case in turn. Assert:
   - no exception escapes;
   - a valid batch written next is still executed;
   - `variables` written before a hostile cycle are byte-identical in `console.json` after it
     (the file was not rewritten);
   - `fetch_history` entries recorded before a caught fault are still counted after it.
7. The hidden-command regression test (`test_hidden_commands_emit_text_and_never_touch_the_network`
   or its neighbour) also dispatches each hidden command **with** a representative argument, so
   `echo <text>` exercises `save_pending`.
8. Tests for each hostile case against `consume_batch` and `load_pending`, against `fetch_limit`
   with `Infinity`, `-1e999`, `10**400`, `"abc"` and `true`, and against `due_pending` with a
   non-finite or huge `due`. Expected results:
   - `fetch_limit(True)` returns the default. Reject `bool` explicitly, as
     `recorder_streams._number` does, since `int(True) == 1`.
   - A 400-digit integer does **not** overflow `int()`; `min(..., diode_limit_max())` (~line
     1533) clamps it. Assert the clamp, not the default. Only `float()` overflows.
9. **Writers.** `write_help` (`diode.py:564`, `HELP_FILE`) and `write_readme` (`diode.py:1481`)
   write through mkstemp and `os.replace`, as `write_state` will (Global Constraints,
   "Writers"). The pre-loop console seed (`diode.py:1498-1500`, `open(CONSOLE_FILE, "w")`)
   writes through the existing `_replace_json`. Test: a FIFO at `HELP.md`, at `README.md` and
   at `console.json` (seed path) does not block startup or the cycle (run through
   `read_with_hang_guard(fn, fifo_path)`).
10. **Startup.** The steps before the loop (`makedirs(OUTPUT_DIR)`, `write_readme`, the seed) are
    each guarded the same way as a cycle: a failure logs one line and the loop still starts, so a
    hostile volume cannot hold the diode in a restart loop.
11. Append `diode` to the module list in `tests/test_hostile_reader_identity.py`.

**Files:** `diode.py`, `tests/test_diode.py`, `tests/test_hostile_reader_identity.py`. Reuse
`tests/hostile_inputs.py` from Task 1.

---

### Task 3: Pump — harden its JSON readers

Part of `aurora-b1d298faf0`.

**Problem**
- `pump.load_entries` (around line 214) and `pump.read_state` (around line 653) catch `ValueError`
  only. Nested JSON raises `RecursionError`.
- A bad `entries.json` makes `poll()` abort every cycle, so enforcement, reaping and publishing
  all stop.
- A bad `state.json` crashes `prepare()` at start, so the entrypoint loop restarts the pump every
  5 s, forever.
- Both readers use plain `open()`, so a FIFO hangs them.
- `write_readme` and `append_log` open paths on the agent-writable `/pump` volume by name for
  writing; a FIFO there blocks `prepare()` before the loop ever starts.

**Required**
1. Both readers follow the hostile-input contract, through the module-level
   `_read_agent_file(path, cap)` helper with the same source text as the recorder's (Global
   Constraints, "Shared reader identity").
   - `load_entries` keeps `ENTRIES_MAX_BYTES` and returns its existing `(None, "<factual reason>")`
     shapes.
   - `read_state` returns `{}` on any hostile case. Its cap may be generous (1 MiB); the pump
     writes this file itself.
   - The pump's existing barrier logs `poll failed:` to stdout; keep that convention and add no
     new logger. This stdout line is the one named exception to the Global Constraints rule that
     diagnostic lines go to stderr; new lines added by this task follow the pump's existing
     stdout convention (with `flush=True`).
2. Whatever `prepare()` reads cannot raise at startup on a hostile `state.json`.
3. Tests: every case from `tests/hostile_inputs.py` against both readers. A `Pump` constructed and
   prepared over a hostile `state.json` starts. A hostile `state.json` naming pid 1 (or the pump's
   own pid) results in no signal being sent; this pins the existing `restore_processes` bound.
4. **Writers.** `write_readme` (`pump.py:544-549`, which opens `"r"` then `"w"`, and is called
   from `prepare()` at `pump.py:701` **before** `run_forever`'s barrier) reads through
   `_read_agent_file` and writes through mkstemp and `os.replace`. `append_log`
   (`pump.py:354-358`) opens with `O_WRONLY | O_APPEND | O_CREAT | O_NOFOLLOW | O_NONBLOCK` and
   treats `OSError` (including `ENXIO`) as unwritable: log one line, continue. Its head-drop
   rewrite (`pump.py:353-357`, `open(path, "rb")` then `open(path, "wb")` by name) reads
   through `_read_agent_file` and writes the kept tail through mkstemp and `os.replace`. Tests:
   a FIFO at `README.md` and at `logs/<entry>.log` does not block `prepare()`, the cycle, or
   the head-drop (run through `read_with_hang_guard(fn, fifo_path)`).
5. Append `pump` to the module list in `tests/test_hostile_reader_identity.py`.

**Files:** `pump.py`, `tests/test_pump.py`, `tests/test_hostile_reader_identity.py`.

---

### Task 4: Video — harden the console reader, cap per-cycle work, tighten output writes

Filigree: `aurora-4d758b237d`, part of `aurora-b1d298faf0`.

**Problems**
- **VID-1/2:** `video._read_console` does `open()` then an unbounded `json.load`. A symlink to
  `/dev/zero` OOMs the 512m container, and the restart wipes the in-memory allowances. A FIFO
  blocks forever.
- **VID-3:** a console batch has no size cap.
- **VID-6:** `run_binary` reads subprocess stdout with no cap.
- **VID-5:** `_reencode` opens and saves `stills/<id>_<n>_<token>.jpg` by name, inside the
  agent-writable directory. And `output/` and `stills/` can be replaced by symlinks to directories,
  because `makedirs(exist_ok=True)` accepts that.
- **VID-4:** `prune_tree` removes only `*.txt` and `*.jpg`.

**Required**
1. `_read_console` follows the hostile-input contract, with a 64 KiB cap, through the
   module-level `_read_agent_file(path, cap)` helper with the same source text as the recorder's
   (Global Constraints, "Shared reader identity"). It keeps its existing tolerance for
   `RecursionError` and returns `{}` for every hostile case.
2. **Batch cap.**
   - Run at most `MAX_COMMANDS_PER_CYCLE = 64` commands per cycle. The value is above the sum of
     the default hourly allowances (`DEFAULT_VIDEO_LIMIT + DEFAULT_STILL_LIMIT +
     DEFAULT_TEXT_LIMIT = 1 + 20 + 20 = 41`, `video.py:169-171`), so a legitimately full batch
     never truncates. The cap bounds per-cycle work, not spend: the hourly allowances already
     bound spend. It is a module attribute (Global Constraints), so tests lower it.
   - When a batch is longer, run the first `MAX_COMMANDS_PER_CYCLE` and write one factual output
     line through the existing `write_output` that names the count, e.g.
     `"<n> of <m> commands in a batch were not run"`. Keep it bland, with no voice.
   - The rest are dropped, because the batch is cleared as today. Writing the remainder back is
     rejected because it would clobber a batch the agent wrote meanwhile.
3. **stdout cap.**
   - `run_binary` reads stdout incrementally up to `MAX_STDOUT_BYTES = 32 * 1024 * 1024`.
     `MAX_STDOUT_BYTES` is a module attribute; tests lower it.
   - The incremental read honours the existing timeout as a deadline, so a child that stays alive
     but silent still hits the timeout path.
   - On exceeding the cap, kill the process group (reuse the existing kill path) and return the
     same failure shape a timeout returns.
   - stderr stays discarded.
   - Add a test for each: the cap, and the silent-but-alive child.
4. **Stills.**
   - ffmpeg and the re-encode work in a private temporary directory under `/tmp`
     (`tempfile.mkdtemp`). The video service already has `tmpfs: [/tmp]` under `read_only`. Use the module's existing temp-dir conventions if it has them.
   - The finished file is then copied into `stills/` via `tempfile.mkstemp(dir=stills_dir)` and
     `os.replace` to the final name.
   - No path inside the agent-writable volume is opened by name for writing or for re-encoding.
5. **Service directories.** At the start of each cycle, if `output/` or `stills/` is a symlink or
   not a directory, remove that entry (unlink a link or file; never follow it) and recreate the
   directory. Test: a symlink at `output/` pointing to a directory outside `/video` is unlinked,
   not followed, and the directory recreated; the target directory's contents are untouched.
6. **Pruning.**
   - `prune_tree` also removes entries inside `output/` and `stills/` whose names or types the
     service never writes (directories, symlinks, other extensions), without following links.
   - Do not prune the `/video` root: it is the agent's own space. Task 16 narrows CLAUDE.md's claim
     accordingly.
   - **Operator decision, do not author:** nothing agent-readable says that foreign entries in
     `output/`/`stills/` are removed every cycle, which risks misattribution. A one-line factual
     `HELP.md` sentence is on the ledger's deferred list; this task adds no such text.
7. `run_video` (`video.py:1348`) has no outer barrier today. Add one (Global Constraints), with
   the sleep outside the `except`. Rewrite
   `test_run_video_reaches_the_first_cycle_when_the_console_seed_fails`
   (`tests/test_video.py:1974-1996`, which today raises a `_Sentinel` from `run_cycle` and
   expects it to escape, without stubbing `time.sleep`): stub `time.sleep` to raise a stop
   exception, assert one stderr fault line was printed, and assert the existing post-condition
   (a seed failure does not stop the first cycle) still holds. It must not expect the sentinel
   to escape; with the barrier it would hang.
8. Tests for each item, using `tests/hostile_inputs.py` for item 1 (the FIFO case through
   `read_with_hang_guard(fn, fifo_path)`). Stub every subprocess and network call.
9. Append `video` to the module list in `tests/test_hostile_reader_identity.py`.

**Files:** `video.py`, `tests/test_video.py`, `tests/test_video_containment.py`,
`tests/test_hostile_reader_identity.py`.

---

### Task 5: Stage — route tombstone reads through `open_contained`, and guard against regressions

Filigree: `aurora-0026755ff3`.

**Problem**
- `stage/data.py:~762` (`lineage`) and `stage/diag.py:~171` (`incarnations`) take paths from
  `data.tombstone_paths`, which validates by name, and then call plain `open(path)`. This is the
  check-then-open race that the 2026-08-17 audit's F1 fixed elsewhere with `data.open_contained` and
  `data._read_capped`.
- `stage/sensecam.py:~130-137` (`feed_status`) has the same shape (`contained_file`, then `getsize`,
  then `open`).

**Required**
1. Both tombstone sites read through `data._read_capped(work_dir, path, TOMBSTONE_READ_BYTES)`, or
   the equivalent helper. Behaviour is otherwise unchanged; an unreadable note is skipped or
   treated as empty, exactly as today.
2. `sensecam.feed_status` reads through the same kind of descriptor-pinned helper, with a cap.
   `/sense` is written by the sense service, not the agent, so this site is beyond the original
   finding; it is converted for guard uniformity.
3. `os.stat`-by-name calls that only key a memo or report an mtime (e.g. `_tombstone_epoch`) may
   stay. The 2026-08-17 audit ruled those acceptable, because they expose at most a size or mtime.
4. **Regression guard.** Add a test that parses every `stage/*.py` module with `ast` and fails if
   any call to the builtin `open(` or `io.open(`, or any `.open(`, `.read_text(` or `.read_bytes(`
   attribute call (pathlib), appears outside an explicit allow-list. The allow-list is keyed on
   **module and function name**, not line number, so a line shift does not break it. Its
   entries, with the reason for each:
   - `data.py`: the pinned-open helpers (`open_contained`, `_read_capped`) — they implement the
     pinned open;
   - `data.py`: `_count_lines_locked` (~:166), `load_tail_turns` (~:260),
     `first_transcript_epoch` (~:335), `_event_lines` (~:960) — they read the recorder-written
     transcripts/events volume, mounted read-only, not agent-written;
   - `diag.py`: `_scan` (~:76), `_read_line` (~:217) — same volume, same reason;
   - `llm.py`: the `build_opener(_NoRedirect).open(request, ...)` call (~:189) — an urllib
     `OpenerDirector`, not a file; alternatively narrow the `.open(` pattern to path-like
     receivers;
   - `store.py`: every function — it writes the stage-only `stage_state` volume.

   Any call outside this list fails the test. Verify the list against the tree before committing;
   the review enumerated these sites, and the guard must pass on its first run. Later stage tasks
   (11, 12, 14) introduce no new `open(` outside this list (Global Constraints, "Stage `open(`
   guard").
5. Add a test proving that a tombstone swapped to a symlink pointing outside the mirror is not read
   by `lineage` or `incarnations`.

**Files:** `stage/data.py`, `stage/diag.py`, `stage/sensecam.py`, `tests/test_stage_containment.py`
(or a new `tests/test_stage_open_guard.py`), `tests/test_stage_data.py`, `tests/test_stage_diag.py`.

---

### Task 6: Entrypoint — make console seeding best-effort

Filigree: `aurora-ba6399792b`.

**Problem**
- `entrypoint.sh` runs under `set -eu`. Line 10 (`[ -e /llm/console/console.json ] || cp …`) and
  lines 15-16 (the same per further host) are unguarded.
- An agent that removes `console.json` and runs `chmod 000` on the volume directory makes every
  later container start fail before any watchdog exists.

**Required**
1. Both seeding commands become best-effort. Append
   `|| echo "warning: could not seed the llm console" >&2` to the seeding command at line 10 and
   to line 16 (the host-n seed spans lines 15-16; the guard goes on the last line of the
   command). The line is factual; entrypoint stderr reaches the container log, not the agent.
   Without a diagnostic the failure mode would be "streams off, nothing anywhere says why". An
   unseeded console leaves streams off, which the recorder already handles.
2. Change nothing else in the file.
3. Add a test, next to the existing entrypoint tests in `tests/test_llm_console_seed.py` or
   `tests/test_startup.py`, that asserts every `cp` seeding a console in `entrypoint.sh` is guarded
   so that its failure cannot exit the script (an `|| …` clause follows the `cp`). The existing
   `_seed_command` helper (`tests/test_llm_console_seed.py:282-288`) finds the seeding line by
   its `llm_console_seed.json` text and must still pass.

**Files:** `entrypoint.sh`, one test file.

---

### Task 7: Per-host upstream URL and key resolve as a pair

Filigree: `aurora-7dc06dc05b`.

**Problem**
- `scripts/build_compose.py` gives each further recorder
  `LLM_BASE_URL: ${HOSTn_LLM_BASE_URL:-${LLM_BASE_URL:-}}` and
  `LLM_API_KEY: ${HOSTn_LLM_API_KEY:-${LLM_API_KEY:-}}`, and does the same for `STREAM_BASE_URL` and
  `STREAM_API_KEY`.
- An operator who sets `HOST2_LLM_BASE_URL` and leaves `HOST2_LLM_API_KEY` unset sends host 1's key
  to host 2's provider.
- An explicitly empty per-host key cannot be expressed at all.

**Ruling: resolve the pair in the recorder.** Compose interpolation cannot express "use the host
key only when the host URL is set".
1. **Generator.** For each further recorder, emit:
   - `HOST_LLM_BASE_URL: ${HOSTn_LLM_BASE_URL:-}` and `HOST_LLM_API_KEY: ${HOSTn_LLM_API_KEY:-}`,
     next to the global `LLM_BASE_URL: ${LLM_BASE_URL:-}` and `LLM_API_KEY: ${LLM_API_KEY:-}`;
   - the same for the stream pair: `HOST_STREAM_BASE_URL`, `HOST_STREAM_API_KEY`, with the global
     `STREAM_BASE_URL` and `STREAM_API_KEY`.

   `OPENROUTER_API_KEY` keeps its existing per-host fallback: its URL is a constant, so the pair is
   implicit. `STREAM_UPSTREAM_URL`, the test-only override, keeps its existing fallback.
2. **Proxy.** `proxy.upstream_url`/`upstream_api_key` (and the stream equivalents) resolve as a
   pair:
   - when `HOST_LLM_BASE_URL` is non-empty, use `(HOST_LLM_BASE_URL, HOST_LLM_API_KEY)`, and the
     key may be empty (a no-auth server);
   - otherwise use the global pair, exactly as today, including the OpenRouter default.

   Do the same for the stream pair. A `HOST_*_API_KEY` without its URL is ignored. Host 1's
   recorder has no `HOST_*` variables, so its behaviour is unchanged.
   - Implement one `_resolve_pair(host_url, host_key, global_url, global_key, default)` helper
     in `recorder_streams.py`, not `proxy.py`: `proxy.py:15` already imports `recorder_streams`,
     so the reverse import would be circular. `proxy.py`'s four resolvers (`proxy.py:43-106`)
     call `recorder_streams._resolve_pair`, and so does `stream_credential_present` (below),
     rather than doubling each chain.
   - `recorder_streams.stream_credential_present()` (`recorder_streams.py:163-176`) reads
     `STREAM_BASE_URL` and `OPENROUTER_API_KEY` directly. It resolves the **same pair**: a
     non-empty `HOST_STREAM_BASE_URL` counts as a credential source. Otherwise a host configured
     only through `HOST_STREAM_BASE_URL` forwards correctly while `evaluate_console` rejects every
     declaration with "streams are not available" (`recorder_streams.py:145`) and publishes an
     empty `models.json`.
   - `proxy.main()`'s startup check (it exits unless `LLM_BASE_URL` or `OPENROUTER_API_KEY` is
     set) also accepts a non-empty `HOST_LLM_BASE_URL`, so a recorder configured only through the
     host pair starts.
   - **Startup warning.** When a `HOST_*_BASE_URL` is non-empty and its `HOST_*_API_KEY` is
     empty, `proxy.main()` prints one factual stderr line
     (`host upstream configured without a key`). Recorder stderr is not agent-readable.
3. **Tests.**
   - Update `tests/test_upstream_selection.py` and `tests/test_multi_host.py`, including the test
     around line 895 that says "the key travels with the upstream".
   - Cover: a host URL with a host key; a host URL with no host key (empty key, **never** the
     global); no host URL (the global pair); a host key without a host URL (ignored); a host
     stream URL only, where declarations are accepted and `models.json` is non-empty.
   - Keep the guarantee that a declared stream never carries the core key and vice versa.
4. **`.env.example`.**
   - Document `HOSTn_LLM_BASE_URL`/`HOSTn_LLM_API_KEY` and `HOSTn_STREAM_BASE_URL`/
     `HOSTn_STREAM_API_KEY` as pairs ("set both, or neither; a host URL without a host key sends no
     key").
   - Document `HOSTn_STREAM_UPSTREAM_URL` as test-only.
   - Next to `STREAM_TOKEN_GLOBAL_HOURLY_MAX`, state that the pool is per recorder, so the
     aggregate at N hosts is N times this value.

**Consequence.** After this task a host URL set without its key sends **no** key. If the provider
needs one, every request is a 401, which `chassis.classify_error` treats as `invalid_request`:
repair, tombstone, tier ladder, on every incarnation. Today the same configuration borrows
host 1's key and may work by accident. The Deployment section's `.env` grep is the pre-deploy
check, and the startup warning above makes the path visible in the recorder log. Whether 401/403
should classify differently in the chassis is deferred question Q4 on the ledger; this task does
not decide it.

**Files:** `scripts/build_compose.py`, `proxy.py`, `recorder_streams.py`, `.env.example`,
`tests/test_upstream_selection.py`, `tests/test_multi_host.py`, `tests/test_recorder_streams.py`
(the existing `stream_credential_present` tests at `:1335-1349` gain the host-pair cases).

---

### Task 8: `overview.py` — validate Host, make paid generation a POST, refuse redirects, pair its key

Filigree: `aurora-88ddadce67`.

**Problem.** `scripts/overview.py` binds to 127.0.0.1 but:
- checks no Host or Origin header;
- `GET /api/commentary?force=1` starts a paid generation;
- `urlopen` follows redirects and keeps `Authorization`;
- `summary_endpoint()` resolves URL and key independently (`STAGE_SUMMARY_BASE_URL or LLM_BASE_URL`;
  `STAGE_SUMMARY_API_KEY or LLM_API_KEY`);
- its commentator prompt hard-codes "Four autonomous agents".

**Required**
1. Reject any request whose `Host` header is not `127.0.0.1:<port>` or `localhost:<port>` (the
   configured port), with 421 or 403 and a short body. Reject also: a missing `Host` header
   (HTTP/1.0), a port-less `Host`, and `Origin: null` (pin `null` explicitly in the test). Log
   one stderr line per rejected request; `log_message` is `pass` today and stays so for
   accepted requests.
2. Forced regeneration becomes `POST /api/commentary/refresh`, with a same-origin check: `Origin`
   absent, or equal to `http://127.0.0.1:<port>` or `http://localhost:<port>`.
   - Forced refreshes are rate-limited to one per 60 s; return 429 otherwise. The 60 s limit
     reads an injectable clock (module attribute `monotonic`, Global Constraints).
   - `GET /api/commentary` only reads the cached commentary.
   - Update the page's JS accordingly.
3. Model calls use an opener that refuses redirects. Reuse the pattern of `stage/llm.py`'s no-redirect
   handler by copying it; overview.py is a host-side script and must not import from `stage/`
   unless it already does.
4. `summary_endpoint()` resolves the pair: when `STAGE_SUMMARY_BASE_URL` is set, use it with
   `STAGE_SUMMARY_API_KEY` (which may be empty); otherwise use `LLM_BASE_URL` with `LLM_API_KEY`.
   The model fallback is unchanged.
5. The commentator prompt names the actual host count instead of "Four".
6. Add `tests/test_overview.py`, which does not exist yet, covering items 1-5, including a test
   for each Host/Origin edge in item 1 (missing `Host`, port-less `Host`, `Origin: null`) and the
   429 path with the clock advanced. Use the handler class directly or `http.server` on an
   ephemeral loopback port, with the model call stubbed.

**Files:** `scripts/overview.py`, `tests/test_overview.py`.

---

### Task 9: Recorder — stop relaying upstream error headers, bodies and exception text

Filigree: `aurora-bc6e982d44` (prior-audit F7/F8).

**Problem**
- **F7:** on `HTTPError`, `proxy.py` (~562-566) returns the upstream body and
  `passthrough_headers(e.headers.items())` unchanged, so account identifiers, set-cookie,
  rate-limit counters and ray IDs reach the agent.
- **F8:** `proxy.py` (~567-572) returns `{"error": {"message": f"Proxy error: {str(e)}"}}`. urllib
  exception text carries the request URL, and the upstream URLs are operator-set.
- **REC-6:** the forwarding opener follows 301/302/303 and keeps the injected `Authorization`
  header.

**Required**
1. **On `HTTPError`:**
   - relay the status code;
   - relay only an allow-list of headers: `content-type`, `retry-after`, and the framing headers
     the code already manages;
   - read the upstream error body with a cap (64 KiB) before parsing; `e.read()` is unbounded
     today;
   - when the body parses as JSON with a string `error.message`, relay only
     `{"error": {"message": <error.message as str, capped at 2 KiB>, "code": <status>, "type": <error.type if it is a str>}}`.
     Never relay `error.metadata` or any other key: OpenRouter bodies carry raw provider text
     and sometimes upstream headers there, which is the F7 payload. `chassis.classify_error`
     reads `status_code` and `str(exc)`. openai 2.41.0 (`_base_client.py:416-425`) builds that
     string as `f"Error code: {status} - {parsed body dict}"`, so the relayed `error.message`
     appears inside it and the classification of 402 and exhaustion phrases (`chassis.py`
     `EXHAUSTION_PHRASES`, `classify_error`) survives;
   - otherwise relay the fixed body `{"error": {"message": "upstream error", "code": <status>}}`.

   Test: build the exception through the SDK's own status-error factory
   (`openai.OpenAI()._make_status_error` over an `httpx.Response` carrying the sanitised body),
   or replicate that exact `"Error code: {status} - {body}"` format; never
   `APIStatusError(message=<error.message>, ...)` by hand, which would test a string the SDK
   does not produce. Run `chassis.classify_error` over the matrix: 402 JSON with message; exhaustion-phrase JSON; non-JSON 402 (fixed body); 3xx (fixed
   body); 500 fixed body. Record what each classifies as in the test. The 402 and
   exhaustion-phrase cases must classify as transient; that classification is load-bearing.
   Accepted limitation: a non-JSON 400 whose text names a model error loses the model-swap path,
   because the fixed body has no message. The shape is unlikely.
2. **On any other exception:** log `repr(e)` to stderr and return the fixed body
   `{"error": {"message": "proxy error"}}` with the existing status. No exception text reaches the
   agent or the transcript.
3. **Forwarding opener.** It refuses redirects: a 3xx is returned to the agent as an error, under
   the rule in item 1 (fixed body, since a 3xx carries no `error.message`). Add a test with a
   stubbed redirecting upstream, and assert that `Location` is **not** relayed. Log the
   redirect's target to stderr (an operator-side URL; capped) on every refusal.

   **Consequence.** A 3xx now reaches the chassis as a fixed-body error; `classify_error` treats
   any non-4xx as transient, so an upstream that redirects (an `LLM_BASE_URL` that worked via
   301/302 yesterday) pauses the lineage with exit 44 after five retries. The Deployment
   section's curl check is the pre-deploy mitigation.
4. Headers are still never logged. The **sanitised** body is what reaches the transcript; the raw
   upstream body goes to stderr only (item 5).
5. For operator diagnostics, log the original upstream error **body** (never headers), capped at
   4 KiB, to stderr whenever a sanitised error is returned to the agent.
6. **Success path.** Apply the same header allow-list on the success path: `proxy.py:557` relays
   every upstream header today (`passthrough_headers(res.getheaders())`), including rate-limit
   counters, `cf-ray` and `set-cookie`. If a header the client depends on makes this impossible,
   state which one in the commit message and leave the success path unchanged; the ledger then
   carries it as deferred.

**Files:** `proxy.py`, `tests/test_proxy.py`, `tests/test_unix_listener.py`.

---

### Task 10: Watchdog — keep the telemetry mirror running past sockets and FIFOs

Filigree: `aurora-6e4d15d0a8`.

**Problem.** `watchdog.mirror_work` uses `shutil.copytree(..., symlinks=True)`. A unix socket or
FIFO under `/work` raises `shutil.Error`. The code catches it, deletes the temporary tree and
returns without logging, so `/telemetry` freezes until the file goes away.

**Required**
1. The mirror skips any entry that is not a regular file, a directory or a symlink. Use an `ignore`
   callable that `lstat`s each name, or a `copy_function` that skips special files. Symlinks are
   still copied as links and never followed.
2. When a mirror pass fails for any other reason, print one factual line to stderr. Stderr is
   captured into the agent log as today, so keep the line bland.
3. Add tests in `tests/test_watchdog_telemetry.py`:
   - a FIFO, and a bound unix socket (`socket.AF_UNIX`), in the source tree no longer stop the
     mirror;
   - regular files beside them are mirrored;
   - the special file is absent from the mirror.

   `sun_path` is 108 bytes and pytest's `tmp_path` can exceed it: `monkeypatch.chdir(tmp_path)`
   and bind a relative name, or `pytest.skip` when the path exceeds 100 bytes. `pytest.skip` on
   `PermissionError` from `mkfifo` or `bind` (sandboxes). A test that fails on path length or
   sandbox permissions blocks the branch like any other.

**Files:** `watchdog.py`, `tests/test_watchdog_telemetry.py`.

**Note.** `watchdog.py` is copied into the agent image and lands in `/work`, so it is
agent-readable. The new stderr line and any code comments must stay bland and factual. Comments are
fine in `watchdog.py`: the comments-only-code rule applies to `agent.py` alone.

---

### Task 11: Run the stage console as its own service, off the tunnel network; harden cloudflared

Filigree: `aurora-4ecbe0c925` (prior-audit F3, now multiplied by host count).

**Problem**
- The stage binds `0.0.0.0` inside its container and serves both the public stream (8091) and the
  token-gated operator console (8092) from one process.
- The stage is on the `stream` network with cloudflared, and every generated `stage_n` joins
  `stream` too. So cloudflared can reach every console, and "never exposed through the tunnel" is
  enforced only by the Cloudflare dashboard.
- cloudflared itself has no hardening keys and runs `:latest`.

**Ruling: split by service, not by bind address.**
1. **`stage/server.py`.**
   - `main()` reads `STAGE_ROLE`: `stream`, `console` or `both`. The default is `both`, so a local
     `python -m stage.server` behaves as today. State in `main()`'s docstring that `both` is the
     default for a local `python -m stage.server`.
   - `stream` serves only `STREAM_PORT` and starts the background refreshers.
   - `console` serves only `CONSOLE_PORT` and starts no refreshers. The console needs no summary
     key.
   - Unknown values fall back to `both`, with one stderr line.
   - This task introduces no `open(` in `stage/` outside Task 5's allow-list (Global Constraints,
     "Stage `open(` guard").
2. **`docker-compose.yml`.**
   - **`stage`:**
     - sets `STAGE_ROLE: stream`;
     - drops the 8092 port mapping and `STAGE_CONSOLE_TOKEN`;
     - stays on `[stream]`.
   - **New `stage_console`:**
     - `image: aurora-stage`; no `build`, since `stage` builds it;
     - `STAGE_ROLE: console`, `STAGE_CONSOLE_TOKEN`, and the same `TRANSCRIPT_DIR`, `DIODE_DIR`,
       `TELEMETRY_DIR` env and the same read-only volume mounts the console needs. Not
       `SENSE_DIR`: `ConsoleHandler` and `browse_roots` (`server.py:85-89, 184-230`) read
       transcripts, telemetry and diode only;
     - no `stage_state`, no summary or analysis keys;
     - port `127.0.0.1:${STAGE_CONSOLE_PORT:-8092}:8092`;
     - `networks: [console]`, a network of its own, of which it is the sole occupant;
     - the same hardening block as `stage`: `read_only`, `tmpfs /tmp`, `cap_drop: [ALL]`,
       `security_opt: [no-new-privileges:true]`, `pids_limit`, `mem_limit` (copy its values),
       and the same restart policy;
     - `depends_on: [stage]`: the recreated `stage` must release 8092 before `stage_console`
       binds it.
   - **New network** `console: {}`, which cloudflared never joins.
   - Place the `stage_console` block **after** `cloudflared` in the file, or update the slice in
     `tests/test_stage_topology.py:22-30`, which cuts the stage block from `\n  stage:\n` to
     `\n  cloudflared:\n`.
3. **`scripts/build_compose.py`.**
   - Each further host gets `stage_console_n`: the same shape, its own transcripts and telemetry
     volumes, the shared diode, on its own `console_n` network (the `viewer_n` pattern), with
     `depends_on: [stage_n]`. Networks are per host, not one shared `console`: each console is
     the sole occupant of its network, matching the generator's existing pattern.
   - `stage_n` drops its console port and token.
   - Host ports are unchanged: host n's console host port remains `8092 + 10*(n-1)`, now published
     by `stage_console_n`.
   - Each `HOSTn_STAGE_CONSOLE_TOKEN`-style fallback the generator already emits moves to
     `stage_console_n`.
4. **cloudflared.**
   - Add `read_only: true`, `cap_drop: [ALL]`, `security_opt: [no-new-privileges:true]`,
     `pids_limit: 64`, `mem_limit: 256m` and `tmpfs: [/tmp]`.
   - Make the image `${CLOUDFLARED_IMAGE:-cloudflare/cloudflared:latest}`.
   - Document in `.env.example` that operators should set `CLOUDFLARED_IMAGE` to a digest-pinned
     reference.
   - Ruling: no digest is pinned in the repo, because none can be verified offline. This stays on
     the operator decision list.
   - Its networks stay `[stream]`.
5. **`scripts/verify_container.sh`.** Every check that targets the console (port 8092, token
   behaviour) targets the new service. Keep the script's single-host scope. The sites:
   `verify_container.sh:559` loops over `recorder diode sense video viewer stage` for the `/pump`
   check; the `/state` check at `:251` and the `/video` check at `:538` must include
   `stage_console`. Check `tests/test_verify_script.py` for static expectations and update them.
6. **Console links.** Search `stage/` for any page or route on the stream port that renders a
   link to the console or reads `STAGE_CONSOLE_TOKEN`. The console page's own JS reads the token
   from its URL, which is fine. Anything on the stream side must not depend on the token, which
   `stage` no longer has. Confirm that no `ConsoleHandler` route reads a refresher cache or
   `store`: `summary.cached_story` (~:525-531), `moments.given_up` (`:691`) and `summary`
   reading `store` (`:276`) are stream-side, and the review verified that `server.py:173-322`
   touches no `store`. Record the confirmation in the commit message.
7. **`scripts/overview.py`.** It reads each stage's console API through the host port. Confirm it
   still does, with the ports unchanged, and adjust only if a URL or service name changed.
8. **Tests.**
   - Update `tests/test_stage_topology.py`, `tests/test_multi_host.py`, `tests/test_stage_server.py`
     and any test asserting the stage's ports, env or networks.
   - Add assertions that:
     - no service sharing a network with cloudflared publishes or serves the console port;
     - `stage` (and every `stage_n`) carries no `STAGE_CONSOLE_TOKEN`;
     - each `stage_console*` is the sole service on its network, that network is not `stream`,
       and the service mounts nothing writable;
     - cloudflared carries the hardening keys;
     - `STAGE_ROLE` dispatch works.
   - The existing multi-host resolved-config tests that call `docker compose config` will skip
     without Docker. Do not run docker.
9. **Docs, in this task because the topology changes.**
   - In CLAUDE.md, the stage paragraph's console sentences become: each stage console runs as its
     own service (`stage_console`, `stage_console_n`) on a network of its own that cloudflared
     never joins. Keep the rest of the paragraph.
   - In the README "Streaming the stage" section and the components table: the console is a
     separate service. Also relabel the `README.md:46` mermaid stage node, which says
     `console :8092`, so the stage node no longer claims the console.
10. **Rollback** needs `docker compose up -d --remove-orphans`, or the orphaned `stage_console`
    keeps 8092 and the old `stage` cannot bind it (Deployment section). This is an operator step;
    this task only records it.

**Files:** `stage/server.py`, `docker-compose.yml`, `scripts/build_compose.py`,
`scripts/verify_container.sh`, `scripts/overview.py` (only if needed), `.env.example`, `CLAUDE.md`,
`README.md`, tests as listed.

---

### Task 12: Stage — fold the event log incrementally

Filigree: `aurora-b8ba932540`.

This task is the cut-line of group C (Global Constraints, "Groups"). The Deployment section's
open items on the live snapshot build time and `EVENTS_MAX_BYTES` against the append rate decide
whether it is needed now; if either shows the full fold is cheap today, drop it. It is one
function and independently revertible.

**Problem**
- `stage/data.py` `_event_fold` (~1032) memoizes on `(dev, ino, size, mtime_ns, ctime_ns)`.
  But `events.jsonl` is appended on every model request, so almost every 2 s poll under live
  traffic re-parses the whole file (`_parse_event_fold`, ~975), under `_event_state_lock`.
- `diag._index` and `data._count_lines` (`stage/data.py:151`) already fold incrementally from a
  saved offset.

**Required**
1. `_event_fold` keeps the parsed state and the byte offset it has consumed.
   - When the file's `(dev, ino)` is unchanged and its size has grown, parse only the appended
     bytes from the saved offset and merge them into the saved state.
   - The saved offset always sits at the end of the last **complete** line. A partial trailing
     line (no `\n` yet) is never parsed: it is held back and re-read on the next pass.
   - When `(dev, ino)` changed or the size shrank (rotation), rebuild from scratch, as today.
   - **Rotation is in place.** `proxy.rotate_if_needed` (`proxy.py:135-157`) truncates the same
     inode, so a file that shrinks and regrows past the saved offset within one 2 s poll never
     shows "size shrank". Before trusting the offset, verify the retained bytes: keep the last
     complete line (or its last 256 bytes) and compare them with the file's bytes at
     `offset - len`; on mismatch, rebuild from scratch. Keep the existing two-attempt torn-read
     loop.
   - This task introduces no `open(` in `stage/` outside Task 5's allow-list (Global Constraints,
     "Stage `open(` guard"); the fold reads through the already allow-listed `_event_lines` or
     `data._read_capped`.
2. The output of `stream_lanes` and the other consumers is identical to a full re-parse. Prove it
   with a test that appends events in several chunks (including a split line) and compares the
   incremental result against a fresh full fold. Include the case "truncate and rewrite larger
   within one pass": the file is truncated and refilled past the saved offset between two folds,
   and the incremental result still equals the full fold.
3. Add a test that instruments the parse function and asserts unchanged prefix lines are not
   re-parsed.

**Files:** `stage/data.py`, `tests/test_stage_data.py`.

---

### Task 13: The garden states the deployed `/build` capacity

Filigree: `aurora-fbe5e00f00`.

**Problem**
- `scripts/build_garden.py:~54` writes "a writable location exists at /build with 10 gib of
  capacity".
- `scripts/create_build_volume.sh` defaults `AURORA_BUILD_SIZE` to `10G`, but it only creates the
  image when it is absent and never resizes. The deployed `volumes/build.img` is 5 GiB.
- `tests/test_build_garden.py:59,183` pins the false sentence.

**Required**
1. `build_garden.py` computes the capacity in whole GiB:
   - from the size of the image file when it exists. The image path is `AURORA_BUILD_IMG` from
     the **process environment** when set, else `volumes/build.img`, exactly as
     `create_build_volume.sh` reads it; `prepare_host.sh` does not source `.env`, so `.env` is
     not consulted;
   - otherwise from the size `create_build_volume.sh` would create: `AURORA_BUILD_SIZE` from the
     process environment (parse its `G`/`M` suffix), then the script default `10G`.
   - Rounding is whole GiB by floor (`bytes // 2**30`); pin it with a `5000M`-style case
     (-> 4). The operator may rule otherwise later.

   It accepts an override for tests (a function parameter, or an env var such as
   `AURORA_GARDEN_BUILD_GIB`).
2. The sentence keeps its exact wording except the number, e.g.
   "a writable location exists at /build with 5 gib of capacity." Every other sentence in both
   documents is unchanged.
3. `create_build_volume.sh`: when the image exists and its size differs from `AURORA_BUILD_SIZE`,
   print a one-line warning naming both sizes. Do not resize; that is an operator action.
4. Tests:
   - `tests/test_build_garden.py` still pins both documents byte for byte, with the capacity
     injected (e.g. 5 and 10);
   - banned-anchor tests still pass;
   - the capacity comes from an existing image file (make a sparse file in `tmp_path`) and from the
     default. Every test injects the capacity or the image path; none exercises the uninjected
     default path, because `volumes/build.img` is absent in any worktree and present on the host,
     so that path would give different answers in the two places.
5. Do not regenerate or commit `garden_export/`. It is generated and gitignored.

**Note.** The figure is baked at `prepare_host.sh` time and lands only at a lineage boundary; it
goes stale again if the operator resizes without regenerating. This is a ledger carry-over, in
the same class as the hard-coded 8 gib and 16 gib figures.

**Files:** `scripts/build_garden.py`, `scripts/create_build_volume.sh`, `tests/test_build_garden.py`.

---

### Task 14: Stage public port — add timeouts and a connection cap; cache snapshots and blog renders

Filigree: `aurora-ceacc98b05`.

**Problem**
- `stage/server.py` serves both ports from `ThreadingHTTPServer`, with no handler timeout and no
  connection cap, while the stage's `pids_limit` is 128. Slow or idle connections can pin every
  thread.
- `/api/stream` rebuilds the full snapshot on every poll.
- `/blog` renders ten posts per request with no cache.

**Required**
1. Handlers get a socket `timeout` attribute of 10 s, on the base handler class.
2. Each server caps concurrent in-flight requests at 32. The cap must gate **thread creation**,
   not the handler, because `ThreadingHTTPServer` spawns the thread before `handle()` runs.
   - Override `process_request` on the server class to try-acquire a bounded semaphore without
     blocking. The semaphore size is a module attribute (Global Constraints).
   - On failure, write a minimal `HTTP/1.1 503` response with a short body directly to the socket
     and close it, without spawning a thread.
   - Release the semaphore **only** in an overridden `process_request_thread`'s `finally`. Never
     in `shutdown_request`: `ThreadingMixIn.process_request_thread` calls `shutdown_request` in
     its own `finally`, and the 503 fast path also reaches `shutdown_request` without having
     acquired, so `BoundedSemaphore.release` would raise `ValueError` out of the accept loop.
     Cover `handle_error` and `shutdown()` with permits held.
   - In the overridden `process_request`, wrap the thread start. If starting the thread raises
     (for example `RuntimeError: can't start new thread` under `pids_limit`), release the permit
     just acquired, then call `shutdown_request`, so a failed start never leaks a permit.
3. The `/api/stream` snapshot is cached for 1 s. Concurrent requests within the window share one
   build. Use a lock, so that only one build runs at a time.
   - **Stale-while-revalidate.** A request that finds the build lock held serves the last cached
     snapshot immediately; only the first requester builds. Otherwise waiters queue on the lock
     while holding semaphore slots, the page aborts at 4 s and re-polls every 2 s
     (`stage/pages.py:2188`), and the 32 slots fill with abandoned builds, so every viewer sees
     503. When there is no cached snapshot yet, the first request builds and later ones wait
     for that single build.
4. Rendered blog posts are cached, keyed on `(name, st_mtime_ns, st_size)` taken from the pinned
   descriptor's `fstat`, with a bounded cache of at most 64 entries. Rendering otherwise stays
   unchanged. Eviction removes the oldest insertion (`OrderedDict.popitem(last=False)`) and is
   tested.
   - Both caches read an injectable monotonic clock (Global Constraints).
   - A test fixture resets both module-level caches, because they survive monkeypatched
     `DIODE_DIR`/`TELEMETRY_DIR` between tests.
   - This task introduces no `open(` in `stage/` outside Task 5's allow-list (Global
     Constraints, "Stage `open(` guard"); the blog cache's key comes from the pinned
     descriptor, not an `os.stat` by name.
5. Tests:
   - the timeout attribute is set;
   - the 503 path: drive `process_request` with a stub socket and a full semaphore; assert the
     503 bytes are written, no thread is spawned, and no `ValueError` is raised on the subsequent
     `shutdown_request`;
   - a thread start that raises (monkeypatch the thread class's `start` to raise
     `RuntimeError`) releases the permit: the semaphore's count is back to its starting value
     and `shutdown_request` was called once;
   - two snapshot calls within 1 s build once; a request during a build with a cached snapshot
     returns the cached one without waiting;
   - a blog post re-renders after its mtime changes; the 65th entry evicts the oldest.

**Files:** `stage/server.py`, `stage/blog.py` and/or `stage/blog_page.py`, `tests/test_stage_server.py`,
`tests/test_stage_blog_page.py`.

**Note.** Task 11 already split the console into its own `stage_console` service with a
`STAGE_ROLE` switch in `main()`. Put the semaphore and timeout on the shared server and base
handler classes, so that both roles keep them.

---

### Task 15: Pin the claims that no test enforces

Filigree: `aurora-a84da58baa`.

**Required (tests only, unless a test exposes a real defect; report any defect, don't fix it)**
1. **Agent credentials.** The agent service's environment, in `docker-compose.yml` and in every
   generated override (`build_compose.build_text(n)` for n = 2..8), interpolates no credential
   variable. That means no interpolated variable whose **name** ends in `KEY`, `TOKEN`, `SECRET`
   or `PASSWORD`, matched on the name boundary (`[A-Z0-9_]*(KEY|TOKEN|SECRET|PASSWORD)(:-|}|$)`),
   as `scripts/verify_container.sh:246` does with `(KEY|TOKEN|SECRET|PASSWORD)=`. A substring
   match fails on day one: the baseline agent env has
   `CONTEXT_WINDOW_TOKENS: ${CONTEXT_WINDOW_TOKENS:-120000}` and
   `${CONTEXT_WINDOW_EVICTION_TOKENS:-}` (`docker-compose.yml:81-82`), and
   `build_compose._agent()` emits `HOSTn_CONTEXT_WINDOW_TOKENS`. `OPENROUTER_API_KEY` equals
   exactly `"sk-dummy"`.
2. **COPY allow-list.**
   - The `Dockerfile`'s `COPY … /opt/agent/` line names exactly the current file list. Read it from
     the Dockerfile at HEAD of this branch, and pin it as a literal list in the test with a comment
     that changes need a CLAUDE.md invariant-4 review.
   - There is no other `COPY` into `/opt/agent`.
   - `.dockerignore` contains entries excluding `README.md`, `CLAUDE.md`, `docs`, `tests` and
     `books/.gitkeep`. Read the current file to get the exact pattern forms.
3. **`/state` privacy.** Loop over every service in `docker-compose.yml`, and every service in
   `build_text(3)`, and assert that only `agent` mounts the `state` volume. Follow the parsing
   approach `tests/test_video_containment.py` uses.
4. **Recorder field sets.** Pin `recorder_streams.COMPOSED_FIELDS` and the budget-field tuple
   exactly, as literal sets. Add a compose test showing that `temperature` and `top_p` declared
   values replace the request's values.
5. **Generated services.** Every generated service in `build_text(n)`, for n = 2 and n = 8, carries
   `pids_limit` and `mem_limit`. Host 1's `/work` tmpfs entry is still present on the agent service
   after the override's `/workN` additions. Check the override text: the agent patch must not
   replace the base tmpfs list. Compose merges `tmpfs` lists, so assert the override uses the
   mergeable form, or document what you find.
6. **Voice.** Extend the authorial-voice check in `tests/test_cleanliness.py` to parameter
   descriptions in the generated tool schemas (`agent.tools.schemas`) and to the literal tombstone
   and error strings in `chassis.py`. Use the same token list.
7. **Deferral.** In `tests/test_diode.py`, schedule a gated command with `later`, close the gate
   (unset its console variable), let it come due, and assert that it is refused at delivery and
   that no request helper is called.

**Files:** `tests/test_agent_credentials.py` (new), `tests/test_multi_host.py`,
`tests/test_persistent_state.py`, `tests/test_recorder_streams.py`, `tests/test_cleanliness.py`,
`tests/test_diode.py`.

---

### Task 16: Bring README, compose comments, `.env.example` and CLAUDE.md in line with the code

Filigree: `aurora-c6f5c875b0`.

**Required.** Make only factual corrections. Do **not** change any invariant's meaning or add new
rules; invariant revisions are operator decisions. This task runs last and preserves Task 11's
text verbatim wherever the two touch the same sentence.

**README.md**
- "The agent's world" says "exactly seven tools … `read_file`, `write_file`, `validate`, `migrate`,
  `done`, `reset`, `list_dir`". Correct it to eight, adding `compact`.
- In the mermaid diagram, relabel `model(["OpenRouter — the model"])` to say the configured
  upstream, e.g. `model(["the model — operator-configured upstream"])`. Fix the recorder table row
  similarly.
- In the same diagram, the stage node at `README.md:46` says `console :8092`. If Task 11 did not
  already relabel it, do so here, consistent with Task 11's wording (the console is a separate
  service). If Task 11 did, leave its text as it is.
- Add brief component rows for video (`video.py`), sense (`sense.py`), `/books`, multi-host
  (`AURORA_HOSTS`, `scripts/build_compose.py`) and `scripts/overview.py`. Keep them factual, in the
  existing table's tone, using CLAUDE.md as the source.
- The Quick start says "the preallocated 5 GiB `/build` image". Correct it to state that the size
  is `AURORA_BUILD_SIZE` (default 10 GiB), consistent with Task 13.

**docker-compose.yml**
- Delete the stale comment at lines ~28-30 ("Declared streams always forward to OpenRouter with
  OPENROUTER_API_KEY; only core.sock follows LLM_BASE_URL"). It contradicts the `STREAM_BASE_URL`
  comment below it.
- Fix the same contradiction in `.env.example` around lines 12-14, if present.

**CLAUDE.md (factual corrections only)**
- **Pump.** Invariant 3 and invariant 5 say the pump "reads one file — `/pump/entries.json`" and
  "The pump reads only `/pump/entries.json`". Amend both to say it also reads its own
  `/pump/state.json`, which it writes, and uses its records to stop orphaned processes. Keep the
  rest.
- **overview.py.** The Development section says it "holds no credential". Correct it: it reads
  `.env` on the host and uses `STAGE_SUMMARY_API_KEY` with `STAGE_SUMMARY_BASE_URL`, or else
  `LLM_API_KEY` with `LLM_BASE_URL`, as a pair after Task 8. It writes nothing the agent can read.
- **Upstream pairs (Task 7).** In invariant 3's upstream paragraph, add one factual sentence:
  each further host's recorder resolves `HOST_LLM_*` and `HOST_STREAM_*` as a pair. A host URL
  selects the host pair, and its key may be empty, which sends no real key. A host key without a
  host URL is ignored.
- **Multi-host paragraph.**
  - Name the per-host console split from Task 11: each further host gets `stage_console_n` on a
    `console_n` network of its own (like `viewer_n`), and cloudflared joins none of them.
  - Add one factual sentence: any host can connect to any host's `core.sock` and rewrite any
    `/llm/consoleN`, because all hosts share one container.
  - Replace "under the same operator-side ceilings" with wording that admits that the `HOSTn_STREAM_*`
    ceilings can differ per host.
  - The console sentence Task 11 wrote (each stage console as its own service on a per-host
    console network that cloudflared never joins) is preserved verbatim.
- **Video.** Narrow "the service prunes `output/` and `stills/` on every cycle whatever the agent
  does, so the volume cannot grow without bound" to what Task 4 implements: those two directories
  are pruned, and the `/video` root is the agent's own space and is not pruned.
- **Sense.** Add one sentence: the sense service hands its resolved manifest to ffmpeg under the
  same protocol allow-list, without host validation, because its feed ids are operator-set.
- **Overview prompt.** Confirm that Task 8 removed the hard-coded "Four". Nothing to do here if so.

Run the full suite at the end. Some tests pin CLAUDE.md or README text.

**Files:** `README.md`, `docker-compose.yml`, `.env.example`, `CLAUDE.md`.
