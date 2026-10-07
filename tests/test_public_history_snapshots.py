import dataclasses
import importlib
import json
import os
import sqlite3
import stat
import time
from contextlib import closing

import pytest

from aurora_public.config import Settings, load
from aurora_public.newsroom import Newsroom
from scripts.public_history_snapshots import SnapshotFailed, main, snapshot

collector = importlib.import_module("aurora_public.collect")


def database(path, value="initial", wal=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path)
    if wal:
        assert connection.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal"
    connection.execute("CREATE TABLE evidence (value TEXT)")
    connection.execute("INSERT INTO evidence VALUES (?)", (value,))
    connection.commit()
    return connection


def read(path):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as connection:
        return connection.execute("SELECT value FROM evidence").fetchall()


def test_wal_snapshot_contains_committed_rows_and_needs_no_writable_sidecars(tmp_path):
    source = tmp_path / "source" / "index.sqlite"
    target = tmp_path / "snapshots" / "host-1" / "index.sqlite"
    with closing(database(source, wal=True)) as writer:
        writer.execute("INSERT INTO evidence VALUES ('committed WAL')")
        writer.commit()
        assert source.with_name("index.sqlite-wal").stat().st_size > 0
        snapshot(source, target)
        assert read(target) == [("initial",), ("committed WAL",)]
        with closing(sqlite3.connect(target.as_uri() + "?mode=ro", uri=True)) as reader:
            assert reader.execute("PRAGMA journal_mode").fetchone()[0] == "delete"
        assert writer.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert stat.S_IMODE(target.stat().st_mode) == 0o444
        assert stat.S_IMODE(target.parent.stat().st_mode) == 0o755
        assert sorted(path.name for path in target.parent.iterdir()) == ["index.sqlite"]


def test_atomic_replacement_preserves_existing_reader_and_publishes_complete_revision(tmp_path):
    source, target = tmp_path / "source.sqlite", tmp_path / "public" / "index.sqlite"
    with closing(database(source)) as writer:
        snapshot(source, target)
        with closing(sqlite3.connect(target.as_uri() + "?mode=ro", uri=True)) as old:
            old.execute("BEGIN")
            assert old.execute("SELECT value FROM evidence").fetchall() == [("initial",)]
            writer.execute("INSERT INTO evidence VALUES ('later')")
            writer.commit()
            snapshot(source, target)
            assert old.execute("SELECT value FROM evidence").fetchall() == [("initial",)]
            assert read(target) == [("initial",), ("later",)]
    assert sorted(path.name for path in target.parent.iterdir()) == ["index.sqlite"]


@pytest.mark.parametrize("failure", ["deadline", "invalid-source", "stopped"])
def test_failed_backup_preserves_previous_snapshot_and_cleans_temporary_files(tmp_path, failure):
    source, target = tmp_path / "source.sqlite", tmp_path / "public" / "index.sqlite"
    with closing(database(source)):
        snapshot(source, target)
    previous, identity = target.read_bytes(), target.stat().st_ino
    options = {}
    if failure == "invalid-source":
        source.write_bytes(b"not sqlite")
    elif failure == "deadline":
        clock = iter([0, 11])
        options["clock"] = lambda: next(clock, 11)
    else:
        import threading

        stopped = threading.Event()
        stopped.set()
        options["stopped"] = stopped
    with pytest.raises((SnapshotFailed, sqlite3.DatabaseError)):
        snapshot(source, target, **options)
    assert target.read_bytes() == previous
    assert target.stat().st_ino == identity
    assert sorted(path.name for path in target.parent.iterdir()) == ["index.sqlite"]


@pytest.mark.parametrize("alias", ["same", "parent", "hardlink"])
def test_source_destination_aliases_cannot_replace_original(tmp_path, alias):
    source = tmp_path / "index.sqlite"
    with closing(database(source)):
        pass
    before, identity = source.read_bytes(), source.stat().st_ino
    if alias == "same":
        target = source
    elif alias == "parent":
        (tmp_path / "child").mkdir()
        target = tmp_path / "child" / ".." / "index.sqlite"
    else:
        target = tmp_path / "hardlink.sqlite"
        os.link(source, target)
    with pytest.raises(SnapshotFailed, match="must differ"):
        snapshot(source, target)
    assert source.read_bytes() == before
    assert source.stat().st_ino == identity
    assert not list(tmp_path.glob(".index-*"))


@pytest.mark.parametrize("linked", ["source", "destination", "source-parent", "dest-parent"])
def test_linked_paths_are_rejected_without_changing_targets(tmp_path, linked):
    source, target = tmp_path / "source" / "index.sqlite", tmp_path / "public" / "index.sqlite"
    with closing(database(source)):
        pass
    target.parent.mkdir()
    target.write_bytes(b"previous snapshot")
    source_before = source.read_bytes()
    if linked == "source":
        link = tmp_path / "source-link.sqlite"
        link.symlink_to(source)
        requested_source, requested_target = link, target
    elif linked == "destination":
        link = tmp_path / "destination-link.sqlite"
        link.symlink_to(target)
        requested_source, requested_target = source, link
    else:
        link = tmp_path / "directory-link"
        link.symlink_to(source.parent if linked == "source-parent" else target.parent)
        requested_source = link / source.name if linked == "source-parent" else source
        requested_target = link / target.name if linked == "dest-parent" else target
    with pytest.raises(SnapshotFailed):
        snapshot(requested_source, requested_target)
    assert source.read_bytes() == source_before
    assert target.read_bytes() == b"previous snapshot"
    assert not list(target.parent.glob(".index-*"))


def test_once_updates_all_hosts_and_failure_reports_nonzero_without_replacing_old(
    tmp_path, monkeypatch
):
    source, target = tmp_path / "source", tmp_path / "public"
    for host in (1, 2):
        with closing(database(source / f"host-{host}" / "index.sqlite", str(host))):
            pass
    monkeypatch.setattr("scripts.public_history_snapshots.signal.signal", lambda *args: None)
    args = ["--source-root", str(source), "--destination", str(target), "--once"]
    assert main(args) == 0
    assert read(target / "host-1" / "index.sqlite") == [("1",)]
    assert read(target / "host-2" / "index.sqlite") == [("2",)]
    old = (target / "host-2" / "index.sqlite").read_bytes()
    (source / "host-2" / "index.sqlite").unlink()
    assert main(args) == 1
    assert (target / "host-2" / "index.sqlite").read_bytes() == old


def settings(tmp_path, max_age=None):
    return Settings(
        world="snapshot-tests",
        database=tmp_path / "newsroom.sqlite",
        history={1: tmp_path / "history.sqlite"},
        outputs=None,
        history_port=8098,
        port=8130,
        fixture=False,
        provider={},
        history_max_age_seconds=max_age,
    )


@pytest.mark.parametrize("value", [None, 30, 120, 3600, 120.5])
def test_snapshot_freshness_config_accepts_optional_bounded_seconds(tmp_path, value):
    config = dataclasses.asdict(settings(tmp_path, value))
    config["database"] = str(config["database"])
    config["history"] = {str(host): str(path) for host, path in config["history"].items()}
    path = tmp_path / "settings.json"
    path.write_text(json.dumps(config))
    assert load(path).history_max_age_seconds == value


@pytest.mark.parametrize("value", [0, 29, 3601, True, "120", float("nan"), float("inf")])
def test_snapshot_freshness_config_rejects_invalid_bounds_and_types(tmp_path, value):
    path = tmp_path / "settings.json"
    path.write_text(
        json.dumps(
            {
                "world": "snapshot-tests",
                "database": str(tmp_path / "state.sqlite"),
                "history_max_age_seconds": value,
            }
        )
    )
    with pytest.raises(ValueError, match="history_max_age_seconds"):
        load(path)


def room_with_health(config):
    room = Newsroom(config.database, config.world)
    room.ingest(
        [],
        health={
            "host-1": {
                "status": "ok",
                "cursor": 7,
                "anchor": "recorded",
                "revision": 3,
                "checked_at": "2026-01-01T00:00:00+00:00",
            }
        },
    )
    return room


def test_stale_snapshot_preserves_cursor_anchor_revision_and_blocks_ingestion(
    tmp_path, monkeypatch
):
    config = settings(tmp_path, 120)
    config.history[1].write_bytes(b"not read")
    old = time.time() - 180
    os.utime(config.history[1], (old, old))
    room = room_with_health(config)
    monkeypatch.setattr(
        collector, "collect_history", lambda *a, **k: pytest.fail("stale source read")
    )
    result = collector.collect(config, room)
    item = result["health"]["host-1"]
    assert (item["cursor"], item["anchor"], item["revision"]) == (7, "recorded", 3)
    assert item["status"] == "unavailable"
    assert item["detail"] == "History snapshot is stale."
    assert item["checked_at"] != "2026-01-01T00:00:00+00:00"
    assert result["added"] == [] and result["candidates"] == 0
    assert room.snapshot()["health"]["host-1"] == item


@pytest.mark.parametrize("max_age,file_state", [(None, "stale"), (120, "fresh"), (120, "missing")])
def test_default_fresh_and_missing_snapshots_keep_existing_collection_path(
    tmp_path, monkeypatch, max_age, file_state
):
    config = settings(tmp_path, max_age)
    if file_state != "missing":
        config.history[1].touch()
        if file_state == "stale":
            old = time.time() - 7200
            os.utime(config.history[1], (old, old))
    calls = []

    def reader(path, world, host, after):
        calls.append((path, world, host, after))
        return {
            "status": "empty",
            "sources": [],
            "cursor": 7,
            "anchor": "recorded",
            "revision": 3,
            "detail": "No new entries.",
        }

    monkeypatch.setattr(collector, "collect_history", reader)
    room = room_with_health(config)
    assert collector.collect(config, room)["health"]["host-1"]["status"] == "empty"
    assert calls == [(config.history[1], config.world, 1, 7)]


def test_world_changed_remains_sticky_even_when_snapshot_is_stale(tmp_path, monkeypatch):
    config = settings(tmp_path, 120)
    config.history[1].touch()
    old = time.time() - 7200
    os.utime(config.history[1], (old, old))
    room = room_with_health(config)
    health = room.snapshot()["health"]
    health["host-1"]["status"] = "world_changed"
    room.ingest([], health=health)
    monkeypatch.setattr(
        collector,
        "collect_history",
        lambda *a, **k: {
            "status": "empty",
            "sources": [],
            "cursor": 7,
            "anchor": "recorded",
            "revision": 3,
        },
    )
    assert collector.collect(config, room)["health"]["host-1"]["status"] == "world_changed"
