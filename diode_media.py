"""Two independent, single-request-at-a-time workers inside the diode container."""

import json
import os
import socketserver
import stat
import struct
import sys
import tempfile
import time
from pathlib import Path

import media_link
import sense
import video


def camera_handler(feeds):
    sources = {feed["dir"]: feed for feed in feeds}

    def capture(args):
        if not isinstance(args, list) or len(args) != 1 or not isinstance(args[0], str):
            raise ValueError("expected camera number")
        feed = sources[args[0]]
        with tempfile.TemporaryDirectory() as work:
            frame = Path(work) / "frame.jpg"
            if not sense.capture_source(feed, frame):
                raise OSError("capture failed")
            return struct.pack("!d", frame.stat().st_mtime) + frame.read_bytes()

    return capture


class VideoHandler:
    """Keep signed manifest URLs inside the diode. Only the current binding is cached."""

    def __init__(self):
        self.binding = None

    def __call__(self, args):
        if not isinstance(args, list):
            raise TypeError("expected operation")
        match args:
            case ["search", query]:
                return video.search(video.validated_query(query)).encode()
            case ["transcript", vid, start, end]:
                vid = video.validated_video_id(vid)
                start = None if start is None else video.validated_offset(start, None)
                end = None if end is None else video.validated_offset(end, None)
                return video.transcript(vid, start, end).encode()
            case ["watch", vid]:
                try:
                    binding = video.resolve_binding(video.validated_video_id(vid))
                except video.NoVideo:
                    return json.dumps(media_link.NO_VIDEO).encode()
                if binding is None:
                    raise OSError("lookup failed")
                self.binding = binding
                return json.dumps(binding.duration).encode()
            case ["still", vid, seconds]:
                vid = video.validated_video_id(vid)
                seconds = video.validated_offset(seconds, video.DURATION_MAX_SECONDS)
                if self.binding is None or self.binding.video_id != vid:
                    # The diode may have restarted while the client kept its binding.
                    self.binding = video.resolve_binding(vid)
                if self.binding is None:
                    raise OSError("video unavailable")
                video.validated_offset(seconds, self.binding.duration)
                path, self.binding = video.capture_still(self.binding, seconds, time.time())
                if not path:
                    raise OSError("frame unavailable")
                try:
                    return Path(path).read_bytes()
                finally:
                    Path(path).unlink(missing_ok=True)
            case _:
                raise ValueError("unknown media operation")


class MediaRequest(socketserver.StreamRequestHandler):
    timeout = 5

    def handle(self):
        try:
            raw = self.rfile.read(media_link.REQUEST_LIMIT + 1)
            if len(raw) > media_link.REQUEST_LIMIT:
                raise ValueError("request too large")
            data = self.server.dispatch(json.loads(raw))
            if len(data) > media_link.RESPONSE_LIMIT:
                raise ValueError("response too large")
        except (OSError, KeyError, ValueError, TypeError, RecursionError, OverflowError) as exc:
            print(f"media request failed: {type(exc).__name__}", file=sys.stderr, flush=True)
            data = b""
        try:
            self.wfile.write(media_link.LENGTH.pack(len(data)))
            self.wfile.write(data)
        except OSError:
            pass


def serve(path, dispatch):
    target = Path(path)
    try:
        info = target.lstat()
    except FileNotFoundError:
        pass
    else:
        if not stat.S_ISSOCK(info.st_mode):
            raise ValueError("expected a private socket path")
        target.unlink()
    with socketserver.UnixStreamServer(path, MediaRequest) as server:
        target.chmod(0o600)
        server.dispatch = dispatch
        server.serve_forever()


if __name__ == "__main__":
    if sys.argv[1] == "camera":
        serve(media_link.CAMERA_SOCKET, camera_handler(sense.load_feeds(os.environ["SENSE_FEEDS"])))
    elif sys.argv[1] == "video":
        serve(media_link.VIDEO_SOCKET, VideoHandler())
