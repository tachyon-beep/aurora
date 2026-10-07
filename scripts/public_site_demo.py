#!/usr/bin/env python3
"""Run the real public-site pipeline against isolated synthetic records and a fake writer."""

import argparse
from pathlib import Path
import signal
import sys
import threading
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from aurora_history.server import make_server as history_server, run_cycle
from aurora_public.collect import collect
from aurora_public.config import Settings
from aurora_public.editorial import EditorialStore
from aurora_public.newsroom import Newsroom
from aurora_public.server import make_site_server
from aurora_public.upstream import HistoryUpstream
from aurora_public.writer import EditorialWorker, FakeWriter, ProviderConfig
from scripts.history import demo_runtime

MARKER = "aurora-public-build-fixture-v1"


def seed(settings):
    room = Newsroom(settings.database, settings.world, fixture=True)
    collect(settings, room)
    if room.snapshot()["edition"]:
        return room
    scenario = EditorialStore(settings.database.parent / "scenario.sqlite")
    scenario.advance()
    scenario.advance()
    by_key = {source["key"]: source for source in room.sources(limit=100)}
    decisions = []
    for story in scenario.snapshot()["stories"]:
        source_ids = [
            by_key[parse_qs(urlsplit(s["href"]).query)["entry"][0]]["id"] for s in story["sources"]
        ]
        decisions.append(
            {
                "action": "publish",
                "slug": story["slug"],
                "headline": story["headline"],
                "standfirst": story["standfirst"],
                "body": story["body"],
                "topic": story["topic"],
                "kind": story["kind"],
                "source_ids": source_ids,
            }
        )
    writer = FakeWriter(
        decisions, config=ProviderConfig(maximum_daily_requests=1, max_candidates=100)
    )
    result = EditorialWorker(room, writer).cycle()
    if result["status"] != "published":
        raise ValueError("Synthetic editorial seed did not apply")
    return room


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--demo", type=Path, required=True)
    parser.add_argument("--port", type=int, default=8129)
    args = parser.parse_args(argv)
    root = args.demo.absolute()
    marker = root / ".public-build-fixture"
    if (
        root.exists()
        and any(root.iterdir())
        and (not marker.is_file() or marker.read_text() != MARKER)
    ):
        parser.error("Use an empty directory or a previous public-site demo directory")
    root.mkdir(parents=True, exist_ok=True)
    marker.write_text(MARKER)
    runtime = demo_runtime(root / "reader")
    run_cycle(runtime, "demo")
    for _ in range(12):
        if runtime.worker.cycle()["ran"] == 0:
            break
    blog = root / "blog"
    blog.mkdir(exist_ok=True)
    publication = blog / "20260928_132000_000000.md"
    if not publication.exists():
        publication.write_text(
            "# A note for the next life\n\nThis is a synthetic publication for the local public-site review.\n\nThe counter's recorded edit can be explored in Content. This page demonstrates a retained original output, not an editorial report.\n",
            encoding="utf-8",
        )
    upstream = history_server(0, {1: runtime}, True)
    thread = threading.Thread(target=upstream.serve_forever, daemon=True)
    thread.start()
    config = Settings(
        "synthetic-build-review",
        root / "newsroom.sqlite",
        {1: runtime.store.path},
        blog,
        upstream.server_address[1],
        args.port,
        True,
        {},
        feedback_enabled=True,
    )
    server = None
    try:
        room = seed(config)
        server = make_site_server(config, room, HistoryUpstream(config.history_port))
        signal.signal(signal.SIGTERM, lambda signum, frame: sys.exit(0))
        print(
            f"Synthetic pipeline preview: http://127.0.0.1:{server.server_address[1]}/", flush=True
        )
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        if server is not None:
            server.server_close()
        upstream.shutdown()
        upstream.server_close()
        thread.join(timeout=5)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
