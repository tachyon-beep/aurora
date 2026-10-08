# aurora_prime checkpoint

This fork keeps Aurora's networkless agent, read-only `/llm/sock` mount,
`POST /api/v1/chat/completions` endpoint, chassis function execution, recorder
transcripts and shared workshop. The recorder sends requests to a private Unix
socket owned by a separate Codex bridge. Only that bridge has network egress and
its own `/codex-auth` mount. No original authentication, runtime state, transcript,
volume or Git history was copied. `SOURCE_SNAPSHOT.json` records current source
hashes; it includes tracked working changes, rather than assuming a backup branch
was current. The baseline and checkpoint remain in this fork's fresh Git history.

No API key is used. John has confirmed the usage credits; this checkpoint does
not verify billing or perform any authenticated request. John will authenticate
his separate account before any live run. The main account and its `CODEX_HOME`
are never mounted or changed. The bridge defaults to `CODEX_LIVE_ENABLE=0` and
does not restart automatically.

## Interface and limits

The wire shape remains OpenAI-compatible. Each supplied conversation becomes a
fresh ephemeral CLI request; Aurora's supplied history remains its source of
conversation state. Aurora function schemas and results are prompt data. The
validated final response describes functions for the existing chassis to execute
inside the agent container. The Codex worker cannot execute those functions.

The supported subset is text messages, function tools, tool choice, one choice,
parallel-function selection, streaming and reasoning effort `low/medium/high`.
Vision, temperature, top-p, seed, output-token caps and other unsupported fields
return 400 before spawning. Unsupported stream declarations are refused early.
`exec` does not provide an established hard output-token/billing ceiling; byte,
CPU, memory and wall-clock limits are resource controls. Admission token budgets
are retained, and validated CLI usage replaces reservations. Missing or invalid
usage fails the completion and holds subsequent execution. Only a refusal proven
to precede execution refunds a reservation; an HTTP error alone proves nothing.
Unresolved declared-stream reservations survive hourly and rolling-window expiry,
including deletion and redeclaration. Late known usage is charged in the hour
and rolling window of settlement. Successfully settled usage still ages out.

Accounting and operator holds remain in memory: restarting a recorder resets its
ledger and restarting the bridge clears its hold. Pools remain per recorder;
`core.sock` has no token budget. Other already-running requests may incur usage
after a hold is raised, and killing the local CLI does not establish that remote
generation or billing stopped. Context clipping, 1,000 turns per incarnation,
watchdog restarts and caller/provider retries supply no cumulative account or run
spend ceiling. A durable account-wide ledger and an explicit run policy are not
implemented. **Live agent launch remains blocked pending an operator decision on
these limits or a separately reviewed durable run policy.** No hard output-cost
cap is claimed.

Streaming emits pending comments, followed by buffered SSE after the complete
assistant response has been validated. It does not provide token-by-token
generation. Failures after streaming begins emit an error and terminate without
a successful finish. Cancellation, timeout, oversized/invalid output and shutdown
terminate and reap the worker process group. Container `init` and PID/memory/CPU
cgroups provide the additional boundary for descendants. An uncertain outcome
puts new invocations on operator hold, including otherwise automatic caller
retries. Explicit bridge restart is required after inspection. Built-in provider
retry policy is not claimed to be zero; unbounded CLI retries are disabled.

Codex is pinned to `0.160.1` and its prepared binary hash is recorded in
`CODEX_RUNTIME.json`. A committed three-model catalogue disables shell execution,
patching and experimental native tools. Explicit feature overrides disable apps,
MCP configuration, plugins, hooks, browser/computer/image tools, skills, memories,
subagents and other native capabilities. `--no-daemon`, ignored user configuration
and rules, zero project-document bytes, replacement instructions and a sterile
workspace remove ambient repository configuration. Raw CLI stderr and error text
are discarded. Only fixed error categories and count/timing metadata leave the
bridge. The production command's effective tool list was checked using the real
CLI against a loopback fake Responses server: `tools: []` for all six text/function
cases. Earlier unsolicited command and patch probes also failed to execute.

Bundled identifiers verified offline: `gpt-5.6-terra`, `gpt-5.6-luna`, `gpt-6-luna`.
Bundled presence establishes spelling/support in this CLI, not separate-account
entitlement. Upgrading the CLI or changing the capability profile requires the
offline probe to pass again before authentication or deployment.

## Authentication and controlled smoke handoff

These commands are for John's later operator-controlled session. They have not
been run against an authenticated account. Keep `CODEX_LIVE_ENABLE=0` until John
confirms his separate-account login and authorizes a controlled live smoke.

1. Work in this fork. Copy `prime.env.example` to ignored `prime.env`; retain one
   host and one CLI worker initially. The Compose wrapper uses an empty inherited
   environment and the explicit `aurora_prime` project. Image tags have the
   `aurora-prime-` prefix, preventing builds from replacing Aurora's live images.
2. Provision fresh fork volumes with `sh scripts/prepare_prime_host.sh`. This
   uses this fork's configuration and volume root. Never point its volume paths
   at the original deployment. It provisions bounded loop-mounted images and
   requires the ordinary host privileges and software download access.
   Provision this fork's public reference data separately with
   `sh scripts/fetch_corpus.sh`; no original corpus, private books or runtime data
   is copied. Containment tests use synthetic corpus fixtures and do not establish
   that the live reference-data download is complete.
3. Run `python3 scripts/prepare_prime.py --codex /absolute/path/to/codex`; this
   prepares the pinned binary, host override, backend overlay and compatible
   text-only console seed from the operator's actual allow-list. Run it after host
   preparation or containment verification to refresh the fork's generated files.
   No authentication or startup happens here.
4. As the operator, create `prime-auth` and `prime-ipc` owned by UID/GID 65532,
   mode 0700 and 0770 respectively. These paths are ignored and excluded from
   image build contexts. Do not copy any existing auth files.
5. Build with `sh scripts/prime_compose.sh build`. Before login, repeat the
   offline container verification described below.
6. Authenticate directly into the dedicated bridge volume using the separate
   account:

   ```sh
   sh scripts/prime_compose.sh run --rm --no-deps --entrypoint codex codex_bridge \
     --no-daemon -c 'cli_auth_credentials_store="file"' login --device-auth
   ```

   Use the intended separate account in the browser. This writes only that
   dedicated auth volume; no main-account keyring or home is shared.
7. After John confirms login and the smoke authorization, change the ignored
   operator file to `CODEX_LIVE_ENABLE=1`. Start only the bridge and one recorder
   first. Make one benign text request over `core.sock`, then one function-call
   request whose tool is represented as data; confirm usage, schema, process
   cleanup and model entitlement. Start one Aurora host only after those checks.
   Agent launch remains blocked by the accounting/run-policy decision above;
   no population of 5–30 agents is authorized by this checkpoint.

The singleton bridge enforces `CODEX_MAX_CONCURRENT` (1–30) and
`CODEX_MAX_WAITING` (0–60) across all recorders; connection admission is bounded
too. Default limits are one worker, four waiting calls, 180 seconds per call,
2 MiB each for stdout/stderr, 256 KiB per event, 1 MiB input, 2 GiB virtual memory
and 120 CPU seconds per worker. The bridge container defaults to 2 GiB / 2 CPUs /
1024 PIDs. Raising concurrency requires explicit aggregate memory/CPU sizing and
measurement; 30 fake workers passing is not evidence that 30 real models are
sustainable. Original per-host workspace/memory allocations remain unchanged:
the existing agent formula requests 132 GiB for 30 hosts, before bridge and other
services. Capacity must be checked before provisioning that population.

Keep host population and CLI concurrency separate. A later authorized trial
should start with `AURORA_HOSTS=1`, `CODEX_MAX_CONCURRENT=1`,
`CODEX_MAX_WAITING=0` and the existing 180-second timeout. Measure peak memory,
latency and useful completions before trying two, three, then five hosts; raise
worker concurrency independently. Agent ceilings are 16/20/24/32/52/132 GiB for
1/2/3/5/10/30 hosts, while agent CPU stays at two cores and PIDs at 1024.
Recorder/viewer/stage/console ceilings add 1.25 GiB per host, plus shared services
and the bridge. These are limits, not measured allocation or capacity. Agent
memory follows the generator's fixed formula; it has no operator environment
knob. CLI concurrency, waiting, timeout and container memory/CPU do have explicit
configuration knobs. A controlled trial duration is an operator stop condition,
not an implemented cumulative run timer or spend ceiling.

The bridge refuses an existing socket so it cannot replace an active listener.
After an abrupt container kill, inspect the dedicated bridge container and remove
only its stale `prime-ipc/core.sock` while it is stopped before restarting. Never
perform this operation in Aurora's socket directory.

## Verification and observations

`tests/test_codex_backend.py` and `tests/test_codex_bridge.py` exercise repeated
calls, function validation, framing, buffered SSE/usage reconstruction, original
caller cancellation through the recorder, half-close, post-output cancellation,
timeout/descendant cleanup, malformed/flooded output, disabled live execution,
unsupported requests, 30-worker backpressure and preserved existing listeners.

Repeat the real-CLI offline probe with no saved authentication:

```sh
python3 scripts/probe_codex_offline.py --codex /absolute/path/to/codex \
  --evidence /tmp/aurora-prime-offline-evidence.json
```

The fake provider binds only loopback, and the worker has a fresh empty auth
home. The probe checks the exact production arguments, empty tools, structured
output, usage mapping and cleanup. No external inference takes place. See
`docs/superpowers/2026-10-08-codex-offline-evidence.json` for the reviewed evidence.

Repeat the same probe inside the built bridge image with networking disabled and
only the verification script mounted read-only:

```sh
docker run --rm --network none --read-only --cap-drop ALL \
  --security-opt no-new-privileges:true --pids-limit 128 --memory 2g --cpus 2 \
  --tmpfs /tmp:size=256m,uid=65532,gid=65532,mode=1777 \
  --mount "type=bind,source=$PWD/scripts/probe_codex_offline.py,target=/opt/bridge/verification/probe_codex_offline.py,readonly" \
  --entrypoint python aurora-prime-codex:0.160.1 \
  /opt/bridge/verification/probe_codex_offline.py --codex /usr/local/bin/codex \
  --evidence /tmp/evidence.json
```

This does not mount authentication or the agent workspace. Its six passing cases
are recorded in `docs/superpowers/2026-10-08-codex-container-evidence.json`.
Independent reviews are retained beside those evidence files. Check
`docs/superpowers/2026-10-08-checkpoint-validation.md` for the broader check results.

After authentication and explicit run approval, stage capacity trials at 1, 2, 3,
5, 10, 20, then 30 workers only when earlier trials justify them. Observe request
throughput, p50/p95 latency, queue refusals, timeouts, rate-limit responses,
container CPU/peak memory/PIDs and useful completed work. Use controlled durations
and operator stop conditions; cost credits do not establish sustainable throughput.

Measure social outcomes separately with repeated population-size trials:
time to first interaction, sustained collaboration, overlapping interests,
duplicate work and useful output. John's two three-agent sessions—one interacting
quickly and another ignoring peers for hours—are observations, not causal proof.
Agents keep responsibility for negotiation and shared-work coordination. There
is no project partitioning, duplicate suppression or privileged task routing.
Observer measurements stay outside the agent boundary and are not shown to agents.
