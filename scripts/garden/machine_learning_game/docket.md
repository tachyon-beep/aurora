# Docket card engine reference rules

*Machine Learning - Game Reference Library · shared card engine · neutral rules · serial 0002 · version 0002.20261212T0423Z*

These are the rules of the shared card engine with no setting attached. They name no place, person, period or story, and they assume nothing about what the problems, pieces or capabilities stand for. A game is these rules plus one setting: it gives every term its own words, supplies its cards as data, and tells its story over the top. Section 0 opens with the four layers every printed word falls into: invariants, fixed values, card data and presentation (LY-01).

The engine is called **Docket**. These rules also call it "the card engine".

## 0. Layers, authority and how to read these rules

**LY-01 Four layers.** Every word a game prints sits in exactly one of four layers. The first two belong to the engine; the last two belong to the game.

| Layer | What it holds | Who owns it | Can a card make an exception? |
|---|---|---|---|
| 1. **Invariants** | The short closed list in LY-02: the rules that make a game a Docket game | The engine's owner | Never. A card printed against one is misprinted (LY-02) |
| 2. **Fixed values** | Every other number and procedure in sections 1 to 15. Appendix B registers every number | The engine's owner | Yes, for that card only, while its text is being applied (LY-05) |
| 3. **Card data** | The records a game supplies under GD-03, including each card's text | The game, within its pairing | Not applicable: this is the card |
| 4. **Presentation** | Names for every term, card titles, art, story, route labels, faction names and category codes | The game | Not applicable: it gives no rule (LY-07) |

A game fills layers 3 and 4. It changes layers 1 and 2 only through an engine change (GD-04).

**LY-02 Invariants.** No card text may override these rules:

1. two roles, either of which may concede the match (OB-01);
2. owner and controller (OB-08);
3. what is public and what is private (OB-09), and that a revealed identity stays revealed (HI-02, HI-04). A card may reveal or show private information as its effect; no card makes public information private or hides a revealed identity again;
4. six capabilities, levels 1 to 3, and at most three clauses in a route (RQ-01 to RQ-03);
5. no effect counts signature-tagged problems or pieces (PR-14);
6. no forced advance (MV-04);
7. the order of the steps of an attempt (CH-02) and of settlement (ST-01). A card may add an effect at a step, or end the attempt or the operation there as Prevent, Negate and Withdraw do; it never reorders the steps or repeats one;
8. points are recorded when they arise and are never spent or lost, and victory is checked only at settlement step 7: the game ends when either score reaches 10 or after the tenth cycle (ST-02). A card may award points of its own (ST-03);
9. the finale's protections (FN-06);
10. Sure (PK-11), and that every prologue has exactly one Sure opener (PL-05).

A card printed against an invariant is misprinted. Apply it without the part that breaks the invariant; the rule stands, and the game corrects its data (LY-09). A card that truly needs to break one is an engine change (GD-04).

**LY-03 Fixed values.** Every number and procedure in sections 1 to 15 that LY-02 does not list is a fixed value. [Appendix B](#appendix-b-constants-register) registers every number these rules fix, each with its rule and a stable `CODE` name, and marks the numbers that belong to an invariant. The procedures are the rules themselves. A card may make an exception to a fixed value for itself (LY-05). A game may not change a fixed value for all its cards: that is an engine change (GD-04). Where the register and a rule differ, the rule decides and the register is corrected.

**LY-04 Card data.** A game supplies its card data under GD-03, within the bounds stated there. Within its pairing, its card data is authoritative for what each card says (AU-01).

**LY-05 Exceptions stay on the card.** A card does exactly what its text says (AU-06). Where its text contradicts a fixed value or procedure, the card wins, but only while its own text is being applied, and only against the rule it names or necessarily contradicts. It changes no other card and no later procedure. A global panel effect is card text whose scope is "while this panel is current, for both roles" (PR-09). For example, a Plan whose Rerun (PK-07) returns it as a prepared Plan when its owner already has three prepared returns anyway, because its own text says so. From then on it counts toward the limit as usual (PP-05): its owner cannot prepare another Plan until it has fewer than three.

**LY-06 Keywords are shorthand.** The engine's keywords are defined in these rules. A game may define its own keyword only as shorthand for card text: its definition must read correctly if printed in full on every card that bears it. A keyword that would add a rule no single card could state is an engine change (GD-04). A game's keyword definitions are card data.

**LY-07 Presentation gives no rule.** A game may rename any term (AU-02). A card's title, art and story explain its result but never add an actor, method, condition or permission. Route labels (PR-05), faction names (PR-12), category codes (PR-13) and the signature tag word (PR-14) give no rule of their own. A word on a card that these rules do not define gives no rule unless another card names it (PK-10).

**LY-08 Variants are table options.** The players choose any variant (section 15) together before setup. A game may recommend a variant, for example the easy difficulty mode for a first game, but may not require or forbid one. A game's card data is the same under every variant, apart from variant text a variant lets it print (VA-01). A game that needs a variant always on proposes it as core (GD-04).

**LY-09 Card-data corrections version the game.** A mistake in a game's card data, including a card printed against an invariant, is corrected by that game as a new version of the game. It is not an engine erratum and does not move the engine's version. An erratum under AU-03 fixes these rules or a conforming book's statement of them.

**AU-01 Authority.** Duplication is permitted, but authority is never in doubt. For mechanics the order is:

1. the **formal specification** of a serial, where one exists;
2. **these rules**, at a stated serial;
3. a **game book**, only for its own pairing of one engine serial and one setting (lore) serial, and only through those two parents.

A game book may repeat these rules in its own words, and is encouraged to. It is never authoritative on its own: where its wording and these rules differ on a mechanic, these rules decide, and the book is corrected at its next revision. The setting bible, at its stated serial, is the parent for setting in the same way. Within its pairing, a game's card data (its problems, decks and profiles) is authoritative for what each card says. Neither serial 0001 nor serial 0002 has a formal specification yet, so these rules are the highest authority until one is written (SERIALS.md).

**AU-02 Language is free, meaning is fixed.** A game may rename any term here. Renaming never changes the rule. Each term has a stable engine reference in `CODE` style; tools and logs use that reference. [Appendix A](#appendix-a-engine-references) lists the references. Each game keeps its own words for them in its conformance record.

**AU-03 Serials, versions and conformance.** A **serial** (0001, 0002 and so on) is a formal release of these rules, cut deliberately. Between releases, each published change to the text is a **version** of the current serial, named by its UTC time stamp (for example 0001.20261128T1103Z). Both are listed in [SERIALS.md](SERIALS.md). A game's rules conform to a serial when they have been reconciled with it rule for rule; the game's conformance record names the serial and maps its terms. A game whose rules have not been reconciled with a tracked version has no serial. Differences a game must still adopt are listed in [FLOW-BACK.md](FLOW-BACK.md). **Errata.** Testing and formal verification will find places where these rules and a conforming game book disagree because one of them is misworded. Such a fix restores the reconciled meaning and changes no mechanic, so it is a new version of the current serial, never a new serial. It is applied to these rules and to every affected conforming book in the same change, and each conformance record moves its pin to the new version. A fix that would change a mechanic is an engine change (GD-04), not an erratum. A correction to a game's card data is not an erratum either (LY-09).

**AU-04 Core and variants.** Section 0 sorts every rule into a layer (LY-01). Sections 1 to 14 are the core and apply to every game, including the finale (section 13) and the prologue (section 14). Section 15 lists optional variants, which are table options (LY-08). Section 16 marks what is fixed engine and what is game data, and how the engine changes. Appendix B registers every fixed number.

**AU-05 Rule identifiers.** Each rule has an identifier such as `CH-05`. Identifiers are stable across drafts so that formal models, tests and rulings can cite them. A withdrawn rule keeps its number, marked withdrawn.

**AU-06 Reading card text.** A card does exactly what its text says, at the time and price it states, and nothing else. Where a card and these rules conflict, the card wins for that card only, and only within LY-02 and LY-05. Its title, art and story give no rule (LY-07).

## 1. Roles, components and places

**OB-01 Two roles.** The game is for two players. The **Solver** has a small fixed roster of named members and tries to finish problems cleanly. The **Setter** controls everything else on the board: it chooses which problems arrive, stations pieces at them and spends responses to make each attempt harder. Both roles score points. Either player may concede the whole match at any time, and the other then wins.

**OB-02 Components.** A game supplies:

- a **problem pool**: the problem cards, each with a track of panels;
- two **draw decks**, one per role, of Plans, tools, powers and attachments;
- the Solver's **members**, who start in play;
- **reference profiles** for the pieces made as tokens: specialists, helpers, holdings and token-only powers;
- markers for positions, effort, Fatigue, uses, Strain, Drives, preparation, intel, seals, hold flags and scores. Token supply is unlimited.

**OB-03 Places.**

| Place | What it holds | Who sees it |
|---|---|---|
| The **board** | The live problems in one row, in creation order (OB-07), each with its zone | Both |
| A **zone** | One live problem and what is assigned to it: at most one Setter power, at most one Setter holding, at most four support pieces (specialists and Setter helpers together), its attachments, prepared Plans placed there, Solver intel (0–2) and seal markers | Both, except hidden identities |
| The **queue** | Problems waiting to enter, in a public order | Both |
| **Set aside** | Problems dealt out of this game at setup | Nobody; they take no part |
| The **finale row** | Finale problems (section 13) | Both |
| The **base** | The Solver's members at rest, deployed tools, up to four Solver holdings and up to three waiting Solver helpers | Both |
| The **reserve** | Setter powers, specialists and permanent holdings that are in play but not assigned to a zone | Both |
| **Hands** | Each role's cards in hand | Owner only, except a reclaimed Plan of known identity (PP-06); hand sizes are public |
| **Decks** | Each role's draw deck | Nobody; order is private |
| **Discard piles** | Each role's discarded cards | Both |
| The **resolved pile** | Departed problems with their reason for leaving | Both |

Members who visit a problem during the operation (the **party**) and the items they carry take up none of a zone's places.

**OB-04 Permanents, Plans and records.** A **permanent** stays in play until something removes it: problems, members, powers, specialists, helpers, tools, holdings and attachments. A **Plan** is a card used for its effect and then discarded; it remains a Plan while prepared and is never a permanent. **Records** are counts and markers: Supplies, effort, responses, ticks, intel, seals, hold flags, Strain, Fatigue, use marks and scores.

**OB-05 Cards and tokens.** A permanent is either a card (from a deck or from setup) or a token made from a reference profile. A card and a token of the same type follow the same rules. A token is never in a hand, deck or discard pile; when it leaves play it stops existing and its marker can be reused. A card that leaves play goes to its owner's discard pile unless a rule names another place. Departed problems go to the resolved pile.

**OB-06 Figures.** A **figure** is a member, power, specialist or helper.

| Figure | Solver | Setter |
|---|---|---|
| Member | Starts in play at the base. Has printed effort and capabilities. Can lead, assist and spend effort. No anchor. A game may name one member its lead figure; it is still a member | None |
| Power (`POWER`) | None | A card or token in a zone's one power slot. Strain, one local intervention per operation, one compulsory Drive, an anchor |
| Specialist | None | A token assigned to a zone or the reserve. A printed intervention and usually an anchor. No effort, capabilities, Strain or Drive |
| Helper | A token made at a Solver holding. Waits at the base, can be carried, contributes one capability | A token made at a Setter holding or by an arrival, bound to its problem. Raises one clause |

Only figures with printed effort can gain or spend effort, lead, assist or join a party. A missing value (effort, Strain, anchor, capability) is absent, not zero, and sharing a figure type does not supply it.

**OB-07 Creation order.** Live problems sit in one row. A new problem enters at the right-hand end; when a problem departs, the rest close up to the left. Left to right is **creation order**. "Oldest first" means left to right. Simultaneous effects at different problems resolve in creation order unless a rule says otherwise.

**OB-08 Owner and controller.** The owner of a permanent is the role whose deck, setup or effect supplied it. Its controller is the role that uses it. No rule in the core changes either. Targeting a piece changes neither, and gives no permission to use its abilities or resources. Each role pays its own costs unless an effect says otherwise.

**OB-09 Public and private information.** Public: all rules, card definitions and both deck lists; the queue order; every problem's position, seals and hold flag; whether the Setter has Steered this preparation phase; the base; every face-up permanent; the type, zone, markers and attachments of every face-down one; each prepared Plan's owner, location, marker number and the amount paid for it; entry sources, payments and every choice except a hidden identity and a secret choice (CM-01, DR-03, PL-02) not yet revealed; all records and scores; discards; hand sizes; the resolved pile. Private: deck order; the cards in each hand, except a reclaimed Plan of known identity, which is public (PP-06); the identity of a face-down figure; the identity of a prepared Plan not yet revealed; the Setter's prologue choice (PL-02), until it is revealed; the excess each role chooses to discard (CM-01) and each role's recovery destinations (DR-03), until both reveal together. A paid amount may narrow what a hidden thing could be. That is not a reveal.

**OB-10 The live count.** The board is built to hold a set number of live problems, the **live count**. The core live count is four. The difficulty modes (VA-02) set it to three for a teaching game or five for a harder one, named from the Solver's side. The opening deal (SU-02), refill (RF-01) and the bump (ST-01 step 6) work to the live count. Introduce (PP-14) and the finale backstop (FN-05) can take the board above it until the next bump.

## 2. Problems

**PR-01 Problems.** A problem is a job the Solver may take on. It is **live** from the moment it enters the board until it departs. A live problem has a zone (OB-03).

**PR-02 Tier.** Each problem is **minor** or **major**. Tier controls opening-deal eligibility (SU-02) and nothing else unless a card names it.

**PR-03 The track.** A problem has positions I, II, III and so on to its printed **final position**. It has one **panel** per position. Only the current position's panel applies. Panels never stack, and moving a problem never replays a panel's effect. A later panel need not be harder.

**PR-04 Stages and routes.** Each panel gives three **stages**, always worked in order: **Approach**, then **Undertaking**, then **Securing**. Each stage normally prints two **routes**, A and B. A finale prints one route per stage. A route is a list of one to three **clauses**, each a capability at a level from 1 to 3 (section 3).

**PR-05 Route labels.** A game may print a few words beside each route to say what that route is in the story. The words belong to the route letter and do not change as the position changes. They change no requirement (LY-07).

**PR-06 Narrowing.** Each problem prints the position from which it is **narrowed** and marks one route per stage as that stage's **hard route**. At and beyond that position, only the hard route of each stage may be declared, unless a seal decides otherwise (PP-19). Before it, both routes are open. A route already declared for an attempt stays declared if it closes during the attempt; its requirements are always read from the current panel.

**PR-07 Awards.** Each problem prints a **Secure award** (points to the Solver for a clean finish, 0–3) and a **conclusion award** (points to the Setter when it concludes, 0–3).

**PR-08 Hold mark (`HOLD`).** A problem may print a **hold mark** at one position, or "hold: none". A problem with a hold mark must have a conclusion award of at least 1. When the problem enters play, put a **hold flag** on it, unflipped. Hold income (ST-01 steps 4 and 5) pays the Setter 1 point and flips the flag; a flipped flag never pays again. Conclusion pays the Setter the printed conclusion award, less 1 if the flag is flipped. The flag leaves with the problem.

**PR-09 Panel effects.** A panel may print an effect. A **local** effect reads only that problem. A **global** effect applies to both roles wherever the affected action is taken. Some panel effects resolve at a named settlement step (for example, a once-per-problem Supply gain at ST-01 step 4).

**PR-10 Arrivals.** Each problem prints an **arrival line**: what enters its zone, free, when it reaches each listed position. Arrivals are not panel effects. Section 11 gives the timing.

**PR-11 Rewards.** A problem may print a holding reward for one outcome: a Solver holding if Secured, or a Setter holding if it concludes. Section 8 and ST-01 step 3 give how they are gained.

**PR-12 Faction (`HOME`).** Every problem, Setter piece and holding belongs to one **faction** from the game's list. A faction has no rule of its own. A "Home: …" clause on a piece applies only at a problem of that piece's faction. A Solver card that uses Home names the faction.

**PR-13 Category codes.** A problem may print category codes (a sector and a detail). They give no rule unless a card names them (LY-07).

**PR-14 Signature tag (`SIGNATURE_TAG`).** A game names one word as the mark of the Setter's own presence. A problem may print "*tag* from *position*" in its header. The problem has the tag while it is at or past that position. "At a *tag* problem, …" applies only there. A piece or Plan printed with the tag gains no rule from it. No effect may count tagged problems or pieces, because the Setter controls what is on the board. The finale trigger (FN-02) reads the printed mark at any position.

**PR-15 Due.** A live problem at its final position is **due**. A due problem concludes at settlement unless it was the operation's target and was Secured or Salvaged. A problem moved back below final before settlement capture is no longer due.

## 3. Requirements

**RQ-01 Capabilities.** The game names six capabilities. A capability matches only itself. Levels run from 1 to 3.

**RQ-02 Clauses.** A route's clauses are distinct capabilities joined by AND. Every clause must be met in one attempt to clear the stage cleanly. Several demands for the same capability combine into one clause, capped at 3. No route ever has more than three clauses.

**RQ-03 Modifiers.** An **add** may raise an existing clause or create a missing one, within RQ-02. A **raise** needs an existing clause. Any increase must actually change the requirement: a modifier that would create a fourth clause, or raise a clause already at 3, is illegal and cannot be chosen. A card may instead **replace** a clause, **exchange** two clauses' levels, or lower one while raising another; it says how it rereads (RQ-05).

**RQ-04 What the levels mean.** Level 1 is met by any one ordinary source. Level 2 is a member's speciality at its best unaided. Level 3 needs a member plus something: a push (CH-08), a second source on the same clause, or a stronger item.

**RQ-05 Rereading changed requirements.** A break's rewind never changes the panel during an attempt (PC-08); a panel changes mid-attempt only through a printed effect. When a panel changes during an attempt, keep the declared route and all named targets and capabilities. Read the route afresh from the new panel. Apply each surviving modifier once to those fresh printed values, rechecking its named clauses and conditions against them. If they no longer qualify, that modifier does nothing on this read; it keeps its costs and use marks, gives no new choice and no refund. Never apply a modifier to its own earlier result. Never reallocate frozen sources. An instant Supply gain or loss already resolved neither reverses nor repeats.

## 4. Setup

Setup runs in this order: SU-01, then the prologue (section 14), then SU-02 to SU-08, then SU-09.

**SU-01 Roles.** Choose who is Solver and who is Setter. Then play the prologue (section 14) before step SU-02.

**SU-02 Deal the board.** Set the finale problems face up in the finale row (section 13). Shuffle only the minor problems and deal as many as the live count (OB-10) face up in a row, left to right, at positions **I, II, III, I, II** in that order, stopping when the row is full: I, II, III, I for the core four; I, II, III for three; all five for five. Shuffle every other problem in the pool together and deal thirteen face up in a row as the **queue**. Set the rest aside unseen; they take no part.

**SU-03 The seed power.** Put the game's seed power face up, at Strain 0 and unused, in the power slot of the second problem dealt.

**SU-04 Opening arrivals.** In deal order, give each problem every arrival from I through its starting position (PR-10). Put a hold flag on each problem that prints a hold mark (PR-08).

**SU-05 The Solver's start.** The Solver takes the game's starting holding at its base.

**SU-06 Free placements.** The Setter may place up to three specialists, free, across the opening problems, within each zone's room. It may repeat a profile. Specialists enter face up (HI-02). Unused placements are lost.

**SU-07 Resources.** Both scores start at 0. Each role takes 5 Supplies. Every member starts at the base with 0 available effort and no Fatigue. No seal, intel, preparation or reserve exists yet.

**SU-08 Draw.** Each role shuffles its deck and draws five cards privately. There is no mulligan. Drawing from an empty deck gives nothing. Discards are public and are never shuffled back into a deck.

**SU-09 Begin.** Apply the prologue's result (PL-04). Then begin cycle 1 with its refresh phase (RF-01).

## 5. The cycle

**CY-01 Phases.** A cycle has five phases in order: **Refresh**, **Preparation**, **Commitment**, **Operation**, **Settlement**. The game lasts at most ten cycles.

**CY-02 Who acts first.** The Setter acts first in the preparation phase of odd-numbered cycles and the Solver in even-numbered cycles.

### Refresh

**RF-01 Advance and refill.** In the first cycle, leave the opening board as it is. In every later cycle:

1. **Advance** every surviving problem one position, stopping at its final position.
2. **The finale** enters or is booked if this cycle requires it (FN-04, FN-05).
3. **Refill** toward the live count (OB-10) while the queue lasts. For each empty place, the Setter takes either of the first two problems in the queue, or the only one left. It may keep choosing the second. Choose the whole refill before resolving anything. A new problem enters at I, at the right-hand end, and does not advance this cycle.
4. **Arrivals.** Resolve the arrivals of every problem that advanced or entered, in creation order (PE-11).
5. **Recovery**, if due (DR-03).

**RF-02 Resets.** In every refresh phase, including the first:

- Clear every once-per-operation use mark, every Drive mark and the Setter's Steer allowance. End every Stun.
- Raise each member's available effort to 3. A Fatigued member gains none. A member who already has more keeps it. Then remove all Fatigue.
- Each role gains 3 Supplies (cap 12), draws one card and receives four preparation actions.

### Preparation

**PP-01 Taking turns.** Starting with the role named in CY-02, the roles alternate turns. On a turn, a role either takes one action (spending one preparation action and paying the action's full cost, and completing it before the other role acts) or passes. A pass is free and is not final. A role with no actions left must pass. When the two roles pass one after the other, the phase ends and unused actions are lost. There are no intervention or Reply windows in this phase; compulsory Drives still resolve as their events happen (PC-07).

**PP-02 Intel before Solver turns.** Before each of its turns, including one where it passes, the Solver may spend intel to reveal (HI-05).

**PP-03 Effort spent now stays spent.** Effort spent in this phase is not restored before the operation; only Rest restores it.

Actions for either role:

**PP-04 Gain or draw.** Gain 2 Supplies, or draw one card. A global panel effect may change the amount.

**PP-05 Prepare.** Pay the price of an operation-window Plan in hand (one whose window is an intervention or a Reply) and place it face down at a live problem with a numbered marker. Its owner, location, marker and amount paid are public. A role may have at most three prepared Plans at once, counting unbound ones and not counting one that is currently resolving. Preparing is not invoking. Plans that say they cannot be prepared, and immediate Plans, cannot be prepared. A Solver Plan prepared at one problem can be invoked only there.

**PP-06 Reclaim.** Return one of your prepared Plans, placed or unbound, to your hand. Its prepayment ends with no refund. If its identity is known, keep it face up beside your hand; it counts toward your hand.

**PP-07 Immediate Plan.** Play an immediate Plan from hand: declare its targets and check that it can be paid and has room, pay, carry out its choices and discard it. Immediate Plans are never invoked, never prepared, never used in the operation, and never send a key event (CH-11).

**PP-08 Deploy.** Pay for a tool (to the base), a power (into an empty power slot at a live problem, at Strain 0 and unused) or an attachment (onto a legal host chosen before payment). A power card may replace its own token copy in the same slot at the ordinary cost, keeping face, state and attachments; this neither readies it nor grants another use. Starting members cannot be deployed.

**PP-09 Hire (`HIRE`).** Pay one of your active holdings' listed price to make its named helper: a Setter helper in that holding's zone, bound to that problem; a Solver helper at the base. Check room first (four support places in a zone; three waiting helpers at the base). A holding in the reserve has no abilities and cannot be used. A helper whose profile offers a choice fixed at hiring has that choice marked now.

Solver actions:

**PP-10 Scout.** Spend 1 effort from any member to gain 1 intel at a named live problem (cap 2 per problem), or to reveal one face-down figure or prepared Plan there. Choose an available mode. Procedure: HI-06.

**PP-11 Rest.** Pay 1 Supply and restore 1 effort to one member, up to 3.

**PP-12 Disperse (`DISPERSE`).** Pay 3 Supplies and 1 effort from any member. Remove one Setter specialist, helper or attachment anywhere, including the reserve. A face-down figure is revealed as it goes. Removing an attachment leaves its host. This is not a challenge.

Setter actions:

**PP-13 Steer.** Once per preparation phase across the whole board, pay 1 Supply and Rewind (MV-02) one live problem above I. Prices use the state before movement.

**PP-14 Introduce.** Pay 1 Supply. Take one of the first two problems in the queue (the queue must not be empty) and bring it in at I. Resolve its arrivals at once. The board may briefly hold more problems than the live count. A finale is never in the queue and cannot be introduced.

**PP-15 Relocate.** Pay the move price (2 for any power; a specialist's is printed) to transfer it from a live zone or the reserve to another live zone with room. It keeps face, Strain, marks and attachments. Earlier events are not replayed. Setter helpers are bound and cannot relocate.

**PP-16 Contain.** Pay 1 Supply. Reduce one power's positive Strain by up to 2, even in the reserve. A power below 3 is unbroken again; its use and Drive marks are not reset. Containing does not reveal it.

**PP-17 Demobilize (`DEMOBILIZE`).** Pay 1 Supply. Remove one of your powers at Strain 0, even in the reserve. A face-down power is revealed as it goes.

**PP-18 Recruit (`RECRUIT`).** Pay 2 Supplies to create any specialist profile at a live problem whose zone holds a Setter holding and has a free support place. Choose the profile now. It enters face up and unused. Never into the reserve.

**PP-19 Seal.** No Supply cost. Choose one live problem, one stage and one route, A or B, of that stage. The stage's other route must be open at the current position. At most one seal per stage. From now on the sealed route is closed at every position and the other route stays open at every position, even when narrowed. Seals change no award. Seals survive every movement and break and leave with the problem. Sealing is not an invocation and fires no Drive. A stage with only one route cannot be sealed.

**PP-20 Nothing else moves.** Apart from Relocate, summoning (PE-12), recovery and printed effects, powers and specialists do not move. No core rule removes a tool, returns a discarded Plan to hand or grants an extra action.

### Commitment

**CM-01 Discard to seven.** Each role with more than seven cards in hand secretly chooses the excess, and both discard together.

**CM-02 Intel.** The Solver may spend intel to reveal (HI-05).

**CM-03 Commit or decline.** The Solver either declines or commits. To commit, it names:

- one live problem as the **target**;
- a **party** of one to three members with available effort;
- up to two **carried items**, in any mix of deployed tools and waiting Solver helpers.

The target, party and kit are fixed for the operation. Everyone else stays at the base. If no member has effort or no problem is live, the Solver must decline.

**CM-04 Committing is an event.** Commitment is an event at the target. A power there whose Drive watches for commitment there takes its Drive now (PC-07).

**CM-05 Responses.** The Setter receives three responses, even if the Solver declined.

**CM-06 Declining.** A declined operation goes straight to settlement, with no Fatigue and no overrun. The responses still expire at settlement.

### Operation

**OP-01 Ticks.** The Solver has six **ticks**. Each operation action spends one tick, plus any listed cost. On each tick the Solver must choose an action; there is no general pass. The job starts at Approach.

**OP-02 Operation actions.**

| Action | What it does | Setter intervention | Solver Reply |
|---|---|---|---|
| **Challenge** (`CHALLENGE`) | Attempt the current stage: name an open route and a committed leader with effort. Resolve under section 6 | At most one | At most one |
| **Work an anchor** | Name a face-up unbroken power or a face-up specialist with an anchor at the target, and a committed leader. Resolve under section 6 against the anchor's requirements. Only a clean match counts: it breaks the power in place at Strain 3, or removes the specialist. No stage clears; nothing can be conceded | At most one | At most one |
| **Scout** | Spend 1 effort from any member, including one at the base, to scout at the target (PP-10, HI-06) | None | At most one matching Reply, after declaring and before payment |
| **Withdraw** | One party member takes Fatigue. The operation ends at once. Scores nothing; points already recorded stay | None | None |

Withdraw is legal on any tick, including the sixth, and cannot be interrupted. A member at the base can only Scout.

**OP-03 Ending the operation.** Clearing Securing ends the operation at once, even on the sixth tick. It is a **Secure** if no clause was conceded in this operation and a **Salvage** if any was. Withdraw also ends it. If the sixth tick passes without a Secure, Salvage or Withdraw, the operation **overruns**: record 1 point for the Setter, give every party member Fatigue and remove every carried Solver helper. The target stays on the board. A Prevent or Negate on the sixth tick, or a failed attempt, Scout or anchor on it, still overruns if stages remain.

**OP-04 After the operation.** Surviving party members and kit return to the base. Each new operation starts again at Approach; no stage cleared in an earlier operation carries over. A withdrawn or overrun target that is due still concludes at settlement.

**OP-05 Levels of ending.** An attempt ends by clearing, failing, Prevent or Negate. The operation then ends by Secure, Salvage, Withdraw or overrun. A problem departs by Secure, Salvage, conclusion or bump. Each is a separate question.

### Settlement

**ST-01 Order.** Resolve every step in every cycle, even after a decline. There are no intervention or Reply windows. Captures use the state at that moment.

1. **Expire responses.** Clear all unspent Setter responses.
2. **Capture.** Capture the target's outcome if it was Secured or Salvaged. Capture every live problem at its final position as concluding, except a Secured or Salvaged target. Fix every award and reward from the state now, before anything moves.
3. **Departures and awards.**
   - A Secured target: record its Secure award, and the Solver gains its Secure reward (section 8). It departs (DR-01) with the Secure cleanup.
   - A Salvaged target records nothing and departs. Its conceded points were recorded at the time.
   - Each concluding problem is due its conclusion award, less 1 if its hold flag is flipped (PR-08): note the amount for step 5, which pays it. It departs.
   - After all these departures, the Setter gains any concluding problems' Setter rewards, in the order it chooses, each into a surviving zone with an empty holding slot, or the reserve if none.
4. **Hold.** For each remaining live problem at or past its hold mark whose hold flag is unflipped, list 1 point for payment at step 5. Then resolve any panel effects printed for this step.
5. **Pay income.** Pay every listed conclusion and hold to the Setter in full, and flip the hold flag of each problem paid for a hold. Income has no cap.
6. **Bump.** If more problems remain live than the live count (OB-10), the Setter chooses exactly the excess and they depart together (DR-01). A bump gives no points or rewards and does not undo anything already recorded or paid. A finale cannot be bumped.
7. **Check victory** (ST-02). If the game ends, stop.
8. **Advance the cycle.**

**ST-02 Scoring and victory.** Points are recorded on the score track the moment they arise, and are never spent or lost. Victory is checked only at settlement step 7. If either score is 10 or more, or this was the tenth cycle's settlement, the game ends: the higher score wins and equal scores draw.

**ST-03 Points at a glance.**

| Event | Points | When recorded |
|---|---|---|
| Secure | Solver: Secure award | Settlement step 3 |
| Conclusion | Setter: conclusion award, less 1 if the hold flag is flipped | Settlement step 5 |
| Hold income | Setter: 1, flipping the hold flag | Settlement step 5 |
| A conceded clause | Setter: 1 per clause | At once |
| Overrun | Setter: 1 | At once |
| A card's own point | As printed | As printed |

## 6. Challenges and anchors

**CH-01 One attempt.** A challenge is one attempt at the current stage. Working an anchor uses the same procedure with the anchor's printed requirements in place of the route. Each attempt has exactly one allocation of sources, frozen at step 5. In card text, "attempt" means a challenge or an anchor attempt, and "stage" means a challenge only. Every effect on an attempt ends when the attempt closes unless it states a longer duration.

**CH-02 The procedure.**

1. **Declare.** Spend a tick. Fix the route (or anchor) and reserve 1 effort from a committed leader who has it. The Solver may spend local intel to reveal now (HI-05), resolving any Drive after each reveal. A target power must be unbroken; a target figure must be face up.
2. **Setter intervention (optional).** The Setter may spend one response on one eligible intervention (CH-03), paying all its costs. Mark the source used when paid. Record the invocation and any key event, and resolve Drives at once. The effect is now **pending**. If the intervention gives the Solver a choice, the Solver makes it immediately after these events and before the Reply.
3. **Solver Reply (optional).** The Solver may invoke one eligible Reply (CH-04), even if the Setter passed. Check its legality and price, then pay and reveal it together; record the invocation, the Solver reveal and any key event, and resolve Drives; then resolve the Reply. There is no further response and no reply to a Reply.
4. **Apply effects.** Apply the pending effects that survived: modifiers (within RQ-02 and RQ-03), restrictions, suppression targets and Stuns already named. A surviving **Prevent** (`PREVENT`) releases the leader's reserved effort and ends the attempt here: no allocation, no concession, no key event from allocation.
5. **Allocate and pay together.** Choose and pay the whole package at once (CH-05 to CH-08) and freeze it. Move each allocated carried item from ready to used for this operation, even if the check fails or its contribution is suppressed. Then resolve commitment Drives. A surviving **Negate** (`NEGATE`) ends the attempt here: costs stand, and there is no key event from allocation and no concession.
6. **Key event.** If any committed member or carried item supplied the keyed capability, record one Solver key event, even if that contribution is suppressed (CH-11). Resolve Drives before applying any effect that acts on keyed contributions at this step.
7. **Check.** Read the current requirements (RQ-05) against the frozen sources. Suppressed contributions count zero. Apply any effect that makes a clause count as met, using the capability fixed at allocation. Then:
   - **Every clause met:** the stage clears (or, for an anchor, the power breaks in place at Strain 3 or the specialist is removed).
   - **Gaps remain on a stage:** the Solver either fails the attempt and stays on the stage, or **concedes** every gap: record 1 Setter point per missing clause, and the stage clears. Conceding once marks the operation **Salvaging**; clearing Securing while Salvaging is a Salvage.
   - **Gaps remain on an anchor:** the attempt fails. An anchor can never be conceded.

   **Close the attempt:** discard invoked Plans and remove consumed fleeting pieces (PK-06). Then resolve any rewind a break left waiting (PC-08; MV-02). This happens after every ending, including Prevent and Negate.

**CH-03 Interventions.** Each costs one response. Each must be legal against the declared action and route when invoked, and a modifier must change the requirement (RQ-03). Choose every target and capability at invocation. The Setter may choose one of:

- **Its local power**, if unbroken and unused this operation: pay 2 Supplies (safe), or 1 Supply and 1 Strain (overdrive, legal only at Strain 0 or 1). A face-down power is revealed as it is chosen, before payment. Unless its text narrows it, a power's intervention works on a stage or an anchor.
- **A local specialist**, if unused this operation: pay its printed price. A specialist intervenes only on a stage challenge at its own problem, within any narrower window it prints.
- **A local Setter helper**, if unused this operation: pay 1 Supply to raise one existing clause of the stage by 1 (more if potent). It cannot add a clause or affect an anchor.
- **A Plan prepared here**: invoke it for no further Supplies.
- **A Plan from hand**, at most once per operation: pay its price with Costly 1 (PK-02).

Pieces at other problems cannot intervene. No source is ever a free extra intervention.

**CH-04 Replies.** A Reply is a Solver Plan invoked at step 3, prepared at the target or played from hand at its price under current modifiers. The Solver pays no hand-play surcharge and has no per-operation hand-play limit.

- A **contribution** Reply needs at least one offered capability that matches the route, counting pending modifiers. Invoking it reserves the external slot (CH-06) for the whole attempt, even if the Solver chooses not to allocate it.
- A **satisfaction** Reply reserves the external slot and, at allocation, names one required clause that will count as met. If that capability is gone at the check, it meets nothing.
- A **cancellation** Reply needs an intervention to cancel. It stops the pending effect; the Setter's costs, uses and recorded events stand. It leaves the external slot free.

**CH-05 People.** At most two members are sources, both from the party: the **leader**, who always spends 1 effort (unless Prevented) and may contribute nothing; and at most one **assistant**, who spends 1 effort and must contribute a positive capability that matches a current clause. One member cannot both lead and assist, or supply two capabilities.

**CH-06 The external slot.** At most one external source per attempt: a carried unused tool, a carried unused Solver helper, or the one contribution or satisfaction Reply. A Reply that only cancels leaves it free.

**CH-07 Contributions.** Each source contributes one chosen positive capability to one matching clause. Values on the same clause add. Surplus never moves to another clause. A helper contributes from its printed profile at allocation.

**CH-08 Push.** At most one boost per attempt: a contributing, unfatigued member takes Fatigue and adds 1 to their own contribution. A push cannot create a capability. No boost lowers a requirement.

**CH-09 Restrictions and disabling.** These are different things and never combine into one rule:

| Effect | When it bites | What it does |
|---|---|---|
| Modifier | Step 4 | Adds, raises, replaces or exchanges clauses |
| Restriction | Step 5 | A named member or item cannot lead, assist or be allocated as named (for example, cannot assist) |
| Barred | Step 5 | A named kind of source cannot contribute or use abilities at that problem while the condition applies |
| Suppress (`SUPPRESS`) | Step 7 | A named, paid contribution counts zero. Its costs and its commitment events stand |
| Prevent | Step 4 | Ends the attempt before allocation; releases the leader's effort |
| Negate | Step 5 | Ends the attempt after allocation and payment |
| Stun (`STUN`) | Step 4 | Disables a member or item until the next refresh (CH-10) |

**CH-10 Stun.** A legal target is a committed member who is not the leader and has available effort, or an unused carried item, offering a positive capability that matches the route (counting pending modifiers). Name it at invocation. A stunned member cannot lead, contribute, spend effort or use an ability, but stays in the party and can receive effort. A stunned item cannot contribute or use its ability and stays carried. Stun ends only at the next refresh. It removes no effort, gives no Fatigue and reverses nothing.

**CH-11 The keyed capability.** The game names one capability as **keyed**. At step 6 of an attempt, if a committed member or carried item supplied it, record one **Solver key event**; a contribution Reply supplying it records none at that step. A Plan printed **Keyed** records a key event for the role that invoked it, when invoked and even if cancelled, and does not record a second one from its own contribution. A key event gives no bonus of its own; it exists so that Drives and cards can watch for it. A Drive or card that watches for key events names the role whose events it watches.

**CH-12 Clean.** Clean means no clause was conceded. A clean attempt may use Replies, pushes, satisfaction effects and Fatigue. A clean attempt does not undo an earlier concession: a Salvaging operation stays Salvaging.

**CH-13 Concession details.** Conceding costs no extra tick. Conceded points are permanent: nothing later erases them. On the sixth tick, conceding to clear Securing completes the Salvage and avoids overrun; conceding to clear Approach or Undertaking leaves stages remaining, so the operation overruns and both the concession and overrun points stand. A Salvage gives the Solver no points or reward.

## 7. Timing and compulsory events

**PC-01 No stack.** There is no general stack of effects. Each attempt has one intervention, one Reply, one allocation and one check. Compulsory events resolve as they happen and grant neither role another window.

**PC-02 Order inside an action.** Record each event when it happens, then resolve every compulsory Drive and resulting break before the next instruction of the current action or step. A break's rewind may wait until the open attempt closes (PC-08). Simultaneous Drives resolve in creation order.

**PC-03 Scout.** Pay the effort and record the scout event; resolve Drives; then gain intel or make the declared reveal. If a Drive already revealed the named target, there is no second reveal, refund or new target.

**PC-04 Solver reveals.** A Solver reveal records its event immediately after the identity is shown. The Setter revealing its own piece for an intervention, or a Drive revealing it, is not a Solver reveal.

**PC-05 Invocation.** A Plan invocation pays and reveals together. Record the invocation, any key event and (for a Solver Plan) the Solver reveal, then resolve Drives before the next choice or step. These events do not reprice, refund or retarget the invocation. Preparing a Plan or playing an immediate Plan is never an invocation.

**PC-06 Commitment.** An allocation records its commitment events (for example, "commits capability X") when paid, even if the value will later be suppressed. A Drive reads the recorded event, not the eventual outcome.

**PC-07 Drives.** Each Setter power has one compulsory Drive naming an event. The first time that event happens at the power's own problem in a cycle, while the power is unbroken and in a zone, the power is revealed if face down and takes 1 Strain; mark the Drive. This happens in any phase, including inside another action. A power in the reserve fires no Drive. Moving a power never replays an earlier event.

**PC-08 Breaking.** When a power reaches Strain 3 by any means except a clean anchor:

1. It breaks and stays in its slot at Strain 3, revealed.
2. Its obstruction ends: cancel its pending intervention, and remove its ongoing modifiers, restrictions and suppression from any attempt not yet checked, even ones applied at step 4.
3. Its problem moves back one position (Rewind, MV-02; floor I). If an attempt is open, the rewind waits until that attempt closes (CH-02) and the attempt finishes against the panel it started on; otherwise it happens at once. Each waiting rewind moves its own problem back one position, in creation order.

Paid costs, recorded events, cleared stages and points stand. An instant Supply change already resolved stays. A break from a clean anchor sets Strain 3 and ends the obstruction without moving the problem. If a Drive breaks the power whose anchor is being worked, resolve that break at once, with its retreat waiting for the attempt to close as above; finish the paid attempt against the same anchor, and do not break it or move the problem a second time.

**PC-09 Persistence of a specialist's effect.** Once a specialist's modifier has resolved on an attempt, removing or moving the specialist does not undo it for that attempt.

**PC-10 Fatigue.** A member has at most one Fatigue marker. Fatigue prevents pushing and stops the next refresh from restoring that member's effort; it never removes effort the member already has. All Fatigue is removed in the refresh phase, after effort is restored (RF-02). Fatigue is gained by a push, Withdraw and overrun, and by card effects.

**PC-11 Targets and "here".** Unless the effect says otherwise, choose every target and capability an effect needs when it is invoked or played, and check that each is legal then. A target must still qualify when the effect resolves unless the effect says otherwise; an effect whose target no longer qualifies does nothing to it, gives no new choice and refunds nothing, and the attempt or invocation stays spent. "Here" means a stationed piece's current problem; for a Plan played from hand during the operation it means the target. A named member or item stays the named target even if the Solver then allocates a different source.

## 8. Pieces

### Powers

**PE-01 Powers.** A Setter power sits in a zone's one power slot. It has Strain 0–3, one local intervention per operation (CH-03), one Drive (PC-07) and an anchor. Every power is **Unique** (PK-08). A power may be a deck card or a token named by an arrival.

### Specialists

**PE-02 Specialists.** A Setter specialist is a token made by a free placement, Recruit or an arrival. It is assigned to a zone or the reserve, intervenes once per operation at its own problem for its printed price, and has a printed move price. If it prints an anchor, a clean anchor removes the specialist and discards its attachments; the problem does not move. Disperse also removes one.

### Helpers and holdings

**PE-03 Holdings.** A holding is a permanent that lets its controller hire a named helper (PP-09). It needs no slot of its own beyond the zone's one holding place or the base's four. A holding may be **temporary** (brought by an arrival; it stops existing when its problem departs) or **permanent** (a reward or a card's effect).

**PE-04 Faction holdings.** The game lists one base holding per faction. An arrival that names "a faction helper" makes that faction's base helper, using the base holding's profile, even if no holding is present.

**PE-05 Setter helpers.** A Setter helper has no effort or capabilities. Once per operation at its own problem it may intervene (CH-03). Its profile may narrow the clauses it can raise, or print Cheap, potent or fleeting. It is **bound** to the problem where it was made: it cannot relocate, and it stops existing when that problem departs. It enters face up.

**PE-06 Solver helpers.** A Solver helper waits at the base (at most three). At commitment it may be carried in place of a tool, within the two-item limit. At allocation it may be the external source, contributing one capability from its profile. It has no effort or anchor, cannot lead or assist, cannot be pushed and contributes at most once per operation. A carried helper is a **carried item** but not a tool: a card that affects both says so (for example "tools and carried helpers"). An overrun removes it; otherwise it returns to the base.

**PE-07 Gaining a Solver holding.** A reward or card may grant a named holding at the base. If the base already has four, the Solver may discard one to make room; otherwise the new one is lost. Gaining a holding makes no helper. A card that offers a choice of holdings grants only one of them.

**PE-08 Gaining a Setter holding.** A card may install a named permanent Setter holding in a live zone with an empty holding slot. It cannot replace a holding or go straight to the reserve.

### Tools and attachments

**PE-09 Tools.** A deployed tool stays at the base. Up to two carried items go with the party. A carried unused tool may fill the external slot, contributing one printed capability; it is then used for the operation. A tool's passive effect works while deployed, carried or not.

**PE-10 Attachments.** An attachment enters face up on one legal host, checked on entry, and follows that host. It uses no slot; several may share a host. It keeps its own owner. It is inactive in the reserve. If its host leaves play, discard the attachment. An attachment on a member returns to the base with that member. Removing an attachment leaves its host in place. Secure cleanup: DR-01.

### Arrivals and summoning

**PE-11 When arrivals happen.** An arrival happens each time a problem reaches its position by moving forward, including entering play at a later position (it then resolves every arrival from I up to its start, in track order). Moving back brings nothing; the arrival comes again on the next forward crossing. A problem that stays at its final position at refresh gets nothing. In the refresh phase, all arrivals wait until the whole refill is chosen and then resolve in creation order. Outside the refresh phase, a problem's arrivals resolve immediately when it enters or moves forward.

**PE-12 What arrives.** A named holding (temporary unless stated), a named specialist (face up, unused), a faction helper (PE-04, face up, bound) or a named power (face up, Strain 0). Skip any arrival without room. A named power already in play anywhere, including the reserve, is **summoned** instead of created: it moves into this zone's empty power slot at once, revealed, keeping all its state and attachments; its "here" now means this problem, and later events at its old problem cannot fire its Drive. If the slot is full, it stays where it is. If several simultaneous refresh arrivals name the same power, the first in creation order summons it and the rest do nothing.

## 9. Hidden information and scouting

**HI-01 What may be hidden.** A Setter power whose identity is not already public may enter face down, with its identity fixed privately on entry (a numbered slip or the face-down card). Announce everything else: the action, destination, type and payment.

**HI-02 Always face up.** Specialists and helpers always enter face up. A named public entry (an arrival, or a hire whose profile is known) enters face up. A known identity never becomes unknown.

**HI-03 When hidden pieces are revealed.** A face-down power is revealed when it intervenes, its Drive fires, it breaks, it is removed, it enters the reserve, or a Solver reveal chooses it. Once revealed it stays face up.

**HI-04 Revealed Plans.** A revealed prepared Plan stays face down where it is, with its identity now known through every later legal move, including recovery, re-placement at another problem, becoming unbound and reclaiming. Once revealed, it stays revealed: no rule or card hides it again (LY-02).

**HI-05 Spending intel.** The Solver may spend 1 intel at a problem to reveal one face-down figure or prepared Plan of unknown identity there, of its choice. Intel can be spent before a Solver preparation turn, at commitment before committing, and at step 1 of an attempt at the target. If nothing face down remains there, intel cannot be spent there. Unbound Plans cannot be newly revealed. Intel never lowers a requirement, pays a cost or removes a piece.

**HI-06 Scouting.** Scouting (PP-10, OP-02) spends 1 effort and either gains 1 intel at the problem (cap 2) or reveals one face-down item there directly. It is the only reveal that costs no intel. Order: PC-03.

## 10. Prices and keywords

**PK-01 Working out a price.** Start with the printed Supply cost (for a power's intervention, the chosen safe or overdrive price). Apply the largest eligible **Cheap** reduction and the largest eligible **Costly** increase, once each. A price cannot go below 0. A modifier changes only the payment it names. Cheap and Costly change Supplies only, never responses, effort or actions, and never a payment already made. A global panel price applies to both roles.

**PK-02 The Setter's hand-play surcharge** is one Costly 1 modifier, combined under PK-01, not an extra payment.

**PK-03 Prepayment.** Invoking a Plan paid for when prepared costs no further Supplies. Prepayment changes only when Supplies are spent: it strengthens nothing and opens no new window. Cancelling never refunds a payment.

**PK-04 Supplies cap.** No role may hold more than 12 Supplies. A gain beyond 12 is lost.

**PK-05 Potent N (`POTENT`).** Replaces a figure's printed +1 add or raise with +N, capped at level 3. With several, use the highest N; ratings never add. Potent does not alter replacements, losses or exchanges.

**PK-06 Fleeting (`FLEETING`).** The piece is consumed by its first paid intervention or committed contribution, even if cancelled or suppressed. Carrying, revealing or a Drive is not use. It stays in play with its state until the attempt closes, then is removed (after the attempt's outcome and Plan discards). A piece already removed is not removed again.

**PK-07 Rerun (`RERUN`).** After the Plan resolves, return it face up and turned sideways to its location as a prepared Plan with known identity. It cannot be reclaimed. Discard it when it next resolves or its location departs. Returning is not preparing; at the three-Plan limit it still returns (LY-05).

**PK-08 Unique.** Only one piece with a given rules name may be in play, counting the reserve. A card and its token copy are the same piece. Every power is Unique. A Unique piece cannot be deployed, relocated or recovered into a zone while another with the same name is in play.

**PK-09 Barred.** A panel or card may bar a kind of source (for example, tools including carried helpers) from contributing or using abilities at a problem under a stated condition. Legality is checked at allocation. A Reply may still use or reserve the external slot unless the bar names Replies. Barred is not suppression and not an intervention.

**PK-10 Keywords in general.** A keyword is a word that gives a rule or that other cards may name. A component has it or does not; duplicates do not add. Words that only other cards name (factions, category codes, the signature tag) give no rule themselves (LY-07). A game's own keyword is shorthand for card text (LY-06).

**PK-11 Sure (`SURE`).** A Sure problem is one the Solver cannot fail to clear for want of a capability or because the Setter acts. The Setter may not place, deploy, move or prepare anything at it: no power, helper or other permanent of its own enters it, by arrival or otherwise, and no Setter Plan is prepared there. The Setter may not intervene against an attempt at it. Each of its routes, at every position, has one clause at level 1. Any member there may lead or assist with any capability at level 1, whatever its printed capabilities (CH-05). Sure is an invariant (LY-02).

## 11. Movement

**MV-01 Advance (`ADVANCE`).** Move a live problem forward one position, with that position's arrivals, stopping at its final position. The refresh phase advances every surviving problem.

**MV-02 Rewind (`REWIND`).** Move a live problem above I back one position. Nothing arrives. That position's arrivals come again the next time the problem moves forward into it. Steer and a power's break rewind; a break's rewind waits until the open attempt closes (PC-08).

**MV-03 How a problem moves.** Only by the refresh advance, Steer, a power's break, or a printed effect. A move is legal only if the position changes. Reaching a position scores nothing by itself.

**MV-04 No forced advance (`NO_FORCED_ADVANCE`).** No Setter effect moves a problem forward unless the Solver chooses it. A Setter card may offer the Solver a bargain that includes an advance; the Solver decides.

## 12. Departures and recovery

**DR-01 When a problem departs** (settlement step 3 or 6), move it to the resolved pile with its reason (Secured, Salvaged, concluded, bumped). Its zone, intel and seals cease to exist. Then:

- Setter helpers bound there and temporary holdings stop existing.
- On a **Secure**, every Setter holding in the zone is destroyed, and attachments on the problem and on its assigned figures are discarded first. Attachments on the visiting party are untouched.
- Otherwise, permanent Setter holdings go to the reserve, and attachments on the problem are discarded.
- Surviving assigned powers and specialists go to the reserve face up, keeping Strain, broken state, use marks and attachments.
- Prepared Plans there become **unbound**: still prepaid, still counted toward the three-Plan limit, keeping marker and any known identity. An unbound Plan offers no invocation and cannot be newly revealed.

**DR-02 The reserve.** Pieces in the reserve are in play, face up, and inactive: no abilities and no Drives. They keep their history.

**DR-03 Recovery.** Any departure makes recovery due; several departures give one recovery. At the next refresh, after arrivals:

1. The Setter publicly assigns any reserve pieces to legal places all at once, free, keeping their history and face, or leaves them. Pieces already in a zone do not move.
2. Each role secretly chooses a live problem for each of its unbound Plans, or leaves them unbound.
3. Both reveal the destinations together, without revealing unknown identities. Plans already placed stay put. Recovery is no longer due.

A Plan moved by recovery counts as prepared at its new problem for invocation, and invoking it there is still invoking it from preparation. It has not been prepared there for any card that rewards preparation at that particular problem.

## 13. The finale (`FINALE`)

The finale is a core rule: every game on the engine has one. A game supplies only its finale problems (at least two, so that booking is a choice) and the signature marks on its other problems (PR-14). The trigger and the two cycles below are engine rules.

**FN-01 Setup.** The game's finale problems sit face up in the finale row from setup. They are never in the queue, the shuffle or the set-aside problems. A finale is a problem like any other on the board, except as stated here.

**FN-02 The trigger.** The first time the Solver Secures or Salvages a problem that prints the signature tag mark (PR-14), at any position. Only the Solver can trigger it.

**FN-03 Booking.** When the trigger first happens, at settlement step 3, the Setter books one finale of its choice. Whenever a finale is booked, by the trigger or by the backstop (FN-05), the others leave the game. A finale never books another, and a problem that is bumped or concludes books nothing.

**FN-04 Entry.** From the refresh of cycle 3, a booked finale takes the first empty place at refill, before the Setter chooses anything from the queue.

**FN-05 The backstop.** If no finale has entered by the refill of cycle 5, the Setter books one now if it has not, and it enters in that refresh, as one problem over the live count if the board is full.

**FN-06 Protections.** A finale cannot be bumped. A finale prints one route per stage, so it cannot be sealed (PP-19). It cannot be introduced (PP-14).

## 14. The prologue (`PROLOGUE`)

A short opening that teaches the operation before the first cycle. Every game supplies the data below. The prologue is one round, not a cycle; cycle 1 begins afterwards.

*Design note, not a rule: PL-01 to PL-05 give the procedure.* The prologue is a meeting neither role prepared for. The rules are the ordinary ones; the setup is not. The openers are plain problems, not tuned against this Solver, because the Setter had nothing particular to prepare against. The Setter settles where its extra helpers go before it knows which opener the Solver will try or who it will send, and the Solver commits before it knows what is waiting; the reveal tells both at once whether their guesses paid. The Solver gets one try, and there is no second attempt. The sure opener (PL-05) is the safe choice, and a game gives it the smallest head start; the others are winnable but losable, with larger head starts. The Solver either takes the sure head start or wagers it on a better one; a lost wager, like a declined round, leaves the Setter its residue. This guidance on how hard the other openers are and how large the head starts are is not a bound; it is how the prologue is meant to be built.

**PL-01 Data.** The game supplies two to four **opener** problems (GD-03), exactly one of them the sure opener (PL-05), each with routes for position I only (the prologue never advances an opener), an outcome text, a text for when another opener was finished instead, and a **head start** (a Solver bonus). Every opener except the sure opener has an arrival at I. The **residue** (the Setter's bonus) is one free faction helper (PL-04).

**PL-02 Setup.** Put every opener face up at I, each but the sure opener with its arrival. The Setter has two more helpers. Before the round, it makes its **prologue choice** in secret: where they will go, both to one opener or one each to two. It fixes that choice in a form it cannot change and the Solver can later check (a written slip, or markers set face down off the board). The two helpers are not yet in play. When the Solver commits to an opener, the Setter reveals the whole choice before the operation begins and puts each helper face up at its opener, unused, as that opener's faction helper. A choice that is not exactly two destinations, each an opener other than the sure opener, places no helper, and so does a Setter that fixed no choice. If the Solver declines, the Setter shows its choice when the prologue ends and no helper enters. The Setter takes 3 prologue Supplies. The Solver takes none. Every member starts at the base with 0 effort. No queue, decks or powers yet.

**PL-03 The prologue round.** The prologue is one round. Play refresh, commitment, operation and settlement; skip preparation.

- **Refresh.** Raise effort and clear Fatigue as RF-02. Nobody gains Supplies or draws.
- **Commitment.** The Solver commits exactly two members to one opener, or declines. The commitment reveals the Setter's choice (PL-02). The Setter gets three responses.
- **Operation.** Six ticks; the Solver may only Challenge or Withdraw. Openers are never narrowed. The Setter may intervene only with an unused local helper, for one response and 1 Supply. Nobody has Plans or Replies. No scouting, no anchors.
- **No points.** A concession makes the job Salvaging and records nothing. An overrun fatigues the party and records nothing.

**PL-04 End.** End the prologue at the settlement of its round. If the Solver declined, the Setter first shows its choice (PL-02). If the Solver Secured an opener, it gains that opener's head start. If it Secured none, the Setter gains the residue. Clear every prologue Supply, effort, Fatigue and helper, put the openers away, and carry out setup steps SU-02 to SU-08. Then, at SU-09, apply the result: add the head start to the Solver's starting position, or let the Setter place the residue. To place the residue, the Setter chooses one of the opening problems and places that problem's own faction helper there, within its room, under the ordinary helper rules.

**PL-05 The sure opener.** Exactly one opener is **Sure** (PK-11): the **sure opener**. It has no arrival and no prologue-choice helper can go there (PL-02), so any two members the Solver commits there Secure it. This is an invariant (LY-02).

## 15. Variants

**VA-01 Open placement.** Agree before setup. Every Setter power enters face up, including later deployments. Public entry is not a Solver reveal. Hands and prepared Plans keep their usual secrecy, and intel and scouting can still reveal prepared Plans. A game may print variant text for cards whose reveal targets change.

**VA-02 Difficulty modes.** Agree before setup. The core game has a live count of four (OB-10). **Easy** sets the live count to three and is meant as a teaching game for new players; **hard** sets it to five. Easy and hard are named from the Solver's side: each live problem ages and pays the Setter while the Solver works elsewhere. Nothing else changes, and every game's card data is the same in every mode. A game may recommend a mode, for example easy for a first game, but may not require or forbid one (LY-08). A record of a match names its mode.

## 16. Fixed engine and game data

**GD-01 The default is zero change.** Everything in sections 1 to 15 is fixed engine unless this section names it as game data; LY-01 sorts it into invariants and fixed values. A game supplies its data and changes nothing else. A game does not need to use every engine feature its cards could reach, but it may not contradict one.

**GD-02 Fixed engine.** The invariants (LY-02) and the fixed values (LY-03) are engine rules for every game, not settings a game may choose. [Appendix B](#appendix-b-constants-register) registers every number they fix. The procedures are the rules themselves: every step order and timing rule in sections 1 to 15.

**GD-03 Game data.** A game supplies the following, within the bounds given:

- its words for every engine reference it uses, in a conformance record (AU-03), which may mark a reference as not yet named;
- six capability names, and which one is keyed;
- the faction list and one base holding and helper per faction;
- the problem pool, with at least five minor problems and at least 18 problems that are not finales, so that the board and queue can always be dealt (SU-02): tier, final position, narrowing position, hard routes, routes and clauses per panel (within RQ-02), panel effects, awards (0 to 3; at least 1 to conclude where there is a hold mark), hold mark, faction, category codes, arrival line, rewards, signature mark, finale mark, route labels;
- the members: at least two, since the prologue commits exactly two; their capabilities (each with printed effort 3); and which one, if any, is the lead figure;
- two decks of exactly 40 cards each, and the game's copy limit: the most copies of one card a deck may hold, which the game states (it may state that there is none);
- specialist, helper, holding and token power profiles, including each specialist's price, move price and anchor;
- the seed power;
- the Solver's starting holding;
- the signature tag word, and which problems carry its mark;
- at least two finale problems (section 13);
- prologue data (section 14): two to four openers, exactly one of them the sure opener (PL-05), each with its routes at I, texts and head start, and each other opener with its arrival;
- the definitions of its own keywords, each shorthand for card text (LY-06);
- card text, which may make exceptions for that card (AU-06, LY-05), and any variant text a variant allows (VA-01).

**GD-04 Changing the engine.** A game that needs something the engine does not allow proposes an engine change; it never changes the engine for itself. Anyone may propose a change upstream at any time. It goes into the engine if it holds for every game consuming these rules and each of them is better for it, or at least no worse. Exceptionally, the engine's owner may accept a change that some game cannot follow because it is worth that cost; that game then stays on the last serial it conforms to while the others move on. A serial's published versions never change, so a game pinned to it keeps working; errata add a new version (AU-03). Accepted changes are made in the text as new versions of the current serial (SERIALS.md). A new serial is a formal release, cut deliberately, never automatically; each conforming game is reconciled again before it moves to it.

## Appendix A. Engine references

The stable references for these rules (AU-02). A game's conformance record (AU-03) gives its own word for each, which may be the word these rules use; the project's shared engine-terms table collects them.

| Engine reference | Term in these rules |
|---|---|
| `ROLE_SOLVER` | Solver |
| `ROLE_SETTER` | Setter |
| `PROBLEM` | problem |
| `QUEUE` | queue |
| `LIVE_COUNT` | live count, difficulty modes (easy, hard) |
| `PHASE_REFRESH` | Refresh |
| `PHASE_PREPARATION` | Preparation |
| `PHASE_COMMITMENT` | Commitment |
| `PHASE_OPERATION` | Operation |
| `PHASE_AFTERMATH` | Settlement |
| `PLAN_IMMEDIATE` | immediate Plan |
| `TICK` | tick |
| `MEMBER` | member |
| `BASE` | base |
| `RESERVE` | reserve |
| `INTEL` | intel |
| `SCOUT` | Scout |
| `CHALLENGE` | Challenge |
| `SUPPRESS` | suppress |
| `DISPERSE` | Disperse |
| `CONCLUDE` | conclude |
| `HOLD` | hold |
| `ADVANCE` | Advance |
| `REWIND` | Rewind |
| `NO_FORCED_ADVANCE` | MV-04 |
| `HOME` | Home |
| `RERUN` | Rerun |
| `SIGNATURE_TAG` | signature tag |
| `KEYED` | keyed capability, key event, Keyed Plan |
| `FINALE` | finale |
| `PROLOGUE` | prologue, opener, sure opener, prologue choice, head start, residue |
| `STUN` | Stun |
| `NEGATE` | Negate |
| `PREVENT` | Prevent |
| `POTENT` | potent |
| `SURE` | Sure |
| `FLEETING` | fleeting |
| `HIRE` | Hire |
| `RECRUIT` | Recruit |
| `POWER` | power |
| `DEMOBILIZE` | Demobilize |
| `RELOCATE` | Relocate |
| `BUMP` | bump |
| `NARROWED` | narrowed |
| `SEED_POWER` | seed power |
| `POWER_SLOT` | power slot |
| `ACTION_GAIN` | Gain or draw |
| `REPLY_SATISFACTION` | satisfaction Reply |
| `FINALE_ROW` | finale row |
| `FRESH` | unfatigued |
| `STAGE_APPROACH` | Approach |
| `STAGE_UNDERTAKING` | Undertaking |
| `STAGE_SECURING` | Securing |
| `SECURE` | Secure |
| `SALVAGE` | Salvage |
| `SALVAGING` | Salvaging |
| `SEAL` | Seal |
| `STEER` | Steer |
| `INTRODUCE` | Introduce |
| `CONTAIN` | Contain |
| `PREPARE` | Prepare |
| `RECLAIM` | Reclaim |
| `DEPLOY` | Deploy |
| `REST` | Rest |
| `WITHDRAW` | Withdraw |
| `OPERATION_OVERRUN` | overrun |
| `ANCHOR` | anchor |
| `POWER_DRIVE` | Drive |
| `STRAIN` | Strain |
| `SUPPLIES` | Supplies |
| `EFFORT` | effort |
| `FATIGUE` | Fatigue |
| `PLAN` | Plan |
| `REPLY` | Reply |
| `INTERVENTION` | intervention |
| `RESPONSE` | response |
| `ROUTE` | route |
| `CLAUSE` | clause |
| `CAPABILITY` | capability |
| `MEMBER_PUSH` | push |
| `SPECIALIST` | specialist |
| `HELPER` | helper |
| `HOLDING` | holding |
| `ATTACHMENT` | attachment |
| `TOOL` | tool |
| `RECOVERY` | recovery |
| `DUE` | due |
| `UNBOUND` | unbound |
| `BOUND` | bound |
| `TEMPORARY` | temporary |
| `CHEAP` | Cheap |
| `COSTLY` | Costly |
| `UNIQUE_PIECE` | Unique |
| `BARRED` | Barred |
| `TIER_MINOR` | minor |
| `TIER_MAJOR` | major |
| `CYCLE` | cycle |
| `PREPARATION_ACTION` | preparation action |
| `HOLD_FLAG` | hold flag |
| `POSITION` | position |
| `FACTION` | faction |
| `INVOKE` | invoke |
| `BREAK` | break |
| `OPERATION` | operation |
| `CONCEDE` | concede |

The references include the words the engine's games already share; a game may keep such a word unchanged. A conformance record may leave a reference unnamed for the time being.

## Appendix B. Constants register

Every number these rules fix, with the rule that fixes it and a stable `CODE` name for tools, logs and formal models (LY-03). "Invariant" marks a number that belongs to an invariant (LY-02), "Game data bound" a bound on what a game supplies (GD-03), and "Withdrawn" a row that no longer applies, kept so its number and code stay stable (AU-05); every other row is a fixed value. A card may make an exception to a fixed value for itself only (LY-05). Where this register and a rule differ, the rule decides.

| # | `CODE` | Value | Rule | Layer |
|---|---|---|---|---|
| B-01 | `ROLES` | 2 | OB-01 | Invariant |
| B-02 | `CYCLES_MAX` | 10 | CY-01, ST-02 | Invariant |
| B-03 | `VICTORY_SCORE` | 10 points | ST-02 | Invariant |
| B-04 | `CAPABILITIES` | 6 | RQ-01 | Invariant |
| B-05 | `LEVEL_MIN`, `LEVEL_MAX` | 1, 3 | RQ-01, RQ-02 | Invariant |
| B-06 | `CLAUSES_MAX` | 3 per route | RQ-02, RQ-03 | Invariant |
| B-07 | `SETTLEMENT_STEPS` | 8, in order | ST-01 | Invariant |
| B-08 | `ATTEMPT_STEPS` | 7, in order | CH-02 | Invariant |
| B-09 | `FINALE_ROUTES` | 1 per stage | PR-04, FN-06 | Invariant |
| B-10 | `PHASES` | 5 per cycle, in order | CY-01 | Fixed |
| B-11 | `FIRST_ACTOR` | Setter in odd cycles, Solver in even | CY-02 | Fixed |
| B-12 | `LIVE_COUNT` | 4 (the same name as the Appendix A reference) | OB-10 | Fixed |
| B-13 | `LIVE_COUNT_EASY`, `LIVE_COUNT_HARD` | 3, 5 | VA-02 | Fixed |
| B-14 | `OPENING_POSITIONS` | I, II, III, I, II, cut to the live count | SU-02 | Fixed |
| B-15 | `QUEUE_DEAL` | 13 | SU-02 | Fixed |
| B-16 | `QUEUE_CHOICE` | the first 2 in the queue | RF-01, PP-14 | Fixed |
| B-17 | `SEED_POWER_PROBLEM` | the 2nd problem dealt, at Strain 0 | SU-03 | Fixed |
| B-18 | `FREE_SPECIALISTS` | 3 | SU-06 | Fixed |
| B-19 | `START_SUPPLIES` | 5 | SU-07 | Fixed |
| B-20 | `START_SCORE` | 0 each | SU-07 | Fixed |
| B-21 | `START_EFFORT` | 0 | SU-07, PL-02 | Fixed |
| B-22 | `OPENING_HAND` | 5, no mulligan | SU-08 | Fixed |
| B-23 | `STAGES` | 3 per panel | PR-04 | Fixed |
| B-24 | `ROUTES_PER_STAGE` | 2, except on a finale | PR-04 | Fixed |
| B-25 | `TIERS` | 2: minor and major | PR-02 | Fixed |
| B-26 | `HOLD_MARK` | at most 1 position per problem | PR-08 | Fixed |
| B-27 | `CLAUSES_MIN` | 1 per route | PR-04 | Fixed |
| B-28 | `AWARD_RANGE` | 0 to 3 | PR-07 | Fixed |
| B-29 | `HOLD_MIN_CONCLUSION` | 1 | PR-08 | Fixed |
| B-30 | `HOLD_PAY` | 1 point, once per problem | PR-08, ST-01 | Fixed |
| B-31 | `HOLD_DEDUCTION` | 1 from the conclusion award once the flag is flipped | PR-08, ST-01 | Fixed |
| B-32 | `INCOME_CAP` | none | ST-01 | Fixed |
| B-33 | `REFRESH_EFFORT` | raise to 3 | RF-02 | Fixed |
| B-34 | `REFRESH_SUPPLIES` | 3 | RF-02 | Fixed |
| B-35 | `SUPPLY_CAP` | 12 | RF-02, PK-04 | Fixed |
| B-36 | `REFRESH_DRAW` | 1 | RF-02 | Fixed |
| B-37 | `PREP_ACTIONS` | 4 per role | RF-02 | Fixed |
| B-38 | `GAIN_SUPPLIES`, `GAIN_DRAW` | 2, or 1 card | PP-04 | Fixed |
| B-39 | `PREPARED_MAX` | 3 per role | PP-05 | Fixed |
| B-40 | `SCOUT_COST` | 1 effort | PP-10, OP-02, HI-06 | Fixed |
| B-41 | `INTEL_CAP` | 2 per problem | OB-03, PP-10, HI-06 | Fixed |
| B-42 | `REVEAL_INTEL` | 1 intel per reveal | HI-05 | Fixed |
| B-43 | `REST_COST` | 1 Supply for 1 effort, up to 3 | PP-11 | Fixed |
| B-44 | `DISPERSE_COST` | 3 Supplies and 1 effort, removes 1 piece | PP-12 | Fixed |
| B-45 | `STEER_COST` | 1 Supply, once per preparation phase | PP-13 | Fixed |
| B-46 | `INTRODUCE_COST` | 1 Supply | PP-14 | Fixed |
| B-47 | `POWER_MOVE` | 2 Supplies | PP-15 | Fixed |
| B-48 | `CONTAIN_COST` | 1 Supply, up to 2 Strain | PP-16 | Fixed |
| B-49 | `DEMOBILIZE_COST` | 1 Supply, at Strain 0 | PP-17 | Fixed |
| B-50 | `RECRUIT_COST` | 2 Supplies | PP-18 | Fixed |
| B-51 | `SEAL_COST` | no Supply cost, at most 1 per stage, no award change | PP-19 | Fixed |
| B-52 | `ZONE_POWER`, `ZONE_HOLDING`, `ZONE_SUPPORT` | 1, 1, 4 | OB-03 | Fixed |
| B-53 | `BASE_HOLDINGS`, `BASE_HELPERS` | 4, 3 | OB-03, PE-06, PE-07 | Fixed |
| B-54 | `HAND_LIMIT` | 7, at commitment | CM-01 | Fixed |
| B-55 | `PARTY` | 1 to 3 members | CM-03 | Fixed |
| B-56 | `CARRIED_ITEMS` | 2 | CM-03, PE-09 | Fixed |
| B-57 | `RESPONSES` | 3 | CM-05 | Fixed |
| B-58 | `TICKS` | 6 | OP-01 | Fixed |
| B-59 | `WITHDRAW_FATIGUE` | 1 party member | OP-02 | Fixed |
| B-60 | `OVERRUN` | every party member Fatigued; carried Solver helpers removed | OP-03 | Fixed |
| B-61 | `PER_ATTEMPT` | 1 intervention, 1 Reply, 1 allocation, 1 check | CH-02, PC-01 | Fixed |
| B-62 | `MEMBER_SOURCES` | at most 2: a leader and 1 assistant, 1 effort each | CH-05 | Fixed |
| B-63 | `EXTERNAL_SLOT` | 1 | CH-06 | Fixed |
| B-64 | `PUSH` | 1 per attempt, +1 to the pusher's own contribution | CH-08 | Fixed |
| B-65 | `POWER_INTERVENTION` | 2 Supplies, or 1 Supply and 1 Strain at Strain 0 or 1 | CH-03 | Fixed |
| B-66 | `HELPER_INTERVENTION` | 1 Supply, raise 1 | CH-03, PE-05 | Fixed |
| B-67 | `INTERVENTION_USES` | once per operation for each power, specialist and Setter helper | CH-03, PE-01, PE-02, PE-05 | Fixed |
| B-68 | `HAND_PLAY_SURCHARGE` | Costly 1, once per operation | CH-03, PK-02 | Fixed |
| B-69 | `CONCESSION_POINTS` | 1 per conceded clause | CH-02, ST-03 | Fixed |
| B-70 | `OVERRUN_POINTS` | 1 | OP-03, ST-03 | Fixed |
| B-71 | `KEY_EVENT` | 1 per attempt from allocation | CH-11 | Fixed |
| B-72 | `STRAIN_RANGE`, `BREAK_AT` | 0 to 3, breaks at 3 | PE-01, PC-08 | Fixed |
| B-73 | `DRIVE` | 1 Strain, first event per cycle | PC-07 | Fixed |
| B-74 | `BREAK_REWIND` | 1 position, floor I | PC-08, MV-02 | Fixed |
| B-75 | `FATIGUE_MAX` | 1 per member | PC-10 | Fixed |
| B-76 | `MEMBER_EFFORT` | printed 3 | RF-02, GD-03 | Fixed |
| B-77 | `CHEAP_COSTLY` | the largest of each, once; price floor 0 | PK-01 | Fixed |
| B-78 | `POTENT_CAP` | level 3 | PK-05 | Fixed |
| B-79 | `UNIQUE` | 1 in play per rules name | PK-08 | Fixed |
| B-80 | `FINALE_ENTRY_CYCLE` | 3 | FN-04 | Fixed |
| B-81 | `FINALE_BACKSTOP_CYCLE` | 5 | FN-05 | Fixed |
| B-82 | `BACKSTOP_OVER` | enters even if the board is full, then 1 over the live count | FN-05 | Fixed |
| B-83 | `PROLOGUE_ROUNDS` | 1 | PL-03, PL-04 | Fixed |
| B-84 | `PROLOGUE_PARTY` | exactly 2 members | PL-03 | Fixed |
| B-85 | `PROLOGUE_EXTRA_HELPERS` | 2 | PL-02 | Fixed |
| B-86 | `PROLOGUE_SUPPLIES` | Setter 3, Solver 0 | PL-02 | Fixed |
| B-87 | `PROLOGUE_RESPONSES`, `PROLOGUE_TICKS` | 3, 6 | PL-03 | Fixed |
| B-88 | `PROLOGUE_ADVANCE` | withdrawn: the prologue has one round, and openers stay at I | PL-01 | Withdrawn |
| B-89 | `PROLOGUE_HELPER_INTERVENTION` | 1 response and 1 Supply | PL-03 | Fixed |
| B-90 | `RESIDUE` | 1 faction helper | PL-01, PL-04 | Fixed |
| B-91 | `POOL_MIN` | 5 minor problems; 18 that are not finales | GD-03 | Game data bound |
| B-92 | `FINALES_MIN` | 2 | GD-03 | Game data bound |
| B-93 | `OPENERS` | 2 to 4 | PL-01, GD-03 | Game data bound |
| B-94 | `MEMBERS_MIN` | 2 | GD-03 | Game data bound |
| B-95 | `DECK_SIZE` | exactly 40, copy limit stated by the game | GD-03 | Game data bound |
| B-96 | `SURE` | one clause per route, at level 1; any member supplies any capability at 1 | PK-11 | Invariant |
| B-97 | `SURE_OPENER` | exactly 1 Sure opener | PL-05, GD-03 | Invariant |

---

Dedicated to the public domain under [CC0 1.0](https://creativecommons.org/publicdomain/zero/1.0/), like the other neutral rules of the Machine Learning - Game Reference Library. Credit is welcome but not required.
