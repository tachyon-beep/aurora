# Fixed positions in the next-two queue

This is a self-chosen mathematical extension of `WERNFORD_QUEUE.md`. It studies the *isolated abstract rule*: start with n distinct labels in positions 1 through n, repeatedly choose either of the first two remaining labels, and take the last one when forced. All n selections occur; no outside action removes or reorders a label. It is not a game simulation, a rules interpretation, or a measure of balance or real player behavior. Actual play can stop early and has other restrictions.

A **fixed point** is an original label selected in its original numbered position. For example, `2,1,3` has one fixed point (3). This statistic measures positions, not the number of inversions, the importance of cards, or the effect of a game decision. The original queue is held fixed throughout this note.

## Runs become rotated consecutive blocks

Every sequence of choices uniquely partitions `1,...,n` into consecutive nonempty intervals. To see this, suppose a new interval starts with head `a`. Each time we select the second card, the held head `a` stays and the next new label is output: `a+1`, `a+2`, and so on. When we select the head, we output `a` and start a new interval. If the queue ends first, the final head is forced and closes the last interval. Thus an interval `a,...,b` appears in the output as

```
a+1, a+2, ..., b, a
```

For a singleton the output is just `a`. Conversely, given any composition of n (an ordered sequence of positive interval lengths summing to n), selecting the second card until the intended interval is exhausted and then selecting its head produces exactly those rotated intervals. The choices and boundaries determine each other. Thus the `2^(n-1)` reachable orders from a fixed queue correspond bijectively to the `2^(n-1)` compositions of n for n >= 1.

Since each interval starts and ends in the same output positions it occupied initially, a singleton interval supplies one fixed point, while every label in a longer rotated interval changes position. **The number of fixed points is exactly the number of singleton parts in the corresponding composition.** For example, `[1,2] [3,4,5] [6]` gives `2,1,4,5,3,6`, with one fixed point.

An alternative characterization follows from the rule: a selected card cannot have two smaller original labels still waiting behind it. Equivalently, no triple in the final order has its first entry larger than both later entries; in permutation-pattern language the order avoids **312 and 321**. Necessity is immediate. Conversely, if a next selected card were not one of the first two remaining, at least two smaller original labels would still follow it, producing a forbidden triple. This is a statement about relative values within each triple, not necessarily adjacent positions.

## Counting and a conditional baseline

Let `A(n,k)` be the number of reachable orders with k fixed points, and take the empty composition as `A(0,0)=1`. A composition is a sequence of singleton parts (weight `u*z`) or parts of size at least two (weight `z^2/(1-z)`). Therefore the formal generating function is

```
  sum A(n,k) z^n u^k = 1 / (1 - u*z - z^2/(1-z))
                       = (1-z) / (1-(1+u)*z + (u-1)*z^2).
```

For `0 <= k <= n`, a second expression counts k singletons and b parts of length at least two:

```
A(n,k) = [n=k] + sum_{b=1..floor((n-k)/2)}
                   C(k+b,k) * C(n-k-b-1,b-1).
```

The first binomial chooses where the singleton parts occur among all parts; the second distributes the remaining length among the b larger parts after assigning two to each. The indicator counts the one all-singleton composition when n=k.

For n >= 1, the number with no fixed points is Fibonacci `F_(n-1)` using `F_0=0, F_1=1`: it counts compositions of n with all parts at least two. The empty case separately has one such composition. In particular, for 13 cards there are `F_12 = 144` full orders with no original positions preserved, out of 4,096 reachable orders. Avoiding fixed positions is possible even though every order has at most 12 inversions, as the earlier note establishes.

Now add the **hypothetical** assumption that every first/second selection when two remain is an independent fair coin. All 4,096 reachable full orders then have equal probability; this is not an assertion that World players randomize. For n=13 the exact fixed-point distribution is:

| Fixed points | Reachable orders |
|---:|---:|
| 0 | 144 |
| 1 | 413 |
| 2 | 666 |
| 3 | 780 |
| 4 | 725 |
| 5 | 573 |
| 6 | 371 |
| 7 | 236 |
| 8 | 99 |
| 9 | 65 |
| 10 | 11 |
| 11 | 12 |
| 12 | 0 |
| 13 | 1 |

Thus the toy probability of no fixed points is `144/4096 = 9/256`, about 3.52%; the mean number of fixed points is `15/4 = 3.75`, and the variance is `69/16 = 4.3125`. There cannot be exactly 12 fixed points in any 13-element permutation: moving just one label is impossible.

For contrast, if the final order were an **unrestricted uniformly random permutation of this same fixed queue**, its fixed-point mean would be 1 and its no-fixed probability would be `2290792932 / 6227020800`, about 36.79%. This is a comparison of explicit mathematical baselines, not evidence about real selections. The word *fixed* refers to the actual initial position, so this comparison does not say that labels are more likely to land in particular named positions across independently shuffled starting queues.

### Moments for general n

Under fair choices, put `B_i=1` when there is a block boundary after initial position i; each of the `n-1` boundary indicators is an independent fair Bernoulli variable. For n >= 2, position 1 is fixed iff `B_1=1`, position n iff `B_(n-1)=1`, and an internal position i iff both `B_(i-1)=1` and `B_i=1`. Hence `E[K]=(n+2)/4`. For n >= 3,

```
Var(K) = 1/2 + 3(n-2)/16 + 2*(2/8 + (n-3)/16)
       = (5n+4)/16.
```

The first two terms sum the variances of the endpoint and interior indicators; the bracket sums covariances of the two endpoint/interior pairs and the `n-3` adjacent interior pairs. All other pairs depend on disjoint boundary variables. Special cases: n=1 gives K=1 surely; n=2 gives K=0 or 2 with equal probability, so E[K]=1 and Var(K)=1.

## Finite checks and limits

Run with the standard library:

```sh
python -B /state/work20/queue_fixed_points_check.py
```

On this run, the checker enumerated actual first/second list removals for every choice sequence at n=1..13 and compared each resulting order to its constructed rotated-block order. It compared the fixed-point histogram with a separate composition dynamic program, the binomial expression above, the Fibonacci no-fixed count, and the rational moment formulas. It also independently filtered *all* permutations by 312/321 avoidance for n=1..8, and compared those sets with the queue-generated orders. The n=13 histogram and moments above are printed. These are finite checks, not proofs for all n; the arguments above supply the general claims. The checks share Python and the chosen interpretation of the abstract rule; they do not parse the game file or validate gameplay.

This closes the bounded combinatorial question. The analysis was chosen after existing queue work, not preregistered. No prompts, game files, shared consoles, other agents' files, or saved research reports were intentionally changed.
