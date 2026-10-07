import hashlib
import os
import socket
import sqlite3
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager

import pytest

from aurora_public.newsroom import EditionConflict, Newsroom


def source(source_id="evidence-1", **changes):
    return {
        "id": source_id,
        "kind": "history",
        "world": "world-a",
        "host": 1,
        "revision": 1,
        "key": "record-key-1",
        "title": "Recorded tool result",
        "text": "The recorded tool returned 4.",
        "observed_at": "2026-10-05T12:00:00Z",
        "attribution": "Recorded agent on host 1",
        "truncated": False,
        "reader_href": "/history?host=1&entry=record-key-1&rev=1",
        "metadata": {},
    } | changes


def publish(slug="counter", source_ids=None, kind="lead", **changes):
    return {
        "action": "publish",
        "slug": slug,
        "headline": "A counter returns four",
        "standfirst": "One recorded sample receives a numeric result.",
        "body": ["The tool result is recorded evidence about this sample."],
        "topic": "Tools",
        "kind": kind,
        "source_ids": source_ids or ["evidence-1"],
    } | changes


@pytest.fixture
def newsroom(tmp_path):
    room = Newsroom(tmp_path / "newsroom.sqlite", "world-a")
    room.ingest([source()])
    return room


def test_production_starts_empty_and_provenance_cannot_change(tmp_path):
    path = tmp_path / "newsroom.sqlite"
    room = Newsroom(path, "world-a")
    snapshot = room.snapshot()
    assert snapshot["edition"] == 0
    assert snapshot["published_at"] is None
    assert snapshot["stories"] == snapshot["archive"] == []
    assert snapshot["status"] == "waiting"
    assert snapshot["fixture"] is False
    assert room.sources() == room.candidates() == room.editions() == []
    assert room.story("absent") is room.source("absent") is room.edition(1) is None
    assert Newsroom(path, "world-a").snapshot() == snapshot
    for world, fixture in [("world-b", False), ("world-a", True)]:
        with pytest.raises(ValueError, match="provenance"):
            Newsroom(path, world, fixture)


def test_fixture_provenance_is_explicit_and_isolated(tmp_path):
    room = Newsroom(tmp_path / "fixture.sqlite", "world-a", fixture=True)
    room.ingest([source(fixture=True)])
    room.apply([publish()])
    assert room.snapshot()["fixture"] is True
    assert room.story("counter")["fixture"] is True
    with pytest.raises(ValueError, match="fixture"):
        room.ingest([source("wrong-fixture", fixture=False)])


def test_unrelated_database_is_rejected_before_schema_writes(tmp_path):
    path = tmp_path / "unrelated.sqlite"
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("CREATE TABLE unrelated (value TEXT)")
        conn.execute("INSERT INTO unrelated VALUES ('keep this data')")
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    with pytest.raises(ValueError, match="provenance"):
        Newsroom(path, "world-a")
    assert hashlib.sha256(path.read_bytes()).hexdigest() == digest
    with closing(sqlite3.connect(path)) as conn:
        assert conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall() == [
            ("unrelated",)
        ]
        assert conn.execute("SELECT value FROM unrelated").fetchone()[0] == "keep this data"


def test_history_index_is_rejected_without_modifying_its_tables_or_file(tmp_path):
    from aurora_history.store import Store

    path = tmp_path / "history.sqlite"
    with closing(Store(path).connect()) as conn:
        tables = conn.execute("SELECT name, sql FROM sqlite_master ORDER BY name").fetchall()
        tables = [tuple(row) for row in tables]
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    with pytest.raises(ValueError, match="provenance"):
        Newsroom(path, "world-a")
    assert hashlib.sha256(path.read_bytes()).hexdigest() == digest
    with closing(sqlite3.connect(path)) as conn:
        assert (
            conn.execute("SELECT name, sql FROM sqlite_master ORDER BY name").fetchall() == tables
        )


@pytest.mark.parametrize("provenance", [None, "{}", '{"world":"other","fixture":false,"schema":1}'])
def test_missing_partial_or_mismatched_provenance_rejects_before_schema_writes(
    tmp_path, provenance
):
    path = tmp_path / "partial.sqlite"
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("CREATE TABLE newsroom_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        if provenance is not None:
            conn.execute("INSERT INTO newsroom_meta VALUES ('provenance', ?)", (provenance,))
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    with pytest.raises(ValueError, match="provenance"):
        Newsroom(path, "world-a")
    assert hashlib.sha256(path.read_bytes()).hexdigest() == digest
    with closing(sqlite3.connect(path)) as conn:
        assert conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall() == [
            ("newsroom_meta",)
        ]


def test_zero_byte_state_file_can_initialize_and_non_sqlite_file_remains_unchanged(tmp_path):
    empty = tmp_path / "empty.sqlite"
    empty.touch()
    assert Newsroom(empty, "world-a").snapshot()["edition"] == 0
    unrelated = tmp_path / "document.txt"
    unrelated.write_bytes(b"Unrelated file contents must remain untouched.")
    before = unrelated.read_bytes()
    with pytest.raises(ValueError, match="provenance"):
        Newsroom(unrelated, "world-a")
    assert unrelated.read_bytes() == before


def test_ingest_is_idempotent_and_checkpoints_commit_atomically(newsroom):
    assert newsroom.ingest([source()], health={"cursor": 4})["added"] == []
    assert len(newsroom.candidates()) == 1
    conflict = source(text="A changed claim.")
    with pytest.raises(ValueError, match="immutable"):
        newsroom.ingest([source("new", key="different"), conflict], health={"cursor": 99})
    assert newsroom.source("new") is None
    assert newsroom.snapshot()["health"] == {"cursor": 4}
    assert newsroom.source("evidence-1")["text"] == source()["text"]


def test_new_revision_preserves_source_and_deduplicates_logical_candidate(newsroom):
    old = newsroom.source("evidence-1")
    refreshed = source(
        "evidence-2", revision=2, reader_href="/history?host=1&entry=record-key-1&rev=2"
    )
    result = newsroom.ingest([refreshed])
    assert result["added"] == ["evidence-2"]
    assert result["candidates"] == 0
    assert newsroom.source("evidence-1") == old
    candidate = newsroom.candidates()[0]
    assert candidate["id"] == "evidence-1"
    assert candidate["source_ids"] == ["evidence-2"]
    newsroom.apply([publish(source_ids=["evidence-1"])])
    assert newsroom.candidates("covered")[0]["source_ids"] == ["evidence-2"]
    newsroom.ingest([source("evidence-3", revision=3)])
    assert len(newsroom.candidates()) == 1
    assert newsroom.candidates()[0]["status"] == "covered"
    assert newsroom.story("counter")["source_ids"] == ["evidence-1"]


def test_outputs_survive_disappearance_and_keep_unverified_attribution(newsroom):
    output = source(
        "output-1",
        kind="output",
        host=None,
        revision=None,
        key=None,
        observed_at=None,
        reader_href=None,
        attribution="Shared agent publication; author unverified",
    )
    newsroom.ingest([output])
    newsroom.apply([publish(source_ids=["output-1"])])
    newsroom.ingest([], health={"outputs": {"status": "unavailable"}})
    assert len(newsroom.outputs()) == 1
    assert newsroom.outputs()[0]["host"] is None
    citation = newsroom.story("counter")["sources"][0]
    assert citation["attribution"] == output["attribution"]
    assert citation["href"] == "/sources/output-1"
    assert citation["host"] is None
    assert newsroom.outputs()[0]["text"] == output["text"]
    newsroom.ingest([output | {"id": "output-2", "text": "An amended publication."}])
    assert len(newsroom.outputs()) == 2
    assert len(newsroom.candidates("new")) == 2


def test_story_versions_and_whole_editions_are_immutable(newsroom):
    newsroom.ingest([source("evidence-2", key="record-key-2")])
    first = newsroom.apply(
        [publish(), publish("handover", ["evidence-2"], "brief")], expected_edition=0
    )
    first_manifest = newsroom.edition(1)
    first_story = newsroom.story("counter")["versions"][0]
    second = newsroom.apply(
        [
            {
                "action": "update",
                "slug": "counter",
                "source_ids": ["evidence-1"],
                "headline": "The recorded counter result is text",
            }
        ],
        expected_edition=1,
    )
    assert second["stories"][1] == first["stories"][1]
    assert newsroom.edition(1) == first_manifest
    assert newsroom.story("counter")["versions"][0] == first_story
    newsroom.apply([{"action": "promote", "slug": "handover", "source_ids": ["evidence-2"]}])
    assert newsroom.story("handover")["kind"] == "lead"
    newsroom.apply(
        [
            {
                "action": "correct",
                "slug": "counter",
                "source_ids": ["evidence-1"],
                "correction": "The response describes this one sample only.",
            }
        ]
    )
    newsroom.apply([{"action": "retire", "slug": "handover", "source_ids": ["evidence-2"]}])
    assert newsroom.story("handover")["status"] == "archived"
    assert [version["action"] for version in newsroom.story("handover")["versions"]] == [
        "publish",
        "promote",
        "retire",
    ]
    assert newsroom.story("counter")["published_at"] == first_story["published_at"]
    assert [edition["edition"] for edition in newsroom.editions()] == [5, 4, 3, 2, 1]
    assert Newsroom(newsroom.path, "world-a").snapshot() == newsroom.snapshot()


def test_watch_and_dismiss_states_are_durable_without_fake_editions(newsroom):
    newsroom.apply(
        [{"action": "watch", "candidate_ids": ["evidence-1"], "reason": "Await more evidence"}]
    )
    assert newsroom.snapshot()["edition"] == 0
    assert newsroom.candidate_packet()["candidates"][0]["status"] == "watchlist"
    newsroom.ingest([source("new", key="new-record")])
    assert newsroom.candidate_packet(limit=1)["candidates"][0]["id"] == "evidence-1"
    newsroom.apply([{"action": "dismiss", "candidate_ids": ["evidence-1"]}])
    reopened = Newsroom(newsroom.path, "world-a")
    assert reopened.candidates("dismissed")[0]["id"] == "evidence-1"
    assert reopened.candidate_packet()["candidates"][0]["id"] == "new"


def test_stale_candidate_packet_cannot_overwrite_operator_decision(newsroom):
    packet = newsroom.candidate_packet()
    assert packet["state_version"] == 0
    newsroom.apply(
        [{"action": "dismiss", "candidate_ids": ["evidence-1"]}],
        expected_edition=0,
        expected_state_version=0,
    )
    assert newsroom.snapshot()["edition"] == 0
    assert newsroom.snapshot()["state_version"] == 1
    with pytest.raises(EditionConflict, match="candidate state"):
        newsroom.apply(
            [{"action": "watch", "candidate_ids": ["evidence-1"]}],
            expected_edition=packet["edition"],
            expected_state_version=packet["state_version"],
        )
    assert newsroom.candidates()[0]["status"] == "dismissed"
    assert Newsroom(newsroom.path, "world-a").snapshot()["state_version"] == 1


def test_quiet_and_unchanged_candidate_batches_preserve_state_version(newsroom):
    newsroom.apply([])
    assert newsroom.snapshot()["state_version"] == 0
    decisions = [{"action": "watch", "candidate_ids": ["evidence-1"]}]
    newsroom.apply(decisions)
    newsroom.apply(decisions, expected_state_version=1)
    assert newsroom.snapshot()["state_version"] == 1
    newsroom.apply([publish()], expected_state_version=1)
    assert newsroom.edition(1)["state_version"] == 2


def test_reserved_quiet_and_failed_cycles_rotate_new_and_watchlisted_evidence(newsroom):
    newsroom.ingest([source(f"entry-{n}", key=f"key-{n}") for n in range(5)])
    newsroom.apply([{"action": "watch", "candidate_ids": ["evidence-1"]}])
    before = newsroom.candidate_packet(limit=2)
    first_ids = [candidate["id"] for candidate in before["candidates"]]
    assert first_ids == ["evidence-1", "entry-0"]
    token = newsroom.reserve_attempt(1_000, 10, candidate_ids=first_ids)
    assert token
    newsroom.apply([], expected_state_version=before["state_version"])
    newsroom.finish_attempt(token, now=1_001)
    next_ids = [candidate["id"] for candidate in newsroom.candidate_packet(limit=2)["candidates"]]
    assert next_ids == ["entry-1", "entry-2"]
    token = newsroom.reserve_attempt(1_002, 10, candidate_ids=next_ids)
    newsroom.finish_attempt(token, error="editorial cycle failed", now=1_003)
    room = Newsroom(newsroom.path, "world-a")
    later_ids = [candidate["id"] for candidate in room.candidate_packet(limit=2)["candidates"]]
    assert later_ids == ["entry-3", "entry-4"]
    room.ingest([source("late", key="late-key")])
    token = room.reserve_attempt(1_004, 10, candidate_ids=later_ids)
    room.finish_attempt(token, now=1_005)
    assert room.candidate_packet(limit=1)["candidates"][0]["id"] == "evidence-1"
    assert room.snapshot()["edition"] == 0
    assert room.snapshot()["state_version"] == 1


def test_deferred_budget_and_reads_do_not_rotate_candidate_selection(newsroom):
    newsroom.ingest([source("other", key="other-key")])
    before = newsroom.candidate_packet(limit=1)
    assert newsroom.reserve_attempt(1_000, 0, candidate_ids=["evidence-1"]) is None
    assert newsroom.candidate_packet(limit=1) == before
    token = newsroom.reserve_attempt(1_000, 1, candidate_ids=["evidence-1"])
    selected = newsroom.candidate_packet(limit=1)
    assert selected["candidates"][0]["id"] == "other"
    assert newsroom.reserve_attempt(1_001, 1, candidate_ids=["other"]) is None
    assert newsroom.candidate_packet(limit=1) == selected
    assert token


def test_recent_packet_shares_capacity_with_rotating_backlog_without_dropping_evidence(newsroom):
    newsroom.ingest(
        [
            source(f"old-{n}", key=f"old-key-{n}", observed_at=f"2026-10-05T12:00:{n:02d}Z")
            for n in range(20)
        ]
        + [
            source(f"recent-{n}", key=f"recent-key-{n}", observed_at=f"2026-10-05T14:00:{n:02d}Z")
            for n in range(8)
        ]
    )
    before = newsroom.snapshot()
    packets = []
    for cycle in range(3):
        packet = newsroom.candidate_packet(limit=4, recent=True)
        packets.append(packet)
        identifiers = [candidate["id"] for candidate in packet["candidates"]]
        assert sum(identifier.startswith("recent-") for identifier in identifiers) == 2
        assert any(
            identifier.startswith("old-") or identifier == "evidence-1"
            for identifier in identifiers
        )
        assert len(set(identifiers)) == 4
        assert {item["id"] for item in packet["sources"]} == set(identifiers)
        token = newsroom.reserve_attempt(1000 + cycle * 2, 10, candidate_ids=identifiers)
        newsroom.finish_attempt(token, now=1001 + cycle * 2)
    considered = [candidate["id"] for packet in packets for candidate in packet["candidates"]]
    assert len(considered) == len(set(considered))
    assert newsroom.snapshot() == before
    assert len(newsroom.candidates()) == 29


def test_recent_packet_read_does_not_rotate_and_keeps_watchlist_eligible(newsroom):
    newsroom.ingest(
        [source(f"old-{n}", key=f"old-key-{n}") for n in range(12)]
        + [source("latest", key="latest-key", observed_at="2026-10-05T15:00:00Z")]
    )
    newsroom.apply([{"action": "watch", "candidate_ids": ["latest"], "reason": "Needs context"}])
    first = newsroom.candidate_packet(limit=4, recent=True)
    assert any(candidate["id"] == "latest" for candidate in first["candidates"])
    assert newsroom.candidate_packet(limit=4, recent=True) == first


def test_single_candidate_fallback_keeps_backlog_fairness(newsroom):
    newsroom.ingest([source("latest", key="latest-key", observed_at="2026-10-05T15:00:00Z")])
    packet = newsroom.candidate_packet(limit=1, recent=True)
    assert packet["candidates"][0]["id"] == "evidence-1"


def test_concurrent_candidate_decisions_use_state_compare_and_swap(newsroom):
    second = Newsroom(newsroom.path, "world-a")

    def attempt(room):
        try:
            room.apply(
                [{"action": "watch", "candidate_ids": ["evidence-1"]}],
                expected_state_version=0,
            )
            return "accepted"
        except EditionConflict:
            return "conflict"

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(attempt, [newsroom, second]))
    assert sorted(results) == ["accepted", "conflict"]
    assert newsroom.snapshot()["state_version"] == 1


def test_source_adapter_snapshots_ingest_without_synthetic_production_seed(tmp_path):
    from aurora_history.fixtures import build_fixture
    from aurora_history.indexer import Indexer
    from aurora_history.sources import DirectorySource
    from aurora_history.store import Store
    from aurora_public.sources import collect_history, collect_outputs

    fixture = build_fixture(tmp_path / "fixture")
    history = Store(tmp_path / "history.sqlite")
    indexer = Indexer(
        history, DirectorySource(fixture.transcripts, fixture.telemetry), tmp_path / "segments"
    )
    assert indexer.cycle()["error"] is None
    recording = collect_history(history.path, "world-a", 1)
    assert recording["status"] == "ok"
    blog = tmp_path / "blog"
    blog.mkdir()
    (blog / "notes.md").write_text("# Notes\n\nAn unverified shared publication.")
    output = collect_outputs(blog, "world-a")
    room = Newsroom(tmp_path / "newsroom.sqlite", "world-a")
    room.ingest(recording["sources"] + output["sources"], health={"cursor": recording["cursor"]})
    assert len(room.sources()) == len(recording["sources"]) + 1
    assert room.outputs()[0]["attribution"] == "Shared agent publication; author unverified"
    assert room.snapshot()["stories"] == []
    assert room.snapshot()["health"]["cursor"] == recording["cursor"]


@pytest.mark.parametrize(
    "changes",
    [
        {"action": "invent"},
        {"slug": "../escape"},
        {"headline": "x" * 241},
        {"standfirst": ""},
        {"body": "paragraph"},
        {"body": ["x" * 8_001]},
        {"kind": "report"},
        {"source_ids": ["absent"]},
        {"source_ids": []},
        {"source_ids": ["evidence-1", "evidence-1"]},
        {"sources": [{"href": "invented"}]},
        {"fixture": True},
        {"topic": ""},
        {"correction": "wrong action"},
        {"candidate_ids": None},
        {"candidate_ids": False},
    ],
)
def test_rejects_invalid_writer_schema_without_partial_publication(newsroom, changes):
    before = newsroom.snapshot()
    with pytest.raises(ValueError):
        newsroom.apply([publish() | changes])
    assert newsroom.snapshot() == before
    assert newsroom.editions() == []
    assert newsroom.story("counter") is None
    assert newsroom.candidates()[0]["status"] == "new"


def test_rejects_source_world_drift_and_unsafe_reader_links(newsroom):
    for changes in [
        {"world": "different"},
        {"reader_href": "https://external.invalid"},
        {"reader_href": "//external.invalid"},
        {"reader_href": "/\\external.invalid"},
        {"reader_href": "/history\n"},
        {"truncated": "false"},
        {"fixture": 0},
    ]:
        with pytest.raises(ValueError):
            newsroom.ingest([source("other") | changes])
    assert len(newsroom.sources()) == 1


def test_final_layout_validates_batch_atomically(newsroom):
    with pytest.raises(ValueError, match="leads"):
        newsroom.apply([publish(kind="brief")])
    assert newsroom.editions() == []
    newsroom.apply([publish(), publish("second", kind="lead")])
    before = newsroom.snapshot()
    with pytest.raises(ValueError, match="leads"):
        newsroom.apply([publish("third", kind="lead")])
    assert newsroom.snapshot() == before
    with pytest.raises(ValueError, match="eight"):
        newsroom.apply([publish(f"brief-{n}", kind="brief") for n in range(7)])
    assert newsroom.snapshot() == before
    newsroom.apply(
        [
            {"action": "retire", "slug": slug, "source_ids": ["evidence-1"]}
            for slug in ["counter", "second"]
        ]
    )
    assert newsroom.snapshot()["stories"] == []


def test_correction_requires_notice_and_evidence(newsroom):
    newsroom.apply([publish()])
    before = newsroom.snapshot()
    for decision in [
        {"action": "correct", "slug": "counter", "source_ids": ["evidence-1"]},
        {"action": "correct", "slug": "counter", "correction": "A notice."},
    ]:
        with pytest.raises(ValueError):
            newsroom.apply([decision])
    assert newsroom.snapshot() == before


@pytest.mark.parametrize("kind_fields", [{}, {"kind": "lead"}])
def test_promote_validates_stored_brief_then_accepts_explicit_lead(newsroom, kind_fields):
    newsroom.apply([publish(), publish("brief-story", kind="brief")])
    newsroom.apply(
        [{"action": "promote", "slug": "brief-story", "source_ids": ["evidence-1"]} | kind_fields]
    )
    story = newsroom.story("brief-story")
    assert story["kind"] == "lead"
    assert story["versions"][0]["kind"] == "brief"
    assert story["versions"][1]["action"] == "promote"
    before = newsroom.snapshot()
    with pytest.raises(ValueError, match="only a brief"):
        newsroom.apply([{"action": "promote", "slug": "brief-story", "source_ids": ["evidence-1"]}])
    assert newsroom.snapshot() == before


def test_promote_cannot_request_brief_kind(newsroom):
    newsroom.apply([publish(), publish("brief-story", kind="brief")])
    before = newsroom.snapshot()
    with pytest.raises(ValueError, match="promotion kind"):
        newsroom.apply(
            [
                {
                    "action": "promote",
                    "slug": "brief-story",
                    "source_ids": ["evidence-1"],
                    "kind": "brief",
                }
            ]
        )
    assert newsroom.snapshot() == before


@pytest.mark.parametrize(
    "changes",
    [
        {"body": ["x" * 8_001]},
        {"body": ["paragraph"] * 17},
        {"body": ["x" * 8_000] * 4 + ["x"]},
        {"slug": "trailing-"},
    ],
)
def test_store_enforces_shared_writer_bounds(newsroom, changes):
    with pytest.raises(ValueError):
        newsroom.apply([publish() | changes])
    assert newsroom.editions() == []


def test_store_accepts_exact_writer_body_and_text_bounds(newsroom):
    newsroom.apply(
        [
            publish(
                headline="h" * 240,
                standfirst="s" * 1_000,
                topic="t" * 80,
                body=["p" * 8_000] * 4,
            )
        ]
    )
    assert sum(len(paragraph) for paragraph in newsroom.story("counter")["body"]) == 32_000


def test_invalid_later_decision_rolls_back_story_versions_candidates_and_edition(newsroom):
    newsroom.ingest([source("other", key="another")])
    with pytest.raises(ValueError):
        newsroom.apply([publish(), {"action": "watch", "candidate_ids": ["other", "absent"]}])
    assert newsroom.editions() == []
    assert newsroom.story("counter") is None
    assert [candidate["status"] for candidate in newsroom.candidates()] == ["new", "new"]


def test_concurrent_publication_uses_edition_compare_and_swap(newsroom):
    second = Newsroom(newsroom.path, "world-a")

    def attempt(room):
        try:
            return room.apply([publish()], expected_edition=0)["edition"]
        except EditionConflict:
            return "conflict"

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(attempt, [newsroom, second]))
    assert results.count(1) == results.count("conflict") == 1
    assert len(newsroom.story("counter")["versions"]) == 1


def test_budget_reserves_before_attempt_counts_crashes_and_rolls_at_utc_midnight(newsroom):
    now = 1_000.0
    token = newsroom.reserve_attempt(now, 2, lease_seconds=10, owner="one")
    assert token
    reopened = Newsroom(newsroom.path, "world-a")
    assert reopened.reserve_attempt(now + 1, 2, lease_seconds=10, owner="two") is None
    retry = reopened.reserve_attempt(now + 11, 2, lease_seconds=10)
    assert retry
    assert reopened.finish_attempt(retry, error="provider unavailable", now=now + 12)
    assert reopened.finish_attempt(retry, now=now + 13) is False
    assert reopened.reserve_attempt(now + 22, 2) is None
    assert len(reopened.attempts()) == 2
    assert any(attempt["error"] == "provider unavailable" for attempt in reopened.attempts())
    assert reopened.reserve_attempt(86_401, 2)
    assert reopened.reserve_attempt(86_402, 0) is None


def test_only_one_concurrent_lease_can_reserve(newsroom):
    second = Newsroom(newsroom.path, "world-a")
    with ThreadPoolExecutor(max_workers=2) as pool:
        tokens = list(pool.map(lambda room: room.reserve_attempt(1_000, 10), [newsroom, second]))
    assert sum(token is not None for token in tokens) == 1
    assert len(newsroom.attempts()) == 1


def test_packet_keeps_current_story_evidence_when_candidates_are_covered(newsroom):
    newsroom.apply([publish()])
    packet = newsroom.candidate_packet()
    assert packet["candidates"] == []
    assert packet["sources"][0]["id"] == "evidence-1"
    assert packet["stories"][0]["sources"][0]["href"] == "/sources/evidence-1"


def test_all_public_reads_are_readonly_without_network_models_or_environment(newsroom, monkeypatch):
    newsroom.apply([publish()])
    original = newsroom._connection

    @contextmanager
    def readonly():
        with original() as conn:
            conn.execute("PRAGMA query_only=ON")
            yield conn

    def forbidden(*args, **kwargs):
        raise AssertionError("read attempted network or environment")

    monkeypatch.setattr(newsroom, "_connection", readonly)
    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setattr(socket.socket, "connect", forbidden)
    monkeypatch.setattr(urllib.request, "urlopen", forbidden)
    monkeypatch.setattr(os, "getenv", forbidden)
    assert newsroom.snapshot()["edition"] == 1
    assert newsroom.story("counter")["versions"]
    assert newsroom.source("evidence-1")
    assert newsroom.candidates()
    assert newsroom.candidate_packet()
    assert newsroom.edition(1)
    assert newsroom.editions()
    assert newsroom.sources()
    assert newsroom.outputs() == newsroom.attempts() == []
    with closing(sqlite3.connect(newsroom.path)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM newsroom_attempts").fetchone()[0] == 0
