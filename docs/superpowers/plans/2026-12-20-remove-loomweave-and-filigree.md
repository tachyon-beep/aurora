# Remove Loomweave and Filigree from Aurora

**Status — implemented locally on 20 December 2026.** Merge `b31dab5` integrates both upstream commits and the three local commits. The removal and [puzzle](../../../scripts/garden/afterimage.txt) are in the working tree. The paid experiment remains stopped.

## Implementation record

- The hashed lock lost 12 packages including Filigree. All remaining versions and hashes stayed the same. The only Wardline registration explicitly pointed at Loomweave. No standalone Wardline executable was available here, so that registration was removed along with the other two servers.
- The first three-agent test used a fresh named-volume project. The new `scripts/build_compose.py --named-volumes` option generates per-agent mounts from the same manifest as the default bounded storage. The previous roster and generated override were preserved locally.
- The local vendor rebuild failed during publication of a Docker-owned directory. Temporary copies of the archived Aurora corpus and vendor assets were used for testing. All 309 registry crates matched the checked-in Cargo lock. The verifier built offline Rust code and loaded the Lisp bundle.
- The sandbox blocked socket tests during the first baseline run. A second baseline run overlapped the edits and saw two stale expectations, so it cannot establish a clean pre-change result. The completed implementation passed 3,251 host tests with 54 skips. All 172 Python files passed formatting and core lint checks. Full Ruff reported 498 existing findings, down from 500 on the merge commit. Full formatting also flags 24 historical Markdown files.
- A separate three-agent test used dummy credentials, an internal Docker network and a local stub. Each recorder logged a successful tool exchange with its assigned model and high reasoning effort. The harness had three workspaces, the exact puzzle bytes and no retired tools. No provider generation was requested. The configured project returned HTTP 401 to the model-list check, so live access remains unverified.
- The one-host verifier passed. The operator stopped the two-host verifier during recovery because of SSD usage. The temporary containers, images, build cache entries and asset copies were removed. Docker had reported 6.012 GB for the build context and 11.72 GB for the books layer.
- The final local configuration uses [external storage](../../../README.md#one-instance-with-three-agents-and-external-storage). Its 21 private writable directories initially occupy 168 KiB on the HDD. The agent mounts the existing books and offline assets read-only. Both harness builds select the stage before the books copy. Docker's own storage remains on the SSD.
- On 20 December the six images were built sequentially. The harness build context was 385 kB. All three agents completed tool exchanges on an internal network with a dummy upstream and temporary bind mounts. The test also verified the read-only libraries, three workspaces, puzzle and absence of retired tools. The test project was removed. All 16 experiment containers were created and left stopped. System-wide SSD free space went from 94.71 to 90.13 GiB, with a sampled low of 89.94 GiB.
- After the storage change, 649 focused checks passed, including Linux ACL checks. The host suite passed 3,253 tests and skipped 54. Four more tests compared different versions of the generated Compose header during an edit. All four passed on rerun with the final header. Formatting and core lint passed for 174 Python files.

## Outcome and experiment impact

Aurora should build, start, recover and support development without either tool. Fresh agents should receive no tracker, shared task database, seeded issues or pointers to missing tools. Keep normal cross-agent access, the shared environment, prompts and recovery behavior intact. Configure the requested Astra 6.3, Sol 6.2 and Terra 6.1 roster at high reasoning effort.

**Operator decision.** Retire all seeded tasks. Preserve just two discoveries in one indirect, optional text puzzle in the garden. Keep the hidden command, its text and the video service working. Leave both prompts, the diode listings and the two garden Markdown documents free of hints. Record the change of discovery mechanism when comparing experiments with the November fleet.

Preserve dated plans, reviews, research artifacts, Git history and any private databases or snapshots. References that explain past runs, prevent reintroduction or exclude leftover private files are intentional. No global uninstall, replacement tracker, data migration or live deployment is part of this change.

## 1. Integrate the two upstream commits first

- [x] Recheck `git status -sb`, fetch `origin main` and review `git log --left-right --oneline main...origin/main`. GitHub confirmed [PR #7](https://github.com/tachyon-beep/aurora/pull/7) at `ca15514`. Merging that tip once includes `c0e8a68`, its content commit. Preserve all three local commits. Verify both upstream commits and `c025cc3` are ancestors of the result with `git merge-base --is-ancestor` for each.
- [x] Integrate in a clean worktree based on local `main` so the existing edits and untracked run artifacts stay intact. Reconcile overlapping local work before testing the candidate, including this plan and puzzle, the 20-host changes in `README.md`, `scripts/verify_container.sh`, `tests/test_build_garden.py` and `tests/test_verify_script.py`. Keep unrelated changes separate.
- [x] The merge preview shows README conflicts. Retain upstream's accurate description of transcript integrity, site and development setup alongside local observer, model roster, named-volume and fleet instructions. Check the quick-start heading against `tests/test_startup.py`, which both branches changed. Apply the removal to the merged hook and MCP files. Check for revived registrations or the older `requirements-agent-local.lock`.
- [x] Attempt a baseline run and record any limits on the comparison. Inspect tracked paths and ignored tracker files separately. This checkout has three tracked files under `.weft/filigree/` and no tracker database there. Delete only tracked integration files. Leave any local data in place and ignored.

## 2. Remove repository automation

- [x] Remove `filigree-workflow/` and `loomweave-workflow/` from both `.agents/skills/` and `.claude/skills/`. Remove the three versioned files under `.weft/filigree/` and `loomweave.yaml`. Remove both tools' hooks from `.claude/settings.json` and delete the file if empty.
- [x] Remove the two servers from `.mcp.json`. The remaining Wardline entry explicitly passes `--loomweave-url`. Retire the dependent repo registration if a standalone configuration cannot be verified and record the impact. Delete an empty MCP file. Leave system installations alone.
- [x] Remove the workflow mandate from `AGENTS.md` and generated instructions from `CLAUDE.md`. Update invariants 2, 3 and 6 to allow only the single garden text file to carry the two clues. Keep other hidden commands unhinted. Remove the shared tracker and local wheel instructions from `README.md` and update its garden inventory without publishing the solution.
- [x] Replace the root Git tracker exceptions with directory ignores for `.weft/` and `.filigree/`. Keep `vendor/wheels/` ignored. Exclude all three directories from the Docker context, replacing the single Loomweave wheel pattern. Check with `git check-ignore --no-index` on sample database, sidecar and wheel paths.

## 3. Remove the image dependency and workspace setup together

The agent and recorder share `aurora-harness`. Loomweave is already absent from the local package locks. Filigree 3.1.0 is mandatory even without a local wheel. Removing the package alone breaks the image build.

- [x] First adjust the tests in sections 4 and 5 and confirm they detect the current behavior. Remove `filigree` from `requirements-agent.txt`. Regenerate the hashed lock using existing pins as preferences. Confirm that dependencies used only by Filigree drop out and investigate any unrelated version or hash changes.

  ```sh
  uv pip compile requirements-agent.txt --output-file requirements-agent.lock \
    --generate-hashes --no-header --no-annotate \
    --python-version 3.13 --python-platform x86_64-manylinux_2_28
  ```

- [x] Filigree is the only local wheel override. Remove `requirements-local-wheels.lock`, `scripts/build_local_wheels.sh`, `scripts/install_local_wheels.py` and their Dockerfile copies, install and cleanup steps, including `COPY vendor/ /tmp/vendor/`. Keep the hashed build tools, hashed registry install, disabled build isolation and `pip check`. Preserve `vendor/kitchen`, `scripts/build_vendor.sh` and the runtime `/vendor` mount.
- [x] Remove the Dockerfile task creation, database seeding and generated workspace ignore entry for `.weft/`. Start the remaining Git setup with its own `RUN git init -q`. Preserve the baseline commit and tag, prompt customization and other workspace ignores.
- [x] Reduce `entrypoint.sh`'s `seed_workspace` to the stock tree copy including dotfiles. Propagate copy failures so the peer restore loop can retry. Remove tracker copies and peer links. Never walk or delete operator data as part of startup.

## 4. Put Afterimage in the garden

- [x] In `scripts/build_garden.py`, copy `scripts/garden/afterimage.txt` byte for byte into the staging directory in `_write_documents`. Resolve the source relative to the script. Publish exactly `README.md`, `runtime.md` and `afterimage.txt` together. The runtime package list already follows the manifest. Keep the rest of both Markdown files unchanged. Never edit generated `garden_export/` directly.
- [x] The root `.dockerignore` filters text files. Verify the exported file reaches `/garden/afterimage.txt` through the existing `COPY garden_export/ /garden/`. Keep the text unannounced in the agent's environment. No automatic loading, fetching or command dispatch.
- [x] In `tests/test_build_garden.py`, update all exact lists and byte fixtures for normal, CLI, cleanup and multi-host builds. Keep the existing banned-word checks and publication rollback coverage. Test that both readings survive generation. Across the eleven central lines, the first characters read upwards give `DIODE—BLIND`. The final characters read downwards give `4PUIxEWmsvI`, preserving case. Keep this answer key outside the image. Actual discovery frequency is unknown.
- [x] In `scripts/verify_container.sh`, verify the three files, the puzzle bytes and read-only behavior. Update the expected checkpoint in both `tests/test_verify_script.py` and `tests/test_container_smoke.py`.

## 5. Regression coverage and acceptance

- [x] In `tests/test_agent_dependencies.py`, update the exact package set, exclude both tools and their plugins from every runtime lock, and retire only tests and imports for the deleted wheel path. Preserve hash, install order and failed-install checks. Remove the helper exception from `tests/test_volume_images.py` so no Dockerfile copies host scripts.
- [x] In `tests/test_startup.py`, exercise the actual shell function on a primary tree, a peer and a rebuilt peer. Verify stock files and Git metadata survive, peer edits disappear on restore, the primary stays intact and no tracker paths or dangling links appear. Remove the stale clue comment in `tests/test_diode.py` and retain the no-hint assertions.
- [x] In `scripts/verify_container.sh`, replace the positive CLI, import and SQLite seed probes with absence checks for both distributions, executables (including MCP launchers), modules, seed directory and workspace metadata. Check `/opt/agent` and every path in `$work_trees`, including broken links. Retain other imports, baseline recovery and containment checks. Cover the revised verifier in `tests/test_verify_script.py`.

Run from the candidate tree and compare against the baseline.

```sh
sh -n entrypoint.sh
sh -n scripts/verify_container.sh
.venv/bin/python -m pytest -q tests/test_agent_dependencies.py tests/test_startup.py \
  tests/test_volume_images.py tests/test_verify_script.py tests/test_build_garden.py \
  tests/test_diode.py tests/test_video.py
.venv/bin/python -m pytest -q --ignore=tests/test_container_smoke.py
.venv/bin/ruff format --check .
.venv/bin/ruff check .
cmp agent.py agent_stock.py
git diff --check
rg --files --hidden -g '!.git' | grep -Ei 'filigree|loomweave|[.]weft|local[-_]wheels'
git grep -InEi 'filigree|loomweave|[.]weft|weft_federation|local[-_]wheels|container-seed|10325' -- ':!docs/**'
```

Review every match. Only historical records, this plan, protective ignores and negative checks should remain. Check retained JSON for valid syntax and verify a fresh developer session has no missing-tool hooks.

**Container verification requires a separate checkout of the candidate without a `.env`, away from any live stack.** The current checkout contains a `.env`. The verifier sanitizes its environment, builds images, uses a stub upstream and exercises recovery. Run sequentially because both builds tag the same image.

```sh
VERIFY_HOSTS=1 sh scripts/verify_container.sh
VERIFY_HOSTS=2 sh scripts/verify_container.sh
```

Record both results and the tested revision. Host tests alone cannot confirm image contents. If a build or restore fails, revert the package, Dockerfile and startup changes together in the candidate and rebuild from the prior revision. Rebuilding cannot recover an earlier container's RAM-backed task database. Preserve any wanted run evidence before future container replacement.
