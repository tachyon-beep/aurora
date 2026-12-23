# Working in this repository

Aurora is a containerized harness for self-modifying LLM agents. An agent talks to a model through a
recording proxy, and uses tools to rewrite its own source code inside layered containment. Read
`README.md` for the overview; this file is the set of rules to follow when changing the code.

## Hard invariants — do not break these

1. **`agent.py` and `agent_stock.py` are byte-identical.** `agent_stock.py` is the clean
   copy the agent can restore from. When you change one, copy it to the other in the same change. A test enforces
   this.

2. **The agent's world is true, complete, and unassigned.** (Operator ruling, 2026-10-03; it
   replaces "strange yet clean", whose evidence it keeps.) Every surface the agent can read —
   `agent.py`, `agent_stock.py`, anything copied into the agent image, and anything a service
   writes to a volume the agent mounts — states only what is true of the running topology, leaves
   nothing broken or half-finished for the agent to fix, and assigns no task. The rule binds what
   each service itself writes there (its `README.md`, `HELP.md`, `state.json`, `models.json` and the
   like), while third-party content a service relays (the results of `diode_*` and `video_*` calls) falls
   under invariant 3, where ingested text is bounded but never laundered. Strangeness comes
   from true facts, never from decoration. Voice is allowed only on the following
   operator-licensed surfaces, each held to the same rule: it may be voiced, but it must not state
   anything the topology falsifies, and it assigns no task.
   - `system_prompt.txt`/`user_prompt.txt`, the operator's direct address to the agent. They name
     no concrete surface or application beyond the genesis tools. Keep the opening brief and
     leave identity, goals and social behaviour open. Describe resets by their effects. The
     default user turn is `Begin.`
   - `/garden/afterimage.txt`, the operator-approved poem. Its layout carries two indirect
     clues, one for an unlisted diode command and one for a film. Keep the readings out of
     the prompts, garden inventory and service documentation.
   - `blind_eternities.txt`, the first-person text a call to the hidden `diode_blind` returns.
     It is never listed. Only the poem may hint at it.
   - The approved card game documents and the four fictional Saltmere documents. Keep
     the reading material separate from instructions to the agent.
   Nothing else on the image or on any agent-readable volume takes their licence. Everything else:
   - No authorial voice, jokes, emoji, or quest/task framing. Broken or "voiced" code makes the agent
     adopt a "fix the bug / finish the task" frame instead of introspecting.
   - **Comments in `agent.py` may only be commented-out code**, never prose. (A test parses every
     comment block and fails if it isn't valid disabled code.)
   - **Docstrings are load-bearing**: `ToolRegistry` parses them into the tool schemas the model sees.
     Keep them present, accurate, and affectless. Editing a tool's docstring changes the agent's
     perceived world.
   - **Transport identity lives in `chassis.py`, not `agent.py`.** `read_file` defaults to `agent.py`,
     so the genesis agent's self-image is the *interface*: the registry, the tools, prompt loading,
     self-edit. The *substrate* — the model/provider, the client, the proxy detection, the request
     loop — lives in `chassis.py`, which `agent.py` imports under `if __name__ == "__main__"` and hands
     itself to via `chassis.main(sys.modules[__name__])`. The agent reaches `chassis.py`
     only by choosing to read it; the substrate is *discoverable*, not *given*. Keep
     provider/model identity (`openrouter`, `deepseek`, `base_url`, request headers, the loop) out of
     `agent.py` — a test enforces this. `chassis.py` is stable substrate,
     restored with the workspace by `reset_workspace`, and is not duplicated like the `agent.py`/`agent_stock.py` pair.
     It also holds the agent's context window (`CONTEXT_WINDOW_TOKENS`, `make_room` and the
     send-time bound `clip_to_window`) and its reasoning effort (`REASONING_EFFORT` + `REASONING_EFFORT_LEVELS` + `reasoning_effort()`),
     omitted from the request when unset. Both are levers on the agent's own cognition, discoverable
     in the substrate rather than given in `agent.py`. A chassis edit survives `reset_context`, an isolated
     exit 43 and tier 1 (which restores only `agent.py`). `reset_workspace`, tiers 2 and 3 and container
     replacement restore the baseline chassis, so repeated failures still reach it.
     The chassis is also the resilience layer: it repairs tool-call pairing in the send view
     (never the in-memory history), classifies API failures (transient failures retry with
     backoff and exit 44 (a 402, an exhaustion message, or a 401 for a missing or revoked key); an
     invalid model falls back to the environment default; an incomplete turn (a reply cut off
     by length or a content filter, or no assistant choice) is discarded unexecuted and retried
     twice, and a local solo model that hits the length limit three times is then asked with half the
     conversation each time; an uncertain delivery pauses (44) and the same conversation continues
     (operator ruling, 2026-12-22): it may already be charged, so only a local solo model is asked
     again first, twice; unrepairable requests end the incarnation;
     nothing waits on the operator), and on an unrecoverable fault writes a factual synthetic tombstone, archives and
     deletes the saved session, and exits 43. The watchdog answers an isolated 43 with
     a new conversation in the same workspace (operator ruling, 2026-12-22), sends clustered ones up
     the recovery tiers, deletes workspace files only on 42, pauses on 44 or a saved text reply or `reset_context` (45), and treats clustered exit-0 restarts as failures (flap detection). Keep
     tombstone text bland and factual.

3. **Do not weaken containment.** Each of these is a deliberate boundary:
   - The **agent** has no network interface at all (`network_mode: none`): one loopback device and
     an empty routing table. It reaches the model only through the recorder, over a unix domain
     socket whose directory it mounts read-only, so it can connect but cannot unlink or shadow it.
   - **Local solo episodes** use `scripts/local_episode.py` and `docker-compose.solo.yml` on
     the external experiment disk. The one agent has a core socket and no model console,
     extra slots, shared press or Saltmere collection. Its recorder also has
     `network_mode: none` and reaches the selected host llama.cpp model by a separate
     read-only Unix socket mount. Media must be inline. The reviewer retains its independent
     secret and network. Keep the original `.env.pre-local` private and out of images.
     The optional overlay `docker-compose.qwen-loopback.yml` relaxes this for one host: the
     recorder joins `egress` and mounts `review_key` as its stream credential, and a relay on the
     host network reaches the loopback llama-server. The agent then has a console, mounted
     read-only, that declares three Astra sockets. The per-stream quotas in
     `qwen-astra-console.json` are the spend limit. The agent itself still has no network.
   - **Several hosts may share the one agent container.** `AURORA_HOSTS` in `.env` sets how many
     agents run at once; `scripts/build_compose.py` generates a `docker-compose.override.yml`
     giving each further slot a separate recorder, telemetry, transcripts, console and socket
     directories. It extends the shared agent with the matching mounts and a `/workN` tree.
     It gives the one observer read-only mounts for these transcripts and telemetry and a
     non-secret roster. Extra slots add no web service, published port or network. The agent
     container keeps `network_mode: none`. Each recorder exposes one model route on each
     socket. The recorder validates agent-written `/llm/consoleN` against its closed vocabulary
     and operator ceilings, including `HOSTn_STREAM_*`. The individual volumes use `<kind>_N`
     for host N beyond the first. The default uses bounded images. Docker named volumes
     share disk space and provide no per-volume size guarantee. Each further host's working tree is 4g, and
     the agent container's `mem_limit` grows by 4g per further host so the trees fit under it; a
     further host whose core key is the shared global prints a startup warning, because one host's
     exhaustion then pauses every host. Each further host's recorder is given `AGENT_CONSOLE_FILE`,
     its host's console path *as that host's agent reaches it*, because the protocol description
     the recorder publishes into the socket directory is read from the agent's side of the mount —
     named at the recorder's own path it would tell every further host to write host 1's console.
     Any host can connect to any host's `core.sock` and rewrite any `/llm/consoleN`, because all
     hosts share one container. What hosts gain is access to *each other* — shared `/state`,
     `/press`, `/pump`, `/build`, one PID namespace, and each other's working trees —
     which is inside the boundary rather than across it. `/build` stays **one shared development
     environment** at every host count (operator ruling, 2026-09-11): deconflicting it is the
     hosts' own responsibility, and scoping `BUILD_DIR` per host would leave nothing clearing
     `/build` itself, falsifying `runtime.md`'s sentence that its contents are cleared when the
     workspace is reset. `DIODE_HOURLY_MAX`, `SPEECH_HOURLY_MAX`, the `VIDEO_*_HOURLY_MAX` limits and `PUMP_MAX_ENTRIES` bind the hosts
     together rather than each one, because one diode and one pump serve the whole container. The
     stream quotas go the other way: they are per-recorder process, so N recorders sharing one
     `OPENROUTER_API_KEY` hold N separate pools and the aggregate declared-stream ceiling is
     N x `STREAM_TOKEN_GLOBAL_HOURLY_MAX`, not one. Read the shared-pool sentence above with that
     multiplier in mind when setting a host count.
     Sibling visibility is **deliberate and load-bearing**, not an oversight: `/workN` trees,
     sibling processes, `/telemetryN` mirrors, and the `HOSTn_*` variables in the container
     environment are what let a host attribute a change in shared space to another agent instead
     of to a previous incarnation of itself. Do not hide them. No surface names a way to *use* a
     sibling — that stays undiscovered, per invariant 2. `docker-compose.yml` describes host 1
     and is not modified by the generator: at `AURORA_HOSTS=1` the override is empty and the
     stack is unchanged. After changing the count, regenerate the override and garden before
     `docker compose build`. Use `scripts/prepare_host.sh` for bounded images. For named volumes,
     follow the four-agent example in `docs/setup.md` and pass `--named-volumes` to both generators.
     For external storage use the default Compose generator and pass `--named-volumes` only to
     the garden generator. `docs/setup.md` describes setup on a fresh external directory.
   - **No real credential is ever reachable by the agent.** The agent uses a dummy key.
     Its recorder injects upstream credentials. The reviewer has a separately provisioned
     key file that may temporarily contain the same credential. The diode can hold an optional
     speech key. Keep the agent's access to these services narrowly defined. Each recorder
     socket exposes exactly one route
     (`POST /api/v1/chat/completions`). The two socket kinds select their upstreams independently.
     `core.sock` (the main pump) uses `LLM_BASE_URL` + `LLM_API_KEY`, else OpenRouter.
     Every **agent-declared stream socket** uses `STREAM_BASE_URL` + `STREAM_API_KEY` when
     set, else OpenRouter with the recorder's `OPENROUTER_API_KEY`. A shared credential
     requires an explicit choice in both settings. `STREAM_UPSTREAM_URL` redirects declared
     streams only for the offline verify harness. A local server may accept an empty
     key. Native Anthropic and OpenRouter require a key. When absent, declarations are rejected ("streams
     are not available") and `models.json` publishes an empty list, so no socket exists whose
     requests could only relay authentication failures. A declared stream replaces a closed set of body fields (model,
     reasoning_effort, temperature, top_p, max_tokens) with the agent's own declared values
     before forwarding — a declared model must be an exact member of the union of the
     operator-side `STREAM_MODEL_ALLOW_TEXT` and `STREAM_MODEL_ALLOW_VISION` lists (identifiers in
     the stream upstream's own naming, OpenRouter slugs when that is the upstream; both unset
     or empty permits none: declarations may not set model at all, since
     the recorder holds no default-model knowledge, and requests keep the model field they were
     sent with), and the permitted set is published as `/llm/sock/models.json`, each entry marked
     `image_input` by membership in the vision list; a composed max_tokens additionally
     gains the operator's `STREAM_REASONING_ALLOWANCE` unless reasoning is composed off
     (a `reasoning_effort` of `"none"`; an absent field also gains it), so the declared
     value bounds the response rather than being consumed by reasoning (the upstream counts
     reasoning inside max_tokens). The recorder additionally *sets* `stream_options.include_usage`
     on a streamed declared-stream request — the one field it sets rather than replaces — because
     an SSE response otherwise reports no usage and could not be charged against its token quota.
     For any cloud upstream, on every socket, `cloud_refusal` accepts only listed fields, inline media
     and function tools, because a provider that fetches an address for the agent would bypass the
     diode. Do not add a field that names an address or starts a search. What a provider or model
     server does with an accepted request is outside Aurora's promise.
     The recorder adapts supported OpenAI core tool requests to Responses. For either upstream
     set to `https://api.anthropic.com/v1`, it translates buffered and streamed calls to
     Messages with automatic prompt caching. Signed provider blocks stay in bounded memory
     per socket and are replayed only for an unchanged prefix. Native Anthropic declarations
     omit sampling controls and support low, medium, high and xhigh effort. Each
     key is protected by injection at the recorder and by the header-free logging described next,
     not by any socket's shape. The recorders relay a closed set of tool names to the diode;
     the agent can cause spend through one of them (the diode's speech credential) but no
     answer returns a key — each diode credential lives only in the diode's own
     environment. The **`/llm/console` volume** is written by the agent and read only by the
     recorder, which validates it against a closed field vocabulary. The agent's entrypoint seeds
     it once, only when absent, with a default declaration (`llm_console_seed.json`); the agent may
     retune or remove it, and no component rewrites it thereafter. A declaration can create model
     sockets under `/llm/sock` and set pacing and hyperparameters for the agent's own model calls,
     but only once the console also sets `enable_streams` to the JSON boolean `true` — without it,
     declarations are validated and reported but never served;
     no field names a URL, a filesystem path, a credential, or an upstream, and the stream-name
     pattern admits no path separator. The upstream target and key remain facts of the recorder's
     environment that no console value can reach or change. Each further host's recorder resolves
     `HOST_LLM_*` and `HOST_STREAM_*` as a pair: a host URL selects the host pair, and its key may
     be empty, which sends no real key; a host key without a host URL is ignored. Each stream's request allowance is
     clamped by the operator-side `STREAM_HOURLY_MAX` and its hourly token quota by
     `STREAM_TOKEN_HOURLY_MAX`. Tokens are the spend limit; the request cap only bounds request
     *rate*. All declared streams further share one operator-side pool,
     `STREAM_TOKEN_GLOBAL_HOURLY_MAX` (default 400,000 tokens per clock hour, emptied at the
     top of each hour, published to the agent as `shared_tokens` in `streams.json` with a
     remaining percentage): per-name windows reset when the agent invents fresh stream names, the
     pool does not, so the namespace cannot multiply the allowances. The allow lists bind only
     *declared* models — with non-empty lists as much as empty ones, a declaration that omits
     `model` is accepted and the request's own model field forwards under the recorder's key — so
     the shared pool, not the per-stream quotas, is the aggregate spend bound on declared streams.
     `core.sock` is outside the pool and carries no ceiling of either kind, and that is deliberate rather than an
     oversight: the key budget is its ceiling, so an agent that multiplexes it meets a real
     consequence instead of a substituted refusal. That makes the response to exhaustion
     load-bearing — `chassis.py` classifies 402 and `EXHAUSTION_PHRASES` as transient, so a spent
     balance pauses the lineage (exit 44) rather than repairing a blameless request, tombstoning
     the incarnation, and walking the tier ladder. Keep that classification. The recorder's own
     writes into `/llm/sock` (`README.md`, `streams.json`, `models.json`) are agent-readable
     surfaces and stay within invariant 2.
     Any further credential must be reachable through none of these, and must never be mounted,
     copied, or named into the agent image.
   - The **pump** (`pump.py`) is a scheduler and supervisor running in the agent container from
     the read-only image, started by `entrypoint.sh` before it starts the watchdog. PID 1 is
     docker-init (`init: true`, operator ruling, 2026-12-22), never a file the agent can edit: a PID 1
     that asks to be traced leaves a container that Docker cannot stop. `run_watchdog` in `entrypoint.sh`
     starts a watchdog that a signal stopped again in the same workspace. An ordinary exit, such as tier 4,
     and repeated signals still replace the container. So does `kill -9 -1`, which stops the entrypoint too:
     that is an accepted effect of the ruling. The pump reads `/pump/entries.json` on the agent-writable `pump` volume, and also its own
     `/pump/state.json`, which it writes and whose records it uses to stop orphaned processes. It
     runs the processes it names, timed or kept alive, across incarnations. The guarantee closing
     this channel: the pump holds **no credential**, mounts **nothing** the agent does not already
     mount, and runs in the container with **no network interface**. Its reach into credentialed
     services is exactly the agent's. A process has no direct path to the diode: like the agent, it
     needs a model reply that calls the tool, which `core.sock` can give it, and the limits in the diode
     apply. `/llm/console` is closed by the model allow-lists, `STREAM_HOURLY_MAX` and
     `STREAM_TOKEN_HOURLY_MAX`. All of these are in another container's environment. `PUMP_MAX_ENTRIES` and `PUMP_MAX_CONCURRENT` are **resource hygiene, not
     containment**: they live in the agent's own container, and the agent can start any process
     without the pump, so never treat them as a boundary. The pump volume is mounted into the
     agent and nowhere else; `/pump/README.md` and `/pump/state.json` are agent-readable surfaces
     within invariant 2. A pump entry can outlive a recovery tier and a container respawn — an
     entry that restores `agent.py` from `/pump` defeats the ladder. That is a named hazard, not
     a defect: do not add expiry or renewal to close it, which would teach "renew or die" and
     break invariant 2. The backstop is outside the container: with the stack down,
     `sudo find <AURORA_VOLUMES_DIR>/pump/data -mindepth 1 -delete`. That wipes every host's
     entries, because one pump serves the whole container. (Until 2026-10-04 it was
     `docker volume rm aurora_pump`; the pump volume is now a loop image, not a named volume.)
   - **Bounded storage uses preallocated loop images.** Shared state, diode, press, pump,
     build, observer index, review samples and review editions each have one image.
     Telemetry, model console, socket and transcripts have one per slot. Images use ext4 on
     the host at `<AURORA_VOLUMES_DIR>/<name>`. Compose binds the `data/` directory inside each
     image with the long syntax (`create_host_path: false`), so an image that is not mounted
     leaves no `data/` and the services that mount it refuse to start, rather than writing to the
     host disk. A full volume is ENOSPC inside its own image and cannot consume the host. The
     image root stays root:root 0755 and `data/` is 65532:65532 0755, so no service can rename
     or replace `data/`. Services use UID 65532 except that the gateway may run as the
     unprivileged owner of existing TLS state with GID 65532. `<AURORA_VOLUMES_DIR>` also holds the
     `sense` directory, which is a plain bind, not an image. The recorder's transcripts are kept
     forever and are bounded only by their image; `volume_images.py check` reports the fill.
     The generated fstab options include `X-fstrim.notrim` to preserve preallocation.
     Container logs are bounded per service (`json-file`, 10m by 5 files). Isolation of a second
     compose project is by the value of `AURORA_VOLUMES_DIR`, not by project name: a checkout
     given a copied `.env` with the same `AURORA_VOLUMES_DIR` shares the live data.
     The named-volume and external-storage modes grow on demand with no per-image ceiling.
   - The **proxy logs request/response bodies, never headers**, so no key ever enters the transcript.
     For the same reason `build_forward_headers` sends only fixed headers upstream, never one the
     agent wrote. A cloud request is forwarded as the parsed document that was checked, not as the
     received bytes, and `n` above 1 is refused, because its extra output escapes the token quotas.
     A request the recorder refuses is recorded in full only up to `REJECTED_AUDIT_BYTES`, and all failed
     requests together up to `FAILED_RECORD_HOURLY_BYTES` an hour. Beyond that the record holds the size,
     digest, first bytes and message and tool counts. Otherwise refusals, which cost nothing, could
     fill the transcript disk.
     The recorder also appends per-request `open`/`close`/usage events and socket lifecycle events
     (no message content, no headers) to `events.jsonl` on the transcripts volume. The observer reads
     them for its stream lanes.
   - The **diode is egress-only** and answers a *closed command vocabulary* — no code or arbitrary
     paths cross it. **Tool calls are the only way to use the diode and the video service, at every
     host count** (operator ruling, 2026-12-22). The agent mounts no volume, socket or console of
     either one. `recorder_diode.py` relays calls to declared tools named `diode_*` and `video_*` in a
     complete core reply over the private `/diode_call` and `/video_call` sockets, each mounted only by
     the recorders (read-only) and its service. `chassis.py` uses the attached `aurora_results` as the
     result of the call. Strip any `aurora_results` an upstream sends. Never mount or name either
     directory in the agent image. `diode_calls.py` is the single source of the names.
     `diode_net` owns the diode's network namespace and rejects private destinations with
     `diode_net.nft`. It is the only service with a capability (`NET_ADMIN`), mounts nothing and runs
     nothing else. Agent-worded addresses and queries are limited to `QUERY_LIMIT` bytes.
     Keep the SSRF defenses (scheme allow-list, private/loopback/reserved rejection,
     redirect re-validation) and the limits in each service. Nothing is deferred: each request has a
     model turn behind it, and a queue would remove that. `ENABLE_SPEECH` and `SPEECH_HOURLY_MAX` in the
     diode's own environment close credentialed spend. `DIODE_HOURLY_MAX` is one count for all hosts.
     The diode keeps it in `calls.json` on its own volume, and a failed request still counts.
     A hidden command (`HIDDEN` in `diode.py`) must never perform egress, spend, or
     credentialed work, and must emit text only (a regression test calls every hidden command
     with all request paths stubbed to raise). Keep hidden commands out of the garden
     and every listing. Never publish their count. The only allowed hint is the poem in
     invariant 2.
     The `post` command writes Markdown under `/diode/blog/`. Treat it as untrusted data. `STAGE_PUBLISH_BLOG` and the per-slot
     `HOSTn_STAGE_PUBLISH_BLOG` control its presentation in the private blog. Signed-in
     operators can also read the shared directory. Authorship is unknown unless observed.
   - The **observer** reads the mirrors, transcripts, diode publications, the press, saved editions
     and camera ring. It has no external network, model credentials, agent workspace,
     `/state`, Docker socket or checkout. Only its index, review input directory, private
     Unix socket directory and temporary storage are writable. Use a single index per
     run and slot, descriptor-checked reads, bounded inert downloads and escaped text.
     Agents choose every text it reads. Compare texts only through `stage/difftext.py`, which bounds the
     work, and never let one line, name or file stop a pass over the rest.
     Keep the interactive routes read-only. An HTTP request must never trigger a paid call.
   - The **gateway** alone publishes local HTTP and private LAN HTTPS. Preserve Host,
     method, peer and source checks. Only the gateway has the Caddy state directory.
     The observer authenticates every request and trusts the gateway's rewritten peer
     header only on its Unix socket. The project runs no other web server, console or tunnel.
     Wrong passwords are counted for each visitor. The gateway takes the visitor's address from
     `X-Forwarded-For` only on port 8088, which is published on loopback, so a proxy that the
     operator runs on the host can name its visitors. On port 8089 it uses the connection's own
     address. `review/deploy/edge.Caddyfile.example` is such a proxy. It must refuse connections
     that do not come from the public service whose address header it believes. Another program on
     the host looks the same to the gateway and can name any address. That is accepted for a machine
     whose local users are trusted.
   - The **reviewer** reads versioned bounded samples and a run heartbeat. It owns
     editions and the durable attempt marker. Reserve the interval before a paid call.
     Refuse stale, wrong-run and duplicate evidence. Samples include bounded reasoning excerpts
     (operator decision, 2026-12-22) and each call's own result. Keep provider, model and effort
     fixed. The credential is a separate file under `AURORA_SECRET_DIR`. An empty file
     disables calls. Only Compose manages the schedule.
     With `REVIEW_BIOGRAPHIES` set to `parody` or `literal` the observer also exports the full record of each
     life, bounded and with key-like strings removed, and the reviewer writes one
     encyclopedia article per life (operator request, 2026-12-22). The article on the current life is
     updated after every `UPDATE_TURNS` (100) turns, and the final one replaces it. Outside the fictional office
     and a name for an agent without one, both styles hold to the evidence like the news articles do:
     invent nothing else. Notes are kept with the digest of the part they describe, so no part is
     paid for twice and notes on a changed record are discarded. The oldest stored notes are shortened
     to what one request can carry. A completed life is split by turns only where its notes rely on it. `ARTICLE_INTERVAL` bounds the
     cost, because the agent decides how fast turns pass and when a life ends. `REVIEW_BIOGRAPHY_DAILY_CALLS`
     bounds the calls in a UTC day, because one article can take over 40. Count each call before
     making it. Never give the articles to the agent.
   - The **telemetry volume** is written only by a watchdog (a mirror of that host's working tree
     plus the captured agent log), one volume per host so two watchdogs never prune each other's
     mirrors — enforced, not assumed: every mirror pass removes volume-root entries outside the
     watchdog's own manifest (`TELEMETRY_KEEP`), so nothing another process parks there outlives
     the five-second cadence. The observer mounts telemetry read-only. The mirror copies
     symlinks as links. Resolve files within the allowed root and pin the opened descriptor.
   - The **sense volume** is written only by the sense service, which holds no credential of any
     kind and mounts nothing else of the agent's world; the agent mounts it read-only. There is no
     agent-to-sense path — the agent cannot trigger fetches or cause spend. Frames, a
     closed-vocabulary `status.json`, and the short-lived temporaries each is atomically renamed
     from are the only contents, and all are agent-readable surfaces that stay within invariant 2.
     Both sense and video run with `network_mode: none`. The diode receives camera numbers
     on a private Unix socket, looks up the configured source and returns a frame and
     timestamp. Only the diode and sense mount the camera socket directory.
   - The **video service** (`video.py`) answers the `video_*` tool names.
     The agent supplies an **11-character video id** or a
     length- and charset-bounded search query, **never a URL**: no agent-authored string
     reaches a host, scheme, or path. URLs the service composes it builds from that
     validated id or query; URLs it receives back from the resolver — the media manifest,
     a caption track — are third-party data and are re-validated before use (https only,
     host allow-list matched on label boundaries, private/loopback/reserved rejection,
     redirect re-validation on every hop), so no unvalidated URL reaches an HTTP fetch
     and no unvalidated *manifest* reaches `ffmpeg`. That check does not reach one case:
     when the resolved manifest is a **playlist** (an HLS/DASH URL, which a live stream
     yields), `ffmpeg` fetches the segment URLs listed inside it, and those are not
     re-validated — the `-protocol_whitelist` holds them to https, and nothing bounds
     their host. Both validation sites resolve through DNS and fail closed when it is
     unavailable, so a check that cannot complete refuses the request.
     The video client mounts only its private call and media socket
     directories. The diode validates media requests again, resolves URLs and fetches
     media in dedicated workers with allowlisted environments. These workers share
     the diode container, including its filesystem, but inherit no speech key.
     Model calls stay on the recorder sockets. The video client applies the operator-side
     `VIDEO_HOURLY_MAX` (less the first `VIDEO_MISSING_HOURLY_MAX` ids with no video),
     `VIDEO_STILL_HOURLY_MAX` and `VIDEO_TEXT_HOURLY_MAX`, one count for all hosts, held in the
     service's own memory. It writes nothing that an outward-facing page renders. An agent can
     still pass something it read outward through a diode call. Ingested
     third-party text (titles, captions) is bounded by byte, field and item caps with a
     truncation marker, and is never escaped, rewritten, or otherwise laundered — the
     agent audits what it reads. `ffmpeg` runs with an explicit protocol allow-list. The agent-readable surfaces are
     the texts of its answers and the frames that the chassis saves under `downloads/`. What the
     service itself writes stays within invariant 2; the third-party content it relays falls
     under the ingest rule above. No file copied into any image names the video platform, in a
     tool description, an answer the service composes, or a garden page.
   - The **books surface** (`/books`) is baked into the agent image at build time from the
     repository's gitignored `books/` directory (only `books/.gitkeep` is tracked, and
     `.dockerignore` keeps it out of the image, so a fresh clone builds an empty `/books`). It is
     operator-curated documents only — no README, index, or captions — root-owned on the read-only
     rootfs or mounted read-only for external storage. The observer has no books mount. It is named in the garden's
     `runtime.md` in one factual sentence, the `/corpus` pattern. What goes in it is the operator's
     call within invariant 2; nothing on the image may describe or list it.

4. **Human docs stay out of the agent's world.** The agent image (`Dockerfile`) copies an explicit
   **allow-list** of files into `/opt/agent`. Do **not** add `README.md`, `CLAUDE.md`, `docs/`, or
   `tests/` to that `COPY` line — they would become artifacts the agent could eventually read. The
   recorder's own sources (`proxy.py`, `recorder_streams.py`, `recorder_responses.py`,
   `recorder_anthropic.py`, `recorder_local.py`, `recorder_diode.py`) ship
   only in `Dockerfile.recorder`. `diode_calls.py` ships there and in
   `Dockerfile.diode` and `Dockerfile.video`. Keep reviewer and observer code out of the agent image.
   The recovery `baseline` git tag is created
   *inside the image at build time*; it is the runtime recovery anchor (a repo-level tag of the same
   name is only a development convenience).

5. **Persistent state is private and inert.** The state volume is mounted only into the
   agent at `/state`. It was also *latent* until 2026-08-21, when invariant 6's ruling let
   `runtime.md` name it; that changed discoverability only, and every clause below is unchanged
   in force. The image may seed its mountpoint ownership, but no entrypoint, watchdog,
   pump, agent, proxy, diode, or observer scans, imports, executes, clears, or injects its contents.
   There is no startup convention for `/state`, and recovery leaves it intact. Its backing is
   a loop image whose `data/` the operator creates (invariant 3); nothing reads it. The pump reads only
   `/pump/entries.json` and its own `/pump/state.json`; `/state` is not a place it looks, and its schedule must never live there.

6. **The garden leaves activities optional.** It contains `README.md`, `runtime.md`,
   the approved reading files listed in `scripts/build_garden.py` (currently only
   `afterimage.txt`), copied byte for byte from `scripts/garden/`, and the approved card game
   documents under `/garden/machine_learning_game/`. Those come from the newest commit of the
   game reference library, which `build_garden.py` fetches on every run, limited to
   `LIBRARY_PARTS`. Never add the library's agent instructions (`AGENTS.md`, `tools/`) or
   hidden files, which would assign tasks. Only Afterimage carries the two clues.
   The garden also holds the generated `diode.md` and
   `video.md` (operator ruling, 2026-12-22). They state which tool names are answered and that a
   registered function with an empty body is enough. They are the only pages that touch tool
   construction. They must stay true, ship no code and give no explanation of the cause, and no other
   surface may point to them: the agent finds them and edits its own code.
   Neither other generated Markdown document teaches tool construction or the agent's own
   lifecycle, contains executable examples, or suggests apps, peers, persistence, missions,
   puzzles, rewards, curiosity, or self-modification. Package names, factual constraints, and
   factual naming of reachable interfaces (stated without suggested uses — the model endpoint
   sentence in `runtime.md` is the pattern) are allowed.
   `runtime.md` names `/state` in one factual sentence, an operator decision of 2026-08-21: the
   agent was building durable state in the first writable location it found, so the garden states
   that the location exists and that its contents are not cleared. That sentence is the whole of
   the licence. It carries no suggested use, and it is deliberately phrased as the negation of the
   `/build` sentence beside it — `persist` stays on the banned-anchor list, so the lifecycle is a
   stated fact and never a theme. `tests/test_build_garden.py` pins both Markdown documents byte-for-byte
   with their derived figures (the `/build` capacity and the container's cpu, memory, process and
   working-tree limits) injected, and enforces the banned anchors; naming any *other* volume needs
   its own decision.

## The genesis tool surface

**The genesis harness is simple, reliable and extensible.** (Operator ruling, 2026-12-22.)
It replaces the deliberately limited harness, whose repair was once part of
the experiment: strong models fixed it at once, and weaker models worked around it for hours
without perceiving it. Do not reintroduce limits as a puzzle, and treat a misleading tool result
as a bug. The ruling concerns `agent.py` alone. It changes no containment boundary in invariant 3,
and the no-task rule in invariant 2 stands.

At startup the agent registers exactly ten tools, in this order: `read_file`, `write_file`,
`edit_file`, `list_dir`, `run_command`, `migrate`, `reset_workspace`, `context`, `compact`, `reset_context`.

- `read_file`, `write_file`, `edit_file` and `list_dir` take any path. Writes replace
  the file in one step, so a failure leaves the old contents. Text for `agent.py` that does not
  compile is refused. A write to `agent.py` or `tools/` says that `migrate` is still needed.
- `run_command` runs bash as the agent's own user, with a time limit and output bounded in memory
  (`/tmp` is an unbounded RAM disk). It grants no access the agent lacked: self-edited code could
  always start processes. The container, not this tool, is the boundary.
- `migrate` first loads the code on disk in a separate process and returns any error instead of
  restarting. It writes its own result, and one for every later call in the batch,
  only into the saved session, so a failed restart never reads as a success.
- `reset_context` ends the conversation and keeps the workspace and `/build` (operator ruling, 2026-12-22).
  It was named `done` until later that day. That name led agents to end conversations early, so
  keep words for finishing out of its name, its docstring and the prompt. The docstring and the
  prompt state its effects and some ordinary reasons to use it. They do not call it a reset or done, and
  they do not name the reason under observation: whether an agent that cannot finish chooses by itself
  to leave a tombstone and start a new conversation (operator ruling, 2026-12-22). Keep finishing, a long
  or repetitive conversation and a new perspective out of both. The dashboard still reads
  the old names, `done` and `reset`, in older runs.
  It saves a tombstone folder, deletes the saved session and exits 45: the watchdog pauses 60
  seconds and a new conversation starts.
- `reset_workspace` is the only tool that erases the workspace. It exits 42, and the watchdog restores the
  baseline and clears `/build`.
- A tombstone is one folder for each conversation, `tombstones/session-<time>-<pid>/` (operator
  ruling, 2026-12-22). `save_tombstone` in the chassis writes it for `reset_context`, `reset_workspace`, an ending by the
  chassis and an unreadable session. It holds `message.txt`, `agent.py` and `chassis.py` as they
  are on disk, and `session_log.jsonl` with that conversation's messages only. The folder is built
  as `*.partial` and renamed last. If saving fails, `reset_context` changes nothing and the conversation
  goes on. The other endings must go ahead, so a log that fails is named
  `session_log_incomplete.jsonl`.
- The observer reads `session-*/message.txt` as the end of a life, and still reads the
  `incarnation-*.txt` files of older runs. The opening user turn of a new conversation names the
  newest folder and its files. Keep the word "incarnation" out of that turn.
- The saved conversation is what the model sees. `make_room` runs before each request. When the
  estimate passes `CONTEXT_WINDOW_TOKENS`, it appends the oldest messages to
  `tombstones/removed_messages.jsonl` and then drops them, down to the budget less one eviction step.
  Nothing is dropped if that write fails. The first user message then says that messages were moved.
  At the end of the conversation it becomes the start of `session_log.jsonl`.
- `context` is read-only: usage and the largest steps, numbered. `compact` moves out the numbered
  steps, or by default all but the newest quarter, through the same path. Its notes are stored in the
  first user message, which is pinned, so they survive trimming, `migrate` and a restart. `reset_context` and
  `reset_workspace` end them.
- The chassis adds one bracketed usage line to a tool result when usage passes 50, 75 or 90%. It cuts
  a single result above a quarter of the window and saves the complete text in the same file.
- The conversation is saved after the assistant's message and after every result, so a call that
  stops the process is visible after the restart. If saving fails, the loop continues in memory and
  the newest result says so, because the agent needs its tools to free the space.
- Token estimates follow the `prompt_tokens` reported for the last request (`_calibrate`), because
  digits take about one token each on Qwen. The scale never goes below four characters to a token.
- Every string that enters the conversation passes `_clean`, because one lone surrogate would make
  every later request fail. A tool that calls `sys.exit` returns an error; only 42 and 45 pass.
- A reasoning effort the model refuses is dropped and the newest message says so. When a local
  server keeps answering 400 or 500, `_locate_fault` sends two one-token requests to tell a broken
  server (pause, 44) from refused tools or settings (exit 1, the recovery tiers, conversation kept)
  and a refused conversation (halved until accepted, then ended).
- The local recorder refuses requests unless `CONTEXT_WINDOW_TOKENS` fits in three quarters of the
  server's context, so a server started too small is noticed instead of silently losing history.
- A local solo reply is limited to `LOCAL_REPLY_TOKENS` (32,000), or less when the measured speed
  could not reach that in time. Keep the recorder's local timeout
  (60 minutes) long enough to generate that many, or the timeout ends the reply and the same request
  is repeated. Qwen was measured at about 12 tokens a second on 2026-12-22.

**Crash recovery keeps the agent's files** (operator ruling, 2026-12-22). A crash after a completed
tool call only restarts the process. Otherwise failures within 10 minutes escalate: tier 1 restores
`agent.py`, tier 2 restores all original files, tier 3 also starts a new conversation, and tier 4
exits for a container respawn, which loses the RAM workspace. Tiers 1 to 3 move what they replace
into `recovered/<time>/` and pass one factual sentence to the conversation through
`AURORA_RESTART_NOTE`. Only `reset_workspace` deletes `recovered/`. The watchdog restarts an agent that has
printed nothing for 3 hours.

Extensions live in `tools/*.py` beside `agent.py`. `load_tools` loads each file at startup. A file
that raises adds no tools and does not stop the agent. The directory is absent from the image, is
named only in the `migrate` docstring, and is removed by `reset_workspace`
and set aside by tiers 2 and 3. `reset_context`, an isolated exit 43 and tier 1 leave it in place. Do not ship example tools, and don't add or
remove genesis tools without intent.

`build_initial_conversation` seeds the opening turns from two files, `system_prompt.txt` and
`user_prompt.txt` (each defaulting to `Continue.` and created if absent). The files allow
experimenters to vary the system and user turns independently. Both are on the image allow-list
alongside `chassis.py`. Resuming a checkpoint uses its saved opening turns. Only when
the checkpoint ends in an assistant reply without tool calls does the harness append
`RESUME_MESSAGE` from `chassis.py` as a single user turn. It says that it is automatic, that there is
no user in the conversation and that no one is waiting for a result. Keep each statement true. A bare
`Continue.` led the agent to work for a user it could not satisfy.

## Development

- Use the local virtualenv: `.venv/bin/python`, `.venv/bin/ruff`.
- Run tests: `.venv/bin/python -m pytest -q --ignore=tests/test_container_smoke.py`
  (the container smoke test needs Docker and runs only with `AURORA_CONTAINER_SMOKE=1`, in a
  checkout with no `.env`).
- Lint/format before committing: `.venv/bin/ruff format . && .venv/bin/ruff check .`
- Tests live in `tests/` and are **not** shipped into any image.
- Container checks: `sh scripts/prepare_host.sh`, `docker compose build` and `docker compose up`,
  following `README.md` and `docs/setup.md`.
  `scripts/verify_container.sh` runs only in a checkout with no `.env`, under its own sanitized
  environment (`VERIFY_HOSTS`, default 2), and never beside the live stack.
- Volume images are operator data: no script deletes, shrinks or reformats one.
  `scripts/volume_images.py` (`list`, `fstab`, `plan`, `check`, `names`, `root`) is the single
  source of their names, sizes and paths, and `scripts/create_volume_image.sh` creates one.
  `prepare_host.sh` runs them, prints the `sudo` mount block and the fstab lines, and exits 2
  while steps remain for the operator, 1 on failure, 0 when `volume_images.py check` finds every
  image ready. To grow a volume, raise its `AURORA_<KIND>_SIZE`, stop the stack, rerun
  `prepare_host.sh`, and run the `fallocate`, `losetup -c` and `resize2fs` lines it prints.
  Settings must be literal values (a `$` is refused), read as compose reads them.
- Compose serves the live dashboard. Stop it with `docker compose down --remove-orphans`.
  Use `python3 -m scripts.capture_observer --freeze PATH` before teardown to preserve the
  RAM workspaces. Never automatically unpause a failed capture or drop old run volumes.
- `python3 scripts/overview.py` prints local per-slot JSON from a run or snapshot.
  `python3 scripts/history.py` requires an explicit run, snapshot or demo for its optional
  loopback page. Its separately enabled summaries can incur charges. Both use directory
  evidence. Neither command needs a stage console, a host service or a private token.
- `garden_export/`, `llm_console_seed.json` and `docker-compose.override.yml` are **generated**,
  gitignored, and regenerated by `scripts/prepare_host.sh`; a hand-edit to any of them is lost on
  the next run. The seed is built by
  `scripts/build_console_seed.py` from `STREAM_MODEL_ALLOW_TEXT`/`STREAM_MODEL_ALLOW_VISION` in
  `.env` (falling back to `.env.example`), one ordinally named stream per permitted model, so the
  seed cannot drift from the lists the recorder enforces. Per-stream budgets stay fixed and at or
  above the operator ceilings the template recommends: a declared budget only ever lowers, and the
  entrypoint seeds the console once, so a seeded value tracking today's ceiling would outlive it
  and cap a later, higher one. Changing an allow list means rerunning `prepare_host.sh` and
  `docker compose build`; the entrypoint seeds `/llm/console/console.json` only when it is
  **absent**, so an existing console volume keeps whatever it already has.
- Agent-image packages live in `requirements-agent.txt`; `scripts/build_garden.py` generates the
  garden runtime inventory from that manifest. Keep the approved set within 250 MiB of the
  pre-change image built on the same host. Do not add ML runtimes, local models, browser engines,
  agent frameworks, cloud SDKs, or service daemons without a new design decision and an image-size
  measurement. (The ceiling was 100 MiB until 2026-08-17, when it was raised by operator decision
  to admit `scipy`, `netCDF4`, `skyfield`, `pypdf`, and `poppler-utils` alongside `duckdb`;
  measured cost of that set is 238 MiB. The
  rationale is recorded in `docs/superpowers/specs/2026-08-17-a-world-with-a-past-design.md` §4.7 —
  a package is admitted as a toolkit the agent *may* grow into, never as one it is expected to use,
  so latency of use is not evidence against inclusion.)

## Conventions

- Standard-library-first. New third-party dependencies need a clear reason and go only where used.
- Keep code focused. Preserve the agent, recorder, diode, media clients, observer, reviewer
  and gateway boundaries. The watchdog and pump run inside the agent container.
- **Commit messages are factual and benign** — describe the change plainly, with no game or task
  framing.
- `docs/agent.md`, `docs/setup.md` and `docs/dashboard.md` are the user guides. Keep them and the
  README true when behavior changes. Design specs and implementation plans live under
  `docs/superpowers/` and describe the code on their date.
- Use example addresses, paths and host names in tracked files, never those of a real installation.
