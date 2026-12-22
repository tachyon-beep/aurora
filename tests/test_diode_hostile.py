import json

import pytest
from hostile_inputs import FIFO_CASE, hostile_cases, read_with_hang_guard

import diode


def test_a_damaged_call_history_stops_the_service_or_is_trimmed(tmp_path):
    # Only the diode can write this file. A damaged one must not silently restore the allowance.
    for name, path in hostile_cases(
        tmp_path, diode.HISTORY_MAX_BYTES, lambda value: {"fetches": [value]}
    ):

        def load(path=path):
            return diode.CallDesk(path).history

        if name in ("infinity", "overflow_float", "nan", "huge_integer", "symlink_dangling"):
            assert load() == [], name
            continue
        with pytest.raises((ValueError, RecursionError)):
            read_with_hang_guard(load, path) if name == FIFO_CASE else load()


def test_an_old_or_future_stamp_is_dropped(tmp_path, monkeypatch):
    monkeypatch.setattr(diode.time, "time", lambda: 10_000.0)
    path = tmp_path / "calls.json"
    path.write_text(json.dumps({"fetches": [1.0, 9_999.0, 10_001.0, True, "9999"]}))
    assert diode.CallDesk(str(path)).history == [9_999.0]


def test_coordinates_reject_non_finite_and_overflowing_numbers():
    for arg in ("1e999,0", "0,-1e999", "nan,0", "0,inf", "1e400,1e400"):
        assert diode._parse_coordinates(arg) is None
    assert diode._parse_coordinates("10.5,-20") == (10.5, -20.0)


def test_earthquake_lines_tolerate_non_finite_times():
    body = (
        '{"features": [{"properties": {"mag": 4, "place": "A", "time": Infinity}},'
        ' {"properties": {"mag": 5, "place": "B", "time": 1e999}},'
        ' {"properties": {"mag": 6, "place": "C", "time": 1000000000000}}]}'
    )
    text = diode._quake_lines(body)
    assert "M4 — A — " in text and "M6 — C — 2001" in text


def test_check_rate_limit_updates_the_callers_list_in_place():
    history = [0.0, 5000.0]
    allowed, returned = diode.check_rate_limit(history, 5001.0, 5, 3600)
    assert allowed and returned is history
    assert history == [5000.0, 5001.0]
