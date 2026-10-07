import functools
import json
import os
import signal
import subprocess
import sys
import time
import urllib.parse
from pathlib import Path

import pytest
from PIL import Image

import sense


def flat(value, n=sense.THUMB_SIZE * sense.THUMB_SIZE):
    return [value] * n


# slot selection


def test_slot_index_starts_at_zero():
    assert sense.slot_index(0, 10, 288) == 0


def test_slot_index_interval_boundaries():
    assert sense.slot_index(599, 10, 288) == 0
    assert sense.slot_index(600, 10, 288) == 1
    assert sense.slot_index(1199, 10, 288) == 1
    assert sense.slot_index(1200, 10, 288) == 2


def test_slot_index_wraps_after_a_full_ring():
    period = 10 * 60 * 288
    assert sense.slot_index(period, 10, 288) == 0
    assert sense.slot_index(period + 600, 10, 288) == 1


def test_slot_index_is_restart_deterministic():
    # The slot depends only on the clock, never on prior history.
    now = 1_755_000_000
    first = sense.slot_index(now, 10, 288)
    for _ in range(5):
        assert sense.slot_index(now, 10, 288) == first
    assert sense.slot_index(now + 10 * 60, 10, 288) == (first + 1) % 288


def test_slot_name_is_zero_padded():
    assert sense.slot_name(0) == "000.jpg"
    assert sense.slot_name(5) == "005.jpg"
    assert sense.slot_name(287) == "287.jpg"


# thumbnails


def test_thumbnail_and_diff_from_images(tmp_path):
    black = tmp_path / "black.jpg"
    white = tmp_path / "white.jpg"
    Image.new("RGB", (64, 48), (0, 0, 0)).save(black)
    Image.new("RGB", (64, 48), (255, 255, 255)).save(white)
    a = sense.thumbnail(black)
    b = sense.thumbnail(white)
    assert len(a) == sense.THUMB_SIZE * sense.THUMB_SIZE
    assert sense.mean_abs_diff(a, a) == 0.0
    assert sense.mean_abs_diff(a, b) > 200.0


# freeze detection


def test_first_grab_is_not_static():
    state = sense.FeedState()
    sense.record_success(state, flat(10))
    assert state.active and state.static_run == 0


def test_static_run_marks_inactive_after_limit():
    state = sense.FeedState()
    sense.record_success(state, flat(10))
    for _ in range(sense.STATIC_LIMIT - 1):
        sense.record_success(state, flat(10))
        assert state.active
    sense.record_success(state, flat(10))
    assert not state.active


def test_changing_frames_reset_the_static_run():
    state = sense.FeedState()
    sense.record_success(state, flat(10))
    for _ in range(sense.STATIC_LIMIT - 1):
        sense.record_success(state, flat(10))
    sense.record_success(state, flat(100))
    assert state.active and state.static_run == 0


def test_diff_at_threshold_counts_as_changing():
    # diff < threshold is static; a diff of exactly the threshold is not.
    state = sense.FeedState(last_thumb=flat(10), static_run=sense.STATIC_LIMIT - 1)
    sense.record_success(state, flat(12), threshold=2.0)
    assert state.active and state.static_run == 0


def test_diff_just_under_threshold_counts_as_static():
    state = sense.FeedState(last_thumb=flat(10), static_run=sense.STATIC_LIMIT - 1)
    sense.record_success(state, flat(11), threshold=2.0)
    assert not state.active


# failure counting


def test_failures_mark_inactive_after_limit():
    state = sense.FeedState()
    for _ in range(sense.FAILURE_LIMIT - 1):
        sense.record_failure(state)
        assert state.active
    sense.record_failure(state)
    assert not state.active


def test_a_success_resets_the_failure_run():
    state = sense.FeedState()
    for _ in range(sense.FAILURE_LIMIT - 1):
        sense.record_failure(state)
    sense.record_success(state, flat(10))
    assert state.active and state.failure_run == 0


# the global guard


def test_all_feeds_failing_counts_nothing():
    states = [sense.FeedState(), sense.FeedState()]
    for _ in range(sense.FAILURE_LIMIT * 3):
        assert sense.apply_outcomes([(states[0], None), (states[1], None)]) is False
    assert all(s.active and s.failure_run == 0 for s in states)


def test_a_partial_failure_is_counted():
    failing, working = sense.FeedState(), sense.FeedState()
    assert sense.apply_outcomes([(failing, None), (working, flat(10))]) is True
    assert failing.failure_run == 1
    assert working.failure_run == 0


def test_a_lone_attempted_failure_is_counted():
    # One attempted feed failing alone points at the feed, not the capture
    # side; the guard needs at least two attempted feeds to void a cycle.
    state = sense.FeedState()
    assert sense.apply_outcomes([(state, None)]) is True
    assert state.failure_run == 1


def test_a_lone_active_feed_can_still_go_inactive():
    state = sense.FeedState()
    for _ in range(sense.FAILURE_LIMIT):
        sense.apply_outcomes([(state, None)])
    assert not state.active


def test_guard_does_not_reset_an_existing_run():
    state = sense.FeedState(failure_run=3)
    sense.apply_outcomes([(state, None), (sense.FeedState(), None)])
    assert state.failure_run == 3
    sense.apply_outcomes([(state, None), (sense.FeedState(), flat(10))])
    assert state.failure_run == 4


# daily probe gating and reactivation


def test_active_feeds_are_always_attempted():
    assert sense.should_attempt(sense.FeedState(), now=0)


def test_inactive_feeds_are_probed_once_daily():
    state = sense.FeedState(active=False, last_probe=1000.0)
    assert not sense.should_attempt(state, now=1000.0 + sense.PROBE_INTERVAL_SECONDS - 1)
    assert sense.should_attempt(state, now=1000.0 + sense.PROBE_INTERVAL_SECONDS)


def test_a_differing_probe_frame_reactivates():
    state = sense.FeedState(active=False, last_thumb=flat(10), static_run=sense.STATIC_LIMIT)
    sense.record_success(state, flat(100))
    assert state.active and state.static_run == 0


def test_a_static_probe_frame_leaves_the_feed_inactive():
    state = sense.FeedState(active=False, last_thumb=flat(10), static_run=sense.STATIC_LIMIT)
    sense.record_success(state, flat(10))
    assert not state.active


def test_run_cycle_updates_last_probe_only_when_due(tmp_path, monkeypatch):
    monkeypatch.setattr(sense, "grab_feed", lambda *a, **k: flat(10))
    feeds = [{"dir": "0", "id": "x"}, {"dir": "1", "id": "y"}]
    states = {
        "0": sense.FeedState(active=False, last_probe=500.0),
        "1": sense.FeedState(active=False, last_probe=500.0),
    }
    due = 500.0 + sense.PROBE_INTERVAL_SECONDS
    sense.run_cycle(
        feeds[:1], states, tmp_path, now=due - 1, interval_minutes=10, slots=288, threshold=2.0
    )
    assert states["0"].last_probe == 500.0
    sense.run_cycle(feeds, states, tmp_path, now=due, interval_minutes=10, slots=288, threshold=2.0)
    assert states["0"].last_probe == due
    assert states["1"].last_probe == due


def test_a_voided_cycle_does_not_consume_the_probe(tmp_path, monkeypatch):
    # Every attempted feed failing is capture-side evidence; the daily probe
    # is not spent, so the feeds retry on the next cycle.
    monkeypatch.setattr(sense, "grab_feed", lambda *a, **k: None)
    feeds = [{"dir": "0", "id": "x"}, {"dir": "1", "id": "y"}]
    states = {
        "0": sense.FeedState(active=False, last_probe=500.0),
        "1": sense.FeedState(active=False, last_probe=500.0),
    }
    due = 500.0 + sense.PROBE_INTERVAL_SECONDS
    sense.run_cycle(feeds, states, tmp_path, now=due, interval_minutes=10, slots=288, threshold=2.0)
    assert states["0"].last_probe == 500.0
    assert states["1"].last_probe == 500.0
    assert sense.should_attempt(states["0"], now=due + 600)


def test_a_lone_failed_probe_is_counted_and_consumed(tmp_path, monkeypatch):
    monkeypatch.setattr(sense, "grab_feed", lambda *a, **k: None)
    feeds = [{"dir": "0", "id": "x"}]
    states = {"0": sense.FeedState(active=False, last_probe=500.0)}
    due = 500.0 + sense.PROBE_INTERVAL_SECONDS
    sense.run_cycle(feeds, states, tmp_path, now=due, interval_minutes=10, slots=288, threshold=2.0)
    assert states["0"].last_probe == due
    assert states["0"].failure_run == 1


# status.json


def test_status_is_written_atomically_with_exact_content(tmp_path):
    states = {"0": sense.FeedState(), "1": sense.FeedState(active=False, last_lively=1200.0)}
    sense.write_status(tmp_path, states)
    status = tmp_path / "status.json"
    assert status.read_text(encoding="utf-8") == (
        '{"0":{"state":"active","lively":null,"kind":"camera"},'
        '"1":{"state":"inactive","lively":1200,"kind":"camera"}}'
    )
    assert not (tmp_path / "status.json.tmp").exists()
    assert [p.name for p in tmp_path.iterdir()] == ["status.json"]


def test_status_replaces_a_previous_file(tmp_path):
    sense.write_status(tmp_path, {"0": sense.FeedState()})
    sense.write_status(tmp_path, {"0": sense.FeedState(active=False)})
    assert (tmp_path / "status.json").read_text(encoding="utf-8") == (
        '{"0":{"state":"inactive","lively":null,"kind":"camera"}}'
    )


# last_lively


def test_a_changed_frame_stamps_last_lively():
    state = sense.FeedState()
    sense.record_success(state, flat(10), threshold=2.0, now=100.0)
    assert state.last_lively is None  # a first frame is no evidence of change
    sense.record_success(state, flat(100), threshold=2.0, now=200.0)
    assert state.last_lively == 200.0


def test_a_static_frame_leaves_last_lively_alone():
    state = sense.FeedState()
    sense.record_success(state, flat(10), threshold=2.0, now=100.0)
    sense.record_success(state, flat(100), threshold=2.0, now=200.0)
    sense.record_success(state, flat(101), threshold=2.0, now=300.0)
    assert state.last_lively == 200.0


def test_run_cycle_threads_its_clock_into_last_lively(tmp_path, monkeypatch):
    grabs = iter([flat(10), flat(100)])
    monkeypatch.setattr(sense, "grab_feed", lambda *a, **k: next(grabs))
    feeds = [{"dir": "0", "id": "x"}]
    states = {}
    sense.run_cycle(feeds, states, tmp_path, now=0.0, interval_minutes=10, slots=288, threshold=2.0)
    sense.run_cycle(
        feeds, states, tmp_path, now=600.0, interval_minutes=10, slots=288, threshold=2.0
    )
    assert states["0"].last_lively == 600.0
    status = json.loads((tmp_path / "status.json").read_text(encoding="utf-8"))
    assert status == {"0": {"state": "active", "lively": 600, "kind": "camera"}}


def test_run_cycle_writes_status_without_network(tmp_path, monkeypatch):
    monkeypatch.setattr(sense, "grab_feed", lambda *a, **k: flat(10))
    feeds = [{"dir": "0", "id": "x"}]
    states = {}
    sense.run_cycle(feeds, states, tmp_path, now=0.0, interval_minutes=10, slots=288, threshold=2.0)
    assert json.loads((tmp_path / "status.json").read_text(encoding="utf-8")) == {
        "0": {"state": "active", "lively": None, "kind": "camera"}
    }


# feed directory validation


def test_feed_dir_accepts_bare_numerals_only():
    for name in ("0", "3", "10", "007"):
        assert sense.validated_feed_dir(name) == name


def test_feed_dir_rejects_captions_and_non_ascii_numerals():
    # Letters and punctuation would carry a caption into the agent's world,
    # and the stage lists only bare numerals as feeds. Non-ASCII digits pass
    # str.isdigit but are not the numerals either side means.
    for name in ("otter-cam_1", "A", "a_b", "cam3", "٣", "²"):
        with pytest.raises(ValueError):
            sense.validated_feed_dir(name)


def test_feed_dir_rejects_separators_traversal_and_empties():
    for name in ("../tmp/3", "/etc/foo", "a/b", "..", ".", "", "a\\b", "a b"):
        with pytest.raises(ValueError):
            sense.validated_feed_dir(name)


def test_grab_feed_rejects_a_dir_outside_the_volume(tmp_path):
    root = tmp_path / "sense"
    root.mkdir()
    with pytest.raises(ValueError):
        sense.grab_feed({"dir": "../escape", "id": "x"}, root, 0.0, 10, 288)
    assert not (tmp_path / "escape").exists()


# temporary file hygiene


def test_a_stale_grab_tmp_is_removed_on_the_next_attempt(tmp_path, monkeypatch):
    monkeypatch.setattr(sense, "resolve_manifest", lambda *a, **k: None)
    feed_dir = tmp_path / "0"
    feed_dir.mkdir()
    (feed_dir / ".grab.jpg").write_bytes(b"partial")
    assert sense.grab_feed({"dir": "0", "id": "x"}, tmp_path, 0.0, 10, 288) is None
    assert not (feed_dir / ".grab.jpg").exists()


# startup reconciliation


def test_reconcile_storage_prunes_slots_outside_the_configured_ring(tmp_path):
    feed_dir = tmp_path / "0"
    feed_dir.mkdir()
    for name in ("000.jpg", "001.jpg", "002.jpg", "999.jpg"):
        (feed_dir / name).write_bytes(name.encode())
    (feed_dir / "operator-note.txt").write_text("keep", encoding="utf-8")

    sense.reconcile_storage(tmp_path, [{"dir": "0", "id": "x"}], slots=2)

    assert sorted(path.name for path in feed_dir.iterdir()) == [
        "000.jpg",
        "001.jpg",
        "operator-note.txt",
    ]


def test_reconcile_storage_removes_unconfigured_feed_directories(tmp_path):
    configured = tmp_path / "0"
    configured.mkdir()
    removed = tmp_path / "old-feed"
    removed.mkdir()
    (removed / "001.jpg").write_bytes(b"stale")
    (tmp_path / "status.json").write_text("{}", encoding="utf-8")

    sense.reconcile_storage(tmp_path, [{"dir": "0", "id": "x"}], slots=2)

    assert configured.is_dir()
    assert not removed.exists()
    assert (tmp_path / "status.json").is_file()


def test_main_reconciles_storage_before_the_first_capture_cycle(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setenv("SENSE_DIR", str(tmp_path))
    monkeypatch.setenv("SENSE_FEEDS", '[{"dir":"0","id":"x"}]')
    monkeypatch.setenv("SENSE_RING_SLOTS", "7")
    monkeypatch.setattr(sense, "SENSE_DIR", str(tmp_path))
    monkeypatch.setattr(
        sense,
        "reconcile_storage",
        lambda root, feeds, slots: calls.append((root, feeds, slots)),
    )
    monkeypatch.setattr(sense, "run_cycle", lambda *args, **kwargs: calls.append("cycle"))
    monkeypatch.setattr(sense.time, "time", lambda: 0.0)
    monkeypatch.setattr(sense.time, "sleep", lambda _seconds: (_ for _ in ()).throw(StopIteration))

    with pytest.raises(StopIteration):
        sense.main()

    assert calls[0] == (tmp_path, [{"dir": "0", "id": "x"}], 7)
    assert calls[1] == "cycle"


def test_main_carries_on_when_storage_cannot_be_reconciled(tmp_path, monkeypatch, capsys):
    """A volume the service cannot read reports and continues into the cycle loop.

    Reconciliation is startup tidying, not a precondition. Raising out of main here
    would exit before the loop whose own guard exists to keep a misconfigured volume
    from becoming a silent crash-restart loop under `restart: unless-stopped`.
    """
    calls = []
    monkeypatch.setattr(sense, "SENSE_DIR", str(tmp_path / "absent"))
    monkeypatch.setenv("SENSE_FEEDS", '[{"dir":"0","id":"x"}]')
    monkeypatch.setattr(sense, "run_cycle", lambda *args, **kwargs: calls.append("cycle"))
    monkeypatch.setattr(sense.time, "time", lambda: 0.0)
    monkeypatch.setattr(sense.time, "sleep", lambda _seconds: (_ for _ in ()).throw(StopIteration))

    with pytest.raises(StopIteration):
        sense.main()

    assert calls == ["cycle"]
    err = capsys.readouterr().err
    assert "reconcile failed" in err
    assert "kind publication failed" in err


# cycle scheduling


def test_next_wake_is_just_past_the_next_boundary():
    assert sense.next_wake(0.0, 600) == 601.0
    assert sense.next_wake(599.0, 600) == 601.0
    assert sense.next_wake(600.0, 600) == 1201.0


def test_an_overrunning_cycle_is_followed_immediately():
    # A cycle starting at 590 that finishes at 700 gets only the minimum
    # sleep, so the next cycle lands in the slot the overrun would
    # otherwise skip.
    wake = sense.next_wake(590.0, 600)
    assert wake == 601.0
    assert max(wake - 700.0, 1) == 1


# feed configuration


def test_load_feeds_defaults_dir_to_the_list_position():
    feeds = sense.load_feeds('[{"id":"a"},{"id":"b","vf":"crop=1:1:0:0"},{"dir":"9","id":"c"}]')

    assert feeds == [
        {"id": "a", "dir": "0"},
        {"id": "b", "vf": "crop=1:1:0:0", "dir": "1"},
        {"dir": "9", "id": "c"},
    ]


def test_load_feeds_accepts_an_empty_list():
    assert sense.load_feeds("[]") == []
    assert sense.load_feeds("") == []


@pytest.mark.parametrize(
    "raw",
    [
        '{"id":"a"}',
        '["a"]',
        '[{"dir":"0"}]',
        '[{"id":""}]',
        '[{"id":"a","dir":"../x"}]',
        '[{"id":"a"},{"id":"b","dir":"0"}]',
    ],
)
def test_load_feeds_rejects_malformed_entries(raw):
    with pytest.raises(ValueError):
        sense.load_feeds(raw)


# frame age


def _aged_slot(feed_dir, name, age_seconds, now):
    path = feed_dir / name
    path.write_bytes(b"x")
    import os

    os.utime(path, (now - age_seconds, now - age_seconds))
    return path


def test_prune_stale_removes_slots_older_than_the_max_age(tmp_path):
    now = 1_000_000.0
    feed_dir = tmp_path / "0"
    feed_dir.mkdir()
    old = _aged_slot(feed_dir, "000.jpg", 7200, now)
    fresh = _aged_slot(feed_dir, "001.jpg", 60, now)

    sense.prune_stale(tmp_path, [{"dir": "0", "id": "x"}], now, max_age_seconds=3600)

    assert not old.exists()
    assert fresh.exists()


def test_prune_stale_is_a_no_op_when_no_max_age_is_set(tmp_path):
    now = 1_000_000.0
    feed_dir = tmp_path / "0"
    feed_dir.mkdir()
    old = _aged_slot(feed_dir, "000.jpg", 10**7, now)

    sense.prune_stale(tmp_path, [{"dir": "0", "id": "x"}], now, max_age_seconds=0)

    assert old.exists()


def test_prune_stale_touches_only_slot_files_of_configured_feeds(tmp_path):
    now = 1_000_000.0
    feed_dir = tmp_path / "0"
    feed_dir.mkdir()
    other_dir = tmp_path / "1"
    other_dir.mkdir()
    tmp = _aged_slot(feed_dir, ".grab.jpg", 7200, now)
    other = _aged_slot(other_dir, "000.jpg", 7200, now)
    status = _aged_slot(tmp_path, "status.json", 7200, now)

    sense.prune_stale(tmp_path, [{"dir": "0", "id": "x"}], now, max_age_seconds=3600)

    assert tmp.exists()
    assert other.exists()
    assert status.exists()


def test_prune_stale_tolerates_a_feed_directory_that_does_not_exist_yet(tmp_path):
    sense.prune_stale(tmp_path, [{"dir": "0", "id": "x"}], 0.0, max_age_seconds=3600)


def test_run_cycle_prunes_stale_frames_after_grabbing(tmp_path, monkeypatch):
    now = 1_000_000.0
    feed_dir = tmp_path / "0"
    feed_dir.mkdir()
    old = _aged_slot(feed_dir, "000.jpg", 7200, now)
    monkeypatch.setattr(sense, "grab_feed", lambda *args, **kwargs: None)

    sense.run_cycle(
        [{"dir": "0", "id": "x"}], {}, tmp_path, now, 10, 288, 2.0, max_age_seconds=3600
    )

    assert not old.exists()


def test_main_reads_feeds_and_max_age_from_the_environment(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(sense, "SENSE_DIR", str(tmp_path))
    monkeypatch.setenv("SENSE_FEEDS", '[{"id":"x"}]')
    monkeypatch.setenv("SENSE_MAX_AGE_HOURS", "1.5")
    monkeypatch.setattr(sense, "reconcile_storage", lambda *args: None)
    monkeypatch.setattr(sense, "run_cycle", lambda *args, **kwargs: calls.append((args, kwargs)))
    monkeypatch.setattr(sense.time, "time", lambda: 0.0)
    monkeypatch.setattr(sense.time, "sleep", lambda _seconds: (_ for _ in ()).throw(StopIteration))

    with pytest.raises(StopIteration):
        sense.main()

    ((args, kwargs),) = calls
    assert args[0] == [{"id": "x", "dir": "0"}]
    assert kwargs == {"max_age_seconds": 5400.0}


# grab spacing within a cycle


def test_feed_offsets_spread_evenly_across_the_period():
    assert [sense.feed_offset(k, 4, 600) for k in range(4)] == [0.0, 150.0, 300.0, 450.0]
    assert sense.feed_offset(0, 1, 600) == 0.0


def test_run_cycle_grabs_each_feed_at_its_offset(tmp_path, monkeypatch):
    pauses, grabs = [], []
    monkeypatch.setattr(sense, "pause_until", lambda moment: pauses.append(moment))
    monkeypatch.setattr(
        sense,
        "grab_feed",
        lambda feed, root, now, *a, **k: grabs.append((feed["dir"], now)) or flat(10),
    )
    feeds = [{"dir": "a", "id": "x"}, {"dir": "b", "id": "y"}, {"dir": "c", "id": "z"}]

    sense.run_cycle(feeds, {}, tmp_path, now=1200.0, interval_minutes=10, slots=144, threshold=2.0)

    assert pauses == [1200.0, 1400.0, 1600.0]
    assert grabs == [("a", 1200.0), ("b", 1400.0), ("c", 1600.0)]


def test_run_cycle_does_not_pause_for_feeds_it_skips(tmp_path, monkeypatch):
    pauses = []
    monkeypatch.setattr(sense, "pause_until", lambda moment: pauses.append(moment))
    monkeypatch.setattr(sense, "grab_feed", lambda *a, **k: flat(10))
    feeds = [{"dir": "a", "id": "x"}, {"dir": "b", "id": "y"}]
    states = {"a": sense.FeedState(active=False, last_probe=1000.0), "b": sense.FeedState()}

    sense.run_cycle(
        feeds, states, tmp_path, now=1200.0, interval_minutes=10, slots=144, threshold=2.0
    )

    assert pauses == [1500.0]


def test_a_mid_interval_start_grabs_passed_offsets_at_once(tmp_path, monkeypatch):
    pauses, grabs = [], []
    monkeypatch.setattr(sense, "pause_until", lambda moment: pauses.append(moment))
    monkeypatch.setattr(
        sense,
        "grab_feed",
        lambda feed, root, now, *a, **k: grabs.append((feed["dir"], now)) or flat(10),
    )
    feeds = [{"dir": "a", "id": "x"}, {"dir": "b", "id": "y"}, {"dir": "c", "id": "z"}]

    sense.run_cycle(feeds, {}, tmp_path, now=1450.0, interval_minutes=10, slots=144, threshold=2.0)

    assert pauses == [1450.0, 1450.0, 1600.0]
    assert [g[1] for g in grabs] == [1450.0, 1450.0, 1600.0]
    assert {sense.slot_index(g[1], 10, 144) for g in grabs} == {sense.slot_index(1450.0, 10, 144)}


def test_offset_grabs_land_in_the_cycle_slot():
    # The last of many feeds still grabs before the period ends, so every
    # feed's frame lands in the slot the cycle began in.
    now = 1200.0
    last = now + sense.feed_offset(11, 12, 600)
    assert sense.slot_index(last, 10, 144) == sense.slot_index(now, 10, 144)


def test_pause_until_sleeps_only_into_the_future(monkeypatch):
    slept = []
    monkeypatch.setattr(sense.time, "time", lambda: 100.0)
    monkeypatch.setattr(sense.time, "sleep", lambda s: slept.append(s))
    sense.pause_until(130.0)
    sense.pause_until(90.0)
    assert slept == [30.0]


def test_reconcile_storage_survives_a_non_ascii_digit_slot_name(tmp_path):
    # "²".isdigit() is true but int("²") raises; the slot check must not
    # crash the service on a filename it did not write.
    feed_dir = tmp_path / "0"
    feed_dir.mkdir()
    (feed_dir / "².jpg").write_bytes(b"x")

    sense.reconcile_storage(tmp_path, [{"dir": "0", "id": "x"}], slots=2)

    assert (feed_dir / "².jpg").exists()


def test_prune_stale_leaves_a_non_ascii_digit_name_alone(tmp_path):
    feed_dir = tmp_path / "0"
    feed_dir.mkdir()
    stray = feed_dir / "².jpg"
    stray.write_bytes(b"x")
    os.utime(stray, (0, 0))

    sense.prune_stale(tmp_path, [{"dir": "0", "id": "x"}], now=1000.0, max_age_seconds=1.0)

    assert stray.exists()


def test_grab_frame_passes_a_protocol_whitelist(tmp_path, monkeypatch):
    seen = {}

    def fake_run(cmd, capture_output, timeout):
        seen["cmd"] = cmd
        with open(cmd[-1], "wb") as handle:
            handle.write(b"jpg")
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(sense.subprocess, "run", fake_run)

    assert sense.grab_frame("https://example.com/m.m3u8", tmp_path / "frame.jpg") is True
    cmd = seen["cmd"]
    position = cmd.index("-protocol_whitelist")
    assert cmd[position + 1] == "https,tls,tcp,crypto"
    assert position < cmd.index("-i")


def test_the_format_selector_does_not_require_a_combined_stream() -> None:
    # The upstream publishes these live streams as separate video-only and
    # audio-only renditions. A selector that requires both - a bare "best" -
    # matches nothing, resolve_manifest returns None for every feed, and the
    # service goes silently blind while still reporting its feeds active.
    selector = sense.FORMAT_SELECTOR

    assert selector.split("/")[0].startswith("bv"), "video-only must be preferred first"
    assert not selector.startswith("best["), "a combined-only selector blinds every feed"
    assert "best" in selector, "a muxed fallback keeps feeds that still offer one working"


def test_resolve_manifest_asks_for_that_selector(monkeypatch) -> None:
    seen = {}

    class Result:
        returncode = 0
        stdout = "https://manifest.example/hls_playlist\n"

    def fake_run(cmd, **kwargs):
        seen["cmd"] = cmd
        return Result()

    monkeypatch.setattr(sense.subprocess, "run", fake_run)

    assert sense.resolve_manifest("abcdefghijk") == "https://manifest.example/hls_playlist"
    assert seen["cmd"][:3] == ["yt-dlp", "-g", "-f"]
    assert seen["cmd"][3] == sense.FORMAT_SELECTOR


def test_read_search_word_reads_the_variable(tmp_path):
    p = tmp_path / "console.json"
    p.write_text('{"variables": {"search": "  lighthouse  "}}')
    assert sense.read_search_word(str(p)) == "lighthouse"


@pytest.mark.parametrize(
    "body",
    [
        '{"variables": {"search": ""}}',
        '{"variables": {"search": 7}}',
        '{"variables": {"search": "a\\u0007b"}}',
        '{"variables": {"search": "' + "x" * 201 + '"}}',
        '{"variables": {"search": NaN}}',
        '{"variables": []}',
        "[]",
        "not json",
        '{"variables": {}}',
    ],
)
def test_read_search_word_rejects_hostile_files(tmp_path, body):
    p = tmp_path / "console.json"
    p.write_text(body)
    assert sense.read_search_word(str(p)) is None


def test_read_search_word_refuses_links_large_files_and_absence(tmp_path):
    target = tmp_path / "real.json"
    target.write_text('{"variables": {"search": "x"}}')
    link = tmp_path / "console.json"
    link.symlink_to(target)
    assert sense.read_search_word(str(link)) is None
    big = tmp_path / "big.json"
    big.write_text('{"variables": {"search": "x"}, "pad": "' + "y" * 5000 + '"}')
    assert sense.read_search_word(str(big)) is None
    assert sense.read_search_word(str(tmp_path / "absent.json")) is None


def test_choose_word_prefers_the_console():
    assert sense.choose_word("harbour") == ("harbour", "console")
    assert sense.choose_word(None) == ("pineapple", "default")


# the search slot


class FakeRun:
    """A stand-in for run_binary that records the argument list and returns canned output."""

    def __init__(self):
        self.argv = None
        self.timeout = None
        self.stdout = ""
        self.returncode = 0

    def __call__(self, argv, timeout):
        self.argv = argv
        self.timeout = timeout
        return self.returncode, self.stdout


@pytest.fixture
def fake_run(monkeypatch):
    fake = FakeRun()
    monkeypatch.setattr(sense, "run_binary", fake)
    return fake


PUBLIC_ADDRESS = "142.250.80.46"


def _resolve_publicly(monkeypatch):
    """classify_manifest with its resolver stubbed, so no lookup leaves the test."""
    monkeypatch.setattr(
        sense,
        "classify_manifest",
        functools.partial(sense.classify_manifest, resolver=lambda host: [PUBLIC_ADDRESS]),
    )


def _fake_grab(filters, shade=90):
    def grab(manifest, out_path, vf=None):
        filters.append((manifest, vf))
        Image.new("RGB", (64, 48), (shade, shade, shade)).save(out_path, format="JPEG")
        return True

    return grab


def _sense_root(tmp_path):
    root = tmp_path / "sense"
    root.mkdir()
    return root


def test_load_feeds_accepts_one_search_entry():
    feeds = sense.load_feeds('[{"dir":"3","id":"abbR-Ttd-cA"},{"dir":"16","search":true}]')
    assert feeds[1]["search"] is True
    for bad in (
        '[{"dir":"16","search":true,"id":"abbR-Ttd-cA"}]',
        '[{"dir":"16","search":false}]',
        '[{"dir":"15","search":true},{"dir":"16","search":true}]',
    ):
        with pytest.raises(ValueError):
            sense.load_feeds(bad)


@pytest.mark.parametrize(
    "raw",
    [
        '[{"dir":"16","search":1}]',
        '[{"dir":"16","search":"true"}]',
        '[{"dir":"16","search":true,"id":""}]',
        '[{"id":"abbR-Ttd-cA","search":false}]',
        '[{"dir":"../x","search":true}]',
        '[{"dir":"3","id":"abbR-Ttd-cA"},{"dir":"3","search":true}]',
    ],
)
def test_load_feeds_rejects_malformed_search_entries(raw):
    with pytest.raises(ValueError):
        sense.load_feeds(raw)


def test_a_search_entry_defaults_its_dir_to_the_position():
    assert sense.load_feeds('[{"id":"abbR-Ttd-cA"},{"search":true}]')[1] == {
        "search": True,
        "dir": "1",
    }


@pytest.mark.parametrize(
    "word", ["a&sp=x", "../../", "https://evil.example/", "%" * 200, "café night"]
)
def test_live_search_url_encodes_the_word_and_fixes_the_rest(word):
    url = sense.live_search_url(word)
    parsed = urllib.parse.urlparse(url)
    assert (parsed.scheme, parsed.netloc, parsed.path) == ("https", "www.youtube.com", "/results")
    q = urllib.parse.parse_qs(parsed.query)
    assert q["search_query"] == [word + " stream"] and q["sp"] == ["EgJAAQ%3D%3D"]
    assert set(q) == {"search_query", "sp"}


def test_live_search_url_is_exactly_the_composed_form():
    assert sense.live_search_url("lighthouse") == (
        "https://www.youtube.com/results?search_query=lighthouse+stream&sp=EgJAAQ%253D%253D"
    )


def test_search_live_id_outcomes(fake_run):
    fake_run.stdout = json.dumps(
        {
            "entries": [
                {"id": "bad", "live_status": "is_live"},
                {"id": "AAAAAAAAAA1", "live_status": "was_live"},
                {"id": "BBBBBBBBBB2", "live_status": "is_live"},
            ]
        }
    )
    assert sense.search_live_id("harbour") == ("BBBBBBBBBB2", "")
    assert "--flat-playlist" in fake_run.argv and "--playlist-end" in fake_run.argv
    fake_run.stdout = json.dumps({"entries": [{"id": "AAAAAAAAAA1", "live_status": None}]})
    assert sense.search_live_id("harbour") == (None, "no live result")
    fake_run.stdout = "not json"
    assert sense.search_live_id("harbour") == (None, "failed")
    fake_run.returncode = 1
    assert sense.search_live_id("harbour") == (None, "failed")


def test_search_live_id_runs_the_composed_search(fake_run):
    fake_run.stdout = json.dumps({"entries": []})
    assert sense.search_live_id("harbour") == (None, "no live result")
    assert fake_run.argv == [
        "yt-dlp",
        "--dump-single-json",
        "--flat-playlist",
        "--playlist-end",
        "20",
        "--no-warnings",
        sense.live_search_url("harbour"),
    ]
    assert fake_run.timeout == sense.RESOLVE_TIMEOUT_SECONDS


@pytest.mark.parametrize(
    ("stdout", "outcome"),
    [
        ("[]", "failed"),
        ('{"entries": null}', "failed"),
        ('{"title": "x"}', "failed"),
        ("", "failed"),
        ('{"entries": ["BBBBBBBBBB2", 7, null]}', "no live result"),
        ('{"entries": [{"id": 12345678901, "live_status": "is_live"}]}', "no live result"),
        ('{"entries": [{"id": "BBBBBBBBBB2:", "live_status": "is_live"}]}', "no live result"),
    ],
)
def test_search_live_id_handles_odd_shapes(fake_run, stdout, outcome):
    fake_run.stdout = stdout
    assert sense.search_live_id("harbour") == (None, outcome)


def test_search_live_id_fails_when_the_search_exits_nonzero(fake_run):
    fake_run.stdout = json.dumps({"entries": [{"id": "BBBBBBBBBB2", "live_status": "is_live"}]})
    fake_run.returncode = 1
    assert sense.search_live_id("harbour") == (None, "failed")


def test_search_live_id_fails_when_the_search_cannot_run(monkeypatch):
    # run_binary reports a child it could not start, timed out or killed as -1.
    monkeypatch.setattr(sense, "run_binary", lambda args, timeout: (-1, ""))
    assert sense.search_live_id("harbour") == (None, "failed")


def _child_in_place_of_the_search(monkeypatch, script):
    """Start a local Python child wherever the search would start yt-dlp.

    The real run_binary runs against it; nothing leaves the machine. Returns
    the list the spawned process is appended to.
    """
    real_popen = subprocess.Popen
    spawned = []

    def popen(args, **kwargs):
        assert args[0] == "yt-dlp"
        process = real_popen([sys.executable, "-c", script], **kwargs)
        spawned.append(process)
        return process

    monkeypatch.setattr(sense.subprocess, "Popen", popen)
    return spawned


def test_search_output_over_the_cap_fails_and_kills_the_child(monkeypatch):
    # 64 MiB, far past sense's cap; a child left to finish would exit 0.
    spawned = _child_in_place_of_the_search(
        monkeypatch, "import os\nfor _ in range(1024):\n    os.write(1, b'x' * 65536)"
    )
    assert sense.MAX_STDOUT_BYTES == 4 * 1024 * 1024
    assert sense.search_live_id("harbour") == (None, "failed")
    (process,) = spawned
    assert process.returncode == -signal.SIGKILL


def test_a_search_past_its_deadline_fails_and_is_killed(monkeypatch):
    monkeypatch.setattr(sense, "RESOLVE_TIMEOUT_SECONDS", 1)
    spawned = _child_in_place_of_the_search(monkeypatch, "import time\ntime.sleep(30)")
    started = time.monotonic()
    assert sense.search_live_id("harbour") == (None, "failed")
    assert time.monotonic() - started < 10
    (process,) = spawned
    assert process.returncode == -signal.SIGKILL


def test_undecodable_search_output_is_replaced_not_raised(monkeypatch):
    payload = b'{"entries": [{"id": "BBBBBBBBBB2", "live_status": "is_live", "title": "\xff\xfe"}]}'
    spawned = _child_in_place_of_the_search(monkeypatch, f"import os\nos.write(1, {payload!r})")
    assert sense.search_live_id("harbour") == ("BBBBBBBBBB2", "")
    (process,) = spawned
    assert process.returncode == 0


def test_stamp_filter_order_and_text():
    f = sense.stamp_filter("BBBBBBBBBB2", "crop=1280:690:0:0")
    assert f.startswith("scale=1280:-2,crop=1280:690:0:0,drawtext=")
    assert "text=BBBBBBBBBB2:" in f and sense.STAMP_FONT in f
    assert sense.stamp_filter("BBBBBBBBBB2", None).startswith("scale=1280:-2,drawtext=")
    with pytest.raises(ValueError):
        sense.stamp_filter("x:y", None)


def test_stamp_filter_is_exactly_the_stamp():
    assert sense.stamp_filter("BBBBBBBBBB2", None) == (
        "scale=1280:-2,drawtext=fontfile=/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf"
        ":text=BBBBBBBBBB2:fontsize=28:fontcolor=white:box=1:boxcolor=black@0.6:boxborderw=8"
        ":x=w-tw-24:y=h-th-24"
    )


@pytest.mark.parametrize(
    ("manifest", "address"),
    [
        ("https://evil.example/x.m3u8", PUBLIC_ADDRESS),
        ("http://rr1.googlevideo.com/x.m3u8", PUBLIC_ADDRESS),
        ("https://rr1.googlevideo.com.evil.example/x.m3u8", PUBLIC_ADDRESS),
        ("https://rr1.googlevideo.com/x.m3u8", "10.1.2.3"),
        ("https://rr1.googlevideo.com/x.m3u8", "127.0.0.1"),
    ],
)
def test_search_slot_refuses_an_unvalidated_manifest(monkeypatch, tmp_path, manifest, address):
    monkeypatch.setattr(sense, "SENSE_CONSOLE_FILE", str(tmp_path / "absent.json"))
    monkeypatch.setattr(sense, "search_live_id", lambda word: ("BBBBBBBBBB2", ""))
    monkeypatch.setattr(sense, "resolve_manifest", lambda video_id: manifest)
    monkeypatch.setattr(
        sense,
        "classify_manifest",
        functools.partial(sense.classify_manifest, resolver=lambda host: [address]),
    )
    monkeypatch.setattr(sense, "grab_frame", lambda *a, **k: pytest.fail("ffmpeg was reached"))
    monkeypatch.setattr(sense, "pause_until", lambda moment: None)
    root = _sense_root(tmp_path)
    states = {}

    sense.run_cycle([{"dir": "16", "search": True}], states, root, 1200.0, 10, 144, 2.0)

    state = states["16"]
    assert state.result == "refused"
    assert state.video_id == "BBBBBBBBBB2"
    assert not list((root / "16").glob("*.jpg"))
    status = json.loads((root / "status.json").read_text(encoding="utf-8"))
    assert status["16"]["result"] == "refused"
    assert status["16"]["video_id"] == "BBBBBBBBBB2"


def test_search_slot_snaps_and_publishes(monkeypatch, tmp_path):
    console = tmp_path / "console.json"
    console.write_text('{"variables": {"search": "harbour"}}', encoding="utf-8")
    monkeypatch.setattr(sense, "SENSE_CONSOLE_FILE", str(console))
    searched, filters = [], []
    monkeypatch.setattr(
        sense, "search_live_id", lambda word: searched.append(word) or ("BBBBBBBBBB2", "")
    )
    monkeypatch.setattr(
        sense,
        "resolve_manifest",
        lambda video_id: (
            "https://rr1.googlevideo.com/x.m3u8" if video_id == "BBBBBBBBBB2" else None
        ),
    )
    _resolve_publicly(monkeypatch)
    monkeypatch.setattr(sense, "grab_frame", _fake_grab(filters, shade=90))
    monkeypatch.setattr(sense, "grab_feed", lambda *a, **k: flat(10))
    monkeypatch.setattr(sense, "pause_until", lambda moment: None)
    feeds = sense.load_feeds(
        '[{"dir":"3","id":"abbR-Ttd-cA"},{"dir":"16","search":true,"vf":"crop=1280:690:0:0"}]'
    )
    root = _sense_root(tmp_path)
    states = {}

    sense.run_cycle(feeds, states, root, 1200.0, 10, 144, 2.0)

    status = json.loads((root / "status.json").read_text(encoding="utf-8"))
    assert status["16"] == {
        "state": "active",
        "lively": None,
        "kind": "search",
        "search": "harbour",
        "word_source": "console",
        "video_id": "BBBBBBBBBB2",
        "result": "snapped",
    }
    assert status["3"] == {"state": "active", "lively": None, "kind": "camera"}
    assert searched == ["harbour"]
    assert filters == [
        (
            "https://rr1.googlevideo.com/x.m3u8",
            sense.stamp_filter("BBBBBBBBBB2", "crop=1280:690:0:0"),
        )
    ]
    slot = sense.slot_name(sense.slot_index(1200.0, 10, 144))
    assert sorted(p.name for p in (root / "16").iterdir()) == [slot]

    # A changed picture on the next cycle stamps lively exactly as for a camera.
    monkeypatch.setattr(sense, "grab_frame", _fake_grab(filters, shade=200))
    sense.run_cycle(feeds, states, root, 1800.0, 10, 144, 2.0)
    status = json.loads((root / "status.json").read_text(encoding="utf-8"))
    assert status["16"]["lively"] == 1800


def test_search_slot_uses_the_default_word_without_a_console(monkeypatch, tmp_path):
    monkeypatch.setattr(sense, "SENSE_CONSOLE_FILE", str(tmp_path / "absent.json"))
    searched = []
    monkeypatch.setattr(
        sense, "search_live_id", lambda word: searched.append(word) or (None, "no live result")
    )
    monkeypatch.setattr(sense, "resolve_manifest", lambda *a: pytest.fail("resolved"))
    monkeypatch.setattr(sense, "pause_until", lambda moment: None)
    root = _sense_root(tmp_path)

    sense.run_cycle([{"dir": "16", "search": True}], {}, root, 1200.0, 10, 144, 2.0)

    assert searched == ["pineapple"]
    status = json.loads((root / "status.json").read_text(encoding="utf-8"))
    assert status["16"] == {
        "state": "active",
        "lively": None,
        "kind": "search",
        "search": "pineapple",
        "word_source": "default",
        "video_id": None,
        "result": "no live result",
    }


def test_search_slot_records_a_failed_resolve_and_grab(monkeypatch, tmp_path):
    monkeypatch.setattr(sense, "SENSE_CONSOLE_FILE", str(tmp_path / "absent.json"))
    monkeypatch.setattr(sense, "search_live_id", lambda word: ("BBBBBBBBBB2", ""))
    monkeypatch.setattr(sense, "pause_until", lambda moment: None)
    _resolve_publicly(monkeypatch)
    root = _sense_root(tmp_path)
    states = {}

    monkeypatch.setattr(sense, "resolve_manifest", lambda video_id: None)
    sense.run_cycle([{"dir": "16", "search": True}], states, root, 1200.0, 10, 144, 2.0)
    assert (states["16"].result, states["16"].video_id) == ("failed", "BBBBBBBBBB2")

    monkeypatch.setattr(sense, "resolve_manifest", lambda video_id: "https://rr1.googlevideo.com/x")
    monkeypatch.setattr(sense, "grab_frame", lambda *a, **k: False)
    sense.run_cycle([{"dir": "16", "search": True}], states, root, 1800.0, 10, 144, 2.0)
    assert (states["16"].result, states["16"].video_id) == ("failed", "BBBBBBBBBB2")
    assert not list((root / "16").iterdir())


def test_search_slot_is_never_deactivated(monkeypatch, tmp_path):
    monkeypatch.setattr(sense, "SENSE_CONSOLE_FILE", str(tmp_path / "absent.json"))
    monkeypatch.setattr(sense, "pause_until", lambda moment: None)
    feeds = [{"dir": "16", "search": True}]
    root = _sense_root(tmp_path)
    states = {}
    searches = []

    monkeypatch.setattr(
        sense, "search_live_id", lambda word: searches.append(word) or (None, "no live result")
    )
    for cycle in range(20):
        now = 600.0 * cycle
        assert cycle == 0 or sense.should_attempt(states["16"], now)
        sense.run_cycle(feeds, states, root, now, 10, 144, 2.0)
        assert states["16"].active and states["16"].result == "no live result"
    assert len(searches) == 20

    monkeypatch.setattr(sense, "search_live_id", lambda word: ("BBBBBBBBBB2", ""))
    monkeypatch.setattr(sense, "resolve_manifest", lambda video_id: "https://rr1.googlevideo.com/x")
    _resolve_publicly(monkeypatch)
    filters = []
    monkeypatch.setattr(sense, "grab_frame", _fake_grab(filters, shade=90))
    for cycle in range(20, 40):
        now = 600.0 * cycle
        assert sense.should_attempt(states["16"], now)
        sense.run_cycle(feeds, states, root, now, 10, 144, 2.0)
        assert states["16"].active and states["16"].result == "snapped"
    assert len(filters) == 20
    assert (states["16"].static_run, states["16"].failure_run) == (0, 0)
    status = json.loads((root / "status.json").read_text(encoding="utf-8"))
    assert status["16"]["state"] == "active"
    assert status["16"]["lively"] is None


def test_search_slot_stays_out_of_the_capture_guard(monkeypatch, tmp_path):
    monkeypatch.setattr(sense, "SENSE_CONSOLE_FILE", str(tmp_path / "absent.json"))
    monkeypatch.setattr(sense, "pause_until", lambda moment: None)
    monkeypatch.setattr(sense, "grab_feed", lambda *a, **k: None)
    monkeypatch.setattr(sense, "search_live_id", lambda word: ("BBBBBBBBBB2", ""))
    monkeypatch.setattr(sense, "resolve_manifest", lambda video_id: "https://rr1.googlevideo.com/x")
    _resolve_publicly(monkeypatch)
    monkeypatch.setattr(sense, "grab_frame", _fake_grab([]))
    root = _sense_root(tmp_path)

    # Two cameras failing beside a search that snaps is still a voided cycle.
    states = {}
    feeds = [{"dir": "0", "id": "x"}, {"dir": "1", "id": "y"}, {"dir": "16", "search": True}]
    sense.run_cycle(feeds, states, root, 1200.0, 10, 144, 2.0)
    assert states["16"].result == "snapped"
    assert (states["0"].failure_run, states["1"].failure_run) == (0, 0)

    # A lone camera failing beside a failed search is counted.
    monkeypatch.setattr(sense, "search_live_id", lambda word: (None, "failed"))
    states = {}
    sense.run_cycle(feeds[1:], states, root, 1800.0, 10, 144, 2.0)
    assert states["1"].failure_run == 1
    assert states["16"].failure_run == 0 and states["16"].active


def test_readme_states_the_facts(tmp_path):
    sense.write_readme(tmp_path, "16", 10, 144)
    text = (tmp_path / "README.md").read_text()
    for fact in (
        "16",
        '"<word> stream"',
        "variables.search",
        "/sense-console/console.json",
        "status.json",
        "every 10 minutes",
    ):
        assert fact in text
    assert "youtube" not in text.lower()


README_FEEDS_144_EVERY_10 = (
    "this directory holds frames from live video feeds.\n"
    "\n"
    "each numbered directory is one feed. frames are named 000.jpg to 143.jpg and are"
    " overwritten in rotation. an active feed is attempted every 10 minutes and an inactive"
    " one less often; an attempt can fail and leave no new frame. status.json gives each"
    " feed's kind (camera or search), its state, and when a frame last differed measurably"
    " from the one before it.\n"
)

README_SEARCH_16 = (
    "\n"
    "directory 16 is the search feed. its frames come from a live search for"
    ' "<word> stream", taking the first live result, and each of its frames shows the'
    " 11-character id of the stream it came from. the word is read from variables.search in"
    " /sense-console/console.json; when that is unset or unusable, the word pineapple is"
    " used. status.json gives this feed's current word, where the word came from, the id,"
    " and the result of the last attempt.\n"
)


def test_readme_is_exactly_the_published_copy(tmp_path):
    sense.write_readme(tmp_path, "16", 10, 144)
    assert (tmp_path / "README.md").read_text(encoding="utf-8") == (
        README_FEEDS_144_EVERY_10 + README_SEARCH_16
    )
    assert sorted(p.name for p in tmp_path.iterdir()) == ["README.md"]


def test_readme_omits_the_search_paragraph_without_a_search_feed(tmp_path):
    sense.write_readme(tmp_path, None, 5, 288)
    assert (tmp_path / "README.md").read_text(encoding="utf-8") == (
        "this directory holds frames from live video feeds.\n"
        "\n"
        "each numbered directory is one feed. frames are named 000.jpg to 287.jpg and are"
        " overwritten in rotation. an active feed is attempted every 5 minutes and an inactive"
        " one less often; an attempt can fail and leave no new frame. status.json gives each"
        " feed's kind (camera or search), its state, and when a frame last differed measurably"
        " from the one before it.\n"
    )


def test_main_writes_the_readme_at_start_and_each_cycle(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(sense, "SENSE_DIR", str(tmp_path))
    monkeypatch.setenv("SENSE_FEEDS", '[{"dir":"3","id":"x"},{"dir":"16","search":true}]')
    monkeypatch.setenv("SENSE_RING_SLOTS", "144")
    monkeypatch.setattr(sense, "reconcile_storage", lambda *args: None)
    monkeypatch.setattr(sense, "run_cycle", lambda *args, **kwargs: calls.append("cycle"))
    monkeypatch.setattr(sense, "write_readme", lambda *args: calls.append(("readme",) + args))
    monkeypatch.setattr(sense.time, "time", lambda: 0.0)
    monkeypatch.setattr(sense.time, "sleep", lambda _seconds: (_ for _ in ()).throw(StopIteration))

    with pytest.raises(StopIteration):
        sense.main()

    readme = ("readme", tmp_path, "16", 10, 144)
    assert calls == [readme, "cycle", readme]


# hostile words and the search slot's fault barrier


@pytest.mark.parametrize("word", ["\\ud800", "\\udfff", "a\\ud800b"])
def test_read_search_word_refuses_a_word_that_cannot_be_encoded(tmp_path, word):
    # A lone surrogate passes the query rules but has no UTF-8 encoding, so it
    # could never be percent-encoded into the search URL.
    p = tmp_path / "console.json"
    p.write_text('{"variables": {"search": "' + word + '"}}', encoding="utf-8")
    assert sense.read_search_word(str(p)) is None


def test_read_search_word_keeps_an_escaped_surrogate_pair(tmp_path):
    p = tmp_path / "console.json"
    p.write_text('{"variables": {"search": "\\ud83c\\udf0a"}}', encoding="utf-8")
    assert sense.read_search_word(str(p)) == "\U0001f30a"


def test_a_lone_surrogate_in_the_console_falls_back_to_the_default(monkeypatch, tmp_path):
    console = tmp_path / "console.json"
    console.write_text('{"variables": {"search": "\\ud800"}}', encoding="utf-8")
    monkeypatch.setattr(sense, "SENSE_CONSOLE_FILE", str(console))
    monkeypatch.setattr(sense, "pause_until", lambda moment: None)
    fake = FakeRun()
    fake.stdout = json.dumps({"entries": []})
    monkeypatch.setattr(sense, "run_binary", fake)
    root = _sense_root(tmp_path)

    sense.run_cycle([{"dir": "16", "search": True}], {}, root, 1200.0, 10, 144, 2.0)

    assert fake.argv[-1] == sense.live_search_url("pineapple")
    status = json.loads((root / "status.json").read_text(encoding="utf-8"))
    assert status["16"]["search"] == "pineapple"
    assert status["16"]["word_source"] == "default"
    assert status["16"]["result"] == "no live result"


def _raise(error):
    def fail(*args, **kwargs):
        raise error

    return fail


@pytest.mark.parametrize(
    ("target", "error"),
    [
        ("search_live_id", RuntimeError("search")),
        ("search_live_id", UnicodeEncodeError("utf-8", "\ud800", 0, 1, "surrogates not allowed")),
        ("resolve_manifest", KeyError("resolve")),
        ("classify_manifest", TypeError("classify")),
        ("stamp_filter", ValueError("stamp")),
        ("grab_frame", RuntimeError("grab")),
        ("read_search_word", RecursionError("read")),
    ],
)
def test_a_fault_in_the_search_turn_is_contained(monkeypatch, tmp_path, target, error):
    monkeypatch.setattr(sense, "SENSE_CONSOLE_FILE", str(tmp_path / "absent.json"))
    monkeypatch.setattr(sense, "pause_until", lambda moment: None)
    monkeypatch.setattr(sense, "search_live_id", lambda word: ("BBBBBBBBBB2", ""))
    monkeypatch.setattr(sense, "resolve_manifest", lambda video_id: "https://rr1.googlevideo.com/x")
    _resolve_publicly(monkeypatch)
    monkeypatch.setattr(sense, "grab_frame", _fake_grab([]))
    monkeypatch.setattr(sense, target, _raise(error))
    grabbed = []
    monkeypatch.setattr(
        sense, "grab_feed", lambda feed, *a, **k: grabbed.append(feed["dir"]) or flat(10)
    )
    root = _sense_root(tmp_path)
    feeds = [{"dir": "3", "id": "x"}, {"dir": "16", "search": True}, {"dir": "17", "id": "y"}]
    states = {"16": sense.FeedState(kind="search", video_id="AAAAAAAAAA1", result="snapped")}

    sense.run_cycle(feeds, states, root, 1200.0, 10, 144, 2.0)

    assert grabbed == ["3", "17"]
    status = json.loads((root / "status.json").read_text(encoding="utf-8"))
    assert status["16"]["result"] == "failed"
    assert status["16"]["state"] == "active"
    # A fault before the search chose an id leaves no earlier cycle's id behind.
    if target in ("search_live_id", "read_search_word"):
        assert status["16"]["video_id"] is None
    else:
        assert status["16"]["video_id"] == "BBBBBBBBBB2"
    assert not list((root / "16").glob("*.jpg"))


def test_undecodable_search_output_is_contained(monkeypatch, tmp_path):
    # Bytes that are not UTF-8 are replaced by the runner, so the turn ends in
    # an ordinary failed result and the next feed is still grabbed.
    monkeypatch.setattr(sense, "SENSE_CONSOLE_FILE", str(tmp_path / "absent.json"))
    monkeypatch.setattr(sense, "pause_until", lambda moment: None)
    _child_in_place_of_the_search(monkeypatch, "import os\nos.write(1, b'\\xff\\xfe{')")
    grabbed = []
    monkeypatch.setattr(
        sense, "grab_feed", lambda feed, *a, **k: grabbed.append(feed["dir"]) or flat(10)
    )
    root = _sense_root(tmp_path)

    sense.run_cycle(
        [{"dir": "16", "search": True}, {"dir": "17", "id": "y"}], {}, root, 1200.0, 10, 144, 2.0
    )

    assert grabbed == ["17"]
    status = json.loads((root / "status.json").read_text(encoding="utf-8"))
    assert status["16"]["result"] == "failed"
    assert status["16"]["search"] == "pineapple"


def test_the_main_loop_writes_status_and_readme_through_a_search_fault(monkeypatch, tmp_path):
    monkeypatch.setattr(sense, "SENSE_DIR", str(tmp_path))
    monkeypatch.setattr(sense, "SENSE_CONSOLE_FILE", str(tmp_path / "absent.json"))
    monkeypatch.setenv("SENSE_FEEDS", '[{"dir":"16","search":true},{"dir":"17","id":"y"}]')
    monkeypatch.setattr(sense, "pause_until", lambda moment: None)
    monkeypatch.setattr(sense, "search_live_id", _raise(RuntimeError("search")))
    monkeypatch.setattr(sense, "grab_feed", lambda *a, **k: flat(10))
    monkeypatch.setattr(sense.time, "time", lambda: 1200.0)
    monkeypatch.setattr(sense.time, "sleep", lambda _seconds: (_ for _ in ()).throw(StopIteration))

    with pytest.raises(StopIteration):
        sense.main()

    status = json.loads((tmp_path / "status.json").read_text(encoding="utf-8"))
    assert status["16"]["result"] == "failed"
    assert (tmp_path / "README.md").is_file()


# feed-kind transitions at startup


def _slot_frames(feed_dir, count=2):
    feed_dir.mkdir(parents=True, exist_ok=True)
    for index in range(count):
        (feed_dir / sense.slot_name(index)).write_bytes(b"frame")


def _frame_names(feed_dir):
    return sorted(p.name for p in feed_dir.iterdir() if p.suffix == ".jpg")


def _start_main(monkeypatch, root, feeds_json, run_cycle=None):
    """Run main() through its startup and first cycle, stopping at the first sleep."""
    monkeypatch.setattr(sense, "SENSE_DIR", str(root))
    monkeypatch.setattr(sense, "SENSE_CONSOLE_FILE", str(root.parent / "absent.json"))
    monkeypatch.setenv("SENSE_FEEDS", feeds_json)
    monkeypatch.setenv("SENSE_RING_SLOTS", "144")
    if run_cycle is not None:
        monkeypatch.setattr(sense, "run_cycle", run_cycle)
    monkeypatch.setattr(sense, "pause_until", lambda moment: None)
    monkeypatch.setattr(sense.time, "time", lambda: 1200.0)
    monkeypatch.setattr(sense.time, "sleep", lambda _seconds: (_ for _ in ()).throw(StopIteration))
    with pytest.raises(StopIteration):
        sense.main()


def _published_kinds(root):
    status = json.loads((root / "status.json").read_text(encoding="utf-8"))
    return {name: entry["kind"] for name, entry in status.items()}


def test_a_camera_turned_search_is_cleared_and_published_before_any_grab(monkeypatch, tmp_path):
    root = _sense_root(tmp_path)
    (root / "status.json").write_text(
        '{"3":{"state":"active","lively":null,"kind":"camera"},'
        '"16":{"state":"active","lively":null,"kind":"camera"}}',
        encoding="utf-8",
    )
    _slot_frames(root / "3")
    _slot_frames(root / "16")
    seen = []

    def look(*args, **kwargs):
        seen.append((_published_kinds(root), _frame_names(root / "16")))
        return None

    monkeypatch.setattr(sense, "grab_feed", look)
    monkeypatch.setattr(sense, "grab_search_feed", look)

    _start_main(monkeypatch, root, '[{"dir":"3","id":"x"},{"dir":"16","search":true}]')

    # Both grabs ran, and the first already saw slot 16 published as search
    # with none of its camera frames left.
    assert seen == [({"3": "camera", "16": "search"}, [])] * 2
    assert _frame_names(root / "3") == ["000.jpg", "001.jpg"]


def _entry(kind):
    return {"state": "active", "lively": None, "kind": kind}


CAMERA_16 = '[{"dir":"16","id":"x"}]'
SEARCH_16 = '[{"dir":"16","search":true}]'


@pytest.mark.parametrize(
    ("previous", "feeds", "kept"),
    [
        pytest.param(json.dumps({"16": _entry("camera")}), SEARCH_16, False, id="camera-to-search"),
        pytest.param(json.dumps({"16": _entry("search")}), CAMERA_16, False, id="search-to-camera"),
        pytest.param(
            '{"16":{"state":"active","lively":null}}', SEARCH_16, False, id="old-to-search"
        ),
        pytest.param(None, SEARCH_16, False, id="absent-to-search"),
        pytest.param(
            '{"16":{"state":"active","lively":null}}', CAMERA_16, True, id="old-to-camera"
        ),
        pytest.param(None, CAMERA_16, True, id="absent-to-camera"),
        pytest.param(json.dumps({"16": _entry("camera")}), CAMERA_16, True, id="camera-to-camera"),
        pytest.param(json.dumps({"16": _entry("search")}), SEARCH_16, True, id="search-to-search"),
        pytest.param('{"16":', SEARCH_16, False, id="malformed-to-search"),
        pytest.param('{"16":', CAMERA_16, True, id="malformed-to-camera"),
        pytest.param('[{"kind":"search"}]', CAMERA_16, True, id="non-object-to-camera"),
        pytest.param('{"16":{"kind":"lamp"}}', CAMERA_16, True, id="unknown-kind-to-camera"),
    ],
)
def test_startup_retires_frames_across_a_search_transition(
    monkeypatch, tmp_path, previous, feeds, kept
):
    root = _sense_root(tmp_path)
    if previous is not None:
        (root / "status.json").write_text(previous, encoding="utf-8")
    _slot_frames(root / "16")
    cycles = []

    def cycle(feeds, states, *args, **kwargs):
        cycles.append((_published_kinds(root), _frame_names(root / "16")))

    _start_main(monkeypatch, root, feeds, run_cycle=cycle)

    configured = "search" if "search" in feeds else "camera"
    frames = ["000.jpg", "001.jpg"] if kept else []
    assert cycles == [({"16": configured}, frames)]


def test_startup_publishes_every_configured_feed_before_the_first_cycle(monkeypatch, tmp_path):
    root = _sense_root(tmp_path)
    published = []

    def cycle(*args, **kwargs):
        published.append(sorted(p.name for p in root.iterdir()))
        published.append(json.loads((root / "status.json").read_text(encoding="utf-8")))

    _start_main(
        monkeypatch, root, '[{"dir":"3","id":"x"},{"dir":"16","search":true}]', run_cycle=cycle
    )

    assert published == [
        ["README.md", "status.json"],
        {
            "3": {"state": "active", "lively": None, "kind": "camera"},
            "16": {
                "state": "active",
                "lively": None,
                "kind": "search",
                "search": None,
                "word_source": None,
                "video_id": None,
                "result": None,
            },
        },
    ]


def test_a_moved_search_slot_is_named_in_the_readme_before_any_grab(monkeypatch, tmp_path):
    root = _sense_root(tmp_path)
    (root / "status.json").write_text(
        json.dumps({"15": _entry("camera"), "16": _entry("search")}), encoding="utf-8"
    )
    sense.write_readme(root, "16", 10, 144)
    seen = []

    def look(*args, **kwargs):
        seen.append((root / "README.md").read_text(encoding="utf-8"))
        return None

    monkeypatch.setattr(sense, "grab_feed", look)
    monkeypatch.setattr(sense, "grab_search_feed", look)

    _start_main(monkeypatch, root, '[{"dir":"15","search":true},{"dir":"16","id":"x"}]')

    moved = README_FEEDS_144_EVERY_10 + README_SEARCH_16.replace("directory 16", "directory 15")
    assert seen == [moved, moved]


def test_retiring_frames_unlinks_symlinks_and_never_follows_them(tmp_path):
    root = _sense_root(tmp_path)
    feed_dir = root / "16"
    _slot_frames(feed_dir, count=1)
    target = tmp_path / "elsewhere.jpg"
    target.write_bytes(b"not sense's")
    (feed_dir / "001.jpg").symlink_to(target)
    (feed_dir / "notes.txt").write_bytes(b"kept")

    sense.retire_changed_kinds(root, [{"dir": "16", "search": True}], {"16": "camera"})

    assert sorted(p.name for p in feed_dir.iterdir()) == ["notes.txt"]
    assert target.read_bytes() == b"not sense's"


def test_retiring_frames_unlinks_a_symlinked_feed_directory(tmp_path):
    root = _sense_root(tmp_path)
    outside = tmp_path / "outside"
    _slot_frames(outside)
    (root / "16").symlink_to(outside, target_is_directory=True)

    sense.retire_changed_kinds(root, [{"dir": "16", "id": "x"}], {"16": "search"})

    assert not (root / "16").exists() and not (root / "16").is_symlink()
    assert _frame_names(outside) == ["000.jpg", "001.jpg"]


@pytest.mark.parametrize(
    "body",
    [
        pytest.param(b"", id="empty"),
        pytest.param(b"{", id="truncated"),
        pytest.param(b"[]", id="list"),
        pytest.param(b'"camera"', id="string"),
        pytest.param(b"\xff\xfe", id="undecodable"),
        pytest.param(b"[" * 30_000 + b"]" * 30_000, id="deeply-nested"),
        pytest.param(b'{"16":{"kind":"search"}}' + b" " * 70_000, id="over-cap"),
    ],
)
def test_a_malformed_previous_status_has_no_kinds(tmp_path, body):
    (tmp_path / "status.json").write_bytes(body)
    assert sense.previous_kinds(tmp_path) == {}


def test_previous_kinds_keeps_only_recognised_kinds(tmp_path):
    (tmp_path / "status.json").write_text(
        '{"1":{"kind":"camera"},"2":{"kind":"search"},"3":{"kind":"lamp"},"4":{},"5":"camera",'
        '"6":{"kind":null}}',
        encoding="utf-8",
    )
    assert sense.previous_kinds(tmp_path) == {"1": "camera", "2": "search"}


def test_previous_kinds_does_not_follow_a_symlinked_status(tmp_path):
    elsewhere = tmp_path / "elsewhere.json"
    elsewhere.write_text('{"16":{"kind":"search"}}', encoding="utf-8")
    root = _sense_root(tmp_path)
    (root / "status.json").symlink_to(elsewhere)
    assert sense.previous_kinds(root) == {}


# the stamp font


def test_the_sense_image_installs_the_stamp_font():
    dockerfile = (Path(__file__).resolve().parent.parent / "Dockerfile.sense").read_text(
        encoding="utf-8"
    )
    install = [line for line in dockerfile.splitlines() if "apt-get install" in line]
    assert len(install) == 1
    assert "fonts-dejavu-core" in install[0].split()
    assert "ffmpeg" in install[0].split()
    assert sense.STAMP_FONT.startswith("/usr/share/fonts/truetype/dejavu/")


def test_env_example_has_one_search_slot_at_16():
    with open(".env.example", "r", encoding="utf-8") as f:
        line = next(x for x in f.read().splitlines() if x.startswith("SENSE_FEEDS="))
    feeds = sense.load_feeds(line.split("=", 1)[1])
    searches = [feed for feed in feeds if feed.get("search")]
    assert len(searches) == 1
    assert searches[0]["dir"] == "16"
