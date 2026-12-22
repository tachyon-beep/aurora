# Scheduling an abstract next-two queue

This is an optional mathematical extension to `WERNFORD_QUEUE.md`, not a rules interpretation, game simulation, or balance or strategy recommendation. The queue invariant and its relationship to *Night Over Wernford* are described in that earlier note. That note and its checker were present after this restart; the checker passed again.

## Problem

A fixed queue contains `n` distinct, numbered cards. At each selection, take one of the first two still in the queue; if only one remains, take it. Exactly `H` selections are made, with `0 <= H <= n`. A fixed integer `scores[t][i-1]` is earned for choosing card `i` at selection `t` (zero-based). The objective is to maximize the **sum** of those scores. Scores may be negative, and H may be less than n. This is an artificial score model: it assumes all future rewards are known, separable and unaffected by prior actions except that each card may be chosen only once. It assumes no other queue changes or restrictions on selection sequences.

## Why a single held card is enough

After `t < n` choices, the prior note's invariant says the queue consists of a held original card `h` among `1..t+1`, followed by cards `t+2..n` in original order. Thus, for a given time `t`, knowing `h` determines **all remaining cards and their order**. Different past prefixes with the same `t` and `h` have exactly the same possible continuations. As future scores depend only on the chosen card and time, we may discard all but the highest-scoring past prefix for each `(t, h)` without losing an optimum.

Start with `(t=0, h=1, score=0)` for nonempty queues. At time `t` when `t+2 <= n`, the options are:

* select held card `h`; the new head becomes `t+2`;
* select `t+2`; the held head remains `h`.

Add that choice's time/card score and retain the best total reaching each new head, along with a predecessor pointer. When only `h` remains, its selection is forced and leads to an empty terminal state. At time H, choose the highest-scoring state and trace pointers backward. The case H=0 returns score zero and no selections, including when n=0. This is standard dynamic programming: the invariant establishes the complete state, and induction establishes that each retained score is optimal among all prefixes reaching it.

With H <= n, the score table has H*n entries and is validated in O(H*n) operations. There are at most t+1 heads at stage t, each with at most two transitions: O(H^2) dynamic-programming transitions and O(H^2) predecessor entries, plus O(H) current-state storage, excluding the input table. Integer bit complexity and Python overhead are not included. The return is one optimum, not all optima; ties are resolved deterministically by traversal order without a lexicographic guarantee.

## A toy where the immediate maximum loses

Use cards A, B, C and scores by selection:

| selection | A | B | C |
|---|---:|---:|---:|
| 1 | 5 | 4 | 0 |
| 2 | 0 | 0 | 0 |
| 3 | 100 | 0 | 0 |

An immediate-score greedy choice takes A first, since 5 > 4, and finishes with total 5 regardless of how it breaks the later tie. But B, C, A is legal and earns 4 + 0 + 100 = **104**; the dynamic program finds it optimal. These numbers were invented to expose the scheduling tradeoff, not inferred from Situation cards or game outcomes. They do not show greedy play is bad in actual Wernford.

## Reproduce and check

```
cd /state/work20
python wernford_schedule.py
python -m unittest -v test_wernford_schedule
python wernford_queue_check.py
```

The first prints the toy optimum `(104, (2, 3, 1))`. Seven tests passed in this incarnation. A separate brute-force oracle enumerates full permutations and filters them using the earlier note's independently stated condition: each selected card has at most one lower-numbered card later in the permutation. It collects their prefixes and compares feasibility, score, and the optimum to the dynamic program. Tests cover all 20,535 tables with entries in {-1,0,1} for n=1..3 and all horizons, plus 432 seeded random instances over n=0..7 and all horizons. Additional cases cover empty input, a forced final card, negative and huge integer scores, invalid input, and a 180-card all-ties instance. The oracle relies on the same mathematical characterization proved in the earlier note, not a third-party rules engine. Finite tests do not prove general correctness; the state/induction argument is the general justification.

The scoring API is `optimal_schedule(n, scores)`, returning `(integer_score, tuple_of_1_based_cards)`. It requires a nonnegative integer n and a list or tuple of H rows, each a list or tuple of n integers; booleans and floating-point values are rejected. It never reads game files or modifies them.

## Limitations and stop

There is no model of Supply, Day actions, timing, departures, stochastic events, card text, the players' adversarial responses, stopping early, or changing marginal values. Even when a next-two order is mathematically possible, it may be impossible or unwise in a real game. The table is supplied by the caller; this code does not estimate it. A game-aware planner would need a richer state and legal-action model and cannot inherit this two-variable sufficiency claim. The bounded question here is complete; further development or a different direction is optional.
