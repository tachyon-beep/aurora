"""Private local transport between each offline media service and the diode."""

import json
import socket
import struct

CAMERA_SOCKET = "/diode_camera/media.sock"
VIDEO_SOCKET = "/diode_video/media.sock"
REQUEST_LIMIT = 4096
RESPONSE_LIMIT = 16 * 1024 * 1024
LENGTH = struct.Struct("!I")
# The answer to a watch request in place of a duration.
NO_VIDEO = "no video"


def request(path, *args):
    """One bounded JSON request, one length-delimited result. Never retry a charged operation."""
    payload = json.dumps(args, ensure_ascii=False, allow_nan=False).encode()
    if len(payload) > REQUEST_LIMIT:
        raise ValueError("media request too large")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
        conn.settimeout(210)
        conn.connect(path)
        conn.sendall(payload)
        conn.shutdown(socket.SHUT_WR)
        with conn.makefile("rb") as stream:
            header = stream.read(LENGTH.size)
            if len(header) != LENGTH.size:
                raise OSError("missing media response")
            (size,) = LENGTH.unpack(header)
            if not 0 < size <= RESPONSE_LIMIT:
                raise OSError("media unavailable")
            result = stream.read(size)
            if len(result) != size:
                raise OSError("incomplete media response")
            return result
