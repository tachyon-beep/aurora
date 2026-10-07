# Unified public surface: activation and rollback

Deployment update: the real-data two-host stack and loopback public service are now running. See the [deployment report](../audits/2026-10-05-two-host-deployment/README.md) for current paths, verified UID 65532, snapshot wiring, image IDs and rollback. Caddy remains unchanged. The original design/activation guidance below is retained for context.

Status: local build only, 2026-10-05. No ingress, container, experiment, credentials or public access were changed. `feat/unified-public-surface` contains the build; activation is a separate decision. This branch includes main tooling `6fdf559`, recovery `eb59380` and guidance `867b076` through merge `7c336a0`; preserve any subsequent main changes when integrating this branch.

## Ownership and configuration

The existing history process remains the sole indexer and owner of history SQLite files, raw records and summary jobs. The public server forwards only the existing history GET API routes to a fixed loopback history port. It streams complete downloads/comparisons in 64 KiB chunks; it does not index, summarize, collect or commission writing on a page request. The existing history reader and original CSS are retained; the enclosing header and additive CSS supply the shared visual language. The integrated shell opts into Overview-first landing and guarded automatic record checking; standalone history retains its prior landing behavior.

A separate `aurora_public.newsroom.Newsroom` SQLite file owns retained editorial excerpts, output versions, candidate state, stories/versions, edition snapshots, corrections, collection checkpoints and provider-attempt budgets. Never point this at an existing history index or an unrelated database. Initialization rejects unrelated nonempty databases before changing their schema. World and fixture identity are immutable for a store.

Example configuration (replace every placeholder; this is documentation, not an installed configuration):

```json
{
  "world": "replace-with-explicit-world-id",
  "database": "/absolute/dedicated/aurora-public/newsroom.sqlite",
  "history": {
    "1": "/verified/history-state/host-1/index.sqlite",
    "2": "/verified/history-state/host-2/index.sqlite",
    "3": "/verified/history-state/host-3/index.sqlite"
  },
  "outputs": "/home/john/aurora/volumes/diode/data/blog",
  "history_port": 8098,
  "port": 8129,
  "fixture": false,
  "provider": {"enabled": false},
  "feedback_enabled": false,
  "public_origin": null
}
```

The earlier runtime audit found history on `127.0.0.1:8098` and a shared diode blog directory. Verify the active process's actual state directory, intended world, public source scope and output path before using this example. The history script's default is under the operator's XDG state directory, which may be overridden. Neither repository presence nor a shared feed proves public authorization or individual authorship. Do not connect consoles, private services, credentials or additional transcript sources through this configuration.

History collection uses read-only SQLite transactions against schema 2. SQLite may create WAL/SHM coordination sidecars; no source schema, indexed rows or raw logs are changed. The collector reads bounded text and observed tool call/result details, retaining truncation/provenance. Outputs are bounded regular Markdown files opened without following symlinks; individual authors remain unverified. Each changed artifact gets a content-derived retained version. Collection catches up 100 history entries per host per invocation. The output collector processes at most 1,000 files and reports partial status beyond that; larger feeds need an explicit backfill strategy before readiness can pass.

An anchor/revision/cursor check detects common world resets and stops ingestion for that host. Reader source links recheck the first entry and exact pinned entry against the current upstream. These checks cannot distinguish worlds with identical copied prefixes: the operator's explicit world identity is authoritative. A new world requires a new world identifier and separate database; do not relabel an old store. Retain old state and plan its archive route separately before retiring its service.

## Local operation after source approval

Set `PUBLIC_CONFIG` to an operator-owned JSON configuration and run from the chosen checkout. The commands below are a runbook, not actions executed during this build.

```sh
.venv/bin/python scripts/public_site.py --config "$PUBLIC_CONFIG" init
.venv/bin/python scripts/public_site.py --config "$PUBLIC_CONFIG" collect
.venv/bin/python scripts/public_site.py --config "$PUBLIC_CONFIG" status
.venv/bin/python scripts/public_site.py --config "$PUBLIC_CONFIG" check
.venv/bin/python scripts/public_site.py --config "$PUBLIC_CONFIG" serve
```

`serve` binds loopback only and inherits the history Host check. History and editorial reading remain GET-only. Optional publication feedback exposes only the bounded same-origin event endpoint described in the [feedback runbook](2026-10-05-public-feedback.md); it is disabled by default. No scheduler is installed by these commands. Schedule `collect` independently only after activation approval; for example every 30 seconds while catching up. Its process lock prevents overlapping collection, and snapshots and checkpoints commit together per source. A collection older than one hour, a missing source or partial/world-changed state produces a visible notice and fails readiness. The last saved edition remains readable.

Editorial operation is private CLI only. `candidates` shows the work queue; `status` gives `edition` and `state_version`. A reviewed JSON decision array can be applied with both optimistic concurrency checks:

```sh
.venv/bin/python scripts/public_site.py --config "$PUBLIC_CONFIG" apply /absolute/reviewed-decisions.json --expected-edition 0 --expected-state-version 0
```

Use actual current numbers. Supported actions are publish, update, promote, retire, correct, watch and dismiss. Versions and archived editions preserve prior articles; corrections are visible. An empty decision array is valid. There are no public operator endpoints.

## Optional model activation

No paid provider call has been made. Obtain explicit approval for the complete provider endpoint, model, dedicated credential environment variable, daily attempt cap, token bounds and monetary budget before enabling a provider or scheduling `write`. A daily request cap is **not** a dollar budget. Pricing and account spending controls need separate verification at activation.

The `provider` object accepts `enabled`, `endpoint` (complete chat/completions URL), `model`, `api_key_env`, `maximum_daily_requests`, `max_output_tokens`, `max_input_bytes`, `max_source_bytes`, `max_response_bytes`, `max_candidates`, `max_sources`, `timeout_seconds` and optional `thinking` (`"enabled"` or `"disabled"`). Omit `thinking` for providers that do not support that API control. The completion bound permits up to 65,536 tokens. DeepSeek thinking shares that budget with the final article JSON; use an explicitly approved budget large enough for both, and increase `max_response_bytes` to accommodate the returned reasoning envelope. Defaults are disabled/zero paid attempts. Credentials are supplied explicitly through the named variable, never `.env` discovery or a key in the JSON file. HTTPS is required except for a loopback test provider. Ambient HTTP proxies, redirects and automatic retries are disabled. Validate settings with `check`; it makes no provider request.

An approved operator runs one cycle with:

```sh
.venv/bin/python scripts/public_site.py --config "$PUBLIC_CONFIG" write --allow-provider
```

If recurring operation is approved, schedule this separately at an agreed cadence; it is not coupled to visitors or collection. The durable lease/budget counts attempted requests including failures and crashes. Candidate rotation prevents repeated watchlist or failed/quiet requests monopolizing the queue. The model receives a bounded evidence packet and may make only validated decisions citing retained same-world sources. Invalid output, stale state, errors and timeouts preserve the last edition. Structural validation does not prove editorial truth: real-provider factual quality remains untested and requires a reviewed canary before unattended use.

Completion tokens and input bytes are independent budgets. A large reasoning allowance
does not increase the evidence the editor receives. Pending evidence gets longer excerpts
than repeated citations from active stories; all citation identities and durable originals
remain retained. The worker splits each batch between the newest fifteen minutes of
pending evidence and the rotating older queue, so a growing backlog does not conceal
current developments. HTTP requests use short request-local source/candidate labels;
responses map back to exact retained identities before normal validation. Unknown labels
and citations outside the packet remain rejected. At capacity, the editor can retire an older story and publish a
stronger development in the same validated batch. Retirement preserves archived versions
and does not imply a correction. Failed cycles report a fixed `failure_kind` in the private
CLI result without copying exception text or credentials into logs.

`timeout_seconds` accepts up to 600 seconds for large reasoning responses. Match the
private service deadline to the approved timeout plus startup/shutdown allowance;
the durable request lease grows with the configured timeout. The public process still
has generation disabled, and requests never retry automatically within a cycle.

## Cutover acceptance

Before changing public routing, verify:

1. The proposed source indexes, outputs and world are the approved public material; no new private data is being exposed. Readiness passes with provider disabled, an empty but usable Broadsheet, original Outputs and all configured hosts.
2. Compare the original history API with the new proxy for hosts, revisions, lives, turns, stream, entries, preview, fields, comparison, find, coverage and deliberate downloads. Preserve `/history?host=…&entry=…&rev=…` links, current/older revisions, tool results and raw download bytes. Test source loss and a reset in an isolated fixture.
3. Review desktop and 320/390-pixel layouts, keyboard navigation, help/Escape, visible focus, source links and output rendering. Conduct assistive-technology and real-device review; current evidence is headless Chrome, not a screen-reader certification.
4. Confirm GET leaves editorial state untouched and cannot call a provider. Rehearse restart with the same editorial database, quiet cycles, concurrent writers, correction, retirement and archived versions.
5. Back up the dedicated editorial database with SQLite's online backup API while running, or copy it only after stopping its own writers and server. Do not copy a live WAL database's main file alone. Keep the existing history service and its state in place. Restore the backup into a separate local rehearsal directory, verify saved editions, source snapshots and correction history with no paid writer enabled, then retain the verified backup.
6. Capture and retain the exact active ingress configuration, deployed checkout revision, service launch/configuration files and collector/writer schedule definitions before changing routing. Record the original history upstream and Host rewrite. Store these operator artifacts privately; do not copy credentials into this repository or the public site. The rollback uses this saved configuration.

The earlier audit found Caddy redirecting the public root to `/history` and forwarding the public site to 8098. An approved cutover would remove that old root redirect and send the agreed public routes to the new loopback site port, rewriting Host to the upstream host:port as the existing history deployment does. Keep the private stage/console/viewer boundaries unchanged. Test the exact chosen configuration before reload. No Caddy configuration is installed or reloaded by this branch.

## Rollback

Restore the saved prior Caddy root redirect and history proxy target (8098), validate and reload only when authorized. Stop only the newly installed public-site collector/writer schedules and server if necessary. Keep the editorial database, retained sources and configuration for diagnosis and later resumption. The history process, active experiment containers, volumes and private consoles require no restart or rollback. Do not remove or migrate their files.

## Obsolete duplicates and follow-up

The fixture-only `scripts/broadsheet_preview.py` and deterministic `aurora_public/editorial.py` remain as reproducible design/demo tools, not production entry points. Stage commentary, fixed-canvas spectator variants, old overview and static project-site deployment remain unchanged. Prefer the four-view shell as the eventual public entry point, preserving useful history depth and output access before decommissioning any old route. Do not silently redirect private controls into public navigation. General interactive artifacts, audio/live-stage integration and multiworld browsing require separate contracts; this build deliberately ingests the existing history indexes and shared Markdown publication feed.
