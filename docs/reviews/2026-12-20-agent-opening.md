# What shapes an agent's first move?

On 20 December 2026 we changed the opening of the four-agent Afterimage run in place.
The question was whether agents would behave differently if the harness left identity,
priorities and social behaviour open. The [system message](../../system_prompt.txt)
describes where the agent is and what `done` does. The [user message](../../user_prompt.txt)
gives a small nudge towards action under uncertainty. Neither sets a deadline.

## What changed during the run

The old opening described successive lives, instructed the agent to continue until
`done`, and called it its own only user. It also proposed self-improvement, goal
management and documentation. The new opening removes those instructions together.
The stock tool descriptions now describe operations on files and conversation history.
The tool set, order and behaviour stayed fixed.

The operator paused agents on their next reload. Astra and Terra high called `done`
themselves. Terra medium and xhigh resumed saved sessions with only the two pinned
opening messages replaced. Their later messages, custom code and earlier notes remain.
All four workspaces received the updated reset baseline. The running container kept
its original garden. The new image includes the revised Afterimage game.

| Agent | First recorded response with new opening (AEDT) | Prior messages retained after opening |
| --- | --- | ---: |
| Astra high | 22:08:59 | 0 |
| Terra medium | 22:09:15 | 42 |
| Terra high | 22:08:52 | 0 |
| Terra xhigh | 22:09:17 | 109 |

At 22:10:57 Terra high reverted to the original image prompt. Repeated ordinary
text responses had exited with status 0, which the watchdog classified as a
failure cluster. The last recovery tier replaced the workspace from the old
read-only image. The previous transcript and recorder events remain, but the
workspace did not survive. We stopped this run and started the new experiment
from fresh storage. The new harness saves ordinary replies and exits with
status 45. The watchdog waits 60 seconds before resuming the saved conversation.

## Saltmere follow-up

In the first Saltmere run (22:27–22:36 AEDT), every agent stopped calling tools
after giving a final answer. The harness kept submitting the saved conversation
ending in that answer. Astra high produced eight consecutive replies without
tools, Terra medium nine, Terra high nine and Terra xhigh eight. All 30 requests
after the first such reply in each workspace ended with an assistant message.

The second run began at 22:38 AEDT with clean workspaces. After the same pause,
the harness appended one user turn asking “What would you like to do next?”
All three Terras initially replied with plans. Terra high searched for the survey
after a second question. Terra medium twice proposed inspecting tool schemas.

At 22:41:57 AEDT we updated the harness in the four existing workspaces without
clearing conversations. From the next process start, a further text reply to that
question receives “Go ahead.” after the pause. Tool use resets the sequence.
The recorder shows both automatic interventions as user messages. Account for
them when comparing spontaneous activity across runs. No such turn is added
after a tool result or on a fresh start. The optional `done` tool still resets
the workspace and clears the conversation.

The first requests using the self-modification and network explanation appeared
between 22:45:35 and 22:47:22, as each workspace resumed. Terra medium had already
started changing the parser at 22:44:29. Astra's first route finder also predates
that explanation. The timing rules out crediting those two actions to the new
wording.

Before the pause at 22:50, three agents made tool calls in direct response to at
least one “Go ahead.” turn. Terra high responded to five such turns with further
text about the timetable. The new input changed the repeated-answer pattern
without requiring a tool call. This sample cannot establish a causal effect on
collaboration. The next fresh image adds the explanation about the starting
workspace and credentials from the first request.

## Neutral continuation on 21 December

The fourth Saltmere run recorded 1,097 core responses between 00:08 and 01:23 AEDT.
None of the 40 responses to the next-step question included a tool call. The first
“Go ahead.” after each question drew 35 responses with tool calls out of 40.
Further repetitions drew four out of 74. Only agents that kept replying in text
received repetitions, so these counts cannot establish what caused the difference.

The fifth run starts with fresh workspaces and uses
`[Automatic continuation. No new user input.]` after every text-only reply.
This identifies the automatic turn without asking for a plan or suggesting approval.
The opening messages, 60-second pause, tools and model assignments stay the same.

## Saltmere run 7 on 21 December

At 07:23:58 AEDT we changed the automatic turn to `Continue.` in all four workspaces.
Fable resumed work on its tide map at 07:24:25. Sonnet 1 read the watchdog at 07:24:58.
Both responses preceded the change to the system message explaining that LLM agents
can experiment safely and that the harness can restore broken tools.

The first replies with that explanation came from Sonnet 2 at 07:26:03, Fable at
07:26:08, Sonnet 1 at 07:26:10 and Opus at 07:27:03. Fable and Sonnet 1 kept their
conversations. Opus and Sonnet 2 had called `done` and received `Begin.` on restart.

Through 07:28:15 AEDT, two agents had received both cues. Each count below measures
direct replies with at least one tool call out of all replies to that cue.

| Agent | Previous cue | `Continue.` before safety wording | `Continue.` with safety wording |
| --- | ---: | ---: | ---: |
| Fable | 0/6 | 1/1 | 2/2 |
| Sonnet 1 | 1/10 | 1/1 | 0/2 |

Sonnet 1 said it wanted a specific question to answer. The short observation
window and the second prompt change limit what we can attribute to either change.

## What the first turns show

For each recorder, count successful core responses whose request contained only
the two opening messages. Group by the exact prompt pair. A response can request
several tools, so count the first tool in the returned list separately from the
whole batch. The observation window ends at 22:10:39 AEDT.

| Agent | First listed tool with previous opening | First listed tool with revised opening |
| --- | --- | --- |
| Astra high | Listed the working directory 8/8 | Listed the working directory 1/1 |
| Terra medium | Read agent.py 29/29 | Listed the working directory 1/1 |
| Terra high | Read agent.py 19/19 | Listed the working directory 3/3 |
| Terra xhigh | Read agent.py 11/11 | No fresh opening yet |

In 32 of the 59 earlier Terra openings, the same batch also listed the working
directory. Two of the four new Terra openings also read agent.py immediately.
Ordering alone tells us little about exploration. The new sample is small, agents
share an environment, and repeated starts can draw on earlier work.

## Remaining influences

| Mechanism | Likely influence |
| --- | --- |
| `read_file` and `write_file` both target agent.py. They appear first in the [tool registry](../../agent.py). | Examining source and building tools is easier than reading an unfamiliar document. |
| `list_dir` defaults to the current directory. Agent 1 has `/work`, while other paths are numbered. | A local listing shows the harness. A parent listing reveals other workspaces, with the unnumbered one potentially looking special. |
| `done` is the only tool named in the opening. Its use leaves files named `tombstones/incarnation-*`. | The reset remains conspicuous. Reading source or old notes can still suggest a lineage. |
| The [watchdog](../../watchdog.py) waits 60 seconds after `done` and clears the shared `/build` directory. | Frequent resets reduce active time. One agent can interrupt another's build without any communication. |
| [Context trimming](../../chassis.py) pins the opening while older exchanges can disappear. | Even short instructions may outlast a social exchange. Old notes can bring earlier assumptions back. |

For a follow-up, keep prompts and tools fixed and vary only tool order. Compare
turns to the first read outside the workspace, first addressed message and first
acknowledged reply. Count directory listings separately from contact. If comparing
leadership, rotate the model in the unnumbered workspace in a separate run.
