# Next-build agent tool change

This patch removes Loomweave from future builds of `aurora-harness`, shared by
the agent and recorder services. It does not alter the running stack, existing
volumes, experiments, Nyx host installations, or the separate web preview.

Ripgrep was already installed by `Dockerfile` and advertised by the generated
garden. The build now checks `rg --version` as `appuser`; the container verifier
also checks it explicitly.

## Installation and guidance

- Remove `loomweave` from `requirements-agent.txt`.
- Build only Filigree in `scripts/build_local_wheels.sh`.
- Install only `filigree-*.whl` from the optional local wheel directory, so
  leftover Loomweave and plugin wheels cannot reinstall the removed tool.
- Keep Filigree's dependency, wheel override, and seeded tracker initialization.
- Replace the verifier's required Loomweave command with ripgrep and assertions
  that Loomweave distributions and executable are absent.
- Make `AGENTS.md` and `CLAUDE.md` direct code searches to `rg` by default and
  identify Loomweave as optional host tooling.

The repository's `.mcp.json` (including Wardline's Loomweave URL), Claude session
hook, `loomweave.yaml`, and conditional Loomweave workflow skills remain. They
configure the host and are neither copied nor mounted into the agent image.
Filigree reference sheets retain optional integration/error-code descriptions.
Historical documentation and transcripts remain unchanged. Plainweave is not
part of this change.

The current local Filigree source lists no Loomweave dependency; no package was
installed to check this. No matching open tracked task was found in Filigree,
so no tracker state was changed.

## Verification

Run from `/tmp/aurora-ripgrep-next-build`, using the existing host environment:

```sh
/home/john/aurora/.venv/bin/python -m pytest -q tests/test_agent_dependencies.py tests/test_local_wheels.py tests/test_verify_script.py tests/test_build_garden.py
/home/john/aurora/.venv/bin/python -m pytest -q --ignore=tests/test_container_smoke.py
/home/john/aurora/.venv/bin/ruff check .
/home/john/aurora/.venv/bin/ruff format --check .
sh -n scripts/build_local_wheels.sh scripts/verify_container.sh
git diff --check
```

The focused tests pass: **95 passed**. Ruff, format, shell syntax, and diff checks
pass. The full host suite produced **2,848 passed, 2 skipped, 144 failed, 191
errors** under the restricted sandbox. A failure-only rerun reproduced all 335
non-passing cases: 324 direct socket permission errors, two speech/DNS failures,
eight dependent stream/fixture assertions, and one Chrome debugging-pipe failure.
The failure details are in `/tmp/aurora-ripgrep-evidence/sandbox-failures.log`.

Independent Astra review found no blocking issues and independently ran **61
passing** dependency, wheel, and verifier tests. Its wording correction to the
Dockerfile comment was applied.

No image build or container verifier was run: the user explicitly deferred the
rebuild. The live image's installed tools were not queried. Actual dependency
resolution and container execution remain pending the next intended build.

## Integration

The isolated branch is `build/remove-loomweave-next-build`, based on `4364a84`,
in `/tmp/aurora-ripgrep-next-build`. Apply its single commit to the intended
integration branch with:

```sh
git -C /home/john/aurora cherry-pick build/remove-loomweave-next-build
```

The patch does not touch any pre-existing dirty file in the main checkout.
Integrating source changes does not rebuild or restart the running services.

At the next planned build, regenerate the garden through the normal documented
preparation path. Building local wheels is optional; if desired, run the revised
`scripts/build_local_wheels.sh` only then. Existing wheels do not need deletion
for the Docker filter to work. Docker still copies `vendor/` into an intermediate
image layer, so stale wheel archives may remain in that layer, but are not
installed and are removed from the final filesystem with `/tmp/vendor`.

Build and run `scripts/verify_container.sh` later in a separate clean checkout
with no `.env` and its own sanitized environment, never beside the live stack.
The updated verifier will check ripgrep and the absence of Loomweave there.
