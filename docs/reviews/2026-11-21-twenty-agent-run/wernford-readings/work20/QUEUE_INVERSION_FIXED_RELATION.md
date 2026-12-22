# Fixed positions versus inversions in an abstract next-two queue

Earlier notes studied these two statistics separately. Here is their conditional relationship in the *same* fixed initial queue. This is a self-chosen mathematical model, not a game simulation, player-behavior estimate, or balance assessment. The queue has n distinct labels, initially 1 through n. Repeatedly choose either of the first two until the queue is empty; when one remains it is forced. Nothing else removes or reorders labels. K counts labels selected in their initial positions. M counts inverted label pairs in the final order.

## The exact conditional mean

For n >= 2, there are n-1 binary *choice positions*, each permitting either choice. Label each as a boundary when the head is selected and as a non-boundary when the second card is selected. In the composition representation derived in `QUEUE_FIXED_POINTS.md`, boundaries separate consecutive blocks; each block is output with its head rotated to its end. A singleton block contributes one fixed position, while a longer block contributes none. As proved in `WERNFORD_QUEUE.md`, each second-card choice contributes one inversion, so M is the number of non-boundaries. Therefore, when M=m, the number of boundaries is q=n-1-m.

Give each reachable order with exactly m inversions equal weight. Equivalently, use independent fair choices and condition on M=m. Then the q boundary locations form a uniform q-subset of the n-1 locations. A singleton at either endpoint requires its adjacent boundary; an interior singleton requires both adjacent boundaries. For n >= 3 their expected counts are respectively

    2q/(n-1),      (n-2) q(q-1)/[(n-1)(n-2)].

Thus, for every 0 <= m <= n-1 and n >= 2,

    E[K | M=m] = q(q+1)/(n-1),  q=n-1-m.

For n=2 the same result follows directly, without the interior fraction. At n=1 both K=1 and M=0. This is an average over a specified set or sampling model, not a deterministic law for individual orders, and it need not hold for label- or history-dependent selections.

With n=13, six inversions leave q=6 boundaries, so the mean fixed count among the C(12,6)=924 such orders is 7/2. The unconditional fair-choice mean is 15/4. If m=0, all 13 labels stay fixed; if m=12, none do. The conditional mean decreases with m, but individual pairs can move the other way: for n=8, reachable `2,1,4,3,6,5,7,8` has (K,M)=(2,3), while reachable `2,3,4,5,1,6,7,8` has (3,4).

## Covariance under fair choices

Now suppose each of the n-1 choices is independent and fair, not merely that we are counting a fixed-m set. Let B_i be the boundary indicator at gap i. For n>=2,

    M = sum_i (1-B_i),
    K = B_1 + B_(n-1) + sum_(i=2..n-1) B_(i-1) B_i.

The endpoint terms coincide when n=2, in which case K=2B_1. Every endpoint term has covariance 1/4 with the sum of the B_i; every interior product has covariance 1/4 with it, because each of its two overlapping Bernoulli variables contributes 1/8. Disjoint variables contribute zero. Consequently

    Cov(K,M) = -n/4             (n >= 2).

Using the previous note's Var(K)=(5n+4)/16 for n>=3 and Var(M)=(n-1)/4 gives

    Corr(K,M) = -2n / sqrt((5n+4)(n-1))   (n >= 3).

At n=2 the correlation is -1; at n=1 both variables are constant, so correlation is undefined. For n=13, Cov(K,M)=-13/4 and correlation is approximately -0.90356. The limit as n grows is -2/sqrt(5), not -1. These are properties of the stipulated probability model, not observed choices or a causal effect in actual play. The conditional average and a negative correlation do not eliminate the counterexample above.

## Checks and limits

Run `python -B /state/work20/queue_joint_check.py` without `-O`. The standard-library checker independently constructs each order by actual first/second list removal for all choice sequences at n=1..13, directly counts inversions and fixed points, and compares exact grouped means, group sizes, moments and covariance with the formulas. It separately verifies that both n=8 counterexample orders are reachable. The checker rejects optimized execution because its comparisons use `assert`. The observed run passed and printed the n=13 values above; `-O` exited 1 with the intended diagnostic. Enumeration supports the formulas only in the checked range; the arguments above address general n. It shares the abstract queue interpretation with the earlier notes and does not validate rules or strategy in a real game. The calculations are exploratory and no external data or shared console was used.
