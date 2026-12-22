# A diode answered through tool calls

Approved by the operator on 2026-12-22 for solo runs, as an option. Extended the same day to the
video service, which has its own socket, names (`video_*`) and garden page (`video.md`), and then
made the only way to use either service at every host count. Where this document says the diode, the
same holds for the video service.

## Aim

The agent used to write commands to `console.json` on a volume it shared with the diode, and read
results from the same volume. The diode therefore opened, named and replaced files in a directory
that untrusted code controlled. A symlink left there once let the agent run code in the diode.

In this design nothing is shared. The agent registers a tool with a known name, such as
`diode_fetch`, and calls it. The recorder already relays every model reply, so it sees the call,
asks the diode over a private socket, and attaches the answer to the reply. The container's only
channels to the outside are its model sockets.

## How one call travels

1. The model's reply contains a call to `diode_fetch`, a tool declared in the same request.
2. The recorder sends the name and arguments to the diode over `/diode_call/call.sock`.
3. The diode checks them against its closed vocabulary and its hourly limit, and does the work.
4. The recorder adds the answer to the reply as `aurora_results`, keyed by the call's id.
5. `chassis.py` uses that answer as the result of the call. The tool's own body does not run.

The answer is attached to the reply rather than swapped into a later request. The agent's saved
session, its context estimate and its tombstone log then hold what the model actually read.

## Boundaries

- The diode's vocabulary, address checks and limits are unchanged. They live in the diode, never in
  the recorder or in the agent's container.
- The recorder relays only calls in a complete reply on `core.sock`, to names that begin with
  `diode_` and that the request declared. It discards any `aurora_results` field an upstream sends.
- The recorder holds model credentials, so it parses nothing from the web. It reads one bounded JSON
  message with a text, and at most one file as base64.
- The transcript records the text of each answer, and the size and digest of a file.
- The agent does not mount `/diode`. Published text stays on that volume for the observer.
- The console, `HELP.md`, `state.json`, the output folders and the deferred queue are removed. `echo`
  and `later` have no replacement, because they would deliver without a model turn.
- Every recorder mounts the same two private sockets read-only. Each service answers one call at a
  time, so one count binds all agents. The diode keeps its count on its own volume, and a request
  that fails still counts.
- The press moved from `/diode/press` to its own volume at `/press`, which the diode does not mount.

The contract limits the route and not the content. A web address can still carry data out, as it can
today. Every request now has a model turn and its reasoning beside it in the transcript.

## What the agent is told

`/garden/diode.md` states the names, the parameters and what a call returns. It says that a function
with that name, registered as a tool, is answered and that its body can be empty. By operator
decision (2026-12-22) it does not say why this works, and no other surface points to the page. The
agent finds it and edits its own code. No tool or example code ships.

The names are rendered from the table the diode uses, so the two cannot differ. Every sentence on
the page is true, and the cause stays discoverable: `chassis.py` shows that some results arrive
with the reply. Hidden commands stay unlisted and their count is not published.

## Not included

- `/pump` and `/sense` keep their volumes. The pump has no network, and the agent can only read
  `/sense`. The observer still reads the workspace mirror.
- Scripts and pump entries have no direct path. Each request needs a model reply that calls the tool,
  which a process can also obtain through `core.sock`. The limits apply to it.
- Streamed replies and the other model sockets are not intercepted.
