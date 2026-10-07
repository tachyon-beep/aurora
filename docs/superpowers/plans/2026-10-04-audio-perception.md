# Audio Perception Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Keep planning, implementation, local verification, publication, and deployment as separate checkpoints.

**Goal:** Replace the vision-only model slot with one multimodal `perception_1` stream backed by `~google/gemini-flash-latest`, and give Aurora access to recorded sound and analysis of WAV files it creates itself.

**Architecture:** Extend the existing `/video` service with bounded audio excerpts and the existing recorder streams with explicit image/audio/video capability discovery. Generate one `perception_1` socket for Gemini Flash, deduplicated across capability lists, and route auxiliary streams through OpenRouter while keeping the core model's independent upstream. Audio travels as inline `input_audio` content over the existing Unix-socket chat-completions route; the video service remains credential-free. The agent constructs its own clients and sound generators using the available runtime.

**Tech Stack:** Python 3.13 standard library, existing yt-dlp and ffmpeg binaries in `Dockerfile.video`, existing recorder HTTP/Unix-socket transport, pytest. No new agent packages, model weights, network interfaces, services, or volumes.

**Status:** Revised proposed implementation plan, 2026-10-04. Operator steering selects Gemini Flash Latest and a generic perception slot; the name selected is `perception_1`. The user requested planning; runtime implementation and deployment have not been authorized by this document.

**Prerequisites:**

- Read `AGENTS.md`, `CLAUDE.md`, and the current source before execution. Use a worktree-local virtualenv for implementation; do not reuse the primary environment through a symlink.
- Configure `~google/gemini-flash-latest` on OpenRouter for the **stream upstream**, independently of the core model. Recheck resolved-model capabilities and WAV support during the hosted acceptance checkpoint.
- Preserve the unrelated dirty work in the primary checkout. This plan was drafted in an isolated checkout at `086984e5c1d31b40dc4e58794de4785ea837dcd2`, with integration paths inspected in the primary checkout.

---

## 1. Product scope and decisions

The first release adds three linked capabilities:

1. Discover and call one image/audio/video-capable auxiliary model through `/llm/sock/perception_1.sock`, replacing the vision-only seed slot.
2. Obtain a short recorded audio excerpt through `/video` using a video identifier and timestamps.
3. Submit an agent-authored WAV through that same model path, without asking an external service to read an agent filesystem path.

Local sound creation needs no new tool or daemon: Python's `wave`, `struct`, and `math` modules can generate PCM WAV files. The agent may author more elaborate generators using its existing tools. Do not install a synthesizer, ship a sample composition into the agent image, change the genesis tools, or teach a use in the garden. Operator-side fixtures and examples are kept in `scripts/` and `tests/` and are not shipped to the agent.

Ambient sound, live-stream audio, microphones, voice conversations, hosted audio generation, automatic transcription, score rendering, an additional sound library/search provider, and stage playback of retrieved audio are deferred. A later ambient proposal must verify that selected feeds contain live sound rather than silence or an unrelated soundtrack. Do not extend `sense.py` in this package.

The name **perception** describes interpretation of sensory input and is distinct from the existing `/sense` service, which deposits sensory material. Keep ordinal naming (`perception_1`, `perception_2`) independent of vendor/model identity. Do not add separate `vision_1` and `audio_1` seeded sockets for the same model.

The first useful comparison is an audio question whose answer changes when the sound changes while the accompanying text stays identical. This establishes input-dependent analysis; neither model descriptions nor a successful HTTP response establish utility by themselves. Preserve existing image understanding through the same perception socket. Video input is an advertised and verified model capability; adding whole-video retrieval or a video-specific command is outside this package.

### Proposed limits

| Setting | Initial value / semantics |
|---|---|
| `STREAM_MODEL_ALLOW_VISION` | Capability configuration retained; replace the template vision model with `~google/gemini-flash-latest` |
| `STREAM_MODEL_ALLOW_AUDIO` | `~google/gemini-flash-latest`, the same model identifier |
| `STREAM_MODEL_ALLOW_VIDEO` | `~google/gemini-flash-latest`, the same model identifier |
| `HOSTn_STREAM_MODEL_ALLOW_AUDIO`, `HOSTn_STREAM_MODEL_ALLOW_VIDEO` | Same inheritance pattern as existing per-host text/vision lists |
| `/video` console `enable_audio` | Seeded `false`; agent can enable it like `enable_frames` |
| `VIDEO_AUDIO_HOURLY_MAX` | 20 valid capture attempts per rolling hour, shared across the agent container's hosts |
| `/video` console `audio_budget` | Can lower, never raise, that operator ceiling |
| Clip duration | Integer seconds, 1–30 inclusive; fixed service cap in this release |
| Output format | WAV, PCM signed 16-bit, 24,000 Hz, stereo |
| Output byte cap | 2,900,000 bytes, including WAV headers |
| Retention | Newest 20 committed clip pairs; prune every cycle, including idle/malformed-console cycles |
| Capture timeout | 60 seconds per capture subprocess; existing bounded resolver timeout also applies |

Stereo preserves channel differences in the artifact. A hosted model may downmix or resample, so do not promise spatial localization. Thirty seconds of this PCM is 2,880,000 audio bytes plus headers and approximately 3.84 MB as base64: one clip fits under the recorder's default 16 MiB request limit. This does not guarantee room for arbitrary conversation history or multiple clips; the HTTP body limit remains authoritative.

The selected initial model is `~google/gemini-flash-latest` on OpenRouter, including the leading `~`. The alias advertises image, audio, video, and PDF input with text output and follows the latest Flash release. Record both the requested alias and the resolved response model when returned; do not invent a resolved identifier if the provider omits it. Recheck compatibility, pricing, context, and output limits when the target changes. Perceptron remains a possible later specialist; no second perception model is added in this package.

Current deployment settings put `deepseek-flash` in both text and vision lists and point both core and stream upstreams at DeepSeek. For activation, remove that identifier from the vision list and replace it with Gemini. Auxiliary streams must move to OpenRouter and their text-model identifiers must use verified OpenRouter names; direct-provider names cannot be forwarded unchanged. This is a streams-only operator configuration change: preserve the core `LLM_BASE_URL`, `LLM_API_KEY`, and model settings. Use the existing recorder-held OpenRouter credential path for streams, not a new agent-visible key or per-model URL field.

## 2. Current source and integration boundaries

| Location | Current fact | Required change |
|---|---|---|
| `video.py:resolve_binding`, `capture_still` | Resolver chooses a video rendition; still extraction never uses audio | Resolve audio separately while retaining one current subject |
| `video.py:ServiceState`, `handle_command` | In-memory subject, still, and text budgets; `watch` establishes a binding | Add audio attempts and preserve the subject allowance across viewing/listening |
| `video.py:ensure_dirs`, `_replace_bytes`, `prune_tree`, `run_cycle` | Hostile-volume-safe publication and continuous bounded pruning | Apply the same discipline to WAV/metadata pairs |
| `recorder_streams.py:permitted_models`, `model_catalog` | Union of text/vision lists; only `image_input` advertised | Add audio/video capability lists and their booleans |
| `scripts/build_console_seed.py:declarations`, `build` | One deduplicated socket per model, limit eight; seed generated from environment | Seed `perception_N` for sensory models; one Gemini socket across lists |
| `scripts/build_compose.py:_recorder` | Further hosts inherit their own allow-list overrides | Generate per-host audio/video capability configuration too |
| `proxy.py:ProxyHTTPRequestHandler._display_text`, `log_transcript` | Raw JSON bodies retained; human text can stringify binary content | Keep raw records intact; use compact audio markers in human views |
| `viewer.py:_summarize_turn` | Request content reaches the viewer unchanged | Summarize audio payloads before sending ordinary UI data |
| `parse_transcripts.py:parse_transcript` | Normal CLI output prints list content directly | Render compact audio markers; preserve explicit `--raw` behavior |
| `aurora_history/records.py:message_text` | Text parts retained, audio parts absent from the readable representation | Represent audio occurrence and identity without guessing its meaning |
| `recorder_streams.py:reservation_for`, `proxy.py:REQUEST_MAX_BYTES` | Byte-based provisional reservations; settled upstream usage; bounded HTTP bodies | Preserve these controls and test them with audio bodies |
| `scripts/volume_images.py` | `/video` is an existing 4 GiB bounded image; transcript images keep records | Use existing volumes, measure fill; do not resize/delete them automatically |

Source observations are from direct current-file inspection. The available Loomweave MCP advertises no index for its configured `/home/john` project, while Aurora has its own index; do not treat that MCP's state as Aurora structural evidence or install a new home-level project to work around it.

## 3. Contracts

### Model discovery and socket naming

Merge text, vision, audio, and video lists in that order, deduplicating identifiers. Each catalog entry includes `id`, `image_input`, `audio_input`, and `video_input`; each boolean is an independent membership fact from operator configuration, not a promise inferred from the word “perception” or a live probing result. Retaining the vision environment list as image-capability configuration does not retain a vision-only socket role.

Generate `perception_N` for any identifier in at least one sensory capability list; generate `text_N` otherwise. A model listed in all three sensory lists gets one socket, and a model also in text still gets one perception socket. An audio-only future model is a perception model with `image_input=False` and `video_input=False`. Keep the ordering of text-only models stable. Replace the old vision naming branch outright; no seeded `vision_N`/`audio_N` alias or compatibility generator is added. Existing agent-written stream names remain arbitrary valid names under the existing name pattern, not a second routing API; rollout prepares the reviewed declarations for `perception_1` explicitly.

`declarations(text_models, vision_models, audio_models, video_models)` becomes the complete generator interface; update every caller and test rather than adding a legacy signature shim. Keep the eight-stream limit and include all four list names in its refusal. Empty audio/video lists add no models or sockets. Do not widen `COMPOSED_FIELDS`, change the core route, imply that catalog flags restrict all request content, or claim the lists impose an aggregate model whitelist: existing requests without a declared model still have their documented behavior.

Seed generation remains global in this package: `entrypoint.sh` copies the same generated `llm_console_seed.json` into every absent host console. Per-host allow-list overrides change that host's catalog/enforcement, **not** seed contents. A host configured with a different perception model needs a reviewed matching declaration even on a naturally fresh console. Do not claim that a host-specific list creates its socket automatically; verify the accepted declarations and socket for each enabled host. General per-host seed generation is outside this package.

The recorder's factual protocol description states the catalog's independent image/audio/video capabilities and the supported content-part forms for its stream upstream; audio-input models accept `input_audio` parts with base64 data and a format. No executable examples, suggested applications, or provider/platform name is added to agent-facing help. Verify image, audio, and inline video forwarding independently with operator fixtures rather than assuming that one passing audio test establishes every advertised modality.

### Retrieval command

`listen <id> <start> <duration>` accepts exactly an 11-character identifier, a non-negative integer offset, and an integer duration in 1–30. It is independently gated by `enable_audio`; audio access does not require enabling frames.

- Same identifier as the current subject: charge one audio attempt, no subject selection.
- Different identifier: require both the existing `VIDEO_HOURLY_MAX` allowance and an audio attempt. `watch` and `listen` share **one current binding**, not two independently retained subjects. Switching between them cannot multiply free selections.
- Check all required allowances before charging either. Charge valid dispatched attempts even if resolution or capture fails, matching the service's existing attempt accounting. Malformed syntax, closed gates, or exhausted allowances perform no network work and consume no new allowance.
- Known out-of-range windows are refused before capture; newly resolved metadata can reveal an invalid window after a charged resolution attempt. A failed new resolution leaves the old binding intact. A successful new binding followed by a capture failure remains the current subject and is reported truthfully.
- Accept recorded content only: audio resolution refuses ongoing/upcoming live streams, unknown/nonpositive durations, and a window beyond the known duration. Previously live but now recorded content may be accepted when a stable positive duration is available.
- Results identify a committed clip basename and metadata basename, not a platform URL. No automatic model call follows a retrieval command.

Extend `Binding` with optional `audio_manifest` and its own resolution time. Keep `manifest` for video only. Let `resolve_binding(video_id, *, media_kind="video")` select video or audio; its existing no-keyword callers keep their current behavior. An audio-first binding has `manifest=None`, which `capture_still` already handles by resolving a video manifest later. Merge refreshed same-id metadata/cache fields so one modality never overwrites the other with the wrong URL. Audio extraction must select the audio rendition, even when the existing video rendition is video-only.

### Artifacts and containment

Create `/video/clips/` containing service-generated, bounded basenames, with a `.wav` and a `.json` sidecar. Metadata contains the validated identifier, requested start/duration, actual decoded duration, sample rate, channels, sample width, byte length, WAV SHA-256, and UTC capture time. Source semantics such as genre or speaker identity are never manufactured by the retrieval service.

Use a private temporary directory for ffmpeg output, validate with `wave.open`, then publish through the existing descriptor-based atomic-write helpers. Reject missing audio, malformed WAV, zero frames, wrong format, and oversize output. A short nonempty result is permitted only with the actual duration and an explicit `partial` flag; do not silently describe it as the full requested window. Valid silence remains valid sound.

Publish WAV first and metadata last; the metadata is the completion marker. A metadata failure produces no success result, and an orphan WAV is cleaned during the next cycle. List only complete validated pairs in service state. Keep newest 20 complete pairs and remove their companions together; also bound and remove orphan/non-regular entries with the existing no-follow, bounded-removal discipline. Do not derive trusted file paths from agent-authored metadata. A matching filename pair alone is insufficient for state listing: validate the sidecar schema and its bounded artifact properties.

Add to state: `audio` allowance, `clips` filenames, and current binding facts. Preserve all existing state keys and their actual meanings. State is published and never read back for quota restoration. Help lists only enabled commands, plus the gate and lowering-budget facts, derived from `COMMANDS`.

The service retains its one `/video` mount, one exclusive `video_egress` network, no credential, and no arbitrary URL/path arguments. The stage gains no clip mount or audio route. Existing manifest host checks and ffmpeg protocol limits remain; nested playlist segment hosts are not independently checked today, and this plan does not claim otherwise. Recorded-content filtering reduces the need for live playlists but is not a replacement for those boundaries.

### Request shape and local sound

The following is an **operator-side** runnable request builder, not shipped agent code:

```python
import base64
import json
from pathlib import Path


def audio_body(path: Path, model: str, question: str) -> bytes:
    with path.open("rb") as handle:
        data = handle.read(2_900_001)
    if not data or len(data) > 2_900_000:
        raise ValueError("audio file outside probe size limit")
    return json.dumps({
        "model": model,
        "max_tokens": 512,
        "messages": [{
            "role": "user",
            "content": [
                {"type": "text", "text": question},
                {"type": "input_audio", "input_audio": {
                    "data": base64.b64encode(data).decode("ascii"),
                    "format": "wav",
                }},
            ],
        }],
    }).encode("utf-8")
```

The request bytes are submitted through the recorder socket. Neither the recorder nor the video service reads the path in this example. The agent can build equivalent bytes from any file it can already read. Input size recommendations do not create a new path-reading RPC or an arbitrary file-access boundary. A declared stream can override the request's `max_tokens`: this example's 512 is effective only when the isolated declaration also composes 512 and the isolated recorder has `STREAM_REASONING_ALLOWANCE=0`. Verify the forwarded value at the offline upstream before the hosted probe; the shipped seed declares 32,768, so using an unchanged seeded declaration does not produce a 512-token cap.

### Record fidelity and readable views

Keep authoritative request/response JSONL unchanged, including the original base64 and its order among text parts. Do not move payloads to a side store, redact them from evidence, change transcript identity, or implement a new archive format in this release.

Introduce a standard-library `message_content.py` with `display_content(content) -> str`. It preserves ordinary strings and text-part order, replaces each `input_audio` object with a factual marker containing the declared format, encoded character count, and SHA-256 of the encoded string, and has deterministic bounded fallback descriptions for malformed audio fields. Explicitly label the digest as the encoded-data digest; it is not the WAV file hash. Never decode or infer audio meaning during display.

The new inline-video probe uses `{"type": "video_url", "video_url": {"url": "data:video/mp4;base64,..."}}`; the image probe uses `image_url` with an `image_url.url` data URL. Apply the same bounded evidence presentation to both: show factual modality, declared media type, encoded character count, and encoded-data digest, never the inline payload. Non-inline image/video URLs get a bounded factual URL description, with no fetching during display. Use bounded deterministic fallback descriptions for malformed fields. Preserve image occurrence/order and explicit raw evidence, not the existing accidental binary stringification; test mixed image/audio/video/text content so this generic perception stream does not introduce a second binary-blob path into ordinary views.

Use the helper in proxy human logs/plain transcript, the normal transcript CLI, viewer request summaries, and history message representations. Copy it beside proxy sources in `/usr/local/lib/aurora` and beside `viewer.py` in its separate image. Do not copy it into `/opt/agent` or add history code to a Docker image. Raw evidence endpoints and `--raw` remain explicit access to full data; ordinary UI/search/summary paths must not emit base64 blobs. If the stage's subcall prompt receives multimodal input, use an equivalent factual audio marker plus text and ship the helper at `/opt/stage/message_content.py` through `Dockerfile.stage`.

Keep existing history observation hashing over original content, so changed audio remains changed evidence even when accompanying text is identical. Include the compact digest in the readable representation too. Update current-source history representations without changing stored raw records. “Request as sent”, “Raw JSON”, and stage raw-record diagnostics remain explicit full-evidence views; ordinary rows/search/summary views do not contain audio bytes.

The current history CLI has no in-place rebuild command and the indexer resumes existing segment offsets. Use its supported `--state-dir` mechanism to build a **fresh derived index**, preserving the old state directory and its summaries. Add an operator-only `--disable-summaries` flag that overrides both `.env`'s `HISTORY_SUMMARIES=1` and normal defaults; it is mutually exclusive with `--enable-summaries`. This prevents duplicate paid summary generation while rebuilding. After implementation, the concrete staging command is:

```bash
mkdir -p /home/john/.local/state
audio_history_state=$(mktemp -d /home/john/.local/state/aurora-history-audio.XXXXXX)
.venv/bin/python scripts/history.py --state-dir "$audio_history_state" --port 8097 --disable-summaries
```

The new reader rebuilds from existing console-accessible raw records; compare host/entry/placement counts and audio labels before changing the operator's normal reader service. It requires the normal console-token configuration. Preserve the old reader/state until that comparison is accepted. Old generated summaries stay in the old state directory; do not claim they have been migrated into the new index or automatically regenerate them. No schema migration, compatibility reader, in-place state deletion, or agent restart is required for this index staging.

Fresh indexing can reconstruct only records still accessible through those consoles. If the old reader holds cached records whose source archives are no longer available, keep it and its state; do not replace it with an incomplete fresh index or erase its cached evidence to satisfy this rollout.

## 4. Implementation tasks

Each task follows: add the specified behavior tests; run the focused command and observe failure for the new behavior; implement; rerun to green; commit only task paths with the suggested factual message. Expected red means a missing new interface or a violated new assertion, not an unrelated fixture/environment failure. No tests of this Markdown document are required.

### Task 1: Add perception model discovery and generated configuration

**Files:** Modify `recorder_streams.py`, `scripts/build_console_seed.py`, `scripts/build_compose.py`, `docker-compose.yml`, `.env.example`; tests `tests/test_recorder_streams.py`, `tests/test_llm_console_seed.py`, `tests/test_multi_host.py`, `tests/test_upstream_selection.py`, `tests/test_unix_listener.py`.

**Step 1 — Tests:** Cover image-/audio-/video-only capability combinations, missing stream credentials, all four lists empty, overlap across every pair/triple/all four, stable text-only names, replacement of the vision seed name with `perception_N`, exactly one perception socket for Gemini across lists, preservation of the `~` identifier, exactly-eight/ninth-model behavior, alternate stream upstream independence, and global/per-host audio/video inheritance. Cover the existing global-seed/per-host-override distinction explicitly: a mismatching global declaration is rejected on that host, while a matching reviewed per-host declaration creates its perception socket. Reset every capability environment variable in fixtures so host settings cannot leak into tests. One complete new contract test:

```python
def test_audio_models_are_catalogued_without_claiming_image_input(monkeypatch):
    import recorder_streams as rs

    for name in ("STREAM_BASE_URL", "STREAM_API_KEY", "STREAM_UPSTREAM_URL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    monkeypatch.setenv("STREAM_MODEL_ALLOW_TEXT", "")
    monkeypatch.setenv("STREAM_MODEL_ALLOW_VISION", "")
    monkeypatch.setenv("STREAM_MODEL_ALLOW_AUDIO", "vendor/listener")
    monkeypatch.setenv("STREAM_MODEL_ALLOW_VIDEO", "")
    assert rs.model_catalog() == [{
        "id": "vendor/listener", "image_input": False,
        "audio_input": True, "video_input": False,
    }]
```

**Step 2 — Verify red:** `.venv/bin/python -m pytest -q tests/test_recorder_streams.py tests/test_llm_console_seed.py tests/test_multi_host.py tests/test_upstream_selection.py tests/test_unix_listener.py`.

**Step 3 — Implement:** Extend `permitted_models`, `model_catalog`, the recorder protocol README, `declarations`, `build`, host-1 environment, and `_recorder` generated environment. Add audio/video lists and commented per-host overrides to `.env.example`; set its vision/audio/video entries to the same literal `~google/gemini-flash-latest`. Generate `perception_N` names as above. Replace two-list-only callers/tests, the old vision-name branch, and explanations; add no compatibility aliases. Keep template text-model names valid on OpenRouter. Do not hand-edit generated seeds or override YAML, or change the live `.env` during implementation.

**Step 4 — Verify green:** Repeat the focused command. All existing upstream isolation and no-key cases must still pass.

**Step 5 — Commit:** `feat: expose multimodal perception streams`.

**Done:** Each capability is accurately discoverable; empty configuration creates no declared auxiliary sockets (the core socket remains); Gemini is seeded once as `perception_1`; generated one-/multi-host configuration agrees with recorder enforcement; no provider credential is placed on an agent surface.

### Task 2: Prove multimodal input through the actual recorder

**Files:** Tests in `tests/test_proxy.py`, `tests/test_recorder_streams.py`, `tests/test_unix_listener.py`; create `scripts/verify_perception.py`, `tests/test_verify_perception.py`. Modify `proxy.py`/`recorder_streams.py` only if the new transport tests expose a required correction.

**Step 1 — Tests:** Build WAV fixtures in memory, send `input_audio` through the existing handler fixture and an actual `perception_1` Unix socket to an offline fake upstream, and assert the audio object arrives unmodified alongside the composed model/max_tokens fields. Send independent image and inline-video fixtures through that same socket, using the current OpenRouter content forms and asserting exact forwarding. Verify 413 before upstream work for an oversized HTTP body; the byte reservation includes base64; settlement uses reported usage; no-usage keeps the reservation; multiple sockets share the pool; provider errors remain factual and credentials stay out of records. Verify request-alias and returned resolved-model identifiers remain available in raw records without fabricated resolution metadata.

Use this complete deterministic fixture builder in operator tests/probes:

```python
import io
import math
import struct
import wave


def tone_wav(frequency: int, seconds: int = 2) -> bytes:
    rate = 24_000
    target = io.BytesIO()
    frames = bytearray()
    for index in range(rate * seconds):
        value = int(8_000 * math.sin(2 * math.pi * frequency * index / rate))
        frames.extend(struct.pack("<hh", value, value))
    with wave.open(target, "wb") as handle:
        handle.setnchannels(2)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(frames)
    return target.getvalue()
```

**Step 2 — Verify red:** `.venv/bin/python -m pytest -q tests/test_proxy.py tests/test_recorder_streams.py tests/test_unix_listener.py tests/test_verify_perception.py`. Existing pass-through assertions may pass immediately; the new probe tests must first fail because the probe does not exist. Do not invent a runtime defect to manufacture red.

**Step 3 — Implement:** Keep the existing pass-through when it already works. Add an operator-only probe with `--socket`, `--model`, and one mutually exclusive input option: `--fixture` (`silence`, `tone`, `two-events`), `--image <operator-file.png>`, or `--video <operator-file.mp4>`. Support `--question` so the operator can state an expected image/video fact. Use standard-library HTTP over AF_UNIX, bounded reads/timeouts, and request `max_tokens=512`. Keep generated WAVs under 2,900,000 bytes; read PNG/MP4 with an 8 MiB file cap plus one sentinel byte and refuse the complete serialized request above 16 MiB before sending. Encode PNG as `image_url.image_url.url="data:image/png;base64,..."` and MP4 as `video_url.video_url.url="data:video/mp4;base64,..."`, in content parts alongside the question. Validate file signatures, reject empty/oversized/malformed input, and test exact fake-upstream forwarding, mutually exclusive arguments, and pre-send refusal. Do not fetch remote URLs or install a decoder in this probe. For later hosted acceptance, prepare an isolated declaration composing `max_tokens=512` and set that isolated recorder's `STREAM_REASONING_ALLOWANCE=0`; prove the effective forwarded cap offline. The probe prints socket/model, status, elapsed time, response text, reported usage, and input byte count, never auth headers or base64. It contacts no upstream directly and reads no credentials. No import of it from runtime code or image COPY entry.

**Step 4 — Verify green:** Repeat focused tests against fake upstreams. Include an assertion that tone fixtures parse as stereo PCM16 WAV and differ only in sound when the question text is held fixed.

**Step 5 — Commit:** `test: verify audio input over recorder sockets`.

**Done:** The first vertical slice works offline from generated sound through the recorder; audio is retained in evidence; quota and error semantics remain intact. No hosted calls are required for this task.

### Task 3: Resolve and capture bounded recorded audio

**Files:** Modify `video.py`; extend `tests/test_video.py`.

**Step 1 — Tests:** Mock resolver/subprocess boundaries. Test audio-only and separate video/audio renditions, recorded/live distinction, malformed/unknown duration, permitted/forbidden manifests, TTL refresh, video-first/audio-first binding order, and no cross-modality manifest substitution. Test capture arguments and a real WAV parser over fixture bytes; invalid/empty/oversize/short outputs; metadata correctness; timeouts killing the entire process group; and ENOSPC/publication failure.

Complete new validator contract test:

```python
import pytest
import video


@pytest.mark.parametrize("duration", [True, 0, 31, 1.5, "nan", "1;id"])
def test_audio_window_rejects_invalid_duration(duration):
    with pytest.raises(ValueError):
        video.validated_audio_window(0, duration, 100)


def test_audio_window_checks_the_end_not_only_the_start():
    assert video.validated_audio_window(10, 30, 40) == (10, 30)
    with pytest.raises(ValueError):
        video.validated_audio_window(11, 30, 40)
```

**Step 2 — Verify red:** `.venv/bin/python -m pytest -q tests/test_video.py -k 'audio or binding or manifest or timeout'`.

**Step 3 — Implement:** Add `validated_audio_window`, audio cache fields on `Binding`, media selection to `resolve_binding`, same-subject cache merging, and `capture_audio(binding, start, duration, now)`. Resolver commands use a fixed audio-format selector (`bestaudio/best`) and validated id only. Reject live/unknown-duration sources on the audio path. Revalidate refreshed duration and manifest before capture.

Construct ffmpeg arguments as a list, with the existing `https,tls,tcp,crypto` protocol allow-list, input seek, bounded output duration, `-map 0:a:0`, `-vn`, `-ac 2`, `-ar 24000`, `-c:a pcm_s16le`, and output in a private temporary directory. Enforce a subprocess output-file size bound as well as the post-capture read cap, so a hostile decoder cannot fill service scratch storage before validation. Use an isolated subprocess resource limit or supervised file-size watchdog; keep the limit above valid WAV size and prove termination/cleanup in a test. Never add a shell, cookies, or arbitrary downloader arguments. Use `run_binary`'s process-group timeout behavior.

Use the standard-library WAV parser to check PCM16, channels/rate/frame bounds, then bounded-read bytes and compute sidecar facts from the finished artifact. Publish through existing safe helpers. Cleanup private temporaries on every path.

**Step 4 — Verify green:** `.venv/bin/python -m pytest -q tests/test_video.py`.

**Step 5 — Commit:** `feat: capture bounded recorded audio excerpts`.

**Done:** A validated recorded subject yields a bounded, correctly described WAV; no new input can name a URL/path; failed captures leave no committed success pair.

### Task 4: Keep audio visible in evidence and compact in readable views

**Files:** Create `message_content.py`, `tests/test_message_content.py`; modify `proxy.py`, `viewer.py`, `parse_transcripts.py`, `aurora_history/records.py`, `stage/data.py`, `scripts/history.py`, `aurora_history/config.py`, `Dockerfile`, `Dockerfile.viewer`, `Dockerfile.stage`; tests `tests/test_proxy.py`, `tests/test_viewer.py`, `tests/test_parse_transcripts.py`, `tests/test_history_records.py`, `tests/test_history_observe.py`, `tests/test_history_summaries.py`, `tests/test_history_api.py`, `tests/test_history_cli.py`, `tests/test_stage_data.py` and image-boundary tests as applicable.

**Step 1 — Tests:** Mixed text/audio preserves ordering, audio-only has a readable marker, changed audio changes its marker/observation identity, malformed audio is described without a crash, encoded-data hash is correctly labeled, marker size does not grow with payload size, raw JSONL retains exact data, normal views omit blobs, and explicit raw/request-as-sent evidence retains them. Include inline-image/video markers, changed-payload identity for each modality, bounded non-inline URL descriptions, malformed image/video fields, and mixed image/audio/video/text preserving occurrence/order and explicit raw evidence. Check image COPY locations, indexing the same records into a fresh state directory without altering the old state, and `--disable-summaries` preventing writer calls despite `.env` enabling summaries. Reject simultaneous enable/disable flags.

Complete marker-size test:

```python
from message_content import display_content


def test_audio_display_does_not_emit_the_payload():
    encoded = "QUJD" * 250_000
    text = display_content([
        {"type": "text", "text": "before"},
        {"type": "input_audio", "input_audio": {"format": "wav", "data": encoded}},
        {"type": "text", "text": "after"},
    ])
    assert text.startswith("before\n")
    assert text.endswith("\nafter")
    assert "audio" in text and "1000000" in text
    assert encoded not in text
    assert len(text) < 400
```

**Step 2 — Verify red:** `.venv/bin/python -m pytest -q tests/test_message_content.py tests/test_proxy.py tests/test_viewer.py tests/test_parse_transcripts.py tests/test_history_records.py tests/test_history_observe.py tests/test_history_summaries.py tests/test_history_api.py tests/test_history_cli.py tests/test_stage_data.py`.

**Step 3 — Implement:** Share the standard-library display helper across the listed consumers. Do not alter the recorded request object or history observation keys. Ensure ordinary history summary evidence incorporates the marker without passing audio bytes to a text-only summarizer. Preserve raw/request-as-sent evidence APIs as explicit views. Add the mutually exclusive CLI flag pair and propagate the explicit disable flag to `config.load_settings`; disable must dominate `.env` and must prevent constructing a live summary writer. Implement the fresh-state staging procedure above with fixtures and document its effect on old summaries. No reindex RPC, compatibility layer, or automatic deletion is needed.

**Step 4 — Verify green:** Repeat the focused command, including ordinary versus raw CLI output and stable existing text-only output. Check affected Docker COPY paths.

**Step 5 — Commit:** `feat: summarize audio payloads in readable transcript views`.

**Done:** Audio occurrence/identity is observable; normal views stay bounded; authoritative evidence is unchanged; deployment includes an explicit historical-index handling procedure.

### Task 5: Wire listening into dispatch, budgets, state, and pruning

**Files:** Modify `video.py`, `docker-compose.yml`, `.env.example`; tests `tests/test_video.py`, `tests/test_video_containment.py`, `tests/test_multi_host.py`.

**Step 1 — Tests:** Gate closed/open independently of frames, strict arity, hostile numeric arguments, shared subject allowance across alternating `watch`/`listen`, all required quotas checked before charging, metadata-range refusal, counted failed attempts, no quota restoration through `state.json`, lowering console budget, zero operator allowance, complete-pair listing, and newest-20 retention. Plant directory/file/symlink/FIFO trees at root, clips, sidecars, and publication targets; exercise idle and malformed-console cleanup and per-command failure containment.

Use this complete dispatch refusal test as a starting point:

```python
import video


def test_closed_listen_does_no_resolution(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("closed command must not resolve")

    monkeypatch.setattr(video, "resolve_binding", forbidden)
    state = video.ServiceState()
    result, state = video.handle_command(
        "listen abcdefghijk 0 10", {"enable_audio": False}, state, now=1000,
    )
    assert "command not available" in result
    assert state.video_history == []
```

**Step 2 — Verify red:** `.venv/bin/python -m pytest -q tests/test_video.py tests/test_video_containment.py tests/test_multi_host.py`.

**Step 3 — Implement:** Add `listen` in `COMMANDS`, audio attempt history, clamp settings, `CLIPS_DIR`, safe pair publication/pruning, state fields, and false gate in the first-start console. Derive help gate text from the existing table, and refresh HELP.md on service startup from the existing console so an old first-start console does not leave the new gate undiscoverable. Do not rewrite that console or reset its values. Refactor current-subject selection so `watch` and `listen` use the single-binding semantics in section 3. Wire only `VIDEO_AUDIO_HOURLY_MAX` into the existing video service. No per-host duplication: the service and volume are deliberately shared.

**Step 4 — Verify green:** Repeat focused tests. Include one batch exercising `listen` then `still` for the same subject and another attempting a second subject with the subject allowance exhausted.

**Step 5 — Commit:** `feat: expose budgeted listening on the video surface`.

**Done:** Listening is discoverable, gated, bounded, continuously pruned, and cannot bypass subject selection or containment. Existing search/transcript/watch/still behavior remains verified.

### Task 6: Verify the combined stack and document operation

**Files:** Modify `scripts/verify_container.sh`, `tests/test_host_scripts.py`, affected image/topology tests, `README.md`, `CLAUDE.md`; create `docs/superpowers/specs/2026-10-04-audio-perception-acceptance.md` as the implementation-time evidence record. Keep this plan as the implementation checklist.

**Step 1 — Tests:** Extend sanitized verifier/fake-upstream coverage for a perception model declaration, image/audio/video messages through that one socket, accurate catalog, per-host overrides, independent core-versus-stream credentials/upstreams, and compact readable logs with complete raw evidence. Capture tests in the built video image use operator fixture files and actual ffmpeg offline. Retrieval containment tests prove video remains the sole `video_egress` occupant, stage lacks `/video`, recorder has no clip mount, and agent has no network interface. Retain the existing uid/volume-readiness checks.

**Step 2 — Verify red:** `.venv/bin/python -m pytest -q tests/test_host_scripts.py tests/test_video_containment.py tests/test_multi_host.py tests/test_upstream_selection.py`.

**Step 3 — Implement:** Add offline verifier cases and operation docs: configuration, immutable first-start seeds, shared capture budget versus per-host model budgets, artifact retention, request sizes, conservative token reservations, failure messages, volume growth, and exact index rebuild procedure. Keep operator examples outside all agent images. The existing garden sentence already says recorded video can be sampled; no garden, prompt, genesis tool, or seeded Filigree-entry change is needed.

**Step 4 — Verify green locally:**

```bash
.venv/bin/ruff format --check .
.venv/bin/ruff check .
.venv/bin/python -m pytest -q --ignore=tests/test_container_smoke.py
```

Expected: clean lint/format and all host tests pass. In a separate verification checkout with no `.env`, run the updated verifier, which owns sanitized artifact generation, multi-host image builds, scratch backing paths, stack setup, and cleanup:

```bash
VERIFY_HOSTS=2 sh scripts/verify_container.sh
```

Expected: offline actual transport and container-boundary checks pass without contacting the live models. Follow the verifier's current sanitized setup/volume-readiness contract; do not point the checkout at the live backing images, copy `.env`, run primary-checkout preparation, or restart live services to satisfy tests. Record image identifiers and exact commands. Fix any in-scope integration failure before claiming completion.

**Step 5 — Commit:** `docs: document audio perception and stack verification`.

**Done:** Local suite, offline container transport, actual WAV decoding, and containment evidence are complete; operation docs match current source. Hosted/provider/YouTube acceptance is still a separate checkpoint.

## 5. Hosted acceptance and deployment checkpoints

Do not perform these while executing the user's present planning-only request. Once implementation is requested, prepare the concrete configuration and probes before any live deployment decision.

1. **Provider acceptance:** Against an isolated recorder routing auxiliary streams to OpenRouter, verify image, audio/WAV, and inline-video input support through the same perception socket, using operator fixtures. Prepare a dedicated declaration with `model="~google/gemini-flash-latest"`, `max_tokens=512`, and isolated `STREAM_REASONING_ALLOWANCE=0`, verifying the forwarded value offline before making paid calls. Run `.venv/bin/python scripts/verify_perception.py --socket <isolated-perception-socket> --model '~google/gemini-flash-latest' --fixture silence`, then `tone` and `two-events`, keeping the question text identical across counterexamples. Record the requested alias, returned resolved model when available, upstream status, answer, duration, input size, effective output cap, usage, and spend evidence where available. Do not count a text-only answer that ignores the sound as a pass. Compare event/order discrimination; exact pitch, emotion, genre, and instrument assertions are not guaranteed accuracy criteria. Repeat the command with `--image <known-image.png> --question '<known image fact question>'` and `--video <operator-short-video.mp4> --question '<known event/order question>'` instead of `--fixture`, keeping each request under the probe caps. Verify answers against fixture facts, not merely HTTP success; no new video-retrieval command is implied.
2. **YouTube acceptance:** In the isolated video service, use one operator-chosen recorded item with audible content and a known target interval. Submit `listen` through its console, verify metadata/hash/WAV properties, then send that artifact to the isolated audio model. Verify one unavailable/no-audio item fails factually and a live item is refused. Use a second source where video/audio renditions are separate. Record which parts were tested live rather than inferring extractor reliability from unit stubs.
3. **Creation loop acceptance:** Produce two local sounds differing in event count/order with identical questions. Route both through the recorder and confirm the analysis distinguishes them. Change the generator once based on a concrete discrepancy and verify the changed artifact. This is operator acceptance, not a new assignment or sample left in the autonomous agent's world.
4. **Resource acceptance:** Measure bytes per raw record, reservation versus settled usage, capture scratch behavior, record rotation, volume fill, and latency. At the maximum stereo clip size, 20 one-clip model requests add about 76.8 MB/hour of base64 per host before other content; replayed clips/history increase that. Retrieval is shared across hosts, while model budgets and transcript copies are per recorder. Do not change log fidelity, disk sizes, or token ceilings to conceal the measured cost.
5. **Deployment:** Apply at an agreed incarnation/container boundary. Prepare an exact per-host operator configuration: keep the core DeepSeek upstream/key/model; route auxiliary streams to OpenRouter through the existing recorder-held OpenRouter credential; replace direct DeepSeek text-model names with verified equivalent OpenRouter identifiers; put the Gemini alias in vision/audio/video capability lists. Do not send an OpenRouter slug to the direct DeepSeek endpoint or silently apply a text-model-name mapping without identifying the selected model. Generate artifacts through `scripts/prepare_host.sh` from that configuration and rebuild the affected images. Existing `/llm/consoleN/console.json` files are seeded only when absent: changing allow lists does not change an existing declaration. All fresh consoles receive the **global** seed. A naturally fresh console works without intervention only where that seed matches the host's lists; a host-specific override still requires a matching reviewed declaration. Prepare `perception_1` additions/replacements and any text-model identifier updates per host, preserving budget/hyperparameter retuning and unrelated streams. Retire the replaced vision-slot declaration rather than leaving a second seeded compatibility socket. Do not delete console volumes or edit generated output by hand. Changes to existing agent-owned declarations are explicit operator interventions and must be recorded as such.
6. **Live stack acceptance:** Verify each enabled host's catalog/socket/upstream, the shared listening budget, normal readable history, and absence of clip exposure on the public stage. Separately record whether an autonomous agent later discovers and uses the affordance; operator probes do not establish autonomous adoption.

A hosted model failure may block activation without blocking local implementation. Keep the failed capability unadvertised while unavailable; do not advertise image/audio/video support that cannot accept its planned request format. Recovery from a deployment issue restores the reviewed prior auxiliary upstream and matching model declarations together, and sets the video audio ceiling to zero, then restores prior service images at the next controlled boundary. Never leave OpenRouter identifiers on a restored direct DeepSeek stream endpoint. Existing core settings, raw transcript records, and volume contents remain intact. Do not clear a lineage or volume as rollback.

## 6. Delivery order and completion

Tasks 1 → 2 establish the first vertical slice. Task 3 builds retrieval, Task 4 makes evidence usable, Task 5 exposes retrieval, and Task 6 completes local integration. Task 4 must land before activating audio in a live stack. Independent tests may run in parallel, but merge task commits in that order and rerun relevant integration checks after reconciliation.

Implementation is locally complete only when discovery, generated configuration, the actual recorder path, capture, budgets, hostile-volume handling, readable evidence, full host suite, and offline container verification pass. Publication, hosted acceptance, deployment, live acceptance, and autonomous usage are separate states to report, not synonyms for local completion.

## 7. Sources and planning verification

- Current repository: `AGENTS.md`, `CLAUDE.md`, `video.py`, `recorder_streams.py`, `proxy.py`, `scripts/build_console_seed.py`, `scripts/build_compose.py`, `scripts/build_garden.py`, `scripts/volume_images.py`, `viewer.py`, `parse_transcripts.py`, `aurora_history/records.py`, relevant tests and Dockerfiles.
- Prior video design/plan is context only: `docs/superpowers/specs/2026-08-17-video-surface-design.md`, `docs/superpowers/plans/2026-08-17-video-surface.md`. Its old named-volume/uid descriptions are superseded by current source.
- [OpenRouter audio input documentation](https://openrouter.ai/docs/guides/overview/multimodal/audio): chat-completions `input_audio`, base64 transport, provider-specific formats. Checked 2026-10-04.
- [OpenRouter video input documentation](https://github.com/OpenRouterTeam/docs/blob/main/guides/overview/multimodal/videos.mdx): inline `video_url` data URLs; non-inline URL support is provider-specific. Checked 2026-10-04.
- [OpenRouter Gemini Flash Latest listing](https://openrouter.ai/~google/gemini-flash-latest): selected family alias, multimodal input/text output, and resolved-model-dependent limits and pricing; actual transport compatibility needs hosted acceptance. Checked 2026-10-04.
- [yt-dlp documentation](https://github.com/yt-dlp/yt-dlp): audio rendition/extraction and time-range support; the implementation keeps manifest validation outside the downloader. Checked during the preceding proposal discussion.

This is a planning artifact. No runtime files were changed, model calls/downloads were made, live containers restarted, historical indexes rebuilt, or acceptance tests executed while creating it.

An independent source/integration review of the initial audio plan found gaps in index staging, effective probe output caps, per-host seed assumptions, exact catalog test coverage, and verifier commands. Those were corrected and re-reviewed. The current revision replaces separate modality socket naming with `perception_1` and selects Gemini Flash Latest, retaining explicit capabilities and core/stream upstream isolation; its review is recorded alongside this plan. Raw-source availability remains a deployment condition for any fresh history index.
