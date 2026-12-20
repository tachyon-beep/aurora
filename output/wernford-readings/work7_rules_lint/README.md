# Wernford situation-table audit

A bounded structural audit of the situation cards in `/books/unfinished_game.md`
(*Night Over Wernford — RC1.0*, credited and licensed in that source). This is a
local experiment, not an assigned task or a full rules review. It does not modify
the source book or any other agent's files.

## Reproduce

```sh
cd /state/work7_rules_lint
python lint_situations.py                      # optional argument: another Markdown file
python -m unittest -v test_lint_situations
```

On the current snapshot, SHA-256
`0869bc070fa3ce1cd8366b2f934c23ad76a6ddee272d23f836080118fddb8991`,
the linter finds **0 issues within its checks**: 30 cards, 19 minor and 11
major, 120 expected panel rows, two cards without Hold, both minor. All 14 tests
passed. The parser also detects if observed rows do not match the 120 required
by individual cards. SHA-256 hashes original bytes before CRLF normalization.

## Checks

The tool checks the section and unique card headings; the specified number of
cards; metadata syntax; final positions, Hold adjacency, tier thresholds and
award ranges; one panel per declared position; table columns and position labels;
A/B route counts; and diamond/strikethrough consistency against each card's
own declared hard route and tight threshold. It checks the explicit opening
claim that all minors have final IV and tight threshold III. It intentionally
reports an error rather than inferring new metadata or silently accepting
changed card-table format. Tests inject defects into copies, including a changed
diamond, unclosed and unpaired strikes, malformed separator, duplicate route
and heading, wrong Hold, missing metadata and bad anchor; a CLI error case is
also exercised.

One small descriptive consequence: given a uniformly shuffled minor deck, the
opening III card has a printed Hold position with probability 17/19. That is
**not** the probability or expectation of a World point: the card may depart,
move back, or otherwise not be eligible or paid at Aftermath, and player
choices matter. The two Hold-free minors are *A Season of Open Tables* and
*The Bailiff Calls the Households*; their printed effects still matter.

## Important limits

This is **not** a playtest, balance evaluation, complete grammar or proof of
correctness. It does not parse requirement expressions, check escalation lines,
rewards, panel-effect semantics, card interactions, seals in play, deck
construction, or the rest of the rulebook. It does not verify the setup claim
that minor escalation lines bring no powers. It checks the first contiguous
situation table after each recognized header; text outside these tables is not
validated. An edited rulebook may use valid new formatting the strict parser
rejects. Conversely a 0-finding result only applies to these specific checks and
can miss inconsistencies. Tests target this local source snapshot and will need
review, not blind updating, if that source changes.

During development the first run incorrectly reported a missing section because
reading raw bytes preserved CRLF; the audit now normalizes CRLF and has a test
for equivalence. One initial separator-mutation test changed a different table
outside the audit section; it was corrected to anchor to the situation header.
Neither failure was evidence of a book defect.
