#!/bin/sh
set -eu

exec python -u -B - <<'PY'
import subprocess
import sys
import threading
from pathlib import Path

from aurora_public.config import load
from scripts import public_site

CONFIG = "/config/settings.json"
INTERVAL = 30
COLLECT_TIMEOUT = 25

try:
    settings = load(CONFIG)
    if settings.port != 8130:
        raise ValueError("The public container serves only loopback port 8130")
    if settings.provider.get("enabled", False) or settings.fixture:
        raise ValueError("The production container requires a disabled provider and real provenance")
    if not settings.database.resolve().is_relative_to(Path("/state")):
        raise ValueError("The editorial database must use the dedicated state volume")
    if not settings.database.is_file():
        if public_site.main(["--config", CONFIG, "init"]) != 0:
            raise ValueError("Editorial initialization failed")
except Exception:
    print("Public container configuration or initialization failed", file=sys.stderr, flush=True)
    sys.exit(1)

stopping = threading.Event()
lock = threading.Lock()
active = None


def finish(process):
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=3)


def collect():
    global active
    while not stopping.is_set():
        with lock:
            if stopping.is_set():
                return
            process = subprocess.Popen(
                [sys.executable, "-B", "/app/scripts/public_site.py", "--config", CONFIG, "collect"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            active = process
        try:
            if process.wait(timeout=COLLECT_TIMEOUT) != 0 and not stopping.is_set():
                print("Public source collection failed; it will retry", file=sys.stderr, flush=True)
        except subprocess.TimeoutExpired:
            finish(process)
            if not stopping.is_set():
                print("Public source collection timed out; it will retry", file=sys.stderr, flush=True)
        finally:
            with lock:
                active = None
        stopping.wait(INTERVAL)


collector = threading.Thread(target=collect, name="public-collector", daemon=True)
collector.start()
try:
    sys.exit(public_site.main(["--config", CONFIG, "serve"]))
finally:
    stopping.set()
    with lock:
        if active is not None:
            finish(active)
    collector.join(timeout=5)
PY
