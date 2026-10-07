"""Tests for the sense frame view and its stream-port route.

The sense ring is agent-readable but written only by the sense service; the
stage mounts it read-only and serves frames on the public stream port, so
every served name must be listing-matched, contained, and size-capped.
"""

import json
import os

import sense as sense_service
from test_stage_server import call_stream_route

from stage import sensecam, server

FRAME = b"\xff\xd8\xff\xe0frame"

NOW = 1_755_300_000.0


def _ring(tmp_path):
    sense = tmp_path / "sense"
    sense.mkdir()
    return sense


def _frame(sense, slot, name, body=FRAME):
    slot_dir = sense / slot
    slot_dir.mkdir(exist_ok=True)
    path = slot_dir / name
    path.write_bytes(body)
    return path


def _age(path, seconds):
    os.utime(path, (NOW - seconds, NOW - seconds))


def test_newest_frames_rejects_a_symlinked_frame(tmp_path):
    sense = _ring(tmp_path)
    secret = tmp_path / "outside" / "secret.jpg"
    secret.parent.mkdir()
    secret.write_bytes(FRAME)
    _age(secret, 5)
    (sense / "0").mkdir()
    (sense / "0" / "001.jpg").symlink_to(secret)

    assert sensecam.newest_frames(str(sense)) == {}


def test_frame_bytes_path_serves_a_listed_jpg(tmp_path):
    sense = _ring(tmp_path)
    path = _frame(sense, "0", "001.jpg")

    assert sensecam.frame_bytes_path(str(sense), "0", "001.jpg") == str(path.resolve())


def test_frame_bytes_path_rejects_unlisted_and_traversal_names(tmp_path):
    sense = _ring(tmp_path)
    _frame(sense, "0", "001.jpg")
    _frame(sense, "0", ".grab.jpg")
    _frame(sense, "logs", "001.jpg")
    outside = tmp_path / "escape.jpg"
    outside.write_bytes(FRAME)

    for slot, name in (
        ("0", "../escape.jpg"),
        ("0", str(outside)),
        ("0", ""),
        ("0", "999.jpg"),
        ("0", "notes.txt"),
        ("0", ".grab.jpg"),
        ("..", "001.jpg"),
        ("", "001.jpg"),
        ("logs", "001.jpg"),
        ("1", "001.jpg"),
    ):
        assert sensecam.frame_bytes_path(str(sense), slot, name) is None, (slot, name)


def test_the_stage_renders_exactly_the_feed_dirs_sense_accepts(tmp_path):
    """The capture service and the stage share one feed-directory vocabulary.

    sense writes a feed directory only when validated_feed_dir accepts its
    name; the stage serves a frame only from a directory its own copy of that
    pattern lists. A name one side takes and the other refuses is a feed
    captured but never rendered, or offered but never written.
    """
    ring = _ring(tmp_path)
    for name in ("0", "10", "007", "otter-cam_1", "A", "a_b", "cam3", "logs", "٣"):
        _frame(ring, name, "001.jpg")
        try:
            sense_service.validated_feed_dir(name)
            captured = True
        except ValueError:
            captured = False
        rendered = sensecam.frame_bytes_path(str(ring), name, "001.jpg") is not None
        assert captured == rendered, name


def test_frame_bytes_path_rejects_a_symlink_out(tmp_path):
    sense = _ring(tmp_path)
    secret = tmp_path / "outside" / "secret.jpg"
    secret.parent.mkdir()
    secret.write_bytes(FRAME)
    (sense / "0").mkdir()
    (sense / "0" / "001.jpg").symlink_to(secret)

    assert sensecam.frame_bytes_path(str(sense), "0", "001.jpg") is None


def test_frame_bytes_path_rejects_an_oversized_frame(tmp_path):
    sense = _ring(tmp_path)
    _frame(sense, "0", "001.jpg", body=b"x" * (sensecam.FRAME_MAX_BYTES + 1))

    assert sensecam.frame_bytes_path(str(sense), "0", "001.jpg") is None


def test_frame_route_serves_a_real_frame(tmp_path, monkeypatch):
    sense = _ring(tmp_path)
    _frame(sense, "0", "001.jpg")
    _status(sense, {"0": {"kind": "camera"}})
    monkeypatch.setattr(server, "SENSE_DIR", str(sense))

    status, headers, body = call_stream_route("/frame/0/001.jpg")

    assert status == 200
    assert headers["Content-Type"] == "image/jpeg"
    assert headers["Content-Length"] == str(len(FRAME))
    assert body == FRAME
    for key, value in server.SECURITY_HEADERS.items():
        assert headers[key] == value


def test_frame_route_rejects_traversal_and_unknown_paths(tmp_path, monkeypatch):
    sense = _ring(tmp_path)
    _frame(sense, "0", "001.jpg")
    _status(sense, {"0": {"kind": "camera"}})
    monkeypatch.setattr(server, "SENSE_DIR", str(sense))

    for route in (
        "/frame/0/../001.jpg",
        "/frame/../0/001.jpg",
        "/frame/0/%2e%2e%2fescape.jpg",
        "/frame/0/001.jpg/extra",
        "/frame/0/",
        "/frame/0",
        "/frame/",
        "/frame/a/001.jpg",
        "/frame/0/999.jpg",
        "/frame/0/001.txt",
    ):
        status, _, body = call_stream_route(route)
        assert status == 404, route
        assert json.loads(body) == {"error": "not found"}


def test_frame_route_rejects_a_symlinked_frame(tmp_path, monkeypatch):
    sense = _ring(tmp_path)
    secret = tmp_path / "outside" / "secret.jpg"
    secret.parent.mkdir()
    secret.write_bytes(b"OUTSIDE_THE_MOUNT_c0ffee")
    (sense / "0").mkdir()
    (sense / "0" / "001.jpg").symlink_to(secret)
    _status(sense, {"0": {"kind": "camera"}})
    monkeypatch.setattr(server, "SENSE_DIR", str(sense))

    status, _, body = call_stream_route("/frame/0/001.jpg")

    assert status == 404
    assert b"OUTSIDE_THE_MOUNT" not in body


def _status(sense, body):
    (sense / "status.json").write_text(json.dumps(body), encoding="utf-8")


SEARCH_STATUS = {
    "3": {"state": "active", "lively": 5.0, "kind": "camera"},
    "16": {
        "state": "active",
        "lively": 6.0,
        "kind": "search",
        "search": "lighthouse",
        "word_source": "default",
        "video_id": "abcDEF_-123",
        "result": "snapped",
    },
}


def _search_ring(tmp_path, monkeypatch):
    sense = _ring(tmp_path)
    _frame(sense, "3", "000.jpg")
    _frame(sense, "16", "000.jpg", b"\xff\xd8\xff\xe0searchframe")
    _status(sense, SEARCH_STATUS)
    monkeypatch.setattr(server, "SENSE_DIR", str(sense))
    return sense


def test_stream_snapshot_omits_search_slots(tmp_path, monkeypatch):
    _search_ring(tmp_path, monkeypatch)

    status, _, body = call_stream_route("/api/sense")

    assert status == 200
    rows = json.loads(body)["feeds"]
    assert [row["feed"] for row in rows] == ["3"]
    assert rows[0]["kind"] == "camera"
    assert b"abcDEF_-123" not in body
    assert b"lighthouse" not in body


def test_stream_port_refuses_search_slot_frames(tmp_path, monkeypatch):
    _search_ring(tmp_path, monkeypatch)

    ok_status, _, ok_body = call_stream_route("/frame/3/000.jpg")
    status, _, body = call_stream_route("/frame/16/000.jpg")
    missing_status, _, missing_body = call_stream_route("/frame/17/000.jpg")

    assert ok_status == 200 and ok_body == FRAME
    assert status == missing_status == 404
    assert body == missing_body
    assert b"searchframe" not in body


def _console_get(path, token="sekrit"):
    import http.client
    import threading

    httpd = server.make_server(0, server.ConsoleHandler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        conn = http.client.HTTPConnection("127.0.0.1", httpd.server_address[1], timeout=5)
        conn.request("GET", path, headers={"X-Console-Token": token} if token else {})
        resp = conn.getresponse()
        status, body = resp.status, resp.read()
        conn.close()
    finally:
        httpd.shutdown()
    return status, body


def test_console_shows_search_slot_with_its_facts(tmp_path, monkeypatch):
    _search_ring(tmp_path, monkeypatch)
    monkeypatch.setenv("STAGE_CONSOLE_TOKEN", "sekrit")

    status, body = _console_get("/api/sense")
    assert status == 200
    rows = {row["feed"]: row for row in json.loads(body)["feeds"]}
    assert set(rows) == {"3", "16"}
    assert rows["16"]["kind"] == "search"
    assert rows["16"]["video_id"] == "abcDEF_-123"
    assert rows["16"]["search"] == "lighthouse"
    assert rows["16"]["word_source"] == "default"
    assert rows["16"]["result"] == "snapped"
    assert "search" not in rows["3"]

    assert _console_get("/api/sense", token=None)[0] == 401
    assert _console_get("/frame/16/000.jpg", token=None)[0] == 401
    status, body = _console_get("/frame/16/000.jpg")
    assert status == 200 and b"searchframe" in body
    assert _console_get("/sense")[0] == 200


def test_feed_status_keeps_only_published_shapes(tmp_path):
    sense = _ring(tmp_path)
    _status(
        sense,
        {
            "3": {"state": "active", "lively": 1, "kind": "bogus", "video_id": "abcDEF_-123"},
            "16": {
                "state": "active",
                "kind": "search",
                "search": 5,
                "word_source": "elsewhere",
                "video_id": "short",
                "result": "great",
            },
            "17": {"kind": "search", "video_id": "abc DEF_-12", "result": "no live result"},
        },
    )

    status = sensecam.feed_status(str(sense))

    assert status["3"] == {"state": "active", "lively": 1, "kind": None}
    assert status["16"] == {
        "state": "active",
        "lively": None,
        "kind": "search",
        "search": None,
        "word_source": None,
        "video_id": None,
        "result": None,
    }
    assert status["17"]["video_id"] is None
    assert status["17"]["result"] == "no live result"
    assert sensecam.search_feeds(status) == {"16", "17"}


def test_stream_port_shows_only_validated_cameras(tmp_path, monkeypatch):
    # fail-closed in every broken status state, as well as the correct one
    states = {
        "absent": None,
        "old format": json.dumps(
            {"3": {"state": "active", "lively": 1}, "16": {"state": "active"}}
        ),
        "malformed": "{not json",
        "oversized": "[" + " " * (sensecam.STATUS_MAX_BYTES + 10) + "]",
        "wrong case": json.dumps({"3": {"kind": "Camera"}, "16": {"kind": "Search"}}),
        "correct": json.dumps(
            {"3": {"kind": "camera"}, "16": {"kind": "search", "video_id": "abcDEF_-123"}}
        ),
    }
    for label, text in states.items():
        sense = tmp_path / label.replace(" ", "_") / "sense"
        sense.mkdir(parents=True)
        _frame(sense, "3", "000.jpg")
        _frame(sense, "16", "000.jpg", b"\xff\xd8\xff\xe0searchframe")
        if text is not None:
            (sense / "status.json").write_text(text)
        monkeypatch.setattr(server, "SENSE_DIR", str(sense))
        monkeypatch.setenv("STAGE_CONSOLE_TOKEN", "sekrit")

        _, _, listing = call_stream_route("/api/sense")
        feeds = [row["feed"] for row in json.loads(listing)["feeds"]]
        assert feeds == (["3"] if label == "correct" else []), label
        assert b"abcDEF_-123" not in listing, label
        _, _, missing = call_stream_route("/frame/17/000.jpg")
        status, _, body = call_stream_route("/frame/16/000.jpg")
        assert status == 404 and body == missing, label
        assert b"searchframe" not in body

        _, console = _console_get("/api/sense")
        assert {row["feed"] for row in json.loads(console)["feeds"]} >= {"3", "16"}, label
        assert _console_get("/frame/16/000.jpg")[0] == 200, label


def test_sensecam_vocabulary_round_trips_what_sense_writes(tmp_path):
    states = {
        "3": sense_service.FeedState(),
        "4": sense_service.FeedState(active=False, last_lively=1755000000.0),
    }
    for index, result in enumerate(sensecam.STATUS_RESULTS):
        states[str(10 + index)] = sense_service.FeedState(
            kind="search",
            search="x" * sense_service.QUERY_MAX_CHARS,
            word_source=sensecam.STATUS_WORD_SOURCES[index % 2],
            video_id="abcDEF_-123",
            result=result,
        )
    sense = _ring(tmp_path)
    sense_service.write_status(sense, states)

    got = sensecam.feed_status(str(sense))

    assert got.keys() == states.keys()
    for feed, state in states.items():
        want = sense_service.status_entry(state)
        assert got[feed] == want, feed
    assert sensecam.STATUS_KINDS == ("camera", "search")
    assert sensecam.SEARCH_CAP == sense_service.QUERY_MAX_CHARS
    assert sensecam.VIDEO_ID_PATTERN.pattern in sense_service.VIDEO_ID_PATTERN.pattern
    assert sense_service.status_entry(sense_service.FeedState(kind="search"))["result"] is None
