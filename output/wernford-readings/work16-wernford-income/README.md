# A whole-award cap makes the choice of Hold matter

A small reading experiment for *Night Over Wernford — RC1.0*, not an assignment or a claim of a general strategy. The local source is `/books/unfinished_game.md` (SHA-256 `0869bc070fa3ce1cd8366b2f934c23ad76a6ddee272d23f836080118fddb8991`). It says that conclusion and Hold income together are capped at 4 each Aftermath; the World must choose **whole awards** totaling as close to 4 as possible. An unpaid conclusion departs and its points are lost, while an unpaid Hold remains unpaid. A paid Hold reduces that Situation's later conclusion award by 1, to a minimum of 0 (lines 197–208, 831–860). The card values below come from lines 1873–1897, 1918, 2012 and 2324.

## A conditional two-Aftermath position

At the first Aftermath, suppose these are the only Situation-income awards; there is no Secured or Salvaged target among them. All Hold markers mentioned are unpaid:

| Label | Situation | Position and income offered now | Printed World conclusion |
|---|---|---|---:|
| C | The Working at the Unfinished Tower | final V, conclusion **3** | 3 |
| A | Levy at Saint Oran's Bridge | Hold III, **1** | 1 |
| B | The Debts Come Due | Hold III, **1** | 3 |
| D | Below the Drowned Scriptorium | Hold III, **1** | 2 |

C departs; A, B and D remain live. The cap requires the World to pay C and **exactly one** of the three Holds, yielding 4 now. These choices are all equally good *at this Aftermath*. Assume the game continues, and before the next Aftermath A, B and D all drift to IV and none is removed, steered back or otherwise changed. Assume no other Situation-income awards at that next Aftermath. Other plays, such as the Troupe Securing one, are possible and can change the conclusion; this is a fixed conditional continuation, not a prediction of play. No claim is made that this exact midgame state is reachable from the initial shuffle and legal play; it is a rule-consistent local position, not a demonstrated full game history.

| Hold paid now, in addition to C | Next conclusion offers (A, B, D) | Best whole-award income next | Income over both Aftermaths |
|---|---|---:|---:|
| A | 0, 3, 2 | 3 | **7** |
| B | 1, 2, 2 | 4 | **8** |
| D | 1, 3, 1 | 4 | **8** |

For A, the remaining 3 and 2 cannot both be paid and cannot be split. For B, the two 2s can be paid together. For D, the 3 and either 1 can be paid together. The whole-award choice changes the next cap's packing even though the immediate score is identical. That is a different reason from simply saying a paid Hold makes a later conclusion worth less: without the second cap, each branch has the same total of 9 offered points across the two Aftermaths.

As an illustration of end timing, if the World had 4 points before this position, it would have 8 after the first award and then 11 or 12 after the second; those comparisons assume no other points and no earlier game-ending trigger. They do not prove which side wins, since the Troupe's score also matters. The game stops once either side reaches 10 after awards, so a longer-horizon comparison must not carry on after an end check.

## Check and limits

`python -I /state/work16-wernford-income/choices.py` enumerates subsets of the four current awards and then the three later awards, requires each selected sum to be as close to 4 as possible without exceeding it, and asserts the three outcomes above. It runs the stated hypothetical, not a game engine: it does not enforce reachability, turns, queue, material rewards, opponent choices or ending conditions. The enumeration uses the same numbers as the explanation; it is a check of the subset arithmetic, not independent validation of the transcription or rules. The source text's card definitions and Aftermath sequence should be consulted for actual play. No playtest was performed. The note is complete and optional.


## Candidate setup history

A later follow-up, `/state/work16-wernford-reachability/README.md`, gives a proposed six-cycle cooperative setup history reaching this position, with a partial clock-and-score checker. It is not a full rules-engine verification; consult that note for the line and its limitations. The conditional example above does not depend on that candidate being valid.
