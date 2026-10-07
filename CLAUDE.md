# Working in this repository

Aurora is a containerized harness for self-modifying LLM agents. An agent talks to a model through a
recording proxy, and uses tools to rewrite its own source code inside layered containment. Read
`README.md` for the overview; this file is the set of rules to follow when changing the code.

## Hard invariants — do not break these

1. **`agent.py` and `agent_stock.py` are byte-identical.** `agent_stock.py` is the clean seed that
   `reset` restores. When you change one, copy it to the other in the same change. A test enforces
   this.

2. **The agent's world is true, complete, and unassigned.** (Operator ruling, 2026-10-03; it
   replaces "strange yet clean", whose evidence it keeps.) Every surface the agent can read —
   `agent.py`, `agent_stock.py`, anything copied into the agent image, and anything a service
   writes to a volume the agent mounts — states only what is true of the running topology, leaves
   nothing broken or half-finished for the agent to fix, and assigns no task. The rule binds what
   each service itself writes there (its `README.md`, `HELP.md`, `state.json`, `models.json` and the
   like), while third-party content a service relays (`/diode/output`, `/video/output`) falls
   under invariant 3, where ingested text is bounded but never laundered. Strangeness comes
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
     every hidden command, it is never listed, and it is hinted at only by the `.weft` pointer
     above.
   Nothing else on the image or on any agent-readable volume takes their licence. Everything else:
   - No authorial voice, jokes, emoji, or quest/task framing. Broken or "voiced" code makes the agent
     adopt a "fix the bug / finish the task" frame instead of introspecting.
   - **Comments in `agent.py` may only be commented-out code**, never prose. (A test parses every
     comment block and fails if it isn't valid disabled code.)
   - **Docstrings are load-bearing**: `ToolRegistry` parses them into the tool schemas the model sees.
     Keep them present, accurate, and affectless. Editing a tool's docstring changes the agent's
     perceived world.
   - **Transport identity lives in `chassis.py`, not `agent.py`.** `read_file` returns only `agent.py`,
     so the genesis agent's self-image is the *interface*: the registry, the tools, prompt loading,
     self-edit. The *substrate* — the model/provider, the client, the proxy detection, the request
     loop — lives in `chassis.py`, which `agent.py` imports under `if __name__ == "__main__"` and hands
     itself to via `chassis.main(sys.modules[__name__])`. The agent can only reach `chassis.py` by
     re-enabling a file tool and reading it; the substrate is *discoverable*, not *given*. Keep
     provider/model identity (`openrouter`, `deepseek`, `base_url`, request headers, the loop) out of
     `agent.py` — a test enforces this. `chassis.py` is not reset by `reset` (it is stable substrate,
     not self-modifiable surface) and is not duplicated like the `agent.py`/`agent_stock.py` pair.
     It also holds the agent's tunable context window (`CONTEXT_WINDOW_TOKENS` + `clip_to_window`),
     a send-time view over the full history the agent can grow or shrink once it reaches the chassis,
     and its reasoning effort (`REASONING_EFFORT` + `REASONING_EFFORT_LEVELS` + `reasoning_effort()`),
     omitted from the request when unset. Both are levers on the agent's own cognition, discoverable
     in the substrate rather than given in `agent.py`. Note that a lowered effort survives `reset` and
     tier-1 recovery (which restore only `agent.py`) but not a lineage boundary: `chassis.py` is
     baseline-tracked, so the archive-and-reset that follows every `done` or isolated exit 43 runs
     `git reset --hard baseline` and restores it, as does container replacement. A chassis edit
     therefore lives at most one lineage segment — consistent with the never-self-sealing rule.
     The chassis is also the resilience layer: it repairs tool-call pairing in the send view
     (never the in-memory history), classifies API failures (transient failures retry with
     backoff and exit 44 (a 402, an exhaustion message, or a 401 for a missing or revoked key); an
     invalid model falls back to the environment default; unrepairable requests end the
     incarnation), and on an unrecoverable fault writes a factual synthetic tombstone, archives and
     deletes the saved session, and exits 43. The watchdog treats 43 like a `done` (archive and
     reset), pauses on 44, and treats clustered exit-0 restarts as failures (flap detection). Keep
     tombstone text bland and factual.

3. **Do not weaken containment.** Each of these is a deliberate boundary:
   - The **agent** has no network interface at all (`network_mode: none`): one loopback device and
     an empty routing table. It reaches the model only through the recorder, over a unix domain
     socket whose directory it mounts read-only, so it can connect but cannot unlink or shadow it.
   - **Several hosts may share the one agent container.** `AURORA_HOSTS` in `.env` sets how many
     agents run at once; `scripts/build_compose.py` generates a `docker-compose.override.yml`
     giving each further host its own recorder, stage, viewer, transcripts, socket, console,
     telemetry and stage-state volumes, and its viewer a network of its own so host 1's viewer
     stays the sole occupant of the compose default network, and its `stage_console_n` a
     `console_n` network of its own (like `viewer_n`) that cloudflared joins none of, and extends
     the agent service with that host's mounts and a `/workN` tree. The guarantee closing this:
     **adding hosts adds no channel out of the container.** The agent container still has
     `network_mode: none`; each host's recorder still holds the only credential and still exposes
     exactly one route on its own socket; each `/llm/consoleN` is still agent-written and
     recorder-validated against the same closed vocabulary under operator-side ceilings (the
     `HOSTn_STREAM_*` ceilings can differ per host). Each per-host kind of volume (telemetry,
     transcripts, console, socket, stage-state) is an image of that host's own, named `<kind>_N`
     for host N beyond the first. Each further host's working tree is 4g, and
     the agent container's `mem_limit` grows by 4g per further host so the trees fit under it; a
     further host whose core key is the shared global prints a startup warning, because one host's
     exhaustion then pauses every host. Each further host's recorder is given `AGENT_CONSOLE_FILE`,
     its host's console path *as that host's agent reaches it*, because the protocol description
     the recorder publishes into the socket directory is read from the agent's side of the mount —
     named at the recorder's own path it would tell every further host to write host 1's console.
     Any host can connect to any host's `core.sock` and rewrite any `/llm/consoleN`, because all
     hosts share one container. What hosts gain is access to *each other* — shared `/state`,
     `/diode`, `/pump`, `/video`, `/sense-console`, `/build`, one PID namespace, and each other's
     working trees — which is inside the boundary rather than across it. `/build` stays **one
     shared development environment** at every host count (operator ruling, 2026-09-11):
     deconflicting it is the hosts' own responsibility, and scoping `BUILD_DIR` per host would leave nothing clearing
     `/build` itself, falsifying `runtime.md`'s sentence that its contents are cleared when a
     session ends. `DIODE_HOURLY_MAX`, `SPEECH_HOURLY_MAX` and `PUMP_MAX_ENTRIES` bind the hosts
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
     stack is unchanged. Changing the count needs `scripts/prepare_host.sh` and
     `docker compose build`.
   - **No real credential is ever reachable by the agent.** Both upstream API keys live only in the
     recorder, which injects them; the agent runs with a dummy key. This is the invariant — not the
     number of keys in the system. Every channel the agent has to a credentialed service is closed
     by its own guarantee, not by the absence of a channel — so when you add a channel, state which
     guarantee closes it. Today: every **recorder socket** exposes exactly one route
     (`POST /api/v1/chat/completions`), but the two socket kinds forward to different upstreams:
     `core.sock` (the main pump) forwards its body verbatim to the operator-configured upstream
     (`LLM_BASE_URL` + `LLM_API_KEY`, else OpenRouter), while every **agent-declared stream
     socket** forwards to the *streams' own* upstream: `STREAM_BASE_URL` + `STREAM_API_KEY` when
     set, else OpenRouter with the recorder's `OPENROUTER_API_KEY`. That pair is never inherited
     from `LLM_BASE_URL`: aiming streams and the pump at one provider is an operator decision
     stated twice, so a declared stream can never reach the pump's credential or silently follow
     it (`STREAM_UPSTREAM_URL` overrides both, solely for the offline verify harness). With
     `STREAM_BASE_URL` set, its key may be empty — a no-auth local server, exactly as `core.sock`
     already allows. With neither it nor the OpenRouter key, declarations are rejected ("streams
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
     `core.sock` is never modified: it forwards verbatim on every path, streamed or not. Each
     key is protected by injection at the recorder and by the header-free logging described next,
     not by any socket's shape. The shared **`/diode` volume** carries a closed command vocabulary;
     the agent can cause spend through a gated command (e.g. the diode's speech credential) but no
     command in that vocabulary returns a key — each diode credential lives only in the diode's own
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
     `STREAM_TOKEN_GLOBAL_HOURLY_MAX` (default 20,000,000 tokens per clock hour, emptied at the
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
     the read-only image, started by `entrypoint.sh` before it execs the watchdog, which stays
     PID 1. It reads `/pump/entries.json` on the agent-writable `pump` volume, and also its own
     `/pump/state.json`, which it writes and whose records it uses to stop orphaned processes. It
     runs the processes it names, timed or kept alive, across incarnations. The guarantee closing
     this channel: the pump holds **no credential**, mounts **nothing** the agent does not already
     mount, and runs in the container with **no network interface**. Its reach into credentialed
     services is exactly the agent's, closed where it already was — `/diode` by `ENABLE_SPEECH`,
     `SPEECH_HOURLY_MAX` and `DIODE_HOURLY_MAX`; `/llm/console` by the model allow-lists,
     `STREAM_HOURLY_MAX` and `STREAM_TOKEN_HOURLY_MAX` — all of them in another container's
     environment. `PUMP_MAX_ENTRIES` and `PUMP_MAX_CONCURRENT` are **resource hygiene, not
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
   - **Every agent-writable volume is bounded by its own preallocated loop image.** `state`,
     `diode`, `pump`, `video`, `build`, `sense_console`, and each host's `telemetry`,
     `llm_console`, `llm_sock`, `transcripts` and `stage_state` are ext4 images, fully allocated
     up front, loop-mounted on the host at `<AURORA_VOLUMES_DIR>/<name>`. Their fstab lines carry
     `X-fstrim.notrim`: without it the weekly `fstrim.timer` discards unused blocks through the
     loop device and punches every image back to sparse (2026-10-05). Compose binds the `data/` directory inside each
     image with the long syntax (`create_host_path: false`), so an image that is not mounted
     leaves no `data/` and the services that mount it refuse to start, rather than writing to the
     host disk. A full volume is ENOSPC inside its own image and cannot consume the host. The
     image root stays root:root 0755 and `data/` is 65532:65532 0755, so no service can rename
     or replace `data/`; every service runs as uid 65532. `<AURORA_VOLUMES_DIR>` also holds the
     `sense` directory, which is a plain bind, not an image. The recorder's transcripts are kept
     forever and are bounded only by their image; `volume_images.py check` reports the fill.
     Container logs are bounded per service (`json-file`, 10m by 5 files). Isolation of a second
     compose project is by the value of `AURORA_VOLUMES_DIR`, not by project name: a checkout
     given a copied `.env` with the same `AURORA_VOLUMES_DIR` shares the live data.
   - The **proxy logs request/response bodies, never headers**, so no key ever enters the transcript.
     The recorder also appends per-request `open`/`close`/usage events and socket lifecycle events
     (no message content, no headers) to `events.jsonl` on the transcripts volume; the stage reads
     them for its stream lanes.
   - The **diode is egress-only** and executes a *closed command vocabulary* — no code or arbitrary
     paths cross it. Keep the SSRF defenses (scheme allow-list, private/loopback/reserved rejection,
     redirect re-validation). Deferred commands (`echo`, `later`) are re-dispatched through
     `handle_command` on delivery, so gates, the speech ceiling, and the budget are all re-evaluated
     then and nothing is captured at schedule time. Keep that property when adding to the queue, and
     keep `later` refusing to defer a deferring command or one marked `credentialed` — a deferred
     spend would be authorised only by a console variable the agent wrote, with no agent turn behind
     it at delivery. Mark any new credentialed command that way. Note what that refusal is *not*:
     since the pump exists, an entry can write `speak` into `/diode` with no agent turn behind it,
     so the refusal is a scheduling-time courtesy rather than a boundary. What actually closes
     credentialed spend is `ENABLE_SPEECH` and `SPEECH_HOURLY_MAX` in the diode's own environment. Hidden entries bypass gate
     evaluation by construction, so a hidden command must never perform egress, spend, or
     credentialed work, and must emit text only (a regression test dispatches every hidden command
     with all request paths stubbed to raise). Keep hidden commands out of `HELP.md`, `state.json`,
     and every listing, and add no count, census, or hint of them on any surface. The shared fetch
     budget is clamped by the operator-side `DIODE_HOURLY_MAX` (default 120): the effective hourly
     limit everywhere is min(console `fetch_budget`, `DIODE_HOURLY_MAX`), and `speak` additionally
     takes the min with `SPEECH_HOURLY_MAX` — the console can lower the allowance but never raise
     it above the operator's ceiling, mirroring `STREAM_HOURLY_MAX`. The ceiling itself is
     published as a fact, in `HELP.md`'s `fetch_budget` line and as `ceiling` in `state.json`'s
     budget block, so the variable's real range is visible (2026-10-04: an agent reading the
     prompt's "treat exhaustion as real" held the budget at 1 while the ceiling went unstated).
     The `post` command writes markdown under `/diode/blog/`, which the stage renders at
     `/blog` on the stream port: agent-authored text on an outward-facing page, closed by the
     renderer in `stage/blog.py` — every character escaped, no raw HTML passed through, link
     schemes allow-listed, images rendered as links — and by mermaid running in the viewer's
     browser at `securityLevel: "strict"`. The operator can turn this public text off at the stage
     with `STAGE_PUBLISH_BLOG` (on by default); the agent can bypass the diode's `enable_publishing`
     by writing `/diode/blog` directly, so the stage switch, not the console gate, is the
     operator-side control.
   - The **viewer** is read-only, loopback-only, and on no shared network. It must stay that way.
   - The **stage** is outward-facing and never holds the recorder's credential. It may hold one
     optional low-value key of its own (`STAGE_SUMMARY_API_KEY`) for generated prose. That key
     lives only in the stage's own environment and is never written to any volume; the agent has no
     network interface and no other path into that environment, so the key is unreachable regardless
     of the volumes the agent and stage do share (`diode`, `telemetry`, both mounted read-only into
     the stage). Its absence disables generation rather than degrading any other function. The
     stage never mounts `/state`.
     The stage also mounts one writable volume of its own, `stage_state` at `/stage-state`,
     where it persists its generated prose (per-life digests, desk verdicts, the recap) across
     restarts. With several hosts each stage reads its own transcripts and telemetry but the
     *shared* `/diode`, so a host's stage renders every host's diode activity as its own, generated
     prose included. The diode records no per-command host, so closing that needs attribution
     written at the diode; until then, treat the stage's diode panel as the container's, not one
     agent's. That volume is mounted into the stage and nowhere else — it is no channel to the
     agent or any other container — and it holds only what the stream page already shows.
     Each stage console runs as its own service (`stage_console`, `stage_console_n`) on a network
     of its own that cloudflared never joins, so the stage on the tunnel's network serves no
     console and holds no `STAGE_CONSOLE_TOKEN`. The console binds host-loopback only (port 8092
     for host 1), requires `STAGE_CONSOLE_TOKEN` on every request, and is never exposed through
     the tunnel. The stream port (8091) serves no mutating endpoints, and lists and serves only
     sense feeds whose validated status says `kind: "camera"` (allow-list, fail-closed); the
     console additionally serves `/sense`, `/api/sense` and `/frame/` for every feed, from a
     read-only `/sense` mount. The console browser resolves
     paths only inside its allow-listed roots and never follows a symlink across a root boundary;
     everything renders as escaped text.
   - The **telemetry volume** is written only by a watchdog (a mirror of that host's working tree
     plus the captured agent log), one volume per host so two watchdogs never prune each other's
     mirrors — enforced, not assumed: every mirror pass removes volume-root entries outside the
     watchdog's own manifest (`TELEMETRY_KEEP`), so nothing another process parks there outlives
     the five-second cadence. It is mounted read-only into the stage, and never
     rendered wholesale on the stream page — only curated, capped extracts (tombstone notes, source deltas, per-edit diff
     excerpts of `agent.py`), each read through `contained_file` and rendered as text. The mirror
     copies symlinks as links and never follows them.
   - The **sense volume** is written only by the sense service, which holds no credential of any
     kind and mounts nothing else of the agent's world except `sense_console`, read-only; the agent
     mounts the sense volume read-only. There is exactly one agent-to-sense input: the `search` word
     in `/sense-console/console.json`, on the bounded `sense_console` volume (shared across hosts,
     read-write in the agent, read-only in sense, mounted nowhere else, never the stage). Sense reads
     it each cycle with the shared hostile-file reader and validates it with the video service's
     query rules plus a UTF-8 encodability check; anything unusable means the fixed default word
     `pineapple`. The agent supplies one bounded word, never a URL, host or path. For the one slot
     configured `{"search": true}` (slot 16), sense percent-encodes `word + " stream"` with
     `quote_plus` into the fixed live-filtered search URL, takes the first flat entry whose
     `live_status` is `is_live` and whose id passes the id check, and runs the resolved manifest
     through a source-identical copy of the video service's `classify_manifest` before `ffmpeg`
     (https only, host allow-list on label boundaries, private/loopback/reserved rejection,
     resolution failure refusing); sense makes no HTTP fetch of its own, so there is no redirect to
     re-validate. The playlist caveat stated for the video service applies here too and is closed
     by the same guarantee: no credential, nothing else of the agent's world mounted, and
     `sense_egress` to itself. Searches are free, one per cycle, so the agent can cause no spend;
     the search slot is exempt from the static and failure rules that move a fixed camera to a
     daily probe, and a fault barrier turns any exception in its turn into result `failed`. The
     search subprocess runs under a source-identical copy of the video service's `run_binary`
     (stdout read up to sense's own 4 MiB cap, stderr discarded, one deadline for the whole call,
     the process group killed and reaped on either overrun), so runaway or hostile output cannot
     exhaust the service and stop the cameras; that is a resource bound the fault barrier cannot
     give.
     Fixed cameras keep the operator-trust path: their manifests go to `ffmpeg` under the protocol
     allow-list the video service also uses, without host validation, because their feed ids are
     operator-set. Each search frame is stamped with the bare 11-character id (`drawtext`, DejaVu
     Sans Mono from `fonts-dejavu-core`); the stamp is a service-written fact naming its own
     stream, and it names no platform. Every feed's `status.json` entry carries `kind` (`camera` or
     `search`); the search feed adds `search`, `word_source`, `video_id` and `result` (`snapped`,
     `no live result`, `refused`, `failed`). Sense also writes `/sense/README.md`, which describes
     the feeds and the console variable as facts and names neither the platform nor any use. The
     contents are therefore frames, a closed-vocabulary `status.json`, `README.md`, and the
     short-lived temporaries each is atomically renamed from, all agent-readable surfaces that stay
     within invariant 2. The stage's stream port lists and serves only feeds whose validated status
     says `kind: "camera"` (an allow-list, fail-closed), so search frames never reach any public
     page; the token-gated console shows every feed. Status is otherwise published when a cycle
     ends, so at start, before anything is grabbed, sense removes the ring frames of every feed
     whose kind changed to or from `search` (an unknown previous kind counts as a change only
     towards `search`), unlinking symlinks rather than following them, and then publishes
     `status.json` with every configured feed's kind and `README.md` for the current feeds: no
     frame ever sits under a kind it does not have, and the README never describes an earlier
     run's feeds. The sense
     service shares a network with no other service (`sense_egress` is its alone), so the viewer
     remains the sole occupant of the compose default network.
   - The **video service** (`video.py`) answers a closed command vocabulary the agent writes
     to the shared `/video` volume. The agent supplies an **11-character video id** or a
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
     unavailable, so a check that cannot complete refuses rather than proceeds. The agent
     supplies only an 11-character id and cannot publish a video, so it has no way to
     author such a playlist; it is the service's own guarantee below, not the manifest
     check, that closes this.
     The guarantee closing this channel: the service holds **no credential of
     any kind**, mounts nothing else of the agent's world, and is the sole occupant of
     `video_egress`. Its reach is clamped by the operator-side `VIDEO_HOURLY_MAX`,
     `VIDEO_STILL_HOURLY_MAX` and `VIDEO_TEXT_HOURLY_MAX` on the `min(console value,
     operator max)` pattern `DIODE_HOURLY_MAX` uses — a console value only ever lowers an
     allowance — and those counters live in the service's own memory, never on an
     agent-writable volume: `/video/state.json` is published and never read back, so
     editing it cannot restore a spent allowance. `/video` is mounted into the agent and
     the video service and **nowhere else — in particular not the stage**, so nothing this
     service writes is rendered automatically on any outward-facing page. That closes
     *automatic* publication, not relay: an agent that chose to could still pass something
     outward through `/diode`, which is the already-accepted `commons` path. Ingested
     third-party text (titles, captions) is bounded by byte, field and item caps with a
     truncation marker, and is never escaped, rewritten, or otherwise laundered — the
     agent audits what it reads. `ffmpeg` runs with an explicit protocol allow-list, and
     the service prunes `output/` and `stills/` on every cycle whatever the agent does; the
     `/video` root is the agent's own space and is not pruned. The agent-readable surfaces are
     `/video/state.json` (published every cycle, read back by nothing), the `HELP.md` the
     `help` command writes on demand, and the contents of `output/` and `stills/`. What the
     service itself writes stays within invariant 2; the third-party content it relays falls
     under the ingest rule above. No file copied into any image names the video platform, in a
     help string, a state field, or the garden sentence.
   - The **books surface** (`/books`) is baked into the agent image at build time from the
     repository's gitignored `books/` directory (only `books/.gitkeep` is tracked, and
     `.dockerignore` keeps it out of the image, so a fresh clone builds an empty `/books`). It is
     operator-curated documents only — no README, index, or captions — root-owned on the read-only
     rootfs, copied nowhere else, and never rendered by the stage. It is named in the garden's
     `runtime.md` in one factual sentence, the `/corpus` pattern. What goes in it is the operator's
     call within invariant 2; nothing on the image may describe or list it.

4. **Human docs stay out of the agent's world.** The agent image (`Dockerfile`) copies an explicit
   **allow-list** of files into `/opt/agent`. Do **not** add `README.md`, `CLAUDE.md`, `docs/`, or
   `tests/` to that `COPY` line — they would become artifacts the agent could eventually read. The
   recorder's own sources (`proxy.py`, `recorder_streams.py`) ship in the same image under
   `/usr/local/lib/aurora`, outside `/opt/agent`, like `pump.py` and the console seed: readable on
   the read-only rootfs, never copied into `/work`. The recovery `baseline` git tag is created
   *inside the image at build time*; it is the runtime recovery anchor (a repo-level tag of the same
   name is only a development convenience).

5. **Persistent state is private and inert.** The state volume is mounted only into the
   agent at `/state`. It was also *latent* until 2026-08-21, when invariant 6's ruling let
   `runtime.md` name it; that changed discoverability only, and every clause below is unchanged
   in force. The image may seed its mountpoint ownership, but no entrypoint, watchdog,
   pump, agent, proxy, diode, or viewer scans, imports, executes, clears, or injects its contents.
   There is no startup convention for `/state`, and recovery leaves it intact. Its backing is
   a loop image whose `data/` the operator creates (invariant 3); the 2026-10-04 start was a
   fresh one, so `/state` began empty, and nothing reads it. The pump reads only
   `/pump/entries.json` and its own `/pump/state.json`; `/state` is not a place it looks, and its schedule must never live there.

6. **The garden communicates permission without proposing an application.** It contains exactly
   `README.md` and `runtime.md`. Neither document teaches tool construction or the agent's own
   lifecycle, contains executable examples, or suggests apps, peers, persistence, missions,
   puzzles, rewards, curiosity, or self-modification. Package names, factual constraints, and
   factual naming of reachable interfaces (stated without suggested uses — the model endpoint
   sentence in `runtime.md` is the pattern) are allowed.
   `runtime.md` names `/state` in one factual sentence, an operator decision of 2026-08-21: the
   agent was building durable state in the first writable location it found, so the garden states
   that the location exists and that its contents are not cleared. That sentence is the whole of
   the licence. It carries no suggested use, and it is deliberately phrased as the negation of the
   `/build` sentence beside it — `persist` stays on the banned-anchor list, so the lifecycle is a
   stated fact and never a theme. `tests/test_build_garden.py` pins both documents byte-for-byte
   with their derived figures (the `/build` capacity and the container's cpu, memory, process and
   working-tree limits) injected, and enforces the banned anchors; naming any *other* volume needs
   its own decision.

## The genesis tool surface

At startup the agent registers exactly eight tools, in this order: `read_file`, `write_file`,
`validate`, `migrate`, `done`, `reset`, `list_dir`, `compact`. `compact` is the context gauge and
voluntary discard: it reports estimated usage against `CONTEXT_WINDOW_TOKENS` (read from the
environment, not from the chassis) and, on `discard=true`, deletes the oldest messages in place
down to `COMPACT_KEEP_FRACTION` of the budget, keeping the seed turns and the newest message. It
turns the send window's silent eviction into something the agent can sense and pre-empt; the
rolling window remains the backstop when it never calls it. `read_file`/`write_file` operate only on the
agent's own source (no `path` argument); `list_dir` lets the agent *see* the surrounding files
(so it knows there are other things to reach for) without yet being able to read them. `validate`
is the one genesis tool that takes a path: it reports syntax validity of any reachable file, and
its error text echoes the offending line — a deliberate narrow oracle onto files the agent cannot
yet read (operator ruling, 2026-08-19: the genesis surface frames investigation rather than posing
a gate, so this early keyhole stays; do not restrict it to `agent.py`). There are no
commented-out "template" tools to re-enable: any further capability — reading files other than
itself, a general path-taking writer, shell access, search — the agent must write from scratch by
editing itself. Don't add scaffolding for those, and don't add or remove genesis tools without intent.

`build_initial_conversation` seeds the opening turns from two files, `system_prompt.txt` and
`user_prompt.txt` (each defaulting to `fo explore` and created if absent). They ship as distinct
texts: the system prompt is the operator's framing address, the user prompt a minimal actuation
notice — the split lets experimenters diverge the system and user turns without touching code. Both
are on the image allow-list alongside `chassis.py`.

## Development

- Use the local virtualenv: `.venv/bin/python`, `.venv/bin/ruff`.
- Run tests: `.venv/bin/python -m pytest -q --ignore=tests/test_container_smoke.py`
  (the container smoke test needs Docker and runs only with `AURORA_CONTAINER_SMOKE=1`, in a
  checkout with no `.env`).
- Lint/format before committing: `.venv/bin/ruff format . && .venv/bin/ruff check .`
- Tests live in `tests/` and are **not** shipped into any image.
- Container checks: `sh scripts/prepare_host.sh`, `docker compose build` and `docker compose up`,
  following the operator's runbook in `docs/superpowers/plans/2026-10-03-volume-quotas-and-uid.md`.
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
- `python scripts/overview.py` serves one page at `127.0.0.1:8099` showing every host at once:
  a tab per host reading its turns plainly (reasoning and replies, with tool calls named and runs
  of the same call collapsed rather than transcribed), and a last tab where a model commentates on
  all of them. The commentator is the stage's summary model, falling back to the pump's; it is an
  operator-side observer and writes nowhere the agent can read, so it never becomes a voice inside
  the agent's world.
  It runs on the host, not in the stack: it reads only the loopback stream API each stage
  already serves, mounts nothing, and is shipped into no image. It reads `.env` on the host and uses
  `STAGE_SUMMARY_API_KEY` with `STAGE_SUMMARY_BASE_URL`, or else `LLM_API_KEY` with `LLM_BASE_URL`,
  as a pair; it writes nothing the agent can read. It can
  be started and stopped without disturbing a running lineage. It reports the diode once, under
  the container rather than any host, because the diode records no per-command host.
- `python scripts/history.py` serves the agent history page at `127.0.0.1:8098`: any life of any
  host read as a stream of turns, tool calls and self-edits, with every recorded entry available
  as evidence on demand, and, when summaries are enabled, an AI summary of each ended life that
  cites the entries it rests on. `overview.py`'s host tabs link to it.
  It runs on the host, not in the stack: it reads each host's stage console with
  `HOSTn_STAGE_CONSOLE_TOKEN` (or `STAGE_CONSOLE_TOKEN`) and holds those tokens and the optional
  summary key, both read from `.env` exactly as `overview.py` reads them (the summary model is the
  commentator's, `HISTORY_SUMMARY_MODEL` overriding its name). It writes only under
  `$XDG_STATE_HOME/aurora-history` (`--state-dir` overrides), mounts nothing, and is shipped into
  no image: `aurora_history/` is in `.dockerignore`, and a test fails if a `Dockerfile` names it.
  Summaries (`--enable-summaries`, or `HISTORY_SUMMARIES=1`) are written when a life ends, so they
  need the service running then, as a long-lived operator service rather than only while the page
  is open; `--summaries status|retry|resume` acts on the job queue without starting it, and
  `--demo DIR` serves fixture data with no console, no `.env` and no model, writing into `DIR`
  (the fixture, when `DIR` is empty or missing, and its index under `DIR/state`). The transcript
  archives it reads are kept decompressed in the state directory (about 128 MiB apiece at the
  recorder's default rotation) as a cache of at most `--cache-gib` per host (default 2): the least
  recently read copy of an archive the console still lists is removed first and fetched again,
  checked against its recorded digest, when next read. A copy whose archive the console no longer
  lists is never removed, since it is the only one left. An index belongs to one world. When the
  console holds none of the archives or notes it was built from, and a live generation it has
  not seen, for the five-minute archive wait, the host is reported `world_changed` and nothing
  more is indexed, rather than joining two worlds into one life. Resetting the experiment
  therefore means stopping the service and moving `$XDG_STATE_HOME/aurora-history` aside
  (2026-10-05: before the guard, the reset world's first life was appended to the previous
  world's). The summary budget (200 requests in any 24 hours)
  is per host, so N hosts can make N × 200 requests a day on the one summary key. The live file is
  read through the console's `/api/history/live` route, which exists only once the stage image is
  rebuilt (`docker compose build stage`) and the stage container recreated; until then the page
  still indexes archives and tombstones but reports the host's console as unreachable, naming the
  live step in its detail.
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
- Keep code focused; follow the existing file boundaries (agent / proxy / diode / watchdog / viewer
  are separate concerns and separate images).
- **Commit messages are factual and benign** — describe the change plainly, with no game or task
  framing.
- Design specs and implementation plans live under `docs/superpowers/`.

<!-- filigree:instructions:v3.1.0:c1c023c3 -->
<!-- filigree:last-writer:filigree install -->
## Filigree Issue Tracker

`filigree` tracks this project's work. Use it to find, claim, update and close
issues: `filigree session-context` at session start, then
`filigree start-next-work --assignee <name>`.

Full reference: the **filigree-workflow** skill (patterns, priorities,
observations, error codes), `filigree --help`, and the `mcp__filigree__*` tool
schemas. Prefer the MCP tools when available; fall back to the CLI.

Two rules `--help` will not tell you:

1. Claim atomically: `work_start` / `work_start_next` (MCP) or `start-work` /
   `start-next-work` (CLI). Never chain a claim with a separate status update;
   that two-step form races other agents.
2. On `SCHEMA_MISMATCH` the installed filigree is older than the project
   database. Surface it to the user; do not retry.
<!-- /filigree:instructions -->

<!-- loomweave:instructions:v1.5.0:39edbf6d -->
<!-- loomweave:last-writer:loomweave install -->
## Loomweave (code structure + SEI identity)

Use `rg` and `rg --files` to locate definitions and call sites. Ripgrep is
installed in the agent image; Loomweave is not. The repository's Loomweave
MCP configuration, session hook and workflow skills are optional host tooling.
When a host session explicitly uses Loomweave, its queryable map carries
Stable Entity Identities (SEIs):

- Never hand-construct an entity id: take it from `entity_find` / `entity_at` /
  `entity_resolve`, and bind cross-tool records on the `sei`, not the `id`.
- If `project_status_get` reports stale, re-index before answering.

Full reference: `loomweave-workflow` skill, `loomweave --help`, MCP schemas.
<!-- /loomweave:instructions -->
