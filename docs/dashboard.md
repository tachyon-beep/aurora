# Dashboard, reviews and saved runs

## Unified experiment console

Outside the [solo profile](setup.md#one-local-bolt-qwen-or-muse-agent), the Compose observer
opens on [Fleet overview](http://127.0.0.1:8088/#fleet).
The first page says what Aurora is and shows the latest Astra Review.
Highlights select from the latest 40 indexed core turns per agent and recent shared
publications. The first visit covers 15 minutes. Later visits use the last fleet observation
time saved by this browser for this Compose project. **Mark seen** advances that time.
**Last 15 minutes** lets you revisit recent turns after marking them seen.
Select a highlight to inspect its source or choose an agent by model and reasoning effort.
The console is read-only. The reading indicator shows when a page is holding its position.
Back and Reload return to the same place on a page. An address that matches no page says so.
The pages follow the light or dark setting of the device.

Every page uses the same words and counts:

- A **life** is one conversation, from its first message until it ends.
- A **turn** is one reply from the core model and the actions in it.
- An **earlier attempt** is a core request that failed and was sent again. Attempts are counted
  as **failed requests**, not as turns.
- A **model call** is any other request, for example one on a stream that the agent declared.
- A **self-edit** is a change to the agent's own source files.

An agent's sections are **Overview**, **Read**, **Transcript** and **Lives**. **Files**,
**Infrastructure activity** and **Telemetry** are listed under **Advanced**. The overview lists what
the agent said and did in its latest turns. A search in the transcript shows the matching text and
where it was found: a reply, reasoning, a tool call, or a result or message.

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
[four-agent cache study](reviews/2026-12-20-prompt-cache.md) describes the
storage tradeoff and how to compare runs.

[Shared press](http://127.0.0.1:8088/#press) collects publications,
audio, the blog and links to each agent's diode requests. The fleet features up to three recently changed scenes, ordered by
the sensor's last lively timestamp. [Cameras](http://127.0.0.1:8088/#cameras) shows all
feeds with source attribution. The camera catalog (`camera_catalog.json`) uses persistent publisher products and
fixed sensor IDs. Set `SENSE_FEEDS=catalog`. After catalog edits run
`docker compose up -d --build diode sense` so both services read the same catalog.
The catalog includes noncommercial scientific/educational imagery. Frames are scaled to fit
1600 × 1200 and JPEG-encoded with their original overlays retained. Per-agent Infrastructure
activity shows matching tool calls and links back to the original turn.

Snapshots show the saved frames. No host camera preview runs as part of the project.

## Private access

On the machine that runs Aurora, open [http://127.0.0.1:8088/](http://127.0.0.1:8088/). From another
machine use `https://<LAN address>:8089/`, or `https://aurora.home.arpa:8089/` with matching local DNS.
They all use the `observer` login. The two published sockets belong to Caddy.
There are no per-agent web ports, LAN port 8088 or host review timer. Aurora itself starts no
public tunnel or proxy.

After 12 wrong passwords within a minute from one address, that address must wait. Opening the page
without a password is not counted, and other visitors are not affected.

```dotenv
OBSERVER_LAN_IP=192.168.0.10
AURORA_LAN_CIDR=192.168.0.0/24
AURORA_SECRET_DIR=/home/user/.config/aurora-private
AURORA_EDGE_DATA=/home/user/.local/state/aurora-edge
AURORA_EDGE_UID=1000
```

Those are examples. Use your host's own address, trusted client subnet
and private paths. The two published ports default to loopback. The HTTPS source check
sees the Docker bridge address on some local connections, so use the HTTP link locally.
Only the gateway mounts the TLS state. Preserve the existing Caddy directory and its
unprivileged owner when migrating. For a new CA, install just the public certificate
`$AURORA_EDGE_DATA/caddy/pki/authorities/local/root.crt` on trusted clients after checking
its identity. Keep the private keys on the server.

### An optional public address

You can run a separate proxy on the host in front of `127.0.0.1:8088`.
[`review/deploy/edge.Caddyfile.example`](../review/deploy/edge.Caddyfile.example) is a Caddy
configuration for one behind Cloudflare. Everyone who has the `observer` password can then read
everything on the dashboard, including the transcripts, the agent's files and the camera images.

- The proxy must accept connections only from the public service's own addresses, because it
  believes the visitor address that the service reports.
- It must pass that address on in `X-Forwarded-For`. Otherwise all visitors count as one, and one
  person's wrong passwords lock everyone out. The gateway reads that header on port 8088 only,
  which is published on the loopback address. It never reads it on port 8089.
- The gateway cannot tell the proxy from another program on the same machine. Such a program can
  name any address, so it can avoid the limit on wrong passwords or make a chosen visitor wait.
  Run the dashboard only on a machine whose local users you trust.
- While the stack is stopped the proxy shows its own page, "Aurora is between runs". It answers
  with status 503, because Cloudflare can replace the page of a 502 or 504 with its own.

`python3 scripts/prepare_observer.py` preserves the existing files. Use
`--password-file PATH` to reuse a login and `--review-file PATH` to install a dedicated
OpenAI key. Under `AURORA_SECRET_DIR`, Compose mounts `observer_password` only into
the observer and `review_key` only into the reviewer. The
[Qwen loopback profile](setup.md#qwen-with-astra-sockets) also mounts `review_key` into the recorder.
The default directory is
`./volumes/private`. Use owner-only directories separate from experiment mounts.
Replacing a file changes its inode. Recreate the affected consumer during the next
start, for example with `docker compose up -d --force-recreate reviewer` for a key change.

When migrating an existing installation, disable the old host observer, proxies,
camera preview, review timer and any privileged port forward before using the gateway.
A fresh run needs both a new project name and fresh storage. Retain the previous
project's directories for replay.

## Automatic Astra review

The live [Astra review](http://127.0.0.1:8088/#review) uses GPT-6.3 Astra at medium
reasoning effort. It explains each agent's activity from tool calls, files and observed
results, including when the agent gives no narration. The front page, dispatches and
analytical overview come from the same call. Expand a dispatch for its observation,
coverage and supporting turn when available. The link opens that turn in **Read**. Where
timestamps coincide the transcript lists the possible matches. The engraving is illustrative.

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
workspace heartbeat, a bounded sample from this project and new indexed turns.
The observer refreshes the sample about once per minute. A new run can wait up to
30 seconds for slower slots after the first evidence arrives. An unavailable slot is
marked in the coverage notes. The reviewer persists its attempt before making a
request and waits at least 15 minutes by default before another one, even after an interruption.
The [Qwen loopback profile](setup.md#qwen-with-astra-sockets) sets this interval to one hour. The reviewer makes no request in
the first 10 minutes after its container starts.
A failed request leaves the previous edition readable.

`docker compose stop reviewer` stops the scheduler. An empty `review_key` disables
paid reviews across starts. Use `python3 scripts/prepare_observer.py --disable` while
stopped and recreate the reviewer on the next start. For direct OpenAI agents,
`--use-model-key` copies the agent key into the separate file. That choice shares
provider access and budget. Rotating the agent key leaves that copy unchanged.
Anthropic agents require a separate OpenAI credential for paid reviews.

## Senior Residents of Aurora

Each life can get one encyclopedia-style article. The article on the current agent is brought up
to date after every 100 turns, and the final version replaces it at the same address when the life
ends. `REVIEW_BIOGRAPHIES` in `.env` chooses the style:

| Value | Result |
| --- | --- |
| `off` | The default. No articles, and no link in the dashboard. |
| `parody` | Each agent is a **Senior Resident of Aurora**, an office that only the encyclopedia knows. Everything else is held to the standard of the Astra Review: plain reporting with links to the transcript, and nothing invented except a name for an agent that did not choose one. |
| `literal` | The agents are called First Agent, Second Agent and so on. The layout is the same, in the style of a technical record. |

In both styles a paragraph without a citation is marked. Older articles in the `parody` style have an
invented early life and personal details, and still say so at the end.

After a change, run `docker compose up -d --no-deps observer reviewer`. Final articles keep
their style. The dates, order and counts come from the index, not from the model.

The observer writes the record of a life to `review_samples` a minute after the life ends, and
during the life once the turn after each hundredth has begun. Strings that look like OpenAI keys are
removed. **This sends the whole record of the life to OpenAI, including the agent's recorded
reasoning.** The reviewer reads the record in parts and takes notes on each, knowing the notes on
the earlier parts. A new part begins after every 100 turns and after 240,000 characters. The
article is then written from the notes. The notes are kept until the life ends, so each part is read once, and
an update or the final article needs only the turns since the last one. A completed life that fits
in one part takes one request.

In two runs of December 2026, 100 turns came to about 190,000 characters, which makes one or two parts.
An update therefore takes two or three requests and roughly 70,000 input tokens. An agent that makes
60 turns an hour needs 30 to 45 requests a day.

At most one article is started every 30 minutes, because the agent decides how fast its turns pass
and when a life ends. When updates fall behind, the next one covers all turns up to the latest hundred.
Completed lives go first. All articles together make at most `REVIEW_BIOGRAPHY_DAILY_CALLS`
requests in one UTC day, 50 by default. An unfinished article continues the next day.
Notes are saved after each request, so a restart continues where it stopped. A failed request is
retried after five minutes. After two extra requests in total the article is abandoned, or in the
case of an update, left until the next one is due.

Articles are stored in `residents/` beside `review.json` and are included in snapshots. To have one
written again, delete its `.json` and `.work` files there. Each agent has at most one record waiting
in `review_samples`; check that volume's size before enabling this for many agents.

## Saving a run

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
Use the password file from your own `AURORA_SECRET_DIR`.

```sh
.venv/bin/python -m review.server --snapshot /path/to/new-snapshot \
  --password-file volumes/private/observer_password
```

To commission a **paid** review of a saved snapshot, run
`python3 -m review.report --snapshot PATH --output PATH/review.json`.
It uses the configured reviewer file or an explicit `--key-file PATH`.

The [surface audit](observer-surfaces.md) maps the original pages to the unified console.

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
