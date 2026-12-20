"""Exercise the real private media protocol without live feeds or extractors."""

import contextlib
import os
import socketserver
import tempfile
import threading
from pathlib import Path

import pytest
from PIL import Image

import diode_media
import diode_start
import media_link
import sense
import video


@contextlib.contextmanager
def worker(dispatch):
    # Unix socket names have a much shorter limit than general filesystem paths.
    with tempfile.TemporaryDirectory(dir="/tmp") as scratch:
        path = str(Path(scratch) / "media.sock")
        with socketserver.UnixStreamServer(path, diode_media.MediaRequest) as server:
            server.dispatch = dispatch
            thread = threading.Thread(target=server.serve_forever, args=(0.01,))
            thread.start()
            try:
                yield path
            finally:
                server.shutdown()
                thread.join()


def test_camera_requests_only_the_configured_feed_and_keeps_mtime(tmp_path, monkeypatch):
    source = {"dir": "12", "image_url": "https://example.org/frame"}
    seen = []

    def capture(feed, path):
        seen.append(feed)
        Image.new("RGB", (32, 32), "green").save(path)
        os.utime(path, (1234, 1234))
        return True

    monkeypatch.setattr(sense, "capture_source", capture)
    with worker(diode_media.camera_handler([source])) as path:
        monkeypatch.setenv("DIODE_CAMERA_SOCKET", path)
        feed = {"dir": "12", "image_url": "https://ignored.example.org/"}
        assert sense.grab_feed(feed, tmp_path, 0, 10, 144)
        assert (tmp_path / "12/000.jpg").stat().st_mtime == 1234
        for args in (("13",), ("12", "extra"), ("search", "waves")):
            with pytest.raises(OSError, match="unavailable"):
                media_link.request(path, *args)
    assert sense.grab_feed(feed, tmp_path, 600, 10, 144) is None
    assert not (tmp_path / "12/001.jpg").exists()
    assert seen == [source]


def test_video_operations_use_only_the_private_link(tmp_path, monkeypatch):
    vid = "abcdefghijk"
    monkeypatch.setattr(video, "OUTPUT_DIR", str(tmp_path / "outputs"))
    monkeypatch.setattr(video, "STILLS_DIR", str(tmp_path / "stills"))
    monkeypatch.setattr(video, "search", lambda q: f"found {q}")
    monkeypatch.setattr(video, "transcript", lambda v, a, b: f"{v} {a}-{b}")
    binding = video.Binding(vid, 60, "private manifest", 0)
    monkeypatch.setattr(video, "resolve_binding", lambda v: binding)
    frame = tmp_path / "private.jpg"

    def capture(current, seconds, now):
        assert current is binding and seconds == 23
        frame.write_bytes(b"fixture")
        return str(frame), current

    monkeypatch.setattr(video, "capture_still", capture)
    settings = {"enable_frames": True, "enable_transcript": True}
    seen = []
    handler = diode_media.VideoHandler()

    def dispatch(args):
        seen.append(args)
        return handler(args)

    with worker(dispatch) as path:
        state = video.ServiceState(media_socket=path)
        assert video.handle_command("search map", settings, state)[0] == "found map"
        result, _ = video.handle_command(f"transcript {vid} 1 2", settings, state)
        assert result == f"{vid} 1-2"
        assert "is bound" in video.handle_command(f"watch {vid}", settings, state)[0]
        assert state.binding.manifest is None
        assert "past the end" in video.handle_command("still 61", settings, state)[0]
        result, _ = video.handle_command("still 23", settings, state)
        assert result.startswith("frame written to stills/")
        assert next((tmp_path / "stills").iterdir()).read_bytes() == b"fixture"
        assert not frame.exists()
        assert seen == [
            ["search", "map"],
            ["transcript", vid, 1, 2],
            ["watch", vid],
            ["still", vid, 23],
        ]
        assert len(state.video_history) == 1
        assert len(state.still_history) == 1
        assert len(state.text_history) == 2
        assert "not available" in video.handle_command("still 2", {}, state)[0]
        monkeypatch.setenv("VIDEO_TEXT_HOURLY_MAX", "2")
        assert "limit" in video.handle_command("search river", settings, state)[0]
        assert len(seen) == 4


@pytest.mark.parametrize(
    "args",
    [
        ["camera", "1"],
        ["watch", "https://example.org"],
        ["still", "abcdefghijk", -1],
        ["unknown"],
        ["search", ""],
        ["transcript", "abcdefghijk", 0, -1],
    ],
)
def test_video_worker_revalidates_requests(args):
    with pytest.raises(ValueError):
        diode_media.VideoHandler()(args)


def test_failed_transport_never_falls_back_to_direct_retrieval(tmp_path, monkeypatch):
    state = video.ServiceState(media_socket=str(tmp_path / "missing.sock"))
    monkeypatch.setattr(video, "search", lambda q: pytest.fail("direct retrieval"))
    with pytest.raises(OSError):
        video.handle_command("search river", {}, state)
    assert len(state.text_history) == 1


def test_request_and_response_sizes_are_bounded(monkeypatch):
    with pytest.raises(ValueError):
        media_link.request("absent", "x" * media_link.REQUEST_LIMIT)
    monkeypatch.setattr(media_link, "RESPONSE_LIMIT", 4)
    with worker(lambda _: b"12345") as path, pytest.raises(OSError, match="unavailable"):
        media_link.request(path, "request")


def test_worker_environment_is_allowlisted(monkeypatch):
    monkeypatch.setenv("ELEVENLABS_API_KEY", "fixture")
    monkeypatch.setenv("SENSE_FEEDS", "catalog")
    common = {"PATH", "HOME", "XDG_CACHE_HOME"}
    assert set(diode_start.worker_env("video")) == common | {"VIDEO_DIR"}
    assert set(diode_start.worker_env("camera")) == common | {"SENSE_FEEDS"}
