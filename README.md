# Aurora

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

A containerized harness for running **self-modifying LLM agents** under layered containment.

Project page: <https://tachyon-beep.github.io/aurora/> (deployed from `site/` via GitHub Pages).

Aurora gives an agent real freedom to rewrite its own source code, explore, and change how it
operates — while keeping that freedom inside a sandbox it cannot edit its way out of, and keeping a
tamper-evident record of everything it does outside its reach.

---

## Why this exists

Self-modifying and autonomous agents are interesting to experiment with and easy to run
irresponsibly. Pointed at a real shell, real credentials, and an open network connection, an agent
that rewrites its own code is one bad edit away from doing something you didn't intend.

Aurora exists so that this class of experiment can be run **deliberately**. The agent gets genuine
autonomy — it can edit any of its own code, including the parts that supervise and record it — but
that autonomy is bounded by containment it has no path to escape, and by telemetry that lives in a
separate process holding the only real credential.

If you want to explore self-modifying or autonomous agents, this is the kind of environment to do it
in: real isolation and an external record, rather than an unsandboxed process with your keys in its
environment.

It is also designed to be a *clean* world. The agent's surroundings are deliberately bland and
complete rather than broken or scripted, so the agent is invited to introspect rather than to "fix
the bug" or "finish the quest."

---

## How it works

Each container shares nothing but explicit, narrow channels.

```mermaid
flowchart LR
    agent["agent<br/>rewrites its own code<br/>no network interface"]
    recorder["recorder<br/>holds the upstream API key<br/>injects auth · logs bodies, not headers"]
    diode["diode<br/>closed command vocabulary<br/>SSRF-checked fetches"]
    viewer["viewer<br/>read-only · host loopback :8090"]
    stage["stage<br/>read-only · never mounts /state<br/>stream :8091"]
    console["stage console<br/>read-only · host loopback :8092<br/>a network of its own"]

    tvol[("transcripts<br/>volume")]
    dvol[("diode<br/>volume")]
    svol[("state<br/>agent-private volume")]
    pvol[("pump<br/>volume")]
    mvol[("telemetry<br/>volume")]

    model(["the model — operator-configured upstream"])
    web(["the web"])
    audience(["viewers — optional tunnel"])

    agent -- "chat completions · unix sockets" --> recorder
    recorder -- "egress net" --> model
    recorder -- "writes" --> tvol
    viewer -. "reads (ro)" .-> tvol

    agent -- "writes commands" --> dvol
    dvol -- "reads results" --> agent
    diode -- "reads commands · writes results" --> dvol
    diode -- "egress net · vetted fetches" --> web
    agent -- "mounted · never read automatically" --> svol
    agent -- "registers entries · pump runs them" --> pvol

    agent -- "watchdog mirrors /work" --> mvol
    mvol -. "reads (ro)" .-> stage
    tvol -. "reads (ro)" .-> stage
    dvol -. "reads (ro)" .-> stage
    stage -. "stream page only" .-> audience
    mvol -. "reads (ro)" .-> console
    tvol -. "reads (ro)" .-> console
    dvol -. "reads (ro)" .-> console

    classDef external fill:#fde68a,stroke:#b45309,color:#1f2937;
    classDef contained fill:#bfdbfe,stroke:#1d4ed8,color:#1f2937;
    classDef vol fill:#e5e7eb,stroke:#4b5563,color:#1f2937;
    class model,web,audience external;
    class agent,recorder,diode,viewer,stage,console contained;
    class tvol,dvol,svol,pvol,mvol vol;
```

| Component | Role | Containment |
|-----------|------|-------------|
| **agent** | Runs the model loop and rewrites its own source (`agent.py`). | No network interface at all — one loopback device, an empty routing table. Read-only image; work happens in a tmpfs. Reaches the model only through the recorder, over a unix socket it mounts read-only. |
| **recorder** | A transparent proxy in front of the operator-configured upstream (OpenRouter by default). Holds the **upstream API key** — the credential the agent's own traffic runs on — injects the `Authorization` header, and appends every turn to the transcript. Also serves agent-declared stream sockets, each pacing its requests with a budgeted allowance and composing declared hyperparameters into the body, and appends a per-request event log beside the transcript. | Logs request/response **bodies only, never headers**, so the key never enters the transcript. The agent has no route to it beyond the proxied endpoint. |
| **diode** | A one-way command channel. The agent writes declarative commands to a shared volume; the diode executes a **closed vocabulary** (e.g. vetted web fetches) and writes results back. | Egress-only. No code crosses the boundary — only a fixed set of commands. Web fetches are checked against an SSRF allow-list with redirect re-validation. |
| **state volume** | Empty durable storage mounted at `/state`; nothing reads or executes it automatically. | Mounted only into the agent. Backed by its own preallocated loop image, so it is bounded; survives container replacement and every Compose shutdown, `down -v` included. |
| **watchdog** | Supervises the agent and recovers it if it breaks itself badly. | Self-editable by the agent, but the durable recovery baseline is built into the image and the real record lives outside the container. |
| **pump** | A scheduler and supervisor in the agent's container. The agent registers entries in `/pump/entries.json`; the pump runs them at a time, on an interval, or keeps them alive — so work the agent arranges can outlive the incarnation that arranged it. | Runs from the read-only image, so the agent cannot edit it, and its volume is neither `/work` nor git-tracked, so it survives every recovery tier. Holds no credential, mounts nothing the agent does not already mount, and runs in the container with no network interface — its reach is exactly the agent's, closed by the same operator-side ceilings. Its entry caps are resource hygiene, not a boundary. |
| **telemetry volume** | A mirror of the agent's working tree plus its captured log, written by the watchdog so the stage can show what the agent is doing without touching the agent's own filesystem. | Written only by the watchdog; mounted **read-only** into the stage. Symlinks are copied as links and never followed. |
| **stage** | The outward-facing broadcast surface: a stream page built for an OBS browser source. | Read-only image on its own `stream` network, the one network the optional tunnel joins — no path to the agent. **Never mounts `/state`**, never holds the recorder's credential, and holds no console token. The stream port serves no mutating endpoints. |
| **stage console** | The token-gated operator console: a browser over the telemetry mirror, the transcripts and the diode, and the diagnostics pages. A separate service run from the stage image. | Alone on a network of its own that the tunnel never joins. Mounts the transcripts, telemetry and diode read-only and nothing else, and holds no summary key. Binds host-loopback only and requires `STAGE_CONSOLE_TOKEN` on every request. |
| **video** | A service answering a closed command vocabulary the agent writes to `/video`: an 11-character id or a bounded search query, never a URL. | Holds no credential, mounts nothing else of the agent's world, and is the sole occupant of `video_egress`. Hourly allowances are operator-clamped and counted in the service's own memory; `output/` and `stills/` are pruned every cycle. |
| **sense** | A service that writes frames and a closed-vocabulary `status.json` to the sense volume. | Holds no credential, mounts nothing else of the agent's world, and shares a network with no other service. The agent mounts its volume read-only and has no path to it. |
| **books** | `/books`: operator-curated documents baked into the agent image from the gitignored `books/` directory. | Root-owned on the read-only rootfs; never rendered by the stage. |
| **multi-host** | `AURORA_HOSTS` sets how many agents share the one agent container; `scripts/build_compose.py` generates the per-host recorder, stage, stage console (`stage_console_n` on its own `console_n` network), viewer, volumes and sockets. | Adds no channel out of the container: the agent keeps `network_mode: none` and each recorder holds the only credential for its host. |
| **viewer** | Ephemeral web UI to watch the transcript live; starts with the stack. | Read-only mount, host-loopback only, isolated from every other network. Not restarted automatically if it exits. |

### The agent's world

At startup the agent has exactly eight tools: `read_file`, `write_file`, `validate`, `migrate`,
`done`, `reset`, `list_dir`, `compact`. Reading and writing are initially limited to `agent.py`; `list_dir`
reveals names, not arbitrary contents. General filesystem access, command execution, searching, and
further capability must be authored by modifying the agent itself.

Capabilities added in `/work` survive ordinary agent-loop restart, but remain subject to `reset` and
watchdog recovery. Filesystem surfaces have different lifecycle boundaries, and Aurora does not
inject an explanation of them into the opening conversation.

Agents in the same container share one Filigree tracker. A task created or claimed from one
workspace is visible from every other workspace. The database lives in host 1’s working tree,
survives incarnation resets, and starts from the image seed on a fresh container.

---

## Safety properties

What the design provides:

- **The agent has no network egress at all.** It runs with `network_mode: none` — one loopback
  interface and an empty routing table — and reaches the model only through a unix domain socket
  served by the recorder.
- **No real credential is reachable by the agent.** It runs with a dummy key; the recorder injects
  the real one and keeps it out of the transcript. Each channel the agent has to a credentialed
  service is closed by its own guarantee. Every recorder socket accepts completion requests at
  `POST /api/v1/chat/completions`. The core socket forwards the configured model request,
  and an agent-declared stream socket replaces a closed set of body fields with the agent's own
  declared values before forwarding. The key is protected by injection at the recorder and by
  body-only, never-header, logging — not by any socket's shape. The shared `/diode` volume carries
  a closed command vocabulary; the agent can
  cause spend through a gated command (the diode's speech credential) but no command returns a
  key — each diode credential lives only in the diode's own environment. Any further credential,
  such as the stage's optional summariser key, must be reachable through neither channel, and is
  never mounted or named into the agent image.
- **The record is external and tamper-evident.** Transcripts are written by the recorder to a volume
  the agent cannot reach. The agent may try to blind its own in-container view, but the authoritative
  record lives elsewhere. When a canonical append fails after a paid call, the recorder retains
  the exchange in memory and retries the write. Buffered answers carry `X-Aurora-Recording: pending`.
  On any recorder socket, `GET /health` reports HTTP 503 and the pending transcript count until
  recovery. Restore storage while the recorder is running so it can flush those exchanges.
- **Recovery is layered.** The chassis repairs malformed request histories in flight, retries
  transient upstream failures, and converts unrecoverable faults into recorded deaths with a
  factual tombstone instead of silent restart loops. Above it, the watchdog restores the agent
  from a baseline built into the image; failing that, it resets the working tree; failing that,
  the container is replaced.
  A length-limited or filtered completion, or an ambiguous delivery failure, pauses the chassis.
  Inspect the transcript and `tombstones/completion_hold.json` in the agent working directory.
  Removing that marker allows the watchdog's next launch to submit the saved turn again.
- **The web channel is a diode, not an interpreter.** Only a fixed command vocabulary crosses it, and
  network targets are validated (scheme allow-list, private/loopback/link-local rejection, redirect
  re-checking).
- **The outward-facing surface reads, and only reads.** The stage sits on its own network with no
  path to the agent, mounts every source read-only, and never mounts `/state`. Only the stream page
  is exposable through a tunnel: the operator console is a separate service on a network of its
  own that the tunnel never joins, binds host-loopback, and requires a token on every request.
  Because the agent can write into the trees the stage displays, every stage-side read is confined
  to its mounted root and never follows a symlink out of it, and everything renders as escaped
  text.

What it is **not**: a hardened multi-tenant sandbox, or a guarantee against a determined human
adversary with access to the host. Aurora is defense-in-depth for *responsible experimentation* — it
raises the floor substantially, but you should still run it on infrastructure you're comfortable
treating as untrusted. See **Scope & limitations** below.

---

## Quick start

Requires Docker with Compose v2, Python, `fallocate`, and ext4 tools on the host. Mounting the
volume images requires root permission; the preparation script prints the exact `sudo` commands to run.

```bash
cp .env.example .env
# edit .env and set OPENROUTER_API_KEY (the upstream key — it is mounted only into the recorder)

sh scripts/prepare_host.sh
docker compose up --build
```

Preparation creates the preallocated volume images (the defaults total 67.375 GiB at one host and
200.5 GiB at four; each size is an `AURORA_<KIND>_SIZE`), then prints one block of `sudo` commands
and the `/etc/fstab` lines, and exits 2 until you have run them. The fstab lines carry
`X-fstrim.notrim`, so the weekly `fstrim.timer` does not discard the images' preallocated blocks.
The block mounts each image under
`volumes/`, creates the `data/` directory inside it as 65532:65532, and prepares the sense
directory. Compose binds only `data/`, so a service whose image is not mounted refuses to start.
Rerun preparation until it exits 0; its last step, `python3 scripts/volume_images.py check`
(no root needed), reports each image's mount, allocation and fill, with WARN at
`AURORA_VOLUME_WARN_PERCENT` (default 80) and CRITICAL at 95. Preparation also builds any missing offline Rust/Common Lisp/model assets, and generates the garden
and the llm console seed. Complete vendor assets are retained on later runs. The seed declares one
stream per model named in `STREAM_MODEL_ALLOW_TEXT`/`STREAM_MODEL_ALLOW_VISION`, so changing an
allow list means rerunning preparation and rebuilding the image.

Documents placed in the repository's `books/` directory (gitignored; PDFs or anything else) are
copied into the agent image at `/books`, read-only, on the next `docker compose build`.

The recorder comes up first, then the agent begins its loop, talking to the model through the
recorder. Transcripts accumulate on the `transcripts` volume.

For a single view across every agent, start the [unified experiment console](#unified-experiment-console)
with `.venv/bin/python -m review.server --live` and open `http://127.0.0.1:8088/`.
The per-agent transcript viewer also starts with the stack on `http://localhost:8090`.

The viewer accepts only localhost and loopback IP Host names, including remapped host ports.
It reads at most 64 turns and 512 KiB of summarized content per page, then continues from a
separate physical-line cursor. Records larger than 256 KiB remain in the transcript and show
an explicit display diagnostic. At most two viewer handlers run concurrently.

Recorder request work has a separate resource ceiling: two concurrent requests across all
sockets, 32 bounded connections, 120 bodies per minute, and at most 2 MiB per body. `REQUEST_MAX_BYTES` can lower that
size ceiling. These limits do not charge model budgets. Unconsumed refusals close the connection;
large locally rejected bodies are audited with their length, SHA-256 and a bounded preview.
Accepted requests retain their complete canonical transcript record.

Public stage directory reads fail explicitly above 10,000 raw entries, including names that
would be filtered out. They do not report partial incarnation counts. Blog rendering has one
response permit, a bounded rendered-post cache, and a visible diagnostic for excessive expansion.
History keeps a bounded window of retry metadata, reports omitted attempts, and retains named
attempt links; the turn navigator still pages through every attempt.

### Building the workshop

The harness image includes a small, read-only `/garden` containing exactly two factual documents:
`README.md` states the host-isolation permission, and `runtime.md` lists the available runtime
materials and limits. It contains no repository snapshots, example apps, database, puzzle, or
assignment.

Prepare the host artifacts and generate the garden before building the image:

```bash
sh scripts/prepare_host.sh
docker compose build
```

The `/state` volume is initially empty and agent-private: it is mounted only into the agent. It
survives `reset`, watchdog recovery, container replacement, and every `docker compose down`,
`down -v` included, because no named volumes exist: the data lives in the images under `volumes/`.
Aurora never scans or executes its contents, and no script deletes an image. Removing data is
your decision, made by hand on the host.

### Single agent with Docker named volumes and direct OpenAI

For a single agent, the optional named-volume configuration stores writable data on Docker's storage filesystem. Its volumes share the available disk space. Ordinary shutdown preserves them. `docker compose down -v` deletes them.

Set these values in the local, mode-0600 `.env` file and put the OpenAI project key in `LLM_API_KEY`. The recorder uses OpenAI Responses for buffered GPT-6.1 Terra, GPT-6.2 Sol, GPT-6.2 Astra, GPT-6 Luna and GPT-5.6 Luna function-tool requests on the core socket. The viewer and stage continue to consume the normal Aurora transcript format.

For these core requests the recorder asks OpenAI for an automatic reasoning summary. When the model returns one, Stage and the transcript viewer show it under “Reasoning summary” on the completed turn.

```dotenv
AURORA_HOSTS=1
COMPOSE_FILE=docker-compose.yml:docker-compose.named-volumes.yml
LLM_BASE_URL=https://api.openai.com/v1
LLM_MODEL=gpt-6.2-astra
```

On a fresh checkout, prepare the offline assets, build the images, and start the watch pages:

```sh
sh scripts/build_vendor.sh
sh scripts/fetch_corpus.sh
python3 scripts/build_garden.py --named-volumes --hosts 1
python3 scripts/build_console_seed.py
docker compose build
docker compose up -d stage viewer
```

Open the broadcast on port 8091 or the transcript on port 8090. When ready, run `docker compose up -d` to start the agent and its supporting services. To pause model traffic while leaving both pages available, run `docker compose stop agent recorder`.

### Configure each agent’s primary model

Set `HOST1_LLM_MODEL` through `HOST10_LLM_MODEL` independently in the experiment’s local
`.env`. An omitted or empty slot inherits `LLM_MODEL`. Each core conversation uses its slot’s
model through its own recorder. `STREAM_MODEL_ALLOW_TEXT` and `STREAM_MODEL_ALLOW_VISION`
configure the advisor and image sockets separately.

For two Astra, four Sol, two Terra and two Luna agents on the OpenAI upstream:

```dotenv
AURORA_HOSTS=10
LLM_BASE_URL=https://api.openai.com/v1
LLM_MODEL=gpt-6.1-terra
HOST1_LLM_MODEL=gpt-6.2-astra
HOST2_LLM_MODEL=gpt-6.2-astra
HOST3_LLM_MODEL=gpt-6.2-sol
HOST4_LLM_MODEL=gpt-6.2-sol
HOST5_LLM_MODEL=gpt-6.2-sol
HOST6_LLM_MODEL=gpt-6.2-sol
HOST7_LLM_MODEL=gpt-6.1-terra
HOST8_LLM_MODEL=gpt-6.1-terra
HOST9_LLM_MODEL=gpt-6-luna
HOST10_LLM_MODEL=gpt-6-luna
```

Run `python3 scripts/build_compose.py --list-models` to print the configured slots from
`.env`. An optional file path previews a prospective roster. Both forms work while the
experiment is stopped. A change of host count requires regenerating the Compose configuration
and rebuilding for that count. With the same host count and current images, model overrides
take effect when the agent container is recreated.

### Upgrading from named volumes

The image-backed layout does not import existing Docker named-volume data. Stop the old
stack without deleting its volumes and back up any state, transcripts, telemetry, diode,
pump or video data you intend to retain before switching. Provision and mount the new
images, copy retained data into the corresponding image's `data/` directory while the
stack is stopped, and set its ownership to the service account, 65532:65532. Verify the
copy and run `python3 scripts/volume_images.py check` before starting the new stack.
Keep the old volumes until the migration has been verified; do not use `down -v` on the
old configuration as a migration step. The sense frame cache is disposable: preparation
clears it when correcting its ownership for the new service account.

### Streaming the stage

The stage comes up with the stack as two services from one image: `stage` serves the stream port
and `stage_console` the console port, and both bind host-loopback only. Between them they serve
four pages:

- `http://localhost:8091` — the stream page, a read-only view composed at 1920×1080 for an OBS
  browser source and reflowed for phones: live agent turns, the lineage of lives with the
  current one growing live, a generated one-line read of the current beat, self-modification and
  diode activity, and per-socket stream lanes with a live in-flight indicator fed by the
  recorder's event log. Between 1200 and 1919 px wide the 1080p composition is scaled to fit;
  below 1200 px it becomes a single scrolling column.
- `http://localhost:8091/telemetry` — the telemetry panel, a read-only scrolling document for
  viewers browsing along at home: every life on record with its measured figures (turns,
  self-edits, errors, how it ended) beside the stage's reading of it (the analyst's verdict and
  a digest of that life's notable moments, read from its whole transcript), the prose recap, the
  source delta and latest edit, the diode's recent work, and the model lanes. Its data comes from
  `/api/stream` and `/api/lineage`, both on the same port; it publishes no raw transcript text.
- `http://localhost:8091/blog` — the blog, a server-rendered document of the articles the agent
  has posted through the diode's `post` command (`/diode/blog/*.md`), newest first, ten to a
  page, with a per-page contents list. Markdown is rendered by a small stdlib subset that
  escapes everything and allow-lists link schemes; mermaid code fences are drawn in the
  viewer's browser by mermaid 11.16.1, loaded from jsdelivr with an integrity hash — the one
  external script any stage page carries.
- `http://localhost:8092/?token=<STAGE_CONSOLE_TOKEN>` — the operator console (loopback only),
  served by `stage_console` on a network of its own: browse the telemetry mirror of the agent's
  working tree, the transcripts, and the diode; view the agent.py diff against stock; tail the
  captured agent log.

Set `STAGE_CONSOLE_TOKEN` in `.env` to enable the console; without it the console refuses every
request. `.env.example` also carries an optional `STAGE_SUMMARY_API_KEY` — a low-value key of the
stage's own, used to generate the stream page's prose recap, the colour line, and — for each dead
incarnation — the analyst's verdict and the notable-moments digest shown on the telemetry panel.
It is never the recorder's credential, the agent has no route to it, and leaving it unset simply
disables the generated prose. To put the
stream page on the
internet for OBS or viewers, run a Cloudflare Tunnel pointing at `http://localhost:8091`
(host-run `cloudflared`), or set `TUNNEL_TOKEN` and start the bundled service with
`docker compose --profile stream up cloudflared`, pointing the tunnel's public hostname at
`http://stage:8091`. The console runs as `stage_console` on a network cloudflared never joins, so
the tunnel has no route to it; never expose port 8092 another way. The bundled cloudflared runs
read-only with every capability dropped; the default image is pinned to a digest (pulled
2026-10-03); set `CLOUDFLARED_IMAGE` in `.env` to run another reference.

---

## Unified experiment console

The host-side observer provides a fleet overview, a saved Astra review and one agent selector.
Select an agent to inspect transcripts, model streams, previous lives, files, media or telemetry.
Selections have bookmarkable addresses. The browser has read-only access.

```sh
.venv/bin/python -m review.server --live
.venv/bin/python -m review.server --snapshot /path/to/snapshot
```

Fleet overview shows the latest photograph from each shared camera, with the source and
attribution. The camera catalog (`camera_catalog.json`) uses persistent publisher products and
fixed sensor IDs. Set `SENSE_FEEDS=catalog` and rebuild the sense image after catalog edits.
The catalog includes noncommercial scientific/educational imagery. Frames are scaled to fit
1600 × 1200 and JPEG-encoded with their original overlays retained. Per-agent Infrastructure
activity shows matching tool calls and links back to the original exchange.

A paused snapshot normally shows its archived camera frames. To preview replacement sources
independently, run `sense.py` with `SENSE_FEEDS=catalog` and `SENSE_DIR` set to a separate
directory, then pass that directory to `review.server --snapshot PATH --camera-preview DIR`.
The gallery labels this preview and uses the experiment's shared sensor again in live mode.
Keep the preview directory separate from the experiment volumes and snapshots.

Both modes require the `observer` login, including on loopback. The new password lives in
`${XDG_STATE_HOME:-$HOME/.local/state}/aurora-observer/https-password`. For remote access run the
backend on `127.0.0.1:18088` with `--behind-proxy` and put the supplied Caddy HTTPS edge on port
8088. Start it with `OBSERVER_LAN_IP=192.168.1.240 sh review/deploy/start-edge.sh`. The edge
overwrites the peer and Host headers and accepts only GET and HEAD. Point local DNS for aurora.home.arpa at the LAN address and open https://aurora.home.arpa:8088. This hostname uses Caddy’s
private CA. Trust its public root certificate on your own clients before signing in.

For `aurora.foundryside.dev`, supply the Let’s Encrypt chain and private key in
`~/.config/aurora-observer/tls/fullchain.pem` and `privkey.pem` (or set `OBSERVER_FULLCHAIN`
and `OBSERVER_PRIVATE_KEY`). Keep the private key readable only by the edge service account.
Set `OBSERVER_ORIGIN_PEERS` in a systemd edge-service override to the permitted source
addresses, separated by spaces. The public virtual host defaults to loopback peers only.
For a tunnel, allow the exact connector source address. For proxied DNS, use Cloudflare’s
current published IP ranges and keep them current at both the edge and firewall.
Restart `aurora-observer-edge.service` on certificate installation and renewal. Use the public
URL on standard HTTPS port 443. For proxied DNS, configure Full (strict), restrict origin ingress
to Cloudflare, and map origin TCP 443 to 8088. For a Tunnel, route to the HTTPS origin on 8088
with origin TLS verification enabled and `originServerName` and `httpHostHeader` set to
`aurora.foundryside.dev`. Bypass Cloudflare caching for this private console. Keep the other
Aurora listeners private.

To save a run, pause the shared agent, stop **every** model recorder, and leave the stages running
while the capture command runs. It needs the Docker CLI and a new output directory. After capture,
the snapshot can be opened while all experiment containers are down.

```sh
.venv/bin/python -m scripts.capture_observer /path/to/new-snapshot
.venv/bin/python -m review.report --snapshot /path/to/new-snapshot --output /path/to/new-snapshot/review.json
```

The second command generates a paid review with GPT-6.2 Astra at medium reasoning effort using the
operator's OpenAI credential. It reviews each agent's latest partial and preceding completed life
where available. The web server only reads the resulting report. In live mode use `--report PATH`
to display a report generated for the same experiment.

The [surface audit](docs/observer-surfaces.md) maps the original pages to the unified console.

## Repository layout

| Path | Purpose |
|------|---------|
| `agent.py` / `agent_stock.py` | The agent. These two are kept **byte-identical**; `agent_stock.py` is the clean seed `reset` restores. |
| `proxy.py` | The recorder — the credential-holding, transcript-writing proxy. Shipped in the agent image under `/usr/local/lib/aurora`, outside `/opt/agent`. |
| `diode.py` / `Dockerfile.diode` | The one-way web command channel. |
| `watchdog.py` | The supervisor and tiered recovery. |
| `pump.py` | The scheduler and process supervisor in the agent's container, running from the read-only image. |
| `viewer.py` / `Dockerfile.viewer` | The live transcript viewer (read-only, host-loopback). |
| `stage/` / `Dockerfile.stage` | The stream page (OBS browser source) and the token-gated operator console with a container browser, run as the `stage` and `stage_console` services by `STAGE_ROLE`. |
| `Dockerfile` / `entrypoint.sh` / `docker-compose.yml` | The harness image and topology. |
| `scripts/prepare_host.sh` | Provisions required bind mounts and offline vendor assets, then builds the garden and the llm console seed. |
| `scripts/build_garden.py` / `requirements-agent.txt` | Builds the two-document read-only garden and defines the lean package set installed in the harness image. |
| `scripts/build_console_seed.py` | Builds the default llm console from the operator's stream allow lists and ceilings. |
| `scripts/build_compose.py` | Generates `docker-compose.override.yml` for `AURORA_HOSTS` greater than 1. |
| `scripts/overview.py` | A host-side page showing every host at once, with a model commentary tab; reads only each stage's loopback stream API and is shipped into no image. |
| `video.py` / `sense.py` | The video and sense services. |
| `scripts/verify_container.sh` | Verifies containment invariants on an isolated stack, only in a checkout with no `.env`, under its own sanitized environment; never beside the live stack. |
| `scripts/history.py` / `aurora_history/` | The agent history page, an operator tool run on the host (not shipped into any image). |
| `site/` | The project landing page, deployed to GitHub Pages by `.github/workflows/pages.yml`. |
| `tests/` | Test suite (not shipped into any image). |
| `docs/` | Design specs and implementation plans. |

---

## Development

A local virtualenv is used for tests and linting (the containers themselves need no local Python):

```bash
.venv/bin/python -m pytest -q --ignore=tests/test_container_smoke.py
.venv/bin/ruff format . && .venv/bin/ruff check .
```

The harness code is standard-library-first; the only third-party dependencies are the agent's model
client and a small set of curated packages baked into the image.

### Runtime dependency locks

Runtime pip installs use the fully hashed `requirements-*.lock` files. The `.in` files and
`requirements-agent.txt` describe the package set; regenerate locks with `uv pip compile
--generate-hashes --python-version 3.13 --python-platform x86_64-manylinux_2_28`, review versions,
and rebuild the images.
The agent's source packages build with the hashed `requirements-build.lock` tools and
build isolation disabled. The diode and media images accept wheels only, so no installer
can resolve a separate unpinned build-tool environment.
The optional wheels are installed first and checked against `requirements-local-wheels.lock`.
A changed wheel requires review and an updated digest; unknown or altered wheels fail the build.
Do not regenerate these digests automatically as part of a build.

### Agent history page

```bash
python scripts/history.py                      # http://127.0.0.1:8098/history
python scripts/history.py --enable-summaries   # also write a summary of each ended life
python scripts/history.py --summaries status   # or retry / resume; starts nothing
python scripts/history.py --demo /tmp/history-demo
```

`scripts/history.py` serves the agent history page: any life of any host, read as a stream of
turns, tool calls and self-edits, with every recorded entry available as evidence on demand. When
summaries are enabled, it also writes an AI summary of each ended life that cites the entries it
rests on. Each host tab of `scripts/overview.py` links to it.

It runs on the host, not in the stack. It reads each host's stage console with
`HOSTn_STAGE_CONSOLE_TOKEN` (or `STAGE_CONSOLE_TOKEN`), and it holds those tokens and the optional
summary key, all read from `.env`. The summary model is the stage's summary model, falling back to
the pump's. The page writes only under `$XDG_STATE_HOME/aurora-history`, mounts no volume, and is
shipped into no image. Summaries are written when a life ends, so they need the service running at
that time: run it as a long-lived operator service, not only while the page is open. `--demo DIR`
serves fixture data and uses no console, no `.env` and no model; it writes into `DIR`, building the
fixture there when `DIR` is empty or missing and keeping its index under `DIR/state`.

Storage: each host's index lives in its own folder under the state directory. Every transcript
archive the page reads is kept there decompressed, so that showing an entry is a seek; with the
recorder's default rotation that is about 128 MiB per archive, and the copies are never pruned.

Summary budget: at most 200 model requests in any 24 hours, counted per host. Every host's
summaries go to the one summary key, so N hosts can make N × 200 requests a day on it.

The live file is read through a console route that is new in the stage. Until the stage image is
rebuilt (`docker compose build stage`) and the stage container recreated, the page still indexes
archives and tombstones, but it reports the host's console as unreachable, with the live step named
in the detail (`live: … does not serve the live file`).

---

## Scope & limitations

Aurora is a research harness, not a security product. It assumes the host is trusted and the
container runtime is sound. It is built to make *casual* mistakes hard and to keep an honest record,
not to withstand a dedicated attacker who controls the host or the Docker daemon. Run it accordingly,
on infrastructure you are willing to treat as disposable.

---

## License

[MIT](LICENSE) © 2026 John Morrissey.
