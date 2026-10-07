"""Explicit local configuration, independent of experiment credentials and defaults."""

import json
import math
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

STALE_AFTER_SECONDS = 3600


def healthy(item, now=None):
    if not isinstance(item, dict) or item.get("status") not in ("ok", "empty"):
        return False
    try:
        checked = datetime.fromisoformat(item["checked_at"])
        age = ((now or datetime.now(timezone.utc)) - checked).total_seconds()
        return -300 <= age <= STALE_AFTER_SECONDS
    except (KeyError, TypeError, ValueError):
        return False


@dataclass(frozen=True)
class Settings:
    world: str
    database: Path
    history: dict[int, Path]
    outputs: Path | None
    history_port: int
    port: int
    fixture: bool
    provider: dict
    feedback_enabled: bool = False
    public_origin: str | None = None
    history_max_age_seconds: float | None = None


def load(path):
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("Configuration must be a JSON object")
    allowed = {
        "world",
        "database",
        "history",
        "outputs",
        "history_port",
        "port",
        "fixture",
        "provider",
        "feedback_enabled",
        "public_origin",
        "history_max_age_seconds",
    }
    if set(raw) - allowed:
        raise ValueError("Unknown configuration fields")
    world = raw.get("world")
    if not isinstance(world, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,79}", world):
        raise ValueError("world must be an explicit stable identifier")

    def absolute(value):
        if not isinstance(value, str) or not Path(value).is_absolute():
            raise ValueError("Data paths must be explicit absolute paths")
        return Path(value)

    database = absolute(raw.get("database"))
    entries = raw.get("history", {})
    if not isinstance(entries, dict) or len(entries) > 64:
        raise ValueError("history must map at most 64 host numbers to index paths")
    history = {}
    for host, index in entries.items():
        if not re.fullmatch(r"[1-9][0-9]{0,3}", host):
            raise ValueError("Host identifiers must be positive numbers")
        history[int(host)] = absolute(index)
    outputs = absolute(raw["outputs"]) if raw.get("outputs") is not None else None
    if database.resolve() in {index.resolve() for index in history.values()}:
        raise ValueError("Editorial state must be separate from history indexes")
    if outputs and database.resolve().is_relative_to(outputs.resolve()):
        raise ValueError("Editorial state must not be stored in the shared output directory")
    ports = []
    for name, default in (("history_port", 8098), ("port", 8129)):
        value = raw.get(name, default)
        if type(value) is not int or not 1 <= value <= 65535:
            raise ValueError(f"{name} must be a valid TCP port")
        ports.append(value)
    if ports[0] == ports[1]:
        raise ValueError("The site and upstream history ports must differ")
    fixture = raw.get("fixture", False)
    if type(fixture) is not bool:
        raise ValueError("fixture must be true or false")
    provider = raw.get("provider", {})
    if not isinstance(provider, dict):
        raise ValueError("provider must be an object")
    feedback = raw.get("feedback_enabled", False)
    if type(feedback) is not bool or (feedback and outputs is None):
        raise ValueError("feedback_enabled requires a configured publication directory")
    origin = raw.get("public_origin")
    if origin is not None:
        if not isinstance(origin, str):
            raise ValueError("public_origin must be an exact HTTP origin")
        try:
            parsed = urlsplit(origin)
            parsed.port
        except ValueError:
            raise ValueError("Invalid public_origin") from None
        if (
            parsed.scheme not in ("http", "https")
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.path
            or parsed.query
            or parsed.fragment
            or origin != f"{parsed.scheme}://{parsed.netloc}"
            or any(ord(char) <= 32 or ord(char) >= 127 for char in origin)
        ):
            raise ValueError("public_origin must be an exact HTTP origin")
    max_age = raw.get("history_max_age_seconds")
    if max_age is not None and (
        type(max_age) not in (int, float) or not math.isfinite(max_age) or not 30 <= max_age <= 3600
    ):
        raise ValueError("history_max_age_seconds must be between 30 and 3600 seconds")
    return Settings(
        world, database, history, outputs, *ports, fixture, provider, feedback, origin, max_age
    )
