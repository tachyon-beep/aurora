# Agent history UX review — Astra

Date: 3 October 2026. Independent `gpt-6-astra` review at medium reasoning effort, run read-only through
`codex exec` against [revision 1](../superpowers/specs/2026-10-03-agent-history-design.md) of the Aurora
agent-history design and its HTML mockup. The report below is Astra's final message, unedited. Line
references in it refer to revision 1. The response section after it was written by Claude, not Astra.

---

**Keep the three-pane desktop design, but resolve the Aurora-specific data contracts before implementation.** I found one P1 correctness issue and five bounded P2 corrections. The supplied 1920 × 1080 screenshots have a coherent hierarchy and preserve the reviewed interaction model. I found no proposed new channel into the agent or placement of operator-derived content on agent-readable storage.

The review covers the complete Aurora specification and HTML mockup, both supplied screenshots, the source design’s relevant contracts and closed review, and the recording paths cited below.

## Findings

| ID | Severity | Evidence | User impact | Concrete recommendation |
|---|---|---|---|---|
| **AH-01 — A request suffix is not necessarily new input** | **P1** | [Spec:325–333](/home/john/aurora/docs/superpowers/specs/2026-10-03-agent-history-design.md:325) defines new input as messages after the last assistant message; [574–577](/home/john/aurora/docs/superpowers/specs/2026-10-03-agent-history-design.md:574) relies on that to eliminate repeated search hits. But [chassis.py:263–295](/home/john/aurora/chassis.py:263) retries unchanged requests after transient failures, and [proxy.py:616](/home/john/aurora/proxy.py:616) records each attempt. System messages are also moved ahead of the conversation by [chassis.py:84–87](/home/john/aurora/chassis.py:84). | A tool result followed by a refusal and retry appears repeatedly as “new” input. Search duplicates its arrival, and summary generation can count the same evidence repeatedly. Conversely, a newly introduced system message can fall outside the suffix and disappear from indexed input. | Define message-occurrence matching across successive loop-request windows, including retries, changed content and ambiguous matches. Separate **first observed** from **re-sent** input while preserving the complete request. Specify independent handling for sub-calls and declared-stream requests; they cannot automatically inherit the main loop’s conversation continuity. |
| **AH-02 — The snapshot bound does not freeze life placement** | **P2** | [Spec:792–796](/home/john/aurora/docs/superpowers/specs/2026-10-03-agent-history-design.md:792) identifies a reading snapshot through its highest sequence number. Yet [740–744](/home/john/aurora/docs/superpowers/specs/2026-10-03-agent-history-design.md:740) permits tombstone changes to repartition existing entries, and [728–732](/home/john/aurora/docs/superpowers/specs/2026-10-03-agent-history-design.md:728) acknowledges sequence shifts when archives disappear. | Removing a tombstone can change life membership and turn ordinals without adding a transcript entry. The same sequence bound therefore cannot restore the original life scope, search results or Overview coverage. A stale label alone does not define which partition the reader should see. | Give snapshots an immutable revision containing the source inventory and tombstone-boundary manifest, alongside their entry bound. Scope cursors, life identities and derived result associations to that revision. Specify restoration of an old revision, or an explicit unavailable state, rather than recomputing it against current boundaries. |
| **AH-03 — Empty lives have no selectable identity** | **P2** | [Spec:135–138](/home/john/aurora/docs/superpowers/specs/2026-10-03-agent-history-design.md:135) assumes a selected life and entry; [231–232](/home/john/aurora/docs/superpowers/specs/2026-10-03-agent-history-design.md:231) opens its remembered or first entry; [250–251](/home/john/aurora/docs/superpowers/specs/2026-10-03-agent-history-design.md:250) makes a life link identify an entry. However, [stage/diag.py:185–209](/home/john/aurora/stage/diag.py:185) emits tombstone-delimited lives even when their activity bucket is empty. | A life with no indexed request cannot satisfy the selection, link or Read turns rules. An implementer must omit it, invent an entry or substitute another life—all inconsistent with the design’s navigation promises. | Define life identity independently of an entry, within the boundary revision. Permit a selected life with no selected entry. Show **No indexed entries for this life**, retain its boundary evidence, and disable turn-specific actions. Do not equate missing indexed entries with proof that no requests occurred. |
| **AH-04 — Entry identity is incomplete for required exceptional records** | **P2** | [Spec:722–726](/home/john/aurora/docs/superpowers/specs/2026-10-03-agent-history-design.md:722) requires a timestamp plus a digest prefix, widened on collision. But [745–748](/home/john/aurora/docs/superpowers/specs/2026-10-03-agent-history-design.md:745) requires untimed entries and [831](/home/john/aurora/docs/superpowers/specs/2026-10-03-agent-history-design.md:831) requires unreadable JSON lines. [stage/diag.py:48–60](/home/john/aurora/stage/diag.py:48) explicitly represents such records without an epoch. | Some required rows have no timestamp from which to construct their key. Widening an already-published key also needs a preservation rule, otherwise existing citations can stop resolving. | Define canonical keys for untimed and unreadable records. Prefer a fixed full digest in canonical identity, with shortened display labels; define how repeated identical lines remain distinct occurrences. If variable-length keys remain, preserve every previously issued key unambiguously. |
| **AH-05 — Window-change wording overstates the evidence** | **P2** | [Spec:329–333](/home/john/aurora/docs/superpowers/specs/2026-10-03-agent-history-design.md:329) turns a smaller message count into a count of earlier messages removed and names compaction from an indexed call. Aurora adds assistant and result messages at [chassis.py:497–538](/home/john/aurora/chassis.py:497), while [clip_to_window:109–123](/home/john/aurora/chassis.py:109) removes older messages. Tool execution can fail at [518–534](/home/john/aurora/chassis.py:518). | Ten messages becoming eight does not establish that two were removed: adding two and removing four produces the same count. Equal-size windows can also evict history. A recorded `compact` request does not establish that discard executed. | Use factual count copy: **Request sent 8 messages; previous request sent 10**. Report removed-message counts only after occurrence matching. Describe compaction as executed only with supporting result evidence; otherwise identify the recorded request without asserting the cause of shrinkage. |
| **AH-06 — The HTML counteracts desktop zoom** | **P2** | [Mockup:403–409](/home/john/aurora/docs/design-assets/2026-10-03-agent-history-mockup.html:403) applies `zoom = viewportWidth / 1280` below 1280 CSS px. [Spec:671–692](/home/john/aurora/docs/superpowers/specs/2026-10-03-agent-history-design.md:671) instead requires rail collapse, preserved text enlargement and desktop operation at 200% zoom. | Starting from a 1920-CSS-pixel viewport, 200% browser zoom produces approximately 960 CSS px; the script then applies 75% scaling, reducing the requested enlargement. The reference screenshots conceal this discrepancy because scaling is inactive there. | Remove automatic whole-workspace shrinking from the handoff. Preserve browser zoom and implement the specified rail-collapse behavior. The static mockup can remain explicitly incomplete without demonstrating contradictory behavior. |

## What to preserve

- The three panes, single-flow reader, bounded prose measure and visible selected-row labels work well at the reference viewport.
- Keep recorded reasoning visually distinct from AI interpretation, and retain independent coverage, freshness and generation states.
- Preserve exact evidence links, immutable summary versions, explicit refresh and the already-reviewed distinction between mode switching and returning from a detour.
- Keep the operator-side storage boundary, server-held console credentials, escaped rendering and separation between reading history and generating summaries.
- Retain **Result recorded**, previous-*recorded*-write comparisons and **recorded during this life** for stream requests. These avoid unsupported claims about success, disk state and authorship.

## Confidence Assessment

**Overall: High for the identified contract problems; Moderate for their operational prevalence.**

| Findings | Confidence | Basis |
|---|---|---|
| AH-01, AH-03, AH-05 | High | Direct correspondence between specified behavior and current recorder/chassis/census code. |
| AH-02 | High for the missing contract | A sequence bound cannot distinguish different boundary manifests; implementation consequences depend on how the gap is filled. |
| AH-04 | High for untimed-record ambiguity | Required record types lack the specified timestamp. Collision frequency was not measured. |
| AH-06 | High for the code/spec mismatch | Scaling follows directly from the HTML; no interactive browser acceptance was performed. |

## Risk Assessment

**Correction risk: Low to Medium. Reversibility: Easy at design stage.**

The main implementation risks are falsely merging distinct message occurrences and retaining inconsistent snapshot metadata. Use conservative unresolved states when provenance cannot be established, and test immutable revisions before adding search and summary generation. Revision retention also needs an explicit storage policy.

The proposed containment arrangement is sound at design level. This review does not verify deployed mounts, network exposure or credential handling.

## Information Gaps

- No live transcript corpus was inspected; retry frequency, empty-life prevalence, archive scale and field sizes remain unmeasured.
- The supplied artifacts do not establish working keyboard navigation, focus restoration, screen-reader behavior or performance.
- Generated summaries and their citation quality have not been evaluated.

## Caveats

This is a read-only design review; no files were edited. The inherited interaction model remains closed except where Aurora’s data requires the corrections above.

Before acceptance, exercise refusal/retry windows, empty lives, untimed and repeated unreadable lines, tombstone changes without new entries, archive removal/restoration, and desktop zoom. Verify that search, Back and Return preserve the same evidence and boundary revision throughout.
---

## Response and corrections (revision 2)

Written by Claude, not Astra. Each finding was checked against the code before it was accepted. All six
are genuine and are addressed in revision 2 of the specification and mockup. **The corrections have not
been re-reviewed by Astra.**

| Finding | Verified against | Correction in revision 2 |
| --- | --- | --- |
| **AH-01 (P1)** suffix is not new input | `chassis.create_with_recovery` resends the identical request on a transient failure, and sends a changed one after a model swap or a repaired send view (`condense_duplicate_tool_results`). `clip_to_window` puts system messages first. | Messages are fingerprinted (role, name, `tool_call_id`, content digest). A message is *first observed* where its multiset count rises over the previous loop window's count. Consecutive loop entries that end at the first one with a reply are **attempts** of one turn. An identical retry observes nothing new, and a repaired retry's changed messages are labelled as such. Search, tool-result pairing and summary inputs all use first observations. Sub-calls and stream requests are taken whole. |
| **AH-02 (P2)** snapshot does not freeze placement | Tombstones are agent-writable files in `/work/tombstones` (`chassis.py`, `stage/data.tombstone_paths`). | A snapshot is now an immutable **index revision**: entry bound, segment inventory and tombstone manifest. Placement, numbering, cursors, results and coverage are computed per revision. Manifests are kept, entry rows are never deleted, and old revisions are restorable or reported unrestorable. A tombstone change creates a revision without new entries. |
| **AH-03 (P2)** empty lives | `stage/diag.incarnations` lists tombstone-delimited lives with empty buckets. | Life identity is `after:<tombstone label>` or `first`, independent of entries and stable when an open life ends. An empty life is selectable with **No indexed entries for this life** and disabled turn actions. Lives are ordered by their starting boundary, and empty lives are listed but excluded from the Overview's summary denominator, with their count shown beside it. |
| **AH-04 (P2)** keys for untimed and unreadable lines | `stage/diag._record` gives invalid lines no epoch. | The canonical key is the full SHA-256 of the raw line plus an occurrence number for identical lines. It is never shortened or widened after issue, with a short display label. Blank lines are not entries. |
| **AH-05 (P2)** window wording | Totals cannot show removal; a `compact` call need not have discarded anything. | Counts only: sent, previous, first observed, and a matched *not sent again*. No cause is named, and a recorded `compact(discard=true)` call is shown beside the counts as a recorded call. |
| **AH-06 (P2)** mockup counteracts zoom | The mockup's script set `zoom = width / 1280`. | Removed. The mockup now collapses the turn rail, then the life rail, to keep the reader at 640 CSS px, and never scales the workspace. The collapse buttons are wired up, but only automatic collapse on resize was exercised. An acceptance check states that 200% zoom must not be counteracted. |

Mockup polish found while re-checking at 1440 × 900 (not raised by Astra): the 240 px life rail clipped
its header and footer controls because of input and button min-content sizing; fixed.

---

## Verification pass on revision 2 — Astra

Same reviewer (`gpt-6-astra`, medium effort, read-only), run against revision 2 of the specification and
mockup with the three revision-2 screenshots attached. The report below is Astra's final message,
unedited. Its line references refer to revision 2.

# Revision 2 verification report

**Four findings are closed; AH-01 and AH-03 are partly closed.** The revision substantially improves the evidence model, but message-occurrence matching still risks misleading search and summaries. Empty-life handling and turn lookup need small contract corrections before implementation.

Reviewed the complete specification, HTML mockup, three supplied screenshots, prior report and correction mapping, and relevant recording, retry, windowing and census code. No files were edited.

## Finding disposition

| Finding | Status | Revision-2 verification |
|---|---|---|
| **AH-01 — Request suffix versus new input** | **Partly closed** | [Spec lines 340–375](/home/john/aurora/docs/superpowers/specs/2026-10-03-agent-history-design.md:340) handles identical retries, moved system messages and independent sub-call/stream inputs. However, multiset differences do not establish occurrence continuity, and changed send-view content is not confined to repaired retries. Search and summaries inherit this problem at lines 543–549 and 613–616. |
| **AH-02 — Snapshot does not freeze placement** | **Closed** | [Lines 778–789](/home/john/aurora/docs/superpowers/specs/2026-10-03-agent-history-design.md:778) define immutable revisions with segment and tombstone manifests, revision-scoped placement and explicit restoration failure. Return contexts carry the revision at lines 149–151; acceptance checks cover boundary changes without new entries at lines 936–938. |
| **AH-03 — Empty lives lack selectable identity** | **Partly closed** | [Lines 791–798](/home/john/aurora/docs/superpowers/specs/2026-10-03-agent-history-design.md:791) establish independent life identity, null entry selection, boundary evidence and disabled turn actions. Lines 502–508 exclude empty lives from the summary denominator. The transition and Overview state tables still contain unconditional instructions that conflict with these exceptions. |
| **AH-04 — Exceptional-record identity** | **Closed** | [Lines 761–776](/home/john/aurora/docs/superpowers/specs/2026-10-03-agent-history-design.md:761) supply timestamp-independent full-digest keys, duplicate occurrence suffixes and retained entry rows. Lines 939–940 explicitly test untimed and repeated unreadable records. |
| **AH-05 — Window-change wording overclaims** | **Closed** | [Lines 347–357](/home/john/aurora/docs/superpowers/specs/2026-10-03-agent-history-design.md:347) replace inferred removal and compaction claims with observed counts and recorded-call evidence. Lines 931–933 test this distinction. Accuracy of occurrence-based counts remains dependent on resolving AH-01. |
| **AH-06 — Mockup counteracts zoom** | **Closed** | [Mockup lines 420–446](/home/john/aurora/docs/design-assets/2026-10-03-agent-history-mockup.html:420) replace workspace scaling with rail collapse. [Spec lines 710–731](/home/john/aurora/docs/superpowers/specs/2026-10-03-agent-history-design.md:710) preserve desktop enlargement; lines 946–949 explicitly prohibit compensating scaling. This closes the original defect, not browser acceptance of all zoom behavior. |

## Remaining and newly introduced issues

| ID | Severity | Evidence | Recommendation |
|---|---|---|---|
| **AH-01 — Fingerprint counts are not occurrence matching** | **P1** | [Spec 365–375](/home/john/aurora/docs/superpowers/specs/2026-10-03-agent-history-design.md:365) says multiset counting keeps identical repeated messages distinct. If an old occurrence disappears while an identical new occurrence arrives, its count does not rise: the new arrival is suppressed. Conversely, [chassis.py:126–150](/home/john/aurora/chassis.py:126) rewrites earlier duplicate tool results, and [line 451](/home/john/aurora/chassis.py:451) runs this condensation on ordinary requests. The changed old result therefore becomes “first observed” outside the repaired-retry case specified at lines 354–357. I reproduced that transformation using the current function. These errors propagate into search, result handling and summary inputs. | Match occurrences using conversation order and available call identity; explicitly retain ambiguous matches rather than asserting continuity. Distinguish a newly observed message from a changed representation of an earlier message, including ordinary send-view condensation. Avoid asserting a repair cause without evidence. Add acceptance fixtures for identical-message replacement and ordinary condensation, beyond the existing retry fixtures. |
| **AH-03 — Empty-life exceptions are not propagated consistently** | **P2** | [Spec 164–168](/home/john/aurora/docs/superpowers/specs/2026-10-03-agent-history-design.md:164) still requires selecting a remembered/first entry and opening a first entry. [Line 588](/home/john/aurora/docs/superpowers/specs/2026-10-03-agent-history-design.md:588) requires **every** life card to say **No summary generated** when the worker is off, conflicting with **No indexed entries** at lines 505–508. Lines 519–520 do not explicitly establish whether these deliberately unsummarizable lives make a trajectory partial. | Add explicit empty-life cases to the transition and state tables. Preserve null entry selection, locate the empty-life card, and disable Read turns. Define empty-life treatment in trajectory coverage separately from missing summaries for eligible lives. Extend acceptance beyond direct-link selection to Overview, worker-off state and Return. |
| **AH-07 — Go to turn no longer identifies one entry** | **P2** | [Spec 60–61 and 250–252](/home/john/aurora/docs/superpowers/specs/2026-10-03-agent-history-design.md:250) introduce several attempts sharing a turn number, but [lines 289–291](/home/john/aurora/docs/superpowers/specs/2026-10-03-agent-history-design.md:289) still specify lookup by exact turn number without choosing an attempt. The mockup demonstrates two Turn 5 entries at [lines 248–249](/home/john/aurora/docs/design-assets/2026-10-03-agent-history-mockup.html:248). An implementer must guess which entry to open. | Define a deterministic default—such as the first recorded attempt—and expose all attempts, or present an attempt chooser. Include attempt identity in the selected reader heading where needed. Add a Go to turn acceptance case with a refusal followed by a reply. |

The revision and version-restoration rules otherwise remain consistent with search detours and explicit Overview acceptance. The summary numerator correctly includes partial and older usable versions, with overlapping qualifiers; the remaining coverage ambiguity concerns empty lives.

## Confidence Assessment

**High** for the identified specification contradictions and ordinary condensation behavior. **Moderate** for their frequency in real histories; no live corpus was examined.

## Risk Assessment

AH-01 remains the principal implementation risk: incorrect occurrence attribution can silently omit or duplicate evidence. The navigation and empty-life corrections are bounded and inexpensive at design stage.

## Information Gaps

No browser-based zoom, keyboard or focus verification was performed. Real archive scale, exceptional-record prevalence and generated-summary quality remain unmeasured.

## Caveats

This is a read-only design verification, not implementation or deployment acceptance. Mockup content was treated as illustrative, and desktop-only scope was respected.


## Response to the verification pass (revision 3)

Written by Claude, not Astra. Each point was checked against the code before it was accepted.

| Finding | Verified against | Correction in revision 3 |
| --- | --- | --- |
| **AH-01 (still P1)** fingerprint counts are not occurrence matching | `chassis.run_agent` builds every ordinary request as `repair_send_view(clip_to_window(condense_duplicate_tool_results(messages)))`. `condense_duplicate_tool_results` replaces the text of each earlier identical tool result of 200 or more characters, so counts both invent a "new" message and hide a genuinely new one. | First observation is now an order-preserving alignment of consecutive loop windows. Tool messages are keyed by `tool_call_id` and the call they answer, so rewriting survives. A matched message with changed text is **shown differently**, never new input. Unmatched messages are first observed. Conflicting longest alignments are **occurrence ambiguous** (kept, searchable, flagged for summaries, never doubled or dropped). Assistant messages are never input. The "repaired retry" label is replaced. Acceptance adds identical-result condensation and evict-while-identical-arrives fixtures. |
| **AH-03 (P2, remainder)** empty-life exceptions not propagated | Transition rows and the worker-off state row were unconditional. | The life-selection rows (Turns and Overview) and the Read turns row handle a life with no entries. The worker-off row distinguishes No indexed entries from No summary generated. Empty lives do not make a trajectory partial, but the trajectory states their count. Acceptance covers worker off, summaries present and an Overview → Turns → Return detour. |
| **AH-07 (P2, new)** Go to turn and attempts | Several attempts share a turn number. | Go to turn opens the final attempt (the one whose reply ended the turn, or the last recorded attempt). All attempts stay listed, and the heading names the attempt when there is more than one. Acceptance case added. |

The revision 3 corrections were checked in the passes below.

---

## Verification pass on revision 3 — Astra

Same reviewer, medium effort, read-only. Unedited final message; line references refer to revision 3.

**AH-03 and AH-07 are Closed. AH-01 remains Partly closed: revision 3 improves occurrence matching, but still treats a unique alignment as proof of continuity.**

Read both earlier reports and responses, revision 3 in full, and the specified chassis functions and request construction. No files were edited.

| Finding | Status | Revision-3 verification |
|---|---|---|
| **AH-01 — Message-occurrence matching** | **Partly closed** | [Lines 360–392](/home/john/aurora/docs/superpowers/specs/2026-10-03-agent-history-design.md:360) distinguish changed representations and conflicting alignments. However, the guarantee at lines 394–397 that eviction followed by an identical arrival is always detected does not follow from the algorithm. |
| **AH-03 — Empty-life behavior** | **Closed** | [Lines 166–170](/home/john/aurora/docs/superpowers/specs/2026-10-03-agent-history-design.md:166) handle null entry selection and omit Read turns; lines 529–547 define coverage and trajectory treatment; line 615 distinguishes worker-off cards. Lines 818–825 and 964–966 preserve boundary evidence, disabled actions and return behavior. |
| **AH-07 — Go to turn with multiple attempts** | **Closed** | [Lines 291–297](/home/john/aurora/docs/superpowers/specs/2026-10-03-agent-history-design.md:291) select the final attempt deterministically, retain all attempts and require an attempt-qualified heading. Lines 962–963 add acceptance coverage. |

Only one remaining issue was identified:

| ID | Severity | Evidence | Recommendation |
|---|---|---|---|
| **AH-01 — Unique alignment can still merge distinct occurrences** | **P1** | [Lines 382–392](/home/john/aurora/docs/superpowers/specs/2026-10-03-agent-history-design.md:382) flag ambiguity only when longest alignments disagree. Consider successive windows `[pinned prompt, notice X]` and `[pinned prompt, notice X]`, where the original notice was evicted and an identical notice appended. There is one longest alignment, but its matched notices are different occurrences. I reproduced these identical windows using the current condensation → clipping → pairing-repair functions, confirming that the old notice was absent and the new one retained. Thus lines 396–397 and the acceptance guarantee at lines 960–961 are false for this case; search and summary deduplication can suppress a new occurrence. | Treat alignment as a candidate correspondence, requiring sufficient occurrence evidence before declaring continuity. Use recorded response/call identity where available; otherwise retain **Occurrence ambiguous**, including when the longest alignment is unique. Add the identical-window replacement fixture. Require first-observed status only where evidence distinguishes the arrival, and carry uncertainty through counts, search and summary inputs. |

The AH-03 and AH-07 corrections introduce no further contradictions. AH-01’s remaining contradiction is between its prescribed algorithm and its identical-arrival guarantee; the search and summary promises at [lines 570–573](/home/john/aurora/docs/superpowers/specs/2026-10-03-agent-history-design.md:570) and [640–643](/home/john/aurora/docs/superpowers/specs/2026-10-03-agent-history-design.md:640) depend on resolving it.

**Confidence Assessment:** High for the remaining algorithmic counterexample and the two closures. The counterexample used current function bodies executed in memory.

**Risk Assessment:** AH-01 can silently omit evidence from search and summaries. The correction remains bounded at design stage.

**Information Gaps:** No live corpus was examined; the prevalence of indistinguishable replacements is unknown.

**Caveats:** Read-only specification verification, not implementation acceptance. The unchanged mockup was not re-reviewed. Desktop-only scope was respected.
**Response (Claude).** The counterexample is valid: when the old notice is evicted and an identical one
appended, identical windows hold different occurrences, so a unique alignment is not evidence of
continuity. Revision 4 anchors on the previous loop entry's recorded reply, which can only be the last
assistant message in the window. Messages after it are first observed and messages before it are carried
over. Attempts of one turn are matched to the refused attempt. Without an anchor, only tool messages with a
unique `tool_call_id` are matched; everything else is occurrence ambiguous and counted as such.

---

## Verification pass on revision 4 — Astra

Same reviewer, medium effort, read-only. Unedited final message; line references refer to revision 4.

**AH-01: Partly closed.** Revision 4 resolves the revision-3 counterexample, but its anchor rule introduces a contradiction for newly added system notices.

The identical-successive-windows counterexample is now handled correctly. With the previous reply retained as an anchor, an identical notice appended after it is first observed. With that reply evicted, identical text no longer establishes continuity: the notice remains **Occurrence ambiguous**, visible, searchable and flagged for summaries. See [spec lines 382–411](/home/john/aurora/docs/superpowers/specs/2026-10-03-agent-history-design.md:382) and the explicit [acceptance cases, lines 972–977](/home/john/aurora/docs/superpowers/specs/2026-10-03-agent-history-design.md:972).

The retry and changed-representation rules remain consistent with ordinary request construction, duplicate-result condensation, pairing repair and reasoning removal: [chassis.py:126–197](/home/john/aurora/chassis.py:126), [253–296](/home/john/aurora/chassis.py:253), and [449–466](/home/john/aurora/chassis.py:449). The explicit ambiguity exception at spec lines 405–408 governs the related [summary-input](/home/john/aurora/docs/superpowers/specs/2026-10-03-agent-history-design.md:584) and [search](/home/john/aurora/docs/superpowers/specs/2026-10-03-agent-history-design.md:654) passages.

| ID | Severity | Evidence | Recommendation |
|---|---|---|---|
| **AH-01 — New pinned system messages are misclassified before the anchor** | **P1** | [Spec lines 382–389](/home/john/aurora/docs/superpowers/specs/2026-10-03-agent-history-design.md:382) classify every message before the anchor as carried over. However, [chassis.py:84–87, 121–123](/home/john/aurora/chassis.py:84) moves **all** system messages to the front, including newly appended notices. The system-count rule at [spec lines 395–399](/home/john/aurora/docs/superpowers/specs/2026-10-03-agent-history-design.md:395) applies only when there is no anchor. Thus a new system notice preceding a valid anchor is suppressed as old, contradicting [Input received, lines 346–351](/home/john/aurora/docs/superpowers/specs/2026-10-03-agent-history-design.md:346) and [acceptance, lines 970–971](/home/john/aurora/docs/superpowers/specs/2026-10-03-agent-history-design.md:970). | Handle pinned system messages independently of anchor presence. Apply their occurrence-count rule before partitioning the remaining messages around the anchor. Explicitly test a newly appended system notice alongside a retained previous reply. |

I reproduced this using the current send-view functions: appending a reply, a new system notice and its tool result produces a request ordered **old system → new system → first user → reply anchor → result**. The new notice therefore falls on the rule’s wrong side.

No other genuine new contradictions were found within this bounded check.

**Confidence:** High; the remaining contradiction was reproduced against current source.

**Risk:** Incorrect classification would omit genuinely new system input from derived history, search and summaries.

**Information Gaps:** No live transcript corpus was examined; operational frequency is unknown.

**Caveats:** Read-only design verification, not implementation acceptance. No files were edited. AH-03 and AH-07 were outside this final check.
**Response (Claude).** Valid: `clip_to_window` moves every system message, new ones included, to the
front, so a new system notice fell before the anchor. The specification now has a step 0: system messages
are compared by count first, independently of the anchor, and the anchor rule applies only to the
remaining messages. The acceptance case covers a new system notice with and without a retained anchor.

---

## Verification pass on the AH-01 correction — Astra

Same reviewer, medium effort, read-only. Unedited final message; line references refer to the final
revision 4 text.

**AH-01: Closed.**

Step 0 now compares system-message occurrence counts independently of the anchor ([spec, lines 382–388](/home/john/aurora/docs/superpowers/specs/2026-10-03-agent-history-design.md:382)). This resolves the remaining failure: `clip_to_window` retains system messages and places them before the conversation window ([chassis.py, lines 84–123](/home/john/aurora/chassis.py:84)).

The **Input received** passage explicitly includes newly observed notices wherever they occur ([lines 346–365](/home/john/aurora/docs/superpowers/specs/2026-10-03-agent-history-design.md:346)). The extended acceptance case covers a front-loaded system notice with the previous-reply anchor both retained and absent ([lines 976–984](/home/john/aurora/docs/superpowers/specs/2026-10-03-agent-history-design.md:976)).

The adjacent rules remain consistent with request construction:

- Earlier duplicate tool results change representation while the newest retains its content ([condensation](/home/john/aurora/chassis.py:126), [request construction](/home/john/aurora/chassis.py:449)).
- Pairing repair runs on ordinary requests; recovery additionally strips reasoning without appending conversation input ([repair](/home/john/aurora/chassis.py:153), [reasoning removal](/home/john/aurora/chassis.py:253), [recovery](/home/john/aurora/chassis.py:293)).

**No genuine remaining contradiction was found within the bounded AH-01 scope.**

- **Confidence:** High. Source inspection and read-only, in-memory checks confirmed notice handling with and without an anchor, repeated system counts, condensation, and retry transformations.
- **Risk:** Implementation must preserve step 0’s precedence over anchor matching.
- **Information gaps:** No implemented history matcher was evaluated.
- **Caveats:** This closes the specification finding, not implementation acceptance. No files were edited.
---

## Final status

| Finding | Closed in |
| --- | --- |
| AH-01 (P1) message-occurrence matching | Final pass, after revisions 2, 3 and 4 |
| AH-02 (P2) snapshot revisions | Revision 2 verification |
| AH-03 (P2) empty lives | Revision 3 verification |
| AH-04 (P2) entry identity | Revision 2 verification |
| AH-05 (P2) window-change wording | Revision 2 verification |
| AH-06 (P2) mockup zoom | Revision 2 verification |
| AH-07 (P2) Go to turn with attempts | Revision 3 verification |

No findings remain open. This establishes design closure only. Implementation, browser, accessibility,
performance and summary-quality acceptance remain outstanding, and no live Aurora transcript corpus was
examined.

---

# Revision 5: reading stream and accomplishment summaries

At the operator's request, revision 5 replaced the two-rail turn reader with a continuous reading stream
(reasoning lane beside an output-and-actions lane, crossing life boundaries), a single navigator that
follows the reading position, hover/focus previews for tool calls with an on-demand inspector, and one AI
"what did it accomplish" summary per life written at the time the life ends. The data and identity model
closed above is unchanged.

## Review of revision 5 — Astra

Same reviewer (`gpt-6-astra`, medium effort, read-only), with the revision 5 screenshots attached.
Unedited final message; line references refer to revision 5 as first written.

# Revision 5 UX review

**Keep the continuous stream and selection-follows-reading decision. Resolve the position, preview and summary contracts before implementation.** The approach serves the operator’s reading workflow, and the supplied screenshots show readable layouts at both reference widths. The remaining problems concern behavior and evidence fidelity, rather than the reversal of revision 4.

Reviewed the complete specification, HTML/CSS/script, three supplied screenshots and earlier reviews. No files were edited.

## Findings

| ID | Severity | Evidence | User impact | Recommendation |
|---|---|---|---|---|
| **R5-01 — Reading position does not cover every stream destination** | **P2** | [Spec:200–225](/home/john/aurora/docs/superpowers/specs/2026-10-03-agent-history-design.md:200) defines the current entry through a turn block. However, life navigation targets start blocks at [251–252](/home/john/aurora/docs/superpowers/specs/2026-10-03-agent-history-design.md:251), while the life-selection transition targets the remembered entry at [387](/home/john/aurora/docs/superpowers/specs/2026-10-03-agent-history-design.md:387). The [mockup:474–508](/home/john/aurora/docs/design-assets/2026-10-03-agent-history-mockup.html:474) treats life starts as current positions, but excludes boundaries and between-turn rows. | While reading a life summary or traversing empty lives, the header, Copy link and Return origin lack one governing rule. Explicitly selecting a sub-call also competes with the surrounding turn’s scroll-driven selection. | Define a reading-position type covering life start, turn/attempt, standalone entry and boundary, independently of the remembered turn. Specify gap behavior and when scrolling supersedes an explicitly selected non-turn entry. Resolve whether activating a life row resumes reading or opens its start block. |
| **R5-02 — Mode-tab restoration conflicts with current selection** | **P2** | [Spec:388–390](/home/john/aurora/docs/superpowers/specs/2026-10-03-agent-history-design.md:388) permits choosing another life in Overview, then requires a mode switch both to keep that selection and restore Turns’ last position. [200–208](/home/john/aurora/docs/superpowers/specs/2026-10-03-agent-history-design.md:200) makes the visible reading line authoritative. | Sequence: read Life 042, switch to Overview, select Life 060, activate Turns. Restoring the old stream position either changes selection back to 042 or leaves the header naming 060 above 042’s text. | Give one rule precedence: when Overview changes the current life, position Turns at that life’s remembered anchor before enabling scroll tracking. Restore Turns’ previous viewport only when its destination still matches. Add this exact sequence to acceptance. |
| **R5-03 — Pins can outlive their entry, but links cannot identify that state** | **P2** | [Spec:352–355](/home/john/aurora/docs/superpowers/specs/2026-10-03-agent-history-design.md:352) preserves a pin without changing the current entry; scrolling changes that entry. [482–489](/home/john/aurora/docs/superpowers/specs/2026-10-03-agent-history-design.md:482) serializes the current entry plus a relative pin such as `call:1`. | Pin Turn 7’s first call, then scroll to Turn 8. Copy link can describe Turn 8 with `pin=call:1`, reopening the wrong call. The same ambiguity affects a pin retained across lives. | Store and serialize the pin’s own host, revision, entry key and item identity separately from the reading position. Specify pin retention on navigation and per-turn pin-history behavior. Test copying and restoring a link after scrolling away from its pinned source. |
| **R5-04 — Eviction and layout changes lack a complete preservation contract** | **P2** | [Spec:229–243](/home/john/aurora/docs/superpowers/specs/2026-10-03-agent-history-design.md:229) caps mounted turn blocks at 60 and substitutes measured-height spacers. Opening the inspector changes lane layout at [143–150](/home/john/aurora/docs/superpowers/specs/2026-10-03-agent-history-design.md:143). Closing it must focus its opener at [355](/home/john/aurora/docs/superpowers/specs/2026-10-03-agent-history-design.md:355). | Measured heights become stale after resizing, text-size changes or stacking lanes. A focused block or inspector opener can be evicted. Expanded field pages also need restoration before an old reading offset remains meaningful. Separately, limiting **turn blocks** does not bound a long sequence of stream requests or empty lives. | Define semantic reading anchors, retained field-page state and height invalidation. Protect focused content or specify remount-before-focus restoration. Bound all stream node types and loaded text, and trigger loading from viewport edges even when no turn becomes current. Test resize and inspector toggling after eviction, plus histories dominated by standalone entries. |
| **R5-05 — Filters have no consistent behavior for non-turn entries** | **P2** | The Show menu includes individual streams at [Spec:284–287](/home/john/aurora/docs/superpowers/specs/2026-10-03-agent-history-design.md:284), but [475–478](/home/john/aurora/docs/superpowers/specs/2026-10-03-agent-history-design.md:475) says filtered streams contain only matching **turn blocks**. Stream requests explicitly never become turn blocks at [183–187](/home/john/aurora/docs/superpowers/specs/2026-10-03-agent-history-design.md:183). | Selecting a declared stream has no defined renderable result. Errors restricted to refused attempts have a similar ambiguity. Applying a filter that removes the reading-line turn also leaves selection and the viewport unresolved. | Define matching and rendering separately for turns, attempts and standalone entries. Specify whether matching attempts retain their parent turn, how skipped counts work, and what happens when the current position is excluded. Preserve explicit access to filtered-out search or citation destinations. |
| **R5-06 — Preview persistence fails in the mockup** | **P2** | [Spec:320–325](/home/john/aurora/docs/superpowers/specs/2026-10-03-agent-history-design.md:320) promises persistence while hovered **or focused**. [Mockup:588–606](/home/john/aurora/docs/design-assets/2026-10-03-agent-history-mockup.html:588) schedules closure on pointer leave without checking retained focus; blur likewise ignores hover on the trigger. [511–513](/home/john/aurora/docs/design-assets/2026-10-03-agent-history-mockup.html:511) closes previews on every stream scroll. I reproduced the focus-plus-pointer-leave failure using the actual handlers in an isolated, in-memory harness. | A keyboard-focused preview disappears when the pointer leaves, despite the focus trigger remaining active. The script therefore does not implement its stated persistence contract. The 300 ms timeout also provides no protected path across the 8–10 px gap for a slow pointer. | Close only after **all** relevant hover/focus conditions cease, except explicit dismissal or invalidated content. Give focused previews precedence over incidental hover elsewhere. Provide a contiguous hover corridor; distinguish suppressing new previews during scrolling from dismissing an existing focused preview. |
| **R5-07 — Required tombstone facts lack a valid citation target** | **P2** | [Spec:694–704](/home/john/aurora/docs/superpowers/specs/2026-10-03-agent-history-design.md:694) requires ending and carried-forward facts, with entry-key citations for every factual sentence. Tombstone notes are separate inputs at [774–780](/home/john/aurora/docs/superpowers/specs/2026-10-03-agent-history-design.md:774); validation accepts keys from the life’s entry manifest at [716–723](/home/john/aurora/docs/superpowers/specs/2026-10-03-agent-history-design.md:716). | A harness ending or tombstone-only note cannot be accurately supported by a transcript entry. The worker must reject an otherwise valid summary or attach a citation that does not support the fact. | Add typed, immutable tombstone citations with label, revision and content digest. Include them in source manifests and validation, and make them open the exact recorded note. Keep entry citations for transcript evidence. |
| **R5-08 — The exhaustive action requirement can exceed the summary budget** | **P2** | [Spec:674–683](/home/john/aurora/docs/superpowers/specs/2026-10-03-agent-history-design.md:674) requires “each self-edit,” naming changed functions, alongside intentions, actions and obstacles. [701–702](/home/john/aurora/docs/superpowers/specs/2026-10-03-agent-history-design.md:701) caps that paragraph at 120 words and the complete summary at 220. | A large life with many edits cannot meet both requirements. Retrying the model once cannot solve an impossible output contract; valid lives may consistently receive no summary. | Define an explicit compression hierarchy: group repeated edits, summarize the principal changes and cite a complete action ledger when detail is omitted. Distinguish editorial compression from incomplete source coverage. Test a life with dozens of distinct edits. |
| **R5-09 — Creation-time generation does not establish complete closing inputs or recovery** | **P2** | [Spec:732–748](/home/john/aurora/docs/superpowers/specs/2026-10-03-agent-history-design.md:732) enqueues immediately on observing a tombstone and limits regeneration to boundary changes or removed segments. Inputs use the closing revision at [774](/home/john/aurora/docs/superpowers/specs/2026-10-03-agent-history-design.md:774). Failed jobs retain no summary under [859](/home/john/aurora/docs/superpowers/specs/2026-10-03-agent-history-design.md:859). | If the tombstone is indexed before the final transcript data or archive backfill, a summary can omit decisive evidence without a specified regeneration trigger when that evidence arrives. Recovery from exhausted retries or a resumed budget is also unspecified; viewing correctly cannot repair it. | Establish a closing-input readiness rule and regenerate on changes to the life’s actual source digest, including added evidence. Define durable job deduplication, restart recovery and operator-side retry/resume. Explicitly suppress current summaries when a boundary change makes a life open again. Keep all generation independent of page reads. |
| **R5-10 — Overview does not show which summaries are partial or stale** | **P3** | [Spec:815–839](/home/john/aurora/docs/superpowers/specs/2026-10-03-agent-history-design.md:815) requires coverage and freshness for readable summaries, including simultaneous partial/older/failed states. The [mockup:374–387](/home/john/aurora/docs/design-assets/2026-10-03-agent-history-mockup.html:374) shows aggregate qualifiers, but individual life cards have no version, coverage, freshness or details affordance. | In the supplied Overview screenshot, the operator knows that some summaries are partial or older but cannot identify them before relying on a card’s accomplishment claim. | Add a compact metadata line and source-details affordance to each summary card. Show at least one partial or older card in the visual handoff. |

For R5-06, the governing requirement is persistence until hover/focus is removed, dismissal occurs, or the information becomes invalid. [W3C SC 1.4.13](https://www.w3.org/WAI/WCAG22/Understanding/content-on-hover-or-focus.html) supports that assessment. Text-only `role="tooltip"` content described by its trigger is a suitable starting point; controls should remain in the inspector, consistent with the [APG tooltip pattern](https://www.w3.org/WAI/ARIA/apg/patterns/tooltip/).

## What to preserve

- **The reading model.** Continuous chronological blocks and a following navigator reduce repeated selection work. Scroll-driven selection is sound once all position types and restoration precedence are defined.
- **The reference layouts.** Two lanes at 1920 and stacked content at 1440 preserve readable prose and coherent turn grouping. Tool chips keep evidence available without overwhelming the stream.
- **Immutable detour origins.** Nested Return contexts, revision-pinned evidence and explicit Overview acceptance remain valuable. The defect is their interaction with restored stream position, not their underlying identity model.
- **The accomplishment discipline.** Separate demonstrated results from agent claims; retain the syntax-only interpretation of validation, structural validation, bounded retries and preservation of previous usable versions.
- **Creation-time generation.** A long-lived worker, stored summaries and read-only page requests are the right separation.
- **Containment.** The proposed index, cache and summary store remain operator-side, outside containers and volumes; model calls avoid recorder sockets. Nothing in the reviewed design intentionally places derived content where the agent can read it. See [spec:1133–1147](/home/john/aurora/docs/superpowers/specs/2026-10-03-agent-history-design.md:1133).

## Confidence

**High** for R5-01–03, R5-05–08 and R5-10: direct specification conflicts, visible omissions or inspected script behavior. **Moderate** for R5-04 and R5-09’s operational consequences: the missing contracts are clear, but no production implementation or live corpus was evaluated.

## Risk

**Correction risk: Low to Medium; readily reversible at design stage.** Position and virtualization corrections need coordinated state handling. The greatest risks if unresolved are opening the wrong pinned evidence, losing reading/focus position and presenting a permanently incomplete summary.

## Information gaps

No live archive measurements, browser/screen-reader trials or generated-summary evaluation were available. The mockup does not establish working tree keyboard navigation, history restoration, virtualization or worker lifecycle behavior.

## Caveats

This is design review, not implementation or WCAG conformance acceptance. The preview reproduction exercised extracted handlers, not a browser accessibility stack. Mockup content was treated as illustrative, and the closed revision-4 data-model findings were not reopened.

Before acceptance, exercise mixed pointer/keyboard previews; cross-life tab and Return sequences; pins retained through scrolling and eviction; long-field layout changes; and tombstone-before-transcript indexing. Desktop zoom remains in scope; mobile support does not.
## Response (Claude)

All ten findings were checked against the specification and the mockup's script. All ten are genuine. Revision 5
was corrected in place (the corrections have not been re-reviewed).

| Finding | Correction |
| --- | --- |
| R5-01 position types | Four reading-position types (life start, turn or attempt, standalone entry, life end), each with its header text and link form; gap and between-row rules; explicit selection lasts until the reading line leaves it; a navigator life row resumes the remembered position, Next/Previous life go to start blocks. |
| R5-02 mode-tab precedence | Returning to Turns after Overview changed the current life places the stream at that life's remembered position before scroll tracking resumes; the old viewport is restored only otherwise. Acceptance case added. |
| R5-03 pin identity | A pin carries its own host, revision, entry key, item and field page, independent of the reading position; links serialise it in full; the inspector names the pin's origin and offers Bring to reading line; pin history is per inspector session. |
| R5-04 eviction and layout | Limits for every node type and for loaded text; loading triggered from viewport edges; a reading anchor restored after every layout change; stale spacer heights; the anchored, focused and opener elements are never evicted, with remount-before-focus. |
| R5-05 filters | A Filters section defines matching and rendering per filter (stream filters render entry blocks), skipped-item rows, an excluded current position kept as a labelled row, and explicit destinations labelled Outside current filter. |
| R5-06 preview persistence | The spec now states the all-conditions close rule, focus precedence, a gap-free hover corridor and focus-held previews that survive and follow scrolling. The mockup script was rewritten to match; a headless check confirmed focus + pointer leave keeps the preview, scroll keeps a focus-held preview, pointer travel into the preview keeps it, leaving both closes it, and Escape dismisses. |
| R5-07 tombstone citations | Typed citations: entry, tombstone (label, revision, digest) and ledger, all in the source manifest and validated; the mockup cites endings as Tombstone. |
| R5-08 summary budget | At most four principal actions with grouping, and a deterministic, non-AI action ledger per life that summaries cite when they compress; compression never sets Partial inputs. Acceptance case with dozens of edits. |
| R5-09 creation-time completeness | A readiness rule before enqueueing, regeneration on any change to the life's source digest, withdrawal when a life is reopened, and durable deduplicated jobs with restart recovery, backoff and operator retry/resume. |
| R5-10 per-card metadata | Overview cards and start blocks carry version, written time, coverage, freshness and Summary details; the mockup shows a partial, older card using the unclear accomplishment form. |

## Layout refinement after approval (Claude)

The operator approved revision 5 and asked for tool calls to sit beside the output as a vertical list, using
the spare width. The action list is now its own lane at stream widths of 1,540 px and over (reasoning ≤ 68ch |
output ≤ 52ch | actions 300–720 px), sits under the output from 1,240 px, and stacks below that. Each call is a
two-line action row: position, tool, key argument and markers, then a one-line result (first observed turn
and first line of the result, or the pairing state). Previews open to the left of the list in the three-lane
layout. The previous chip wording was replaced throughout the specification. This refinement has not been
reviewed by Astra.
