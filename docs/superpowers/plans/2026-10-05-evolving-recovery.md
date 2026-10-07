# Evolving recovery and bounded commands

This change applies at the next build only. No live runtime, image, process, or tag is changed.

## Existing boundaries

The image's initial Git repository is copied into each host's writable work tmpfs.
`migrate()` execs edited code and preserves the saved conversation. Chassis consumes a
saved conversation automatically. Ordinary exit 0 resumes it. `done()` (42) and harness
termination (43) begin a new incarnation; environment exit 44 pauses with session intact.
The previous reset tool copied a duplicate agent file, while watchdog recovery ignored
Git failures. Container reseeding loses mutable runtime tags and local recovery metadata.

## Implementation

- Bootstrap independently movable baseline and rescue tags at the initial commit; support
  absent-by-default experimental as elective full reset selection.
- BROKEN-CODE/MIGRATION recovery: full baseline/same incarnation, baseline/new incarnation,
  rescue/new incarnation, existing image backstop. Experimental does not enter this ladder.
- Persist recovery phase and failed commit identities in Git metadata; checked bounded Git
  commands, no cleaning after reset failure, and bounded diagnostics surviving rollback.
- Record failure, restored commit, and preserved/fresh incarnation in a delivered note.
- Remove agent_stock.py and all active dependencies. Export baseline display reference through
  telemetry without exporting Git metadata; it is display data, never a recovery source.
- Enforce a separate 120-second wall deadline on ordinary `subprocess.run` calls during inline
  chassis tool dispatch, and expose a shared bounded runner. Preserve inline Python state and
  complete successful captures with temporary spooling. No automatic timeout retry or recovery.
  Direct `Popen`, preexisting `run` aliases, `os.system`, Python sleeps, background threads, and
  detached sessions remain outside this scoped cap; this is an ordinary-command boundary,
  not universal process containment. Timeout stops the owned command process group and reports
  observed status without asserting every descendant stopped.

## Acceptance

Focused tests cover exact ladder, failed/missing refs and Git timeouts, sticky fallback across
reload/done, independently moved tags, elective experimental, environment pause, evidence,
session boundaries, and bounded command output/descendants including an eight-hour sleep
with a short injected deadline. Then run the full host suite and Ruff. Container verifier
source is updated where required; Docker build/verifier execution is intentionally deferred
because the user prohibited builds and restarts in this task.
