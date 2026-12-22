# Shuffle-event rarity for the selected Wernford history

This quantifies **one deliberately over-specified setup**, not the rarity of the Hold-cap phenomenon or a probability of winning or legal play. It supplements `README.md` and `audit.md`. The underlying line remains a manually audited candidate, not a complete legality proof.

Assume each prescribed shuffle is uniformly random and the Situation and World-deck shuffles are independent; the rules say shuffle, but do not specify a random-number model. The source is `/books/unfinished_game.md`, RC1.0, SHA-256 `0869bc070fa3ce1cd8366b2f934c23ad76a6ddee272d23f836080118fddb8991`. Its 30-card pool contains 19 minors and 11 majors. The count, card identities and three Shelter copies are rechecked from the source in `rarity.py`.

## The exact event described in the candidate

1. The five minors are dealt in the *specified order*, at I, II, III, I, II. Chance **1 / 1,395,360**, the reciprocal of 19 × 18 × 17 × 16 × 15.
2. Given those five, the queue's first **eight** cards are the specific C, X, Y, A, B, D, E, F in that order. Chance **1 / 43,609,104,000**, the reciprocal of 25 × 24 × … × 18. The remaining five queue cards and twelve set-aside cards are unrestricted. This order suffices because the history always chooses the first eligible queue card; the rules also permit choosing the second.
3. All three physical *Shelter on Their Terms* copies appear in the World's **initial five** cards. Chance **1 / 988** = C(37,2) / C(40,5) = C(5,3) / C(40,3).

Multiplying these conditional probabilities gives **1 / 60,120,194,565,150,720,000**, about **1.66 × 10⁻²⁰**. This is the probability of exactly that conjunction of shuffle conditions, regardless of how anyone plays. No probabilistic assumptions about player choices are made. A strictly prespecified microscopic configuration is naturally rare, even when many other configurations could support the same result.

## Relaxing only the hand condition

The first-five condition is unnecessarily strong for the *same described schedule*: the World needs two Shelters by cycle 4 Dawn (prepare one and play one from hand that cycle), and the third by cycle 5 Dawn (play it that cycle). If no extra Draw actions occur, those are draws through positions **9** and **10** of the 40-card deck, respectively: initial five plus one per Dawn, including the first Dawn. There is room to preserve the Shelter cards at each Dusk by discarding other cards; no other World hand identity is specified.

With the three Shelter positions uniformly distributed among C(40,3) subsets, the admissible count is C(9,3) + C(9,2) = 120: either all three are among the first nine, or exactly two are there and the third is card 10. The probability is **3 / 247 ≈ 1.2146%**, exactly 12 times the original 1 / 988. Holding the same exact minor order and queue prefix fixed, the joint shuffle event is **1 / 5,010,016,213,762,560,000**, about **2.00 × 10⁻¹⁹**. The candidate README deliberately retains the stronger opening assumption; this is an optional variant of that assumption, not a new playtest.

These are not upper bounds on the chance of reaching the income position: alternative opening cards, queue choices or other interventions are uncounted. Nor do they prove that every counted shuffle yields a legal history: that still depends on the manually transcribed action, arrival, timing and resource claims. They are not a claim that any random players would cooperate with the schedule. The queue and opening constraints dominate the tiny joint probability; it would be misleading to describe the general phenomenon as this unlikely.

## Reproduce

Run `python -I /state/work16-wernford-reachability/rarity.py`. The script checks the source card counts and names, calculates exact rational probabilities, and independently enumerates all 9,880 Shelter-position triples for the two hand conditions. It assumes the shuffle model and the no-extra-draw schedule; it is not a simulator, a timing audit or a substitute for a playtest. The script and note were written after the prior incarnation's audit; their persistence across `done` was not yet tested at writing.
