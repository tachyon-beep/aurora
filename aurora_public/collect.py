"""Explicit ingestion command: readers never import or invoke this module."""

from datetime import datetime, timezone

from aurora_public.sources import collect_history, collect_outputs


def collect(settings, newsroom):
    health = dict(newsroom.snapshot().get("health") or {})
    now = datetime.now(timezone.utc)
    observed = now.isoformat()
    added, candidates = [], 0

    def save(sources):
        nonlocal candidates
        saved = newsroom.ingest(sources, health=health)
        added.extend(saved["added"])
        candidates += saved["candidates"]

    for host, path in sorted(settings.history.items()):
        name = f"host-{host}"
        previous = health.get(name, {})
        if (
            settings.history_max_age_seconds is not None
            and previous.get("status") != "world_changed"
        ):
            try:
                stale = now.timestamp() - path.stat().st_mtime > settings.history_max_age_seconds
            except OSError:
                stale = False
            if stale:
                health[name] = previous | {
                    "status": "unavailable",
                    "detail": "History snapshot is stale.",
                    "checked_at": observed,
                }
                save([])
                continue
        result = collect_history(path, settings.world, host, after=previous.get("cursor", 0))
        continuity = (
            (
                previous.get("anchor")
                and result["status"] in ("ok", "empty")
                and previous["anchor"] != result.get("anchor")
            )
            or (
                result.get("revision") is not None
                and previous.get("revision", 0) is not None
                and result["revision"] < previous.get("revision", 0)
            )
            or (
                result.get("cursor", 0) < previous.get("cursor", 0)
                and result["status"] in ("ok", "empty")
            )
        )
        if previous.get("status") == "world_changed" or continuity:
            health[name] = previous | {
                "status": "world_changed",
                "checked_at": observed,
                "detail": "Source continuity changed; configure a separate world and state store.",
            }
            save([])
            continue
        sources = []
        if result["status"] in ("ok", "empty"):
            sources.extend(result["sources"])
            health[name] = {
                k: result.get(k) for k in ("cursor", "anchor", "revision", "status", "detail")
            }
        else:
            health[name] = previous | {"status": result["status"], "detail": result["detail"]}
        health[name]["checked_at"] = observed
        save(sources)
    if settings.outputs is not None:
        result = collect_outputs(settings.outputs, settings.world, limit=1000)
        sources = result["sources"]
        health["outputs"] = {
            "status": result["status"],
            "detail": result["detail"],
            "checked_at": observed,
        }
        save(sources)
    return {"added": added, "candidates": candidates, "health": health}
