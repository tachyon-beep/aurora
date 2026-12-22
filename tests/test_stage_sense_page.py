"""The senses page: every feed's newest frame, its status, and the page itself.

The page shows one tile per feed directory rather than one global newest
frame, merged with the closed-vocabulary status.json the capture service
publishes. Both readers treat the mount as untrusted: names are
listing-matched, paths contained, the status file size-capped and its
fields validated before anything reaches the snapshot.
"""

import json
import os


from stage import sensecam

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


def test_newest_frames_missing_dir_is_empty(tmp_path):
    assert sensecam.newest_frames(str(tmp_path / "nope")) == {}


def test_newest_frames_picks_the_newest_per_feed(tmp_path):
    sense = _ring(tmp_path)
    _age(_frame(sense, "1", "001.jpg"), 900)
    _age(_frame(sense, "1", "002.jpg"), 60)
    _age(_frame(sense, "2", "140.jpg"), 4000)

    got = sensecam.newest_frames(str(sense))

    assert set(got) == {"1", "2"}
    assert got["1"]["name"] == "002.jpg"
    assert abs(got["1"]["captured_epoch"] - (NOW - 60)) < 1
    assert got["2"]["name"] == "140.jpg"


def test_newest_frames_ignores_temporaries_and_non_slot_entries(tmp_path):
    sense = _ring(tmp_path)
    _frame(sense, "1", ".grab.jpg")
    _frame(sense, "1", "notes.txt")
    (sense / "status.json").write_text("{}")
    (sense / "x").mkdir()
    _frame(sense, "x", "001.jpg")

    assert sensecam.newest_frames(str(sense)) == {}


def test_feed_status_missing_file_is_empty(tmp_path):
    assert sensecam.feed_status(str(_ring(tmp_path))) == {}


def test_feed_status_reads_state_and_lively(tmp_path):
    sense = _ring(tmp_path)
    (sense / "status.json").write_text(
        json.dumps(
            {
                "1": {"state": "active", "lively": 1755000000},
                "2": {"state": "inactive", "lively": None},
            }
        )
    )

    got = sensecam.feed_status(str(sense))

    assert got["1"] == {"state": "active", "lively": 1755000000}
    assert got["2"] == {"state": "inactive", "lively": None}


def test_feed_status_drops_malformed_entries(tmp_path):
    sense = _ring(tmp_path)
    (sense / "status.json").write_text(
        json.dumps(
            {
                "1": {"state": "on fire", "lively": "soon"},
                "x": {"state": "active", "lively": 1},
                "2": "active",
                "3": {"state": "active", "lively": True},
            }
        )
    )

    got = sensecam.feed_status(str(sense))

    assert got == {"1": {"state": None, "lively": None}, "3": {"state": "active", "lively": None}}


def test_feed_status_rejects_an_oversized_file(tmp_path):
    sense = _ring(tmp_path)
    (sense / "status.json").write_text("[" + " " * (sensecam.STATUS_MAX_BYTES + 10) + "]")

    assert sensecam.feed_status(str(sense)) == {}
