# Codex accounting correction

The offline review of checkpoint `51544c1` found that generic recorder HTTP-error
handling refunded usage to zero even when Codex inference could have started.
The CLI collector also accepted successful output without valid usage.

The correction makes pre-execution refusal explicit on the private bridge hop.
Backend errors default to uncertain. Only validation/capacity/hold refusals before
dispatch and a failed `Popen` can claim execution did not start. The recorder
consumes an exact, single private response marker; it never trusts caller headers
or exposes this marker to the agent. Other HTTP failures retain reservations.
Failure after spawn, cleanup uncertainty and missing/invalid usage hold further
CLI execution. Exact nonnegative integer input/output counts are required;
optional cached input counts must be integers between zero and input. Valid zero
usage succeeds. Malformed role and forced-tool names reject before execution
without poisoning healthy service.

Unresolved Codex reservations now survive clock-hour resets, rolling expiry and
stream deletion/redeclaration. Late known usage is charged in the settlement hour
and rolling window; settled usage still expires. Non-Codex window behavior remains
unchanged. Pending usage has no misleading next-available countdown.

## Independent reviews

`/root/security_review` independently reproduced the original malformed-request
false hold and confirmed its repair. It approved the final accounting checkpoint:
98 accounting/reservation tests passed in 8.19 seconds, using fake CLI responses
and local Unix sockets. No remaining must-fix issue was found within this scope.

`/root/architecture_review` authored integration regressions, then reviewed root's
production changes. It found and confirmed the repair of a cleanup path where
subsequent proven refusals returned unanswered cancellation instead of a held 503.
Its review found no remaining production must-fix. Root's final affected suite
passed 400 tests in 56.96 seconds after updating the changed status expectation.

Cases include streaming/nonstreaming early and heartbeat-started failures, invalid
finals, native activity, output floods, timeout, cleanup uncertainty, unexpected
post-dispatch exceptions, missing/invalid/zero usage, duplicate completion,
pre-execution validation/capacity/spawn refusals, healthy recovery, marker spoofing,
hour rollover, redeclaration, concurrent tickets and late settlement.

## Validation and limitations

Final full host suite: **3,848 passed in 318.39 seconds** with
`PYTHONDONTWRITEBYTECODE=1 /home/john/aurora/.venv/bin/python -m pytest -q
-p no:cacheprovider --ignore=tests/test_container_smoke.py`. Ruff check over the
fork and format check of all eight changed Python files passed.

Both bridge and recorder images built. The actual pinned CLI passed all six
synthetic text/function cases on the host and inside the read-only,
network-disabled bridge image with no auth/workspace mounts. Updated evidence
hashes match production source. One/30-host Compose resolution confirms disabled
live execution, networkless agents, blank recorder provider keys, private recorder
IPC and auth mounted only into the bridge. Recorder-image source hashes match the
fork and all four fd core files remain identical to original Aurora.

The full stack container verifier was not rerun: it starts agent containers and
this correction explicitly prohibits agent launch. Its earlier synthetic-corpus
result remains historical evidence for the preceding checkpoint. This correction
used host boundary tests, image checks and the no-network CLI probe instead.

These controls provide conservative accounting and admission pacing, not a hard
output-token or cost cap. Recorder ledgers and bridge holds remain volatile; a
restart clears them. Pools remain per recorder and exclude core traffic. Concurrent
inference, provider retries, reasoning accounting and real account usage remain
unverified. Killing a local CLI is not proof remote inference or billing ceased.
Durable account-wide accounting and cumulative run limits are unimplemented.
Live agent launch remains blocked pending an operator decision accepting these
limits or a separately reviewed durable run policy. No credential/auth changes,
live model calls or agents were launched for this correction.
