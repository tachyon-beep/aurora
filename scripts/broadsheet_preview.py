#!/usr/bin/env python3
"""Serve a loopback-only fixture edition without reading live settings or model keys."""

import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from aurora_history.server import run_cycle
from aurora_public.editorial import EditorialStore
from aurora_public.server import make_server
from scripts.history import demo_runtime

MARKER = "aurora-public-fixture-v1"


def prepare(directory):
    directory = Path(directory)
    marker = directory / ".fixture-preview"
    if directory.exists() and any(directory.iterdir()) and not marker.is_file():
        raise ValueError("Use an empty preview directory; existing unmarked data is never opened.")
    directory.mkdir(parents=True, exist_ok=True)
    if marker.exists() and marker.read_text() != MARKER:
        raise ValueError("Unrecognized preview directory marker.")
    marker.write_text(MARKER)
    runtime = demo_runtime(directory / "reader")
    run_cycle(runtime, "demo")
    if runtime.status["status"] != "demo":
        raise ValueError("Synthetic reader indexing failed.")
    for _ in range(12):
        if runtime.worker.cycle()["ran"] == 0:
            break
    return runtime, EditorialStore(directory / "editorial.sqlite")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--demo", type=Path, required=True, help="Dedicated synthetic preview state"
    )
    parser.add_argument("--port", type=int, default=8128)
    parser.add_argument(
        "--advance", action="store_true", help="Advance one fake editorial edition and exit"
    )
    args = parser.parse_args(argv)
    try:
        runtime, editorial = prepare(args.demo)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    if args.advance:
        snapshot = editorial.advance()
        print(json.dumps({"edition": snapshot["edition"], "fixture": True}))
        return 0
    server = make_server(args.port, {1: runtime}, editorial)
    print(f"Fixture preview: http://127.0.0.1:{server.server_address[1]}/", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
