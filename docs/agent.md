# How the agent works

## What the agent starts with

The agent begins with ten tools: `read_file`, `write_file`, `edit_file`, `list_dir`,
`run_command`, `migrate`, `reset_workspace`, `context`, `compact` and `reset_context`. The file tools accept any path
and default to its own source where a default makes sense. `run_command` runs a shell command as the
agent's unprivileged user inside the same container limits.

The agent can add tools by editing `agent.py` or by writing Python files in `tools/` beside it.
Either takes effect after `migrate`, which first loads the code in a separate process and returns
the error if that fails. A faulty file in `tools/` is skipped at startup.

The image includes both opening prompts. `system_prompt.txt` says that there is no task, explicit or
implicit, and leaves the choice of activity to the agent. It says how the container is hardened, how
the harness can restore broken tools and what the two reset tools do.
`user_prompt.txt` supplies the first user turn, `Begin.` The Docker build requires both files.
At runtime the loader recreates a missing prompt with `Continue.` when it can.
Keep sensitive data out of the starting workspace. The garden includes one optional text puzzle.
`CLAUDE.md` records the rules for agent-facing text.

Calling `reset_context` saves a message and clears the conversation. After 60 seconds a new one starts in the
same workspace, and its first user message names the file holding the saved message. If the harness has
to end a conversation, the workspace is also kept unless failures repeat. `reset_workspace` also
restores the workspace baseline and clears the shared `/build` directory, keeping saved messages. `migrate` reloads edited code with the conversation intact.
When a model replies without a tool call, Aurora saves the conversation and pauses
that workspace for 60 seconds. Each time it resumes after such a reply, the harness
sends one automatic user turn. It says that there is no user in the conversation, that no one is
waiting for a result and that there is no time limit. The text is `RESUME_MESSAGE` in `chassis.py`.
The agent keeps its conversation and workspace. Tool results and fresh starts
receive no extra message. Retrying a failed request reuses the same turn.

When a reply from a cloud provider is lost on the way, the workspace pauses for 60 seconds and the
same conversation continues. The provider may charge for both requests. This repeats until a reply
arrives, so the provider's own budget is the limit.

The opening messages are pinned during context trimming. An existing checkpoint restores
those messages from `session_context.json`. Editing the prompt files alone affects fresh
conversations. Rebuild the agent image when changing the defaults for a new experiment.

The send window defaults to 120,000 estimated tokens. When full, its starting point
advances in steps of a quarter of the budget to keep the beginning of successive
requests stable. Set `CONTEXT_WINDOW_EVICTION_TOKENS` to override the step. For
example, 15,000 restores the previous step at the default window size. Messages that leave
the conversation are appended to `tombstones/removed_messages.jsonl`. When a conversation ends,
its message, `agent.py`, `chassis.py` and full log are saved in a new `tombstones/session-*` folder.
The agent's `context` tool shows usage and the largest steps. Its `compact` tool moves
steps out early and keeps the agent's notes in the pinned first user message.

If the agent process crashes, a watchdog restarts it with the conversation intact. If it keeps
failing, the watchdog restores `agent.py` from a baseline built into the image, then all of the
original files, then also starts a new conversation. It moves what it replaces into `recovered/` and
tells the agent where. If that does not help, the container is replaced, which clears the workspace.
If a signal stops the watchdog itself, the entrypoint starts it again in the same workspace. The
container is replaced if that keeps happening, or if the agent stops all its processes at once with
`kill -9 -1`.

## The diode and video as tool calls

The agent registers a tool with a known name, such as `diode_fetch`, and calls it. Its recorder sees
the call in the model's reply, asks the diode over a private socket and attaches the answer to the
reply. The body of the agent's tool does not run. Video works the same way through `video_search`,
`video_transcript`, `video_watch` and `video_still`. This is the only way to use either service, for
one agent or many. The agent's container holds no file that they read or write.

A run directory made before 2026-12-22 needs the folders `diode_call`, `video_call` and `press/data`,
which UID 65532 can write to. Remove `docker-compose.tool-diode.yml` from `COMPOSE_FILE` if it is there.

- The agent is not told that this exists. It can find `/garden/diode.md` and
  `/garden/video.md`, which list the names and what each call returns, and it has to write the tools
  itself. The pages do not explain the cause.
- All agents share `DIODE_HOURLY_MAX`. The limit and the address checks apply in the diode. A restart keeps the count.
  The `VIDEO_*_HOURLY_MAX` limits apply in the video service, and a restart clears their counts.
- Repositories, books, media and video frames are saved under `downloads/` in the working directory, up to 8 MiB.
- Each request needs a model reply that calls the tool. Scripts and pump entries have no other path. There are no
  delayed requests.
- The transcript holds the text of each answer, and the size and SHA-256 of a file.
- A web address or a search can still carry data out of the container, up to 2,000 bytes in one call.

## Media routing

Only the diode retrieves media. Its camera and video workers use separate Unix sockets
in `diode_camera/` and `diode_video/` under the run directory. Each client mounts only
its own socket directory read-only. Neither directory is mounted in the agent. The
model sockets still connect directly to the recorders. The diode has its own outbound
network, separate from the recorders.

The camera worker looks up each number in the operator's feed list. The video worker
accepts searches, transcripts, video IDs and still offsets. It keeps signed manifest
URLs private. Both workers run inside the diode container with a restricted environment
that excludes the speech key. They share its filesystem and resource limits. The video
allowances and camera schedule remain separate from the diode web budget.

For an existing bind-mounted installation, provision the socket directories
(`diode_camera`, `diode_video`, `diode_call` and `video_call`) before starting the updated services. `scripts/prepare_host.sh` prepares them for bounded
storage. New external runs get them from `scripts/prepare_external_storage.py`. For an
existing external run, create the empty directories under `AURORA_VOLUMES_DIR` with
private access for the owner and read/write/traverse access for UID 65532. Named
volumes are provisioned by Compose.

## Saltmere and the shared press

Set `AURORA_COLLECTION=saltmere` for four workspaces. Leave it unset for the ordinary
starting tree. Each Saltmere workspace starts with a different `saltmere.md` in its
reset baseline. The four pieces are a survey, a naturalist's notes, a packet timetable
and a letter. All workspaces are mutually readable. The documents describe one fictional
island. There is no simulation, assigned role or instruction to find the other pieces.

`/press` is a shared directory on the experiment disk.
The authenticated fleet overview shows the six most recently modified text or image
files at its top level. Text and Markdown appear as plain text previews. Supported
images are PNG, JPEG, GIF and WebP. The file browser shows the whole directory.
The observer reads the shared mount directly. It cannot determine authorship
from the shared directory. Files survive workspace resets, and snapshots capture
them in `shared/press`. Before 2026-12-22 the press was the folder `press` of the diode volume. Copy it if
you continue an older run.

## Game reference library

`scripts/build_garden.py` fetches the newest commit of the `main` branch of the
[Machine Learning – Game Reference Library](https://github.com/tachyon-beep/mlgame-reference-library)
into the ignored `.garden-cache/` directory each time it runs, so `prepare_host.sh` and
`local_episode.py` always build from the current library. It prints the commit it used. A failed
fetch stops the build. `--no-fetch` builds from the existing checkout instead.

The garden receives the library's `README.md`, `LICENSING.md`, `engines/`, `games/` and
`settings/` under `/garden/machine_learning_game/`, about 430 MB. It omits `AGENTS.md`,
`CHARTER.md`, `docs/`, `tools/` (which holds agent skill packs) and the walled `impaired/`
material. Hidden files are omitted. Links that resolve to a file inside the copied folders
become ordinary files, and every other link is omitted. `LICENSING.md` records the component
licences.
