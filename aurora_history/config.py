"""Operator settings for the history page, read from the same `.env` as scripts/overview.py.

The page runs on the operator's host beside overview.py and reuses its helpers (console
ports and tokens, the host count, the summary endpoint) rather than reading `.env` a
second way. Its own state lives under the operator's XDG state directory, outside the
repository and every container volume.
"""

import os
import sys
from dataclasses import dataclass
from pathlib import Path

STATE_DIR_NAME = "aurora-history"


def repo_root() -> Path:
    return Path(__file__).resolve().parent.parent


def overview_module():
    """scripts/overview.py, imported the way it imports its own neighbours."""
    scripts = str(repo_root() / "scripts")
    if scripts not in sys.path:
        sys.path.insert(0, scripts)
    import overview

    return overview


def state_root(override: Path | None) -> Path:
    """Where every host's index and summaries live: the override, else the XDG state home."""
    if override is not None:
        return Path(override)
    xdg = os.environ.get("XDG_STATE_HOME", "")
    base = Path(xdg) if xdg and Path(xdg).is_absolute() else Path.home() / ".local" / "state"
    return base / STATE_DIR_NAME


def host_state(root: Path, n: int) -> Path:
    return Path(root) / f"host-{n}"


@dataclass
class Settings:
    enabled: bool
    model: str | None
    daily_requests: int = 200
    max_chunks: int = 8
    chunk_chars: int = 60_000
    timeout: float = 600.0
    poll_seconds: float = 10.0


def summary_endpoint() -> tuple[str, str, str] | None:
    """overview.py's (url, key, model), with HISTORY_SUMMARY_MODEL choosing the model."""
    overview = overview_module()
    endpoint = overview.summary_endpoint()
    if endpoint is None:
        return None
    url, key, model = endpoint
    return url, key, overview._env("HISTORY_SUMMARY_MODEL") or model


def load_settings(enable_flag: bool, **overrides) -> Settings:
    """Summaries are on with --enable-summaries or HISTORY_SUMMARIES=1 in `.env`.

    ``max_chunks`` is clamped so a whole run (a note per chunk, the final pass and one
    retry) fits the daily request budget with room to spare.
    """
    overview = overview_module()
    enabled = enable_flag or overview._env("HISTORY_SUMMARIES") == "1"
    endpoint = overview.summary_endpoint()
    model = overview._env("HISTORY_SUMMARY_MODEL") or (endpoint[2] if endpoint else None)
    settings = Settings(enabled=enabled, model=model, **overrides)
    settings.max_chunks = max(1, min(settings.max_chunks, settings.daily_requests - 3))
    return settings
