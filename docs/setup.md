# Setup guide

The [quick start](../README.md#quick-start) uses one agent, OpenRouter and preallocated disk images.
This guide covers the other arrangements.

| You want | Section |
| --- | --- |
| The smallest installation, with no disk images and no `sudo` | [Docker named volumes](#single-agent-with-docker-named-volumes-and-direct-openai) |
| To know what the default needs | [Default storage](#default-storage) |
| Claude models | [Native Anthropic](#native-anthropic-with-astra-review) |
| Several agents, or a different model for each | [Primary models](#configure-each-agents-primary-model) |
| Run data on another disk | [External storage](#one-instance-with-four-agents-and-external-storage) |
| A model on your own machine | [Local models](#one-local-bolt-qwen-or-muse-agent) |

## Default storage

The quick start keeps each kind of data in its own preallocated disk image, so a full volume cannot
fill the host's disk. The images take 72.4375 GiB for one agent or 204.8125 GiB for four. Creating
them needs `fallocate`, the ext4 tools and `sudo`. Docker images, build cache, logs and backups take
additional space. `prepare_host.sh` prints the mount commands and matching `/etc/fstab` lines. It also
prepares the vendor assets, garden, model console seed, Compose override, dashboard login and TLS directory.

The images survive container replacement and `docker compose down`. External storage and Docker named
volumes allocate space on demand instead, with no limit for each volume.

## Single agent with Docker named volumes and direct OpenAI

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

## Native Anthropic with Astra Review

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

## Configure each agent’s primary model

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

## One instance with four agents and external storage

Use the roster above with a fresh project name. One agent container runs four workspaces.
The four recorders share one image. The diode and its
network service share another, and the other six services use one image each.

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

## One local Bolt, Qwen or Muse agent

Use a stopped [external storage installation](#one-instance-with-four-agents-and-external-storage)
with its dashboard login and reviewer files already prepared. This profile uses
[Compose 2.24.4 or later](https://docs.docker.com/reference/compose-file/merge/#replace-value)
to replace the agent and recorder mounts and environment. The model runs on the host.
The nine Aurora services share the existing books and assets without copying the weights.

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

A model server handles whatever the agent sends, so run it isolated from your files and network. How it
behaves is [outside what Aurora promises](../README.md#containment).

**Start the selected model** in a foreground terminal. For an already configured and
built episode, start here.

```sh
.venv/bin/python scripts/local_episode.py serve
```

You supply the launcher, a script that starts llama.cpp. It is not part of this repository. The
default path is `~/bolt/start.sh`, and `serve --launcher PATH` selects another.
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
data. Web and media retrieval still go through the diode. [Astra Review](dashboard.md#automatic-astra-review)
uses its own OpenAI credential and can incur charges for the sampled activity it receives.

There is one workspace and one core model socket. Saltmere, the shared press and the fleet
switcher are disabled. Auxiliary model streams are disabled except in the Qwen loopback profile. The dashboard opens on the agent
and latest review. The garden, pump, cameras, outputs and history remain available.
`reset_context` saves a message and starts a new conversation in the same workspace. `reset_workspace` also restores
the workspace. Each new conversation starts at `Begin.`, followed by the name of the
folder that the previous conversation left, if there is one.
A plain reply still leads to an automatic message after the usual pause.

**Stop or switch** with `docker compose down`, then press Ctrl+C in the model terminal.
[Capture first](dashboard.md#saving-a-run) to save the RAM workspace. Run
`.venv/bin/python scripts/local_episode.py configure qwen speed` for a fresh Qwen run,
then repeat the two start commands. The solo images work for every model. To restore
the original project settings and its previous run directory, use
`.venv/bin/python scripts/local_episode.py restore` and rebuild with `docker compose build`.
Switching leaves prior run directories intact and starts no services.

### Qwen with Astra sockets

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

## Upgrading from named volumes

Older versions used Docker named volumes, and their data is not imported automatically. Stop the
old stack without deleting volumes, back up what you want to keep, mount the new images, copy the
data into each image's `data/` directory, set ownership to `65532:65532`, and run
`python3 scripts/volume_images.py check` before starting. The sense frame cache can be discarded.

## Resource limits

Each recorder allows two concurrent requests, 32 connections and up to 2 MiB per
request body. `REQUEST_MAX_BYTES` can lower that limit. The observer limits ordinary
downloads to 512 MiB and media responses to 32 MiB. Individual previews and camera
frames have smaller limits. See `.env.example` for operator settings.
