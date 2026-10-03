# Volume quotas and uid 65532: implementation plan (2026-10-03)

**Status:** draft, awaiting operator decisions O1-O7; nothing in it is to be executed until they are made.

Source: `docs/superpowers/specs/2026-08-17-volume-quotas-and-uid-design.md` (approved), audit D1/D2/D3
(`docs/security-audit-2026-08-17.md`, addendum), review R8 (`aurora-3b91aa1bbd`).

Operator rulings, 2026-10-03:
- "Plan it now, build after a deploy window." Nothing destructive happens until the operator
  schedules the migration.
- Transcripts: "Keep everything; bound by quota only." No automatic deletion of the external
  record. The operator prunes by hand.
- Multi-host is live at `AURORA_HOSTS=4`. Every per-host volume needs a bounded backing, and the
  generator emits it.

## Spec conflicts

The spec predates multi-host, `/video`, the stage console split and the retention ruling.

- **SC1 Retention.** Spec Phase 1c prunes archives to `TRANSCRIPT_ARCHIVE_KEEP=20`. The ruling
  keeps everything. *Resolution:* drop Phase 1c and write no deletion code. This also covers
  `events-*.jsonl.gz`, which the same `rotate_if_needed` writes every 16 MiB (`proxy.py:224`).
  Size transcripts for growth and warn as they fill (Task 6).
- **SC2 Scope.** The spec names six volumes for one host. Compose declares nine (adding
  `llm_sock`, `video` and `stage_state`), and `build_compose._volumes` adds five per further host.
  That is 24 at N=4. *Resolution:* every named volume becomes a bounded image, and none remains.
- **SC3 Sizes.** The spec sized `/state`, `/diode` and `/pump` for one writer, and transcripts for
  a 20-archive cap. *Resolution:* use the table below. `/state` becomes 4G (four writers) and
  transcripts 32G per host. Every size can be overridden, and the dry-run refuses a volume whose
  current usage exceeds half its target. The total is about 190 GiB preallocated at N=4, against
  the spec's 27 GiB, so it needs an operator decision.
- **SC4 The uid reference set is incomplete.** It misses `Dockerfile.video`, every generated
  `/workN` tmpfs (`build_compose.py:281`, which fails just as the spec warns for `/work`), several
  test pins, and `verify_container.sh`'s 0700 `mktemp` directory. The compose `/work` line has
  moved to `:131`. *Resolution:* Task 1.
- **SC5 Bind mounts are not project-scoped.** `verify_container.sh` isolates itself with the
  compose project `aurora_verify_$$` and relies on project-scoped named volumes. With
  `./volumes/...` binds, a verify run would mount the live `/state`, `/pump` and transcripts into a
  second agent. *Resolution:* every bounded bind source sits under
  `${AURORA_VOLUMES_DIR:-./volumes}`, and verify points it at a throwaway root (Task 7). The
  spec's "verify asserts each bounded mount is its own device" becomes a host-side check of the
  live mounts, which verify calls.
- **SC6 Fail-open after reboot.** The spec accepts warn-and-proceed, as for `/build`. But today
  `volumes/build` is **not a mountpoint** and `/etc/fstab` has no aurora entry: the hazard is
  already live. For `/state`, an unmounted bind shows the agent an empty `/state`, which falsifies
  `runtime.md`'s "not cleared" and forks state onto the host disk, hidden once the image is
  mounted. Binding an ext4 root would also put `lost+found` in every agent-visible volume.
  *Resolution:* each image holds a `data/` directory that only the migration creates. Compose binds
  `<mnt>/data` in long syntax with `bind.create_host_path: false`, so a missing mount refuses to
  start the service. The fstab lines carry `nofail`, and the entrypoint warning stays as a second
  layer.
- **SC7 Migration.** The spec gives `cp -a /var/lib/docker/volumes/...` plus `chown -R`, with no
  verification and "revert compose" as the rollback. Here that directory is unreadable to the
  operator; `docker run -v aurora_x:` silently creates a missing source; a root chown over
  agent-written trees must never follow a symlink; and `/state` diverges as soon as the new
  lineage runs. *Resolution:* Task 5.
- **SC8 Pump backstop.** The spec renames the backstop "clear the host directory". With several
  hosts that wipes every host's entries, and under uid 65532 it needs root. *Resolution:*
  CLAUDE.md names the exact command (Task 8).

## Bounded volumes

"Writable by the agent" means a mount the agent container can write. All hosts share that one
container, so every host can write every host's `telemetry_n` and `llm_console_n`.

| image (N=4 count) | default | variable | writable by the agent | why this size |
|---|---|---|---|---|
| `state` (1) | 4G | `AURORA_STATE_SIZE` | yes | Was 696K at the spec. Four hosts now keep durable state here. |
| `diode` (1) | 4G | `AURORA_DIODE_SIZE` | yes | Spec figure: utterances and fetched media. |
| `pump` (1) | 1G | `AURORA_PUMP_SIZE` | yes | Spec figure: entries and capped logs. |
| `video` (1) | 4G | `AURORA_VIDEO_SIZE` | yes | Its root is the agent's own and unpruned (ruling 5). |
| `telemetry`, `_2.._4` | 12G | `AURORA_TELEMETRY_SIZE` | yes in practice (pruned every 5 s) | Spec: a full volume only makes telemetry stale. |
| `transcripts`, `_2.._4` | 32G | `AURORA_TRANSCRIPTS_SIZE` | no; the recorder writes it, but the agent's requests drive it | Kept forever; roughly 1-7 months at 0.15-0.9 GiB per day. The dry-run measures the real rate. |
| `llm_console`, `_2.._4` | 64M | `AURORA_LLM_CONSOLE_SIZE` | yes | Spec figure: one capped JSON file. |
| `llm_sock`, `_2.._4` | 64M | `AURORA_LLM_SOCK_SIZE` | no (`:ro`) | Sockets plus three recorder documents. Not migrated: the recorder repopulates it. |
| `stage_state`, `_2.._4` | 256M | `AURORA_STAGE_STATE_SIZE` | no; stage only | Documents of at most 1 MiB, a few per life. |
| `build` | existing 5G | `AURORA_BUILD_SIZE` | yes | Unchanged. |
| `sense` (host directory) | none | none | no | Bounded by its writer's ring. Only chowned. |

Totals: 57 GiB at N=1; 13 + 4 x 44.4 ≈ 190 GiB at N=4; plus `/build`.

## Global Constraints

These bind every task.

**Rules and files**
- Read `CLAUDE.md`. Invariant 5 binds hardest. No service, entrypoint, watchdog or pump lists,
  reads, copies or clears `/state`, and nor does anything they invoke. The entrypoint check
  `stat`s mount roots only. `migrate_volumes.py` and `volume_images.py` are operator tooling: they
  run on the host with the stack down, are never invoked by a component, and never ship in an
  image (`scripts/` is not on the `Dockerfile` allow-list).
- Do **not** edit the prompts, the `.weft` block, `agent.py` docstrings, the generated files,
  `.env`, or the garden templates. No volume capacity is added to `runtime.md`: invariant 6's
  `/state` sentence is the whole licence (decision O7).
- **No automatic deletion.** Nothing deletes a transcript, an archive, agent data, an image or a
  named volume. The one exception is `migrate_volumes.py --reverse --apply`. It clears a named
  volume only after tarring that volume's contents, and only when the operator invokes it for a
  rollback.
- **Volume contents are hostile input on the host.**
  - Never follow a symlink (`cp -a`, `chown -h`, `lstat`/`scandir` without following).
  - Hash regular files only, opened with `O_NOFOLLOW|O_NONBLOCK`.
  - Never execute or interpret content.
- **One deploy unit.** Tasks 1-8 live on one branch, which merges at the start of the window. The
  uid change alone leaves every named volume owned by 1000 and unwritable. The bind change alone
  refuses to start, because `data/` does not exist yet. Never merge or deploy a subset.
- **One uid.** Every service runs as 65532:65532. Volumes shared between services need that shared
  uid: agent and diode on `/diode`; agent and video on `/video`; agent and recorder on
  `/llm/console*` and `/llm/sock*`, where `connect()` needs write permission on the socket.
  cloudflared already runs as 65532 in its own image and mounts nothing.
- Standard library only.
- `scripts/volume_images.py` is the single source of names, sizes and paths. It reads `.env`
  through `build_console_seed.env_value` and never runs `source .env` (that file holds keys).
  `build_compose` and `migrate_volumes` import it. `plan(count, ...)` takes the host count as an
  argument; at module level, `volume_images` never imports `build_compose`. Mount helpers stay
  POSIX sh in the pattern of `create_build_volume.sh`.
- Sizes are parsed by one function shared with `build_garden._size_bytes`. It is tightened to
  `numfmt`'s IEC grammar: an integer plus K, M, G or T, rejecting `10GB` and `1.5G`.
- Agent-readable text stays bland and factual. `volumes` stays in `.dockerignore` and
  `.gitignore`, pinned by a test.

**Python and tests**
- Tests: `.venv/bin/python -m pytest -q -p no:cacheprovider --ignore=tests/test_container_smoke.py`.
  The baseline is 2238 passed, 1 skipped.
- Lint: `.venv/bin/ruff format . && .venv/bin/ruff check .`
- No `docker`, `sudo`, `mount` or network in implementation or tests.
  - Shell scripts are tested with PATH stubs that log their calls.
  - Python tooling takes an injectable command runner.
  - Checks that need Docker belong in Deployment.
- Negative topology tests assert on mount **targets**: after this change
  `"state:/state" not in text` passes vacuously.

**Commits**
- Commit messages are factual and benign.
- End each one with the Co-Authored-By line your harness provides.

---

## Deployment (operator steps; not executed by this plan)

**This ends the running lineage.** Every image is rebuilt and every container recreated. The agent
then sees uid 65532 and bounded `df` figures. The window's length is set by copying and hashing
the transcripts; the dry-run prints the bytes involved.

**Before the window**
1. Run `python3 scripts/volume_images.py plan` (after Task 2). Confirm that host free space covers
   the total plus 10% (978 GiB is free today).
2. Optional: run `docker compose build` ahead of time. Running containers keep their image ID.

**In the window, in order**
1. Merge the branch and `git pull`.
2. Run `docker compose down`, never with `-v`. Confirm that
   `docker ps --filter label=com.docker.compose.project=aurora -q` prints nothing.
3. `/build`: if `volumes/build` is not a mountpoint and is non-empty, clear it. It holds only
   `/build` contents, which the entrypoint wipes at every start, and mounting over them would hide
   them on the host disk.
4. Run `sh scripts/prepare_host.sh`. It creates the images, regenerates the override, and prints
   **one** block covering every image mount (`/build` included), the ownership fixes for
   `volumes/sense` and the `/build` root, and the fstab lines. Run that block, then rerun
   `prepare_host.sh` until it reports only "data directories missing".
5. Run `python3 scripts/migrate_volumes.py` (dry-run is the default). For each volume it prints
   whether the source exists, its files, bytes and inodes, the target capacity, and a verdict.
   When a volume fails, raise the `AURORA_*_SIZE` it names (a larger size also brings more inodes)
   and recreate that still-empty image. Repeat until every volume passes.
6. Run `python3 scripts/migrate_volumes.py --apply` (Task 5).
7. Run `docker compose build`.
8. **D1 probe, before anything starts:**

   ```
   docker run --rm --network none --user 65532:65532 --entrypoint sh \
     -v "$PWD/volumes/pump/data:/p" aurora-harness \
     -c 'dd if=/dev/zero of=/p/.probe bs=1M count=2048; rm -f /p/.probe'
   ```

   - It should stop with "No space left on device" near 1 GiB.
   - `df -B1 /` should read the same before and after.
   - `migrate_volumes.py --verify pump` should still match.
9. Run `docker compose up -d --remove-orphans`.
10. Check: `volume_images.py check` exits 0; `verify_container.sh` passes;
    `docker compose exec <svc> id -u` prints 65532 for every service, each `_n` included;
    `docker compose logs agent | grep 'shares a filesystem'` is empty; the console's `/diag` shows
    the volumes row.
11. Keep the old named volumes and `aurora-volume-hold` (decision O4). After the retention period,
    remove them by hand: `docker rm aurora-volume-hold`, then `docker volume rm aurora_state ...`.
    Until then, never run `docker volume prune` or `docker system prune --volumes`: the hold
    container is the only thing that marks those volumes as in use.

**Rollback**
- *Before step 9* (no agent has run on the images):
  - `git revert` the merge, then `prepare_host.sh`, `docker compose build`,
    `docker compose up -d --remove-orphans`;
  - `sudo chown -R -h 1000:1000 volumes/sense` and the `/build` root.

  The named volumes were never touched and are still owned by 1000.
- *After step 9:*
  - `docker compose down`.
  - Either run `migrate_volumes.py --reverse --apply`, or accept losing everything written since
    the cutover. The reverse run carries back `state`, `llm_console*`, `pump`, `diode`, `video`
    and `stage_state*`.
  - Then follow the revert sequence above.

  Transcripts and telemetry written after the cutover stay in their images, which are never
  deleted.

**Open before deploying**
- [ ] O1 The window, and the lineage boundary.
- [ ] O2 Sizes (transcripts per host, `/state`) and the ~190 GiB total. Also where the images live
      (`AURORA_VOLUME_IMG_DIR`): preallocated files inflate any backup that covers `/home`.
- [ ] O3 Approve the fail-closed deviation (SC6).
- [ ] O4 How long the old named volumes and the hold container are kept.
- [ ] O5 Whether `/build` later moves to the same `data/`, fail-closed layout. It stays
      warn-and-proceed for now.
- [ ] O6 The 80% warning threshold, and whether `data/` may be mode 0755. Under 0755 the
      repository owner can read agent data on the host, which was root-only under
      `/var/lib/docker`.
- [ ] O7 Whether `runtime.md` should state capacities beyond `/build`. Also D3's `noexec` on state,
      diode and pump, which stays out of scope: `/state/tools/` exists and nobody knows what runs
      from it.

---

### Task 1: Move every service to uid 65532

**Problem.** Container uid 1000 is the host repository owner (spec, Phase 1a). The reference set
has grown since the spec (SC4).

**Required**
1. Change `useradd --uid 1000` to `65532` in `Dockerfile:26`, `Dockerfile.diode:5`,
   `Dockerfile.stage:3`, `Dockerfile.sense:14`, `Dockerfile.video:14` and `Dockerfile.viewer:3`.
2. Update the comments to match: `Dockerfile:46-53`, which now describes bind-source ownership
   rather than named-volume seeding; `Dockerfile.diode:9-13`; `Dockerfile.sense:19-21`;
   `Dockerfile.video:18-22`; `docker-compose.yml:202-204`. Keep the mountpoint `mkdir` loop.
3. Change the tmpfs line to `/work:size=8g,uid=65532,gid=65532` (`docker-compose.yml:131`), and
   the same for every `/workN` (`build_compose.py:281`).
4. `create_sense_volume.sh` checks for owner 65532, and its remediation is
   `sudo chown -R -h 65532:65532 <dir>`.
5. Update the pins: `test_stage_topology.py:90`, `test_multi_host.py:310-311,1147`,
   `test_host_scripts.py:16-60`, and the comment at `test_startup.py:138`.
6. Add a test that fails on `--uid 1000`, `uid=1000`, `1000:1000` or `-ne 1000` in `Dockerfile*`,
   `docker-compose.yml`, `scripts/*.sh` or `scripts/build_compose.py`.

This is agent-visible: `id -u` changes, while `whoami` still prints `appuser`.

**Files:** the six Dockerfiles, `docker-compose.yml`, `scripts/build_compose.py`,
`scripts/create_sense_volume.sh`, and the tests named above.

---

### Task 2: Image creator, volume manifest, and `prepare_host.sh`

**Problem**
- Only `/build` is bounded.
- Shell scripts do not read `.env`.
- `create_build_volume.sh` skips `mkfs` whenever the file exists, so a run where `fallocate`
  succeeded and `mkfs` failed leaves an unformatted image for good.
- `prepare_host.sh` (`set -eu`) aborts at the first helper that exits 1.

**Required**
1. `scripts/volume_images.py` holds one table with each kind's default size, scope (shared or per
   host), agent-writable flag, and migration mode (`migrate` or `fresh`).
   - `plan(count, source)` returns, for each image: its name (`transcripts`, `transcripts_2`, and
     so on), its size, its image path `${AURORA_VOLUME_IMG_DIR:-volumes}/<name>.img`, its mount
     point `${AURORA_VOLUMES_DIR:-volumes}/<name>`, and `<mnt>/data`.
   - Subcommands:
     - `list`: one line per image, for `prepare_host.sh`.
     - `fstab`: `IMG MNT ext4 loop,nofail,nosuid,nodev 0 2`.
     - `plan`: the total allocation against host free space. It exits 1 when the new allocations
       would leave the host filesystem with less than 10% free.
     - `check`: read-only and needs no root. For each image it reports:
       - whether it is mounted, ext4, on `/dev/loop*`, on a device other than the repository
         root's;
       - whether the image is non-sparse;
       - whether `data/` is owned by 65532;
       - used and inode percentages. At or above `AURORA_VOLUME_WARN_PERCENT` (default 80) it
         prints `WARN`; at 95 or above, `CRITICAL`.

       It exits 1 when an image is unmounted or shares a device. Warnings alone do not fail it.
2. `scripts/create_volume_image.sh NAME SIZE [IMG MNT]`:
   - It validates `NAME` against `^[a-z][a-z0-9_]*$` and `SIZE` with `numfmt`.
   - **An existing image is never reformatted.** If the requested size differs, it warns and
     prints the grow commands (`fallocate -l`, `sudo losetup -c`, `sudo resize2fs`). It never
     shrinks an image.
   - Otherwise it runs `fallocate` on `IMG.tmp`, then
     `mkfs.ext4 -q -F -m 0 -E root_owner=65532:65532,nodiscard`, then `mv` into place.
   - It mounts with `sudo -n mount -o loop,nosuid,nodev`. If that fails, it prints the command and
     exits 2.
   - When the mounted root is not owned by 65532, it prints `sudo chown -R -h 65532:65532 <mnt>`.
     That covers the existing `/build`.
   - It never creates `data/`.
3. `create_build_volume.sh` becomes a thin caller. It keeps the `AURORA_BUILD_IMG`,
   `AURORA_BUILD_DIR` and `AURORA_BUILD_SIZE` semantics, so the garden's figure is unchanged.
4. `prepare_host.sh` runs the build, sense and per-image helpers without aborting.
   - It collects every printed remediation into **one** block, followed by the fstab lines, and
     exits non-zero at the end.
   - Once everything is mounted and owned correctly, it prints the `check` summary and names any
     missing `data/`.
5. Tests, using PATH stubs: no reformat of an existing image; the `mkfs` flags; `.tmp` then `mv`;
   remediations collected, never aborting; bad names and sizes rejected; exactly 9 names at N=1 and
   24 at N=4; a size override in a temporary `.env`; the ignore-file pins.

**Files:** `scripts/volume_images.py` (new), `scripts/create_volume_image.sh` (new),
`scripts/create_build_volume.sh`, `scripts/prepare_host.sh`, `scripts/build_garden.py`,
`tests/test_host_scripts.py`, `tests/test_volume_images.py` (new).

---

### Task 3: Compose binds that fail closed, in the base file and the generator

**Required**
1. `docker-compose.yml`: every mount of the nine named volumes becomes:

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
2. `build_compose.py`:
   - one `_bind(name, target, read_only)` helper, which emits every per-host mount;
   - `_volumes()` emits nothing;
   - `build_text(1)` stays `services: {}`.
3. `tests/compose_text.py` parses a list item that is a mapping: `- key:` at six spaces, keys at
   eight, and `bind:` children at ten. `mount_flags` returns `(source, target, read_only)` for both
   forms.
4. Tests:
   - **(a) Topology unchanged.** Before editing, record the (service, target, read_only) table
     for the base file and for the merged files at N=2, 4 and 8. It must still match afterwards.
   - (b) Every bounded mount uses long syntax, sets `create_host_path: false`, and has its source
     at `<AURORA_VOLUMES_DIR>/<name>/data`.
   - (c) The set of bounded sources equals `volume_images.plan`.
   - (d) No top-level named volume remains.
   - (e) The negative checks are rewritten by target: only the agent mounts `/state` and `/pump`;
     only the agent and video mount `/video`; only the `stage_n` services mount `/stage-state`.
     This replaces `test_persistent_state.py:27,47`, `test_multi_host.py:159-162,213,262,278,320`
     and `test_stage_topology.py:21,23`.
5. Rewrite the `/build` comment to give the 10G default and say that the bound is the deployed
   image's size (D2).

**Files:** `docker-compose.yml`, `scripts/build_compose.py`, `tests/compose_text.py`, and the tests
named above.

---

### Task 4: Entrypoint warns for each bounded mount not on its own filesystem

**Required**
- Generalise `entrypoint.sh:3-5`. The paths to check are `/state`, `/diode`, `/pump`, `/video`,
  `/telemetry`, `/llm/console`, `/llm/sock`, and, for each further host, `/telemetry$n`,
  `/llm/console$n` and `/llm/sock$n`.
- When a path's `stat -c %d` equals `/vendor`'s, print
  `warning: <path> shares a filesystem with the host; its size boundary is absent` to stderr.
- Stat the mount root only. Every line is guarded with `|| true`, and nothing here exits. The
  `/build` wipe is unchanged.

**Tests:** every path is covered, including inside the per-host loop; no `ls`, `find`, `cat` or
`cp` touches `/state`; the guard pattern holds; the voice checks pass.

**Files:** `entrypoint.sh`, `tests/test_startup.py`.

---

### Task 5: `scripts/migrate_volumes.py`

**Required**
- It runs as the operator (docker group). All privileged file work happens in short-lived
  `docker run --rm --network none --user 0 --entrypoint python3 aurora-harness` containers:
  - `scripts/` is mounted read-only.
  - The source is mounted with
    `--mount type=volume,src=<project>_<name>,dst=/src,readonly,volume-nocopy`.
  - The target mount point is bound at `/dst`.
  - The project is `COMPOSE_PROJECT_NAME`, else `aurora`.
- **Dry-run is the default.** It changes nothing. For each volume it refuses unless:
  - no container with the project label is running;
  - `docker volume inspect` finds the source. An absent source is refused, except for the
    `fresh` kinds and an explicit `--init-empty NAME`;
  - the target is mounted on its own device;
  - `data/` is absent;
  - used bytes and used inodes are each at most 50% of the target.

  On a refusal it prints the recommended `AURORA_<KIND>_SIZE`.
- **`--apply`**, for each volume:
  1. Write a `--numeric-owner` tarball of each small agent-world volume (`state`, `llm_console*`,
     `pump`, `stage_state*`) to `volumes/migration/<stamp>/`. That directory is root-owned, mode
     0700, and mounted nowhere.
  2. Run `cp -a /src/. /dst/data.partial/`.
  3. Build a manifest of both sides: relpath, type, mode, uid, gid, size, `mtime_ns`, nlink,
     symlink target, and the sha256 of each regular file. Compare file counts, total bytes and the
     manifests. Any difference stops the run and leaves `data.partial` in place.
  4. `chown -h` uid and gid 1000 to 65532. Report entries owned by anyone else; never change them.
  5. Verify again, with the uid map applied and setuid and setgid masked (chown clears them).
  6. **Rename `data.partial` to `data`. This rename is the switch.** Compose cannot start without
     it.
  7. Record the manifests.

  Then it creates `aurora-volume-hold`: never started, entrypoint `true`, mounting every source
  volume read-only. A volume whose `data/` already exists is skipped, so a rerun resumes.
- `--verify NAME...` compares a fresh manifest of `data/` with the recorded one.
- `--reverse` (dry-run unless `--apply`; `--only NAMES` narrows it) performs the rollback:
  1. Tar the named volume.
  2. Clear it.
  3. Copy `data/` back, mapping 65532 to 1000, under the same verification.

**Tests** (in-process, on temporary trees, with the runner stubbed):
- The manifest covers a file, a directory, a symlink to `/etc/passwd` (never followed), a FIFO
  (never opened; hang guard) and a hard link.
- The comparison catches a changed byte, a missing file, a mode change and a retargeted symlink,
  including under the uid map.
- Headroom arithmetic and every refusal.
- Dry-run issues no mutating call, and forward mode never writes into a source or outside
  `volumes/`.

**Files:** `scripts/migrate_volumes.py` (new), `tests/test_migrate_volumes.py` (new).

---

### Task 6: Transcript retention as ruled, and fill warnings

**Required**
1. **No pruning.** `proxy.py`'s behaviour is unchanged. Add tests that pin the ruling:
   - After N rotations of the transcript and events files, all N archives remain.
   - When the transcript append, the rotation or the event append raises `OSError(ENOSPC)`, the
     error never escapes the handler and no file is removed.

   State plainly that at quota the recorder keeps forwarding without recording, with one stderr
   line per request, and that the agent's model access is unaffected. That runway is why the
   warning threshold matters.
2. The host-side warning is Task 2's `check`. `prepare_host.sh` and `verify_container.sh` both
   print it.
3. Stage console:
   - `stage/diag.py` gains `volume_usage(roots, warn_percent)`. It uses `os.statvfs` and `st_dev`
     only, opens nothing (so it passes the open guard), and flags any two roots that share a
     device as not separately bounded.
   - `/api/diag/volumes` exists only in the console handler, alongside a row on `/diag`. On the
     stream port it returns 404.
   - The roots are `TRANSCRIPT_DIR`, `TELEMETRY_DIR` and `DIODE_DIR`.
   - `AURORA_VOLUME_WARN_PERCENT` is passed to `stage_console` and, through the fallback pattern,
     to `stage_console_n`.

   Tests: the route exists only in the console role and needs the token; the threshold is applied;
   the shared-device flag fires; a `statvfs` failure reads "unavailable".

**Files:** `tests/test_proxy.py`, `stage/diag.py`, `stage/server.py`, `stage/diag_page.py`,
`docker-compose.yml`, `scripts/build_compose.py`, `tests/test_multi_host.py` (it pins each
generated console's environment), `tests/test_stage_topology.py`, the stage diag tests.

---

### Task 7: `verify_container.sh`, isolation and new assertions

**Required**
1. Before any compose command, run `volume_images.py check` against the live mounts and print it.
   A failure fails the run unless `VERIFY_SKIP_LIVE_VOLUMES=1`.
2. Isolation:
   - Export `AURORA_VOLUMES_DIR=$(mktemp -d)` before the first compose command.
   - Create `<name>/data` for the single-host set.
   - Chown those directories and `VERIFY_BUILD_DIR` to 65532 through a
     `docker run --rm --network none --user 0 aurora-harness` container; cleanup removes them the
     same way.
   - Drop the `docker volume rm` list, and update `test_verify_script.py:81-85,144-147`.
3. Assertions:
   - `id -u` is 65532 in all eight services.
   - The agent can write `/work`, `/state`, `/pump`, `/diode` and `/video`.
   - The entrypoint logs "shares a filesystem" for the scratch mounts.
   - **Fail closed:** on a second scratch project, with `AURORA_VOLUMES_DIR` pointing at a root
     that has no `state/data`, `docker compose create --no-deps agent` fails and names the bind
     source.

**Files:** `scripts/verify_container.sh`, `tests/test_verify_script.py`.

---

### Task 8: Documentation (merge last)

**Required**
- **CLAUDE.md, invariant 3:**
  - Add the property: every agent-writable volume is bounded by its own preallocated loop image,
    and a missing image refuses to start the services that mount it.
  - Replace the pump backstop (`CLAUDE.md:184`) with: stack down, then
    `sudo find <AURORA_VOLUMES_DIR>/pump/data -mindepth 1 -delete`. Note that this wipes every
    host's entries. **This is a containment change.**
  - In the multi-host paragraph, name the per-host images.
- **CLAUDE.md, invariant 5:** the backing is a loop image; migration is an operator action with
  the stack down; nothing reads `/state`.
- **CLAUDE.md, Development:** images are operator data that no script regenerates or deletes; add
  the grow procedure.
- **README** (`:93`, `:206-211`): `docker compose down -v` no longer removes data. Describe the
  `sudo` block and `check`.
- **`.env.example`:** each `AURORA_<KIND>_SIZE` with its default and the 4-host total;
  `AURORA_VOLUMES_DIR`; `AURORA_VOLUME_IMG_DIR`; `AURORA_VOLUME_WARN_PERCENT`; the grow procedure;
  and a warning against pruning volumes while the old ones are kept.
- **The spec:** add a status line, "planned 2026-10-03; Phase 1c superseded by the retention
  ruling".

**Files:** `CLAUDE.md`, `README.md`, `.env.example`, the spec.
