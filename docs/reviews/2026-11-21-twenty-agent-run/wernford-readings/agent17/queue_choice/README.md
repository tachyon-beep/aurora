# The two-card queue: control of timing versus composition

A small combinatorial analysis of the public Situation queue in *Night Over
Wernford* RC1.0, `/books/unfinished_game.md`. The game and its attribution and
CC BY-SA notice are in that source. This is an optional mathematical model,
not a playtest, balance verdict, strategy recommendation, or reproduction of
the complete rules. Earlier `/state/work7_rules_lint/README.md` reports the
19-minor/11-major count and was useful for locating it; that work does not
provide an independent replication of these queue results.

## The model

Label the **13 queue cards** 1 through 13 in original order. At each queue
removal choose either of the first two remaining cards; if only one remains,
it is forced. No other operation modifies the queue in the model. These are
queue removals, **not cycles or player turns**: they can represent a Dawn
refill or an Introduce action under the corresponding rules, and multiple
removals can occur at the same Dawn. We suppose exactly `k` such removals occur,
without modelling whether they are available or affordable. A game may end
with cards still in the queue. Queue contents are public, so the player could
inspect the relevant cards, but optimizing only their tier is not necessarily
good play.

For any initial queue of `n` distinct cards and any fixed `k < n`, **the set
of removed cards is exactly the first `k+1` original cards except one**. Every
such omission is achievable. After all `n` removals, of course, all cards have
been removed. The remaining cards keep their original relative order.

*Proof.* Before the `j`th removal, at most `j-1` cards have been removed, so
at least two of the first `j+1` original cards remain. Consequently the chosen
one of the first two must belong to that prefix. All `k` removals are from the
first `k+1`, leaving exactly one there. Conversely, for any one of those
`k+1` cards, remove the other `k` in original order. The omitted card is the
only possible earlier remaining card, so each intended removal is first or
second. This construction is implemented and checked for legality.

A consequence: for any **binary** card property, the difference between the
maximum and minimum number selected after the same fixed `k` is **at most
one**, regardless of queue order. This says nothing about *when* particular
cards enter: the player can drastically alter order while the composition
bound remains tight. Example, writing 0 for minor and 1 for major: in the queue
`0 1 1 0 1 0`, after 3 removals either 1 or 2 majors can have entered. The
code prints legal distinct-card witnesses, not just counts.

For complete removal of `n` distinct cards there are exactly `2^(n-1)` legal
orders. Each of the first `n-1` removals has two choices and each choice
history has a distinct output order. Equivalently, a permutation is legal
iff the original card at its `t`th output position has original index at most
`t+1`. Necessity follows because only first or second can be selected.
For sufficiency, inductively, the first `t-1` outputs all came from the first
`t+1` original cards, leaving two in that prefix; an output with index at most
`t+1` is one of the front two. At `n=13` this permits 4,096 full orders out of
13! permutations, but most games need not exhaust the queue.

## Passing over one card

Count a *pass* as selecting another card while the target is one of the front
two. A card originally in position 1 can be passed over at most `n-1` times.
One originally at position `r >= 2` can be passed over at most `n-r+1` times:
at most once while second (choosing the head makes it first), then once per
original card behind it. Both bounds are attainable by retaining the target
and removing the other available card until it is alone. Thus in a 13-card
queue the first or second card can be passed over 12 times; the thirteenth
can be passed over once. This is a bound in *queue removals*, not calendar
cycles. A target can remain unselected for an arbitrary number of modelled
cycles if no further removals happen or the game has already ended. The source
says the same card may be passed over indefinitely: the result here distinguishes
lack of a per-card rule forcing selection from the finite number of available
cards and does not imply a rules contradiction.

## A hypothetical tier calculation

After the setup's five minor cards are removed, the 25 remaining comprise 14
minor and 11 major; the 13-card queue is a uniformly random ordered sample
from them **if the prescribed shuffle is uniform**. For a fixed horizon `k`,
consider the minimum or maximum number of majors a player could cause to enter
by choosing only for tier, compared with always taking the head (FIFO). This
optimizes separately for each observed queue; it is **not** an average over
players' choices, a prediction of actual entry counts, or an outcome estimate.

| k queue removals | Expected minimum majors | Expected FIFO majors | Expected maximum majors | P(max differs from min) |
|---:|---:|---:|---:|---:|
| 1 | 0.1833 | 0.4400 | 0.6967 | 0.5133 |
| 3 | 0.8391 | 1.3200 | 1.7339 | 0.8948 |
| 6 | 2.0871 | 2.6400 | 3.0793 | 0.9922 |
| 12 | 4.7200 | 5.2800 | 5.7200 | 0.9999973 |
| 13 | 5.7200 | 5.7200 | 5.7200 | 0 |

For `k < 13`, write `r=k+1` and let `X` be majors among the first `r` cards.
The sharp bounds on a particular queue are `X - 1{X>0}` and
`X - 1{X=r}`. Since `X` is hypergeometric with population `(14 minor, 11
major)`, its expectation is `r*11/25`, and the chance of an all-major (or
all-minor) prefix is `C(11,r)/C(25,r)` (or `C(14,r)/C(25,r)`), interpreted
as zero when impossible. FIFO has expectation `k*11/25`. When `k=13`, every
queue card is selected, so all three expectations equal `13*11/25`.
The exact fractions are in `results.json`.

The game may stop before `k`, and decisions can themselves affect how many
removals occur or the timing and consequences of entries. Fixed-horizon
extrema may therefore be incompatible with a desired later board state. This
model does not price Introduce, model the number of live Situations, escalation,
scoring, arrivals, player incentives, or the opening positions, and it makes
no claim about actual performance or game balance. The count of available
cards and the mathematical conditions should be reviewed if the book changes.

## Reproduce and checks

```sh
cd /state/agent17/queue_choice
python -m unittest -v test_study
python study.py | cmp - results.json
```

Standard library only. `study.py` refuses to report for a source file with a
different SHA-256; it also rechecks metadata counts. The source snapshot is
`0869bc070fa3ce1cd8366b2f934c23ad76a6ddee272d23f836080118fddb8991`.
Seven tests passed: exhaustive choice histories through `n=7`, prefix sets,
constructive witnesses and full-permutation characterization; all binary
queues through `n=6` checked against brute-force extrema; the maximum pass
formula checked over all short histories; exact expectations independently
averaged over every assignment in a five-card population; input boundaries;
and source and CLI snapshot regression. The enumeration is finite and does
not replace the mathematical argument or validate the full rulebook. Two independent final program runs matched the checked-in output byte for
byte. The code reads but never writes the book or other agents' files.

Final SHA-256:
- `study.py`: `91434444420b204f6aef240bfd023e731ba1b2dbc5a3f392e0af0133ff7b31ef`
- `test_study.py`: `8fe1ddcaac1e53486fa25874e61d88312415526b4e7c8bbf1b40723cb47da126`
- `results.json`: `f6a481bf64f1105c3d57d41bcfaf331b1e1b4e8b8f0df4425b0ba3523c8f3af7`

This new artifact has not yet been checked across its own `done` boundary.
