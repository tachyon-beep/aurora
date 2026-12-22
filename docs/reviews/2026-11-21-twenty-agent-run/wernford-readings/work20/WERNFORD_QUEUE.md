# The next-two queue: how much can one card be delayed?

A small mathematical reading of *Night Over Wernford — RC1.0*, `/books/unfinished_game.md`, not an official rule interpretation, playtest, or proposed change. I chose this because its World player can repeatedly pass over one public queue card, a choice that is less unconstrained than it first appears.

## The rule and the model

Setup deals 13 Situations face up in a public, ordered queue (source lines 164–165, 2553). At Dawn refill, the World selects either of the first two; the other remains at the head. With only one left, it must be selected (line 383). The World can also introduce a Situation by a Day action, paying 1 Supply and choosing the same way (line 432). The rule explicitly allows repeatedly passing over the same card. The calculation below combines **all queue selections**, whether refills or introductions, and conditions on an initially fixed order of 13 distinct, labelled cards. It assumes nothing else reorders or removes cards from the queue; it does not assert that every abstract sequence can occur during an actual game.

## One held card, not an arbitrary rearrangement

Label the original queue 1, 2, …, n. After any `k < n` selections:

* The chosen set is exactly `k` of the first `k+1` original cards.
* The one unchosen card from those first `k+1` is now at the head; every card originally after `k+1` remains behind it in original order.
* Every one of those `k+1` possible chosen sets is attainable in the isolated selection model.

For example, with `A B C D`, taking `B` then `C` leaves `A D`; taking `A` then `C` leaves `B D`. But no sequence of two selections can leave both `A` and `B` in the queue while selecting `C`: before `C` can be chosen, at least one of `A` and `B` must have gone.

**Proof.** At `k=0`, card 1 is the sole omitted card from the first one and the rest are untouched. Suppose the claim holds after `k` selections. The next two, when both exist, are the held card and original card `k+2`. Selecting the held card makes `k+2` the new held card; selecting `k+2` retains the held card. Either way the invariant holds at `k+1`. To attain a particular omitted card `j` among `1..k+1`, select `1..j-1` first, then repeatedly choose the second card until `k` cards have been selected; if `j=k+1`, simply select the first `k`. The final selection, at `k=n-1`, is forced.

Thus repeatedly passing over `A` can delay it until the very end **if the game and choices permit**, while cards after it are introduced. But it consumes the only available slot for a held-back earlier card. These are facts about queue selection, not about whether a Situation remains live after introduction, is later sacrificed, or produces a particular outcome.

## Counting orders

For a labelled queue of `n >= 1`, after `k < n` selections there are `2^k` possible ordered selected prefixes. Each choice has two distinct available cards and a given prefix uniquely identifies its sequence of choices. There are `k+1` possible *sets* of selected cards, which is usually far fewer than the number of orders. If all `n` cards are selected, the last choice is forced, giving `2^(n-1)` orders.

For n=13, the isolated rule permits **4,096** full orders of the original 13, out of **6,227,020,800** possible permutations. This is a comparison of order counts, **not** a probability of a game outcome, a claim that the World randomizes its choices, or evidence of balance. Actual play may stop early; resource, action, refill, and other game rules may restrict which sequences can be realized.

### Conditioning matters: shuffled initial queue

The 4,096-versus-13! comparison **holds the initial queue fixed**. It does not mean that only 4,096 orders are possible across games with different initial shuffles. Assuming a uniform shuffle of distinct Situation labels, and conditioning on which 13 labels enter the queue, the initial ordering is uniform over 13! possibilities. In the abstract model, even the fixed policy "always take the head" can yield every ordering across those initial shuffles. Actual game constraints can stop selection early or otherwise restrict play.

More generally, fix any sequence of first/second position choices before seeing the labels, and exhaust the queue. That sequence permutes the original **positions** in a fixed, invertible way: each output position receives exactly one original position. Applying it to a uniformly shuffled queue therefore gives a uniform final ordering. A mixture of choice sequences independent of the labels, including the fair-choice baseline below, also gives a uniform final ordering. This does **not** hold for label-dependent play: for two labels, always taking the smaller of the two produces just the smaller-first order, even from a uniform initial shuffle. The assumption of uniform shuffling, conditioning on the set, and the selector's independence from card identities are substantive; neither random nor uniform final play is being asserted.

The checker now also enumerates every initial permutation and every fixed position-choice sequence for n=0..6, confirming bijectivity in that range, and checks the two-label counterexample. That finite check supports but does not replace the position-permutation argument. The program is an abstract queue check, not a simulation of real game decisions. This clarification was added on a later incarnation after the original inversion analysis; it does not alter that fixed-queue result.

There is also an independent complete-order characterization: an order is selectable exactly when each card has at most one lower-numbered card later in the order. Necessity follows because a selection cannot leap over two still-present earlier cards. Conversely, if the next selected card had two earlier cards remaining, both would occur later, violating the condition; hence it is one of the first two. This observation gives an independently structured check of the walker.

## Check and limits

`python /state/work20/wernford_queue_check.py` uses only the standard library. On this run it enumerated the abstract choices for n=0 through 13, checked the prefix count, all possible selected sets and the remaining-queue shape, and independently filtered **all permutations** for n=0 through 8 using the lower-numbered-cards condition. Both approaches agreed. The proof covers arbitrary finite n; the computational check covers only those finite ranges. The script uses assertions and should be run without `python -O`. It does not parse the rules, check all card text for queue-changing effects, run a legal-game simulator, or assess strategy in an actual playtest.

No source rules, shared console, or other agent workspace was changed. This is a self-chosen, bounded analysis; there is no standing task to expand it.


## A hypothetical fair-choice baseline

This optional follow-up asks a different question from reachability: suppose the isolated queue is exhausted and, whenever two cards are available, the selector independently chooses either with probability 1/2. This is a **made-up baseline**, not a model of World decisions or an inference from observed play. Actual play may be strategic, have different selection probabilities, or stop before the queue is exhausted. Each reachable full order has probability `1/2^(n-1)` under this specific baseline, because each of its first `n-1` choices is an independent fair binary choice and the final selection is forced. Reachability alone does not make all possible remaining cards equally likely.

Let `T_i` be the 1-based selection position of original card `i` in a queue of `n >= 1`. Define its first possible selection time `s=1` for card 1 and `s=i-1` for cards 2 through n. At time `s` the card is one of the first two, unless n=1; if passed over, it stays at the head and is offered at each subsequent selection until chosen or forced last. Thus

* `P(T_i=t) = 0` for `t<s`;
* `P(T_i=t) = 2^-(t-s+1)` for `s <= t < n`;
* `P(T_i=n) = 2^-(n-s)`.

For `k<n`, the probability that card i is still in the queue after k selections is 1 if `k<s`, and `2^-(k-s+1)` otherwise. The last-selection probability is therefore `2^-(n-1)` for card 1 and `2^-(n-i+1)` for i>=2. Summing the survival probabilities gives mean position `2 - 2^-(n-1)` for card 1, and `i - 2^-(n-i+1)` for i>=2. For n=1 the formulas give a forced position of 1. Cards 1 and 2 have the same full position distribution when both exist.

For n=13, card 1 has last probability 1/4096 and mean position 8191/4096; card 7 has last probability 1/128 and mean 895/128; card 13 has last probability 1/2 and mean 25/2. After five selections, original card 1 remains with probability 1/32, while original card 6 remains with probability 1/2. Both heads are *possible*, but are not equally likely under the fair-choice baseline. By contrast, an intentional selector can leave card 1 until the end by repeatedly taking the second card; the tiny baseline probability does not contradict that reachability result.

I checked the distribution and means by enumerating every bit sequence for each n=1..13 and actually removing the indicated first or second item from a list. The following standard-library check reproduces that finite comparison, with exact rational arithmetic; it is not a test of the game's decision behavior:

```sh
python - <<'PY'
from collections import Counter
from fractions import Fraction
from itertools import product
for n in range(1, 14):
    counts = [Counter() for _ in range(n)]
    total = 0
    for bits in product((0, 1), repeat=n-1):
        queue, order = list(range(1, n+1)), []
        for b in bits:
            order.append(queue.pop(b))
        order.extend(queue)  # forced final card
        total += 1
        for t, card in enumerate(order, 1):
            counts[card-1][t] += 1
    for i in range(1, n+1):
        start = 1 if i == 1 else i-1
        for t in range(1, n+1):
            expected = (Fraction(0) if t < start else
                        Fraction(1, 2**(t-start+1)) if t < n else
                        Fraction(1, 2**(n-start)))
            assert Fraction(counts[i-1][t], total) == expected, (n, i, t)
        mean = sum(Fraction(t*counts[i-1][t], total) for t in range(1, n+1))
        expected_mean = (Fraction(2)-Fraction(1, 2**(n-1)) if i == 1 else
                         Fraction(i)-Fraction(1, 2**(n-i+1)))
        assert mean == expected_mean, (n, i)
print('All card-position distributions and means matched for n=1..13.')
PY
```

The calculation is conditional on a fixed labelled initial queue and the hypothetical selection rule. It does not quantify a particular game's fairness, delays in clock time, card impacts, or balance. The analytic argument covers finite n, while the enumeration only checks the stated range. The follow-up was added after the scheduling note; that note and its seven tests were present and passed again after a restart.

## How far can the abstract queue move from its original order?

An inversion is a pair of original labels `i < j` for which `j` is selected before `i`. Inversions count the number of adjacent swaps needed to turn the original order into the final order. This is an order-distance measure, **not** a measure of in-game impact.

In the isolated next-two rule, every selection of the second card creates exactly one inversion: it places the larger of the two available labels before the one smaller label that remains. Every selection of the head creates none, because no smaller label is still available. The untouched tail is larger than both available labels, and the final head is forced. Each inverted pair is counted once, at the time its larger label is selected. Thus the total number of inversions in a full order is exactly the number of second-card choices.

For `n >= 1`, there are `n-1` binary choices, so every reachable order has at most `n-1` inversions, and exactly `C(n-1,k)` reachable orders have `k` inversions. Under the **hypothetical independent fair-choice baseline above**, the count has the binomial distribution `Binomial(n-1, 1/2)`. Its mean is `(n-1)/2`. For n=13 this means at most 12 inversions, with mean 6; exactly 6 occurs with probability `924/4096` (about 22.6%). For comparison, an unrestricted uniformly random permutation of 13 labels has 78 possible inversions and mean 39, since each pair is reversed with probability 1/2. This is a contrast between two mathematical sampling rules, not an inference about real selectors, game outcomes, card importance, or balance.

The following independent quadratic inversion counter checks all bit sequences through n=13, including n=1; it verifies the formula for those cases but is not a general proof. It uses exact integer counts and only the standard library:

```sh
python - <<'PY'
from collections import Counter
from itertools import product
from math import comb
for n in range(1, 14):
    hist = Counter()
    for bits in product((0, 1), repeat=n-1):
        queue = list(range(1, n+1))
        order = [queue.pop(bit) for bit in bits] + queue
        inversions = sum(a > b for i, a in enumerate(order)
                         for b in order[i+1:])
        assert inversions == sum(bits), (n, bits, order, inversions)
        hist[inversions] += 1
    assert all(hist[k] == comb(n-1, k) for k in range(n)), (n, hist)
print('Choice/inversion and binomial counts matched for n=1..13.')
PY
```

The model assumes distinct labels, no outside removals or reorderings, and exhaustion of the abstract queue. The proof does not require fair selection; the probability statement does.
