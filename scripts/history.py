"""Standalone loopback history browser for a specified evidence directory or demo.

The Compose observer already includes live history. This optional operator command
reads files directly and maintains its own state outside the source directories.
"""

import argparse
import hashlib
import signal
import sys
import threading
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from aurora_history import config  # noqa: E402
from aurora_history.fixtures import build_fixture  # noqa: E402
from aurora_history.indexer import Indexer  # noqa: E402
from aurora_history.server import (  # noqa: E402
    BIND,
    DEFAULT_PORT,
    HostRuntime,
    make_server,
    start_background,
)
from aurora_history.sources import (  # noqa: E402
    DirectorySource,
    Source,
)
from aurora_history.store import Store  # noqa: E402
from aurora_history.summaries import DemoWriter, HttpWriter, Writer  # noqa: E402
from aurora_history.worker import Worker, jobs_resume, jobs_retry, jobs_status  # noqa: E402

INDEX_NAME = "index.sqlite"
SEGMENTS_NAME = "segments"
DEMO_STATE = "state"
ENDPOINT_VARIABLES = "STAGE_SUMMARY_BASE_URL or LLM_BASE_URL, and STAGE_SUMMARY_MODEL or LLM_MODEL"
JOB_COMMANDS = {"status": None, "retry": jobs_retry, "resume": jobs_resume}


class DemoDirectoryError(Exception):
    """A --demo directory that is neither empty nor one demo mode built."""


def _store(root: Path, n: int) -> Store:
    return Store(config.host_state(root, n) / INDEX_NAME)


def _runtime(
    n: int, store: Store, source: Source, writer: Writer | None, settings, status: dict
) -> HostRuntime:
    indexer = Indexer(store, source, store.path.parent / SEGMENTS_NAME)
    worker = Worker(store, writer, settings, indexer.state)
    return HostRuntime(n, store, indexer, worker, status)


def host_runtimes(
    root: Path,
    hosts: int,
    settings: config.Settings,
    writer: Writer | None,
    *,
    run_dir=None,
    snapshot=None,
) -> dict[int, HostRuntime]:
    """Index the specified evidence directly. No stage listener or token is involved."""
    overview = config.overview_module()
    runtimes = {}
    for n in range(1, hosts + 1):
        source = overview.source(n, run_dir=run_dir, snapshot=snapshot)
        status = {"status": "ok", "detail": None}
        if not source.transcripts.is_dir() or not source.telemetry.is_dir():
            status = {"status": "unreachable", "detail": "Missing evidence directory"}
        runtimes[n] = _runtime(n, _store(root, n), source, writer, settings, status)
    return runtimes


def summary_writer(settings: config.Settings) -> HttpWriter | None:
    """The summary model when summaries are on and an endpoint is configured."""
    if not settings.enabled:
        return None
    endpoint = config.summary_endpoint()
    if endpoint is None:
        return None
    url, key, model = endpoint
    return HttpWriter(url, key, model, timeout=settings.timeout)


def summaries_line(settings: config.Settings, writer: Writer | None) -> str:
    """What the banner says about summaries: the model's name, never its endpoint or key."""
    if writer is not None:
        return f"summaries: {writer.model}"
    if settings.enabled:
        return f"summaries: off (no summary model: set {ENDPOINT_VARIABLES})"
    return "summaries: off"


def demo_runtime(directory: Path) -> HostRuntime:
    """Host 1 read from fixture files under directory, summarised without a model.

    An empty or missing directory gets a fresh fixture; one demo mode built before
    is reused as it is. Nothing here reads `.env`.
    """
    directory = Path(directory)
    transcripts, telemetry = directory / "transcripts", directory / "telemetry"
    if directory.exists() and not directory.is_dir():
        raise DemoDirectoryError(f"{directory} is not a directory")
    if not directory.exists() or not any(directory.iterdir()):
        build_fixture(directory)
    elif not (transcripts.is_dir() and telemetry.is_dir()):
        raise DemoDirectoryError(f"{directory} is not empty and holds no demo data")
    source = DirectorySource(transcripts, telemetry)
    writer = DemoWriter()
    settings = config.Settings(enabled=True, model=writer.model)
    store = _store(directory / DEMO_STATE, 1)
    return _runtime(1, store, source, writer, settings, {"status": "demo", "detail": None})


def summaries_command(root: Path, hosts: int, command: str, out=sys.stdout) -> int:
    """Report, retry or resume every host's summary jobs; starts nothing, calls no model.

    A host with no index yet is reported as such and left without one.
    """
    action = JOB_COMMANDS[command]
    for n in range(1, hosts + 1):
        path = config.host_state(root, n) / INDEX_NAME
        if not path.is_file():
            print(f"host {n}: no index", file=out)
            continue
        store = Store(path)
        done = ""
        if action is not None:
            done = f"requeued {action(store)}; "
        counts = ", ".join(f"{name} {count}" for name, count in jobs_status(store).items())
        print(f"host {n}: {done}{counts}", file=out)
    return 0


def _positive(kind):
    def parse(text: str):
        value = kind(text)
        if value <= 0:
            raise argparse.ArgumentTypeError(f"must be greater than 0: {text}")
        return value

    return parse


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="The agent history page for every Aurora host.")
    origin = parser.add_mutually_exclusive_group()
    origin.add_argument("--snapshot", type=Path, help="Read a saved observer snapshot")
    origin.add_argument("--run-dir", type=Path, help="Read one prepared volume directory")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument(
        "--hosts", type=_positive(int), default=None, help="default: AURORA_HOSTS from .env"
    )
    parser.add_argument(
        "--state-dir", type=Path, default=None, help="default: $XDG_STATE_HOME/aurora-history"
    )
    parser.add_argument(
        "--enable-summaries",
        action="store_true",
        help="write life summaries (also HISTORY_SUMMARIES=1 in .env)",
    )
    parser.add_argument(
        "--poll", type=_positive(float), default=None, help="seconds between index cycles"
    )
    origin.add_argument(
        "--demo",
        type=Path,
        default=None,
        metavar="DIR",
        help="serve fixture data built in DIR, with its state under DIR/state",
    )
    parser.add_argument(
        "--summaries",
        choices=tuple(JOB_COMMANDS),
        default=None,
        help="report, retry or resume summary jobs, then exit",
    )
    return parser


def _serve(
    port: int, runtimes: dict, worker_enabled: bool, poll: float, title: str, lines: list[str]
) -> int:
    """Listen, start one indexing thread per host, and serve until interrupted or stopped."""
    try:
        server = make_server(port, runtimes, worker_enabled)
    except OSError as exc:
        print(f"aurora history: cannot listen on {BIND}:{port}: {exc.strerror}", file=sys.stderr)
        return 1
    print(f"aurora history: {title}")
    for line in [*lines, f"http://{BIND}:{server.server_address[1]}/history"]:
        print(f"  {line}", flush=True)
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda signum, frame: sys.exit(0))
    start_background(runtimes, poll, stop)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        server.server_close()
    return 0


def main(argv=None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    if args.demo is not None and (args.state_dir is not None or args.hosts is not None):
        parser.error("--demo serves host 1 with its state under DIR/state")

    if args.summaries is not None and args.demo is not None:
        return summaries_command(args.demo / DEMO_STATE, 1, args.summaries)

    if args.demo is not None:
        try:
            runtime = demo_runtime(args.demo)
        except DemoDirectoryError as exc:
            print(f"aurora history: {exc}", file=sys.stderr)
            return 2
        settings = runtime.worker.settings
        lines = [summaries_line(settings, runtime.worker.writer)]
        poll = args.poll or settings.poll_seconds
        return _serve(args.port, {1: runtime}, True, poll, f"demo data from {args.demo}", lines)

    overview = config.overview_module()
    if args.snapshot:
        hosts = len(overview.saved_agents(args.snapshot))
    else:
        hosts = args.hosts or overview.host_count()
    if not 1 <= hosts <= 20:
        parser.error("Choose 1 to 20 agents")
    root = config.state_root(args.state_dir)
    evidence = args.snapshot or args.run_dir
    if evidence and args.state_dir is None:
        identity = hashlib.sha256(str(evidence.resolve()).encode()).hexdigest()[:24]
        root /= identity
    if args.summaries is not None:
        return summaries_command(root, hosts, args.summaries)
    if not evidence:
        parser.error(
            "Use the Compose dashboard for live history or specify --run-dir, --snapshot or --demo"
        )
    settings = config.load_settings(args.enable_summaries)
    writer = summary_writer(settings)
    runtimes = host_runtimes(
        root, hosts, settings, writer, run_dir=args.run_dir, snapshot=args.snapshot
    )
    lines = [summaries_line(settings, writer), f"state: {root}"]
    for n, runtime in sorted(runtimes.items()):
        if runtime.status["status"] != "ok":
            lines.append(f"host {n} evidence unavailable")
    poll = args.poll or settings.poll_seconds
    enabled = settings.enabled and writer is not None
    return _serve(args.port, runtimes, enabled, poll, f"{hosts} host(s)", lines)


if __name__ == "__main__":
    sys.exit(main())
