import dataclasses
import json
import threading
from contextlib import closing, contextmanager
from html.parser import HTMLParser
from urllib.parse import urlencode

import pytest

from aurora_history.server import SECURITY_HEADERS, SITE_DIR, STATIC
from aurora_public.collect import collect
from aurora_public.config import Settings, load
from aurora_public.newsroom import Newsroom
from aurora_public.server import make_site_server
from aurora_public.upstream import HistoryUpstream
from aurora_public.writer import EditorialWorker, ProviderConfig
from scripts import public_site
from tests.test_history_api import Host, request, serving


@pytest.fixture
def built_history(tmp_path):
    host = Host(tmp_path / "recorded-host")
    host.index()
    return host


def settings(tmp_path, host=None, upstream_port=8098, outputs=None):
    return Settings(
        world="integration-world",
        database=tmp_path / "editorial" / "newsroom.sqlite",
        history={1: host.store.path} if host else {},
        outputs=outputs,
        history_port=upstream_port,
        port=0,
        fixture=False,
        provider={},
    )


@contextmanager
def site(config, room):
    server = make_site_server(config, room, HistoryUpstream(config.history_port))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def source_files(root):
    # Read-only SQLite can create or remove WAL coordination sidecars.
    return {
        str(path.relative_to(root)): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file() and not path.name.endswith((".sqlite-wal", ".sqlite-shm"))
    }


def config_file(tmp_path, config):
    values = dataclasses.asdict(config)
    values["database"] = str(config.database)
    values["history"] = {str(host): str(path) for host, path in config.history.items()}
    values["outputs"] = str(config.outputs) if config.outputs else None
    values["port"] = 8129 if config.history_port != 8129 else 8130
    path = tmp_path / "public.json"
    path.write_text(json.dumps(values))
    return path


def test_production_pages_start_empty_and_do_not_claim_synthetic_publications(tmp_path):
    config = settings(tmp_path)
    room = Newsroom(config.database, config.world)
    with site(config, room) as server:
        for path in ("/", "/about", "/outputs", "/content", "/history", "/archive", "/editions"):
            status, headers, body = request(server, path)
            assert status == 200, path
            text = body.decode()
            assert "Recorded world · integration-world" in text, path
            assert "Fixture preview" not in text, path
            assert "Synthetic scenario" not in text, path
            assert "word-counter" not in text, path
            assert "synthetic fixtures" not in text, path
            for name, value in SECURITY_HEADERS.items():
                assert headers[name] == value
        assert b"No editorial stories have been published yet" in request(server, "/")[2]
        assert b"No publications have been collected yet" in request(server, "/outputs")[2]
    assert room.snapshot()["edition"] == 0
    assert room.sources() == room.candidates() == room.editions() == []


def test_explicit_sqlite_collection_is_idempotent_and_keeps_history_unchanged(
    tmp_path, built_history
):
    config = settings(tmp_path, built_history)
    room = Newsroom(config.database, config.world)
    recorded_root = built_history.store.path.parent.parent
    before = source_files(recorded_root)
    first = collect(config, room)
    health = room.snapshot()["health"]["host-1"]
    assert first["added"]
    assert first["candidates"] == len(first["added"])
    assert health["status"] == "ok"
    assert health["cursor"] == max(source["metadata"]["seq"] for source in room.sources())
    assert health["anchor"] == built_history.key(1)
    assert health["revision"] == room.sources()[0]["revision"]
    sources_before = room.sources()
    candidates_before = room.candidates()
    second = collect(config, room)
    assert second["added"] == []
    assert second["candidates"] == 0
    assert room.sources() == sources_before
    assert room.candidates() == candidates_before
    assert room.snapshot()["health"]["host-1"]["cursor"] == health["cursor"]
    assert room.snapshot()["edition"] == 0
    assert source_files(recorded_root) == before


def test_collection_checkpoints_rollback_together_with_source_ingestion(
    tmp_path, built_history, monkeypatch
):
    config = settings(tmp_path, built_history)
    room = Newsroom(config.database, config.world)
    original = room._set_meta

    def fail_checkpoint(conn, key, value):
        if key == "health":
            raise RuntimeError("checkpoint write interrupted")
        return original(conn, key, value)

    monkeypatch.setattr(room, "_set_meta", fail_checkpoint)
    with pytest.raises(RuntimeError, match="interrupted"):
        collect(config, room)
    assert room.sources() == room.candidates() == []
    assert room.snapshot()["health"] == {}
    monkeypatch.setattr(room, "_set_meta", original)
    assert collect(config, room)["added"]
    assert room.snapshot()["health"]["host-1"]["cursor"] > 0


def test_world_change_preserves_sources_and_stops_checkpoint_progress(tmp_path, built_history):
    config = settings(tmp_path, built_history)
    room = Newsroom(config.database, config.world)
    collect(config, room)
    old = room.sources()
    health = room.snapshot()["health"]["host-1"]
    with closing(built_history.store.connect()) as conn, conn:
        built_history.store.set_meta(conn, "world_changed", "PRIVATE PATH /operator/state")
    for _ in range(2):
        assert collect(config, room)["added"] == []
        current = room.snapshot()["health"]["host-1"]
        assert current["status"] == "world_changed"
        assert current["cursor"] == health["cursor"]
        assert current["anchor"] == health["anchor"]
        assert "PRIVATE" not in current["detail"]
    assert room.sources() == old


class Tags(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tags = []

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))


def test_real_shared_outputs_render_safely_and_snapshots_survive_deletion(tmp_path):
    blog = tmp_path / "shared-blog"
    blog.mkdir()
    post = blog / "20261005_120000_123456.md"
    raw = (
        "# A <b>claimed</b> author\n\nBy host 99\n\n"
        '<script>alert("x")</script>\n\n'
        "[unsafe](javascript:alert(1))\n\n![remote](https://untrusted.invalid/image.png)"
    )
    post.write_text(raw)
    config = settings(tmp_path, outputs=blog)
    room = Newsroom(config.database, config.world)
    assert len(collect(config, room)["added"]) == 1
    captured = room.outputs()[0]
    assert captured["text"] == raw
    assert captured["host"] is None
    assert captured["attribution"] == "Shared agent publication; author unverified"
    post.unlink()
    assert collect(config, room)["added"] == []
    assert room.outputs() == [captured]
    restarted = Newsroom(config.database, config.world)
    with site(config, restarted) as server:
        index = request(server, "/outputs")[2].decode()
        assert "Shared agent publication; author unverified" in index
        assert f"/outputs/{captured['id']}" in index
        for path in (f"/sources/{captured['id']}", f"/outputs/{captured['id']}"):
            status, _, body = request(server, path)
            assert status == 200
            text = body.decode()
            assert "&lt;script&gt;" in text
            assert "World integration-world" in text
            assert "Source timestamp: 2026-10-05T12:00:00.123456+00:00" in text
            assert "Host 99" not in text
            parsed = Tags()
            parsed.feed(text)
            assert not any(tag in {"script", "img", "iframe", "b"} for tag, _ in parsed.tags)
            assert not any(
                attrs.get("href", "").startswith("javascript:") for _, attrs in parsed.tags
            )
            assert not any(
                key.lower().startswith("on") for _, attrs in parsed.tags for key in attrs
            )


def test_history_read_redirect_verifies_entry_and_falls_back_to_saved_excerpt(
    tmp_path, built_history
):
    with serving({1: built_history.runtime()}) as upstream:
        config = settings(tmp_path, built_history, upstream.server_address[1])
        room = Newsroom(config.database, config.world)
        collect(config, room)
        source = room.sources(kind="history")[-1]
        with site(config, room) as server:
            status, headers, _ = request(server, f"/read/{source['id']}")
            assert status == 302
            assert headers["Location"] == source["reader_href"]
            with closing(built_history.store.connect()) as conn, conn:
                conn.execute("DELETE FROM entries WHERE key=?", (source["key"],))
            status, headers, body = request(server, f"/read/{source['id']}")
            assert status == 200
            assert "Location" not in headers
            assert b"saved excerpt remains readable" in body
            assert source["text"].splitlines()[0].encode() in body
            assert room.source(source["id"]) == source


def test_proxy_preserves_exact_history_api_download_static_and_deep_links(tmp_path, built_history):
    with serving({1: built_history.runtime()}) as upstream:
        config = settings(tmp_path, built_history, upstream.server_address[1])
        room = Newsroom(config.database, config.world)
        key = built_history.key(1)
        revision = built_history.indexer.state()["revision"]
        paths = (
            "/api/hosts",
            "/api/revision?host=1",
            "/api/lives?host=1",
            "/api/stream?host=1&latest=1",
            "/api/entry?" + urlencode({"host": 1, "key": key, "rev": revision}),
            "/api/download?" + urlencode({"host": 1, "key": key, "field": "output"}),
        )
        with site(config, room) as server:
            for path in paths:
                direct_status, direct_headers, direct_body = request(upstream, path)
                status, headers, body = request(server, path)
                assert status == direct_status, path
                assert body == direct_body, path
                assert headers["Content-Type"] == direct_headers["Content-Type"]
                assert headers.get("Content-Disposition") == direct_headers.get(
                    "Content-Disposition"
                )
            for route, (filename, _) in STATIC.items():
                if route == "/history":
                    continue
                assert request(server, route)[2] == (SITE_DIR / filename).read_bytes()
            query = "?" + urlencode(
                {
                    "host": 1,
                    "entry": key,
                    "rev": revision,
                    "pin": key + ":call:1",
                    "pinpage": 3,
                }
            )
            status, headers, _ = request(server, "/" + query)
            assert status == 302
            assert headers["Location"] == "/history" + query
            content = request(server, "/content" + query)
            assert content[0] == 200
            assert content[2] == request(server, "/history" + query)[2]
            assert b'role="main" aria-label="Recorded content"' in content[2]


def test_site_retains_host_guard_get_only_and_no_operator_routes(tmp_path):
    config = settings(tmp_path)
    room = Newsroom(config.database, config.world)
    with site(config, room) as server:
        assert request(server, "/", host="untrusted.invalid")[0] == 421
        for method in ("POST", "PUT", "PATCH", "DELETE", "HEAD"):
            status, headers, _ = request(server, "/", method=method)
            assert status == 405
            assert headers["Allow"] == "GET"
        for path in (
            "/admin",
            "/collect",
            "/write",
            "/api/collect",
            "/api/write",
            "/diag",
            "/.env",
            "/api/commentary",
            "/sources/absent",
            "/read/absent",
            "/editions/1",
            "/public/../newsroom.py",
        ):
            assert request(server, path)[0] == 404, path


def test_gets_do_not_collect_run_writers_or_change_recorded_and_editorial_state(
    tmp_path, built_history, monkeypatch
):
    with serving({1: built_history.runtime()}) as upstream:
        config = settings(tmp_path, built_history, upstream.server_address[1])
        room = Newsroom(config.database, config.world)
        collect(config, room)
        source = room.sources()[0]
        before = source_files(tmp_path)
        snapshot = room.snapshot()
        candidates = room.candidates()

        def forbidden(*args, **kwargs):
            raise AssertionError("A GET performed collection or editorial writing")

        import aurora_public.collect as collector

        monkeypatch.setattr(collector, "collect", forbidden)
        monkeypatch.setattr(collector, "collect_history", forbidden)
        monkeypatch.setattr(collector, "collect_outputs", forbidden)
        monkeypatch.setattr(EditorialWorker, "cycle", forbidden)
        monkeypatch.setattr(room, "apply", forbidden)
        monkeypatch.setattr(room, "ingest", forbidden)
        monkeypatch.setattr(built_history.indexer, "cycle", forbidden)
        monkeypatch.setattr(built_history.worker, "cycle", forbidden)
        with site(config, room) as server:
            for _ in range(2):
                for path in (
                    "/",
                    "/about",
                    "/outputs",
                    "/archive",
                    "/editions",
                    "/content",
                    "/api/hosts",
                    "/api/stream?host=1&latest=1",
                    f"/sources/{source['id']}",
                ):
                    assert request(server, path)[0] == 200, path
        assert room.snapshot() == snapshot
        assert room.candidates() == candidates
        assert room.attempts() == []
        assert source_files(tmp_path) == before


def test_unavailable_upstream_leaves_public_pages_and_saved_evidence_readable(
    tmp_path, built_history
):
    with serving({1: built_history.runtime()}) as upstream:
        port = upstream.server_address[1]
    config = settings(tmp_path, built_history, port)
    room = Newsroom(config.database, config.world)
    collect(config, room)
    source = room.sources()[0]
    with site(config, room) as server:
        for path in ("/", "/content", "/about", f"/sources/{source['id']}"):
            assert request(server, path)[0] == 200
        status, _, body = request(server, "/api/hosts")
        assert status == 503
        assert json.loads(body) == {"error": "source_unavailable"}
        status, _, body = request(server, f"/read/{source['id']}")
        assert status == 200
        assert b"saved excerpt remains readable" in body
    assert room.attempts() == []


def test_cli_init_collect_check_status_apply_and_default_provider_are_explicit(
    tmp_path, built_history, capsys
):
    with serving({1: built_history.runtime()}) as upstream:
        config = settings(tmp_path, built_history, upstream.server_address[1])
        path = config_file(tmp_path, config)
        args = ["--config", str(path)]
        assert public_site.main(args + ["init"]) == 0
        assert json.loads(capsys.readouterr().out)["edition"] == 0
        assert public_site.main(args + ["check"]) == 1
        first_check = json.loads(capsys.readouterr().out)
        assert first_check["history_connected"] is True
        assert first_check["ready"] is False
        assert first_check["provider_enabled"] is False
        assert public_site.main(args + ["collect"]) == 0
        assert json.loads(capsys.readouterr().out)["added"]
        assert public_site.main(args + ["check"]) == 0
        checked = json.loads(capsys.readouterr().out)
        assert checked["ready"] is True
        assert checked["public_cutover_performed"] is False
        assert public_site.main(args + ["status"]) == 0
        assert json.loads(capsys.readouterr().out)["edition"] == 0
        room = Newsroom(config.database, config.world)
        assert ProviderConfig().enabled is False
        assert EditorialWorker(room).cycle()["status"] == "disabled"
        assert public_site._provider(config) is None
        assert room.attempts() == []
        assert public_site.main(args + ["write"]) == 2
        assert "rejected" in capsys.readouterr().err
        assert room.attempts() == []
        assert public_site.main(args + ["write", "--allow-provider"]) == 0
        assert json.loads(capsys.readouterr().out)["status"] == "disabled"
        decision_path = tmp_path / "reviewed.json"
        decision_path.write_text(
            json.dumps(
                [
                    {
                        "action": "publish",
                        "slug": "recorded-update",
                        "headline": "A recorded update",
                        "standfirst": "The stored evidence supports this account.",
                        "body": ["The record remains available as a retained source."],
                        "topic": "Records",
                        "kind": "lead",
                        "source_ids": [room.sources()[0]["id"]],
                    }
                ]
            )
        )
        reviewed_state = str(room.snapshot()["state_version"])
        apply_args = args + [
            "apply",
            str(decision_path),
            "--expected-edition",
            "0",
            "--expected-state-version",
            reviewed_state,
        ]
        assert public_site.main(apply_args) == 0
        assert json.loads(capsys.readouterr().out) == {"edition": 1, "stories": 1}
        assert room.story("recorded-update")["source_ids"] == [room.sources()[0]["id"]]
        assert public_site.main(apply_args) == 2
        assert "rejected" in capsys.readouterr().err
        assert room.snapshot()["edition"] == 1


@pytest.mark.parametrize("change", ["relative", "overlap", "nested", "ports", "host"])
def test_configuration_rejects_unsafe_state_paths_and_invalid_bindings_without_writes(
    tmp_path, change
):
    config = settings(tmp_path)
    path = config_file(tmp_path, config)
    values = json.loads(path.read_text())
    if change == "relative":
        values["database"] = "relative.sqlite"
    elif change == "overlap":
        values["history"] = {"1": values["database"]}
    elif change == "nested":
        values["outputs"] = str(config.database.parent)
    elif change == "ports":
        values["port"] = values["history_port"]
    else:
        values["history"] = {"0": str(tmp_path / "history.sqlite")}
    path.write_text(json.dumps(values))
    before = source_files(tmp_path)
    with pytest.raises(ValueError):
        load(path)
    assert source_files(tmp_path) == before
