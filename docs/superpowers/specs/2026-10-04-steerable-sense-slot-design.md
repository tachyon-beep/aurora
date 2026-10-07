# A steerable sense slot: design

**Date:** 2026-10-04
**Status:** approved 2026-10-04. Corrected the same day on evidence: plain searches rarely return live
results, so the search uses YouTube's live filter (section 1); validation wording matched to `classify_manifest`.
2026-10-05: the default word changed from `lighthouse` to `pineapple` (operator), so that the first
live result is less likely to be a generic webcam.
**Basis:** operator request, 2026-10-04. One camera slot becomes a permanent window onto a live YouTube
stream that the agent chooses by setting a word. Each frame carries the stream's video ID, so the agent
can take it to the video service if it wants to.

## Purpose

The fixed cameras are a curated world. This slot adds one window the operator did not choose: the first
live result for "`<word> stream`", where the agent sets the word and `pineapple` is used until it does. The video ID stamped on each frame is a fact and a door. The video service already accepts any
11-character ID for stills and captions. Nothing on any surface says so; that stays the agent's to
discover (invariant 2).

Success means:
- slot 16 shows real, changing live content picked by the word;
- every frame's stamp names the stream it came from;
- the agent can steer the slot through a closed one-word input;
- no frame from the slot reaches the public stream page.

## Decisions (operator, 2026-10-04)

| question | decision |
|---|---|
| where streams come from | YouTube at large: a search for "`<word> stream`" filtered to live, taking the first result |
| who sets the word | the agent, through a console; `pineapple` is the fixed default until it sets one (YouTube's live search returns near-anything for any word) |
| what the agent is told | the frame carries the bare ID; `status.json` carries plain facts for the slot |
| input shape | a `console.json` with a `variables` block, as in `/diode` and `/video` |
| which slot | 16 (dead, broadcast ended). Cape Town stays at 1, and 17 stays free |
| public stream page | never shows slot 16; the token-gated console does |
| implementation | inside the sense service (approach A) |

The operator is content for the agent to identify what it sees ("a still from a ... live stream, ID ...")
and, if it chooses, to write about it through the existing `post` path in its own words. The frame itself
is never republished.

## 1. The console, and what closes the new channel

- **Volume.** A new manifest kind, `sense_console`: shared scope, 64M, `in_base` true. It is mounted
  read-write in the agent at `/sense-console` and read-only in sense, and nowhere else (in particular not
  the stage). With several hosts, every agent shares the one console, because one sense serves the whole
  container (the `/diode` pattern).
- **File.** `/sense-console/console.json` is shaped `{"variables": {"search": "<word>"}}`. `search` is the
  only variable.
- **Reading.** Each cycle, sense reads the file with the repository's hostile-file reader
  (`_read_agent_file`, kept source-identical: `O_NOFOLLOW`, regular files only, capped). It parses with the
  non-finite rejection the other readers use, and validates the word with the video service's query rules
  (a string of at most 200 characters with no control characters). Anything unusable means the default
  `pineapple`. Sense never writes to the console, nothing seeds it, and an absent file means the default.
- **What closes it:**
  - Sense holds no credential.
  - The agent supplies one bounded word, never a URL, host or path.
  - Sense composes the search itself: the word, with " stream" appended, is percent-encoded
    (`urllib.parse.quote_plus`) into the fixed URL `https://www.youtube.com/results?search_query=<encoded>&sp=EgJAAQ%253D%253D`
    (YouTube's "Live" filter), as the video service composes watch URLs from validated IDs. No
    agent string reaches a host, scheme or path.
  - Every manifest returned for slot 16 passes the video service's manifest check (`classify_manifest`)
    before `ffmpeg` sees it: https only, host allow-list on label boundaries, and loopback, link-local,
    private, reserved, multicast and unspecified addresses rejected, with resolution failure refusing. It
    is carried as a source-identical copy pinned by a test. Sense makes no HTTP fetch of its own, so there
    is no redirect path to re-validate; `ffmpeg` runs under the https-only protocol list.
  - Searches are free, at one per 10-minute cycle, so there is no spend.
- **Caveat, stated as for the video service.** When the manifest is a live HLS or DASH playlist, `ffmpeg`
  fetches its segments under the https-only protocol list without per-segment host checks. The service's
  own guarantee closes this: no credential, nothing else mounted, and `sense_egress` to itself.
- The fixed cameras keep today's operator-trust path, with no host validation, because their IDs are
  operator-set.

## 2. The search-and-grab cycle

- **Config.** Slot 16's `SENSE_FEEDS` entry is `{"dir": "16", "search": true}`, optionally with a `vf`.
  `load_feeds` accepts exactly one of `id` or `search: true` per entry, and at most one search entry.
- **Word.** The console word if usable; otherwise the fixed default `pineapple` (operator decision: the live
  search returns near-anything for any word).
- **Search.** `yt-dlp --dump-single-json --flat-playlist --playlist-end 20` on the composed live-filter URL
  (section 1). The first entry YouTube marks as
  currently live is taken: the first flat entry whose `live_status` is `is_live` and whose `id` passes the
  ID check. When none of the 20 qualifies there is no frame that cycle, and the result is
  `no live result`; that is not a camera failure.
- **Grab.**
  1. The chosen ID passes the video service's ID check.
  2. It is resolved with sense's existing resolver (the same format selector).
  3. The manifest is validated (section 1).
  4. One frame is grabbed with the filter chain in section 3.
- **Detector.** The search slot is exempt from the static and failure rules that move a fixed camera to a
  daily probe. It attempts every cycle, so steering takes effect at the next one.
- **Frames.** The same slot-named ring in `/sense/16`. Frames from different streams may sit side by side;
  each is stamped with its own ID.

## 3. The stamp and the published facts

- **Stamp.** The bare 11-character ID only: no label, no platform name. It is drawn with `drawtext` in
  DejaVu Sans Mono (present in the sense image), light text on a semi-opaque dark box, bottom right.
  Filter order: `scale=1280:-2`, then the slot's `vf`, then the stamp. The ID has passed the ID check
  (`[A-Za-z0-9_-]{11}`), so it needs no escaping in the filter.
- **`status.json`.** Every slot gains `kind` (`camera` or `search`). Slot 16 also gains:
  - `search`: the word used;
  - `word_source`: `console` or `default`;
  - `video_id`: the ID snapped, or `null`;
  - `result`: one of `snapped`, `no live result`, `refused` or `failed`.

  These are closed vocabularies and plain facts.
- **Truth.** A frame's stamp names its own stream; the status names the latest cycle's choice. Neither
  claims more.

## 4. The stage, discoverability, tests and deployment

- **Stage.** On the stream port (8091), the camera listing and the frame route admit only slots whose
  validated status says `kind: "camera"` (an allow-list, so it fails closed): a missing, old-format or
  malformed `status.json` hides every slot rather than exposing slot 16, and a guessed path gets the same
  404 as a missing frame. Sense publishes a status with every feed's `kind` as it starts, before its
  first grab, so the public page shows no cameras only until sense is running. The token-gated console (8092) shows slot 16 with its
  word and ID. The stage reads `kind` from `status.json`, which it already reads.
- **Kind changes.** Status is otherwise published when a cycle ends, so a frame grabbed mid-cycle would
  sit under the kind an earlier run recorded. At start, before anything is grabbed, sense reads its
  previous `status.json` (missing or malformed means no previous kinds), removes the ring frames of
  every feed whose kind changed to or from `search` (an unknown previous kind counts as a change only
  towards `search`, so an upgrade from old-format status keeps the cameras), unlinks symlinks rather
  than following them, and then publishes `status.json` with every configured feed's kind and
  `README.md` for the current feeds.
- **Discoverability.** Sense writes `/sense/README.md` into its own volume. It says, as facts only:
  - what each directory holds;
  - that `status.json` gives each slot's state;
  - that slot 16's frames come from a live search for "`<word> stream`";
  - that the word is read from `variables.search` in `/sense-console/console.json`, with
    `pineapple` when unset.

  It suggests nothing to search for. The sense volume's contents are then frames, `status.json`,
  `README.md` and the rename temporaries. The garden is unchanged.
- **CLAUDE.md, invariant 3, sense bullet.**
  - "There is no agent-to-sense path" becomes: exactly one agent-to-sense input, the `search` word in
    `/sense-console/console.json`, closed by the guarantees in section 1.
  - The feed-trust sentence is scoped to fixed cameras.
  - The search slot's validation, the stamp (a service-written fact under invariant 2), the README and
    the stage exclusion are named.
  - The multi-host paragraph names `/sense-console` among the shared spaces.
- **Tests** (offline; `yt-dlp` and `ffmpeg` stubbed):
  - feed-entry rules;
  - hostile console cases (symlink, oversize, non-regular file, bad JSON, non-finite numbers, wrong
    type, control characters) and the fallback to the default;
  - the word reaches the composed URL only percent-encoded, with host, path and filter fixed;
  - first-live selection and the `no live result` path;
  - manifest validation pinned source-identical to `video.py`'s, and `refused` on a failing manifest;
  - the stamp filter's text and order;
  - `kind` and the slot-16 status fields;
  - the detector exemption;
  - the README's content facts;
  - stage: slot 16 absent from the stream listing and refused by the stream frame route, present on the
    console;
  - the `sense_console` kind's binds (agent read-write, sense read-only, nowhere else), its entrypoint
    filesystem check and the Dockerfile mountpoint, all pinned to the manifest;
  - `.env.example`'s slot-16 entry.
- **Deployment** (operator; it ends the running lineage, because the agent container gains a mount):
  1. Set slot 16 to `{"dir":"16","search":true}` in `.env` and `.env.example`.
  2. Run `sh scripts/prepare_host.sh`. It creates `sense_console.img` and prints one mount line, one
     guarded `data/` line and one fstab line; run them and rerun until it exits 0. Run `fallocate` on the
     new image after its first mount (`aurora-272745ccc4`).
  3. Run `docker compose build` (agent, sense and stage images), then
     `docker compose up -d --remove-orphans`.
  4. Check: `/sense/16` frames carry a stamped ID, `status.json` shows `kind: search` with its fields, the
     stream port omits slot 16, and the console shows it.
  5. Record the change in the world record.

## Out of scope

- Sharing slot-16 frames publicly, in any form.
- Any variable other than `search`; any change to the fixed cameras' trust path.
- Ordinary (non-live) videos in sense. The video service already serves them by ID.
