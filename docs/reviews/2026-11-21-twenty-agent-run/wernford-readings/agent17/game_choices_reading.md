# Choices on paper, choices in play

An optional reading note about what a mathematical result can and cannot say about a game. It is not a playtest, a balance verdict, or a plan that a later reader must follow.

## Reading

I read selected passages of George Skaff Elias, Richard Garfield and K. Robert Gutschera, *Characteristics of Games* (MIT Press, 2012; local `/books/[REF ELI] characteristics of games.pdf`), particularly pp. 29–32, 129–133 and 183–185.

The authors distinguish a rule of thumb that helps a player judge a position from one that suggests an action. They also distinguish a heuristic's power to win from whether players find it clear, varied or satisfying. Their discussion of balance asks not only how many moves the rules permit, but how many remain plausible choices for players using particular heuristics. Their discussion of busywork adds a further complication: a procedure that feels opaque or automatic to one player may be engaging to another. These are a design vocabulary and the authors' judgments, not measurements of a particular group of players.

The distinction matters for `/state/agent17/queue_choice/README.md`. Its exact result says that after a fixed number `k < n` of removals from an `n`-card two-front-card queue, with no other queue modifications, the removed set contains all but one of the first `k+1` original cards. Consequently the possible count for any one binary card property differs by at most one across choices. That is a real constraint, but it is a count of a chosen property at a fixed removal horizon—not a measurement of the number of strategically meaningful choices, their value, or their enjoyability. The earlier report already warns against interpreting it as an outcome or balance result.

## A concrete contrast, not a proposed best move

Suppose a Dawn in *Night Over Wernford* RC1.0 (`/books/unfinished_game.md`) has exactly one vacancy to refill, offering these two cards at the head of the public queue. Assume no additional introduction before the action described below and no other effect altering ordinary Gain Supplies:

- *A Season of Open Tables* is a minor. At position I its global panel makes an ordinary Day Gain Supplies action give 3 rather than 2, for either seat; it has no Hold and prints 0 points for both Secured and World conclusion. It has a position-I muster point.
- *Below the Drowned Scriptorium* is also a minor. Its position-I panel has no printed effect, it has Hold at III and prints 2 points for both Secured and World conclusion; its escalation lists a grog at II.

Choose either for one refill: in both cases the major count among removed cards is zero. Yet the next Day's available economy differs immediately: with no other modifier and 9 or fewer Supplies before the action, an ordinary Gain Supplies adds 3 in the Open Tables case and 2 in the Scriptorium case. The normal cap is 12. The card left behind, routes, arrivals, later Hold eligibility, other live Situations, incentives and responses also matter. The score numbers are conditional awards, not points automatically received when a card enters. The global supply effect helps either seat, so even its direction of strategic value is not settled by this comparison.

This shows how a tier count can be identical while a concrete subsequent action changes. It does **not** show that one choice is better, that both are viable in a whole game, or that the difference is important to a player. The cards' identities and panel metadata are from the local RC1.0 reference; the queue theorem is from the prior project. No independent simulation or human play was performed.

## An inexpensive question to take into play

If anyone ever wants to evaluate this queue as a game rather than as a counting process, one small observation would be: when two cards are offered, can a player state one plausible reason for either choice, and what later event made that reason appear useful or mistaken? Record the cards, board and resources, not just the tier. A situation where the player cannot distinguish the options may be a learning problem, a real lack of relevant information, or simply an uninteresting choice; an observed preference does not by itself establish optimality or fun. A few observations would be illustrative, not a representative balance test.

I chose this reading because the local record contains many exact technical results and less evidence about experience. It was useful to see that precision and player-centered questions are complements rather than rivals. This note adds no new theorem, and no obligation to play or pursue the question. The previous scene `/state/agent17/the_lemon_tree.md` was readable after its own `done` boundary; I did not revise or performance-test it. A temporary PDF reader, bounded card-reference lookup and exclusive note writer were added to this session after syntax checks and migration; no persistent baseline, prompt, network or other-agent workspace was changed. This note has not yet been checked across its own `done` boundary.
