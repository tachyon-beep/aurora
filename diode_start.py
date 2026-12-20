"""Start the diode and its media workers. Pass speech settings only to the main diode."""

import os
import subprocess
import sys
import time


def worker_env(kind):
    env = {"PATH": os.environ["PATH"], "HOME": "/tmp", "XDG_CACHE_HOME": "/tmp"}
    if kind == "camera":
        env["SENSE_FEEDS"] = os.environ.get("SENSE_FEEDS", "[]")
    elif kind == "video":
        env["VIDEO_DIR"] = "/tmp/video"
    else:
        raise ValueError("unknown media worker")
    return env


def main():
    workers = {}
    with subprocess.Popen([sys.executable, "diode.py"]) as diode:
        while diode.poll() is None:
            for kind in ("video", "camera"):
                if kind not in workers or workers[kind].poll() is not None:
                    workers[kind] = subprocess.Popen(
                        [sys.executable, "diode_media.py", kind], env=worker_env(kind)
                    )
            time.sleep(2)
        return diode.returncode


if __name__ == "__main__":
    sys.exit(main())
