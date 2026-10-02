# Review fixes — implementation plan (2026-10-03)

Source: `docs/code-review-2026-10-03.md` (in the main checkout, untracked) and the filigree issues
labelled `source:review-20261003`. There is no separate spec: the binding authority is
`CLAUDE.md`'s invariants, and each issue's text where CLAUDE.md is silent.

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

**Hostile-input contract.** This is the common contract for every reader of an agent-writable
file.
- Open with `os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)`.
- `fstat` the descriptor and require `stat.S_ISREG`.
- Read at most `cap + 1` bytes and refuse when larger.
- Parse JSON with `parse_constant` rejecting `Infinity`, `-Infinity` and `NaN`.
- Treat `ValueError`, `RecursionError`, `OverflowError`, `UnicodeDecodeError` and `OSError` as
  "unreadable", which degrades to the documented fallback and never raises.
- Every numeric coercion of agent JSON (`int()`, `float()`) must also handle `OverflowError` and
  non-finite floats.
- Each service's poll cycle has a fault barrier: `try/except Exception` around the whole cycle,
  which logs one line to stderr and sleeps. A cycle fault never ends the process.

**Commits**
- Commit messages are factual and benign. Describe the change plainly, with no game or task
  framing.
- End every commit message with the line
  `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.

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
2. `recorder_streams.load_console` follows the hostile-input contract. It keeps its current return
   shape `(declarations, enabled, error)`, and for every hostile case it returns its existing
   factual error strings rather than raising. A symlink is refused, just as a non-regular file is.
3. `proxy.main`: wrap each `poll_once` call in `try/except Exception`. On a fault, log one line to
   stderr, keep the current stream set, and continue. A poll fault must never end the process
   that serves `core.sock`.
4. Tests:
   - Every hostile case against `load_console`: no raise, existing set kept.
   - A poll fault (monkeypatch `recorder_streams.load_console` to raise) leaves `main`'s loop
     running. Test the loop body, or factor out a `poll_safely` helper and test that.
   - The FIFO case returns promptly. Assert it completes under 1 s.

**Files:** `recorder_streams.py`, `proxy.py`, `tests/hostile_inputs.py`,
`tests/test_recorder_streams.py`, `tests/test_unix_listener.py` (or a new
`tests/test_recorder_console_hostile.py`).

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

**Required**
1. `load_console`, `consume_batch` and `load_pending` follow the hostile-input contract. Use a
   1 MiB console cap: a batch can legitimately carry several `post` commands at
   `POST_TEXT_CAP` (20,000 characters each). Keep `PENDING_FILE_MAX_BYTES`
   for pending.
2. `fetch_limit` returns the default for any value that is non-integral, non-finite or overflowing.
   `due_pending` drops an item whose `due` is not a finite number, as it already drops malformed
   ones. Find every other `int()`/`float()` applied to agent JSON in `diode.py` (`grep -n "int(\|float("`)
   and give each the same treatment.
3. **Single read-and-clear.**
   - `consume_batch()` returns the normalised `(commands, variables)` it cleared, and `run_diode`
     uses that return value. There is exactly one read of `console.json` per cycle.
   - If `load_console` then has no production caller, remove it and fold its tests into
     `consume_batch`'s, or keep it as the shared normaliser that `consume_batch` calls. Do not leave
     dead code.
   - Preserve the existing behaviour of keeping `variables` when clearing `commands`.
4. Wrap each `run_diode` cycle in a fault barrier (see Global Constraints). The sleep happens even
   after a fault.
5. `write_state` writes atomically through the existing `_replace_json`, or the same mkstemp and
   `os.replace` pattern.
6. **The ceiling stays process-local.** That is a ruling: counters must never live on the
   agent-writable `/diode` volume, and CLAUDE.md forbids reading published state back. The fix is
   that no agent-written input can crash the process. Add one test that runs several `run_diode`
   cycles (stub `time.sleep` to stop after N cycles, and stub every request helper) with each
   hostile case in turn. Assert that no exception escapes, and that a valid batch written next is
   still executed.
7. The hidden-command regression test (`test_hidden_commands_emit_text_and_never_touch_the_network`
   or its neighbour) also dispatches each hidden command **with** a representative argument, so
   `echo <text>` exercises `save_pending`.
8. Tests for each hostile case against `consume_batch` and `load_pending`, against `fetch_limit`
   with `Infinity`, `-1e999`, `10**400`, `"abc"` and `true`, and against `due_pending` with a
   non-finite or huge `due`.

**Files:** `diode.py`, `tests/test_diode.py`. Reuse `tests/hostile_inputs.py` from Task 1.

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

**Required**
1. Both readers follow the hostile-input contract.
   - `load_entries` keeps `ENTRIES_MAX_BYTES` and returns its existing `(None, "<factual reason>")`
     shapes.
   - `read_state` returns `{}` on any hostile case. Its cap may be generous (1 MiB); the pump
     writes this file itself.
2. Whatever `prepare()` reads cannot raise at startup on a hostile `state.json`.
3. Tests: every case from `tests/hostile_inputs.py` against both readers. A `Pump` constructed and
   prepared over a hostile `state.json` starts.

**Files:** `pump.py`, `tests/test_pump.py`.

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
1. `_read_console` follows the hostile-input contract, with a 64 KiB cap. It keeps its existing
   tolerance for `RecursionError` and returns `{}` for every hostile case.
2. **Batch cap.**
   - Run at most `MAX_COMMANDS_PER_CYCLE = 32` commands per cycle.
   - When a batch is longer, run the first 32 and write one factual output line through the
     existing `write_output`, e.g. `"only the first 32 commands of a batch are run"`. Keep it bland,
     with no voice.
   - The rest are dropped, because the batch is cleared as today.
3. **stdout cap.**
   - `run_binary` reads stdout incrementally up to `MAX_STDOUT_BYTES = 32 * 1024 * 1024`.
   - On exceeding it, kill the process group (reuse the existing kill path) and return the same
     failure shape a timeout returns.
   - stderr stays discarded.
4. **Stills.**
   - ffmpeg and the re-encode work in a private temporary directory under `/tmp`
     (`tempfile.mkdtemp`). The video service already has `tmpfs: [/tmp]` under `read_only`. Use the module's existing temp-dir conventions if it has them.
   - The finished file is then copied into `stills/` via `tempfile.mkstemp(dir=stills_dir)` and
     `os.replace` to the final name.
   - No path inside the agent-writable volume is opened by name for writing or for re-encoding.
5. **Service directories.** At the start of each cycle, if `output/` or `stills/` is a symlink or
   not a directory, remove that entry (unlink a link or file; never follow it) and recreate the
   directory.
6. **Pruning.**
   - `prune_tree` also removes entries inside `output/` and `stills/` whose names or types the
     service never writes (directories, symlinks, other extensions), without following links.
   - Do not prune the `/video` root: it is the agent's own space. Task 16 narrows CLAUDE.md's claim
     accordingly.
7. Wrap the poll cycle in a fault barrier if it is not already wrapped.
8. Tests for each item, using `tests/hostile_inputs.py` for item 1. Stub every subprocess and
   network call.

**Files:** `video.py`, `tests/test_video.py`, `tests/test_video_containment.py`.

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
3. `os.stat`-by-name calls that only key a memo or report an mtime (e.g. `_tombstone_epoch`) may
   stay. The 2026-08-17 audit ruled those acceptable, because they expose at most a size or mtime.
4. **Regression guard.** Add a test that parses every `stage/*.py` module with `ast` and fails if
   any call to the builtin `open(` or `io.open(`, or any `.open(`, `.read_text(` or `.read_bytes(`
   attribute call (pathlib), appears outside an explicit allow-list:
   - `data.py`'s helpers, which implement the pinned open;
   - `store.py`, which writes the stage-only `stage_state` volume.

   Put the allow-list in the test with a one-line reason per entry.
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
1. Both seeding commands become best-effort. Append `2>/dev/null || true`, matching the file's
   other fallible steps. An unseeded console leaves streams off, which the recorder already handles.
2. Change nothing else in the file.
3. Add a test, next to the existing entrypoint tests in `tests/test_llm_console_seed.py` or
   `tests/test_startup.py`, that asserts every `cp` seeding a console in `entrypoint.sh` is guarded
   with `|| true`.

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
   - `proxy.main()`'s startup check (it exits unless `LLM_BASE_URL` or `OPENROUTER_API_KEY` is
     set) also accepts a non-empty `HOST_LLM_BASE_URL`, so a recorder configured only through the
     host pair starts.
3. **Tests.**
   - Update `tests/test_upstream_selection.py` and `tests/test_multi_host.py`, including the test
     around line 895 that says "the key travels with the upstream".
   - Cover: a host URL with a host key; a host URL with no host key (empty key, **never** the
     global); no host URL (the global pair); a host key without a host URL (ignored).
   - Keep the guarantee that a declared stream never carries the core key and vice versa.
4. **`.env.example`.**
   - Document `HOSTn_LLM_BASE_URL`/`HOSTn_LLM_API_KEY` and `HOSTn_STREAM_BASE_URL`/
     `HOSTn_STREAM_API_KEY` as pairs ("set both, or neither; a host URL without a host key sends no
     key").
   - Document `HOSTn_STREAM_UPSTREAM_URL` as test-only.
   - Next to `STREAM_TOKEN_GLOBAL_HOURLY_MAX`, state that the pool is per recorder, so the
     aggregate at N hosts is N times this value.

**Files:** `scripts/build_compose.py`, `proxy.py`, `.env.example`, `tests/test_upstream_selection.py`,
`tests/test_multi_host.py`.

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
   configured port), with 421 or 403 and a short body.
2. Forced regeneration becomes `POST /api/commentary/refresh`, with a same-origin check: `Origin`
   absent, or equal to `http://127.0.0.1:<port>` or `http://localhost:<port>`.
   - Forced refreshes are rate-limited to one per 60 s; return 429 otherwise.
   - `GET /api/commentary` only reads the cached commentary.
   - Update the page's JS accordingly.
3. Model calls use an opener that refuses redirects. Reuse the pattern of `stage/llm.py`'s no-redirect
   handler by copying it; overview.py is a host-side script and must not import from `stage/`
   unless it already does.
4. `summary_endpoint()` resolves the pair: when `STAGE_SUMMARY_BASE_URL` is set, use it with
   `STAGE_SUMMARY_API_KEY` (which may be empty); otherwise use `LLM_BASE_URL` with `LLM_API_KEY`.
   The model fallback is unchanged.
5. The commentator prompt names the actual host count instead of "Four".
6. Add `tests/test_overview.py`, which does not exist yet, covering items 1-5. Use the handler
   class directly or `http.server` on an ephemeral loopback port, with the model call stubbed.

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
   - relay the body only when it parses as JSON. In that case relay the parsed object
     re-serialised, so the chassis's classification of 402 and exhaustion phrases (`chassis.py`
     `EXHAUSTION_PHRASES`, `classify_error`) still sees the upstream's error message;
   - otherwise relay `{"error": {"message": "upstream error", "code": <status>}}`.

   Confirm by test that a 402 body and an exhaustion-phrase body still classify as transient
   through `chassis.classify_error`. That classification is load-bearing.
2. **On any other exception:** log `repr(e)` to stderr and return the fixed body
   `{"error": {"message": "proxy error"}}` with the existing status. No exception text reaches the
   agent or the transcript.
3. **Forwarding opener.** It refuses redirects: a 3xx is returned to the agent as an error, under
   the rule in item 1. Add a test with a stubbed redirecting upstream.
4. Headers are still never logged. Bodies are logged as today.
5. For operator diagnostics, log the original upstream error **body** (never headers), capped at
   4 KiB, to stderr whenever a sanitised error is returned to the agent.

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
   - a FIFO, and a bound unix socket (`socket.AF_UNIX`, bound to a short path under `tmp_path`),
     in the source tree no longer stop the mirror;
   - regular files beside them are mirrored;
   - the special file is absent from the mirror.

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
     `python -m stage.server` behaves as today.
   - `stream` serves only `STREAM_PORT` and starts the background refreshers.
   - `console` serves only `CONSOLE_PORT` and starts no refreshers. The console needs no summary
     key.
   - Unknown values fall back to `both`, with one stderr line.
2. **`docker-compose.yml`.**
   - **`stage`:**
     - sets `STAGE_ROLE: stream`;
     - drops the 8092 port mapping and `STAGE_CONSOLE_TOKEN`;
     - stays on `[stream]`.
   - **New `stage_console`:**
     - `image: aurora-stage`; no `build`, since `stage` builds it;
     - `STAGE_ROLE: console`, `STAGE_CONSOLE_TOKEN`, and the same `TRANSCRIPT_DIR`, `DIODE_DIR`,
       `TELEMETRY_DIR` (and `SENSE_DIR` if the console reads it) env and the same read-only volume
       mounts the console needs;
     - no `stage_state`, no summary or analysis keys;
     - port `127.0.0.1:${STAGE_CONSOLE_PORT:-8092}:8092`;
     - `networks: [console]`;
     - the same hardening block as `stage`: `read_only`, `tmpfs /tmp`, `cap_drop: [ALL]`,
       `security_opt: [no-new-privileges:true]`, `pids_limit`, `mem_limit` (copy its values),
       and the same restart policy;
     - `depends_on` only if `stage` has one that applies.
   - **New network** `console: {}`, which cloudflared never joins.
3. **`scripts/build_compose.py`.**
   - Each further host gets `stage_console_n`: the same shape, its own transcripts and telemetry
     volumes, the shared diode, on the shared `console` network.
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
   behaviour) targets the new service. Keep the script's single-host scope. Check
   `tests/test_verify_script.py` for static expectations and update them.
6. **Console links.** Search `stage/` for any page or route on the stream port that renders a
   link to the console or reads `STAGE_CONSOLE_TOKEN`. The console page's own JS reads the token
   from its URL, which is fine. Anything on the stream side must not depend on the token, which
   `stage` no longer has.
7. **`scripts/overview.py`.** It reads each stage's console API through the host port. Confirm it
   still does, with the ports unchanged, and adjust only if a URL or service name changed.
8. **Tests.**
   - Update `tests/test_stage_topology.py`, `tests/test_multi_host.py`, `tests/test_stage_server.py`
     and any test asserting the stage's ports, env or networks.
   - Add assertions that:
     - no service sharing a network with cloudflared publishes or serves the console port;
     - `stage` (and every `stage_n`) carries no `STAGE_CONSOLE_TOKEN`;
     - `stage_console` (and every `stage_console_n`) is on `console` only and mounts nothing
       writable;
     - cloudflared carries the hardening keys;
     - `STAGE_ROLE` dispatch works.
   - The existing multi-host resolved-config tests that call `docker compose config` will skip
     without Docker. Do not run docker.
9. **Docs, in this task because the topology changes.**
   - In CLAUDE.md, the stage paragraph's console sentences: the console runs as `stage_console` on
     its own `console` network, which cloudflared never joins. Keep the rest of the paragraph.
   - In the README "Streaming the stage" section and the components table: the console is a
     separate service.

**Files:** `stage/server.py`, `docker-compose.yml`, `scripts/build_compose.py`,
`scripts/verify_container.sh`, `scripts/overview.py` (only if needed), `.env.example`, `CLAUDE.md`,
`README.md`, tests as listed.

---

### Task 12: Stage — fold the event log incrementally

Filigree: `aurora-b8ba932540`.

**Problem**
- `stage/data.py` `_event_fold` (~1032) memoizes on `(dev, ino, size, mtime_ns, ctime_ns)`.
  But `events.jsonl` is appended on every model request, so almost every 2 s poll under live
  traffic re-parses the whole file (`_parse_event_fold`, ~975), under `_event_state_lock`.
- `diag._index` and `_count_lines` already fold incrementally from a saved offset.

**Required**
1. `_event_fold` keeps the parsed state and the byte offset it has consumed.
   - When the file's `(dev, ino)` is unchanged and its size has grown, parse only the appended
     bytes from the saved offset and merge them into the saved state.
   - The saved offset always sits at the end of the last **complete** line. A partial trailing
     line (no `\n` yet) is never parsed: it is held back and re-read on the next pass.
   - When `(dev, ino)` changed or the size shrank (rotation), rebuild from scratch, as today.
2. The output of `stream_lanes` and the other consumers is identical to a full re-parse. Prove it
   with a test that appends events in several chunks (including a split line) and compares the
   incremental result against a fresh full fold.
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
   - from the size of `volumes/build.img` when it exists;
   - otherwise from the size `create_build_volume.sh` would create (`AURORA_BUILD_SIZE`, default
     `10G`; parse its `G`/`M` suffix, or read it the way `build_console_seed.py` reads `.env`
     values, falling back to the script default).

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
     default.
5. Do not regenerate or commit `garden_export/`. It is generated and gitignored.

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
     blocking.
   - On failure, write a minimal `HTTP/1.1 503` response with a short body directly to the socket
     and close it, without spawning a thread.
   - Release the semaphore when the request thread finishes (`process_request_thread` /
     `shutdown_request`).
3. The `/api/stream` snapshot is cached for 1 s. Concurrent requests within the window share one
   build. Use a lock, so that only one build runs at a time.
4. Rendered blog posts are cached, keyed on `(name, st_mtime_ns, st_size)` taken from the pinned
   descriptor, with a bounded cache of at most 64 entries. Rendering otherwise stays unchanged.
5. Tests:
   - the timeout attribute is set;
   - a 33rd concurrent request gets 503 (simulate with the semaphore directly if real concurrency
     is flaky);
   - two snapshot calls within 1 s build once;
   - a blog post re-renders after its mtime changes.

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
   variable. That means no value containing `${…KEY`, `${…TOKEN`, `${…SECRET` or `${…PASSWORD`.
   `OPENROUTER_API_KEY` equals exactly `"sk-dummy"`.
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
rules; invariant revisions are operator decisions.

**README.md**
- "The agent's world" says "exactly seven tools … `read_file`, `write_file`, `validate`, `migrate`,
  `done`, `reset`, `list_dir`". Correct it to eight, adding `compact`.
- In the mermaid diagram, relabel `model(["OpenRouter — the model"])` to say the configured
  upstream, e.g. `model(["the model — operator-configured upstream"])`. Fix the recorder table row
  similarly.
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
- **Multi-host paragraph.**
  - Add one factual sentence: any host can connect to any host's `core.sock` and rewrite any
    `/llm/consoleN`, because all hosts share one container.
  - Replace "under the same operator-side ceilings" with wording that admits that the `HOSTn_STREAM_*`
    ceilings can differ per host.
- **Video.** Narrow "the service prunes `output/` and `stills/` on every cycle whatever the agent
  does, so the volume cannot grow without bound" to what Task 4 implements: those two directories
  are pruned, and the `/video` root is the agent's own space and is not pruned.
- **Sense.** Add one sentence: the sense service hands its resolved manifest to ffmpeg under the
  same protocol allow-list, without host validation, because its feed ids are operator-set.
- **Overview prompt.** Confirm that Task 8 removed the hard-coded "Four". Nothing to do here if so.

Run the full suite at the end. Some tests pin CLAUDE.md or README text.

**Files:** `README.md`, `docker-compose.yml`, `.env.example`, `CLAUDE.md`.
