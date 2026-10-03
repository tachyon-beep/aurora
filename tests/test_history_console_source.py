import socket
import traceback
from contextlib import closing

import pytest

from aurora_history import sources
from aurora_history.fixtures import ARCHIVE_NAME, LIVE_NAME, build_fixture
from aurora_history.indexer import Indexer
from aurora_history.sources import ConsoleSource, DirectorySource, SourceUnavailable
from aurora_history.store import Store
from stage import server
from tests.test_stage_history_route import serve

TOKEN = "console-token-for-tests"


@pytest.fixture
def fixture(tmp_path):
    return build_fixture(tmp_path / "host")


@pytest.fixture
def console(fixture, tmp_path, monkeypatch):
    monkeypatch.setattr(server, "TELEMETRY_DIR", str(fixture.telemetry))
    monkeypatch.setattr(server, "TRANSCRIPT_DIR", str(fixture.transcripts))
    monkeypatch.setattr(server, "DIODE_DIR", str(tmp_path / "diode"))
    monkeypatch.setenv("STAGE_CONSOLE_TOKEN", TOKEN)
    port, stop = serve(server.ConsoleHandler)
    yield port
    stop()


def _tombstones(fixture):
    return fixture.telemetry / "work" / "tombstones"


def _rows(store, sql):
    with closing(store.connect()) as conn:
        return [tuple(row) for row in conn.execute(sql)]


def _index(tmp_path, name, source, **kwargs):
    store = Store(tmp_path / name / "index.sqlite")
    indexer = Indexer(store, source, tmp_path / name / "segments", **kwargs)
    return store, indexer, indexer.cycle()


def _free_port():
    with closing(socket.socket(socket.AF_INET, socket.SOCK_STREAM)) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.mark.parametrize("chunk", [8 * 2**20, 700])
def test_console_source_indexes_same_as_directory_source(fixture, console, tmp_path, chunk):
    direct = DirectorySource(fixture.transcripts, fixture.telemetry)
    remote = ConsoleSource(console, TOKEN)
    d_store, d_indexer, d_result = _index(tmp_path, "direct", direct, live_chunk_bytes=chunk)
    c_store, c_indexer, c_result = _index(tmp_path, "console", remote, live_chunk_bytes=chunk)

    assert d_result["error"] is None and c_result["error"] is None
    assert c_result == d_result
    entries = "SELECT key, seq FROM entries ORDER BY seq"
    assert _rows(c_store, entries) == _rows(d_store, entries)
    assert len(_rows(c_store, entries)) > 0
    lives = (
        "SELECT identity, start_label, end_label FROM lives"
        " WHERE rev = (SELECT MAX(id) FROM revisions) ORDER BY ix"
    )
    assert _rows(c_store, lives) == _rows(d_store, lives)
    assert len(_rows(c_store, lives)) > 1
    tombstones = "SELECT label, mtime, size, sha256, ending_kind FROM tombstones ORDER BY label"
    assert _rows(c_store, tombstones) == _rows(d_store, tombstones)
    segments = "SELECT name, kind, size, sha256, head FROM segments ORDER BY name"
    assert _rows(c_store, segments) == _rows(d_store, segments)

    live_seqs = _rows(c_store, "SELECT seq FROM entries WHERE segment LIKE 'live:%' ORDER BY seq")
    with closing(c_store.connect()) as c_conn, closing(d_store.connect()) as d_conn:
        for (seq,) in (live_seqs[0], live_seqs[-1]):
            assert c_indexer.raw_line(c_conn, seq) == d_indexer.raw_line(d_conn, seq)


def test_console_source_reads_what_the_directory_source_reads(fixture, console, tmp_path):
    direct = DirectorySource(fixture.transcripts, fixture.telemetry)
    remote = ConsoleSource(console, TOKEN)

    assert remote.list_archives() == direct.list_archives()
    assert remote.list_tombstones() == direct.list_tombstones()
    label = direct.list_tombstones()[0].label
    assert remote.read_tombstone(label) == direct.read_tombstone(label)
    remote.fetch_archive(ARCHIVE_NAME, tmp_path / "remote.gz")
    direct.fetch_archive(ARCHIVE_NAME, tmp_path / "direct.gz")
    assert (tmp_path / "remote.gz").read_bytes() == (tmp_path / "direct.gz").read_bytes()
    size = (fixture.transcripts / LIVE_NAME).stat().st_size
    for offset, max_bytes in (
        (0, 8 * 2**20),
        (0, 1),
        (0, 300),
        (5, 2000),
        (size, 10),
        (size + 9, 1),
    ):
        assert remote.read_live(offset, max_bytes) == direct.read_live(offset, max_bytes)


def test_console_source_cuts_to_max_bytes_like_a_directory_source(fixture, console):
    lines = [bytes([97 + i]) * 99 + b"\n" for i in range(10)]
    (fixture.transcripts / LIVE_NAME).write_bytes(b"".join(lines))
    direct = DirectorySource(fixture.transcripts, fixture.telemetry)
    remote = ConsoleSource(console, TOKEN)

    chunk = remote.read_live(0, 250)

    assert chunk.data == b"".join(lines[:2])
    assert chunk.next_offset == 200
    for offset, max_bytes in ((0, 250), (100, 99), (100, 100), (150, 1), (0, 5000)):
        assert remote.read_live(offset, max_bytes) == direct.read_live(offset, max_bytes)


def test_console_source_skips_names_that_are_not_listed_kinds(fixture, console):
    (_tombstones(fixture) / "notes.txt").write_text("not a tombstone")
    (_tombstones(fixture) / "incarnation-20260928_130000_000000-995.txt").mkdir()
    (fixture.transcripts / "agent_life_transcript-x.jsonl").write_text("not an archive")
    remote = ConsoleSource(console, TOKEN)
    direct = DirectorySource(fixture.transcripts, fixture.telemetry)

    assert remote.list_tombstones() == direct.list_tombstones()
    assert remote.list_archives() == direct.list_archives()
    assert "notes.txt" not in {info.label for info in remote.list_tombstones()}


def test_console_source_refuses_names_that_are_not_plain(console):
    remote = ConsoleSource(console, TOKEN)

    with pytest.raises(ValueError):
        remote.read_tombstone("incarnation-a/../../agent.py.txt")
    with pytest.raises(ValueError):
        remote.fetch_archive("../agent_life_transcript-x.jsonl.gz", "unused")


def test_console_source_reports_unauthorized(fixture, console):
    remote = ConsoleSource(console, "wrong-token")

    calls = (
        remote.list_archives,
        remote.list_tombstones,
        lambda: remote.read_live(0, 1024),
        lambda: remote.read_tombstone("incarnation-20260928_130000_000000-1.txt"),
    )
    for call in calls:
        with pytest.raises(SourceUnavailable) as raised:
            call()
        assert raised.value.reason == "unauthorized"
        assert "wrong-token" not in str(raised.value)
        assert "wrong-token" not in raised.value.detail


def test_console_source_reports_a_console_without_a_token_as_unauthorized(console, monkeypatch):
    monkeypatch.setenv("STAGE_CONSOLE_TOKEN", "")

    with pytest.raises(SourceUnavailable) as raised:
        ConsoleSource(console, TOKEN).read_live(0, 1024)

    assert raised.value.reason == "unauthorized"
    assert "403" in raised.value.detail


def test_console_source_reports_unreachable():
    remote = ConsoleSource(_free_port(), TOKEN, timeout=2)

    with pytest.raises(SourceUnavailable) as raised:
        remote.list_archives()

    assert raised.value.reason == "unreachable"
    assert TOKEN not in str(raised.value)
    assert "http://" not in raised.value.detail
    assert TOKEN not in repr(remote)


def test_console_source_requires_a_token():
    with pytest.raises(SourceUnavailable) as raised:
        ConsoleSource(8092, "")

    assert raised.value.reason == "no_token"


def test_console_source_ignores_proxy_settings(console, monkeypatch):
    monkeypatch.setenv("http_proxy", f"http://127.0.0.1:{_free_port()}")
    monkeypatch.setenv("HTTP_PROXY", f"http://127.0.0.1:{_free_port()}")
    monkeypatch.delenv("no_proxy", raising=False)
    monkeypatch.delenv("NO_PROXY", raising=False)

    assert ConsoleSource(console, TOKEN).list_archives()


def test_console_source_missing_tombstones_folder_is_none(fixture, console):
    folder = _tombstones(fixture)
    for path in folder.iterdir():
        path.unlink()
    remote = ConsoleSource(console, TOKEN)

    assert remote.list_tombstones() == []
    folder.rmdir()
    assert remote.list_tombstones() is None


def test_console_source_files_removed_after_listing_are_unreachable(fixture, console, tmp_path):
    remote = ConsoleSource(console, TOKEN)
    label = remote.list_tombstones()[0].label
    (_tombstones(fixture) / label).unlink()
    (fixture.transcripts / ARCHIVE_NAME).unlink()

    with pytest.raises(SourceUnavailable) as tombstone:
        remote.read_tombstone(label)
    with pytest.raises(SourceUnavailable) as archive:
        remote.fetch_archive(ARCHIVE_NAME, tmp_path / "copy")

    for raised, name in ((tombstone, label), (archive, ARCHIVE_NAME)):
        assert raised.value.reason == "unreachable"
        assert raised.value.detail == f"removed before it was read: {name}"


def test_console_source_tombstone_read_is_bounded(fixture, console):
    path = _tombstones(fixture) / "incarnation-20260928_130000_000000-997.txt"
    path.write_bytes(b"a" * (sources.TOMBSTONE_MAX_BYTES + 4096))

    data = ConsoleSource(console, TOKEN).read_tombstone(path.name)

    assert data == b"a" * sources.TOMBSTONE_MAX_BYTES


def test_console_source_line_too_long(fixture, console, monkeypatch):
    monkeypatch.setattr(server, "HISTORY_LINE_MAX_BYTES", 4096)
    (fixture.transcripts / LIVE_NAME).write_bytes(b"short\n" + b"x" * 8192 + b"\n")
    remote = ConsoleSource(console, TOKEN)

    assert remote.read_live(0, 1024).data == b"short\n"
    with pytest.raises(SourceUnavailable) as raised:
        remote.read_live(6, 1024)
    assert (raised.value.reason, raised.value.detail) == ("bad_response", "line too long")


def test_console_source_missing_live_file_is_empty(fixture, console):
    (fixture.transcripts / LIVE_NAME).unlink()
    direct = DirectorySource(fixture.transcripts, fixture.telemetry)

    assert ConsoleSource(console, TOKEN).read_live(0, 1024) == direct.read_live(0, 1024)


def test_console_source_reports_a_console_without_the_live_route(fixture, console, monkeypatch):
    monkeypatch.setattr(server.ConsoleHandler, "_handle_history_live", _not_found)

    with pytest.raises(SourceUnavailable) as raised:
        ConsoleSource(console, TOKEN).read_live(0, 1024)

    assert raised.value.reason == "bad_response"


def _not_found(handler, query):
    handler._send(404, '{"error": "not found"}')


def _all_text(exc: BaseException) -> str:
    return "".join(traceback.format_exception(exc)) + repr(exc) + getattr(exc, "detail", "")


@pytest.mark.parametrize(
    "token",
    ["SEKRIT\r\nX-Other: 1", "SEKRIT☃", "SEKRIT with space", "SEKRIT\ttab", "SEKRIT\x00"],
)
def test_console_source_refuses_a_token_that_is_not_a_header_value(token):
    with pytest.raises(SourceUnavailable) as raised:
        ConsoleSource(8092, token)

    assert raised.value.reason == "no_token"
    assert raised.value.detail == "the configured console token is not a valid header value"
    assert "SEKRIT" not in _all_text(raised.value)


@pytest.mark.parametrize("token", ["SEKRIT\r\nX-Other: 1", "SEKRIT☃"])
def test_console_source_request_errors_never_show_the_token(console, token):
    remote = ConsoleSource(console, TOKEN)
    remote._token = token

    with pytest.raises(SourceUnavailable) as raised:
        remote.list_archives()

    assert raised.value.reason == "bad_response"
    assert "SEKRIT" not in _all_text(raised.value)
    assert raised.value.__cause__ is None and raised.value.__suppress_context__


PLANTED = ("incarnation-29990101_000000_000000-1.txt", "incarnation-29990101_000000_000000-2.txt")


def _plant_links(fixture):
    folder = _tombstones(fixture)
    (folder / PLANTED[0]).symlink_to("/nonexistent")
    (folder / PLANTED[1]).symlink_to("/etc")


def test_console_source_reports_planted_tombstone_links_as_not_regular(fixture, console):
    _plant_links(fixture)
    remote = ConsoleSource(console, TOKEN)

    assert set(PLANTED) <= {info.label for info in remote.list_tombstones()}
    for label in PLANTED:
        with pytest.raises(SourceUnavailable) as raised:
            remote.read_tombstone(label)
        assert (raised.value.reason, raised.value.detail) == ("not_regular", label)


def test_planted_tombstone_links_add_no_life_through_either_source(fixture, console, tmp_path):
    _plant_links(fixture)
    direct = DirectorySource(fixture.transcripts, fixture.telemetry)
    remote = ConsoleSource(console, TOKEN)
    d_store, d_indexer, d_result = _index(tmp_path, "direct", direct)
    c_store, c_indexer, c_result = _index(tmp_path, "console", remote)

    lives = "SELECT identity FROM lives WHERE rev = (SELECT MAX(id) FROM revisions) ORDER BY ix"
    assert len(_rows(c_store, lives)) == 5
    assert _rows(c_store, lives) == _rows(d_store, lives)
    tombstones = "SELECT label, sha256 FROM tombstones ORDER BY label"
    assert _rows(c_store, tombstones) == _rows(d_store, tombstones)
    for result in (c_result, d_result, c_indexer.cycle(), d_indexer.cycle()):
        assert result["error"] is None
        assert result["errors"] == {"tombstones": None, "archives": None, "live": None}


class _Counting(ConsoleSource):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.requests = 0

    def _open(self, *args, **kwargs):
        self.requests += 1
        return super()._open(*args, **kwargs)


def test_console_source_does_not_request_an_unchanged_link_again(fixture, console):
    _plant_links(fixture)
    remote = _Counting(console, TOKEN)

    remote.list_tombstones()
    for label in PLANTED:
        with pytest.raises(SourceUnavailable):
            remote.read_tombstone(label)
    assert remote.requests == 1 + 2 + 1

    remote.requests = 0
    remote.list_tombstones()
    for label in PLANTED:
        with pytest.raises(SourceUnavailable) as raised:
            remote.read_tombstone(label)
        assert raised.value.reason == "not_regular"
    assert remote.requests == 1

    path = _tombstones(fixture) / PLANTED[0]
    path.unlink()
    path.write_text("ended deliberately.")
    remote.list_tombstones()
    assert remote.read_tombstone(PLANTED[0]) == b"ended deliberately."


IN_ROOT = "incarnation-29990101_000000_000000-3.txt"
SOURCE_TEXT = "def count_words(text: str) -> int:\n    return len(text.split())\n"


def _plant_in_root_link(fixture):
    """A tombstone name linked to a regular file inside the telemetry mirror."""
    (fixture.telemetry / "work" / "agent.py").write_text(SOURCE_TEXT)
    (_tombstones(fixture) / IN_ROOT).symlink_to("../agent.py")


def test_console_source_reports_a_link_to_a_file_in_the_mirror_as_not_regular(fixture, console):
    _plant_in_root_link(fixture)
    remote = ConsoleSource(console, TOKEN)

    assert IN_ROOT in {info.label for info in remote.list_tombstones()}
    with pytest.raises(SourceUnavailable) as raised:
        remote.read_tombstone(IN_ROOT)
    assert (raised.value.reason, raised.value.detail) == ("not_regular", IN_ROOT)

    unlisted = _Counting(console, TOKEN)
    with pytest.raises(SourceUnavailable) as raised:
        unlisted.read_tombstone(IN_ROOT)
    assert raised.value.reason == "not_regular"
    assert unlisted.requests == 2
    label = next(info.label for info in remote.list_tombstones() if info.label != IN_ROOT)
    assert (
        _Counting(console, TOKEN).read_tombstone(label)
        == (_tombstones(fixture) / label).read_bytes()
    )


def test_a_link_to_a_file_in_the_mirror_adds_no_life_through_either_source(
    fixture, console, tmp_path
):
    _plant_in_root_link(fixture)
    direct = DirectorySource(fixture.transcripts, fixture.telemetry)
    remote = ConsoleSource(console, TOKEN)
    d_store, d_indexer, d_result = _index(tmp_path, "direct", direct)
    c_store, c_indexer, c_result = _index(tmp_path, "console", remote)

    lives = "SELECT identity FROM lives WHERE rev = (SELECT MAX(id) FROM revisions) ORDER BY ix"
    assert len(_rows(c_store, lives)) == 5
    assert _rows(c_store, lives) == _rows(d_store, lives)
    tombstones = "SELECT label, sha256, text FROM tombstones ORDER BY label"
    assert _rows(c_store, tombstones) == _rows(d_store, tombstones)
    assert IN_ROOT not in {row[0] for row in _rows(c_store, tombstones)}
    for result in (c_result, d_result, c_indexer.cycle(), d_indexer.cycle()):
        assert result["error"] is None
        assert result["errors"] == {"tombstones": None, "archives": None, "live": None}


class _RewritesAfterListing(ConsoleSource):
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


def test_a_known_note_rewritten_during_a_read_is_kept_for_that_cycle(fixture, console, tmp_path):
    remote = _RewritesAfterListing(console, TOKEN)
    store, indexer, first = _index(tmp_path, "console", remote)
    before = _tombstone_table(store)
    note = _tombstones(fixture) / sorted(info.label for info in remote.list_tombstones())[1]
    note.write_text("ended deliberately. rewritten once.")
    remote.rewrite = (note, "ended deliberately. rewritten twice, and longer.")

    held = indexer.cycle()

    assert held["error"] is None and held["changed"] is False
    assert held["revision"] == first["revision"]
    assert _tombstone_table(store) == before

    settled = indexer.cycle()

    assert settled["error"] is None and settled["changed"] is True
    assert len(_tombstone_table(store)) == len(before)
    stored = _rows(store, f"SELECT text FROM tombstones WHERE label = '{note.name}'")
    assert stored == [("ended deliberately. rewritten twice, and longer.",)]


def test_a_known_note_replaced_by_a_link_is_dropped_on_the_second_cycle(fixture, console, tmp_path):
    remote = ConsoleSource(console, TOKEN)
    store, indexer, first = _index(tmp_path, "console", remote)
    before = _tombstone_table(store)
    label = sorted(info.label for info in remote.list_tombstones())[1]
    (fixture.telemetry / "work" / "agent.py").write_text(SOURCE_TEXT)
    (_tombstones(fixture) / label).unlink()
    (_tombstones(fixture) / label).symlink_to("../agent.py")
    lives = "SELECT identity FROM lives WHERE rev = (SELECT MAX(id) FROM revisions) ORDER BY ix"

    held = indexer.cycle()

    assert held["error"] is None and held["changed"] is False
    assert _tombstone_table(store) == before
    assert len(_rows(store, lives)) == 5

    dropped = indexer.cycle()

    assert dropped["error"] is None and dropped["changed"] is True
    after = _tombstone_table(store)
    assert [row[0] for row in after] == [row[0] for row in before]
    for old, new in zip(before, after):
        assert new == (old[:-1] + (0,) if old[0] == label else old)
    assert ("after:" + label,) not in _rows(store, lives)
    assert len(_rows(store, lives)) == 4
    assert indexer.cycle()["changed"] is False
