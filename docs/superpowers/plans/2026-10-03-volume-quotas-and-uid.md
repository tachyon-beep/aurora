# Volume quotas and uid 65532: implementation plan (2026-10-03, amended 2026-10-04)

**Status:** amended for plan reviews 1 and 2; approved for execution 2026-10-04

Source: `docs/superpowers/specs/2026-08-17-volume-quotas-and-uid-design.md` (approved), audit D1/D2/D3
(`docs/security-audit-2026-08-17.md`, addendum), review R8 (`aurora-3b91aa1bbd`).

Operator rulings, 2026-10-03:
- Transcripts: "Keep everything; bound by quota only." No automatic deletion of the external
  record. The operator prunes by hand.
- Multi-host is live at `AURORA_HOSTS=4`. Every per-host volume needs a bounded backing, and the
  generator emits it.
- "Plan it now, build after a deploy window" was superseded by O1.

Operator decisions, 2026-10-04 (also recorded in `docs/code-review-2026-10-03.md` A.8):
- **Fresh start.** Docker on this host holds no Aurora named volumes, containers or images. The
  operator confirmed this is deliberate, so there is nothing to migrate: the first start runs on
  empty bounded images.
- O1: build now, with the stack down, and start it once the quotas are in.
- O2: the table's sizes as they stand, with the images in `./volumes` (the `AURORA_VOLUME_IMG_DIR`
  default).
- O3: fail closed. A missing mount refuses to start the service (SC6).
- O4: 7 days. Moot after a fresh start, because no old named volumes exist.
- O5: `/build` moves to the same `data/`, fail-closed layout in this build (SC9).
- O6: an 80% warning threshold; `data/` is mode 0755.
- O7: `runtime.md` is unchanged, and the `/state` sentence stays as invariant 6 licenses it.
  `noexec` stays out of scope.
- `/build` is recreated at the 10G default; `AURORA_BUILD_SIZE` stays unset.
- The old frames in `volumes/sense` are cleared before first start.

Plan review 1 (Codex, 2026-10-04) returned CHANGES_REQUESTED. The controller accepted every item
with rulings, and this revision applies them:
- verify runs only in the worktree, under a sanitized environment, at two hosts;
- a stale `IMG.tmp` never reaches the final image at the wrong length;
- sparse backing fails readiness;
- Task 5's retention contract matches `proxy.py`;
- container logs are bounded;
- storage settings are literal;
- the permission probes are explicit;
- `prepare_host.sh` separates remediable from fatal failures.

## Spec conflicts

The spec predates multi-host, `/video`, the stage console split, the retention ruling and the
fresh start.

- **SC1 Retention.** Spec Phase 1c prunes archives to `TRANSCRIPT_ARCHIVE_KEEP=20`. The ruling
  keeps everything. *Resolution:* drop Phase 1c and write no deletion code. This also covers
  `events-*.jsonl.gz`, which the same `rotate_if_needed` writes every 16 MiB (`proxy.py:224`).
  After the fresh start every transcript image begins empty, so its size is a growth runway, and
  the fill warnings (Task 5) say when it runs short.
- **SC2 Scope.** The spec names six volumes for one host. Compose declares nine named volumes
  (adding `llm_sock`, `video` and `stage_state`) plus the `/build` bind, and `build_compose._volumes`
  adds five per further host. *Resolution:* all ten kinds become bounded images under one layout,
  and no named volume remains: 10 images at N=1, 25 at N=4.
- **SC3 Sizes.** The spec sized `/state`, `/diode` and `/pump` for one writer, and transcripts for
  a 20-archive cap. *Resolution:* use the table below. `/state` becomes 4G (four writers) and
  transcripts 32G per host. Every size can be overridden. `volume_images.py plan` refuses to
  allocate when the images would leave the host filesystem under 10% free. The total is about
  200 GiB preallocated at N=4 with `/build` at 10G, against the spec's 27 GiB (O2 accepted it).
- **SC4 The uid reference set is incomplete.** It misses `Dockerfile.video`, every generated
  `/workN` tmpfs (`build_compose.py:350`, which fails just as the spec warns for `/work`), several
  test pins, and `verify_container.sh`'s 0700 `mktemp` directory. The compose `/work` line has
  moved to `:131`. *Resolution:* Task 1.
- **SC5 Bind mounts are not project-scoped, and verify inherits its caller's world.**
  `verify_container.sh` isolates itself with the compose project `aurora_verify_$$` and relies on
  project-scoped named volumes. With `./volumes/...` binds, a verify run would mount the live
  `/state`, `/pump` and transcripts into a second agent. It already does this today with
  `./volumes/sense`, so the verify stack's sense service writes frames into the live directory.
  Compose also interpolates the project `.env` and every inherited variable, which hands the verify
  stack any speech key, summary key or feed list in scope (`docker-compose.yml:149,198,291`). The
  Python helpers read `.env` on their own (`scripts/build_console_seed.py:83-93`), and the garden
  probes the real build image (`scripts/build_garden.py:59-61`).

  *Resolution:*
  - Every host directory a service writes (each image's `data/` and the sense directory) sits
    under `${AURORA_VOLUMES_DIR:-./volumes}`.
  - Verify runs only in a checkout with no `.env`, re-executes itself under `env -i`, points
    `AURORA_VOLUMES_DIR` at a scratch root, and gives every helper explicit inputs (Task 6).
  - `/vendor` and `/corpus` stay at `./volumes/...` and are mounted read-only.
  - The spec's "verify asserts each bounded mount is its own device" becomes
    `volume_images.py check`, which the operator runs after start (Deployment). Verify stays
    isolated and does not call it.
- **SC6 Fail-open after reboot.** The spec accepts warn-and-proceed, as for `/build`. But
  `volumes/build` is **not a mountpoint** and `/etc/fstab` has no Aurora entry, so the hazard is
  already live. For `/state`, an unmounted bind shows the agent an empty `/state`, which falsifies
  `runtime.md`'s "not cleared" and forks state onto the host disk, hidden once the image is
  mounted. Binding an ext4 root would also put `lost+found` in every agent-visible volume.
  *Resolution:* each image holds a `data/` directory. Only the operator's sudo block creates it, and
  only after `mountpoint -q` confirms the image is mounted (Task 2). Compose binds `<mnt>/data` in
  long syntax with `bind.create_host_path: false`, so a missing mount refuses to start the service.
  The fstab lines carry `nofail`, and the entrypoint warning stays as a second layer, `/build`
  included.
- **SC7 Migration.** The spec copies `/var/lib/docker/volumes/...` with `cp -a`, runs `chown -R`,
  keeps the old volumes, and rolls back by reverting compose. *Resolution:* the fresh start leaves
  nothing to copy. There is no migration tooling, no hold container, no reverse migration and no
  retention period. The images start empty, and Deployment carries a fresh-start runbook and
  rollback.
- **SC8 Pump backstop.** The spec renames the backstop "clear the host directory". With several
  hosts that wipes every host's entries, and under uid 65532 it needs root. *Resolution:*
  CLAUDE.md names the exact command (Task 7).
- **SC9 `/build` (O5).** The spec leaves `/build` as it is and keeps `create_build_volume.sh` as a
  thin caller for existing operator notes and fstab lines. There are none: no fstab entry exists
  (SC6). The live `volumes/build.img` (5 GiB) has no `data/`, its root is owned by uid 1000, and it
  may hold stale `/build` contents at that root. The new creator never reformats an existing image.
  `create_build_volume.sh` skips more than `mkfs` when the image file exists:
  - it skips `fallocate` and `mkfs`, so an image whose `mkfs` failed stays unformatted for good,
    and an old image keeps its old root owner;
  - it never checks that the file is ext4;
  - it only warns when the size differs.

  When the image file is absent it creates one, and on every run it mounts the image, without
  `nosuid,nodev`. The fstab line it prints lacks `nofail`. It exits 1 when it cannot mount, which
  aborts `prepare_host.sh` (`set -eu`) before the sense helper and the garden. *Resolution:* the
  operator removes the old image by hand. Its contents are disposable, because `/build` is wiped at
  every start. `/build` becomes the manifest's `build` kind, created by the generic creator like
  every other image. `create_build_volume.sh` is removed (Task 2).
- **SC10 Container logs.** Image quotas do not bound Docker's own logs. The recorder prints
  response bodies to stdout (`proxy.py:870-889`). `/etc/docker/daemon.json` on this host sets no
  `log-driver` or `log-opts` (checked 2026-10-04), and compose sets no `logging`, so every
  container's json-file log is unbounded on the host disk. *Resolution:* bounded json-file logging
  on every service, base and generated (Task 5).

## Bounded volumes

"Writable by the agent" means a mount the agent container can write. All hosts share that one
container, so every host can write every host's `telemetry_n` and `llm_console_n`. In the mounts
column, `{n}` is empty for host 1 and the host number otherwise. Roles are the services that mount
the volume: the base service for host 1 and `<role>_n` for each further host. The agent is one
container, so all of its mounts belong to the `agent` role.

| image (N=4 count) | default | variable | writable by the agent | mounts (role target, `ro` = read-only) | why this size |
|---|---|---|---|---|---|
| `state` (1) | 4G | `AURORA_STATE_SIZE` | yes | agent `/state` | Was 696K at the spec. Four hosts now keep durable state here. |
| `diode` (1) | 4G | `AURORA_DIODE_SIZE` | yes | agent `/diode`; diode `/diode`; stage, stage_console `/diode` ro | Spec figure: utterances and fetched media. |
| `pump` (1) | 1G | `AURORA_PUMP_SIZE` | yes | agent `/pump` | Spec figure: entries and capped logs. |
| `video` (1) | 4G | `AURORA_VIDEO_SIZE` | yes | agent `/video`; video `/video` | Its root is the agent's own and unpruned (ruling 5). |
| `build` (1) | 10G | `AURORA_BUILD_SIZE` | yes | agent `/build` | Wiped at every start and incarnation boundary. The live 5G image is recreated at the 10G default (SC9; operator decision 2026-10-04). |
| `telemetry`, `_2.._4` | 12G | `AURORA_TELEMETRY_SIZE` | yes in practice (pruned every 5 s) | agent `/telemetry{n}`; stage, stage_console `/telemetry` ro | Spec: a full volume only makes telemetry stale. |
| `transcripts`, `_2.._4` | 32G | `AURORA_TRANSCRIPTS_SIZE` | no; the recorder writes it, but the agent's requests drive it | recorder `/transcripts`; viewer, stage, stage_console `/transcripts` ro | Kept forever; roughly 1-7 months at 0.15-0.9 GiB per day. `check` reports the fill. |
| `llm_console`, `_2.._4` | 64M | `AURORA_LLM_CONSOLE_SIZE` | yes | agent `/llm/console{n}`; recorder `/llm/console` ro | Spec figure: one capped JSON file. |
| `llm_sock`, `_2.._4` | 64M | `AURORA_LLM_SOCK_SIZE` | no (`:ro`) | agent `/llm/sock{n}` ro; recorder `/llm/sock` | Sockets plus three recorder documents. |
| `stage_state`, `_2.._4` | 256M | `AURORA_STAGE_STATE_SIZE` | no; stage only | stage `/stage-state` | Documents of at most 1 MiB, a few per life. |
| `sense` (host directory) | none | none | no | sense `/sense`; agent, stage `/sense` ro | Bounded by its writer's ring. Not an image; moved under `AURORA_VOLUMES_DIR` (SC5); cleared and chowned before first start. |

Totals: 57 GiB at N=1 and 13 + 4 x 44.4 ≈ 190 GiB at N=4, plus `/build` at 10 GiB (the default,
chosen 2026-10-04). Container logs add at most 50 MiB per container (SC10), about 1 GiB for the 21
containers at N=4.

### Adding a volume kind

`scripts/volume_images.py` holds the manifest: one entry per kind, with the columns above. Every
consumer that can import it derives from it:
- the image list, the creator calls and the fstab lines in `prepare_host.sh`;
- `plan` and `check`;
- the scratch layout in `verify_container.sh`;
- every per-host mount the generator emits.

So for those consumers, adding a kind is one manifest entry plus its `AURORA_<KIND>_SIZE`
variable.

Three places cannot import it, and each is pinned to it by a test that names the missing entry:
- `docker-compose.yml` describes host 1 and is never generated. Its mounts are pinned for the
  ten kinds it declares today (`in_base` true).
- `entrypoint.sh` runs in the image, where `scripts/` is absent. Its checked paths are pinned to
  the manifest's agent targets.
- The `Dockerfile` mountpoint line is pinned the same way.

A kind added later is `in_base` false: the generator emits its mounts for host 1 as well as for
every further host, so `docker-compose.yml` stays untouched. That is the shape the polls revision
(`docs/superpowers/specs/2026-10-03-audience-presence-and-polls-revision.md`) needs. Its
`poll_n`, `poll_public_n` and `tally_n` become three manifest entries with their sizes and role
mounts. The polls plan then adds:
- its own service templates, which call `mounts_for`;
- a gate field on the manifest, so the switch's off state creates neither images nor mounts;
- the `/pollN` line in `entrypoint.sh`.

## Global Constraints

These bind every task.

**Rules and files**
- Read `CLAUDE.md`. Invariants 3, 5 and 6 bind hardest. No service, entrypoint, watchdog or pump
  lists, reads, copies or clears `/state`, and nor does anything they invoke. The entrypoint check
  `stat`s mount roots only. `volume_images.py` and `create_volume_image.sh` are operator tooling:
  they run on the host, are never invoked by a component, and never ship in an image (`scripts/`
  is not on the `Dockerfile` allow-list).
- Do **not** edit the prompts, the `.weft` block, `agent.py` docstrings, the generated files,
  `.env`, or the garden templates. No volume capacity is added to `runtime.md`: invariant 6's
  `/state` sentence is the whole licence (O7). `runtime.md`'s `/build` sentence ("its contents are
  cleared when a session ends") stays true: the entrypoint and watchdog wipes act on the bound
  `data/` and are unchanged.
- **No automatic deletion of records.** Nothing deletes a committed transcript, events file,
  archive, agent data, image or mount point. Removing the old `volumes/build.img`, emptying
  `volumes/build` and clearing the old sense frames are operator commands in Deployment.
  Two removals of a component's own unfinished temporary file are allowed:
  - the creator removes a stale `IMG.tmp` that was never given the final name, only when no loop
    device is attached to it (Task 2);
  - `rotate_if_needed` removes its own incomplete `<archive>.tmp` after a failed rotation, as it
    does today (`proxy.py:188-194`).
- **`data/` exists only inside a mounted image.** Nothing ever creates `data/` under an unmounted
  mount point of the configured `AURORA_VOLUMES_DIR`. The one place that creates it there is the
  printed line `mountpoint -q <mnt> && [ "$(stat -c %u:%g:%a <mnt>)" = 0:0:755 ] && sudo mkdir -m 0755 <mnt>/data && sudo chown -h 65532:65532 <mnt>/data`.
  `mkdir` refuses any existing entry, a symlink included, so nothing already at `data` is ever
  followed; `chown -h` never follows a link; and the `stat` guard refuses an image root that is
  not root:root 0755. (`install -d` follows a symlinked final component and is not used.)
  Verify's scratch root and the tests' temporary trees are not mount points of the configured
  root: verify's exists to exercise the warning path.
- **The image root stays root:root, mode 0755.** No 65532 process can then rename, remove or
  replace `data/`, and containers see only `data/`. Nothing chowns or chmods an image root. The
  creator's 0555 mode applies to a mount point only while nothing is mounted on it.
- **Volume contents are hostile input on the host.**
  - Never follow a symlink. The host tooling refuses a symlinked image, `IMG.tmp`, mount point,
    `data/` or sense directory, and inspects with `lstat`, never `stat`.
  - No privileged recursive `chown` or `chmod` over volume contents. Deletions use
    `find -mindepth 1 -delete` or `rm -rf`, neither of which follows a link.
  - Never execute or interpret content.
- **Storage settings are literal.** These values are refused (exit 1, naming the variable) when
  they contain `$`:
  - `AURORA_VOLUMES_DIR`, `AURORA_VOLUME_IMG_DIR` and `AURORA_BUILD_IMG`;
  - every `AURORA_<KIND>_SIZE`;
  - `AURORA_VOLUME_WARN_PERCENT`.

  `env_value` strips quotes but does not implement compose interpolation, so `${BASE}/volumes`
  would resolve one way for the tooling and another for compose. Precedence follows compose:
  - a variable present in the process environment, even empty, wins over the env file;
  - then, as `${VAR:-default}` does, an empty value means the default.
- **One deploy unit.** Tasks 1-7 live on one branch, which merges before the runbook starts. The
  uid change alone leaves `/build` and `/sense` unwritable and every volume unbounded. The bind
  change alone refuses to start, because `data/` does not exist until the operator's block has run.
  Never merge or deploy a subset.
- **One uid.** Every service runs as 65532:65532. Volumes shared between services need that shared
  uid: agent and diode on `/diode`; agent and video on `/video`; agent and recorder on
  `/llm/console*` and `/llm/sock*`, where `connect()` needs write permission on the socket.
  cloudflared already runs as 65532 in its own image and mounts nothing.
- Standard library only.
- `scripts/volume_images.py` is the single source of names, sizes and paths. It reads the env file
  through `build_console_seed.env_value` on `source_path()`, under the precedence above, and never
  runs `source .env`, which holds keys. `plan(count, ...)` takes the host count as an argument; at
  module level `volume_images` never imports `build_compose`. Mount helpers stay POSIX sh.
- Sizes are parsed by one function, `volume_images.parse_size`, which `build_garden._size_bytes`
  delegates to: an integer followed by K, M, G or T (IEC, as `fallocate` reads them), rejecting
  `10GB`, `1.5G` and a bare number.
- Agent-readable text stays bland and factual. `volumes` stays in `.dockerignore` and
  `.gitignore`, pinned by a test.

**Python and tests**
- Tests: `.venv/bin/python -m pytest -q -p no:cacheprovider --ignore=tests/test_container_smoke.py`.
  The baseline at `9f34223` is 2290 passed, 1 skipped (run 2026-10-04).
- Lint: `.venv/bin/ruff format . && .venv/bin/ruff check .`
- **Implementers never run `docker`**, `sudo`, `mount`, `prepare_host.sh` or the network, and
  never touch the real `./volumes` or `/etc/fstab`.
  - Shell scripts are tested with PATH stubs that log their calls.
  - Python tooling takes injectable probes and command runners.
  - Docker checks belong to the controller's final verification and the operator's runbook.
- Negative topology tests assert on mount **targets**: after this change
  `"state:/state" not in text` passes vacuously.

**Commits**
- Commit messages are factual and benign.
- End each one with the Co-Authored-By line your harness provides.

## Task order and handoffs

The tasks run sequentially, one implementer each, in the order 1 to 7. Each starts from the
previous task's commit.

| task | depends on | shared files it hands on |
|---|---|---|
| 1 | none | `docker-compose.yml`, `build_compose.py`, `create_sense_volume.sh`, `test_multi_host.py`, `test_stage_topology.py`, `test_host_scripts.py` |
| 2 | 1 (the sense helper's exit codes, the banned-uid test) | `volume_images.py`, `test_host_scripts.py`, `test_startup.py` |
| 3 | 2 (`plan`, `mounts_for`) | `docker-compose.yml`, `build_compose.py`, `compose_text.py`, `test_multi_host.py`, `test_stage_topology.py` |
| 4 | 2 (the manifest's agent targets) | `entrypoint.sh`, `test_startup.py` |
| 5 | 3 (the long-syntax parser, the generator's per-service shape) | `docker-compose.yml`, `build_compose.py`, `compose_text.py`, `test_multi_host.py`, `test_stage_topology.py` |
| 6 | 1, 2, 3 and 5 (uid, names, binds, logging, `build_text`) | `verify_container.sh`, `verify_stub_llm.py`, `test_stage_topology.py` |
| 7 | all | docs only |

**Checkpoint, every task:**
1. Write the task's tests first.
2. Run them, and record that each fails for the reason the task states.
3. Implement.
4. Run the full suite and lint; both must be green.
5. Commit, and hand off.

---

### Task 1: Move every service to uid 65532

**Problem.** Container uid 1000 is the host repository owner (spec, Phase 1a). The reference set
has grown since the spec (SC4).

**Required**
1. Change `useradd --uid 1000` to `65532` in `Dockerfile:26`, `Dockerfile.diode:5`,
   `Dockerfile.stage:3`, `Dockerfile.sense:14`, `Dockerfile.video:14` and `Dockerfile.viewer:3`.
2. Update the comments to match:
   - `Dockerfile:50-57`: it now describes bind targets, whose ownership comes from the bound
     `data/` directory rather than from named-volume seeding;
   - `Dockerfile.diode:9-12`, `Dockerfile.sense:18-20`, `Dockerfile.video:18-21`,
     `docker-compose.yml:202-204` and `scripts/create_sense_volume.sh:3`.

   Keep the mountpoint `mkdir` loop (`Dockerfile:59-66`).
3. Change the tmpfs line to `/work:size=8g,uid=65532,gid=65532` (`docker-compose.yml:131`), and
   the same for every `/workN` (`build_compose.py:350`).
4. `create_sense_volume.sh:14-24`:
   - It refuses a symlinked directory.
   - It checks for owner 65532.
   - When the owner differs:
     - its root branch, and its printed remediation (`sudo` form), run
       `chown -h 65532:65532 <dir>`. That chown is non-recursive and applies to the directory
       only;
     - when the directory is non-empty, `find <dir> -mindepth 1 -delete` comes first. The frames
       are disposable, and the operator decided to clear them.
   - A printed remediation exits 2, the creator's code. Any other failure exits 1, so
     `prepare_host.sh` can tell the two apart (Task 2).
5. `create_build_volume.sh:8,29` move to 65532 so the test in item 7 passes. Task 2 removes the
   script.
6. Update the pins:
   - `test_stage_topology.py:90`;
   - `test_multi_host.py:310-311,338,1192-1197`;
   - `test_host_scripts.py:16-60`. The accept case uses a PATH stub for `stat` that reports 65532,
     because no test may chown. Add cases for the symlink refusal and the exit-2 remediation.
   - the comment at `test_startup.py:138`;
   - the scratch compose at `test_build_garden.py:30`.
7. Add a test that fails on `--uid 1000`, `uid=1000`, `1000:1000` or `-ne 1000` in `Dockerfile*`,
   `docker-compose.yml`, `scripts/*.sh` or `scripts/build_compose.py`.

This is agent-visible: `id -u` changes, while `whoami` still prints `appuser`.

**Files:** the six Dockerfiles, `docker-compose.yml`, `scripts/build_compose.py`,
`scripts/create_sense_volume.sh`, `scripts/create_build_volume.sh`, and the tests named above.

---

### Task 2: Volume manifest, image creator, and `prepare_host.sh`

**Problem**
- Only `/build` is bounded, by a script whose behaviour SC9 rules out.
- Shell scripts do not read `.env`, while compose interpolates it, so the two can disagree about
  where a volume lives.
- `prepare_host.sh` (`set -eu`) aborts at the first helper that exits non-zero, and cannot tell
  a volume that needs the operator's block from a step that failed.

**Required**
1. `scripts/volume_images.py`, the manifest:
   - One table, `KINDS`, with one entry per kind. Each entry holds the name, default size, size
     variable, scope (shared or per host), agent-writable flag, `in_base` flag, and mounts as
     `(role, target, read_only)`. Values are as in the Bounded volumes table, for its ten image
     kinds; `sense` is a host directory and not an entry. `in_base` is true for all ten.
   - It applies the literal-value and precedence rules in Global Constraints.
   - It resolves values inside functions, never at import. `build_text` imports it, so a read at
     module level would escape Task 6's hostile-environment test.
   - Relative directories resolve against the repository root, as compose resolves them against
     the project directory. A resolved path containing whitespace is refused, because neither
     fstab nor the shell loop can carry it.
   - `plan(count, source=None)` returns, for each image:
     - its name (`transcripts`, `transcripts_2`, and so on) and size;
     - its image path, `<AURORA_VOLUME_IMG_DIR>/<name>.img` (default `volumes`). `build`
       honours `AURORA_BUILD_IMG` first, the variable the garden already reads;
     - its mount point, `<AURORA_VOLUMES_DIR>/<name>` (default `volumes`), and `<mnt>/data`.
   - `names(count)` returns the names only and reads no file.
   - `mounts_for(role, n, count)` returns one role's bind entries at host n (Task 3). The sources
     are the interpolation placeholder `${AURORA_VOLUMES_DIR:-./volumes}/<name>/data`, never a
     resolved value, so the generated file still carries no value.
   - It prints a warning when `AURORA_BUILD_DIR` is set: that variable is no longer read, and
     `/build` binds `<AURORA_VOLUMES_DIR>/build/data`.
   - Subcommands:
     - `list`: `NAME SIZE IMG MNT` per image.
     - `names --hosts N`.
     - `root`: the resolved `AURORA_VOLUMES_DIR`.
     - `fstab`: `IMG MNT ext4 loop,nofail,nosuid,nodev 0 2`, with absolute paths.
     - `plan`: each image, whether it exists, the bytes still to allocate (new images plus the
       unallocated part of any sparse existing image), and the free space on the image
       directory's filesystem. It exits 1 when allocating them would leave less than 10% free.
     - `check`: read-only and needs no root. Everything is inspected with `lstat`, never
       following a link. For each image it reports:
       - whether the image, the mount point and `data/` are real files and directories rather
         than symlinks;
       - whether the image is mounted;
       - whether it is ext4 on a `/dev/loop*` source (`/proc/self/mountinfo`);
       - whether that loop device's backing file (`/sys/block/loopN/loop/backing_file`) is this
         image;
       - whether it is on a device other than the repository root's;
       - whether the image is fully allocated (allocated blocks cover its length);
       - whether the image root is root:root and writable by neither group nor other;
       - whether `data/` exists, owned 65532:65532, with mode 0755;
       - used and inode percentages from `statvfs`. At or above `AURORA_VOLUME_WARN_PERCENT`
         (default 80) it prints `WARN`; at 95 or above, `CRITICAL`.

       It exits 1 when any item other than the fill percentages fails, so **sparse backing fails
       readiness** (O2 is preallocation). Fill warnings alone do not fail it. Every probe is
       injectable.
2. `scripts/create_volume_image.sh NAME SIZE IMG MNT` (POSIX sh):
   - `NAME` must match `^[a-z][a-z0-9_]*$` and `SIZE` `^[0-9]+[KMGT]$`.
   - It refuses, touching nothing, when `IMG`, `IMG.tmp`, `MNT` or `MNT/data` is a symlink.
   - **An existing image is never reformatted.**
     - When `blkid -p -s TYPE -o value IMG` is not `ext4`, it says the file was not reformatted,
       asks the operator to remove it by hand, and exits 2.
     - When the size differs, it warns and prints the grow commands (`fallocate -l`,
       `sudo losetup -c`, `sudo resize2fs`). It never shrinks an image.
     - When it is sparse (allocated blocks cover less than its length), it exits 2 and prints
       `fallocate -l <current length in bytes> IMG`, the image's own length and never the
       configured size, so the repair fills the holes in place without extending the file or
       changing contents; the operator runs it with the stack down. Growing an image stays the
       separate size-mismatch path above, and `plan` admits it against free space first. Tests
       cover a sparse image whose configured size is smaller and one whose configured size is
       larger: both repair commands name the current length.
   - **New image.**
     - A stale `IMG.tmp` is the creator's own unfinished file: never mounted, never in fstab,
       never given the final name. The creator removes it before allocating, but only when
       `losetup -j IMG.tmp` exits 0 **and** prints nothing. A listed device or a failed probe
       refuses (fail closed): the creator prints the remediation, leaves the file, and exits 2.
     - Then it runs `fallocate -l SIZE IMG.tmp` on a fresh file, then
       `mkfs.ext4 -q -F -m 0 -E root_owner=0:0,nodiscard IMG.tmp`.
     - Before `mv IMG.tmp IMG`, it checks that the length equals `SIZE` in bytes
       (`numfmt --from=iec`) and that the file is fully allocated, and refuses otherwise.

     The final image is therefore exactly the requested length, whatever an earlier run left.
     `root_owner=0:0` must be explicit: without it, mkfs gives the root to the invoking user,
     uid 1000, the collision this plan removes.
   - **Mount point.** Its mode is set only while nothing is mounted on it.
     - When it is absent, the script creates it and sets mode 0555, so nothing unprivileged can
       create entries in the bare directory.
     - When it exists unmounted and empty, the script sets the same mode, or prints
       `sudo chmod 0555 MNT` if the directory is not the caller's.
     - When it exists unmounted and non-empty, it is reported and not mounted over: mounting
       would hide its contents on the host disk.
   - It mounts with `sudo -n mount -o loop,nosuid,nodev IMG MNT`. If that fails, it prints
     `sudo mount -o loop,nosuid,nodev IMG MNT`.
   - When `MNT/data` is absent, it prints
     `mountpoint -q MNT && [ "$(stat -c %u:%g:%a MNT)" = 0:0:755 ] && sudo mkdir -m 0755 MNT/data && sudo chown -h 65532:65532 MNT/data` after the mount
     line. **It never creates `data/` itself, on any branch.**
   - **Image root, when mounted.** When `MNT` is a mount point, `stat -c '%u %g %a' MNT` must
     give `0 0` with no group or other write. Otherwise the creator prints "image root is U:G MODE;
     remove the image by hand" and exits 2, the non-ext4 pattern, and prints no `data/` line. An
     image adopted unmounted is covered by the printed line's own `stat` guard, which runs after the
     mount. (Plan review of Task 2: a legacy image whose root the agent owned could hold
     `data -> /`.)
   - Exit codes: 0 when ready, 2 when it printed a remediation, 1 on invalid arguments or any
     other failure.
   - It prints no whole-mount `chown`. The only ownership actions left anywhere are the `data/`
     line and the sense directory's non-recursive chown.
3. Remove `scripts/create_build_volume.sh`. `/build` is the manifest's `build` kind
   (`AURORA_BUILD_SIZE`, default 10G, the existing constant).
4. `scripts/build_garden.py`:
   - It keeps its derivation and its process-environment-only rule: `AURORA_BUILD_IMG`, else
     `volumes/build.img`, when the file exists; otherwise `AURORA_BUILD_SIZE`, else 10G.
   - `_size_bytes` delegates to `parse_size`.
   - Its docstrings stop citing `create_build_volume.sh`.
   - `main` gains `--build-gib N` and `--hosts N`. With them it reads no environment, no env file
     and no backing image (Task 6); it still reads the tracked `requirements-agent.txt` and
     `docker-compose.yml`. Without them it behaves as today.
   - `tests/test_build_garden.py`'s byte pins are untouched, because they inject the figure.
5. `scripts/build_console_seed.py`: `main` gains `--source PATH`, read instead of
   `source_path()`. Without it, it behaves as today.
6. `scripts/prepare_host.sh` handles two classes of failure.
   - **Remediable:** a volume helper's exit 2, from the creator or the sense helper. Its printed
     lines join the block, and the script carries on.
   - **Fatal:**
     - a failed `plan`, after which no image is created;
     - a volume helper's exit 1;
     - a failure of the vendor, garden, seed or override step.

     A fatal step stops the script at once with exit status 1, after printing any block
     collected so far. A run with a fatal failure never exits 0, even when every volume is ready.
   - **Exit status:** 0 when everything is ready and `check` passes; 2 when only the operator's
     block remains; 1 after a fatal failure or a failing `check`. The runbook's "rerun until it
     exits 0" therefore never loops on a fatal error, which exits 1.

   The sequence:
   1. `plan`.
   2. `create_volume_image.sh` for each `list` line. **Every image is created before
      `build_garden.py` runs**, so the garden reads the real `build.img` size, not the fallback.
      `fallocate` and `mkfs` on an operator-owned file need no root.
   3. `create_sense_volume.sh` with `AURORA_SENSE_DIR=<root>/sense`.
   4. The vendor step.
   5. `build_garden.py`, with `AURORA_BUILD_IMG` and `AURORA_BUILD_SIZE` exported from the
      manifest's `build` entry, so the garden and the creator name the same file whichever of
      the process environment or `.env` set it.
   6. The seed and override steps.
   7. The block, then the fstab lines. The script exits 2 while anything remains.
   8. Once nothing remains, the `check` summary. The script exits 0 when `check` passes, and 1
      otherwise.
7. Tests, with PATH stubs that log calls, on temporary trees, without root. Tests needing a real
   allocation use the real `fallocate` on small sizes, and skip if the temporary filesystem lacks
   it.
   - **Creator:**
     - no reformat of an existing ext4 image;
     - a non-ext4 existing image is reported and left alone;
     - an existing sparse ext4 image exits 2 with the `fallocate` remediation;
     - grow commands are printed, and nothing ever shrinks;
     - `fallocate` on `.tmp`, the `mkfs` flags (`root_owner=0:0`, `nodiscard`, `-m 0`), the
       length check, then `mv`;
     - a new mount point gets mode 0555;
     - a non-empty unmounted mount point is refused;
     - no `chmod` reaches a mounted mount point;
     - a failed `sudo -n` prints the mount command;
     - bad names and sizes are rejected.

     The `nodiscard` test at `test_host_scripts.py:27-35` moves here.
   - **`IMG.tmp`:**
     - interrupted creation (a first run whose stubbed `mkfs` fails, then a second run) ends in
       an image of exactly the requested length;
     - an oversized temporary (a sparse `IMG.tmp` four times `SIZE`, made with `truncate`) ends
       in an image of exactly the requested length;
     - an attached temporary (a `losetup -j` stub naming a device) is refused and left
       untouched;
     - a failed probe (a `losetup` stub that exits 1 and prints nothing) is refused and leaves
       the temporary untouched.
   - **Hostile symlinks:** each of `IMG`, `IMG.tmp`, `MNT` and `MNT/data` replaced by a link to a
     sentinel file is refused, and the sentinel's content, size, mode and owner are unchanged.
     `check` reports a symlinked mount point or `data/` as failing without following it.
   - **`data/` ordering:**
     - the creator never invokes `install` or `mkdir` on a `data` path, and `MNT/data` does not
       exist after any run;
     - the printed `data/` line follows that image's mount line;
     - executing the printed line with a `mountpoint` stub that fails invokes nothing. With one
       that succeeds and a `stat` stub reporting `0:0:755`, it invokes exactly
       `sudo mkdir -m 0755 MNT/data` then `sudo chown -h 65532:65532 MNT/data`. With a `stat` stub
       reporting `65532:65532:755`, or a pre-existing `data` symlink (real `mkdir` refusing), no
       `chown` runs;
     - in `prepare_host.sh`'s block, with two images, each `data/` line follows its own mount
       line.
   - **`prepare_host.sh`**, copied into a temporary tree whose `scripts/` holds logging stubs:
     - remediable: volume stubs that exit 2 do not abort it; it prints one block, then the fstab
       lines, and exits 2;
     - fatal: a failed `plan` creates nothing and exits 1. A garden stub, seed stub or override
       stub that exits 1 makes the script exit 1, even when every volume stub exits 0 and `check`
       would pass. So does a volume stub that exits 1;
     - the image helpers run before `build_garden.py`, with `AURORA_BUILD_IMG` and
       `AURORA_BUILD_SIZE` exported.

     This replaces the `create_build_volume.sh` anchor at `test_startup.py:38-43`.
   - **`volume_images`:**
     - 10 names at N=1 and 25 at N=4;
     - precedence, using a temporary env file: the environment wins, even when empty; an empty
       value means the default; the file applies when the environment lacks the variable;
     - a `$`-bearing value is refused from the environment and from the file;
     - relative-path resolution, and refusal of whitespace;
     - the `parse_size` grammar;
     - `plan`'s free-space refusal, including the unallocated part of a sparse image;
     - `check`'s verdicts on injected probes: unmounted, wrong backing file, shared device,
       sparse (a failure), image root not root:root or group-writable, missing or misowned
       `data/`, symlinked mount point or `data/`, the 80 and 95 thresholds, and
       `AURORA_VOLUME_WARN_PERCENT`;
     - `names` reads no file;
     - `mounts_for` emits placeholders, not resolved paths;
     - the `AURORA_BUILD_DIR` warning and the fstab format.
   - **Data-driven:** a synthetic kind monkeypatched into `KINDS` appears in `list`, `names`,
     `fstab`, `plan` and `check` with no other edit.
   - **The new options:**
     - `build_garden.py --build-gib --hosts` reads no environment, no env file and no backing
       image (it still reads the tracked `requirements-agent.txt` and `docker-compose.yml`): a
       hostile `AURORA_BUILD_IMG` and a temporary `.env` with `AURORA_HOSTS=8` change nothing;
     - `build_console_seed.py --source` reads only the named file.
   - The ignore-file pins.

**Files:** `scripts/volume_images.py` (new), `scripts/create_volume_image.sh` (new),
`scripts/create_build_volume.sh` (removed), `scripts/prepare_host.sh`, `scripts/build_garden.py`,
`scripts/build_console_seed.py`, `tests/test_host_scripts.py`, `tests/test_startup.py`,
`tests/test_build_garden.py`, `tests/test_volume_images.py` (new).

---

### Task 3: Compose binds that fail closed, in the base file and the generator

**Required**
1. `docker-compose.yml`: every mount of the nine named volumes, and the `/build` bind at `:104`,
   becomes:

   ```yaml
         - type: bind
           source: ${AURORA_VOLUMES_DIR:-./volumes}/state/data
           target: /state
           bind:
             create_host_path: false
   ```

   - Add `read_only: true` where the short form had `:ro`.
   - Remove the top-level `volumes:` block.
   - Every service keeps the same targets and read-only flags.
   - The sense binds (`:112`, `:205`, `:306`) become `${AURORA_VOLUMES_DIR:-./volumes}/sense` and
     stay short syntax (SC5).
   - `/vendor` and `/corpus` stay at `./volumes/...`, read-only.
   - `AURORA_BUILD_DIR` is no longer referenced.
2. `build_compose.py`:
   - One `_bind(source, target, read_only)` helper emits each long-syntax item. Every per-host
     template takes its mounts from `volume_images.mounts_for(role, n, count)`: `_recorder`,
     `_viewer`, `_stage`, `_stage_console`, and the per-host mounts in `_agent`.
   - `_volumes()` is removed; nothing emits a top-level `volumes:`.
   - For a kind whose `in_base` is false, the generator emits host 1's mounts as patches to the
     base services. While the manifest has none, `build_text(1)` stays `services: {}`.
   - `stage_n`'s sense line (`:241`) uses `${AURORA_VOLUMES_DIR:-./volumes}/sense`.
3. `tests/compose_text.py` parses a list item that is a mapping: `- key:` at six spaces, keys at
   eight, and `bind:` children at ten. `mount_flags` returns `(source, target, read_only)` for both
   forms.
4. Tests:
   - **(a) Topology unchanged.** Before editing, record the (service, target, read_only) set for
     the base file and for the merged files at N=2, 4 and 8. It must still match afterwards.
   - (b) Every bounded mount uses long syntax, sets `create_host_path: false`, and has its source
     at `${AURORA_VOLUMES_DIR:-./volumes}/<name>/data`.
   - (c) The set of bounded sources equals `volume_images.plan`.
   - (d) No top-level named volume remains.
   - (e) The negative checks are rewritten by target:
     - only the agent mounts `/state` and `/pump`;
     - only the agent and video mount `/video`;
     - only the stage services mount `/stage-state`.

     This replaces `test_persistent_state.py:27-28,47,74`,
     `test_multi_host.py:159-162,213,262,278,320` and the source-name helper at `:644`, and
     `test_stage_topology.py:21,23`. The sense-source pins at `test_stage_topology.py:175,182,198`
     move to the new path.
   - (f) In each base service, the bounded mounts in `docker-compose.yml` equal
     `mounts_for(role, 1)`.
   - (g) A synthetic `in_base`-false kind, monkeypatched into the manifest, appears for its roles
     at host 1 and at every further host with no other edit. Without it, `build_text(1)` is
     `services: {}`.
   - (h) Every writable bind source in the base and generated files sits under
     `${AURORA_VOLUMES_DIR:-./volumes}`. Only `/vendor` and `/corpus` sit elsewhere, and both are
     read-only.
5. Rewrite the `/build` comment (`docker-compose.yml:98-103`): the bound is the deployed image's
   size, the default is 10G (`AURORA_BUILD_SIZE`, D2), and `prepare_host.sh` creates the image.

**Files:** `docker-compose.yml`, `scripts/build_compose.py`, `tests/compose_text.py`, and the tests
named above.

---

### Task 4: Entrypoint warns for each bounded mount not on its own filesystem

**Required**
- Generalise the `/build` check at `entrypoint.sh:3-6`. The paths to check are `/state`, `/diode`,
  `/pump`, `/video`, `/build`, `/telemetry`, `/llm/console`, `/llm/sock`, and, for each further
  host, `/telemetry$n`, `/llm/console$n` and `/llm/sock$n`.
- When a path's `stat -c %d` equals `/vendor`'s, print
  `warning: <path> shares a filesystem with the host; its size boundary is absent` to stderr.
- Stat the mount root only. Every line is guarded with `|| true`, and nothing here exits. The
  `/build` wipe (`entrypoint.sh:7-8`) is unchanged.

**Tests:**
- The set of checked paths, including the per-host loop's `$n` forms, equals the manifest's agent
  targets. The `Dockerfile` mountpoint line and loop (`Dockerfile:59-66`) include that set. They
  also make `/vendor`, `/corpus` and `/sense`, so the pin is inclusion, not equality.
- No `ls`, `find`, `cat` or `cp` touches `/state`.
- The guard pattern holds, and the voice checks pass.

**Files:** `entrypoint.sh`, `tests/test_startup.py`.

---

### Task 5: Retention as ruled, fill warnings, and bounded container logs

**Required**
1. **Retention contract.** `proxy.py`'s behaviour is unchanged.
   - Committed records are never deleted: no code path removes a transcript, the plain transcript,
     an events file or a `*.gz` archive.
   - The one removal that exists stays as it is, and is allowed: after a failed rotation,
     `rotate_if_needed` removes its own incomplete `<archive>.tmp` (`proxy.py:188-194`). No
     archive has been committed at that point.

   Tests:
   - After N rotations of the transcript and the events file, all N archives remain, beside the
     live files.
   - A rotation that fails part-way (`OSError(ENOSPC)` while writing the gzip) leaves the live file
     unchanged and every earlier archive in place. It commits no new archive and leaves no `.tmp`.
   - **ENOSPC on every recording path, with forwarding asserted.** For each path, the handler
     returns the upstream status and body to the client, and the exception never escapes:
     - the JSON transcript append;
     - the plain transcript append;
     - each event append: the open event and the close event (`proxy.py:641`, `:651`, `:741`; usage
       travels inside the close event, and there is no separate usage append);
     - the rotation of each file.
     Each test also asserts that its injected failure actually fired (the patched writer was
     called and raised), so a path that is never exercised cannot pass.
2. **Diagnostics at quota, stated from the code.** Each recording path reports on its own to
   stderr:
   - `Error writing event: ...` for every failed event append (`proxy.py:234`). An ordinary request
     appends an open and a close event; the close event carries usage when the response reports it.
   - `Error writing transcript: ...` (`:897`);
   - `Error writing plain transcript: ...` (`:960`);
   - `Error rotating transcript: ...` (`:188`) when a rotation fails.

   A request at quota therefore produces several stderr lines, not one. Forwarding continues and
   the agent's model access is unaffected. That runway is why the warning threshold matters. The
   lines go to the container log, which item 3 bounds.
3. **Bounded container logs (SC10).** Every service in `docker-compose.yml`, `cloudflared`
   included, and every service `build_compose` emits carries:

   ```yaml
       logging:
         driver: json-file
         options:
           max-size: "10m"
           max-file: "5"
   ```

   - The block is defined once, as `build_compose.LOGGING`.
   - The base file writes it literally, because an override cannot reference an anchor in another
     file and the test parser reads literal blocks.
   - The agent patch in the override is exempt: it patches a base service that already has the
     block.
   - `tests/compose_text.py` reads one level deeper, a mapping under a six-space key.

   Test: in the base file, and in the merged files for every N from 2 to 8, every service has a
   `logging` block equal to `LOGGING`.
4. The host-side warning is Task 2's `check`. `prepare_host.sh` prints it, and the operator runs
   it after start (Deployment). Verify does not, because it is isolated.
5. Stage console:
   - `stage/diag.py` gains `volume_usage(roots, warn_percent)`. It uses `os.statvfs` and `st_dev`
     only, opens nothing (so it passes the open guard), and flags any two roots that share a
     device as not separately bounded.
   - `/api/diag/volumes` exists only in `ConsoleHandler`, alongside a row on `/diag`. On the
     stream port it returns 404.
   - The roots are `TRANSCRIPT_DIR`, `TELEMETRY_DIR` and `DIODE_DIR`.
   - `AURORA_VOLUME_WARN_PERCENT` is passed to `stage_console` and, through the fallback pattern,
     to `stage_console_n`.

   Tests: the route exists only in the console role and needs the token; the threshold is applied;
   the shared-device flag fires; a `statvfs` failure reads "unavailable".

**Files:** `tests/test_proxy.py`, `stage/diag.py`, `stage/server.py`, `stage/diag_page.py`,
`docker-compose.yml`, `scripts/build_compose.py`, `tests/compose_text.py`,
`tests/test_multi_host.py` (it pins each generated console's environment),
`tests/test_stage_topology.py`, and the stage diag tests.

---

### Task 6: `verify_container.sh`: worktree only, sanitized, two hosts

**Required**
1. **Where it runs.** Only in a checkout with no `.env`. The script exits 1, before anything
   else, when `.env` exists in the repository root. That excludes the main checkout and any run
   beside the live stack. The controller runs it in the worktree (Final verification).
2. **Sanitized environment.**
   - The script re-executes itself under `env -i`, passing only:
     - `HOME` and `PATH`;
     - its own fixed list, each only when set: `VERIFY_HOSTS`, `VERIFY_STUB_PORT`,
       `VERIFY_STAGE_STREAM_PORT`, `VERIFY_STAGE_CONSOLE_PORT`, `VERIFY_VIEWER_PORT` and
       `VERIFY_PARENT`;
     - a marker.
   - After the re-exec it fails if any other name is present, apart from those the shell sets
     itself (`PWD`, `OLDPWD`, `SHLVL`, `_`). Setting the marker by hand cannot skip the
     sanitizing.
   - No caller's credential, feed list, compose profile or compose setting reaches compose
     interpolation or a helper.
3. **Its own settings.**
   - `VERIFY_ROOT=$(mktemp -d "${VERIFY_PARENT:-$PWD}/.verify-XXXXXX")`, on the repository's own
     filesystem. The entrypoint compares each mount's device with `/vendor`'s, which binds
     `./volumes/vendor`. A root under `/tmp`, which may be a tmpfs, would make the "shares a
     filesystem" assertion depend on how `/tmp` is mounted. Add `.verify-*` to `.gitignore` and
     `.dockerignore`, so the tree is never committed or sent in a build context.
   - `export AURORA_VOLUMES_DIR="$VERIFY_ROOT/volumes"`.
   - `export COMPOSE_PROFILES=`, which keeps cloudflared out.
   - `export COMPOSE_ENV_FILES="$VERIFY_ROOT/verify.env"`, a file the script writes with the
     external inputs explicitly disabled: `SENSE_FEEDS=[]`, and empty `ELEVENLABS_API_KEY`,
     `ENABLE_SPEECH`, `STAGE_SUMMARY_API_KEY`, `STAGE_SUMMARY_BASE_URL`, `STREAM_BASE_URL`,
     `STREAM_API_KEY`, `TUNNEL_TOKEN` and `STAGE_CONSOLE_TOKEN`. The `env -i` re-exec is the
     guarantee; the file states it.
   - `VERIFY_HOSTS` (default 2; a whole number from 1 to 8) is the host count.
     `export COMPOSE_FILE="docker-compose.yml:$VERIFY_ROOT/override.yml"`. The override is
     `build_compose.build_text($VERIFY_HOSTS)` written into the scratch root. Never `build()` or
     `main()`, which write the repository's override.
   - Each further host's ports are exported as `HOSTn_VIEWER_HOST_PORT`,
     `HOSTn_STAGE_STREAM_PORT` and `HOSTn_STAGE_CONSOLE_PORT`: 8193-8195 for host 2, then 3 higher
     per host. No default port is taken.
   - Every image build site passes `--build-arg AURORA_HOSTS="$VERIFY_HOSTS"`.
   - Remove `VERIFY_BUILD_DIR` and `AURORA_BUILD_DIR` (`:33-37`), and `image_host_count`
     (`:95-100`), which read the env file.
4. **`--config-only`.** After items 1-3 and before any helper, vendor, build or container step,
   the script can run `docker compose config` and exit 0. The controller uses it for the
   hostile-variable check.
5. **Helpers with explicit inputs.** No helper reads `.env` or probes `./volumes`:
   - `build_console_seed.py --source .env.example`;
   - `build_garden.py --build-gib N --hosts "$VERIFY_HOSTS"`, where `N` is the manifest's
     default `/build` size, computed without reading a file;
   - `volume_images.py names --hosts "$VERIFY_HOSTS"`.

   The seed and garden are generated before the first `docker build`, because the harness image
   copies both (`Dockerfile:40,48`).
6. **Scratch layout, after the image build:** `<root>/<name>/data` for each name, and
   `<root>/sense` (compose binds the sense directory itself). One
   `docker run --rm --network none --user 0 --entrypoint chown aurora-harness` call sets them to
   65532:65532 with mode 0755. It names exactly those empty directories, and nothing is recursive.
   Remove the `create_sense_volume.sh` step (`:77-78`), which touched the live directory.
7. **Stub.** `verify_stub_llm.py` counts turns per client address instead of with one global
   counter, so each host's agent ends an incarnation every `TURNS_PER_INCARNATION` of its own
   turns. With a shared counter, two agents would end host 1's incarnations about twice as often,
   close to the watchdog's flap threshold (3 clean exits in 120 s) during the recovery checks. The
   stub container passes `--log-opt max-size=10m --log-opt max-file=5`.
8. **Cleanup:**
   - Remove the stub, and run `compose down` for both projects.
   - Remove the scratch tree through a `--user 0` container whose only mount is the scratch root
     (`rm -rf`, which removes links as links). Then `rm -rf "$VERIFY_ROOT"`.
   - Drop the `docker volume rm` list (`:50-58`).
9. **Assertions**, at two hosts by default:
   - **Identity.** `id -u` and `id -g` are both 65532 in every running service. The number of
     running services is the expected one: twelve at two hosts (recorder, agent, diode, sense,
     video, viewer, stage, stage_console, recorder_2, viewer_2, stage_2 and stage_console_2).
     cloudflared is not started.
   - **Ownership.** In the agent, `stat -c %u:%g` is 65532:65532 for `/work`, `/work2` and every
     bounded mount root.
   - **Writes that must succeed:**
     - the agent writes `/work`, `/work2`, `/state`, `/pump`, `/diode`, `/video`, `/build`,
       `/telemetry`, `/telemetry2`, `/llm/console` and `/llm/console2`;
     - `stage` and `stage_2` write `/stage-state`;
     - `sense` writes `/sense`;
     - `recorder` and `recorder_2` write `/transcripts`;
     - a completion over `/llm/sock2/core.sock` is recorded in `recorder_2`'s transcript, as the
       existing check does for host 1.
   - **Reads.** Every file under `/books` is readable by the agent: `find /books ! -readable`
     prints nothing. The worktree's `/books` is empty, so here the check is vacuous; the operator
     repeats it on the real image (Deployment step 14). The existing read-only checks stay.
   - The `docker compose logs agent` output carries "shares a filesystem" for `/state` and
     `/build`.
   - **Fail closed.** On a second project (`${AURORA_VERIFY_PROJECT}_closed`), with
     `AURORA_VOLUMES_DIR="$VERIFY_ROOT/closed"` (an empty root),
     `docker compose up -d --no-deps agent` must fail. Its error must name a path under the closed
     root, and no agent container may be running afterwards. Whether compose refuses at create or
     at start cannot be confirmed without docker, so the assertion accepts either; the
     controller's run records which.
10. Update the comment at `:84-94`: the host count now comes from `VERIFY_HOSTS`, and every build
    site carries it.
11. Tests in `tests/test_verify_script.py`:
    - **Hostile environment.**
      - Setup: copy `scripts/` and `docker-compose.yml` into a temporary tree, and put a logging
        `docker` stub first on `PATH`.
      - Run the copied script with `--config-only` and `VERIFY_PARENT` set to the tree, under
        these hostile inherited variables: a fake `ELEVENLABS_API_KEY`, `ENABLE_SPEECH=1`,
        `SENSE_FEEDS='["hostile"]'`, `STAGE_SUMMARY_API_KEY`, `OPENROUTER_API_KEY`,
        `TUNNEL_TOKEN`, `COMPOSE_PROFILES=stream`, `COMPOSE_FILE` and `AURORA_HOSTS=8`.
      - Assert that the stub's recorded environment carries none of them, apart from verify's own
        dummy `OPENROUTER_API_KEY`.
      - Assert that the stub was called as `docker compose config`.
      - Assert that `COMPOSE_PROFILES` is empty, that `COMPOSE_ENV_FILES` names a file holding the
        disabled inputs, and that `COMPOSE_FILE` names the scratch override.
      - Tests cannot run compose, so this test asserts on the environment compose would receive.
        The resolved config is checked against the same variables by the controller's real
        `--config-only` run (Final verification, Run step 1).
    - The script refuses when the copied tree has a `.env`. A hand-set marker with a dirty
      environment also fails.
    - The seed and garden are invoked with their explicit options before the first `docker build`.
      Every build site carries `--build-arg AURORA_HOSTS="$VERIFY_HOSTS"`, and no `host_count()`
      call remains. These replace `test_verify_script.py:210-251`.
    - The stub gives two client addresses their own incarnation boundaries (a unit test of its
      handler).
    - The scratch root is under `.verify-`, and `.verify-*` is in both ignore files.
    - No `docker volume rm` remains (replacing `:81-85,144-147`).
    - No `create_sense_volume.sh` call remains, which updates `test_stage_topology.py:234-238`.
    - The names come from `volume_images.py names`.
    - The identity loop, the write probes, the `/books` probe and the fail-closed block are
      present.
    - `sh -n` passes.

**Files:** `scripts/verify_container.sh`, `scripts/verify_stub_llm.py`, `.gitignore`,
`.dockerignore`, `tests/test_verify_script.py`, `tests/test_stage_topology.py`.

---

### Task 7: Documentation (merge last)

**Required**
- **CLAUDE.md, invariant 3:**
  - Add the property: every agent-writable volume is bounded by its own preallocated loop image,
    and a missing image refuses to start the services that mount it. Container logs are bounded
    per service.
  - Replace the pump backstop (`CLAUDE.md:200`) with: stack down, then
    `sudo find <AURORA_VOLUMES_DIR>/pump/data -mindepth 1 -delete`. Note that this wipes every
    host's entries. **This is a containment change.**
  - In the multi-host paragraph, name the per-host images.
- **CLAUDE.md, invariant 5:**
  - The backing is a loop image whose `data/` the operator creates.
  - The 2026-10-04 start was fresh, so `/state` began empty.
  - Nothing reads `/state`.
- **CLAUDE.md, Development:**
  - Images are operator data that no script deletes or reformats.
  - Add the grow procedure and `volume_images.py check`.
  - `verify_container.sh` runs only in a checkout with no `.env`, under its own sanitized
    environment; it never runs beside the live stack. This replaces "against a running stack".
- **README** (`:93`, `:177`, `:206-211`): `docker compose down -v` no longer removes data. Describe
  the `sudo` block, the `data/` rule and `check`.
- **`.env.example`**, Host section (`:266-274`):
  - replace the `AURORA_BUILD_DIR` text;
  - add each `AURORA_<KIND>_SIZE` with its default and the 4-host total;
  - add `AURORA_VOLUMES_DIR` (also holds `sense`), `AURORA_VOLUME_IMG_DIR`, `AURORA_BUILD_IMG` and
    `AURORA_VOLUME_WARN_PERCENT`, noting that each must be a literal value;
  - add the grow procedure.
- **The spec:** add a status line: "planned 2026-10-03, amended 2026-10-04: Phase 1c superseded by
  the retention ruling; the migration superseded by the fresh start; `/build` in the layout".

**Files:** `CLAUDE.md`, `README.md`, `.env.example`, the spec.

---

## Final verification (controller; not an implementer task)

The controller runs this once every task is on the branch, the suite is green and lint is clean.
It runs only in the worktree, and never against the real stack, the real `./volumes` images,
`/etc/fstab` or `sudo`.

**What `verify_container.sh` needs**
- **Keys:** none. It refuses to run where a `.env` exists, and re-executes itself under `env -i`.
  It exports a dummy `OPENROUTER_API_KEY` and aims every upstream at its stub, and every helper gets
  explicit inputs. No inherited variable, `.env` or real image reaches the run.
- **sudo or a loop mount:** neither. The scratch root is plain directories, chowned by a
  `--user 0` container, and the entrypoint's warnings are the expected result.
- **Network:** only for the image builds (base images, apt, PyPI, `denoland/deno:bin`). At runtime
  the stub stands in for every model, the feed list is empty, and the diode checks are refusals
  and `help`. A missing `volumes/vendor` would make it run `build_vendor.sh`, which fetches, so
  the preconditions supply it.
- **Docker:** the controller's own docker access, with no root.
- **Two hosts:** the default. The per-client stub counter keeps the second host from pushing host
  1 toward the flap threshold. The agent's `mem_limit` (20g at two hosts) is a ceiling, not a
  reservation.

**Preconditions (controller, in the worktree)**
1. `test ! -e .env`: an existence check only, which verify repeats.
2. `cp -a /home/john/aurora/vendor/wheels vendor/`. The build context does not follow symlinks,
   and without the wheels the image installs filigree and loomweave from PyPI.
3. `mkdir -p volumes && ln -s /home/john/aurora/volumes/vendor volumes/vendor && ln -s
   /home/john/aurora/volumes/corpus volumes/corpus`. Both are mounted read-only. Nothing else
   under the real `./volumes` is reached, because the bounded volumes and sense live under verify's
   scratch root.

**Run**
1. **Hostile-variable check.** Run:

   ```
   ELEVENLABS_API_KEY=hostile-probe ENABLE_SPEECH=1 SENSE_FEEDS='["hostile-probe"]' \
   STAGE_SUMMARY_API_KEY=hostile-probe TUNNEL_TOKEN=hostile-probe COMPOSE_PROFILES=stream \
   sh scripts/verify_container.sh --config-only
   ```

   - The printed config must not contain `hostile-probe`.
   - Every service in it must carry the bounded `logging` block.
   - Every bounded source must sit under `.verify-`.

   This starts no container and makes no network request. It replaces the earlier
   `COMPOSE_ENV_FILES` probe: verify now refuses to run where a `.env` exists, so nothing depends
   on compose skipping one.
2. `sh scripts/verify_container.sh`, which must end with `ALL CONTAINER CHECKS PASSED`. Its own
   `docker build` and `docker compose build` steps, run under the sanitized environment at
   `AURORA_HOSTS=2`, are the image-build check. The controller does not run a separate
   `docker compose build`: unsanitized and without the override, it would build a one-host image
   from inherited settings.
3. Afterwards:
   - `docker ps -a` shows no `aurora_verify_*` container;
   - `docker volume ls` shows no new volume;
   - no `.verify-*` directory remains.

   The images stay tagged, and the operator's build replaces them.
4. Record whether the fail-closed refusal came at create or at start.

**Acceptance criterion:** the images build, and the isolated two-host verify run passes, with
every service at uid and gid 65532 and every permission probe passing.

If anything fails, the controller reports it and changes nothing outside the worktree. The steps
that need `sudo` or the real images are the operator's: creating and mounting images, creating
`data/`, fstab, the D1 probe, the live `check`, and the `/books` read on the real image.

---

## Deployment runbook (operator; the controller runs none of it)

This single fresh-start runbook deploys the 2026-10-03 review fixes, the 2026-10-03 operator
decisions and this plan together. Nothing is running and no lineage exists, so no step ends one.
Every step is the operator's.

**Before**
1. Merge the branch to `main` and `git pull` in `/home/john/aurora`.
2. Confirm the fresh start:
   - `docker ps -a --filter label=com.docker.compose.project=aurora -q` prints nothing;
   - `docker volume ls -q | grep '^aurora_'` prints nothing.

   Images left by the controller's verify run are fine, because step 11 rebuilds them.
3. Run the pre-deploy checks carried from the review fixes:
   - For every configured base URL (`LLM_BASE_URL`, `STREAM_BASE_URL`, every
     `HOSTn_*_BASE_URL`), `curl -sI` its `/api/v1/chat/completions` and confirm it does not answer
     with a 3xx.
   - Check each `HOSTn_*_API_KEY` against its `HOSTn_*_BASE_URL` in `.env`, in both directions.
   - If streaming, smoke-test cloudflared under `read_only`, `cap_drop: [ALL]` and tmpfs `/tmp` on
     a scratch project name.
4. Edit `.env`:
   - Leave `AURORA_BUILD_SIZE` unset: `/build` is 10G (operator decision 2026-10-04).
   - Delete any `AURORA_BUILD_DIR` line, which is no longer read (`prepare_host.sh` warns).
   - Optionally set size overrides and `AURORA_VOLUME_WARN_PERCENT`, as literal values; a `$` is
     refused.

**Clear the old `/build`**

5. Run:

   ```
   mountpoint -q volumes/build && sudo umount volumes/build
   rm volumes/build.img
   find volumes/build -mindepth 1 -delete && rmdir volumes/build
   ```

   The contents are disposable, because `/build` is wiped at every start. `find -delete` never
   follows a link. The files were written as uid 1000, which is you; prefix `sudo` only if
   something refuses.

**Create**

6. Optionally preview: `python3 scripts/volume_images.py plan` (978 GiB was free on 2026-10-03).
7. Run `sh scripts/prepare_host.sh`. It:
   - runs `plan`, then creates every image (no root needed);
   - regenerates the override (`AURORA_HOSTS`), the seed and the garden, whose `/build` figure
     now comes from the new image;
   - prints **one** block, followed by the fstab lines.

   It exits 2 while the block is outstanding. It exits 1 when the vendor, garden, seed or override
   step fails; fix that failure before going on.

   For each image the block holds:

   ```
   sudo mount -o loop,nosuid,nodev <abs>/volumes/<name>.img <abs>/volumes/<name>
   mountpoint -q <abs>/volumes/<name> && [ "$(stat -c %u:%g:%a <abs>/volumes/<name>)" = 0:0:755 ] && sudo mkdir -m 0755 <abs>/volumes/<name>/data && sudo chown -h 65532:65532 <abs>/volumes/<name>/data
   ```

   It also holds `sudo find <abs>/volumes/sense -mindepth 1 -delete`, which clears the old frames
   (operator decision 2026-10-04) without following a link. Then comes
   `sudo chown -h 65532:65532 <abs>/volumes/sense`, which changes the directory only.

   `volumes/vendor` and `volumes/corpus` need no change: they are mounted read-only, and the spec
   verified that uid 65532 reads them.
8. Run the block.
9. Add the printed fstab lines to `/etc/fstab`. Each line is
   `IMG MNT ext4 loop,nofail,nosuid,nodev 0 2`. `nofail` lets the host boot without an image,
   and the missing `data/` then refuses the services instead.
10. Rerun `sh scripts/prepare_host.sh` until it exits 0. Its `check` summary must show every image
    mounted, ext4 on its own loop device, fully allocated, with a root:root image root and `data/`
    65532:65532 0755. A sparse image fails `check`. Allocate it with the printed
    `fallocate -l <current length> IMG` while the stack is down.

**Build, probe, start**

11. Run `docker compose build`.
12. **D1 probe, before anything starts:**

    ```
    df -B1 /
    docker run --rm --network none --user 65532:65532 --entrypoint sh \
      --mount type=bind,src="$PWD/volumes/pump/data",dst=/p aurora-harness \
      -c 'dd if=/dev/zero of=/p/.probe bs=1M count=2048; rm -f /p/.probe'
    df -B1 /
    ```

    - It should stop with "No space left on device" near 1 GiB.
    - The two `df` readings should agree to within a few MiB.
    - `--mount` refuses a missing source rather than creating one.
13. Run `docker compose up -d --remove-orphans`.

**After start**

14. Run these checks:
    - `python3 scripts/volume_images.py check` exits 0.
    - Every service except cloudflared runs as 65532:65532:

      ```
      for s in $(docker compose ps --services --status running | grep -vx cloudflared); do
        echo "$s $(docker compose exec -T "$s" id -u) $(docker compose exec -T "$s" id -g)"
      done
      ```

      This prints `65532 65532` for each, every `_n` included.
    - When the stream profile runs, check cloudflared separately. It is distroless, with no `id`:
      `docker inspect --format '{{.Config.User}}' "$(docker compose ps -q cloudflared)"` must print
      `65532` or `nonroot` (the distroless name for 65532). Anything else is a finding.
    - `docker compose exec -T agent find /books ! -readable` prints nothing.
    - Every container's log is bounded:
      `for c in $(docker compose ps -q); do docker inspect --format '{{.Name}} {{.HostConfig.LogConfig.Type}} {{.HostConfig.LogConfig.Config}}' "$c"; done`
      shows `json-file` with `max-size:10m` and `max-file:5` for each.
    - `docker compose logs agent 2>&1 | grep 'shares a filesystem'` prints nothing.
    - `docker compose exec -T agent df -h /state /diode /pump /video /build /telemetry /llm/console /llm/sock`
      shows each image's size.
    - The console's `/diag` shows the volumes row.

**Rollback** (the stack down; nothing was migrated, so there is nothing to carry back)
1. `docker compose down`, never with `-v`; no named volumes exist.
2. Before reverting, list the mounts with `python3 scripts/volume_images.py list`. `sudo umount`
   each one, and comment out its fstab line.
3. Remove the new `/build`, whose contents are disposable: `rm volumes/build.img` and
   `rmdir volumes/build`. The reverted `create_build_volume.sh` recreates both in the old layout.
4. `git revert` the merge. Then clear and hand back the sense directory without recursion:
   `sudo find volumes/sense -mindepth 1 -delete && sudo chown -h 1000:1000 volumes/sense`.
5. Run `sh scripts/prepare_host.sh`, then `docker compose build`, then
   `docker compose up -d --remove-orphans`. The reverted stack starts on empty named volumes, as
   this one did.

Every other image stays on disk, unmounted and inert. It holds everything written since the
start, and removing it is a later manual decision.
