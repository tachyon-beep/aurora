# Offline checkpoint validation

The source fork was tested with Python 3.13.15 using the original installation's
test interpreter, without modifying that installation or the original source.
No authentication, saved credentials or external inference was used.

- `/home/john/aurora/.venv/bin/python -m pytest -q --ignore=tests/test_container_smoke.py`:
  **3,750 passed in 358.94 seconds** after the configuration and seed fixes.
- `/home/john/aurora/.venv/bin/ruff check .`: passed.
- Focused fd/CLI regressions: 448 passed; the independent security reviewer also
  reran the backend and bridge subset, 36 passed in 6.08 seconds. Configuration
  and console-seed regressions after the final fix: 32 passed.
- `docker build -f Dockerfile.codex -t aurora-prime-codex:0.160.1 .`: passed.
- The actual pinned CLI ran in that read-only image with `--network none`, no
  auth/workspace mount, dropped capabilities, no-new-privileges and bounded
  resources. All six text/function-data cases passed, with empty native tools,
  structured output, correct usage mapping and empty process custody.
- Docker Compose resolved one- and 30-host configurations. The agent retains
  `network_mode: none`; authentication is mounted only into the singleton bridge;
  all recorders use its private Unix socket with blank provider-key environment.
  Empty and missing stream allow-lists were also resolved and remained empty.
- Independent architecture and security reviews approved the local checkpoint.
  The production hashes still match the retained real-CLI evidence.

`sh scripts/verify_container.sh` passed all container checks in a separate source
copy with independently built vendor dependencies, an isolated two-host stack,
fake model upstreams and explicitly synthetic numeric corpus fixtures. Its first
fresh-source attempt stopped at the missing reference corpus. The successful
fixture run tests read-only mounts, service boundaries, fd round trips, stream
budgets, recovery, recreation, SSRF refusal, speech/stage gates and invalid-mount
refusal; it does not establish that real reference data is ready. The stock
incremental-stream check skipped because the recovery phase had emptied the
declared stream console; the adapter's buffered SSE and usage are covered by its
focused regressions. Metadata-only containment evidence is retained beside this
document. Verification containers and their scratch mounts were removed.

`agent.py`, `chassis.py`, `entrypoint.sh` and `watchdog.py` remain byte-identical to
the original source. All recorded original-source hashes still match. No `.env`,
operator `prime.env`, auth directory or private IPC directory was created.
Generated dependency-lockfile drift was discarded; no dependency upgrade is part
of this change. Original Git history, local config, private documents, raw
transcripts and runtime volumes are excluded from the retained source fork.

Live execution remains disabled. John must authenticate the separate account
before a controlled live smoke; account model access, credential refresh and real
capacity have not been tested. Buffered SSE and the CLI parameter subset are
documented in `PRIME.md`. The default is one worker and one host; support for 30
workers is a bounded capacity setting, not evidence of sustainable real throughput.

The subsequent accounting correction is documented in
`2026-10-08-codex-accounting-review.md` and its metadata-only evidence. Its final
full host suite passed 3,848 tests in 318.39 seconds, with 400 focused tests and
98 independent security-review tests also passing. Both images built and the
six-case real-CLI probes passed on host and inside the network-disabled bridge
image against fake Responses providers. The correction preserves uncertain
reservations and validates usage; it adds no hard output or account spend cap.
Live agent launch remains blocked by the documented operator limits decision or
a separately reviewed durable run policy. The earlier full stack containment
result above is historical; it was not rerun because agent launch is prohibited
for this correction.
