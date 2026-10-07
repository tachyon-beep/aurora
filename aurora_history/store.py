"""The per-host history index: one SQLite database in WAL mode.

Every component reads and writes through its own connection, so the indexer thread and
the page's request threads never share one. The schema is the shared contract later
tasks query directly; columns are added only by a new schema version, and an index made
by an earlier version gains them when it is first opened.
"""

import json
import sqlite3
import threading
from pathlib import Path

SCHEMA_VERSION = 2
BUSY_TIMEOUT_SECONDS = 30.0

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS segments(name TEXT PRIMARY KEY, kind TEXT, size INTEGER, sha256 TEXT,
                                    head TEXT, present INTEGER, mismatch INTEGER DEFAULT 0,
                                    out_of_order INTEGER DEFAULT 0, ingested REAL, error TEXT);
CREATE TABLE IF NOT EXISTS entries(seq INTEGER PRIMARY KEY, sha TEXT NOT NULL, occ INTEGER NOT NULL,
                                   key TEXT NOT NULL UNIQUE, segment TEXT NOT NULL,
                                   line INTEGER NOT NULL, offset INTEGER NOT NULL,
                                   length INTEGER NOT NULL, timestamp TEXT, epoch REAL,
                                   stream TEXT NOT NULL, kind TEXT NOT NULL, model TEXT,
                                   status INTEGER, error TEXT, has_reply INTEGER NOT NULL,
                                   msg_count INTEGER, reasoning TEXT, output TEXT, usage TEXT,
                                   tools TEXT, prompt TEXT, input TEXT, input_counts TEXT);
CREATE INDEX IF NOT EXISTS entries_sha ON entries(sha);
CREATE TABLE IF NOT EXISTS calls(seq INTEGER NOT NULL, pos INTEGER NOT NULL, call_id TEXT,
                                 name TEXT NOT NULL, arguments TEXT NOT NULL,
                                 self_edit INTEGER NOT NULL, edit_kind TEXT, added INTEGER,
                                 removed INTEGER, prev_seq INTEGER, prev_pos INTEGER,
                                 result_seq INTEGER, result_msg INTEGER,
                                 result_state TEXT NOT NULL DEFAULT 'none',
                                 PRIMARY KEY(seq, pos));
CREATE INDEX IF NOT EXISTS calls_call_id ON calls(call_id);
CREATE VIRTUAL TABLE IF NOT EXISTS fts USING fts5(text, field UNINDEXED, seq UNINDEXED,
                                                  tokenize='unicode61');
CREATE TABLE IF NOT EXISTS tombstones(label TEXT PRIMARY KEY, mtime REAL, epoch REAL, size INTEGER,
                                      sha256 TEXT, text TEXT, ending_kind TEXT,
                                      present INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS manifests(hash TEXT PRIMARY KEY, body TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS revisions(id INTEGER PRIMARY KEY, created REAL, max_seq INTEGER,
                                     segments TEXT, tombstones TEXT);
CREATE TABLE IF NOT EXISTS lives(rev INTEGER, ix INTEGER, identity TEXT, ordinal INTEGER,
                                 start_label TEXT, end_label TEXT, began REAL, ended REAL,
                                 ending_kind TEXT, inexact INTEGER, first_seq INTEGER,
                                 last_seq INTEGER, first_epoch REAL, last_epoch REAL,
                                 turns INTEGER, subcalls INTEGER, stream_requests INTEGER,
                                 errors INTEGER, self_edits INTEGER, digest TEXT,
                                 PRIMARY KEY(rev, ix));
CREATE TABLE IF NOT EXISTS placement(rev INTEGER, seq INTEGER, life_ix INTEGER, turn INTEGER,
                                     attempt INTEGER, attempts INTEGER, final INTEGER,
                                     PRIMARY KEY(rev, seq));
CREATE INDEX IF NOT EXISTS placement_life ON placement(rev, life_ix, seq);
CREATE TABLE IF NOT EXISTS summary_versions(id TEXT PRIMARY KEY, life TEXT NOT NULL, rev INTEGER,
                                            digest TEXT NOT NULL, template TEXT NOT NULL,
                                            model TEXT, written REAL, life_ended REAL,
                                            coverage TEXT NOT NULL, body TEXT NOT NULL,
                                            ledger TEXT NOT NULL, manifest TEXT NOT NULL,
                                            coverage_detail TEXT);
CREATE TABLE IF NOT EXISTS summary_current(life TEXT PRIMARY KEY, version TEXT,
                                           withdrawn INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS summary_jobs(id INTEGER PRIMARY KEY, life TEXT NOT NULL,
                                        digest TEXT NOT NULL, template TEXT NOT NULL,
                                        state TEXT NOT NULL, priority INTEGER NOT NULL,
                                        attempts INTEGER NOT NULL DEFAULT 0,
                                        attempt_times TEXT NOT NULL DEFAULT '[]', last_error TEXT,
                                        next_at REAL, created REAL, updated REAL,
                                        UNIQUE(life, digest, template));
"""
# Columns added after version 1, as (table, column, declaration); an index made before a
# column existed gains it when it is opened.
ADDED_COLUMNS = (("summary_versions", "coverage_detail", "TEXT"),)


class Store:
    """One host's index database at a path the caller chooses."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self._ready = False
        self._lock = threading.Lock()

    def connect(self) -> sqlite3.Connection:
        """A new connection; the schema is created on the first connection of this store.

        Writes follow sqlite3's default transaction handling: a DML statement opens a
        transaction that the caller commits, usually with ``with conn:``.
        """
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.path, timeout=BUSY_TIMEOUT_SECONDS)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        if not self._ready:
            with self._lock:
                if not self._ready:
                    conn.executescript(SCHEMA)
                    with conn:
                        conn.execute("BEGIN IMMEDIATE")
                        self._add_columns(conn)
                        if self.get_meta(conn, "schema") != SCHEMA_VERSION:
                            self.set_meta(conn, "schema", SCHEMA_VERSION)
                    self._ready = True
        return conn

    def _add_columns(self, conn: sqlite3.Connection) -> None:
        """Bring an index made by an earlier schema version up to this one, in place.

        A row stored before a column existed reads it as null.
        """
        for table, column, declaration in ADDED_COLUMNS:
            present = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
            if column not in present:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {declaration}")

    def latest_revision(self, conn: sqlite3.Connection) -> int | None:
        return conn.execute("SELECT MAX(id) FROM revisions").fetchone()[0]

    def revisions_kept(self, conn: sqlite3.Connection) -> list[int]:
        """Revisions whose lives and placement are still stored, oldest first."""
        return [row[0] for row in conn.execute("SELECT DISTINCT rev FROM lives ORDER BY rev")]

    def get_meta(self, conn: sqlite3.Connection, k: str, default=None):
        row = conn.execute("SELECT v FROM meta WHERE k = ?", (k,)).fetchone()
        return default if row is None else json.loads(row[0])

    def set_meta(self, conn: sqlite3.Connection, k: str, v) -> None:
        """Store a JSON value inside the caller's transaction."""
        conn.execute(
            "INSERT INTO meta(k, v) VALUES (?, ?) ON CONFLICT(k) DO UPDATE SET v = excluded.v",
            (k, json.dumps(v)),
        )
