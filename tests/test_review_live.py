import io
import json
import time
from urllib.parse import parse_qs, urlsplit

import pytest

from aurora_history.fixtures import build_fixture
from aurora_history.sources import DirectorySource, NoRedirect
from review import live


class Response(io.BytesIO):
    def __init__(self, data):
        self.payload = data if isinstance(data, bytes) else json.dumps(data).encode()
        super().__init__(self.payload)

    def getheader(self, name, default):
        assert name == "Content-Length"
        return str(len(self.payload))


def test_live_reads_only_known_gets_and_keeps_private_token_off_public_stage(tmp_path, monkeypatch):
    calls = []
    agent = 10

    class Opener:
        def open(self, req, timeout):
            dest = urlsplit(req.full_url)
            assert dest.hostname == "127.0.0.1"
            assert req.get_method() == "GET"
            assert timeout == 10
            expected = {
                live.overview.stream_port(agent): None,
                live.overview.console_port(agent): "fixture-token",
            }
            assert req.get_header("X-console-token") == expected[dest.port]
            assert "fixture-token" not in dest.query
            query = parse_qs(dest.query)
            calls.append((dest.path, query))
            if dest.path == "/api/roots":
                return Response(["diode", "telemetry", "transcripts", "unknown_root"])
            if dest.path == "/api/browse":
                return Response({"entries": [{"name": "example.md", "is_dir": False}]})
            if dest.path == "/api/file":
                return Response({"content": "# A note\nOne post.", "truncated": False})
            if dest.path == "/api/sense":
                return Response({"feeds": [{"feed": "07", "url": "/frame/07/1.jpg"}]})
            if dest.path == "/frame/07/1.jpg":
                return Response(b"jpeg fixture bytes")
            if dest.path == "/api/diag/stream":
                return Response({"requests": []})
            if dest.path == "/download":
                return Response(b"example bytes")
            raise AssertionError(dest.path)

    def opener(proxy, redirects):
        assert proxy.proxies == {}
        assert redirects is NoRedirect
        return Opener()

    monkeypatch.setattr(live, "build_opener", opener)
    monkeypatch.setattr(live.overview, "console_token", lambda n: "fixture-token")
    monkeypatch.setattr(live.overview, "_env", lambda k, default: default)
    mode = live.LiveRecords(tmp_path, agent)
    assert set(json.loads(mode.get(agent, "roots", {}).body)["roots"]) >= {"telemetry", "diode"}
    assert "unknown_root" not in json.loads(mode.get(agent, "roots", {}).body)["roots"]
    posts = json.loads(mode.get(agent, "blog", {}).body)
    assert (posts["total"], posts["posts"][0]["title"]) == (1, "A note")
    assert mode.get(agent, "blog", {"page": "2"}).status == 404
    feed = json.loads(mode.get(agent, "sense", {}).body)["feeds"][0]
    assert feed["url"].startswith("/api/agent/10/media?")
    preview = mode.get(agent, "media", {"root": "sense", "path": feed["file"]})
    assert preview.mime == "image/jpeg"
    with preview.body as handle:
        assert handle.read() == b"jpeg fixture bytes"
    req = mode.get(agent, "diag/stream", {"name": "vision", "token": "bad"})
    assert req.status == 200 and calls[-1] == ("/api/diag/stream", {"name": ["vision"]})
    downloaded = mode.get(agent, "download", {"root": "diode", "path": "blog/example.md"})
    with downloaded.body as handle:
        assert handle.read() == b"example bytes"
    assert "attachment" in downloaded.headers["Content-Disposition"]
    count = len(calls)
    for route, params in [
        ("file", {"root": "diode", "path": "../secrets"}),
        ("browse", {"root": "host", "path": "etc"}),
        ("media", {"root": "diode", "path": "blog/example.md"}),
        ("http://elsewhere/", {}),
        ("commentary/refresh", {}),
    ]:
        assert mode.get(agent, route, params).status >= 400
    assert mode.get(0, "roots", {}).status == 404
    assert len(calls) == count


def test_live_fleet_preserves_unavailable_hosts_and_caches_burst_reads(tmp_path, monkeypatch):
    calls = []

    def read(agent, path, *, private):
        assert path == "/api/stream" and not private
        calls.append(agent)
        if agent == 2:
            raise OSError()
        return {"stats": {"incarnation": agent}}

    monkeypatch.setattr(live, "_read", read)
    monkeypatch.setattr(live.overview, "configured_model", lambda n: "fixture model")
    settings = {
        "REASONING_EFFORT": "high",
        "HOST2_REASONING_EFFORT": "medium",
        "HOST4_REASONING_EFFORT": "xhigh",
    }
    monkeypatch.setattr(live.overview, "_env", lambda key: settings.get(key, ""))
    monkeypatch.setattr(live.overview, "console_token", lambda n: "")
    store = live.LiveRecords(tmp_path, 10)
    fleet = store.fleet()
    assert fleet["run_id"] == tmp_path.name
    assert fleet["mode"] == "live" and len(fleet["agents"]) == 10
    assert [a["effort"] for a in fleet["agents"][:4]] == ["high", "medium", "high", "xhigh"]
    assert fleet["agents"][1]["stage"] is None and fleet["agents"][1]["error"]
    assert fleet["agents"][9]["stage"]["stats"]["incarnation"] == 10
    assert store.fleet() == fleet and len(calls) == 10


def test_live_indexes_rotated_records_and_supplies_history_views(tmp_path, monkeypatch):
    fixture = build_fixture(tmp_path / "source", archive_lines=18)
    monkeypatch.setattr(
        live, "_source", lambda agent: DirectorySource(fixture.transcripts, fixture.telemetry)
    )
    store = live.LiveRecords(tmp_path / "index", 1)
    store.prepare()
    store.prepare()
    try:
        end = time.monotonic() + 12
        while (resp := store.get(1, "lives", {})).status == 503 and time.monotonic() < end:
            time.sleep(0.04)
        assert resp.status == 200
        assert len(json.loads(resp.body)["lives"]) == 5
        entries = json.loads(store.get(1, "activity", {"limit": "3"}).body)["entries"]
        assert len(entries) == 3
        evidence = store.get(1, "raw", {"key": entries[0]["key"]})
        assert evidence.status == 200 and json.loads(evidence.body)["timestamp"]
    finally:
        store.close()
        store._poller.join(5)
    assert not store._poller.is_alive()


def test_live_blog_respects_per_slot_publication_setting(monkeypatch):
    settings = {"HOST2_STAGE_PUBLISH_BLOG": "off", "STAGE_PUBLISH_BLOG": "yes"}
    monkeypatch.setattr(live.overview, "_env", lambda k, default: settings.get(k, default))
    monkeypatch.setattr(live, "_read", lambda *args, **kwargs: {"entries": []})
    assert live._posts(1, {})["total"] == 0
    with pytest.raises(live.StageError) as exc:
        live._posts(2, {})
    assert exc.value.status == 404
