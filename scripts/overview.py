"""Print a local fleet summary without starting a web service or a model worker."""

import argparse
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))
from aurora_history.sources import DirectorySource  # noqa: E402
from scripts import volume_images  # noqa: E402
from scripts.build_compose import primary_model  # noqa: E402
from scripts.build_console_seed import env_value, source_path  # noqa: E402
from stage import data  # noqa: E402


def _env(name, default=""):
    return (env_value(name, source_path(REPO_ROOT)) or default).strip()


def host_count():
    """How many hosts the operator's environment file configures."""
    raw = _env("AURORA_HOSTS")
    try:
        return max(1, int(raw))
    except ValueError:
        return 1


def configured_model(n):
    return primary_model(n, _env)


def configured_effort(n):
    """Match the global effort for host 1 and the entrypoint overrides for later hosts."""
    override = _env(f"HOST{n}_REASONING_EFFORT") if n > 1 else ""
    return (override or _env("REASONING_EFFORT")).lower()


def summary_endpoint():
    """An optional endpoint for the separately invoked history CLI only."""
    if _env("STAGE_SUMMARY_BASE_URL"):
        base, key = _env("STAGE_SUMMARY_BASE_URL"), _env("STAGE_SUMMARY_API_KEY")
    else:
        base, key = _env("LLM_BASE_URL"), _env("LLM_API_KEY")
    model = _env("STAGE_SUMMARY_MODEL") or _env("LLM_MODEL")
    if not base or not model:
        return None
    return base.rstrip("/") + "/chat/completions", key, model


def source(n, *, run_dir=None, snapshot=None):
    """Use the same directory source for mounted runs and saved operator captures."""
    if snapshot is not None:
        root = snapshot / f"agent-{n}"
        return DirectorySource(root / "transcripts", root / "telemetry")
    root = run_dir or volume_images.volumes_root()
    return DirectorySource(
        *(root / volume_images.host_name(name, n) / "data" for name in ("transcripts", "telemetry"))
    )


def saved_agents(snapshot):
    from review.server import SavedFleet

    return SavedFleet(snapshot).fleet()["agents"]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    origin = parser.add_mutually_exclusive_group()
    origin.add_argument("--snapshot", type=Path)
    origin.add_argument("--run-dir", type=Path)
    parser.add_argument("--hosts", type=int)
    args = parser.parse_args(argv)
    if args.snapshot:
        rows = saved_agents(args.snapshot)
    else:
        count = args.hosts if args.hosts is not None else host_count()
        if not 1 <= count <= 20:
            parser.error("Choose 1 to 20 slots")
        rows = [
            {"agent": n, "model": configured_model(n), "effort": configured_effort(n)}
            for n in range(1, count + 1)
        ]
    for row in rows:
        n = row["agent"]
        src = source(n, run_dir=args.run_dir, snapshot=args.snapshot)
        present = src.live.is_file(follow_symlinks=False)
        turns, lines = data.load_tail_turns(src.live) if present else ([], 0)
        print(
            json.dumps(
                {
                    "agent": n,
                    "model": row["model"],
                    "effort": row.get("effort"),
                    "live_segment_lines": lines if present else None,
                    "last_core_timestamp": turns[-1].get("timestamp") if turns else None,
                }
            )
        )


if __name__ == "__main__":
    main()
