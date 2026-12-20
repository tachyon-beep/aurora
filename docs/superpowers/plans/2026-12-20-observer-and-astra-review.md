# Aurora observer and The Astra Review

The operator should be able to come back after a break, see what changed, read the
story of the experiment, and open the evidence behind it. Keep the experiment running.
The host observer serves its assets from the checkout on every request, so prepare
the release in an isolated copy before installing the verified files together.

## Delivery order

1. **Keep the record.** Extend the existing scheduled `review.report` job to save
   immutable, per-run editions alongside the latest `review.json`. Use the existing
   GPT-6.3 Astra medium request for the headline, standfirst, lead and dispatches.
   Preserve the original observations, uncertainty, sampled counts and model identity.
   Verify legacy reports, duplicate cutoffs, failures and archive selection. Preserve
   the opening two reports from this run. Keep browser requests read-only.
2. **Connect records to the display.** Use the observer's existing history index for
   stable exchange links, timelines and the latest activity. Keep the meaning of
   stage positions separate from exchange numbers. Display a deliberate fallback
   during indexing, on ambiguous evidence or when a stage disappears. Preserve
   existing routes, login, data boundaries and paused snapshots.
3. **Publish The Astra Review.** Render a responsive newspaper with the approved
   masthead, illustrated lead, dispatches, coverage and edition navigation. Keep an
   open edition still when the next one arrives. Let readers move forward explicitly.
   Render all generated text as text. Use local artwork and fonts.
4. **Refocus the console.** Show the latest work and changes since the previous visit,
   clear agent identities, shared-scale token charts, compact counters, publication
   gallery and recent lively frames with attribution. Keep the complete camera list,
   logs, telemetry and file browser accessible. Improve narrow display navigation,
   timestamps, refresh feedback and transcript reading. Avoid attributing shared
   output or contact without evidence.
5. **Prove and release.** Add focused regressions. Check the host suite, formatting,
   keyboard use, narrow and wide layouts, empty and populated states, edition changes,
   archive longevity and links with a separate observer. Deploy the verified observer
   files, restart only the observer service, check the LAN and loopback URLs and
   observe a scheduled edition. Save screenshots and document use.

## Operational constraints and recovery

The four agents, their prompts, the sensor thresholds, Docker stack, credential and
LAN configuration stay unchanged. No extra paid review is required. The review writer
can be deployed separately before the UI because it continues to publish the original
fields. A rollback can restore the prior observer files and restart that service.
Saved editions remain separate from the latest report and should be retained.

## Delivery and checks

Deployed the host observer and report writer without restarting the four agents.
Kept the opening two reports in their original form. The scheduled job published
editions three through five with full newspaper fields. The operator can bookmark
an issue, inspect a source and go back to that exact issue.

- Verified the LAN console on port 8089 and loopback on 8088. The 12 dispatch links
  in the three new issues each matched one indexed exchange at the recorded time.
- Watched the transitions from three to four and four to five. The open dispatch,
  article and scroll position stayed in place until the reader chose the new issue.
- Checked the dashboard and newspaper in Chromium at nine widths from 320 to
  1920 pixels, plus agent sections, mobile switching, retained search, exchange
  navigation, camera credits, keyboard navigation and highlight controls.
  At 390 pixels wide the fleet page measured 3,715 pixels high and the first
  transcript entry began 371 pixels down. Live screenshots are kept outside Git.
- Ran `.venv/bin/python -m pytest -q --ignore=tests/test_container_smoke.py`.
  The host suite passed 3,320 tests with 63 skips. A separate observer run with
  the installed Chromium passed 57 tests, including the ten browser tests.
  Container smoke was excluded because this checkout hosts the live experiment.
- Formatting, JS syntax, agent seed parity and whitespace checks passed. Strict
  Ruff found 66 existing issues across the changed Python files, down from 71
  at the starting commit, with no new diagnostics.

The [cache study](../../reviews/2026-12-20-prompt-cache.md) covers the separate
changes prepared for the next agent build. The current experiment continues
on its original request builder.
