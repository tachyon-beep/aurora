import json

import pytest

from review import editions


def issue(cutoff, title="An opening note"):
    return {
        "cutoff": cutoff,
        "agents": [{"agent": 1, "paragraph": "The agent made a change."}],
        "trends": ["First", "Second"],
        "headline": title,
    }


def test_unpublished_and_legacy_reports_are_read_without_writes(tmp_path):
    latest = tmp_path / "review.json"
    assert editions.read(latest) == {"report": None, "editions": [], "selected": None}
    assert not list(tmp_path.iterdir())
    old = issue(123)
    latest.write_text(json.dumps(old))
    assert editions.read(latest) == {
        "report": old,
        "editions": ["123000000"],
        "selected": "123000000",
    }
    assert list(tmp_path.iterdir()) == [latest]


def test_publish_preserves_legacy_and_order_and_isolates_run_and_output(tmp_path):
    latest = tmp_path / "review.json"
    original = issue(9.9)
    latest.write_text(json.dumps(original))
    second, third = issue(10.1), issue(100.2)
    editions.publish(latest, second)
    editions.publish(latest, third)
    editions.publish(latest, third)
    assert json.loads(latest.read_bytes()) == third
    assert editions.read(latest)["editions"] == ["9900000", "10100000", "100200000"]
    assert editions.read(latest, "9900000")["report"] == original
    assert editions.read(latest, "10100000")["report"] == second
    assert editions.read(tmp_path / "other.json")["report"] is None
    assert latest.stat().st_mode & 0o777 == 0o600
    assert all(p.stat().st_mode & 0o777 == 0o600 for p in editions.archive(latest).iterdir())
    with pytest.raises(ValueError):
        editions.publish(latest, issue(100.2, "Conflicting edition"))
    assert editions.read(latest)["report"] == third


def test_archive_rejects_cross_run_and_unrecognised_entries(tmp_path):
    latest = tmp_path / "review.json"
    editions.publish(latest, issue(20))
    archive = editions.archive(latest)
    (archive / "100.json").symlink_to(latest)
    (archive / "unrelated.json").write_text("{}")
    (archive / "300.json").mkdir()
    assert editions.read(latest)["editions"] == ["20000000"]
    for invalid in ("../review", "100", "99999", "300", "unrelated"):
        with pytest.raises(FileNotFoundError):
            editions.read(latest, invalid)
    other = tmp_path / "other.json"
    editions.archive(other).symlink_to(archive, target_is_directory=True)
    assert editions.read(other)["editions"] == []
    with pytest.raises(ValueError):
        editions.publish(other, issue(21))


def test_failed_write_keeps_latest_and_invalid_cutoff_cannot_publish(tmp_path, monkeypatch):
    latest = tmp_path / "review.json"
    editions.publish(latest, issue(10))
    for invalid in (None, -1, True, "10", float("nan")):
        with pytest.raises(ValueError):
            editions.publish(latest, issue(invalid))

    def fail(*args):
        raise OSError("no space")

    monkeypatch.setattr(editions.os, "link", fail)
    with pytest.raises(OSError):
        editions.publish(latest, issue(20))
    assert editions.read(latest)["report"] == issue(10)
    assert editions.read(latest)["editions"] == ["10000000"]


def test_repeated_snapshot_cutoff_is_rejected_before_generation(tmp_path, monkeypatch):
    import sys

    from review import report

    latest = tmp_path / "review.json"
    editions.publish(latest, issue(9.9))
    editions.publish(latest, issue(10.0))
    (tmp_path / "fleet.json").write_text(json.dumps({"captured_at": 9.9}))
    monkeypatch.setattr(
        sys, "argv", ["report", "--snapshot", str(tmp_path), "--output", str(latest)]
    )
    monkeypatch.setattr(report, "generate", lambda *_: pytest.fail("Duplicate paid request"))
    with pytest.raises(SystemExit) as err:
        report.main()
    assert err.value.code == 2
    assert editions.read(latest)["report"] == issue(10.0)
