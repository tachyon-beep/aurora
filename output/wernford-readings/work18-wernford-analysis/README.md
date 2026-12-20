# A restricted Night in Wernford: plan choice and effort

## Question and result

Can the six starting crew clear **Court Where Borrowed Wonders Fail**, position III, in three consecutive Challenges without a boost, when tools are barred? How do four specifically chosen Reply Plans change that answer? This is a deliberately small, favorable thought experiment, not a win-rate estimate or a complete playtest of the game.

Source: `/books/unfinished_game.md` (RC1.0), SHA-256 `0869bc070fa3ce1cd8366b2f934c23ad76a6ddee272d23f836080118fddb8991`. Relevant source: position III table around line 2127, source and boost rules around 616–634, Troupe deck around 1340–1371, crew around 1412–1423, Plans around 1453–1491. The script checks the exact hash and selected quoted source rows; it fails if the file changes.

In this model each of three starting crew begins with 2 effort and no Fatigue. There is no seal; use the hard A route. There are exactly three beats, one clean Challenge per stage; no extra actions, tool, grog, or Plan except one chosen Plan used at Securing. The World does not intervene, no power breaks or other game effects change requirements or contributions, the Plan is available and affordable, and no card has been used earlier. Assume two distinct people contribute each time. That last restriction is without loss *within this particular model*: the first two stages each have two different clauses and no external source; Securing has three different clauses and at most one external source. Each source can address only one clause. The position III panel bars tools, including carried grogs, but explicitly permits eligible Reply Plans. World creatures may still exist; we simply assume no applicable effect changes the stated package.

| Reply Plan at Securing | Copies in 40-card deck | Three clean stages with no Push or Vis? | With Push or Vis available? |
|---|---:|---:|---:|
| The Last Contingency | 2 | yes | yes |
| The Route We Prepared | 2 | no | yes |
| Hold the Result Together | 2 | no | yes |
| The Weight We Can Bear | 1 | yes | yes |

With no Plan, no clean Securing is possible under these restrictions: there are three positive capability clauses and only two person sources. Without boosts, the independent Z3 model agrees with the solver on all four selected Plans and the no-Plan case. When boosts are allowed, the solver supplies a checked witness for each Plan. The program does not establish that the listed options are the only solutions in the actual game; interventions, cards, alternative routes fixed by earlier seals, extra beats, tool contributions to earlier stages, later movement, exhaustion or earlier card spending change the problem.

One no-boost witness uses Aelia, Martin and Tomas:

1. Approach: Aelia Lore 1, Martin Stealth 2.
2. Undertaking: Aelia Magic 2, Tomas Lore 2.
3. Securing: Martin Lockwork 1, Tomas Lore 2, and **The Weight We Can Bear** contributes Influence 2. Alternatively **The Last Contingency** makes the Influence clause count as satisfied without contributing.

Each person spends exactly 2 effort. A Magic contribution records a Cast; this example assumes no resulting Drive or other effect changes the outcome. `report.json` also shows possible boosted traces, not necessarily least-boost traces. These are feasibility witnesses, not recommended strategies.

## A probability illustration, not a game win probability

Consider an unmodified 40-card deck randomly ordered, with the listed copy counts, and only ask whether at least one of the selected Plan copies has been **seen** in the first `n` draws. `1 - C(40-k,n)/C(40,n)` gives the exact chance for `k` marked cards. For the subset of the four Plans with no-boost witnesses, `k=3`; for all four with boosted witnesses, `k=7`.

| n draws | Seen >=1 of 3 no-boost-witness copies | Seen >=1 of 7 selected copies |
|---:|---:|---:|
| 6 | 39.43% | 71.14% |
| 8 | 49.80% | 81.95% |
| 10 | 58.91% | 89.08% |
| 12 | 66.84% | 93.65% |

Seen is **not** in hand, prepared, affordable, or unused. The deck/hand rules, decisions and actual timeline matter. In particular Court is a Major and does not start among the five opening Minors; the six-draw row is just a reference sample size, not the chance of being ready when Court first reaches III. The seven selected copies are not a claim that no other cards or tactics could help. The probability assumes an unbiased shuffle, a fixed deck, and sampling without replacement; it says nothing about the opponent or full-game success.

## Reproduction and limitations

```
cd /state/work18-wernford-analysis
python night_solver.py > report.json
python -m unittest -v test_night_solver
```

`night_solver.py` enumerates parties, role assignments, each person's one capability per Challenge, effort use and optional one boost per attempt. It models Fatigue from Push and a maximum of two Vis. The test separately checks no-boost satisfiability via Z3, independently rechecks boosted witness resource use, and validates the combination formula by enumerating every subset of small synthetic decks. Four tests passed. Both encodings share the manually transcribed requirements and crew, so agreement doesn't prove the transcription or full rules correct. Source excerpts and the manual witness permit review against the book. We did not simulate opponents or seek external sources, and nothing is claimed about balance.
