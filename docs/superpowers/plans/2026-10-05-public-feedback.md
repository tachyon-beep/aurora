# Original publication feedback: storage and activation

Deployment update: the real-data two-host stack and loopback public service are now running. See the [deployment report](../audits/2026-10-05-two-host-deployment/README.md) for current paths, verified UID 65532, snapshot wiring, image IDs and rollback. Caddy remains unchanged. The original design/activation guidance below is retained for context.

Local implementation only, 2026-10-05. No current live publication, mount, permission, container or public route was changed. The synthetic preview enables this feature against a dedicated `/tmp` blog directory.

## Events and identity

On an original publication page (`/outputs/{source-id}` or its `/sources/{source-id}` alias), the browser sends one same-origin `POST /api/outputs/{source-id}/feedback` with `{"event":"view"}`. Loading the HTML alone does not increment it. JavaScript initialization is guarded against duplicate module execution. A reload or another tab is another page-open event; browser back/forward cache restoration does not commission another initialization. JavaScript-disabled visits are not counted. A failed mutation is not retried automatically, because its delivery may be uncertain.

The four buttons send `{"event":"reaction","reaction":"thumbsup"}` (or `heart`, `thinking`, `surprised`) on explicit clicks. Duplicate clicks are intentionally accepted. Counts describe accepted events, not unique visitors; there are no accounts, cookies, visitor identifiers or anti-cheat system. Counts are visible and accessible through button labels and a polite status message. No post content is executed.

`GET` of the page, output index, feedback endpoint, history API or automatic Content refresh never increments feedback. `GET /api/outputs/{source-id}/feedback` returns counters without creating a missing sidecar or lock. POST bodies are at most 256 bytes of JSON with only the expected event fields. The server resolves the retained 64-character source ID through the newsroom, checks output/world/basename identity, and never accepts a filesystem path from a request.

A stable **post** is the configured world plus publication basename. Captured revisions of the same Markdown file share feedback, while their retained source text and hashes remain separate. A new filename is a new post. Renaming files does not carry counters automatically. The original Markdown and retained source snapshots are never rewritten by feedback.

## Sidecars and schema

For `20261005_120000_000000.md`, feedback lives in the adjacent `20261005_120000_000000.md.feedback.json`:

```json
{
  "schema": 1,
  "world": "approved-world-id",
  "post": "20261005_120000_000000.md",
  "post_id": "<sha256 of compact JSON [world, basename]>",
  "views": 0,
  "reacts": {"thumbsup": 3, "heart": 0, "thinking": 0, "surprised": 0}
}
```

All counts are integers from zero through JavaScript's largest safe integer (`2^53-1`). The JSON is bounded to 4 KiB. Sidecars use mode `0644`; a persistent adjacent `.feedback.lock` uses `0600` for the service account. Writers serialize through `flock`, write a fresh temporary file and atomically replace/fsync the sidecar. Readers share an existing lock without creating files. Thread/process concurrency, restart persistence and read/update races are tested. Invalid or mismatched existing JSON is rejected, not replaced with zero counts. The palette and source identity remain distinct from author attribution.

Only existing regular `.md` publications with safe ASCII basenames (letters, digits, `_`, `-`, `.`, at most 200 characters, no `..`) are accepted. These include the timestamp names created by `diode.write_post`. Symbolic links, special files, hardlinks and unsafe directory components are refused. A retained source whose original publication is deleted or unavailable stays readable, but its feedback returns unavailable. The collector already selects `.md` files, so sidecars do not become posts or editorial evidence automatically.

## Exact existing path and future wiring

`diode.py` defines `BLOG_DIR = DIODE_DIR/blog`; `write_post` creates timestamped Markdown there. The existing Compose bind is `${AURORA_VOLUMES_DIR:-./volumes}/diode/data` → `/diode`. With the audited Nyx path, the same pair of files is therefore:

- Host: `/home/john/aurora/volumes/diode/data/blog/<post>.md` and `<post>.md.feedback.json`.
- Existing agent container: `/diode/blog/<post>.md` and `<post>.md.feedback.json`.

A host-deployed public service uses that host blog path as its existing `outputs` configuration. No additional agent mount is needed for sidecars to be visible. For a future isolated public-service container, bind **only the blog subdirectory** read/write to `/publications`, configure `outputs` as `/publications`, give editorial state its separate persistent volume, and supply approved history indexes read-only or keep collection in the existing approved host process. Do not mount the whole diode command directory into the public service merely to write counters. This is wiring guidance; no container definition or mount was installed.

Read-only inspection found the current host blog directory owned by **65534:65534, mode 0755**, while the current host account is UID 1000. Consequently the current host account cannot create these sidecars. Before activation, explicitly provision a service identity with the required narrow create/replace/fsync access (for example an approved isolated service running as the directory's UID 65534), plus access to its own editorial state and approved read-only sources. Keep the same writer identity for mode-0600 lock files. Do not make the live directory world-writable or change ownership as part of this local task. Any account/mount/permission decision is a separate deployment step.

## Configuration, checks and rollback

The default is `"feedback_enabled": false`. To activate after source and deployment approval, set it to `true` with an approved `outputs` directory. Direct loopback review accepts the site's exact loopback Origin. For a public reverse proxy, configure `"public_origin": "https://aurora.foundryside.dev"` only when that is the approved active browser origin. No wildcard is allowed. Keep the existing loopback Host rewrite; no CORS grant is needed. Requests from other/missing Origins fail without incrementing. This is baseline browser request handling, not visitor authentication or anti-cheat.

`public_site.py check` reports whether the configured feedback directory is writable by the process and refuses readiness when enabled feedback lacks that access. This read-only preflight does not prove every existing lock's ownership or exercise a real write. Rehearse a post open and reaction in a separate fixture directory under the final service identity, inspect the sidecar from a correspondingly mounted test container, restart, and confirm the exact counts before production activation.

Back up the Markdown, JSON sidecars and editorial database together according to their respective safe backup procedures; locks carry no counts. To disable feedback, set `feedback_enabled` false and restart only the new public service when authorized. The feedback API then refuses mutations and the widget is absent. Retain existing JSON for later resumption; original publications and experiments do not need modification or restart.
