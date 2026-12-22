# Private Aurora deployment

## Decision

Four agents share one environment. Keep four independent model recorders, the
diode and its two offline media clients. Replace the twelve web servers and the
independent host processes with three Compose services. The gateway publishes
one LAN HTTPS address and one loopback HTTP address. The observer has no
external network. A separate reviewer publishes an edition every 15 minutes
when fresh evidence exists. A normal shutdown stops all eleven services.

The existing observer calls stage and console APIs for more than transcripts.
Lineage, edits, camera attribution, publications, activity, diagnostics and
capture need direct data sources before retiring those APIs. Offline replay
matched 1,208 indexed rows and 24 review links. A snapshot rounded a reset
timestamp down across one exchange. Preserve exact note timestamps.

## Work and acceptance

1. Retire automatic host startup. Check that the two Caddy processes, preview,
   observer, timer and privileged forward are inactive and disabled. Keep the
   LAN trust chain and existing observer login. Preserve all prior run data.
2. Introduce a validated, non-secret roster and explicit per-slot evidence
   paths. Use the history index for rotation-aware lives and stage functions
   with slot-local inputs and edit caches. Exercise independent slots, missing
   data, the complete dashboard, Unix HTTP and bounded evidence downloads.
3. Separate sample production from the credentialed reviewer. Bind each
   bounded sample and heartbeat to a run. Persist an attempt before any paid
   call and skip stale, duplicate and out-of-order samples. Test interrupted
   publication, restart and wrong-run inputs with a stub. Never place secrets
   in the browser, agent, observer roster or logs.
4. Change the base stack, slot generator, all storage modes, Dockerfiles and
   preparation scripts together. Give the gateway only its TLS state and
   private socket. Package recorder code separately. Keep shared agent
   visibility, filesystem permissions, quotas and media routing. Check the
   rendered one-, four- and multi-slot configurations and both storage
   overlays. Keep old broadcast code out of the private service graph.
5. Port snapshot capture and retained command-line consumers. Archive only
   after pausing the agent and draining recorders, before removing the RAM
   filesystems. Capture must require no stage or console server. Check that a
   saved run renders correctly after shutdown and preserves session boundaries.
6. Run focused regressions, the host suite, and the container verifier in a
   sanitized disposable checkout with stub providers. Exercise recorder and
   reviewer restarts, rotation, reset, archive and teardown. Verify login,
   source restrictions, read-only mounts, the exact roster and no surviving
   services. Build the deployment images last. Keep the paid run stopped.

## Cutover and recovery

Use fresh directories on the experiment disk. Give the reviewer its own
secret file. The operator elected to reuse the existing model key until a
distinct one is provisioned. Keep the previous project and indexes intact.
Rollback uses the prior revision with its own storage and generated Compose
override. Stop the new stack before any rollback. Never run two review
schedulers against the same experiment. A plain teardown preserves disk data
but discards RAM workspaces. Use the explicit capture command to preserve those.

## Cutover checks on the host

Saltmere 6 uses a fresh directory on the experiment disk. The four slots
are Astra 6.3 high and Terra 6.1 medium, high and xhigh. The observer login
and the gateway's local certificate authority were retained. A key rotation
must also update the reviewer's separate file while the two roles share one
provider credential.

| Check | Result |
| --- | --- |
| Compose rendering with bounded, named and external storage | All 12 combinations of storage mode and 1, 2, 4 or 20 slots kept four networks and two published ports. Each recorder matched its socket and transcript source. |
| Saltmere 6 configuration | Eleven services, eight images and 27 empty data directories with service access. Only the gateway publishes ports. |
| Prior runs with new temporary indexes | Replayed 1,097 Saltmere 4 exchanges and 116 Saltmere 5 exchanges. The extra five beyond the old index were at the ends of two streams. The two review readers agreed on sampled exchanges, tool counts and handoffs across all eight slot histories. |
| Host suite | 3,390 tests passed with local Chromium using `.venv/bin/python -m pytest -q --ignore=tests/test_container_smoke.py`. |
| Named volume smoke test | The gateway used the operator UID and service group. An excluded network received HTTP 403. An allowed request over HTTPS succeeded after the gateway was recreated using the same test CA. |
| Four-slot container verifier | Passed authentication, TLS, streaming, recovery, recorder rotation, observer shutdown and restart, interrupted review, frozen capture, offline replay and full teardown. |
| Deployment build | `docker compose config --quiet` and `docker compose build` succeeded. All eight images specify non-root users. The shared agent image uses the four-slot runtime target with books on the external mount. |
| Shutdown | No Aurora containers, networks, published listeners, verifier volumes or temporary image tags remained. The old host services, forwarding unit and review timer were inactive. |

Run `scripts/verify_container.sh` only in a separate checkout without a
`.env` file. Use `VERIFY_HOSTS=4` and a disposable `VERIFY_PARENT` on the
same filesystem as the vendor tree. The verifier uses synthetic credentials,
stub model responses and separate image tags. It destroys its own project.
The real deployment stayed down during the cutover. Live model traffic and
access from a second machine remain untested until the next run.
