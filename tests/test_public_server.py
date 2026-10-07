import re
import threading
from contextlib import contextmanager

import pytest

from aurora_history.server import SECURITY_HEADERS, SITE_DIR, STATIC
from aurora_public import render
from aurora_public.editorial import SOURCES
from aurora_public.server import make_server
from scripts.broadsheet_preview import prepare
from tests.test_history_api import get, request


@contextmanager
def serving_preview(runtime, editorial):
    server = make_server(0, {1: runtime}, editorial)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


@pytest.fixture(scope="module")
def preview(tmp_path_factory):
    root = tmp_path_factory.mktemp("public-preview")
    runtime, editorial = prepare(root)
    with serving_preview(runtime, editorial) as server:
        yield root, runtime, editorial, server


def test_every_public_page_has_shared_navigation_and_fixture_label(preview):
    _, _, _, server = preview
    for path in (
        "/",
        "/about",
        "/content",
        "/history",
        "/outputs",
        "/archive",
        "/stories/word-counter",
    ):
        code, headers, body = request(server, path)
        assert code == 200, path
        html = body.decode()
        assert "Fixture preview · synthetic records" in html
        assert 'aria-label="Aurora"' in html
        assert html.count('aria-current="page"') == 1
        for name in ("Broadsheet", "About", "Content", "Outputs"):
            assert f">{name}</a>" in html
        for name, value in SECURITY_HEADERS.items():
            assert headers[name] == value
        assert headers["Cache-Control"] == "no-store"


def test_integrated_reader_preserves_ids_controls_and_all_old_modules(preview):
    _, _, _, server = preview
    query = "?host=1&entry=abc&rev=1&pin=abc:call:1&pinpage=3&view=overview"
    status, headers, _ = request(server, "/" + query)
    assert status == 302
    assert headers["Location"] == "/history" + query
    old = (SITE_DIR / "index.html").read_text()
    _, _, legacy = request(server, "/history" + query)
    _, _, alias = request(server, "/content" + query)
    assert legacy == alias
    html = alias.decode()
    assert sorted(re.findall(r'\bid="([^"]+)"', old)) == sorted(re.findall(r'\bid="([^"]+)"', html))
    assert html.index('id="tab-ov"') < html.index('id="tab-turns"')
    assert 'data-default-view="overview"' in html
    for control in ("Keyboard help", "Copy link", "Latest recorded", "Inspector", "Overview"):
        assert control in html
    for route, (filename, _) in STATIC.items():
        if route == "/history":
            continue
        assert request(server, route)[2] == (SITE_DIR / filename).read_bytes()


def test_citations_still_open_exact_records_and_fields(preview):
    _, _, _, server = preview
    for source in SOURCES.values():
        key = source["href"].split("entry=", 1)[1]
        entry = get(server, f"/api/entry?host=1&key={key}")
        assert entry["key"] == key
        assert request(server, source["href"])[0] == 200
    hosts = get(server, "/api/hosts")
    assert hosts["hosts"][0]["status"] == "demo"


def test_gets_do_not_run_writer_or_change_any_fixture_state(preview, monkeypatch):
    root, runtime, editorial, server = preview

    def forbidden(*args, **kwargs):
        raise AssertionError("GET invoked a writer")

    monkeypatch.setattr(editorial, "advance", forbidden)
    monkeypatch.setattr(runtime.worker, "cycle", forbidden)
    monkeypatch.setattr(runtime.indexer, "cycle", forbidden)
    before = {str(p): p.read_bytes() for p in root.rglob("*") if p.is_file()}
    for _ in range(2):
        for path in (
            "/",
            "/outputs",
            "/archive",
            "/stories/word-counter",
            "/api/hosts",
            "/content",
        ):
            assert request(server, path)[0] == 200
    after = {str(p): p.read_bytes() for p in root.rglob("*") if p.is_file()}
    assert before == after


def test_preview_keeps_host_guard_get_only_and_narrow_routes(preview):
    _, _, _, server = preview
    assert request(server, "/", host="other.invalid")[0] == 421
    for method in ("POST", "PUT", "DELETE", "HEAD"):
        assert request(server, "/", method)[0] == 405
    for path in (
        "/stories/missing",
        "/api/commentary",
        "/public/../editorial.py",
        "/.env",
        "/diag",
    ):
        assert request(server, path)[0] == 404


def test_story_rendering_escapes_recorded_text(preview):
    story = preview[2].story("word-counter")
    story["headline"] = '<script>alert("x")</script>'
    story["body"] = ["<img src=x onerror=alert(1)>"]
    html = render.story_page(story)
    assert "<script>" not in html and "<img " not in html
    assert "&lt;script&gt;" in html and "&lt;img " in html


def test_prepare_refuses_existing_unmarked_data_without_changes(tmp_path):
    live = tmp_path / "existing"
    live.mkdir()
    (live / "transcript").write_text("preserve")
    with pytest.raises(ValueError, match="empty preview directory"):
        prepare(live)
    assert list(live.iterdir()) == [live / "transcript"]
    assert (live / "transcript").read_text() == "preserve"


def test_explicit_advances_survive_reader_restart_and_archive_stays_readable(tmp_path):
    runtime, editorial = prepare(tmp_path / "preview")
    editorial.advance()
    editorial.advance()
    _, restarted = prepare(tmp_path / "preview")
    assert restarted.snapshot()["edition"] == 3
    with serving_preview(runtime, restarted) as server:
        assert b"handover-note" in request(server, "/archive")[2]
        assert b"archived" in request(server, "/stories/handover-note")[2]
        correction = request(server, "/stories/syntax-check")[2]
        assert b"Correction" in correction
        assert b"<details>" in correction
