import os
import socket
import sqlite3
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest

from aurora_history.fixtures import build_fixture
from aurora_history.indexer import Indexer
from aurora_history.sources import DirectorySource
from aurora_history.store import Store
from aurora_history.views import entry_view
from aurora_public.editorial import SOURCES, EditorialStore


def by_slug(snapshot):
    return {story["slug"]: story for story in snapshot["stories"] + snapshot["archive"]}


def test_initial_preview_has_fixture_lead_and_four_briefs(tmp_path):
    store = EditorialStore(tmp_path / "state" / "editorial.sqlite")
    snapshot = store.snapshot()
    assert snapshot["edition"] == 1
    assert snapshot["label"] == "Fixture preview edition"
    assert snapshot["fixture"] is True
    assert snapshot["archive"] == []
    assert [story["kind"] for story in snapshot["stories"]].count("lead") == 1
    assert [story["kind"] for story in snapshot["stories"]].count("brief") == 4
    assert all(story["fixture"] and story["sources"] for story in snapshot["stories"])
    assert store.story("absent") is None
    assert store.story("word-counter")["versions"][0]["action"] == "published"


def test_editions_retain_update_promote_archive_and_correct(tmp_path):
    path = tmp_path / "editorial.sqlite"
    store = EditorialStore(path)
    first = by_slug(store.snapshot())
    second = by_slug(store.advance())
    assert second["retry"] == first["retry"]
    assert second["word-counter"]["version"] == 2
    assert second["word-counter"]["published_at"] == first["word-counter"]["published_at"]
    assert second["word-counter"]["updated_at"] != first["word-counter"]["updated_at"]
    assert second["carried-result"]["kind"] == "lead"
    assert second["carried-result"]["action"] == "promoted"
    assert EditorialStore(path).snapshot() == store.snapshot()

    final = store.advance()
    third = by_slug(final)
    assert third["retry"] == first["retry"]
    assert third["word-counter"] == second["word-counter"]
    assert third["syntax-check"]["correction"]
    assert third["syntax-check"]["action"] == "corrected"
    assert [story["slug"] for story in final["archive"]] == ["handover-note"]
    assert [story["kind"] for story in final["stories"]].count("lead") == 2
    assert [story["kind"] for story in final["stories"]].count("brief") == 3
    assert store.story("syntax-check")["versions"][0] == first["syntax-check"]
    assert store.story("syntax-check")["versions"][1] == third["syntax-check"]
    assert store.story("handover-note")["status"] == "archived"
    assert len(store.story("handover-note")["versions"]) == 2
    assert len(store.story("retry")["versions"]) == 1
    assert store.advance() == final
    assert EditorialStore(path).snapshot() == final
    with closing(sqlite3.connect(path)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM editions").fetchone()[0] == 3
        assert conn.execute("SELECT COUNT(*) FROM versions").fetchone()[0] == 10


def test_failed_update_rolls_back_edition_and_every_story(tmp_path, monkeypatch):
    store = EditorialStore(tmp_path / "editorial.sqlite")
    before = store.snapshot()
    original = store._write_story
    writes = []

    def fail_after_first_write(*args):
        original(*args)
        writes.append(args)
        if len(writes) == 2:
            raise RuntimeError("fixture writer interrupted")

    monkeypatch.setattr(store, "_write_story", fail_after_first_write)
    with pytest.raises(RuntimeError, match="interrupted"):
        store.advance()
    assert store.snapshot() == before
    assert len(store.story("word-counter")["versions"]) == 1
    assert len(store.story("carried-result")["versions"]) == 1
    monkeypatch.setattr(store, "_write_story", original)
    assert store.advance()["edition"] == 2


def test_reads_work_with_sqlite_writes_forbidden(tmp_path, monkeypatch):
    store = EditorialStore(tmp_path / "editorial.sqlite")
    before = store.snapshot()
    original = store._connection

    @contextmanager
    def readonly():
        with original() as conn:
            conn.execute("PRAGMA query_only=ON")
            yield conn

    monkeypatch.setattr(store, "_connection", readonly)
    assert store.snapshot() == before
    assert store.story("word-counter")["version"] == 1
    assert store.story("absent") is None


def test_concurrent_advances_publish_each_edition_once(tmp_path):
    path = tmp_path / "editorial.sqlite"
    first = EditorialStore(path)
    second = EditorialStore(path)
    with ThreadPoolExecutor(max_workers=2) as pool:
        snapshots = list(pool.map(lambda store: store.advance(), [first, second]))
    assert sorted(snapshot["edition"] for snapshot in snapshots) == [2, 3]
    assert len(first.story("word-counter")["versions"]) == 2
    assert len(first.story("syntax-check")["versions"]) == 2


def test_fixture_writer_does_not_call_network_models_or_environment(tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("fixture writer attempted an external dependency")

    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setattr(socket.socket, "connect", forbidden)
    monkeypatch.setattr(urllib.request, "urlopen", forbidden)
    monkeypatch.setattr(os, "getenv", forbidden)
    store = EditorialStore(tmp_path / "editorial.sqlite")
    store.advance()
    store.advance()
    assert store.snapshot()["edition"] == 3


def test_every_citation_resolves_to_the_described_synthetic_history_entry(tmp_path):
    fixture = build_fixture(tmp_path / "recording")
    history = Store(tmp_path / "history.sqlite")
    source = DirectorySource(fixture.transcripts, fixture.telemetry)
    indexer = Indexer(history, source, tmp_path / "segments")
    assert indexer.cycle()["error"] is None
    ctx = SimpleNamespace(store=history, indexer=indexer)
    expected = {
        "count_edit": (2, 7, "write_file"),
        "count_sample": (2, 4, "count_words"),
        "handover_note": (1, 6, "done"),
        "carried_result": (5, 1, "read_file"),
        "retry": (2, 5, "validate"),
        "syntax": (1, 5, "validate"),
        "window": (4, 3, "compact"),
    }
    with closing(history.connect()) as conn:
        for name, citation in SOURCES.items():
            url = urlsplit(citation["href"])
            params = {name: values[0] for name, values in parse_qs(url.query).items()}
            assert url.path == "/history"
            assert params["host"] == "1"
            detail = entry_view(ctx, conn, {"key": params["entry"]})
            life, turn, tool = expected[name]
            assert (detail["life_ordinal"], detail["turn"]) == (life, turn)
            assert tool in {
                row[0]
                for row in conn.execute("SELECT name FROM calls WHERE seq=?", (detail["seq"],))
            }
    store = EditorialStore(tmp_path / "editorial.sqlite")
    used = set()
    for snapshot in [store.snapshot(), store.advance(), store.advance()]:
        for story in snapshot["stories"] + snapshot["archive"]:
            used.update(citation["href"] for citation in story["sources"])
    assert used == {citation["href"] for citation in SOURCES.values()}
