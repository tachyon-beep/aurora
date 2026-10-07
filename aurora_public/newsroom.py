"""Durable, evidence-backed editorial state with no ingestion or generation on reads."""

import datetime
import hashlib
import json
import math
import re
import sqlite3
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

MAX_ACTIVE = 8
MAX_SOURCES = 12
MAX_DECISIONS = 50
MAX_CANDIDATE_DECISION_IDS = 50
MAX_STORY_SLUG_CHARS = 80
STORY_TEXT_LIMITS = {"headline": 240, "standfirst": 1_000, "topic": 80}
MAX_BODY_PARAGRAPHS = 16
MAX_PARAGRAPH_CHARS = 8_000
MAX_BODY_CHARS = 32_000
MAX_CORRECTION_CHARS = 2_000
MAX_REASON_CHARS = 1_000
_SLUG = re.compile(rf"[a-z0-9](?:[a-z0-9-]{{0,{MAX_STORY_SLUG_CHARS - 2}}}[a-z0-9])?\Z")
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,159}\Z")
_STORY_FIELDS = {"headline", "standfirst", "body", "topic", "kind"}
_ACTIONS = {"publish", "update", "promote", "retire", "correct", "watch", "dismiss"}
_SCHEMA = """
CREATE TABLE IF NOT EXISTS newsroom_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS newsroom_sources (
    id TEXT PRIMARY KEY, logical TEXT NOT NULL, document TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS newsroom_candidates (
    id TEXT PRIMARY KEY, logical TEXT NOT NULL UNIQUE,
    source_id TEXT NOT NULL REFERENCES newsroom_sources(id),
    status TEXT NOT NULL CHECK(status IN ('new', 'watchlist', 'covered', 'dismissed')),
    reason TEXT, selection_order INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS newsroom_editions (
    edition INTEGER PRIMARY KEY, published_at TEXT NOT NULL, document TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS newsroom_stories (slug TEXT PRIMARY KEY, document TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS newsroom_versions (
    slug TEXT NOT NULL REFERENCES newsroom_stories(slug), version INTEGER NOT NULL,
    edition INTEGER NOT NULL REFERENCES newsroom_editions(edition), document TEXT NOT NULL,
    PRIMARY KEY(slug, version)
);
CREATE TABLE IF NOT EXISTS newsroom_attempts (
    token TEXT PRIMARY KEY, day TEXT NOT NULL, owner TEXT NOT NULL,
    started_at REAL NOT NULL, lease_until REAL NOT NULL, finished_at REAL, error TEXT
);
CREATE INDEX IF NOT EXISTS newsroom_attempt_day ON newsroom_attempts(day);
"""


class EditionConflict(ValueError):
    """The writer's input edition has been superseded."""


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)


def _text(value, name, limit, empty=False):
    if not isinstance(value, str) or len(value) > limit or (not empty and not value.strip()):
        raise ValueError(f"{name} must be bounded text (maximum {limit} characters)")
    if "\x00" in value:
        raise ValueError(f"{name} contains a null character")
    return value


def _ids(value, name, maximum=MAX_SOURCES):
    if not isinstance(value, list) or not 1 <= len(value) <= maximum:
        raise ValueError(f"{name} must contain 1 to {maximum} IDs")
    if any(not isinstance(item, str) or not _ID.fullmatch(item) for item in value):
        raise ValueError(f"invalid {name}")
    if len(set(value)) != len(value):
        raise ValueError(f"duplicate {name}")
    return value


def _clock(now=None):
    value = time.time() if now is None else now
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError("now must be a finite UTC epoch")
    return float(value)


def _stamp(now=None):
    return (
        datetime.datetime.fromtimestamp(_clock(now), datetime.timezone.utc)
        .isoformat()
        .replace("+00:00", "Z")
    )


class Newsroom:
    """One world's empty-at-start newsroom. World and fixture provenance cannot change."""

    def __init__(self, path: str | Path, world: str, fixture: bool = False):
        _text(world, "world", 128)
        if type(fixture) is not bool:
            raise ValueError("fixture must be boolean")
        self.path, self.world, self.fixture = Path(path), world, fixture
        expected = {"world": world, "fixture": fixture, "schema": 1}
        if self.path.exists() and self.path.stat().st_size:
            with self._existing_connection() as conn:
                self._verify_provenance(conn, expected)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connection() as conn:
            with conn:
                conn.execute("BEGIN IMMEDIATE")
                self._verify_provenance(conn, expected, allow_empty=True)
                for statement in _SCHEMA.split(";"):
                    if statement.strip():
                        conn.execute(statement)
                provenance = self._meta(conn, "provenance")
                if provenance is None:
                    self._set_meta(conn, "provenance", expected)
                if self._meta(conn, "health") is None:
                    self._set_meta(conn, "health", {})
                if self._meta(conn, "state_version") is None:
                    self._set_meta(conn, "state_version", 0)
                columns = {row[1] for row in conn.execute("PRAGMA table_info(newsroom_candidates)")}
                if "selection_order" not in columns:
                    conn.execute(
                        "ALTER TABLE newsroom_candidates ADD COLUMN "
                        "selection_order INTEGER NOT NULL DEFAULT 0"
                    )
                if self._meta(conn, "selection_order") is None:
                    maximum = conn.execute(
                        "SELECT COALESCE(MAX(selection_order), 0) FROM newsroom_candidates"
                    ).fetchone()[0]
                    self._set_meta(conn, "selection_order", maximum)

    @contextmanager
    def _existing_connection(self):
        try:
            conn = sqlite3.connect(self.path.absolute().as_uri() + "?mode=ro", uri=True, timeout=30)
        except sqlite3.Error:
            raise ValueError("existing file has no readable newsroom provenance") from None
        try:
            conn.execute("PRAGMA query_only=ON")
            yield conn
        finally:
            conn.close()

    def _verify_provenance(self, conn, expected, allow_empty=False):
        try:
            tables = {
                row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
            }
            if allow_empty and not tables:
                return
            if "newsroom_meta" not in tables:
                raise ValueError("existing database has no newsroom provenance")
            row = conn.execute("SELECT value FROM newsroom_meta WHERE key='provenance'").fetchone()
            if row is None or _json(json.loads(row[0])) != _json(expected):
                raise ValueError("newsroom world, fixture provenance or schema mismatch")
        except (sqlite3.Error, TypeError, json.JSONDecodeError):
            raise ValueError("existing database has no readable newsroom provenance") from None

    @contextmanager
    def _connection(self):
        conn = sqlite3.connect(self.path, timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        try:
            yield conn
        finally:
            conn.close()

    @contextmanager
    def _read(self):
        with self._connection() as conn, conn:
            conn.execute("BEGIN")
            yield conn

    def _meta(self, conn, key):
        row = conn.execute("SELECT value FROM newsroom_meta WHERE key=?", (key,)).fetchone()
        return None if row is None else json.loads(row[0])

    def _set_meta(self, conn, key, value):
        conn.execute(
            "INSERT INTO newsroom_meta VALUES (?, ?) ON CONFLICT(key) "
            "DO UPDATE SET value=excluded.value",
            (key, _json(value)),
        )

    def _next_selection(self, conn):
        value = self._meta(conn, "selection_order") + 1
        self._set_meta(conn, "selection_order", value)
        return value

    def _source_document(self, source):
        if not isinstance(source, dict):
            raise ValueError("source must be an object")
        fields = {
            "id",
            "kind",
            "world",
            "host",
            "revision",
            "key",
            "title",
            "text",
            "observed_at",
            "attribution",
            "truncated",
            "reader_href",
            "metadata",
            "fixture",
        }
        if set(source) - fields:
            raise ValueError("unknown source fields")
        source = dict(source)
        if not isinstance(source.get("id"), str) or not _ID.fullmatch(source["id"]):
            raise ValueError("invalid source id")
        if source.get("kind") not in {"history", "output"}:
            raise ValueError("invalid source kind")
        if source.get("world") != self.world or (
            "fixture" in source
            and (type(source["fixture"]) is not bool or source["fixture"] != self.fixture)
        ):
            raise ValueError("source world or fixture mismatch")
        source["fixture"] = self.fixture
        for name, limit in (("title", 500), ("text", 65_536), ("attribution", 1_000)):
            _text(source.get(name), name, limit, empty=name == "text")
        if source.get("observed_at") is not None:
            _text(source["observed_at"], "observed_at", 100)
        if type(source.get("truncated")) is not bool:
            raise ValueError("truncated must be boolean")
        href = source.get("reader_href")
        if href is not None:
            _text(href, "reader_href", 2_000)
            if (
                not href.startswith("/")
                or href.startswith("//")
                or "\\" in href
                or any(ord(char) < 32 or ord(char) == 127 for char in href)
            ):
                raise ValueError("reader_href must be a local absolute path")
        if not isinstance(source.get("metadata"), dict) or len(_json(source["metadata"])) > 8_000:
            raise ValueError("source metadata must be a bounded object")
        host, revision, key = source.get("host"), source.get("revision"), source.get("key")
        if source["kind"] == "history":
            if type(host) is not int or host < 1 or type(revision) is not int or revision < 1:
                raise ValueError("history source requires positive host and revision")
            _text(key, "key", 160)
            logical = _json([self.world, "history", host, key])
        else:
            if host is not None and (type(host) is not int or host < 1):
                raise ValueError("output host must be positive or unattributed")
            logical = _json([self.world, "output", source["id"]])
        return source, hashlib.sha256(logical.encode()).hexdigest()

    def ingest(self, sources, health=None) -> dict:
        """Atomically save immutable snapshots, logical novelty and reader checkpoints."""
        if not isinstance(sources, list) or len(sources) > 1_000:
            raise ValueError("sources must be a bounded list")
        documents = [self._source_document(source) for source in sources]
        if health is not None and (not isinstance(health, dict) or len(_json(health)) > 64_000):
            raise ValueError("health must be a bounded object")
        added, candidates = [], 0
        with self._connection() as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            for source, logical in documents:
                document = _json(source)
                old = conn.execute(
                    "SELECT document FROM newsroom_sources WHERE id=?", (source["id"],)
                ).fetchone()
                if old is not None:
                    if old[0] != document:
                        raise ValueError("immutable source id reused with different evidence")
                    continue
                conn.execute(
                    "INSERT INTO newsroom_sources VALUES (?, ?, ?)",
                    (source["id"], logical, document),
                )
                added.append(source["id"])
                candidate = conn.execute(
                    "SELECT id FROM newsroom_candidates WHERE logical=?", (logical,)
                ).fetchone()
                if candidate is None:
                    conn.execute(
                        "INSERT INTO newsroom_candidates "
                        "(id, logical, source_id, status, reason, selection_order) "
                        "VALUES (?, ?, ?, 'new', NULL, ?)",
                        (source["id"], logical, source["id"], self._next_selection(conn)),
                    )
                    candidates += 1
                else:
                    conn.execute(
                        "UPDATE newsroom_candidates SET source_id=? WHERE logical=?",
                        (source["id"], logical),
                    )
            if health is not None:
                self._set_meta(conn, "health", health)
            return {"added": added, "candidates": candidates, "health": self._meta(conn, "health")}

    def _snapshot(self, conn):
        row = conn.execute(
            "SELECT * FROM newsroom_editions ORDER BY edition DESC LIMIT 1"
        ).fetchone()
        stories = [
            json.loads(row[0])
            for row in conn.execute("SELECT document FROM newsroom_stories ORDER BY slug")
        ]
        health = self._meta(conn, "health")
        has_sources = conn.execute("SELECT 1 FROM newsroom_sources LIMIT 1").fetchone() is not None
        return {
            "edition": row["edition"] if row else 0,
            "published_at": row["published_at"] if row else None,
            "stories": [story for story in stories if story["status"] == "active"],
            "archive": [story for story in stories if story["status"] == "archived"],
            "fixture": self.fixture,
            "world": self.world,
            "health": health,
            "state_version": self._meta(conn, "state_version"),
            "label": "Fixture edition" if self.fixture else "Recorded edition",
            "status": health.get("status", "recorded" if has_sources else "waiting"),
        }

    def snapshot(self):
        with self._read() as conn:
            return self._snapshot(conn)

    def story(self, slug):
        with self._read() as conn:
            row = conn.execute(
                "SELECT document FROM newsroom_stories WHERE slug=?", (slug,)
            ).fetchone()
            if row is None:
                return None
            story = json.loads(row[0])
            story["versions"] = [
                json.loads(row[0])
                for row in conn.execute(
                    "SELECT document FROM newsroom_versions WHERE slug=? ORDER BY version", (slug,)
                )
            ]
            return story

    def _source(self, conn, source_id):
        row = conn.execute(
            "SELECT document FROM newsroom_sources WHERE id=?", (source_id,)
        ).fetchone()
        return None if row is None else json.loads(row[0]) | {"href": f"/sources/{source_id}"}

    def source(self, source_id):
        with self._read() as conn:
            return self._source(conn, source_id)

    def sources(self, kind=None, limit=50, offset=0):
        if kind not in {None, "history", "output"}:
            raise ValueError("unknown source kind")
        if type(limit) is not int or not 1 <= limit <= 100 or type(offset) is not int or offset < 0:
            raise ValueError("invalid source page")
        with self._read() as conn:
            rows = conn.execute(
                "SELECT id FROM newsroom_sources WHERE (? IS NULL OR json_extract(document, "
                "'$.kind')=?) ORDER BY rowid DESC LIMIT ? OFFSET ?",
                (kind, kind, limit, offset),
            )
            return [self._source(conn, row[0]) for row in rows]

    def outputs(self, limit=50, offset=0):
        return self.sources("output", limit, offset)

    def _candidates(self, conn, status=None, limit=100, recent=False):
        rows = conn.execute(
            "SELECT * FROM newsroom_candidates WHERE (? IS NULL OR status=? "
            "OR (?='pending' AND status IN ('new', 'watchlist'))) "
            "ORDER BY selection_order, rowid LIMIT ?",
            (status, status, status, limit),
        ).fetchall()
        if recent and limit > 1 and len(rows) == limit:
            fresh = conn.execute(
                "WITH pending AS ("
                "SELECT c.*, c.rowid AS position, "
                "julianday(json_extract(s.document, '$.observed_at')) AS observed "
                "FROM newsroom_candidates c JOIN newsroom_sources s ON s.id=c.source_id "
                "WHERE c.status IN ('new', 'watchlist')) "
                "SELECT * FROM pending WHERE observed >= "
                "(SELECT MAX(observed) FROM pending) - 15.0 / 1440 "
                "ORDER BY selection_order, position LIMIT ?",
                (limit // 2,),
            ).fetchall()
            selected = {row["id"] for row in fresh}
            older = [row for row in rows if row["id"] not in selected]
            rows = []
            for index in range(max(len(fresh), len(older))):
                if index < len(fresh):
                    rows.append(fresh[index])
                if index < len(older):
                    rows.append(older[index])
            rows = rows[:limit]
        return [
            {
                "id": row["id"],
                "source_ids": [row["source_id"]],
                "status": row["status"],
                "reason": row["reason"],
                "source": self._source(conn, row["source_id"]),
            }
            for row in rows
        ]

    def candidates(self, status=None, limit=100):
        if status not in {None, "new", "watchlist", "covered", "dismissed"}:
            raise ValueError("invalid candidate status")
        if type(limit) is not int or not 1 <= limit <= 1_000:
            raise ValueError("invalid candidate limit")
        with self._read() as conn:
            return self._candidates(conn, status, limit)

    def candidate_packet(self, limit=50, *, recent=False):
        """Share editorial capacity between recent evidence and the rotating backlog.

        Recent mode spends at most half the batch on the newest fifteen minutes of
        pending evidence. Reservation rotates both groups durably; reads do not.
        """
        if type(limit) is not int or not 1 <= limit <= 256:
            raise ValueError("invalid packet limit")
        if type(recent) is not bool:
            raise ValueError("recent must be boolean")
        with self._read() as conn:
            snapshot = self._snapshot(conn)
            candidates = self._candidates(conn, "pending", limit, recent=recent)
            sources = {candidate["source"]["id"]: candidate["source"] for candidate in candidates}
            for story in snapshot["stories"]:
                for source_id in story["source_ids"]:
                    sources.setdefault(source_id, self._source(conn, source_id))
            snapshot["archive"] = [
                {name: story[name] for name in ("slug", "version", "status")}
                for story in snapshot["archive"][-100:]
            ]
            return {**snapshot, "candidates": candidates, "sources": list(sources.values())}

    def edition(self, number):
        with self._read() as conn:
            row = conn.execute(
                "SELECT document FROM newsroom_editions WHERE edition=?", (number,)
            ).fetchone()
            return None if row is None else json.loads(row[0])

    def editions(self):
        with self._read() as conn:
            return [
                {"edition": row[0], "published_at": row[1]}
                for row in conn.execute(
                    "SELECT edition, published_at FROM newsroom_editions ORDER BY edition DESC"
                )
            ]

    def _decision(self, conn, decision, edition, stamp):
        if not isinstance(decision, dict) or decision.get("action") not in _ACTIONS:
            raise ValueError("invalid editorial action")
        action = decision["action"]
        allowed = {"action", "candidate_ids", "source_ids", "reason"}
        if action not in {"watch", "dismiss"}:
            allowed |= {"slug", "correction"} | _STORY_FIELDS
        if set(decision) - allowed:
            raise ValueError("unknown decision fields")
        if "reason" in decision:
            _text(decision["reason"], "reason", MAX_REASON_CHARS)
        candidate_ids = decision.get("candidate_ids", [])
        if "candidate_ids" in decision and candidate_ids != []:
            _ids(candidate_ids, "candidate_ids", MAX_CANDIDATE_DECISION_IDS)
        if action in {"watch", "dismiss"}:
            candidate_ids = candidate_ids or _ids(
                decision.get("source_ids"), "source_ids", MAX_CANDIDATE_DECISION_IDS
            )
            return self._candidate_states(
                conn,
                candidate_ids,
                "watchlist" if action == "watch" else "dismissed",
                decision.get("reason"),
            )
        slug = decision.get("slug")
        if not isinstance(slug, str) or not _SLUG.fullmatch(slug):
            raise ValueError("invalid story slug")
        source_ids = _ids(decision.get("source_ids"), "source_ids")
        sources = [self._source(conn, source_id) for source_id in source_ids]
        if any(source is None for source in sources):
            raise ValueError("unknown source citation")
        old = conn.execute("SELECT document FROM newsroom_stories WHERE slug=?", (slug,)).fetchone()
        if action == "publish":
            if old is not None or not _STORY_FIELDS <= set(decision):
                raise ValueError("publish requires a new slug and complete story")
            story = {name: decision[name] for name in _STORY_FIELDS}
        else:
            if old is None:
                raise ValueError("cannot change an unknown story")
            story = json.loads(old[0])
            if story["status"] != "active" and action != "correct":
                raise ValueError("cannot change a retired story")
            if action == "promote" and story["kind"] != "brief":
                raise ValueError("only a brief can be promoted")
            story.update({name: decision[name] for name in _STORY_FIELDS if name in decision})
        for name, maximum in STORY_TEXT_LIMITS.items():
            _text(story.get(name), name, maximum)
        body = story.get("body")
        if not isinstance(body, list) or not 1 <= len(body) <= MAX_BODY_PARAGRAPHS:
            raise ValueError(f"body requires 1 to {MAX_BODY_PARAGRAPHS} paragraphs")
        for paragraph in body:
            _text(paragraph, "paragraph", MAX_PARAGRAPH_CHARS)
        if sum(map(len, body)) > MAX_BODY_CHARS or story.get("kind") not in {"lead", "brief"}:
            raise ValueError("invalid body size or story kind")
        if action == "promote":
            if "kind" in decision and decision["kind"] != "lead":
                raise ValueError("promotion kind must be lead")
            story["kind"] = "lead"
        if action == "correct":
            story["correction"] = _text(
                decision.get("correction"), "correction", MAX_CORRECTION_CHARS
            )
        elif "correction" in decision:
            raise ValueError("correction requires the correct action")
        story.update(
            slug=slug,
            status="archived" if action == "retire" else story.get("status", "active"),
            version=story.get("version", 0) + 1,
            edition=edition,
            action=action,
            published_at=story.get("published_at", stamp),
            updated_at=stamp,
            source_ids=source_ids,
            sources=[
                {
                    "id": source["id"],
                    "label": source["title"],
                    "href": source["href"],
                    "attribution": source["attribution"],
                    "host": source.get("host"),
                    "revision": source.get("revision"),
                    "reader_href": source.get("reader_href"),
                    "truncated": source["truncated"],
                    "kind": source["kind"],
                }
                for source in sources
            ],
            world=self.world,
            fixture=self.fixture,
        )
        document = _json(story)
        conn.execute(
            "INSERT INTO newsroom_stories VALUES (?, ?) ON CONFLICT(slug) "
            "DO UPDATE SET document=excluded.document",
            (slug, document),
        )
        conn.execute(
            "INSERT INTO newsroom_versions VALUES (?, ?, ?, ?)",
            (slug, story["version"], edition, document),
        )
        logicals = {
            row[0]
            for source_id in source_ids
            for row in conn.execute("SELECT logical FROM newsroom_sources WHERE id=?", (source_id,))
        }
        for candidate_id in candidate_ids:
            row = conn.execute(
                "SELECT logical FROM newsroom_candidates WHERE id=?", (candidate_id,)
            ).fetchone()
            if row is None or row[0] not in logicals:
                raise ValueError("covered candidate must match cited evidence")
        for logical in logicals:
            conn.execute(
                "UPDATE newsroom_candidates SET status='covered', reason=NULL WHERE logical=?",
                (logical,),
            )
        return True

    def _candidate_states(self, conn, ids, status, reason):
        changed = False
        for candidate_id in ids:
            row = conn.execute(
                "SELECT status, reason, id FROM newsroom_candidates WHERE id=?", (candidate_id,)
            ).fetchone()
            if row is None:
                row = conn.execute(
                    "SELECT c.status, c.reason, c.id FROM newsroom_candidates c "
                    "JOIN newsroom_sources s ON c.logical=s.logical WHERE s.id=?",
                    (candidate_id,),
                ).fetchone()
                if row is not None:
                    candidate_id = row["id"]
            if row is None or row["status"] == "covered":
                raise ValueError("unknown or already covered candidate")
            if row["status"] == status and row["reason"] == reason:
                continue
            conn.execute(
                "UPDATE newsroom_candidates SET status=?, reason=? WHERE id=?",
                (status, reason, candidate_id),
            )
            changed = True
        return changed

    def apply(self, decisions, expected_edition=None, expected_state_version=None):
        """Validate and commit writer decisions, immutable versions and edition manifest."""
        if not isinstance(decisions, list) or len(decisions) > MAX_DECISIONS:
            raise ValueError("decisions must be a bounded list")
        if expected_edition is not None and (
            type(expected_edition) is not int or expected_edition < 0
        ):
            raise ValueError("invalid expected edition")
        if expected_state_version is not None and (
            type(expected_state_version) is not int or expected_state_version < 0
        ):
            raise ValueError("invalid expected state version")
        slugs = [
            decision.get("slug")
            for decision in decisions
            if isinstance(decision, dict) and decision.get("action") not in {"watch", "dismiss"}
        ]
        if len(set(slug for slug in slugs if isinstance(slug, str))) != len(slugs):
            raise ValueError("duplicate or invalid story slugs")
        with self._connection() as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            before = self._snapshot(conn)
            previous = before["edition"]
            if expected_edition is not None and expected_edition != previous:
                raise EditionConflict("editorial edition changed before publication")
            if (
                expected_state_version is not None
                and expected_state_version != before["state_version"]
            ):
                raise EditionConflict("editorial candidate state changed before publication")
            if not decisions:
                return self._snapshot(conn)
            edition, stamp = previous + 1, _stamp()
            publishing = any(
                decision.get("action") not in {"watch", "dismiss"}
                for decision in decisions
                if isinstance(decision, dict)
            )
            if publishing:
                conn.execute("INSERT INTO newsroom_editions VALUES (?, ?, '{}')", (edition, stamp))
            changed = False
            for decision in decisions:
                changed = self._decision(conn, decision, edition, stamp) or changed
            if changed:
                self._set_meta(conn, "state_version", before["state_version"] + 1)
            snapshot = self._snapshot(conn)
            active = snapshot["stories"]
            leads = sum(story["kind"] == "lead" for story in active)
            if len(active) > MAX_ACTIVE or (active and not 1 <= leads <= 2):
                raise ValueError(
                    "active edition requires one or two leads and at most eight stories"
                )
            if publishing:
                conn.execute(
                    "UPDATE newsroom_editions SET document=? WHERE edition=?",
                    (_json(snapshot), edition),
                )
            return snapshot

    def reserve_attempt(
        self, now, max_daily, lease_seconds=300, owner="writer", candidate_ids=None
    ):
        """Reserve and rotate selected candidates atomically before a provider call.

        Expired/crashed reservations consume budget. Moving considered evidence to the
        queue tail lets quiet and failed cycles reach later new or watchlisted records.
        """
        now = _clock(now)
        if candidate_ids is not None and candidate_ids != []:
            _ids(candidate_ids, "candidate_ids", 256)
        if type(max_daily) is not int or max_daily < 0:
            raise ValueError("max_daily must be a nonnegative integer")
        if (
            isinstance(lease_seconds, bool)
            or not isinstance(lease_seconds, (int, float))
            or (not math.isfinite(lease_seconds) or not 1 <= lease_seconds <= 3_600)
        ):
            raise ValueError("lease_seconds must be between 1 and 3600")
        _text(owner, "owner", 160)
        day = _stamp(now)[:10]
        with self._connection() as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            active = conn.execute(
                "SELECT 1 FROM newsroom_attempts WHERE finished_at IS NULL "
                "AND lease_until>? LIMIT 1",
                (now,),
            ).fetchone()
            count = conn.execute(
                "SELECT COUNT(*) FROM newsroom_attempts WHERE day=?", (day,)
            ).fetchone()[0]
            if active or count >= max_daily:
                return None
            token = uuid.uuid4().hex
            conn.execute(
                "INSERT INTO newsroom_attempts VALUES (?, ?, ?, ?, ?, NULL, NULL)",
                (token, day, owner, now, now + lease_seconds),
            )
            for candidate_id in candidate_ids or []:
                row = conn.execute(
                    "SELECT status FROM newsroom_candidates WHERE id=?", (candidate_id,)
                ).fetchone()
                if row is None:
                    raise ValueError("unknown considered candidate")
                if row[0] in {"new", "watchlist"}:
                    conn.execute(
                        "UPDATE newsroom_candidates SET selection_order=? WHERE id=?",
                        (self._next_selection(conn), candidate_id),
                    )
            return token

    def finish_attempt(self, token, error=None, now=None):
        now = _clock(now)
        if error is not None:
            _text(error, "error", 2_000)
        with self._connection() as conn, conn:
            result = conn.execute(
                "UPDATE newsroom_attempts SET finished_at=?, error=? "
                "WHERE token=? AND finished_at IS NULL",
                (now, error, token),
            )
            return result.rowcount == 1

    def attempts(self, limit=100):
        if type(limit) is not int or not 1 <= limit <= 1_000:
            raise ValueError("invalid attempt limit")
        with self._read() as conn:
            return [
                dict(row)
                for row in conn.execute(
                    "SELECT * FROM newsroom_attempts ORDER BY started_at DESC LIMIT ?", (limit,)
                )
            ]
