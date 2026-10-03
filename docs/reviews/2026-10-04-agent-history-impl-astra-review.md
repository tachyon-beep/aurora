# Agent history implementation UX review — Astra

Date: 4 October 2026.

This is an independent `gpt-6-astra` review at medium reasoning effort, run read-only through `codex exec` with the
`using-ux-designer` skill loaded. It covers branch `agent-history` at `f2745ef`, with all ten plan tasks complete.

The review used screenshots of the demo data, with their DOM dumps:
- 1920 × 1080 at the start of history;
- 1920 × 1080 with an action preview open;
- 2560 × 1440 with the inspector open;
- 1440 × 900, with and without a preview;
- Overview at 1920 × 1080.

The report below is Astra's final message, unedited, and its line references refer to `f2745ef`. The response section
after it was written by Claude, not Astra. The design reviews that preceded implementation are in
[2026-10-03-agent-history-ux-astra-review.md](2026-10-03-agent-history-ux-astra-review.md).

---

Loaded **`using-ux-designer`** and its **desktop software design, web application design, information architecture, interaction design patterns, accessibility and inclusive design, visual design foundations, and AI experience patterns** reference sheets.

The slice largely delivers the approved visual intent: coherent turn blocks form a continuous reading stream, with compact action lists beside output and details available on hover. The screenshots preserve the mockup’s hierarchy and stage palette; the one-lane layout at 1440 px is explicitly approved. I found no P1 blocker, but several P2 problems undermine orientation and evidence inspection during longer reading sessions. This is a static review of `f2745ef`, the supplied screenshots and DOM dumps; browser-dependent findings are marked **needs verification**.

The deferred controls are correctly absent. Deferring search and filters limits discovery when the operator does not know a life or turn number, but that is an accepted limitation of this slice, not a missing-feature finding.

**AH-I-01 — P2 — Overview’s selected life and copied link disagree**

- **Evidence:** [overview.js:440](/home/john/aurora/.claude/worktrees/agent-history/aurora_history/site/overview.js:440) changes `ovState().life`, while [app.js:180](/home/john/aurora/.claude/worktrees/agent-history/aurora_history/site/app.js:180) constructs Copy link from `S.pos`. The navigator’s reading marker also uses `S.pos`.
- **Impact:** After reading Life 2, selecting Life 4 in Overview highlights Life 4, but Copy link still identifies Life 2. The interface presents conflicting answers to “where am I?”
- **Fix:** Synchronize the selected life, its remembered position, navigator marker and URL when selecting an Overview life, while preserving the hidden Turns viewport. Verify by reopening a copied link after changing lives in Overview.

**AH-I-02 — P2 — Navigator following stops at the first page of a long life**

- **Evidence:** [navigator.js:92](/home/john/aurora/.claude/worktrees/agent-history/aurora_history/site/navigator.js:92) initially loads 200 rows. [navigator.js:315](/home/john/aurora/.claude/worktrees/agent-history/aurora_history/site/navigator.js:315) ensures only that initial load; [navigator.js:353](/home/john/aurora/.claude/worktrees/agent-history/aurora_history/site/navigator.js:353) substitutes the life row when the current entry’s row is absent.
- **Impact:** Go to turn 250, a deep link, or ordinary scrolling beyond the loaded rows can leave “Following reading position” displayed without showing the current turn. “Back to reading position” cannot repair the missing page.
- **Fix:** Load a bounded navigator neighborhood around the current entry and follow that exact row. This is navigation correctness, independent of the deferred 100k-entry performance run.

**AH-I-03 — P2 — Keyboard paging drops focus out of the navigator**

- **Evidence:** “Later turns” and Retry have action identities but no entry key ([navigator.js:195](/home/john/aurora/.claude/worktrees/agent-history/aurora_history/site/navigator.js:195)). Refreshing the group removes its children and restores focus only by entry key ([navigator.js:123](/home/john/aurora/.claude/worktrees/agent-history/aurora_history/site/navigator.js:123)).
- **Impact:** Pressing Enter to advance or retry removes the focused control without restoring focus. Keyboard readers lose their place precisely when navigating longer histories.
- **Fix:** Preserve action-control identities as well as entry identities. Keep focus stable during loading; afterward, focus the first appended row or the retained Retry control.

**AH-I-04 — P2 — Inspector Back and copied pins lose progress through long fields**

- **Evidence:** [inspector.js:58](/home/john/aurora/.claude/worktrees/agent-history/aurora_history/site/inspector.js:58) stores pin identity without field-page or scroll state. Back rerenders the item, and [inspector.js:309](/home/john/aurora/.claude/worktrees/agent-history/aurora_history/site/inspector.js:309) restarts paging. Copy link serializes only `pin.id` at [app.js:184](/home/john/aurora/.claude/worktrees/agent-history/aurora_history/site/app.js:184).
- **Impact:** An operator who loads several pages, checks Raw JSON, then returns must reload and relocate the same evidence. A copied pin cannot reopen the field page being discussed.
- **Fix:** Store loaded field pages and inspector position per pin, restore them on Back, and encode the relevant field/page in shared links. Inspector history is implemented scope; this is separate from deferred return-context detour stacks.

**AH-I-05 — P2 — Inspector focus can return outside the visible viewport — needs verification**

- **Evidence:** [inspector.js:110](/home/john/aurora/.claude/worktrees/agent-history/aurora_history/site/inspector.js:110) treats any laid-out opener as a valid return target, including an offscreen one. Closing focuses it with `preventScroll:true` at line 164. Completing “Load more” similarly focuses the distant field heading at line 326.
- **Impact:** After scrolling away from a pinned call, closing its inspector can leave keyboard focus invisible. Completing a long field can move focus thousands of characters above the text being read.
- **Fix:** Ensure the chosen return target is visible below sticky UI. If preserving the newer reading position takes precedence, use its visible heading and announce the fallback. On completed paging, focus a visible continuation boundary.
- **Verify:** Pin a call, scroll several screens, then close from the inspector; separately load the final page of a long field using the keyboard. The existing Escape ruling governs *when* focus returns, but does not resolve its visibility.

**AH-I-06 — P2 — Switching hosts discards the reading workspace**

- **Evidence:** [app.js:462](/home/john/aurora/.claude/worktrees/agent-history/aurora_history/site/app.js:462) saves only target, revision and life memory. Reset clears navigator state, closes the inspector and resets Overview; switching back restores only that limited saved target.
- **Impact:** Moving between hosts loses the position within a long turn, pinned evidence, expanded lives and Overview context. This makes host comparison unnecessarily repetitive.
- **Fix:** Save and restore each host’s view, reading offset, loaded continuation state, navigator state, pin and Overview position/disclosures. Ordinary host workspace restoration is required separately from the deferred detour stack.

**AH-I-07 — P2 — Tombstone citations do not expose the complete cited note**

- **Evidence:** Tombstone citations navigate to a life boundary ([overview.js:476](/home/john/aurora/.claude/worktrees/agent-history/aurora_history/site/overview.js:476)). The boundary renders only `tomb.note` ([stream.js:182](/home/john/aurora/.claude/worktrees/agent-history/aurora_history/site/stream.js:182)), which the API derives as an excerpt; full `tombstone.text` is supplied but unused ([views_stream.py:263](/home/john/aurora/.claude/worktrees/agent-history/aurora_history/views_stream.py:263)). The citation renderer also drops the cited digest.
- **Impact:** A summary can cite information later in a tombstone, but the operator cannot inspect it through that citation. For an older summary, navigation can also reach a different version of the note without checking the cited identity.
- **Fix:** Keep the concise boundary excerpt, but make its citation open the full recorded note with its exact digest/revision. If that version is unavailable, say so instead of substituting current text.

**AH-I-08 — P2 — “Partial inputs” does not explain the size of the evidence gap**

- **Evidence:** [summary.js:135](/home/john/aurora/.claude/worktrees/agent-history/aurora_history/site/summary.js:135) shows a covered-entry count and partly read entries, but no expected total or omitted range. The version response exposes the manifest without those coverage details ([worker.py:493](/home/john/aurora/.claude/worktrees/agent-history/aurora_history/worker.py:493)).
- **Impact:** “Partial inputs” could mean one incomplete entry or most of a life missing. The operator cannot judge how cautiously to read the accomplishment statement.
- **Fix:** Persist and display “X of Y indexed entries covered,” omitted ranges, and incomplete fields where known. This concerns coverage *within one summary*, not the deliberately deferred Overview missing-life ranges.

**AH-I-09 — P2 — Fixed headers can consume excessive space at desktop zoom — needs verification**

- **Evidence:** [app.js:249](/home/john/aurora/.claude/worktrees/agent-history/aurora_history/site/app.js:249) disables only sticky turn headers when its height threshold is exceeded. It excludes the global header from that calculation. The reader header remains outside the scrolling panes ([style.css:125](/home/john/aurora/.claude/worktrees/agent-history/aurora_history/site/style.css:125)), so it never releases its space.
- **Impact:** At 200% zoom, wrapping controls and notices can leave a shallow reading viewport. This directly works against the operator’s priority of maximizing readable content.
- **Fix:** Measure all persistent header space and implement the specified staged release: turn header first, then reader header.
- **Verify:** Test 1440 × 900 and 1920 × 1080 desktop windows at 200%, including a visible failure notice and an open inspector. The supplied screenshots do not establish this behavior.

What works well and should be kept:

- **Reading layout:** Whole reasoning/output blocks, comfortable prose sizing, and compact vertical action lists. The screenshots show no harmful visual drift requiring a redesign.
- **Hover contract:** The code provides the 350 ms delay, 300 ms grace, Escape dismissal, focus precedence and pointer bridges needed for dismissible, hoverable, persistent previews. Overlaying output is approved behavior.
- **Evidence hierarchy:** Recorded notes use solid rules; AI summaries use a label, tint and dashed border. Coverage, freshness and activity remain distinct.
- **Navigation foundations:** Explicit life-boundary labels, exact Find life/Go to turn lookup, manual-activation tabs, named regions, and “Reading” text alongside its color marker.
- **Truthful states:** Empty lives, open lives, refused attempts, unmatched results, sub-calls and stream requests retain distinct meanings. The clearer host-level Overview heading improves on the mockup’s lingering turn breadcrumb.


---

## Response (Claude)

I checked all nine findings against the code at `f2745ef`, and all nine are genuine. They were fixed in a single
fix wave, together with the findings of a parallel whole-branch code review.

| Finding | Correction | Commits |
| --- | --- | --- |
| AH-I-01 Overview selection and Copy link | Choosing a life in Overview makes that life's remembered position the current position, or its start block for a life not yet read. The navigator marker and the address follow, through `replaceState`, and the hidden stream is not scrolled. Turns then opens at that position, and Copy link names that life. | `a403fa8` |
| AH-I-02 Navigator following | `/api/turns` gains `around=<entry key>`, a window centred on that entry's row, and `before=<seq>`. The navigator loads the rows around the reading entry and follows that exact row. **Earlier turns** and **Later turns** page a life's rows in both directions. | `c7aee83`, `7f9262d` |
| AH-I-03 Keyboard paging focus | The paging controls keep a stable identity while loading and after a failure. Focus moves to the first newly loaded row, or stays on the retained Retry. | `7f9262d` |
| AH-I-04 Inspector Back and pin links | Pin history keeps each pin's loaded field pages and inspector scroll, and Back restores both. Copy link adds `pinpage=<n>`, and such a link reopens the pin with that many pages loaded. | `fd7e91a` |
| AH-I-05 Focus return visibility | Close is an explicit action. An opener that is off screen is scrolled into view clear of the sticky headers, then focused, without `preventScroll`. After **Load more**, focus moves to a "page N of M" marker at the start of the new page. | `de6e8cd` |
| AH-I-06 Host workspaces | Each host's workspace is saved and restored when switching back: the view, the reading position and offset, the pin and its pages, the navigator's lives, expansions and scroll, and Overview's scroll and open disclosures. Old-host content is still cleared before the new host is labelled. | `9f50b7d`, `1583a2e` |
| AH-I-07 Tombstone citations | The boundary block keeps its one-sentence excerpt and gains **Show full note**, which shows the full recorded text. A tombstone citation opens that boundary with the note expanded and focused. If the cited digest differs from the boundary's, it reads **This version of the note is unavailable** instead of showing the current note. | `2157817` |
| AH-I-08 Size of the evidence gap | Each summary version records its coverage detail when it is written: entries covered and expected, omitted ranges, and partly read entries. Summary details and the **Partial inputs** badge show "X of Y indexed entries covered", the omitted ranges as turn labels, and the partly read entries. Older versions say that coverage details were not recorded. | `c7aee83`, `ee5cef0` |
| AH-I-09 Header space at zoom | All persistent header space is measured, including the global row. When it exceeds a quarter of the viewport height, the turn header stops sticking first. Then the reader header is released: it hides while reading down, and returns on scrolling up or when focus enters it. A header that scrolled away entirely would sit above every loaded block, out of reach. Checked at 960 × 540 CSS px (1920 × 1080 at 200%), with a host notice and with the inspector open. | `52712ed` |

The parallel code review found five problems, all fixed in the same wave:
- **Critical:** a reader's revision expired after about three poll cycles on a recording host. A pruned revision is now served from the newest kept revision with the same tombstones, bounded by its own highest sequence number.
- **Important:** a replaced transcript volume stalled indexing.
- **Important:** the live segment's size defeated manifest deduplication.
- **Important:** the summary and commentary model requests followed redirects carrying their key.
- **Important:** a summary run blocked its host's indexing.

The full list is in the branch history from `c7aee83` to `1583a2e`.

Astra has not re-reviewed these corrections. An independent Claude re-review of the fix wave found every
finding fixed, and found one focus regression introduced by the AH-I-05 change: a keyboard Retry that loaded
a field's only page left focus on the page body. That was fixed in `20b2027`. The re-review also found that a
slow Turns navigation could overrule a life chosen in Overview, the AH-I-01 mismatch again through a race.
That was fixed in `a1b51fe`.

Implementation screenshots of the final branch, from the demo data. They are local files: `*.png` is gitignored.
- [start of history at 1920](../design-assets/2026-10-03-agent-history-impl-start-1920.png);
- [an action preview at 1920](../design-assets/2026-10-03-agent-history-impl-turns-1920-preview.png);
- [the inspector at 2560](../design-assets/2026-10-03-agent-history-impl-turns-2560-inspector.png);
- [one lane at 1440](../design-assets/2026-10-03-agent-history-impl-turns-1440.png);
- [Overview](../design-assets/2026-10-03-agent-history-impl-overview-1920.png);
- [200% zoom](../design-assets/2026-10-03-agent-history-impl-zoom200-turns.png), and the same [with the inspector open](../design-assets/2026-10-03-agent-history-impl-zoom200-inspector.png).
