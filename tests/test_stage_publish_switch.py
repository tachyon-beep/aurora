import sys
from pathlib import Path

import pytest

from stage import server

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tests"))

import build_compose  # noqa: E402
import compose_text  # noqa: E402

OFF_VALUES = ["0", "false", "off", "no", "OFF", "False", " No ", "\tfalse\n"]
ON_VALUES = [None, "1", "true", "on", "yes", "", "anything"]


@pytest.fixture()
def diode(tmp_path, monkeypatch):
    root = tmp_path / "diode"
    (root / "blog").mkdir(parents=True)
    (root / "published").mkdir()
    (root / "blog" / "20260817_120000_000000.md").write_text("# Hello\n\nbody\n", encoding="utf-8")
    (root / "published" / "20260817T120000Z-note.txt").write_text("an excerpt\n", encoding="utf-8")
    monkeypatch.setattr(server, "DIODE_DIR", str(root))
    monkeypatch.setattr(server, "TELEMETRY_DIR", str(tmp_path / "telemetry"))
    monkeypatch.setattr(server, "TRANSCRIPT_DIR", str(tmp_path / "transcripts"))
    return root


def _set(monkeypatch, value):
    if value is None:
        monkeypatch.delenv("STAGE_PUBLISH_BLOG", raising=False)
    else:
        monkeypatch.setenv("STAGE_PUBLISH_BLOG", value)


@pytest.mark.parametrize("value", ON_VALUES)
def test_on_leaves_blog_and_published_unchanged(diode, monkeypatch, value):
    _set(monkeypatch, value)
    status, body = server.blog_response({})
    assert status == 200 and "Hello" in body
    snapshot = server.stream_snapshot()
    assert snapshot["diode"]["published_total"] == 1
    assert len(snapshot["diode"]["published"]) == 1


@pytest.mark.parametrize("value", OFF_VALUES)
def test_off_values_hide_blog_and_published(diode, monkeypatch, value):
    _set(monkeypatch, value)
    for query in ({}, {"page": ["1"]}, {"page": ["x"]}):
        status, body = server.blog_response(query)
        assert status == 404 and "Hello" not in body
    snapshot = server.stream_snapshot()
    assert snapshot["diode"]["published"] == []
    assert snapshot["diode"]["published_total"] == 0


def test_off_answers_404_over_http_for_blog_route(diode, monkeypatch):
    import http.client
    import threading

    monkeypatch.setenv("STAGE_PUBLISH_BLOG", "0")
    httpd = server.make_server(0, server.StreamHandler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        conn = http.client.HTTPConnection("127.0.0.1", httpd.server_address[1], timeout=5)
        conn.request("GET", "/blog")
        resp = conn.getresponse()
        body = resp.read().decode()
        conn.close()
    finally:
        httpd.shutdown()
        httpd.server_close()
    assert resp.status == 404 and "Hello" not in body


def test_flip_is_seen_within_the_snapshot_ttl(diode, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(server, "_clock", lambda: now[0])
    monkeypatch.setenv("STAGE_PUBLISH_BLOG", "1")
    assert server.cached_stream_snapshot()["diode"]["published_total"] == 1
    monkeypatch.setenv("STAGE_PUBLISH_BLOG", "0")
    now[0] += server.SNAPSHOT_TTL_SECONDS + 0.1
    assert server.cached_stream_snapshot()["diode"]["published_total"] == 0
    assert server.blog_response({})[0] == 404
    monkeypatch.setenv("STAGE_PUBLISH_BLOG", "1")
    assert server.blog_response({})[0] == 200


def test_base_slot_publication_flag_goes_only_to_the_observer():
    text = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    services = compose_text.services(text)
    key = "HOST1_STAGE_PUBLISH_BLOG"
    assert (
        services["observer"]["environment"][key]
        == "${HOST1_STAGE_PUBLISH_BLOG:-${STAGE_PUBLISH_BLOG:-1}}"
    )
    assert not any(
        key in row.get("environment", {}) for name, row in services.items() if name != "observer"
    )


def test_generated_observer_receives_per_slot_publication_switches():
    services = compose_text.services(build_compose.build_text(3))
    for n in (2, 3):
        key = f"HOST{n}_STAGE_PUBLISH_BLOG"
        assert services["observer"]["environment"][key] == (
            f"${{HOST{n}_STAGE_PUBLISH_BLOG:-${{STAGE_PUBLISH_BLOG:-1}}}}"
        )
        assert key not in services[f"recorder_{n}"]["environment"]


def test_unreadable_blog_listing_returns_service_unavailable(diode, monkeypatch):
    _set(monkeypatch, "1")

    def denied(_):
        raise PermissionError()

    monkeypatch.setattr(server.blog, "directory_names", denied)
    status, body = server.blog_response({})
    assert status == 503 and "blog is unavailable" in body
