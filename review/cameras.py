"""Expose one shared camera gallery, keeping a paused run's preview distinct."""

import json
import os
import re
from pathlib import Path

from review.records import RecordResponse
from stage import data, sensecam

CATALOG = Path(__file__).resolve().parents[1] / "camera_catalog.json"
FRAME_PATH = re.compile(r"/api/cameras/([0-9]+)/([0-9]+\.jpg)")


def gallery(records, fleet, preview):
    catalog = {item["dir"]: item for item in json.loads(CATALOG.read_text())}
    if preview is not None:
        frames = sensecam.newest_frames(preview)
        statuses = sensecam.feed_status(preview)
        feeds = []
        for feed in catalog:
            frame = frames.get(feed, {})
            name = frame.get("name")
            feeds.append(
                {
                    "feed": feed,
                    "captured_epoch": frame.get("captured_epoch"),
                    "state": statuses.get(feed, {}).get("state"),
                    "lively": statuses.get(feed, {}).get("lively"),
                    "url": f"/api/cameras/{feed}/{name}" if name else None,
                }
            )
    else:
        for agent in fleet["agents"]:
            if not agent.get("stage"):
                continue
            result = records.get(agent["agent"], "sense", {})
            if result.status == 200:
                feeds = json.loads(result.body)["feeds"]
                break
        else:
            return RecordResponse.json({"error": "camera_source_unavailable"}, 503)
    for feed in feeds:
        info = catalog.get(feed["feed"], {})
        feed.update({key: info.get(key) for key in ("title", "credit", "source", "license_url")})
    return RecordResponse.json({"feeds": feeds, "preview": preview is not None})


def photo(root, feed, name):
    path = sensecam.frame_bytes_path(root, feed, name) if root else None
    f = data.open_contained(root, path) if path else None
    if f is None:
        return RecordResponse.json({"error": "frame_not_found"}, 404)
    size = os.fstat(f.fileno()).st_size
    if size > sensecam.FRAME_MAX_BYTES:
        f.close()
        return RecordResponse.json({"error": "frame_too_large"}, 413)
    return RecordResponse(
        200, "image/jpeg", f, size, {"Content-Security-Policy": "default-src 'none'; sandbox"}
    )
