#!/usr/bin/env python3
"""Serve the unified site or explicitly operate its isolated editorial store."""

import argparse
import dataclasses
import fcntl
import json
import os
from pathlib import Path
import re
import signal
import sqlite3
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from aurora_public.config import healthy, load
from aurora_public.newsroom import Newsroom
from aurora_public.server import make_site_server
from aurora_public.upstream import HistoryUpstream, Unavailable


def _emit(value):
    print(json.dumps(value, ensure_ascii=False, indent=2))


def _provider(settings):
    from aurora_public.writer import HttpWriter, ProviderConfig

    raw = dict(settings.provider)
    if "api_key" in raw:
        raise ValueError("Use api_key_env; do not store a provider credential in configuration")
    variable = raw.pop("api_key_env", None)
    names = {field.name for field in dataclasses.fields(ProviderConfig)} - {"api_key"}
    if set(raw) - names:
        raise ValueError("Unknown provider configuration fields")
    if variable is not None and (
        not isinstance(variable, str) or not re.fullmatch(r"[A-Z][A-Z0-9_]{0,99}", variable)
    ):
        raise ValueError("api_key_env must name a dedicated environment variable")
    if not raw.get("enabled", False):
        return None
    if variable and not os.environ.get(variable):
        raise ValueError("Configured provider credential is not available")
    return HttpWriter(
        ProviderConfig(**raw, api_key=os.environ.get(variable, "") if variable else "")
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True, type=Path)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("init", "collect", "serve", "check", "status", "candidates"):
        commands.add_parser(name)
    apply = commands.add_parser(
        "apply", help="Apply reviewed editorial decisions from a local JSON file"
    )
    apply.add_argument("decisions", type=Path)
    apply.add_argument("--expected-edition", type=int, required=True)
    apply.add_argument("--expected-state-version", type=int, required=True)
    write = commands.add_parser("write", help="Explicitly run one configured editorial model cycle")
    write.add_argument(
        "--allow-provider",
        action="store_true",
        help="Allow the configured provider request within its explicit budget",
    )
    args = parser.parse_args(argv)
    try:
        settings = load(args.config)
        if args.command != "init" and not settings.database.is_file():
            raise ValueError(
                "Editorial state is absent; run init with a dedicated empty state path"
            )
        newsroom = Newsroom(settings.database, settings.world, fixture=settings.fixture)
        upstream = HistoryUpstream(settings.history_port)
        if args.command == "init":
            _emit(
                {
                    "world": settings.world,
                    "fixture": settings.fixture,
                    "edition": newsroom.snapshot()["edition"],
                }
            )
        elif args.command == "collect":
            from aurora_public.collect import collect

            with open(str(settings.database) + ".collect.lock", "a") as lock:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    raise ValueError("Another source collection is already running") from None
                _emit(collect(settings, newsroom))
        elif args.command == "apply":
            if args.decisions.stat().st_size > 256_000:
                raise ValueError("Decision file is too large")
            decisions = json.loads(args.decisions.read_text(encoding="utf-8"))
            snapshot = newsroom.apply(
                decisions,
                expected_edition=args.expected_edition,
                expected_state_version=args.expected_state_version,
            )
            _emit({"edition": snapshot["edition"], "stories": len(snapshot["stories"])})
        elif args.command == "candidates":
            _emit(newsroom.candidates())
        elif args.command == "status":
            snapshot = newsroom.snapshot()
            _emit(
                {
                    k: snapshot.get(k)
                    for k in (
                        "world",
                        "fixture",
                        "edition",
                        "state_version",
                        "published_at",
                        "status",
                        "health",
                    )
                }
            )
        elif args.command == "write":
            if not args.allow_provider:
                raise ValueError(
                    "write requires --allow-provider after provider and budget approval"
                )
            from aurora_public.writer import EditorialWorker

            _emit(EditorialWorker(newsroom, _provider(settings)).cycle())
        elif args.command == "check":
            _provider(settings)  # Validate explicit configuration; this makes no request.
            try:
                status, body, _, _ = upstream.get("/api/hosts")
                connected = status == 200 and isinstance(json.loads(body).get("hosts"), list)
            except (Unavailable, ValueError):
                connected = False
            health = newsroom.snapshot().get("health") or {}
            required = [f"host-{n}" for n in settings.history] + (
                ["outputs"] if settings.outputs else []
            )
            feedback_writable = (
                os.access(settings.outputs, os.W_OK | os.X_OK)
                if settings.feedback_enabled
                else None
            )
            ready = (
                connected
                and bool(required)
                and all(healthy(health.get(n)) for n in required)
                and feedback_writable is not False
            )
            _emit(
                {
                    "ready": ready,
                    "history_connected": connected,
                    "sources": {
                        n: health.get(n, {}).get("status", "not_collected") for n in required
                    },
                    "fixture": settings.fixture,
                    "provider_enabled": bool(settings.provider.get("enabled", False)),
                    "feedback_enabled": settings.feedback_enabled,
                    "feedback_directory_writable": feedback_writable,
                    "public_cutover_performed": False,
                }
            )
            return 0 if ready else 1
        else:
            server = make_site_server(settings, newsroom, upstream)
            signal.signal(signal.SIGTERM, lambda signum, frame: sys.exit(0))
            print(
                f"Aurora {'fixture ' if settings.fixture else ''}site: http://127.0.0.1:{settings.port}/",
                flush=True,
            )
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass
            finally:
                server.server_close()
    except (OSError, ValueError, sqlite3.Error) as exc:
        # Do not echo paths, provider endpoints, generated content or credentials.
        print(
            f"aurora-public: {type(exc).__name__}: configuration or operation rejected",
            file=sys.stderr,
        )
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
