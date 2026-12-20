# Aurora

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

Aurora is a Docker Compose setup for running an LLM agent that can edit its own source code. The
agent runs in a container with no network interface. It reaches the model through a separate
proxy that holds the API key and records every request and response. The diode handles web and media retrieval.
The agent, video and camera containers have no external network connection.

It is a personal research project, built to watch what an open-ended, self-modifying agent does
over long runs when it is given no task. It is not a framework or a library, and it is not
designed to be embedded in other software.

Project page: <https://tachyon-beep.github.io/aurora/> (built from `site/`).

## Status

- Experimental. It has been developed and run by its author on Linux, against OpenRouter and
  OpenAI-compatible endpoints.
- The host test suite is extensive, but the full stack needs Docker, root access to mount loop
  images, and roughly 67 GiB of preallocated disk at the default sizes. There is no CI for the
  tests; only the project page is deployed by a workflow.
- Interfaces, file layouts and defaults change without notice.

## What the agent starts with

The agent begins with eight tools: `read_file`, `write_file`, `validate`, `migrate`, `done`,
`reset`, `list_dir` and `compact`. `read_file` and `write_file` only operate on its own source,
`agent.py`. `list_dir` shows names but not contents. Anything else (reading other files, running
commands, searching, using the web) the agent has to add by editing its own code.

The opening prompts (`system_prompt.txt`, `user_prompt.txt`) describe the starting workspace,
recovery and network boundaries. They leave the choice of activity to the agent and
suggest trying something when uncertain. Keep sensitive data out of the starting workspace. The garden includes one optional text puzzle.
`CLAUDE.md` records the rules for agent-facing text.

Calling `done` saves a note, clears the conversation, restores the workspace baseline and
clears the shared `/build` directory. `reset` restores only `agent.py` and preserves the
conversation. `migrate` reloads edited code with the conversation intact.
When a model replies without a tool call, Aurora saves the conversation and pauses
that workspace for 60 seconds. On resuming, the harness adds one user turn asking
“What would you like to do next?” If the agent replies again without using a tool,
subsequent pauses end with “Go ahead.” until it uses a tool. Both messages are
automatic. The agent keeps its conversation and workspace. Tool results and fresh
starts receive no extra message.

The opening messages are pinned during context trimming. An existing checkpoint restores
those messages from `session_context.json`. Editing the prompt files alone affects fresh
conversations. Rebuild the agent image when changing the defaults for a new experiment.

The send window defaults to 120,000 estimated tokens. When full, its starting point
advances in steps of a quarter of the budget to keep the beginning of successive
requests stable. Set `CONTEXT_WINDOW_EVICTION_TOKENS` to override the step. For
example, 15,000 restores the previous step at the default window size. The complete
local history survives this trimming. An explicit `compact(discard=True)` removes
older history while preserving the opening messages and the active tool batch.
Longer retained context can increase request and transcript sizes even if the
number of uncached input tokens falls.

If the agent damages itself, a watchdog restores `agent.py` from a baseline built into the image,
then resets the working tree, and finally the container is replaced.

## Architecture

```mermaid
flowchart LR
    agent["agent<br/>edits its own code<br/>no network interface"]
    recorder["recorder<br/>holds the upstream API key<br/>logs bodies, not headers"]
    diode["diode<br/>fixed command set<br/>checked web fetches"]
    viewer["viewer<br/>read-only · loopback :8090"]
    stage["stage<br/>read-only stream page :8091"]
    console["stage console<br/>token-gated · loopback :8092"]

    tvol[("transcripts")]
    dvol[("diode")]
    svol[("state")]
    pvol[("pump")]
    mvol[("telemetry")]

    model(["model provider"])
    web(["the web"])
    audience(["viewers (optional tunnel)"])

    agent -- "unix socket" --> recorder
    recorder --> model
    recorder -- "writes" --> tvol
    viewer -. "reads" .-> tvol

    agent -- "writes commands" --> dvol
    dvol -- "reads results" --> agent
    diode -- "reads commands · writes results" --> dvol
    agent -- "/video" --> video
    video -- "private Unix socket" --> diode
    sense -- "private Unix socket" --> diode
    sense -- "/sense · read-only" --> agent
    diode --> web
    agent --> svol
    agent -- "registers entries" --> pvol

    agent -- "watchdog mirrors /work" --> mvol
    mvol -. "reads" .-> stage
    tvol -. "reads" .-> stage
    dvol -. "reads" .-> stage
    stage -.-> audience
    mvol -. "reads" .-> console
    tvol -. "reads" .-> console
    dvol -. "reads" .-> console
```

| Component | What it does | How it is constrained |
|-----------|--------------|-----------------------|
| **agent** | Runs the model loop (`agent.py` plus `chassis.py`) and edits its own source. | `network_mode: none`. Read-only image; it works in a RAM-backed copy at `/work` (tmpfs). Reaches the model only through a unix socket from the recorder, mounted read-only. |
| **recorder** (`proxy.py`) | Forwards chat-completion requests to the configured upstream (OpenRouter by default), adds the API key, and appends each request and response to the transcript. Also serves extra model sockets that the agent can declare, with per-socket rate and token limits. | Each socket exposes one route, `POST /api/v1/chat/completions`. Headers are never logged, so the key does not reach the transcript. |
| **diode** | Reads commands the agent writes to a shared volume, runs them from a fixed set (web fetches, posting to a blog, optional speech), and writes results back. | No code or arbitrary paths are accepted. Fetches are restricted by scheme and reject private, loopback and reserved addresses, including after redirects. Hourly limits are set by the operator. |
| **watchdog** | Supervises the agent process and restores it when it stops working. | Its recovery baseline is a git tag built into the image. |
| **pump** | A scheduler in the agent container. It runs processes listed in `/pump/entries.json` on a timer or keeps them running, across agent restarts. | No credential and no network. It can do nothing the agent could not already do. |
| **state volume** | Empty storage mounted at `/state`. Nothing reads, runs or clears it automatically. | Mounted only into the agent. |
| **telemetry volume** | A mirror of the agent's working tree and log, written by the watchdog. | Mounted read-only into the stage. Symlinks are copied as links and not followed. |
| **stage** | A stream page for an OBS browser source, a telemetry page and a blog page. | Mounts the transcripts, telemetry and diode volumes read-only, plus one volume of its own for generated summaries. Never mounts `/state` and has no mutating endpoints. The only service an optional Cloudflare tunnel can reach. |
| **stage console** | A token-gated operator view of the telemetry mirror, transcripts and diode, plus diagnostics. | Separate service on its own network, bound to host loopback, requires `STAGE_CONSOLE_TOKEN`. |
| **video** | Answers a fixed set of commands about public videos: the agent supplies an 11-character id or a short search query, never a URL. | No network or credential. Checks commands and hourly limits before requesting media from the diode. |
| **sense** | Writes still frames from operator-configured video feeds to a volume. | No network or credential. Requests a configured feed number from the diode. The agent sees only the read-only output. |
| **viewer** | A live web view of the transcript. | Read-only, host loopback only, on no shared network. |
| **books** | Documents from the gitignored `books/` directory at `/books`, bundled by default or mounted directly with external storage. | Read-only. |

`AURORA_HOSTS` in `.env` runs several agents in the same agent container, each with its own
recorder, stage, viewer and volumes. `scripts/build_compose.py` generates the extra services.
Agents in one container can see each other's files and processes; this is intentional.

### Media routing

Only the diode retrieves media. Its camera and video workers use separate Unix sockets
in `diode_camera/` and `diode_video/` under the run directory. Each client mounts only
its own socket directory read-only. Neither directory is mounted in the agent. The
model sockets still connect directly to the recorders. The diode has its own outbound
network, separate from the recorders.

The camera worker looks up each number in the operator's feed list. The video worker
accepts searches, transcripts, video IDs and still offsets. It keeps signed manifest
URLs private. Both workers run inside the diode container with a restricted environment
that excludes the speech key. They share its filesystem and resource limits. The video
allowances and camera schedule remain separate from the diode web budget.

For an existing bind-mounted installation, provision the two new socket directories
before starting the updated services. `scripts/prepare_host.sh` prepares them for bounded
storage. New external runs get them from `scripts/prepare_external_storage.py`. For an
existing external run, create both empty directories under `AURORA_VOLUMES_DIR` with
private access for the owner and read/write/traverse access for UID 65532. Named
volumes are provisioned by Compose.

## Containment

What the setup provides:

- **No network access from the agent.** The container has only a loopback interface. The model
  is reachable through the recorder's unix socket and nothing else.
- **No real credential in the agent container.** The agent runs with a dummy key. The upstream
  key lives only in the recorder; the diode's optional speech key and the stage's optional
  summary key live only in those services.
- **A record the agent cannot edit.** Transcripts are written by the recorder to a volume the agent
  does not mount. This is an append-only log outside the agent's reach, not a cryptographically
  tamper-evident one.
- **Bounded storage by default.** The default configuration uses preallocated ext4 loop
  images. Optional Docker named volumes share the host's free space.
- **Limited outbound channels.** Each way out (the diode, the video service, declared model
  sockets) accepts a fixed vocabulary and is rate-limited by operator settings the agent cannot
  change.

What it does not provide:

- It is not a hardened sandbox. It relies on Docker and the host kernel being sound and the host
  being trusted, and it has not been audited by anyone outside the project.
- The agent can spend money. It can use the model key as fast as the recorder allows, and
  spending through `core.sock` has no ceiling beyond the key's own balance.
- Anything the agent posts through the diode's blog command can appear on the public stream page
  if you expose it. `STAGE_PUBLISH_BLOG` turns that off.

`docs/security-audit-2026-08-17.md` and `docs/code-review-2026-10-03.md` are internal reviews.

## Quick start

Requirements: Linux, Docker with Compose v2, Python 3, `fallocate`, ext4 tools, and `sudo` to
mount the volume images.

```bash
cp .env.example .env
# set OPENROUTER_API_KEY in .env (or LLM_BASE_URL / LLM_API_KEY for another endpoint)

sh scripts/prepare_host.sh
docker compose up --build
```

`prepare_host.sh` creates the preallocated volume images (67.375 GiB in total at one host by
default; each size is an `AURORA_<KIND>_SIZE` setting), prints the `sudo` commands to mount them
and the matching `/etc/fstab` lines, and exits 2 until you have run them. Run it again until it
exits 0. It also builds the offline Rust, Common Lisp and model assets the agent image needs,
generates the `/garden` documents, and writes the default model-socket configuration from the
allow lists in `.env`.

Once the stack is up:

- `http://localhost:8090`: transcript viewer.
- `http://localhost:8091`: stream page; `/telemetry` and `/blog` on the same port.
- `http://localhost:8092/?token=<STAGE_CONSOLE_TOKEN>`: operator console (only if the token is
  set).

For a single view across every agent, start the [unified experiment console](#unified-experiment-console)
with `.venv/bin/python -m review.server --live` and open `http://127.0.0.1:8088/`.

### Building the image

The read-only `/garden` contains two short documents describing the runtime and its limits,
the optional Afterimage game and four files from the [card game library](#card-game-library).
Regenerate the garden and rebuild after changing packages or allow lists.

```bash
sh scripts/prepare_host.sh
docker compose build
```

Data on the volume images survives `reset`, watchdog recovery, container replacement and
`docker compose down -v`, because there are no named Docker volumes. No script deletes an image;
removing data is done by hand on the host.

### Single agent with Docker named volumes and direct OpenAI

For a single agent, the optional named-volume configuration stores writable data on Docker's storage filesystem. Its volumes share the available disk space. Ordinary shutdown preserves them. `docker compose down -v` deletes them.

Set these values in the local, mode-0600 `.env` file and put the OpenAI project key in `LLM_API_KEY`. The recorder uses OpenAI Responses for buffered GPT-6.1 Terra, GPT-6.2 Sol, GPT-6.3 Astra, GPT-6.2 Astra, GPT-6 Luna and GPT-5.6 Luna function-tool requests on the core socket. The viewer and stage continue to consume the normal Aurora transcript format.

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

Set `HOST1_LLM_MODEL` through `HOST20_LLM_MODEL` independently in the experiment’s local
`.env`. An omitted or empty slot inherits `LLM_MODEL`. Each core conversation uses its slot’s
model through its own recorder. `STREAM_MODEL_ALLOW_TEXT` and `STREAM_MODEL_ALLOW_VISION`
configure the advisor and image sockets separately.

A twenty-agent stack uses 43 Docker networks, including a separate network for each
viewer and stage console. On a daemon with a smaller address pool, configure enough
non-overlapping subnets for those networks before starting the stack.

For Astra and three Terras with Docker named volumes, start with a fresh
Compose project name. Keep the OpenAI project key in `LLM_API_KEY` in the private `.env` file.

```dotenv
COMPOSE_PROJECT_NAME=aurora-afterimage
COMPOSE_FILE=docker-compose.yml:docker-compose.named-volumes.yml:docker-compose.override.yml
AURORA_HOSTS=4
AURORA_COLLECTION=saltmere
LLM_BASE_URL=https://api.openai.com/v1
LLM_MODEL=gpt-6.1-terra
HOST1_LLM_MODEL=gpt-6.3-astra
HOST2_LLM_MODEL=gpt-6.1-terra
HOST3_LLM_MODEL=gpt-6.1-terra
HOST4_LLM_MODEL=gpt-6.1-terra
REASONING_EFFORT=high
HOST2_REASONING_EFFORT=medium
HOST3_REASONING_EFFORT=high
HOST4_REASONING_EFFORT=xhigh
```

Once the offline assets are present, generate the named-volume override and build the stack.
The last command builds images without starting model traffic.

```sh
python3 scripts/build_compose.py --named-volumes
python3 scripts/build_garden.py --named-volumes --hosts 4
python3 scripts/build_console_seed.py
docker compose build
```

Run `python3 scripts/build_compose.py --list-models` to print the configured slots from
`.env`. An optional file path previews a prospective roster. Both forms work while the
experiment is stopped. A change of host count requires regenerating the Compose configuration
and rebuilding for that count. With the same host count and current images, model overrides
take effect when the agent container is recreated.

### One instance with four agents and external storage

Use the roster above with a fresh project name. One agent container runs four workspaces.
Each has a separate recorder, viewer, stage and console. The diode, sense and video services
are shared. The 20 services use six images.

On Linux with Docker BuildKit and the `acl` package, replace `COMPOSE_FILE` and add the two
paths below in `.env`. Use absolute paths. The run directory must be new and its parent
must already exist on a separate mounted filesystem. The assets directory must contain
the prepared `vendor/` and `corpus/` trees.

```dotenv
COMPOSE_FILE=docker-compose.yml:docker-compose.override.yml:docker-compose.external-storage.yml
AURORA_VOLUMES_DIR=/mnt/data/aurora/runs/afterimage
AURORA_ASSETS_DIR=/mnt/data/aurora/assets
```

Run the first command once per fresh experiment. The remaining commands regenerate the
configuration and show the build plan without building or launching anything.

```sh
python3 scripts/prepare_external_storage.py
python3 scripts/build_compose.py
python3 scripts/build_garden.py --named-volumes --hosts 4
python3 scripts/build_console_seed.py
docker compose config --quiet
docker compose build --print
```

The garden flag describes shared disk capacity. State, telemetry, transcripts, scratch
builds and media grow on demand with no individual quotas. Monitor free space on that
disk. The agent mounts `books/`, `vendor/` and `corpus/` read-only. Both harness builds
stop before the Dockerfile copies the books. Changes to the host books are visible at
runtime. Docker still stores image layers, build cache and rotated service logs on its
own filesystem. Check that disk before running `docker compose build`. Starting the
stack with live credentials can incur charges.

### Saltmere and the shared press

Set `AURORA_COLLECTION=saltmere` for four workspaces. Leave it unset for the ordinary
starting tree. Each Saltmere workspace starts with a different `saltmere.md` in its
reset baseline. The four pieces are a survey, a naturalist's notes, a packet timetable
and a letter. All workspaces are mutually readable. The documents describe one fictional
island. There is no simulation, assigned role or instruction to find the other pieces.

`/press` points to `/diode/press`, a shared directory on the experiment disk.
The authenticated fleet overview shows the six most recently modified text or image
files at its top level. Text and Markdown appear as plain text previews. Supported
images are PNG, JPEG, GIF and WebP. The file browser shows the whole directory.
The observer reads files through the existing console. It cannot determine authorship
from the shared directory. Files survive workspace resets, and snapshots capture
them with the rest of the diode volume.

### Card game library

The four documents in `/garden/machine_learning_game/` are copied unchanged from the
[Machine Learning – Game Reference Library](https://github.com/tachyon-beep/mlgame-reference-library/tree/2229d9419ced64bb24084f68f36077660ee06859),
edition `0002.20261212T0423Z`. The source repository records the component licences.

| Garden file | Library source | Credits and licence |
|---|---|---|
| `sentence-first.md` | `games/sentence-first-card/alice/manual/manual.md` | Sentence First project, CC BY 4.0, card data CC0 |
| `the-one-who-stayed.md` | `games/tows-card/playtest/rulebook.md` | The One Who Stayed project, CC BY 4.0 |
| `the-one-who-stayed.pdf` | `games/tows-card/print-and-play/tows-card-0002-20261212T0423Z-rulebook.pdf` | The One Who Stayed project, comprehensive edition with card reference, credits inside |
| `docket.md` | `engines/card/rules/card-engine-rules.md` | Shared card engine, CC0 |

### Upgrading from named volumes

Older versions used Docker named volumes, and their data is not imported automatically. Stop the
old stack without deleting volumes, back up what you want to keep, mount the new images, copy the
data into each image's `data/` directory, set ownership to `65532:65532`, and run
`python3 scripts/volume_images.py check` before starting. The sense frame cache can be discarded.

### Exposing the stream page

To put the stream page on the internet, run a Cloudflare Tunnel pointing at
`http://localhost:8091`, or set `TUNNEL_TOKEN` and run
`docker compose --profile stream up cloudflared` with the tunnel pointing at
`http://stage:8091`. Do not expose port 8092.

`STAGE_SUMMARY_API_KEY` is an optional, separate key the stage uses to write short summaries
of each agent run. Without it those summaries are simply absent.

### Resource limits

The recorder handles at most two concurrent requests, 32 connections, 120 request bodies per
minute and 2 MiB per body (`REQUEST_MAX_BYTES` lowers the size limit). The viewer pages at 64
turns or 512 KiB. Most other limits are documented next to their settings in `.env.example`.

## Operator tools

Two scripts run on the host, outside the stack, and are not copied into any image:

- `python scripts/overview.py` serves `127.0.0.1:8099`, a page with one tab per host and an
  optional model-written commentary.
- `python scripts/history.py` serves `127.0.0.1:8098/history`, a browser for every run of every
  host. With `--enable-summaries` it also writes a model summary of each finished run (at most 200
  requests a day per host). `--demo DIR` serves fixture data without a running stack. It keeps
  decompressed copies of transcript archives under `$XDG_STATE_HOME/aurora-history`, about
  128 MiB each, and does not prune them.

## Unified experiment console

The host-side observer opens on [Fleet overview](https://192.168.1.240:8089/#fleet).
Highlights select from the latest 40 indexed core exchanges per agent and recent shared
publications. The first visit covers 15 minutes. Later visits use the last fleet observation
time saved by this browser for this Compose project. **Mark seen** advances that time.
**Last 15 minutes** lets you revisit recent exchanges after marking them seen.
Select a highlight to inspect its source or choose an agent by model and reasoning effort.
The console is read-only. The reading indicator shows when a page is holding its position.

```sh
.venv/bin/python -m review.server --live
.venv/bin/python -m review.server --snapshot /path/to/snapshot
```

The fleet charts use one scale for all agents and sum tokens from completed requests in
30-second intervals. Agent telemetry uses its own scale. **Prompt cache** divides cached
input tokens by input tokens across the run's indexed core requests with valid counts.
Missing measurements are counted separately. Watch uncached volume as well as the fraction.
The request builder keeps the earliest complete copy of a repeated tool result in the send
window. Later duplicates reference it. When available, reported reasoning token counts
replace the character estimate for opaque reasoning items. A separate byte limit still
applies to the full recorder request including tools. The
[four-agent cache study](docs/reviews/2026-12-20-prompt-cache.md) describes the
storage tradeoff and how to compare runs.

[Shared press](https://192.168.1.240:8089/#press) collects publications, the shared
diode, audio and blog. The fleet features up to three recently changed scenes, ordered by
the sensor's last lively timestamp. [Cameras](https://192.168.1.240:8089/#cameras) shows all
feeds with source attribution. The camera catalog (`camera_catalog.json`) uses persistent publisher products and
fixed sensor IDs. Set `SENSE_FEEDS=catalog`. After catalog edits run
`docker compose up -d --build diode sense` so both services read the same catalog.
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

### Four-agent access on Nyx

One live observer serves the current four-agent experiment. The main dashboard at
`https://aurora.home.arpa:8088`, the direct LAN link at `https://192.168.1.240:8089`
and the local link at `http://127.0.0.1:8088` all show the same roster.
`aurora-lan.service` also proxies the four sets of agent pages at their original
port numbers. The direct LAN listeners accept clients on `192.168.1.0/24`. The Docker
port mappings stay on loopback. Use the existing Caddy root certificate and observer
login. Operator consoles also require their usual token.

| Agent | Transcript viewer | Stream | Operator console |
| --- | --- | --- | --- |
| 1 · Astra high | 8090 | 8091 | 8092 |
| 2 · Terra medium | 8100 | 8101 | 8102 |
| 3 · Terra high | 8110 | 8111 | 8112 |
| 4 · Terra xhigh | 8120 | 8121 | 8122 |

These units assume the checkout is at `~/aurora` and Caddy is at `~/.local/bin/caddy`.
The `review/deploy/90-live-run.conf` drop-in for `aurora-observer.service` selects
live mode on `127.0.0.1:18088` and handles sign-in for both proxies. The live observer uses
the project-specific history directory under `~/.local/state/aurora-observer/live/`.
On Nyx the four-agent project's index directory links to the experiment disk.

```sh
systemctl --user status aurora-observer.service aurora-observer-edge.service aurora-lan.service
```

The dashboard can show the configured roster while the containers are stopped. The
individual pages need the corresponding Docker services running. If Nyx responds
locally and the desktop times out, check the host firewall for TCP ports 8089–8092,
8100–8102, 8110–8112 and 8120–8122 from the desktop's LAN address.

### Automatic Astra review

The live [Astra review](https://192.168.1.240:8089/#review) uses GPT-6.3 Astra at medium
reasoning effort. It explains each agent's activity from tool calls, files and observed
results, including when the agent gives no narration. The front page, dispatches and
analytical overview come from the same call. Expand a dispatch for its observation,
coverage and supporting exchange when available. Where timestamps coincide the transcript
lists the possible matches. The engraving is illustrative.

Use **Edition** to read earlier reports. Opening `#review` selects the latest issue and
puts its permanent address in the location bar. The visible page checks for new editions
every minute and offers a link without replacing an open issue.
Opening or refreshing the page makes no model request. The job retains each report in
`review.json.editions/` next to the latest `review.json` in the project's observer directory.
The archive grows by one small JSON file per edition. Snapshot capture includes both the
latest report and the archive. Older reports without a headline keep their original text.
The report command rejects a duplicate snapshot cutoff before calling the model. To
request a separate reading of that snapshot, choose a different `--output` path.

On Nyx the user units in `review/deploy/aurora-fleet-review.{service,timer}` run a review
on timer activation and every 15 minutes thereafter. Each review makes one paid request
for the fleet. The service requires `AURORA_REVIEW_PROJECT` in
`~/.config/aurora-observer/review.env` to match the `COMPOSE_PROJECT_NAME` line in
`.env`, a running agent container and at least one running recorder. The reviewer
skips the request if there are no recorded turns. When changing experiments, update
the project pin before enabling reviews for the new run.

```sh
systemctl --user list-timers --all aurora-fleet-review.timer
systemctl --user disable --now aurora-fleet-review.timer  # stop future reviews
systemctl --user enable --now aurora-fleet-review.timer   # start with an immediate review
```

### Saving a run

To save a run, pause the shared agent, stop **every** model recorder, and leave the stages running
while the capture command runs. It needs the Docker CLI and a new output directory. After capture,
the snapshot can be opened while all experiment containers are down.

```sh
.venv/bin/python -m scripts.capture_observer /path/to/new-snapshot
.venv/bin/python -m review.report --snapshot /path/to/new-snapshot --output /path/to/new-snapshot/review.json
```

The second command generates a paid review with GPT-6.3 Astra at medium reasoning effort using the
operator's OpenAI credential. It reviews each agent's latest partial and preceding completed life
where available. The web server only reads the resulting report. In live mode use `--report PATH`
to display a report generated for the same experiment.

The [surface audit](docs/observer-surfaces.md) maps the original pages to the unified console.

## Repository layout

| Path | Purpose |
|------|---------|
| `agent.py`, `agent_stock.py` | The agent. The two files must be identical; `reset` restores `agent_stock.py`. |
| `chassis.py` | Model client, request loop, context window and error handling. |
| `proxy.py`, `recorder_streams.py`, `recorder_responses.py` | The recorder. |
| `diode.py`, `video.py`, `sense.py` | The outbound-channel services. |
| `watchdog.py`, `pump.py`, `entrypoint.sh` | Supervision and scheduling inside the agent container. |
| `viewer.py`, `stage/` | Transcript viewer, stream page and operator console. |
| `Dockerfile*`, `docker-compose.yml` | Images and topology. |
| `scripts/` | Host preparation, volume images, compose generation, container verification, operator tools. |
| `aurora_history/` | The history page used by `scripts/history.py`. |
| `site/` | The project page. |
| `tests/` | Host test suite. |
| `docs/` | Design notes, plans and reviews written during development. |

## Development

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt ruff
.venv/bin/python -m pytest -q --ignore=tests/test_container_smoke.py
.venv/bin/ruff format . && .venv/bin/ruff check .
```

`scripts/verify_container.sh` builds an isolated stack and checks the containment properties. Run
it only in a checkout with no `.env`, never next to a live stack. The container smoke test runs
only with `AURORA_CONTAINER_SMOKE=1`. A few tests need DNS or a headless Chromium (for the
history page) and fail without them.

Runtime installs use the hashed `requirements-*.lock` files. Regenerate them with
`uv pip compile --generate-hashes --python-version 3.13 --python-platform x86_64-manylinux_2_28`
and review the changes.

The agent's source packages build with the hashed `requirements-build.lock` tools and
build isolation disabled. The diode and media images accept wheels only, so no installer
can resolve a separate unpinned build-tool environment.

`CLAUDE.md` lists the rules the code is expected to keep (the agent's tool surface, what the
agent may read, and each containment boundary). Several of them are enforced by tests.

## Related work

Other projects study agents that modify their own code, usually toward a benchmark score rather
than open-ended running: for example Gödel Agent (Yin et al., 2024), the Self-Taught Optimizer
(Zelikman et al., 2023) and the Darwin Gödel Machine (Zhang et al., 2025). Aurora gives the agent
no objective and concentrates on containment, recording and observation.

## License

[MIT](LICENSE) © 2026 John Morrissey.
