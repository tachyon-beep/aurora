import hashlib
import os
from contextlib import closing

import pytest

from aurora_history import sources
from aurora_history.fixtures import ARCHIVE_NAME, LIVE_NAME, build_fixture
from aurora_history.indexer import Indexer
from aurora_history.sources import DirectorySource, SourceUnavailable
from aurora_history.store import Store
from stage import data

OUTSIDE_TEXT = b"outside the mirror\n"
LINKED_TOMBSTONE = "incarnation-20260928_130000_000000-999.txt"
LINKED_ARCHIVE = "agent_life_transcript-20260928_130000.jsonl.gz"


@pytest.fixture
def fixture(tmp_path):
    return build_fixture(tmp_path / "host")


def _outside(tmp_path):
    path = tmp_path / "outside.txt"
    path.write_bytes(OUTSIDE_TEXT)
    return path


def _source(fixture):
    return DirectorySource(fixture.transcripts, fixture.telemetry)


def _tombstones(fixture):
    return fixture.telemetry / "work" / "tombstones"


def test_linked_and_special_tombstones_are_not_listed(fixture, tmp_path):
    folder = _tombstones(fixture)
    listed = [info.label for info in _source(fixture).list_tombstones()]
    (folder / LINKED_TOMBSTONE).symlink_to(_outside(tmp_path))
    os.mkfifo(folder / "incarnation-20260928_130500_000000-998.txt")

    assert [info.label for info in _source(fixture).list_tombstones()] == listed


def test_linked_tombstone_is_never_read(fixture, tmp_path):
    (_tombstones(fixture) / LINKED_TOMBSTONE).symlink_to(_outside(tmp_path))

    with pytest.raises(SourceUnavailable) as raised:
        _source(fixture).read_tombstone(LINKED_TOMBSTONE)

    assert (raised.value.reason, raised.value.detail) == ("not_regular", LINKED_TOMBSTONE)


def test_tombstones_folder_linked_outside_the_mirror_is_refused(fixture, tmp_path):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / LINKED_TOMBSTONE).write_bytes(OUTSIDE_TEXT)
    folder = _tombstones(fixture)
    folder.rename(tmp_path / "moved")
    folder.symlink_to(elsewhere)
    source = _source(fixture)

    with pytest.raises(SourceUnavailable) as raised:
        source.list_tombstones()
    assert raised.value.reason == "bad_response"
    with pytest.raises(SourceUnavailable):
        source.read_tombstone(LINKED_TOMBSTONE)


def test_linked_archive_is_neither_listed_nor_fetched(fixture, tmp_path):
    (fixture.transcripts / LINKED_ARCHIVE).symlink_to(_outside(tmp_path))
    source = _source(fixture)

    assert [info.name for info in source.list_archives()] == [ARCHIVE_NAME]
    with pytest.raises(SourceUnavailable):
        source.fetch_archive(LINKED_ARCHIVE, tmp_path / "copy")
    assert not (tmp_path / "copy").exists()


def test_linked_live_file_outside_the_directory_is_refused(fixture, tmp_path):
    live = fixture.transcripts / LIVE_NAME
    live.unlink()
    live.symlink_to(_outside(tmp_path))

    with pytest.raises(SourceUnavailable) as raised:
        _source(fixture).read_live(0, 1024)

    assert (raised.value.reason, raised.value.detail) == ("not_regular", LIVE_NAME)


def test_tombstone_swapped_after_its_check_is_not_regular(fixture, monkeypatch):
    label = _source(fixture).list_tombstones()[0].label
    monkeypatch.setattr(sources, "open_contained", lambda root, path: None)

    with pytest.raises(SourceUnavailable) as raised:
        _source(fixture).read_tombstone(label)

    assert (raised.value.reason, raised.value.detail) == ("not_regular", label)


def test_head_is_none_for_a_first_line_over_the_limit(fixture, monkeypatch):
    monkeypatch.setattr(sources, "MAX_LINE_BYTES", 4096)
    live = fixture.transcripts / LIVE_NAME
    source = _source(fixture)

    live.write_bytes(b"x" * 4095 + b"\nshort\n")
    assert source.read_live(0, 8192).head == hashlib.sha256(b"x" * 4095).hexdigest()
    live.write_bytes(b"x" * 4096 + b"\nshort\n")
    assert source.read_live(0, 8192).head is None


def test_indexer_ignores_a_linked_tombstone(fixture, tmp_path):
    (_tombstones(fixture) / LINKED_TOMBSTONE).symlink_to(_outside(tmp_path))
    store = Store(tmp_path / "state" / "index.sqlite")

    result = Indexer(store, _source(fixture), tmp_path / "state" / "segments").cycle()

    assert result["error"] is None
    with closing(store.connect()) as conn:
        labels = [row[0] for row in conn.execute("SELECT label FROM tombstones")]
        texts = [row[0] for row in conn.execute("SELECT text FROM tombstones")]
    assert LINKED_TOMBSTONE not in labels
    assert not any("outside the mirror" in text for text in texts)


def test_tombstone_read_is_bounded(fixture):
    path = _tombstones(fixture) / "incarnation-20260928_130000_000000-997.txt"
    path.write_bytes(b"a" * (sources.TOMBSTONE_MAX_BYTES + 4096))

    data = _source(fixture).read_tombstone(path.name)

    assert data == b"a" * sources.TOMBSTONE_MAX_BYTES


def test_line_longer_than_the_limit_is_refused(fixture, tmp_path, monkeypatch):
    monkeypatch.setattr(sources, "MAX_LINE_BYTES", 1024)
    live = fixture.transcripts / LIVE_NAME
    live.write_bytes(b"short\n" + b"x" * 4096 + b"\nafter\n")
    source = _source(fixture)

    assert source.read_live(0, 512).data == b"short\n"
    with pytest.raises(SourceUnavailable) as raised:
        source.read_live(6, 512)
    assert (raised.value.reason, raised.value.detail) == ("bad_response", "line too long")
    assert source.read_live(6, 8192).next_offset == live.stat().st_size

    live.write_bytes(b"short\n" + b"x" * 1023 + b"\n")
    assert source.read_live(6, 512).data == b"x" * 1023 + b"\n"
    live.write_bytes(b"short\n" + b"x" * 1024 + b"\n")
    with pytest.raises(SourceUnavailable):
        source.read_live(6, 512)


def test_indexer_records_a_line_too_long_without_looping(fixture, tmp_path, monkeypatch):
    monkeypatch.setattr(sources, "MAX_LINE_BYTES", 8192)
    live = fixture.transcripts / LIVE_NAME
    store = Store(tmp_path / "state" / "index.sqlite")
    segments = tmp_path / "state" / "segments"
    indexer = Indexer(store, _source(fixture), segments, live_chunk_bytes=512)
    first = indexer.cycle()
    assert first["error"] is None and first["live_complete"] is True
    live.write_bytes(live.read_bytes() + b"x" * 20_000 + b"\n")

    for _ in range(2):
        result = indexer.cycle()
        assert result["error"] == {"reason": "bad_response", "detail": "line too long"}
        assert result["new_entries"] == 0
        assert result["live_complete"] is False
        assert result["revision"] == first["revision"]


def test_missing_tombstones_folder_is_none_and_an_empty_one_is_empty(fixture):
    folder = _tombstones(fixture)
    for path in folder.iterdir():
        path.unlink()

    assert _source(fixture).list_tombstones() == []
    folder.rmdir()
    assert _source(fixture).list_tombstones() is None


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads a mode 000 file")
def test_unreadable_tombstone_is_reported_as_permission_denied(fixture):
    path = _tombstones(fixture) / "incarnation-20260928_130000_000000-996.txt"
    path.write_bytes(b"note")
    path.chmod(0)
    try:
        with pytest.raises(SourceUnavailable) as raised:
            _source(fixture).read_tombstone(path.name)
    finally:
        path.chmod(0o644)

    assert raised.value.reason == "bad_response"
    assert raised.value.detail == f"permission denied: {path.name}"


def test_files_removed_after_listing_raise_source_unavailable(fixture, tmp_path):
    source = _source(fixture)
    label = source.list_tombstones()[0].label
    (_tombstones(fixture) / label).unlink()
    (fixture.transcripts / ARCHIVE_NAME).unlink()

    with pytest.raises(SourceUnavailable) as tombstone:
        source.read_tombstone(label)
    with pytest.raises(SourceUnavailable) as archive:
        source.fetch_archive(ARCHIVE_NAME, tmp_path / "copy")

    for raised, name in ((tombstone, label), (archive, ARCHIVE_NAME)):
        assert raised.value.reason == "unreachable"
        assert raised.value.detail == f"removed before it was read: {name}"


class _ListsUnsafeNames:
    def __init__(self, inner):
        self.inner = inner

    def __getattr__(self, name):
        return getattr(self.inner, name)

    def list_archives(self):
        unsafe = sources.ArchiveInfo(name="agent_life_transcript-../../x.jsonl.gz", size=10)
        return [unsafe] + self.inner.list_archives()

    def list_tombstones(self):
        unsafe = sources.TombstoneInfo(label="incarnation-a/../b.txt", mtime=1.0, size=1)
        return [unsafe] + self.inner.list_tombstones()


def test_indexer_refuses_names_that_are_not_plain(fixture, tmp_path):
    store = Store(tmp_path / "state" / "index.sqlite")
    segments = tmp_path / "state" / "segments"
    reference = Store(tmp_path / "reference" / "index.sqlite")
    Indexer(reference, _source(fixture), tmp_path / "reference" / "segments").cycle()

    result = Indexer(store, _ListsUnsafeNames(_source(fixture)), segments).cycle()

    assert result["error"]["reason"] == "bad_response"
    assert result["error"]["detail"].startswith("refused")
    with closing(store.connect()) as conn, closing(reference.connect()) as ref:
        query = "SELECT key, seq FROM entries ORDER BY seq"
        assert [tuple(r) for r in conn.execute(query)] == [tuple(r) for r in ref.execute(query)]
        query = "SELECT label FROM tombstones ORDER BY label"
        assert [tuple(r) for r in conn.execute(query)] == [tuple(r) for r in ref.execute(query)]
        names = [row[0] for row in conn.execute("SELECT name FROM segments")]
    assert not [name for name in names if "/" in name]
    assert not (tmp_path / "x.jsonl.gz.part").exists()


def test_a_tombstone_folder_is_listed_and_read_and_a_linked_one_is_not(tmp_path):
    from review.export import tombstone_file

    tombs = tmp_path / "telemetry/work/tombstones"
    names = [f"session-20261222_10000{n}_000000-7" for n in range(5)]
    for name in names[:2]:
        (tombs / name).mkdir(parents=True)
    (tombs / names[0] / "message.txt").write_text("bye")
    (tombs / names[1] / "message.txt").symlink_to(tombs / names[0] / "message.txt")
    (tombs / names[2]).symlink_to(tombs / names[0])
    (tombs / names[3]).write_text("a file, not a folder")
    (tombs / (names[4] + ".partial")).mkdir()
    (tombs / (names[4] + ".partial") / "message.txt").write_text("unfinished")
    source = DirectorySource(tmp_path / "transcripts", tmp_path / "telemetry")
    (found,) = source.list_tombstones()
    assert found.label == names[0] and found.size == 3
    assert found.mtime == tombstone_file(tombs, names[0]).stat().st_mtime
    assert source.read_tombstone(names[0]) == b"bye"
    for name in names[1:3]:
        with pytest.raises(SourceUnavailable):
            source.read_tombstone(name)
    paths = data.tombstone_paths(str(tmp_path / "telemetry/work"))
    assert names[0] in [data.tombstone_label(p) for p in paths]
    assert data.tombstone_label(str(tombs / "incarnation-1.txt")) == "incarnation-1.txt"
    assert data._stamp_epoch(names[0]) is not None


def test_the_index_dates_a_tombstone_folder_from_its_name():
    from aurora_history.indexer import tombstone_epoch

    stamp = "20261222_100000_000000-7"
    assert tombstone_epoch(f"session-{stamp}", None, 0) == tombstone_epoch(
        f"incarnation-{stamp}.txt", None, 0
    )
