from contextlib import closing

import pytest

from aurora_history.fixtures import build_fixture
from aurora_history.indexer import Indexer
from aurora_history.sources import DirectorySource
from aurora_history.store import Store


@pytest.fixture
def fixture(tmp_path):
    return build_fixture(tmp_path / "host")


def _tombstones(fixture):
    return fixture.telemetry / "work" / "tombstones"


def _rows(store, sql):
    with closing(store.connect()) as conn:
        return [tuple(row) for row in conn.execute(sql)]


def _index(tmp_path, name, source, **kwargs):
    store = Store(tmp_path / name / "index.sqlite")
    indexer = Indexer(store, source, tmp_path / name / "segments", **kwargs)
    return store, indexer, indexer.cycle()


PLANTED = ("incarnation-29990101_000000_000000-1.txt", "incarnation-29990101_000000_000000-2.txt")


def _plant_links(fixture):
    folder = _tombstones(fixture)
    (folder / PLANTED[0]).symlink_to("/nonexistent")
    (folder / PLANTED[1]).symlink_to("/etc")


def test_planted_tombstone_links_add_no_life(fixture, tmp_path):
    _plant_links(fixture)
    direct = DirectorySource(fixture.transcripts, fixture.telemetry)
    d_store, d_indexer, d_result = _index(tmp_path, "direct", direct)

    lives = "SELECT identity FROM lives WHERE rev = (SELECT MAX(id) FROM revisions) ORDER BY ix"
    assert len(_rows(d_store, lives)) == 5
    for result in (d_result, d_indexer.cycle()):
        assert result["error"] is None
        assert result["errors"] == {"tombstones": None, "archives": None, "live": None}


IN_ROOT = "incarnation-29990101_000000_000000-3.txt"
SOURCE_TEXT = "def count_words(text: str) -> int:\n    return len(text.split())\n"


def _plant_in_root_link(fixture):
    """A tombstone name linked to a regular file inside the telemetry mirror."""
    (fixture.telemetry / "work" / "agent.py").write_text(SOURCE_TEXT)
    (_tombstones(fixture) / IN_ROOT).symlink_to("../agent.py")


def test_a_link_to_a_file_in_the_mirror_adds_no_life(fixture, tmp_path):
    _plant_in_root_link(fixture)
    direct = DirectorySource(fixture.transcripts, fixture.telemetry)
    d_store, d_indexer, d_result = _index(tmp_path, "direct", direct)

    lives = "SELECT identity FROM lives WHERE rev = (SELECT MAX(id) FROM revisions) ORDER BY ix"
    assert len(_rows(d_store, lives)) == 5
    tombstones = "SELECT label, sha256, text FROM tombstones ORDER BY label"
    assert IN_ROOT not in {row[0] for row in _rows(d_store, tombstones)}
    for result in (d_result, d_indexer.cycle()):
        assert result["error"] is None
        assert result["errors"] == {"tombstones": None, "archives": None, "live": None}


class _RewritesAfterListing(DirectorySource):
    """Rewrites a note between the listing and its download, once."""

    rewrite: tuple | None = None

    def list_tombstones(self):
        listed = super().list_tombstones()
        if self.rewrite is not None:
            path, text = self.rewrite
            path.write_text(text)
            self.rewrite = None
        return listed


def _tombstone_table(store):
    return _rows(store, "SELECT * FROM tombstones ORDER BY label")


def test_a_known_note_rewritten_during_a_read_settles_on_the_newest_text(fixture, tmp_path):
    remote = _RewritesAfterListing(fixture.transcripts, fixture.telemetry)
    store, indexer, _first = _index(tmp_path, "direct", remote)
    before = _tombstone_table(store)
    note = _tombstones(fixture) / sorted(info.label for info in remote.list_tombstones())[1]
    note.write_text("ended deliberately. rewritten once.")
    remote.rewrite = (note, "ended deliberately. rewritten twice, and longer.")

    for _ in range(2):
        assert indexer.cycle()["error"] is None

    assert len(_tombstone_table(store)) == len(before)
    stored = _rows(store, f"SELECT text FROM tombstones WHERE label = '{note.name}'")
    assert stored == [("ended deliberately. rewritten twice, and longer.",)]


def test_a_known_note_replaced_by_a_link_is_dropped(fixture, tmp_path):
    remote = DirectorySource(fixture.transcripts, fixture.telemetry)
    store, indexer, _first = _index(tmp_path, "direct", remote)
    before = _tombstone_table(store)
    label = sorted(info.label for info in remote.list_tombstones())[1]
    (fixture.telemetry / "work" / "agent.py").write_text(SOURCE_TEXT)
    (_tombstones(fixture) / label).unlink()
    (_tombstones(fixture) / label).symlink_to("../agent.py")
    lives = "SELECT identity FROM lives WHERE rev = (SELECT MAX(id) FROM revisions) ORDER BY ix"

    dropped = indexer.cycle()

    assert dropped["error"] is None and dropped["changed"] is True
    after = _tombstone_table(store)
    assert [row[0] for row in after] == [row[0] for row in before]
    for old, new in zip(before, after):
        assert new == (old[:-1] + (0,) if old[0] == label else old)
    assert ("after:" + label,) not in _rows(store, lives)
    assert len(_rows(store, lives)) == 4
    assert indexer.cycle()["changed"] is False
