"""Durable editorial state for a finite, deterministic fixture preview.

The three editions are editorial treatments of the same synthetic recorder fixture,
not observations arriving from a live agent. Reading never runs a writer. Each explicit
advance commits the edition, changed stories and immutable versions together.
"""

import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlencode

# Keys of the fixed records emitted by aurora_history.fixtures.build_fixture.
_ENTRY_KEYS = {
    "count_edit": "e5cb60e93f78c24b7beba6fd5f34d1c04e03076816dd662371c7d017bf08105d",
    "count_sample": "f9619dec7ee459ba790738aeccc37682afea7c8d3086006cc252d5422ee269f5",
    "handover_note": "7f6c887b448396baa31c0dc97199d7bcdbdad8e6d5644473c3c06cecf9ed8947",
    "carried_result": "6f53d340f0833e9b1ab0e561bee067cfaef21f64a00facef02c86d971b1540e3",
    "retry": "4d59e457079fb44775079e539f0e6224295b86c5600cda4e83e4346cad8641a4",
    "syntax": "28fac1e622f9ce464094cc64da951ee79963c003ee93ffa40fc9dd993432f9e1",
    "window": "dd8cbd155598479b9df9f46a9afc0bf6d23951ae9fa21dcb721a7f994857428a",
}
_SOURCE_LABELS = {
    "count_edit": "Life 2 · Turn 7 · recorded source edit",
    "count_sample": "Life 2 · Turn 4 · four-word sample",
    "handover_note": "Life 1 · Turn 6 · handover note",
    "carried_result": "Life 5 · Turn 1 · carried tool result",
    "retry": "Life 2 · Turn 5 · validation after retry",
    "syntax": "Life 1 · Turn 5 · syntax validation",
    "window": "Life 4 · Turn 3 · context measurement",
}
SOURCES = {
    name: {
        "label": _SOURCE_LABELS[name],
        "href": "/history?" + urlencode({"host": 1, "entry": key}),
    }
    for name, key in _ENTRY_KEYS.items()
}

EDITION_TIMES = (
    "2026-09-28T13:00:00Z",
    "2026-09-28T13:10:00Z",
    "2026-09-28T13:20:00Z",
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS editions (
    edition INTEGER PRIMARY KEY, published_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS stories (
    slug TEXT PRIMARY KEY, document TEXT NOT NULL, position INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS versions (
    slug TEXT NOT NULL REFERENCES stories(slug),
    version INTEGER NOT NULL,
    edition INTEGER NOT NULL REFERENCES editions(edition),
    document TEXT NOT NULL,
    PRIMARY KEY (slug, version)
);
"""


def _story(slug, headline, standfirst, body, topic, source_names, kind="brief"):
    return {
        "slug": slug,
        "headline": headline,
        "standfirst": standfirst,
        "body": body,
        "kind": kind,
        "topic": topic,
        "status": "active",
        "sources": [dict(SOURCES[name]) for name in source_names],
        "fixture": True,
    }


def _initial_stories():
    return [
        _story(
            "word-counter",
            "A word counter joins the tool registry",
            "A small source edit becomes a callable tool in the recorded second life.",
            [
                "In this synthetic recording, the first life begins a count_words function. "
                "The second life calls migrate, then the tool appears in the request registry.",
                "The four-word sample returns 4. A later recorded edit changes the return "
                "statement to str(len(text.split())), followed by a syntax validation.",
                "These are fixture records. The preview demonstrates how a writer might "
                "follow a story across editions; it makes no claim about the live experiment.",
            ],
            "Tools",
            ["count_sample", "count_edit"],
            kind="lead",
        ),
        _story(
            "retry",
            "A refused request gets another attempt",
            "The fifth turn in Life 2 records a refusal and a subsequent reply.",
            [
                "The fixture records a 429 rate-limit response, followed by a retry with "
                "the same request. The second attempt returns a validation tool call.",
                "This is one recorded retry, not a reliability measure for a running service.",
            ],
            "Requests",
            ["retry"],
        ),
        _story(
            "syntax-check",
            "The edited source passes a syntax check",
            "The validator reports no syntax errors after the first recorded edit.",
            [
                "Life 1 calls validate on agent.py after starting a count_words definition. "
                "The tool response reads: agent.py: no syntax errors.",
                "The check is recorded evidence about this synthetic source edit.",
            ],
            "Code",
            ["syntax"],
        ),
        _story(
            "carried-result",
            "A directory result crosses a life boundary",
            "The next life's opening request includes an earlier tool result.",
            [
                "Life 4 lists the state directory in its last turn. Life 5's first request "
                "carries that call and its notes.md result in the request history.",
                "The fixture makes the handover visible in the record; it does not establish "
                "that an agent read or understood the note.",
            ],
            "Continuity",
            ["carried_result"],
        ),
        _story(
            "handover-note",
            "An unfinished tool leaves a handover note",
            "The first life ends with a message saying the word counter is half finished.",
            [
                "The recorded done call says a note was left in /state/notes.md and that "
                "the word counter is half finished. The fixture's tombstone repeats it.",
                "This brief will move to the archive in the preview's third edition. "
                "That retirement is an editorial scenario, not a new recorder event.",
            ],
            "Notes",
            ["handover_note"],
        ),
    ]


def _edition_changes(edition):
    if edition == 2:
        return [
            (
                "word-counter",
                "updated",
                {
                    "headline": "The counter returns its answer as text",
                    "standfirst": "A closer reading follows the recorded return-value edit.",
                },
            ),
            (
                "carried-result",
                "promoted",
                {
                    "kind": "lead",
                    "standfirst": "The same recorded handover becomes a lead in this preview edition.",
                },
            ),
        ]
    window = _story(
        "context-window",
        "A compact call measures the send window",
        "The recorded tool response estimates 1% of the window in use.",
        [
            "Life 4 calls compact with discard set to false. The fixture response reports "
            "1,204 of 120,000 estimated tokens in use, or 1% of the send window.",
            "This new brief comes from an existing fixture record. The edition adds "
            "editorial coverage without claiming a fresh live observation.",
        ],
        "Context",
        ["window"],
    )
    return [
        (
            "syntax-check",
            "corrected",
            {
                "headline": "Syntax validation is a narrow piece of evidence",
                "standfirst": "The response establishes a syntax result for the recorded edit.",
                "body": [
                    "The fixture validator reports no syntax errors. That result does not "
                    "establish that the new tool is complete or correct on arbitrary inputs.",
                    "This preview correction clarifies the scope of the earlier wording. "
                    "The underlying recorder entry has not changed.",
                ],
                "correction": "Clarification: the recorded validation checked syntax; it did "
                "not prove the tool's behavior. Previous wording remains in the version archive.",
            },
        ),
        ("handover-note", "archived", {"status": "archived"}),
        ("context-window", "published", window),
    ]


class EditorialStore:
    """A file-backed preview store; construction seeds only an empty database."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connection() as conn:
            conn.executescript(_SCHEMA)
            with conn:
                conn.execute("BEGIN IMMEDIATE")
                if conn.execute("SELECT COUNT(*) FROM editions").fetchone()[0] == 0:
                    conn.execute("INSERT INTO editions VALUES (1, ?)", (EDITION_TIMES[0],))
                    for position, story in enumerate(_initial_stories()):
                        self._write_story(conn, story, 1, "published", position)

    @contextmanager
    def _connection(self):
        conn = sqlite3.connect(self.path, timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        try:
            yield conn
        finally:
            conn.close()

    def _write_story(self, conn, story, edition, action, position):
        story = dict(story)
        stamp = EDITION_TIMES[edition - 1]
        story.update(
            edition=edition,
            version=story.get("version", 0) + 1,
            published_at=story.get("published_at", stamp),
            updated_at=stamp,
            action=action,
        )
        document = json.dumps(story, ensure_ascii=False, sort_keys=True)
        conn.execute(
            "INSERT INTO stories VALUES (?, ?, ?) ON CONFLICT(slug) "
            "DO UPDATE SET document=excluded.document, position=excluded.position",
            (story["slug"], document, position),
        )
        conn.execute(
            "INSERT INTO versions VALUES (?, ?, ?, ?)",
            (story["slug"], story["version"], edition, document),
        )

    def _snapshot(self, conn):
        edition = conn.execute("SELECT * FROM editions ORDER BY edition DESC LIMIT 1").fetchone()
        stories = [
            json.loads(row["document"])
            for row in conn.execute("SELECT document FROM stories ORDER BY position, slug")
        ]
        return {
            "edition": edition["edition"],
            "published_at": edition["published_at"],
            "label": "Fixture preview edition",
            "fixture": True,
            "stories": [story for story in stories if story["status"] == "active"],
            "archive": [story for story in stories if story["status"] == "archived"],
        }

    def snapshot(self) -> dict:
        """Read a consistent current edition without running an editorial update."""
        with self._connection() as conn, conn:
            conn.execute("BEGIN")
            return self._snapshot(conn)

    def advance(self) -> dict:
        """Commit one fake edition; repeated calls after edition three are no-ops."""
        with self._connection() as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            previous = conn.execute("SELECT MAX(edition) FROM editions").fetchone()[0]
            if previous >= len(EDITION_TIMES):
                return self._snapshot(conn)
            edition = previous + 1
            conn.execute(
                "INSERT INTO editions VALUES (?, ?)", (edition, EDITION_TIMES[edition - 1])
            )
            for slug, action, changes in _edition_changes(edition):
                row = conn.execute("SELECT * FROM stories WHERE slug=?", (slug,)).fetchone()
                if row is None:
                    story = dict(changes)
                    position = conn.execute("SELECT MAX(position) + 1 FROM stories").fetchone()[0]
                else:
                    story = json.loads(row["document"]) | changes
                    position = row["position"]
                self._write_story(conn, story, edition, action, position)
            return self._snapshot(conn)

    def story(self, slug: str) -> dict | None:
        """Read a current or retired story and its immutable versions, oldest first."""
        with self._connection() as conn, conn:
            conn.execute("BEGIN")
            row = conn.execute("SELECT document FROM stories WHERE slug=?", (slug,)).fetchone()
            if row is None:
                return None
            story = json.loads(row["document"])
            story["versions"] = [
                json.loads(version["document"])
                for version in conn.execute(
                    "SELECT document FROM versions WHERE slug=? ORDER BY version", (slug,)
                )
            ]
            return story
