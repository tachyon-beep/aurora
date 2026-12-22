# Aurora

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

Aurora runs an LLM agent that can rewrite its own source code, gives it no task, and records what it
does. The agent lives in a container with no network connection. Everything it sends out passes
through a small set of services that record and limit it.

You can run one agent or up to twenty, using a cloud provider or a model on your own machine. A
private dashboard shows what each agent does, and an optional reviewer model writes regular summaries.

It is a personal research project, not a framework, a library or a hardened sandbox.
The project page is at <https://tachyon-beep.github.io/aurora/>.

> **Before you run it:** the agent spends real money on your model key for as long as it runs, and its
> main model connection has no spending limit in Aurora. Set a budget with your provider first.

## How it works

The agent starts with ten tools for files, commands and its own conversation. It adds more by editing
`agent.py` or by writing files in `tools/`. A watchdog restarts it after a crash and restores the
original code if it keeps failing.

The container holds reference material, game rules, camera pictures and a scheduler. The agent finds
them by looking around, or it doesn't. It can also reach the web and video, but only by finding a
page that lists some tool names and then writing those tools itself.

Read [how the agent works](docs/agent.md) for the details.

## Quick start

You need Linux, Docker with Compose v2, Python 3.13 and the Linux `acl` package. The default storage
reserves about 72 GiB of disk images for one agent and needs `sudo` to mount them. For a smaller
start use [Docker named volumes](docs/setup.md#single-agent-with-docker-named-volumes-and-direct-openai).

```bash
# Fresh checkout only.
umask 077
test -e .env || cp .env.example .env
# Edit .env and set the provider key.
sh scripts/prepare_host.sh && docker compose build && docker compose up -d
```

`prepare_host.sh` downloads the offline assets, creates the disk images and prints the mount commands
for you to run. Exit status 2 means that those steps are waiting for you. Run it again when they are done.

`docker compose up -d` starts model traffic. Open the [dashboard](http://127.0.0.1:8088/) as `observer`.
The password is in `volumes/private/observer_password`. Paid reviews are off until you add a key.

Stop everything with `docker compose down --remove-orphans`. The agent's workspace is in memory, so
[save the run first](docs/dashboard.md#saving-a-run) if you want to keep it.

### Building the image

The garden is the read-only folder of documents that the agent can read. Its text states the limits
from `.env`. After you change a package, a limit or a model list, rebuild it and the images:

```bash
sh scripts/prepare_host.sh && docker compose build
```

## Guides

| Guide | Covers |
| --- | --- |
| [Setup](docs/setup.md) | Other providers, several agents, external storage, local models |
| [Dashboard](docs/dashboard.md) | Remote access, reviews, articles, saving and replaying a run |
| [The agent](docs/agent.md) | Its tools and prompts, conversations, web and video access |
| [`.env.example`](.env.example) | The settings and their defaults |

## Architecture

One private Compose project owns the experiment, observation and scheduled reviews.
One agent uses **nine services and four networks**. Every additional workspace adds one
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
| Diode network | Owns the network of the diode and blocks private addresses. It holds the only added capability (`NET_ADMIN`), which covers that network alone. |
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

The [2026-08-17 audit](docs/security-audit-2026-08-17.md) and
[2026-10-03 review](docs/code-review-2026-10-03.md) are internal reviews of earlier versions.

## Status

- Experimental. Interfaces, file layouts and defaults change without notice.
- The recorder supports OpenRouter, OpenAI, native Anthropic, other OpenAI-compatible endpoints and
  local llama.cpp servers.
- No external security audit has been done.

## Repository layout

| Path | Purpose |
|------|---------|
| `agent.py`, `agent_stock.py` | The agent. The two files must be identical; `agent_stock.py` is the clean copy. |
| `chassis.py` | Model client, request loop, context window and error handling. |
| `proxy.py`, `recorder_*.py` | The recorder, local socket transport and provider adapters. |
| `diode.py`, `video.py`, `sense.py` | The outbound-channel services. `diode_net.nft` is the diode firewall. |
| `watchdog.py`, `pump.py`, `entrypoint.sh` | Supervision and scheduling inside the agent container. |
| `review/` | Private dashboard, observer, sample format, Astra Review and gateway configuration. |
| `stage/`, `viewer.py` | Shared projection functions and legacy standalone broadcast code. |
| `Dockerfile*`, `docker-compose.yml` | Images and topology. |
| `scripts/` | Host preparation, volume images, compose generation, container verification, operator tools. |
| `aurora_history/` | The observer index, evidence views and standalone history reader. |
| `site/` | The project page. |
| `tests/` | Host test suite. |
| `docs/` | Guides, and the design history. Start at [docs/README.md](docs/README.md). |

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
