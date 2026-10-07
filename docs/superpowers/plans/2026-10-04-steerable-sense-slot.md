# Steerable sense slot Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Sense slot 16 becomes a live window chosen by a word the agent sets. Each frame is stamped with
the stream's bare video ID, and the slot is kept off the public stream page.

**Architecture:**
- A new bounded volume `sense_console` (agent read-write, sense read-only) carries
  `{"variables": {"search": "<word>"}}`.
- Each cycle, sense composes YouTube's live-filter results URL from the word (or the default `lighthouse`),
  takes the first live entry, validates its manifest with the video service's `classify_manifest` (a
  source-identical copy), and grabs one frame with a `drawtext` stamp.
- The stage hides `kind: "search"` slots on the stream port, and the token-gated console gains the
  sense routes.

**Tech Stack:** Python 3.13 stdlib, `yt-dlp`, `ffmpeg` with `drawtext` and DejaVu fonts (already in the
sense image), Pillow (already used by sense), docker compose.

**Spec:** `docs/superpowers/specs/2026-10-04-steerable-sense-slot-design.md`

## Global Constraints

- **Do not break these:** read `CLAUDE.md` first. Invariants 2, 3 and 6 bind hardest.
  - Every agent-readable string a service writes (frame stamp, `status.json`, `README.md`) is bland,
    factual and lowercase-plain, with no instruction or suggestion.
  - No surface names the video platform. The README says "live video feeds" and "live search", never
    "youtube".
- **The search slot's guarantees** (spec section 1):
  - The agent's word never reaches a host, scheme or path. It is percent-encoded with
    `urllib.parse.quote_plus(word + " stream")` into exactly
    `https://www.youtube.com/results?search_query=<encoded>&sp=EgJAAQ%253D%253D`.
  - Every slot-16 manifest passes `classify_manifest` before `ffmpeg`.
  - Fixed cameras keep today's path, with no validation.
- **The word is validated with the video service's rules.** It must be a string, stripped, non-empty, at
  most 200 characters, with no `[\x00-\x1f\x7f]`. Otherwise the default `lighthouse` is used.
- **The stamp.** Only the bare ID, which matches `\A[A-Za-z0-9_-]{11}\Z`. Filter order:
  `scale=1280:-2`, then the slot `vf`, then `drawtext`.
- **Source-identical copies.**
  - `_read_agent_file` and `_reject_float` stay identical across `recorder_streams`, `diode`, `pump`,
    `video` and now `sense`.
  - `classify_manifest`, `_default_resolver`, `validated_video_id`, `validated_query`,
    `VIDEO_ID_PATTERN`, `QUERY_MAX_CHARS`, `QUERY_FORBIDDEN` and `MANIFEST_HOST_SUFFIXES` stay
    identical between `video.py` and `sense.py`.
  - The tests pin both.
- **Tests never run docker, `yt-dlp`, `ffmpeg` or the network.** Stub `subprocess.run` and the resolver.
  Run the suite as `.venv/bin/python -m pytest -q -p no:cacheprovider --ignore=tests/test_container_smoke.py`.
  Lint with `.venv/bin/ruff format . && .venv/bin/ruff check .`.
- `scripts/volume_images.py` is the single source of volume names, sizes and mounts. The base
  `docker-compose.yml`, `entrypoint.sh` and the `Dockerfile` mountpoint line are pinned to it by tests.
- Commit messages are factual and benign, and end with the harness's Co-Authored-By line.

## Review Focus

1. **The console arrives mid-cycle or changes between cycles.** The word in effect is whatever is readable
   at slot 16's turn. A half-written or invalid file means the default for that cycle, never a crash or a
   stale word. Test: Task 2, `test_read_search_word_rejects_hostile_files`.
2. **A word made of URL syntax** (`"a&sp=x"`, `"../../"`, `"https://evil"`, a 200-character run of `%`).
   The composed URL keeps host, path and `sp` fixed, and the word appears only percent-encoded. Test:
   Task 3, `test_live_search_url_encodes_the_word_and_fixes_the_rest`.
3. **The search returns no live entry, non-JSON, or entries with malformed IDs.** The result is
   `no live result` or `failed`, and no frame or detector change follows. Test: Task 3,
   `test_search_live_id_outcomes`.
4. **A manifest on a foreign host or a private address.** The result is `refused`, `ffmpeg` is never
   called, and `video_id` is published because the search did choose it. Test: Task 3,
   `test_search_slot_refuses_an_unvalidated_manifest`.
5. **Someone guesses a slot-16 frame URL on the public port.** It returns 404, identical to a missing
   frame. Test: Task 4, `test_stream_port_refuses_search_slot_frames`.

---

### Task 1: The `sense_console` volume and its mounts

**Files:**
- Modify: `scripts/volume_images.py` (`KINDS`)
- Modify: `docker-compose.yml` (agent and sense volume lists)
- Modify: `entrypoint.sh` (the mount-root loop)
- Modify: `Dockerfile` (the mountpoint `mkdir` line)
- Modify: `.env.example` (`AURORA_SENSE_CONSOLE_SIZE`, commented, with its default)
- Test: `tests/test_volume_images.py`, `tests/test_compose_binds.py`, `tests/test_startup.py`

**Interfaces:**
- Produces: `Kind("sense_console", "64M", "AURORA_SENSE_CONSOLE_SIZE", SHARED, True, True,
  (("agent", "/sense-console", False), ("sense", "/sense-console", True)))`. The agent sees
  `/sense-console`, read-write; the sense service sees `/sense-console`, read-only.

- [ ] **Step 1: Write the failing tests.**
  - `test_sense_console_kind`: the kind exists with exactly those fields.
  - The image-name counts in `tests/test_volume_images.py` become 11 at N=1 and 26 at N=4.
  - `tests/test_compose_binds.py`'s `BASE_TOPOLOGY` and `_expected_topology(n)` gain
    `("agent", "/sense-console", False)` and `("sense", "/sense-console", True)` (the shared kind
    appears at host 1 only).
  - The existing manifest-parity tests (f, b, c, h) and the `test_startup.py` entrypoint and Dockerfile
    pins then fail until the files change.
- [ ] **Step 2: Run** `.venv/bin/python -m pytest -q -p no:cacheprovider tests/test_volume_images.py tests/test_compose_binds.py tests/test_startup.py`.
  Expected: FAIL on the new kind, the counts, the topology and the parity checks.
- [ ] **Step 3: Implement.**
  - Add the kind.
  - Add the long-syntax bind (`${AURORA_VOLUMES_DIR:-./volumes}/sense_console/data`, with
    `create_host_path: false`) to `agent` as read-write and to `sense` as `read_only: true`.
  - Add `/sense-console` to the entrypoint's mount-root loop and to the Dockerfile `mkdir` list.
  - Add `#AURORA_SENSE_CONSOLE_SIZE=64M` to `.env.example` beside the other size variables.
- [ ] **Step 4: Run the same tests, then the full suite.** Expected: PASS.
- [ ] **Step 5: Commit**
  ("Add the sense console volume, mounted read-write in the agent and read-only in sense").

### Task 2: The word: the console reader, validation and the default

**Files:**
- Modify: `sense.py`
- Modify: `tests/test_hostile_reader_identity.py` (add `sense` to `MODULES`)
- Create: `tests/test_sense_identity.py`
- Test: `tests/test_sense.py`

**Interfaces:**
- Produces, in `sense.py`:
  - `SENSE_CONSOLE_FILE = os.environ.get("SENSE_CONSOLE_FILE", "/sense-console/console.json")`
  - `CONSOLE_MAX_BYTES = 4096`
  - `_read_agent_file`, `_reject_float` (copied verbatim from `video.py`)
  - `validated_video_id`, `validated_query`, `VIDEO_ID_PATTERN`, `QUERY_MAX_CHARS`, `QUERY_FORBIDDEN`
    (copied verbatim from `video.py`)
  - `DEFAULT_WORD = "lighthouse"`
  - `read_search_word(path: str = SENSE_CONSOLE_FILE) -> str | None`: the validated word, or `None`
  - `choose_word(console_word: str | None) -> tuple[str, str]`: returns `(word, "console")`, or
    `(DEFAULT_WORD, "default")`

- [ ] **Step 1: Write the failing tests** in `tests/test_sense.py`:

```python
def test_read_search_word_reads_the_variable(tmp_path):
    p = tmp_path / "console.json"
    p.write_text('{"variables": {"search": "  lighthouse  "}}')
    assert sense.read_search_word(str(p)) == "lighthouse"

@pytest.mark.parametrize("body", [
    '{"variables": {"search": ""}}', '{"variables": {"search": 7}}',
    '{"variables": {"search": "a\\u0007b"}}', '{"variables": {"search": "' + "x" * 201 + '"}}',
    '{"variables": {"search": NaN}}', '{"variables": []}', '[]', 'not json', '{"variables": {}}',
])
def test_read_search_word_rejects_hostile_files(tmp_path, body):
    p = tmp_path / "console.json"
    p.write_text(body)
    assert sense.read_search_word(str(p)) is None

def test_read_search_word_refuses_links_large_files_and_absence(tmp_path):
    target = tmp_path / "real.json"
    target.write_text('{"variables": {"search": "x"}}')
    link = tmp_path / "console.json"
    link.symlink_to(target)
    assert sense.read_search_word(str(link)) is None
    big = tmp_path / "big.json"
    big.write_text('{"variables": {"search": "x"}, "pad": "' + "y" * 5000 + '"}')
    assert sense.read_search_word(str(big)) is None
    assert sense.read_search_word(str(tmp_path / "absent.json")) is None

def test_choose_word_prefers_the_console():
    assert sense.choose_word("harbour") == ("harbour", "console")
    assert sense.choose_word(None) == ("lighthouse", "default")
```

  In `tests/test_sense_identity.py`, for each name in the source-identical list in Global Constraints,
  assert that `inspect.getsource(getattr(video, n)) == inspect.getsource(getattr(sense, n))`, or for
  constants that `getattr(video, n) == getattr(sense, n)`.
- [ ] **Step 2: Run** `tests/test_sense.py`, `tests/test_sense_identity.py` and
  `tests/test_hostile_reader_identity.py`. Expected: FAIL (the names are missing).
- [ ] **Step 3: Implement.**
  - Copy the helpers verbatim.
  - `read_search_word` uses `_read_agent_file(path, CONSOLE_MAX_BYTES)`, then
    `json.loads(..., parse_constant=_reject_float)`. It requires a dict whose `variables` is a dict, then
    returns `validated_query(variables["search"])`. Any failure returns `None`.
- [ ] **Step 4: Run the tests and the existing `tests/test_cleanliness.py`.** Expected: PASS.
- [ ] **Step 5: Commit** ("Read the sense console's search word with the shared hostile-file reader").

### Task 3: The search slot: feed entries, search, validation, stamp, status and README

**Files:**
- Modify: `sense.py` (`load_feeds`, `FeedState`, `run_cycle`, `apply_outcomes`, `write_status`, `main`,
  plus new functions)
- Modify: `tests/test_sense_identity.py` (add `classify_manifest`, `_default_resolver`,
  `MANIFEST_HOST_SUFFIXES`)
- Test: `tests/test_sense.py`

**Interfaces:**
- Consumes: Task 2's `read_search_word`, `choose_word`, `validated_video_id`; the existing
  `resolve_manifest(video_id) -> str | None`, `grab_frame(manifest, out_path, vf=None) -> bool` and
  `slot_index`/`slot_name`.
- Produces:
  - `load_feeds` accepts `{"dir": d, "search": true[, "vf": s]}`. Each entry has exactly one of a
    non-empty `id` or `search: true`, and there is at most one search entry.
  - `LIVE_FILTER = "EgJAAQ%253D%253D"`
  - `live_search_url(word: str) -> str`
  - `search_live_id(word: str) -> tuple[str | None, str]`, returning `(id, "")` or
    `(None, "no live result" | "failed")`
  - `classify_manifest(url, resolver=_default_resolver) -> tuple[bool, str]` (copied)
  - `STAMP_FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf"`
  - `stamp_filter(video_id: str, vf: str | None) -> str`
  - `FeedState` gains `kind: str = "camera"`, `search: str | None = None`,
    `word_source: str | None = None`, `video_id: str | None = None`, `result: str | None = None`
  - `write_status` publishes `kind` for every feed. For `kind == "search"` it adds `search`,
    `word_source`, `video_id` and `result`.
  - `write_readme(root, search_dir: str | None, interval_minutes: int, slots: int) -> None`

- [ ] **Step 1: Write the failing tests** in `tests/test_sense.py`. Stub `subprocess.run` with a fake that
  records argv and returns canned stdout.

```python
def test_load_feeds_accepts_one_search_entry():
    feeds = sense.load_feeds('[{"dir":"3","id":"abbR-Ttd-cA"},{"dir":"16","search":true}]')
    assert feeds[1]["search"] is True
    for bad in ('[{"dir":"16","search":true,"id":"abbR-Ttd-cA"}]', '[{"dir":"16","search":false}]',
                '[{"dir":"15","search":true},{"dir":"16","search":true}]'):
        with pytest.raises(ValueError):
            sense.load_feeds(bad)

@pytest.mark.parametrize("word", ["a&sp=x", "../../", "https://evil.example/", "%" * 200, "café night"])
def test_live_search_url_encodes_the_word_and_fixes_the_rest(word):
    url = sense.live_search_url(word)
    parsed = urllib.parse.urlparse(url)
    assert (parsed.scheme, parsed.netloc, parsed.path) == ("https", "www.youtube.com", "/results")
    q = urllib.parse.parse_qs(parsed.query)
    assert q["search_query"] == [word + " stream"] and q["sp"] == ["EgJAAQ%3D%3D"]
    assert set(q) == {"search_query", "sp"}

def test_search_live_id_outcomes(fake_run):
    fake_run.stdout = json.dumps({"entries": [
        {"id": "bad", "live_status": "is_live"},
        {"id": "AAAAAAAAAA1", "live_status": "was_live"},
        {"id": "BBBBBBBBBB2", "live_status": "is_live"}]})
    assert sense.search_live_id("harbour") == ("BBBBBBBBBB2", "")
    assert "--flat-playlist" in fake_run.argv and "--playlist-end" in fake_run.argv
    fake_run.stdout = json.dumps({"entries": [{"id": "AAAAAAAAAA1", "live_status": None}]})
    assert sense.search_live_id("harbour") == (None, "no live result")
    fake_run.stdout = "not json"
    assert sense.search_live_id("harbour") == (None, "failed")
    fake_run.returncode = 1
    assert sense.search_live_id("harbour") == (None, "failed")

def test_stamp_filter_order_and_text():
    f = sense.stamp_filter("BBBBBBBBBB2", "crop=1280:690:0:0")
    assert f.startswith("scale=1280:-2,crop=1280:690:0:0,drawtext=")
    assert "text=BBBBBBBBBB2:" in f and sense.STAMP_FONT in f
    assert sense.stamp_filter("BBBBBBBBBB2", None).startswith("scale=1280:-2,drawtext=")
    with pytest.raises(ValueError):
        sense.stamp_filter("x:y", None)

def test_search_slot_refuses_an_unvalidated_manifest(monkeypatch, tmp_path):
    ...  # stub search -> ("BBBBBBBBBB2", ""), resolve_manifest -> "https://evil.example/x.m3u8",
    # grab_frame -> pytest.fail; after one cycle: state.result == "refused", state.video_id == "BBBBBBBBBB2"

def test_search_slot_snaps_and_publishes(monkeypatch, tmp_path):
    ...  # console word "harbour"; manifest "https://rr1.googlevideo.com/x.m3u8" with the resolver stubbed
    # to a public address; grab_frame records vf. status.json["16"] equals
    # {"state": "active", "lively": ..., "kind": "search", "search": "harbour", "word_source": "console",
    #  "video_id": "BBBBBBBBBB2", "result": "snapped"}; every other feed has "kind": "camera".

def test_search_slot_is_never_deactivated(monkeypatch, tmp_path):
    ...  # 20 cycles of "no live result" and of identical frames: the state stays "active", and
    # should_attempt is true every cycle

def test_readme_states_the_facts(tmp_path):
    sense.write_readme(tmp_path, "16", 10, 144)
    text = (tmp_path / "README.md").read_text()
    for fact in ("16", '"<word> stream"', "variables.search", "/sense-console/console.json",
                 "status.json", "every 10 minutes"):
        assert fact in text
    assert "youtube" not in text.lower()
```

  In `tests/test_sense_identity.py`, add `classify_manifest`, `_default_resolver` and
  `MANIFEST_HOST_SUFFIXES` to the pinned names.
- [ ] **Step 2: Run** `tests/test_sense.py` and `tests/test_sense_identity.py`. Expected: FAIL.
- [ ] **Step 3: Implement.**
  - `live_search_url` returns
    `"https://www.youtube.com/results?search_query=" + urllib.parse.quote_plus(word + " stream") + "&sp=" + LIVE_FILTER`.
  - `search_live_id` runs
    `["yt-dlp", "--dump-single-json", "--flat-playlist", "--playlist-end", "20", "--no-warnings", url]`
    with `RESOLVE_TIMEOUT_SECONDS`. It returns the first entry whose `live_status == "is_live"` and whose
    `id` passes `validated_video_id`.
  - The stamp is:

    ```
    drawtext=fontfile={STAMP_FONT}:text={id}:fontsize=28:fontcolor=white:box=1:boxcolor=black@0.6:boxborderw=8:x=w-tw-24:y=h-th-24
    ```

    `stamp_filter` calls `validated_video_id` first.
  - In `run_cycle`, the search feed is always attempted. At its turn:
    1. `choose_word(read_search_word())`
    2. `search_live_id`
    3. `resolve_manifest`
    4. `classify_manifest`
    5. `grab_frame(manifest, out, stamp_filter(id, feed.get("vf")))`
  - Set the state fields at each outcome: `result` is `snapped`, `no live result`, `refused` or
    `failed`, and `video_id` is set whenever the search chose an ID.
  - A successful grab updates `lively` exactly as for a camera.
  - The search feed contributes nothing to `apply_outcomes`' static and failure counting, and nothing to
    the capture-side all-failed guard.
  - `main` calls `write_readme` once per cycle, beside `write_status`, writing atomically through a
    `.tmp` and `os.replace` as `write_status` does.
- [ ] **Step 4: README copy, exact.** Lowercase, with the actual `{search_dir}`, `{interval_minutes}` and
  `{last}` (`slots - 1`, zero-padded to 3) substituted. When there is no search feed, the second
  paragraph is omitted.

```
this directory holds frames from live video feeds.

each numbered directory is one feed. frames are named 000.jpg to {last}.jpg and are overwritten in rotation, one every {interval_minutes} minutes. status.json gives each feed's kind (camera or search), its state, and the time its picture last changed.

directory {search_dir} is the search feed. its frames come from a live search for "<word> stream", taking the first live result, and each frame shows that stream's 11-character id. the word is read from variables.search in /sense-console/console.json; when that is unset or unusable, the word lighthouse is used. status.json gives this feed's current word, where the word came from, the id, and the result of the last attempt.
```

- [ ] **Step 5: Run** `tests/test_sense.py`, `tests/test_sense_identity.py` and
  `tests/test_cleanliness.py`, then the full suite. Expected: PASS.
- [ ] **Step 6: Commit**
  ("Give sense a search slot steered by the console word, stamped with the stream's id").

### Task 4: The stage: stream port hides it, console shows it

**Files:**
- Modify: `stage/sensecam.py` (`feed_status` keeps `kind`, `search`, `word_source`, `video_id`, `result`
  in their published shapes)
- Modify: `stage/server.py` (`sense_snapshot`, the stream `/frame/` route, the new console routes)
- Modify: `docker-compose.yml` (`stage_console` gains `${AURORA_VOLUMES_DIR:-./volumes}/sense:/sense:ro`
  and `SENSE_DIR: /sense`)
- Modify: `scripts/build_compose.py` (`stage_console_n`: the same sense line and variable)
- Test: `tests/test_stage_sense.py`, `tests/test_stage_topology.py`, `tests/test_multi_host.py`

**Interfaces:**
- Consumes: Task 3's `status.json` shape.
- Produces:
  - `sense_snapshot(now=None, include_search=False) -> dict`. Each row gains `kind`. When
    `include_search` is true, search rows also carry `search`, `word_source`, `video_id` and `result`.
  - `sensecam.search_feeds(status: dict) -> set[str]`
  - `ConsoleHandler` serves `/sense` (the existing page), `/api/sense` (`include_search=True`) and
    `/frame/<feed>/<name>`, all behind the console token.

- [ ] **Step 1: Write the failing tests.**
  - `test_stream_snapshot_omits_search_slots`: given a status with `"16": {"kind": "search", ...}` and
    frames for 3 and 16, the stream port's `/api/sense` lists 3 only.
  - `test_stream_port_refuses_search_slot_frames`: `/frame/16/000.jpg` on the stream port returns the same
    404 as a missing frame; `/frame/3/000.jpg` serves.
  - `test_console_shows_search_slot_with_its_facts`: `/api/sense` with the token lists 16 with
    `video_id`, `search`, `word_source` and `result`; without the token it is refused.
  - `test_feed_status_keeps_only_published_shapes`: a malformed `kind` or `video_id` is dropped to `None`.
  - Topology pins: `stage_console` and every `stage_console_n` mount the sense directory read-only.
- [ ] **Step 2: Run** `tests/test_stage_sense.py`, `tests/test_stage_topology.py` and
  `tests/test_multi_host.py`. Expected: FAIL.
- [ ] **Step 3: Implement.**
  - The stream `_handle_frame` refuses when the feed is in `search_feeds(feed_status(SENSE_DIR))`.
  - Factor the frame handler so the console reuses it with the exclusion off.
  - Add the compose lines and their generator twins.
- [ ] **Step 4: Run the tests, then the full suite.** Expected: PASS.
- [ ] **Step 5: Commit** ("Keep the search slot off the stream port and show it on the console").

### Task 5: Configuration and documentation

**Files:**
- Modify: `.env.example` (the `SENSE_FEEDS` slot-16 entry becomes `{"dir":"16","search":true}`)
- Modify: `CLAUDE.md` (invariant 3: the sense bullet, the multi-host shared-space list, and the stage
  bullet's sense sentence)
- Test: `tests/test_stage_topology.py` or the existing `.env.example` pins, as present

- [ ] **Step 1: Write the failing test** `test_env_example_has_one_search_slot_at_16`:
  `load_feeds(<.env.example SENSE_FEEDS>)` contains exactly one search entry, with `dir == "16"`.
- [ ] **Step 2: Run it.** Expected: FAIL.
- [ ] **Step 3: Change the slot-16 entry and rewrite the documentation.**
  - In the sense bullet:
    - "There is no agent-to-sense path" becomes exactly one agent-to-sense input (the `search` word in
      `/sense-console/console.json`), closed by spec section 1's guarantees.
    - The feed-trust sentence is scoped to fixed cameras.
    - The search slot's `classify_manifest` check and the playlist caveat are named.
    - The stamp is named as a service-written fact.
    - The contents become frames, `status.json`, `README.md` and the temporaries.
    - The stage exclusion is named.
  - `/sense-console` joins the multi-host shared-space list.
  - The stage bullet states that search slots never reach the stream port.
  - Keep `CLAUDE.md`'s register and about a 100-column wrap.
- [ ] **Step 4: Run the full suite and lint.** Expected: PASS.
- [ ] **Step 5: Commit** ("Document the sense search slot and set slot 16 to search").

## Deployment (operator; it ends the running lineage)

Follow the spec's Deployment section. In short:
1. Set slot 16 in `.env`.
2. Run `prepare_host.sh`, and the one `sudo` block it prints for `sense_console`.
3. Run `fallocate` on the new image after its first mount (`aurora-272745ccc4`).
4. Run `docker compose build`, then `docker compose up -d --remove-orphans`.
5. Check slot 16 and the two ports.
6. Record it in the world record.
