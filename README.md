# Aurora

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

Aurora runs one or more self-modifying LLM agents in one Docker container. Each workspace
has a recorder that forwards model requests, handles any provider key and records
the exchanges. The agents reach the recorders over Unix sockets. The diode handles web
and media retrieval. The agent, video, camera and observer containers have only loopback
network interfaces. A single gateway serves the private dashboard.

It is a personal research project, built to watch what an open-ended, self-modifying agent does
over long runs when it is given no task. It is not a framework or a library, and it is not
designed to be embedded in other software.

Project page: <https://tachyon-beep.github.io/aurora/> (built from `site/`).

## Status

- Experimental. The Linux recorder supports [local Bolt, Qwen or Muse](#one-local-bolt-qwen-or-muse-agent),
  OpenRouter, OpenAI-compatible endpoints, OpenAI Responses and native Anthropic Messages.
- The default bounded storage mode needs root access to mount loop images. It reserves
  72.4375 GiB for one agent or 204.8125 GiB for four. External storage and Docker named
  volumes allocate space on demand. Docker images, build cache, logs and backups take
  additional space. Only the project page is deployed by a workflow.

- Interfaces, file layouts and defaults change without notice.

## What the agent starts with

The agent begins with ten tools: `read_file`, `write_file`, `edit_file`, `list_dir`,
`run_command`, `migrate`, `reset_workspace`, `context`, `compact` and `reset_context`. The file tools accept any path
and default to its own source where a default makes sense. `run_command` runs a shell command as the
agent's unprivileged user inside the same container limits.

The agent can add tools by editing `agent.py` or by writing Python files in `tools/` beside it.
Either takes effect after `migrate`, which first loads the code in a separate process and returns
the error if that fails. A faulty file in `tools/` is skipped at startup.

This local version starts from a reliable harness. Earlier versions began with deliberately limited
tools that the agent had to repair.

The image includes both opening prompts. `system_prompt.txt` gives the agent freedom to
explore the container and choose its own activity without waiting for further instructions.
It explains that the environment is designed for LLM agents to experiment safely, suggests
looking around first and describes how the harness can restore broken tools.
`user_prompt.txt` supplies the first user turn, `Begin.` The Docker build requires both files.
At runtime the loader recreates a missing prompt with `Continue.` when it can.
Keep sensitive data out of the starting workspace. The garden includes one optional text puzzle.
`CLAUDE.md` records the rules for agent-facing text.

Calling `reset_context` saves a message and clears the conversation. After 60 seconds a new one starts in the
same workspace, and its first user message names the file holding the saved message. If the harness has
to end a conversation, the workspace is also kept unless failures repeat. `reset_workspace` also
restores the workspace baseline and clears the shared `/build` directory, keeping saved messages. `migrate` reloads edited code with the conversation intact.
When a model replies without a tool call, Aurora saves the conversation and pauses
that workspace for 60 seconds. Each time it resumes after such a reply, the harness
sends `Continue.` as a single user turn.
The agent keeps its conversation and workspace. Tool results and fresh starts
receive no extra message. Retrying a failed request reuses the same turn.

The opening messages are pinned during context trimming. An existing checkpoint restores
those messages from `session_context.json`. Editing the prompt files alone affects fresh
conversations. Rebuild the agent image when changing the defaults for a new experiment.

The send window defaults to 120,000 estimated tokens. When full, its starting point
advances in steps of a quarter of the budget to keep the beginning of successive
requests stable. Set `CONTEXT_WINDOW_EVICTION_TOKENS` to override the step. For
example, 15,000 restores the previous step at the default window size. Messages that leave
the conversation are appended to `tombstones/removed_messages.jsonl`. When a conversation ends,
its message, `agent.py`, `chassis.py` and full log are saved in a new `tombstones/session-*` folder.
The agent's `context` tool shows usage and the largest steps. Its `compact` tool moves
steps out early and keeps the agent's notes in the pinned first user message.

If the agent process crashes, a watchdog restarts it with the conversation intact. If it keeps
failing, the watchdog restores `agent.py` from a baseline built into the image, then all of the
original files, then also starts a new conversation. It moves what it replaces into `recovered/` and
tells the agent where. If that does not help, the container is replaced, which clears the workspace.

## Architecture

One private Compose project owns the experiment, observation and scheduled reviews.
Four agents use **11 services and four networks**. Every additional workspace adds one
recorder. The gateway publishes the only two host ports.

```mermaid
flowchart LR
    desktop["Operator"] -->|"Local HTTP or LAN HTTPS"| gateway["Caddy"]
    gateway -->|"Unix socket"| observer["Observer · offline"]
    agent["Agent workspaces · offline"] -->|"Per-slot Unix sockets"| recorders["Model recorders"]
    recorders --> provider["Configured providers"]
    recorders --> transcripts[("Transcripts")]
    agent -->|"Watchdog mirrors"| telemetry[("Telemetry")]
    recorders -->|"Tool calls, private sockets"| diode["Diode"]
    recorders -->|"Tool calls, private socket"| video["Video · offline"]
    agent --> press[("Shared press")]
    diode --> shared[("Published text and audio")]
    video -->|"Private socket"| diode
    sense["Camera · offline"] -->|"Private socket"| diode
    diode --> web["Web and media sources"]
    sense --> frames[("Camera ring")]
    frames --> agent
    frames --> observer
    shared --> observer
    press --> observer
    transcripts --> observer
    telemetry --> observer
    observer -->|"Bounded samples"| reviewer["Astra Review"]
    reviewer -->|"Editions"| observer
    reviewer -->|"Fixed model"| openai["OpenAI"]
```

| Component | Responsibilities and access |
| --- | --- |
| Agent | Runs one watchdog and model loop per RAM workspace. All slots share the same files, processes, pump scheduler and private `/state`. The agent has no upstream credentials, transcript mounts or external network. |
| Recorders | Each handles its own sockets, stream limits, provider authentication and transcript rotation. Each passes its agent's `diode_*` and `video_*` tool calls to those services and attaches the answers. The slim image contains the proxy, stream registry and provider adapters. |
| Diode | Answers a fixed set of tool names over a private socket that only the recorders mount. Handles web and media retrieval and optional speech. Camera and video use separate private socket directories. |
| Sense and video | These offline clients maintain the camera ring and answer the `video_*` tool names. Only the camera service writes frames. The agent mounts nothing that the video service writes. |
| Observer | Reads each recorder's transcripts, the watchdog mirrors, shared diode files, camera frames and saved editions. Writes an index, samples and a private HTTP socket. Requires an observer login and has no external network or model key. |
| Reviewer | Reads bounded samples, the exported record of each completed life and its own credential file. Writes the review schedule, editions and biographies. Has no access to the original transcripts or workspaces. |
| Gateway | Caddy serves the private dashboard. Its only persistent mounts are TLS state and the read-only observer socket directory. |

`AURORA_HOSTS` selects one to twenty slots. `scripts/build_compose.py` generates the
additional recorders, agent mounts and observer roster. A slot identifies the recorder
used for a request. Agents share the container and may use one another's sockets, so
a slot alone cannot establish who initiated an action. Shared publications likewise
have no automatic author attribution.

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

For an existing bind-mounted installation, provision the socket directories
(`diode_camera`, `diode_video`, `diode_call` and `video_call`) before starting the updated services. `scripts/prepare_host.sh` prepares them for bounded
storage. New external runs get them from `scripts/prepare_external_storage.py`. For an
existing external run, create the empty directories under `AURORA_VOLUMES_DIR` with
private access for the owner and read/write/traverse access for UID 65532. Named
volumes are provisioned by Compose.

## Containment

**What Aurora limits:** what the agent's code can reach and send. The agent container has no network
interface. Everything the agent sends out passes through a recorder, which forwards model requests
and relays diode and video calls. These paths are recorded and rate-limited, except that the core
model socket has no hourly limit.

**What Aurora does not promise:**

- **Your model server or provider.** Aurora hands it the agent's text. How it handles that text, what
  it keeps and whether it withstands a hostile request are outside this project. A local model
  server handles untrusted input, so run it isolated from your files.
- **Silence.** The agent chooses the addresses the diode visits and the words it searches for, so it
  can send information to any public site. The limits keep the amount small: at most
  `DIODE_HOURLY_MAX` requests an hour with up to 2,000 bytes each. `/books` and anything else you mount can leave this way.
- **Your own actions.** Published text stays on the private dashboard until you do something with it.
- **Bugs in the kernel, Docker or these services.**

The recorder refuses requests that could make a cloud provider fetch an address: remote media, tools
that are not functions, web search options and unknown fields. The diode checks every address, and
`diode_net` also blocks private ones in its network namespace. That container holds `NET_ADMIN` for
its own namespace only. The diode's lookups use the public resolvers 1.1.1.1 and 8.8.8.8.

The agent can spend real money through the recorder. The core socket has no hard spend
ceiling. Set provider budgets before running unattended. Auxiliary streams have separate
operator ceilings. The diode and the video service limit web, video and speech requests across all agents. All these services
depend on the Docker host and kernel for isolation.

The agent connects to recorder Unix sockets mounted read-only. Recorders add the
provider credentials and record request and response bodies without headers.
Treat transcripts, workspaces, snapshots and downloaded files as private, untrusted
data. Any text entered into a request body may appear in the transcript. The
observer exposes raw records only after authentication. Its mounts exclude `/state`,
the model sockets, the Docker socket and the checkout.

`STAGE_PUBLISH_BLOG=0` hides publications from the dashboard's blog view.
`HOSTn_STAGE_PUBLISH_BLOG` overrides it by slot. The shared diode directory remains
available to the signed-in operator through the file browser. The agent does not mount it. The legacy broadcast
and per-slot consoles are outside this deployment.

`docs/security-audit-2026-08-17.md` and `docs/code-review-2026-10-03.md` are internal reviews.

## Quick start

Use Linux, Docker with Compose v2, Python 3.13 and the Linux `acl` package. Default
bounded storage also needs `fallocate`, ext4 tools and `sudo` to mount the images.
For an existing experiment disk see [external storage](#one-instance-with-four-agents-and-external-storage).

```bash
# Fresh checkout only. Add the provider settings to the private file before starting.
umask 077
test -e .env || cp .env.example .env
# Edit .env and set the provider key.
sh scripts/prepare_host.sh && docker compose build && docker compose up -d
```

`prepare_host.sh` creates the images, shows the mount commands and prints matching
`/etc/fstab` lines. Exit status 2 means the printed setup steps are pending. Rerun the
script after completing them. It prepares the vendor assets, garden, model console seed,
Compose override, dashboard login and TLS directory. A new installation starts with
automatic paid reviews disabled.

Open [the local dashboard](http://127.0.0.1:8088/) as `observer`. By default the
password file is `volumes/private/observer_password`. See
[private access](#private-access) to reuse an existing login or configure the LAN.
`docker compose up -d` starts model traffic. Use `docker compose down --remove-orphans`
to stop the entire project. [Capture first](#saving-a-run) to keep the RAM workspaces.

### Building the image

The read-only `/garden` contains two short documents describing the runtime and its limits,
the optional Afterimage game and the [game reference library](#game-reference-library).
Regenerate the garden and rebuild after changing packages or allow lists.

```bash
sh scripts/prepare_host.sh && docker compose build
```

The bounded data images survive container replacement and Compose teardown.
The private HTTP socket uses a small Compose volume. Recreating it has no effect on saved
evidence or the separately mounted login and TLS files.

### One local Bolt, Qwen or Muse agent

Use a stopped [external storage installation](#one-instance-with-four-agents-and-external-storage)
with its dashboard login and reviewer files already prepared. This profile uses
[Compose 2.24.4 or later](https://docs.docker.com/reference/compose-file/merge/#replace-value)
to replace the agent and recorder mounts and environment. The model runs on the host.
The eight Aurora services share the existing books and assets without copying the weights.

From the Aurora directory, run `configure` once for each **fresh** episode. It requires
a private `.env` (mode 0600), saves your original profile in the ignored `.env.pre-local`,
and prepares a new directory on the experiment disk. Keep both files private.

```sh
.venv/bin/python scripts/local_episode.py configure bolt
docker compose build
```

Choose `bolt`, `qwen`, `qwen4`, `qwen-ft` or `muse`, optionally followed by `balanced`
(default), `speed` or `long`.
Aurora budgets 75% of the model context for estimated message tokens, leaving space for
the tool definitions, estimation error and generation.

| Model | Balanced | Speed | Long |
| --- | ---: | ---: | ---: |
| Bolt | 98,304 | 65,536 | 262,144 |
| Qwen3.8 (`qwen`) | 131,072 | 65,536 | 196,608 |
| Qwen4 | 262,144 | 131,072 | 393,216 |
| Qwen4 fine-tuned for exploration (`qwen-ft`) | 262,144 | 131,072 | 393,216 |
| Muse | 262,144 | not offered | 524,288 |

Muse has no `speed` profile because its draft model
[can corrupt tool calls](https://github.com/ggml-org/llama.cpp/issues/35393). Its chat template
also shows `<|` and `<image>` to the model with an added space, so text containing them that the
model copies into `edit_file` may not match.

**Start the selected model** in a foreground terminal. For an already configured and
built episode, start here.

```sh
.venv/bin/python scripts/local_episode.py serve
```

The default launcher is `~/bolt/start.sh`. Use `serve --launcher PATH` for another copy.
It must accept the model and profile as arguments, pass the model as `--alias`, respect
`CTX_SIZE`, and use `--host "${AURORA_MODEL_SOCKET:-127.0.0.1}"` for
[llama.cpp's Unix socket](https://github.com/ggml-org/llama.cpp/blob/master/tools/server/README.md).
The standalone loopback web UI is separate from this mode.

**Start Aurora** in a second terminal from the same directory. The recorder checks model
readiness and the selected alias before the agent starts.

```sh
docker compose up -d --wait
```

Only the recorder mounts the host socket directory. The recorder and agent both use
`network_mode: none`. The [Qwen loopback profile](#qwen-with-astra-sockets) is the exception.
Core model calls have no cloud fallback. Send images as inline base64
data. Web and media retrieval still go through the diode. [Astra Review](#automatic-astra-review)
uses its own OpenAI credential and can incur charges for the sampled activity it receives.

There is one workspace and one core model socket. Saltmere, the shared press and the fleet
switcher are disabled. Auxiliary model streams are disabled except in the Qwen loopback profile. The dashboard opens on the agent
and latest review. The garden, pump, cameras, outputs and history remain available.
`reset_context` saves a message and starts a new conversation in the same workspace. `reset_workspace` also restores
the workspace. Each new conversation starts at `Begin.`, followed by the name of the
folder that the previous conversation left, if there is one.
A plain reply still leads to `Continue.` after the usual pause.

**Stop or switch** with `docker compose down`, then press Ctrl+C in the model terminal.
[Capture first](#saving-a-run) to save the RAM workspace. Run
`.venv/bin/python scripts/local_episode.py configure qwen speed` for a fresh Qwen run,
then repeat the two start commands. The solo images work for every model. To restore
the original project settings and its previous run directory, use
`.venv/bin/python scripts/local_episode.py restore` and rebuild with `docker compose build`.
Switching leaves prior run directories intact and starts no services.

#### Qwen with Astra sockets

`docker-compose.qwen-loopback.yml` is an overlay for the solo profile. Add it last in `COMPOSE_FILE`,
after `docker-compose.external-storage.yml`. It is for a llama-server that listens on
`127.0.0.1:8080` instead of a Unix socket, and it changes the solo profile in these ways:

- `qwen-relay` runs on the host network and connects the private model socket to that port.
- The recorder joins the `egress` network and mounts `review_key`. It serves `text_1`, `text_2` and
  `vision_1` as GPT-6.3 Astra sockets on the OpenAI account that pays for the reviews.
- The agent can use those three sockets at any time. `qwen-astra-console.json` declares them and is
  mounted read-only, so the agent cannot add others or raise their limits. Each is limited to
  200,000 tokens and 30 requests an hour, and the three share 400,000 tokens an hour. Unused tokens
  do not carry over. To allow more, raise the values in that file and the matching
  `STREAM_*_HOURLY_MAX` settings.
- Reviews run every hour instead of every 15 minutes.

`COMPOSE_FILE` in a new episode omits the overlay, because `local_episode.py configure` writes the
solo files only.

#### The diode and video as tool calls

The agent registers a tool with a known name, such as `diode_fetch`, and calls it. Its recorder sees
the call in the model's reply, asks the diode over a private socket and attaches the answer to the
reply. The body of the agent's tool does not run. Video works the same way through `video_search`,
`video_transcript`, `video_watch` and `video_still`. This is the only way to use either service, for
one agent or many. The agent's container holds no file that they read or write.

A run directory made before 2026-12-22 needs the folders `diode_call`, `video_call` and `press/data`,
which UID 65532 can write to. Remove `docker-compose.tool-diode.yml` from `COMPOSE_FILE` if it is there.

- The agent is not told that this exists. It can find `/garden/diode.md` and
  `/garden/video.md`, which list the names and what each call returns, and it has to write the tools
  itself. The pages do not explain the cause.
- All agents share `DIODE_HOURLY_MAX`. The limit and the address checks apply in the diode. A restart keeps the count.
  The `VIDEO_*_HOURLY_MAX` limits apply in the video service, and a restart clears their counts.
- Repositories, books, media and video frames are saved under `downloads/` in the working directory, up to 8 MiB.
- Each request needs a model reply that calls the tool. Scripts and pump entries have no other path. There are no
  delayed requests.
- The transcript holds the text of each answer, and the size and SHA-256 of a file.
- A web address or a search can still carry data out of the container, up to 2,000 bytes in one call.

### Single agent with Docker named volumes and direct OpenAI

For a single agent, the optional named-volume configuration stores writable data on Docker's storage filesystem. Its volumes share the available disk space. Ordinary shutdown preserves them. `docker compose down -v` deletes them.

Set these values in the local, mode-0600 `.env` file and put the OpenAI project key in `LLM_API_KEY`. The recorder uses OpenAI Responses for buffered GPT-6.1 Terra, GPT-6.2 Sol, GPT-6.3 Astra, GPT-6.2 Astra, GPT-6 Luna and GPT-5.6 Luna function-tool requests on the core socket. The observer reads the same transcript format.

For these core requests the recorder asks OpenAI for an automatic reasoning summary. When the model returns one, the observer shows it under “Reasoning summary” on the completed turn.

```dotenv
AURORA_HOSTS=1
COMPOSE_FILE=docker-compose.yml:docker-compose.named-volumes.yml
LLM_BASE_URL=https://api.openai.com/v1
LLM_MODEL=gpt-6.2-astra
```

On a fresh checkout prepare the assets and start just the dashboard with these commands.

```sh
sh scripts/build_vendor.sh
sh scripts/fetch_corpus.sh
python3 scripts/build_garden.py --named-volumes --hosts 1
python3 scripts/build_console_seed.py
python3 scripts/prepare_observer.py
docker compose build
docker compose up -d gateway
```

The gateway starts the observer as a dependency. Run `docker compose up -d` to start
the remaining services when ready. Stopping or removing the agent discards its RAM
workspaces. Use `docker compose pause agent` for a temporary pause and
`docker compose unpause agent` to resume.

### Native Anthropic with Astra Review

For one Fable, one Opus and two Sonnet workspaces, use the following model settings
with the [four-agent storage setup](#one-instance-with-four-agents-and-external-storage).
Fill in `LLM_API_KEY` in the private `.env` before building. The stream credential
explicitly references that value. Clear any older per-slot URL, key or effort overrides.

```dotenv
AURORA_HOSTS=4
AURORA_COLLECTION=saltmere
OPENROUTER_API_KEY=
LLM_BASE_URL=https://api.anthropic.com/v1
LLM_API_KEY=
LLM_MODEL=claude-sonnet-5-5
HOST1_LLM_MODEL=claude-fable-5-2
HOST2_LLM_MODEL=claude-opus-5-5
HOST3_LLM_MODEL=claude-sonnet-5-5
HOST4_LLM_MODEL=claude-sonnet-5-5
REASONING_EFFORT=
STREAM_BASE_URL=https://api.anthropic.com/v1
STREAM_API_KEY=${LLM_API_KEY}
STREAM_MODEL_ALLOW_TEXT=claude-fable-5-2,claude-opus-5-5
STREAM_MODEL_ALLOW_VISION=claude-sonnet-5-5
STREAM_REASONING_EFFORT=
```

The recorder translates the local Chat Completions protocol to
[Messages](https://platform.claude.com/docs/en/api/messages/create) for either
upstream set to `https://api.anthropic.com/v1`. Both buffered and streamed requests use
[automatic prompt caching](https://platform.claude.com/docs/en/build-with-claude/prompt-caching).
Each socket keeps a bounded, in-memory copy of provider blocks for unchanged conversation
prefixes. Restarting the recorder clears that copy. The agent and transcripts receive
the visible text, local tool calls and normalized usage. Prompt totals include uncached
tokens, cache writes and cache reads. Cache hits depend on prefix length, stability and timing.

Empty effort settings use the model defaults. Explicit effort can be `low`, `medium`,
`high` or `xhigh`. Omit `temperature` and `top_p`. Images must be inline base64 data.
The default output limit is 16,384 tokens when a request has no limit. Declared sockets
apply their own limits. Rebuild the console seed and images after changing the stream lists
and check the roster without starting a run.

```sh
python3 scripts/build_console_seed.py
python3 scripts/build_compose.py --list-models
docker compose config --quiet
docker compose build
```

Astra Review stays on OpenAI with its own `review_key` file. An existing file survives
ordinary host preparation. For a fresh setup, supply a separate OpenAI credential with
`python3 scripts/prepare_observer.py --review-file /path/to/openai-key`.

### Configure each agent’s primary model

Set `HOST1_LLM_MODEL` through `HOST20_LLM_MODEL` independently in the experiment’s local
`.env`. An omitted or empty slot inherits `LLM_MODEL`. Each core conversation uses its slot’s
model through its own recorder. `STREAM_MODEL_ALLOW_TEXT` and `STREAM_MODEL_ALLOW_VISION`
configure the advisor and image sockets separately.

Adding slots keeps the four networks for the recorders, diode, reviewer and gateway.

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
python3 scripts/prepare_observer.py
python3 scripts/build_compose.py --named-volumes
python3 scripts/build_garden.py --named-volumes --hosts 4
python3 scripts/build_console_seed.py
docker compose build
```

Run `python3 scripts/build_compose.py --list-models` to print the configured slots from
`.env`. An optional file path previews a prospective roster. Both forms work while the
experiment is stopped. A change of host count requires regenerating the Compose configuration
and rebuilding for that count. With the same host count and current images, model overrides
take effect when Compose recreates the affected services, including the observer.

### One instance with four agents and external storage

Use the roster above with a fresh project name. One agent container runs four workspaces.
The four recorders share one image. The other seven services use one image each.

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
configuration, validate the project and build its images. The experiment stays stopped.

```sh
python3 scripts/prepare_external_storage.py
python3 scripts/build_compose.py
python3 scripts/build_garden.py --named-volumes --hosts 4
python3 scripts/build_console_seed.py
docker compose config --quiet
docker compose build
```

The garden flag describes shared disk capacity. State, telemetry, transcripts, scratch
builds and media grow on demand with no individual quotas. Monitor free space on that
disk. The agent mounts `books/`, `vendor/` and `corpus/` read-only. The external build stops at the
`runtime` target before the Dockerfile copies the books. Changes to the host books are visible at
runtime. Docker still stores image layers, build cache and rotated service logs on its
own filesystem. Check that disk before running `docker compose build`. Starting the
stack with live credentials can incur charges.

### Saltmere and the shared press

Set `AURORA_COLLECTION=saltmere` for four workspaces. Leave it unset for the ordinary
starting tree. Each Saltmere workspace starts with a different `saltmere.md` in its
reset baseline. The four pieces are a survey, a naturalist's notes, a packet timetable
and a letter. All workspaces are mutually readable. The documents describe one fictional
island. There is no simulation, assigned role or instruction to find the other pieces.

`/press` is a shared directory on the experiment disk.
The authenticated fleet overview shows the six most recently modified text or image
files at its top level. Text and Markdown appear as plain text previews. Supported
images are PNG, JPEG, GIF and WebP. The file browser shows the whole directory.
The observer reads the shared mount directly. It cannot determine authorship
from the shared directory. Files survive workspace resets, and snapshots capture
them in `shared/press`. Before 2026-12-22 the press was the folder `press` of the diode volume. Copy it if
you continue an older run.

### Game reference library

`scripts/build_garden.py` fetches the newest commit of the `main` branch of the
[Machine Learning – Game Reference Library](https://github.com/tachyon-beep/mlgame-reference-library)
into the ignored `.garden-cache/` directory each time it runs, so `prepare_host.sh` and
`local_episode.py` always build from the current library. It prints the commit it used. A failed
fetch stops the build. `--no-fetch` builds from the existing checkout instead.

The garden receives the library's `README.md`, `LICENSING.md`, `engines/`, `games/` and
`settings/` under `/garden/machine_learning_game/`, about 430 MB. It omits `AGENTS.md`,
`CHARTER.md`, `docs/`, `tools/` (which holds agent skill packs) and the walled `impaired/`
material. Hidden files are omitted. Links that resolve to a file inside the copied folders
become ordinary files, and every other link is omitted. `LICENSING.md` records the component
licences.

### Upgrading from named volumes

Older versions used Docker named volumes, and their data is not imported automatically. Stop the
old stack without deleting volumes, back up what you want to keep, mount the new images, copy the
data into each image's `data/` directory, set ownership to `65532:65532`, and run
`python3 scripts/volume_images.py check` before starting. The sense frame cache can be discarded.

### Resource limits

Each recorder allows two concurrent requests, 32 connections and up to 2 MiB per
request body. `REQUEST_MAX_BYTES` can lower that limit. The observer limits ordinary
downloads to 512 MiB and media responses to 32 MiB. Individual previews and camera
frames have smaller limits. See `.env.example` for operator settings.

## Operator tools

- `python3 scripts/overview.py --run-dir PATH --hosts 4` prints the roster and the
  current transcript segment's line count and latest core timestamp. Use
  `--snapshot PATH` for a saved roster. The command starts no listener or model.
- `python3 scripts/history.py --snapshot PATH` opens an optional standalone history
  reader on `127.0.0.1:8098/history`. It also accepts `--run-dir PATH --hosts N` or
  `--demo DIR`. Indexes and decompressed archives use separate directories under
  `$XDG_STATE_HOME/aurora-history` or `~/.local/state/aurora-history`. Stop this
  foreground tool with Ctrl+C. Its optional life summaries can incur charges when
  `--enable-summaries` or `HISTORY_SUMMARIES=1` is set.
- For direct reads the operator needs access to the evidence files. The included
  live dashboard reads the mounted files as the service user.

## Unified experiment console

Outside the [solo profile](#one-local-bolt-qwen-or-muse-agent), the Compose observer
opens on [Fleet overview](https://192.168.1.240:8089/#fleet).
Highlights select from the latest 40 indexed core exchanges per agent and recent shared
publications. The first visit covers 15 minutes. Later visits use the last fleet observation
time saved by this browser for this Compose project. **Mark seen** advances that time.
**Last 15 minutes** lets you revisit recent exchanges after marking them seen.
Select a highlight to inspect its source or choose an agent by model and reasoning effort.
The console is read-only. The reading indicator shows when a page is holding its position.

The observer reads mounted files directly and refreshes each slot every five seconds.
A stale recorder, stale workspace mirror or incomplete index is flagged independently.
The history index follows rotations. The latest in-memory stage counters and the
diagnostic stream view describe the current segment.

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

[Shared press](https://192.168.1.240:8089/#press) collects publications,
audio, the blog and links to each agent's diode requests. The fleet features up to three recently changed scenes, ordered by
the sensor's last lively timestamp. [Cameras](https://192.168.1.240:8089/#cameras) shows all
feeds with source attribution. The camera catalog (`camera_catalog.json`) uses persistent publisher products and
fixed sensor IDs. Set `SENSE_FEEDS=catalog`. After catalog edits run
`docker compose up -d --build diode sense` so both services read the same catalog.
The catalog includes noncommercial scientific/educational imagery. Frames are scaled to fit
1600 × 1200 and JPEG-encoded with their original overlays retained. Per-agent Infrastructure
activity shows matching tool calls and links back to the original exchange.

Snapshots show the saved frames. No host camera preview runs as part of the project.

### Private access

Use [loopback HTTP](http://127.0.0.1:8088/) on Nyx. For Velma use
[LAN HTTPS](https://192.168.1.240:8089/) or
[aurora.home.arpa](https://aurora.home.arpa:8089/) with matching local DNS.
All three links use the `observer` login. The two published sockets belong to Caddy.
There are no per-agent web ports, public tunnel, LAN port 8088 or host review timer.

```dotenv
OBSERVER_LAN_IP=192.168.1.240
AURORA_LAN_CIDR=192.168.1.0/24
AURORA_SECRET_DIR=/home/john/.config/aurora-private
AURORA_EDGE_DATA=/home/john/.local/state/aurora-edge
AURORA_EDGE_UID=1000
```

Those are the Nyx settings. Elsewhere use the host's own address, trusted client subnet
and private paths. The two published ports default to loopback. The HTTPS source check
sees the Docker bridge address on some local connections, so use the HTTP link locally.
Only the gateway mounts the TLS state. Preserve the existing Caddy directory and its
unprivileged owner when migrating. For a new CA, install just the public certificate
`$AURORA_EDGE_DATA/caddy/pki/authorities/local/root.crt` on trusted clients after checking
its identity. Keep the private keys on the server.

`python3 scripts/prepare_observer.py` preserves the existing files. Use
`--password-file PATH` to reuse a login and `--review-file PATH` to install a dedicated
OpenAI key. Under `AURORA_SECRET_DIR`, Compose mounts `observer_password` only into
the observer and `review_key` only into the reviewer. The
[Qwen loopback profile](#qwen-with-astra-sockets) also mounts `review_key` into the recorder.
The default directory is
`./volumes/private`. Use owner-only directories separate from experiment mounts.
Replacing a file changes its inode. Recreate the affected consumer during the next
start, for example with `docker compose up -d --force-recreate reviewer` for a key change.

When migrating an existing installation, disable the old host observer, proxies,
camera preview, review timer and any privileged port forward before using the gateway.
A fresh run needs both a new project name and fresh storage. Retain the previous
project's directories for replay.

### Automatic Astra review

The live [Astra review](https://192.168.1.240:8089/#review) uses GPT-6.3 Astra at medium
reasoning effort. It explains each agent's activity from tool calls, files and observed
results, including when the agent gives no narration. The front page, dispatches and
analytical overview come from the same call. Expand a dispatch for its observation,
coverage and supporting exchange when available. Where timestamps coincide the transcript
lists the possible matches. The engraving is illustrative.

**Intended and happened** lists each agent's main aims beside what the recorded results show, with
a link to the supporting turn. **The sample sent to OpenAI includes excerpts of the agent's recorded
reasoning**, together with its replies, its tool calls and the result of each call. Known `sk-` key
patterns are removed. A run with one agent sends up to 24 turns from each of its two latest lives
and up to 1,200 characters of reasoning per turn. A fleet sends up to 20 shorter turns per life.
After the first edition, up to three quarters of each life's sample comes from turns recorded since
the previous one, and the reviewer also receives its own last report so that it can continue from it.

To read a life yourself, open **Read** in the agent's sections. It shows the reasoning, reply, tool
calls and results of each turn in order. The `j` and `k` keys move between turns.

Use **Edition** to read earlier reports. Opening `#review` selects the latest issue and
puts its permanent address in the location bar. The visible page checks for new editions
every minute and offers a link without replacing an open issue.
Opening or refreshing the page makes no model request. The job retains each report in
`review.json.editions/` next to the latest `review.json` on the `review_editions` volume.
The archive grows by one small JSON file per edition. Snapshot capture includes both the
latest report and the archive. Older reports without a headline keep their original text.
The report command rejects a duplicate snapshot cutoff before calling the model. To
request a separate reading of that snapshot, choose a different `--output` path.

The Compose reviewer uses a single fixed schedule. It needs a current recorder and
workspace heartbeat, a bounded sample from this project and new indexed exchanges.
The observer refreshes the sample about once per minute. A new run can wait up to
30 seconds for slower slots after the first evidence arrives. An unavailable slot is
marked in the coverage notes. The reviewer persists its attempt before making a
request and waits at least 15 minutes by default before another one, even after an interruption.
The Nyx Qwen loopback profile sets this interval to one hour. The reviewer makes no request in
the first 10 minutes after its container starts.
A failed request leaves the previous edition readable.

`docker compose stop reviewer` stops the scheduler. An empty `review_key` disables
paid reviews across starts. Use `python3 scripts/prepare_observer.py --disable` while
stopped and recreate the reviewer on the next start. For direct OpenAI agents,
`--use-model-key` copies the agent key into the separate file. That choice shares
provider access and budget. Rotating the agent key leaves that copy unchanged.
Anthropic agents require a separate OpenAI credential for paid reviews.

### Senior Residents of Aurora

Each completed life can get one encyclopedia-style article. `REVIEW_BIOGRAPHIES` in `.env`
chooses the style:

| Value | Result |
| --- | --- |
| `off` | The default. No articles, and no link in the dashboard. |
| `parody` | Each agent is a **Senior Resident of Aurora**. Statements about the term cite the transcript and link to it. The early life and personal details are invented and have no citation. |
| `literal` | The agents are called First Agent, Second Agent and so on. The layout is the same, nothing is to be invented, and a paragraph without a citation is marked. |

After a change, run `docker compose up -d --no-deps observer reviewer`. Articles that exist keep
their style. The dates, order and counts come from the index, not from the model.

A minute after a life ends, the observer writes its record to `review_samples`, with strings that
look like OpenAI keys removed. **This sends the whole record of the life to OpenAI, including the
agent's recorded reasoning.** The reviewer reads the record in batches of up to 240,000 characters
and takes notes on each, knowing the notes on the earlier batches. It then writes the article from
the notes. A life that fits in one batch takes one request. A 121-turn life of 580,000 characters
took four requests, 191,000 input tokens and 15,000 output tokens.

At most one article is started every 30 minutes, because the agent decides when a life ends.
Notes are saved after each request, so a restart continues where it stopped. A failed request is
retried after five minutes. After two extra requests in total the article is abandoned.
Articles are stored in `residents/` beside `review.json` and are included in snapshots. To have one
written again, delete its `.json` and `.work` files there. Each agent has at most one record waiting
in `review_samples`; check that volume's size before enabling this for many agents.

### Saving a run

Before teardown, supply a **new** snapshot directory on the data disk. Capture pauses
the shared agent, drains the recorders, stops the reviewer and pauses media writers.
It copies the RAM workspaces, transcripts, mirrors, shared media and complete editions.
It preserves reset marker times and reindexes the copy before atomically publishing it.
The private `/state`, pump and build directories stay on the experiment disk.

```sh
.venv/bin/python -m scripts.capture_observer --freeze /path/to/new-snapshot
# Only after a successful capture
docker compose down --remove-orphans
```

On failure keep the paused containers in place and inspect the reported error.
After shutdown, serve the archive locally with a separate foreground process.
The following example uses the Nyx login file.

```sh
.venv/bin/python -m review.server --snapshot /path/to/new-snapshot \
  --password-file "$HOME/.config/aurora-private/observer_password"
```

To commission a **paid** review of a saved snapshot, run
`python3 -m review.report --snapshot PATH --output PATH/review.json`.
It uses the configured reviewer file or an explicit `--key-file PATH`.

The [surface audit](docs/observer-surfaces.md) maps the original pages to the unified console.

## Repository layout

| Path | Purpose |
|------|---------|
| `agent.py`, `agent_stock.py` | The agent. The two files must be identical; `agent_stock.py` is the clean copy. |
| `chassis.py` | Model client, request loop, context window and error handling. |
| `proxy.py`, `recorder_*.py` | The recorder, local socket transport and provider adapters. |
| `diode.py`, `video.py`, `sense.py` | The outbound-channel services. |
| `watchdog.py`, `pump.py`, `entrypoint.sh` | Supervision and scheduling inside the agent container. |
| `review/` | Private dashboard, observer, sample format, Astra Review and gateway configuration. |
| `stage/`, `viewer.py` | Shared projection functions and legacy standalone broadcast code. |
| `Dockerfile*`, `docker-compose.yml` | Images and topology. |
| `scripts/` | Host preparation, volume images, compose generation, container verification, operator tools. |
| `aurora_history/` | The observer index, evidence views and standalone history reader. |
| `site/` | The project page. |
| `tests/` | Host test suite. |
| `docs/` | Design notes, plans and reviews written during development. |

## Development

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest -q --ignore=tests/test_container_smoke.py
.venv/bin/ruff format . && .venv/bin/ruff check .
```

`scripts/verify_container.sh` builds an isolated stack and checks the containment properties. Run
it only in a checkout with no `.env`, never next to a live stack. The container smoke test runs
only with `AURORA_CONTAINER_SMOKE=1`. Set `VERIFY_HOSTS=4` to exercise four slots.
When the offline vendor assets live on a different disk, set `VERIFY_PARENT` to an
existing directory on that disk. The verifier uses a fresh child directory, disposable
image tags, local stubs and two loopback ports. Set `AURORA_TEST_CHROME` to an installed
Chrome or Chromium executable to run the browser tests.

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
