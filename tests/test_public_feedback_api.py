"""Only explicit same-origin publication events change feedback sidecars."""

import dataclasses
import http.client
import json
from concurrent.futures import ThreadPoolExecutor

import pytest

from aurora_public.collect import collect
from aurora_public.config import load
from aurora_public.newsroom import Newsroom
from tests.test_public_live_site import settings, site


@pytest.fixture
def publication(tmp_path):
    blog = tmp_path / "blog"
    blog.mkdir()
    post = blog / "20261005_120000_000000.md"
    post.write_text("# A publication\n\nOriginal recorded work.\n")
    config = dataclasses.replace(settings(tmp_path, outputs=blog), feedback_enabled=True)
    room = Newsroom(config.database, config.world)
    collect(config, room)
    return config, room, post, room.sources(kind="output")[0]


def call(server, route, event=None, *, headers=None, method=None, raw=None):
    port = server.server_address[1]
    supplied = {"Origin": f"http://127.0.0.1:{port}", "Content-Type": "application/json"}
    supplied.update(headers or {})
    supplied = {key: value for key, value in supplied.items() if value is not None}
    body = raw if raw is not None else json.dumps(event).encode() if event is not None else None
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        connection.request(method or ("POST" if body is not None else "GET"), route, body, supplied)
        response = connection.getresponse()
        return response.status, dict(response.getheaders()), response.read()
    finally:
        connection.close()


def endpoint(source):
    return f"/api/outputs/{source['id']}/feedback"


def test_gets_do_not_create_sidecars_and_explicit_events_persist(publication):
    config, room, post, source = publication
    original = post.read_bytes()
    with site(config, room) as server:
        for _ in range(3):
            assert call(server, "/outputs")[0] == 200
            assert call(server, f"/outputs/{source['id']}")[0] == 200
            code, headers, body = call(server, endpoint(source))
            assert code == 200 and json.loads(body)["views"] == 0
            assert headers["Cache-Control"] == "no-store"
        assert list(post.parent.iterdir()) == [post]
        assert call(server, endpoint(source), {"event": "view"})[0] == 200
        for _ in range(2):
            assert (
                call(server, endpoint(source), {"event": "reaction", "reaction": "thumbsup"})[0]
                == 200
            )
        saved = json.loads(call(server, endpoint(source))[2])
        assert saved["views"] == 1 and saved["reacts"]["thumbsup"] == 2
        assert post.read_bytes() == original
        assert room.source(source["id"])["text"] == original.decode()
    with site(config, Newsroom(config.database, config.world)) as restarted:
        assert json.loads(call(restarted, endpoint(source))[2]) == saved
    sidecar = post.with_name(post.name + ".feedback.json")
    assert json.loads(sidecar.read_text()) == saved


def test_simultaneous_http_events_preserve_every_increment(publication):
    config, room, _, source = publication
    with site(config, room) as server:

        def increment(index):
            event = {"event": "view"} if index % 2 else {"event": "reaction", "reaction": "heart"}
            return call(server, endpoint(source), event)[0]

        with ThreadPoolExecutor(max_workers=8) as workers:
            assert list(workers.map(increment, range(24))) == [200] * 24
        result = json.loads(call(server, endpoint(source))[2])
        assert result["views"] == 12 and result["reacts"]["heart"] == 12


@pytest.mark.parametrize(
    "event",
    [
        {},
        [],
        {"event": "reset"},
        {"event": "view", "views": 100},
        {"event": "reaction"},
        {"event": "reaction", "reaction": "unknown"},
        {"event": "reaction", "reaction": ["heart"]},
        {"event": "view", "reaction": "heart"},
    ],
)
def test_malformed_events_do_not_write(publication, event):
    config, room, post, source = publication
    with site(config, room) as server:
        assert call(server, endpoint(source), event)[0] == 400
    assert list(post.parent.iterdir()) == [post]


@pytest.mark.parametrize(
    "headers,raw,expected",
    [
        ({"Origin": None}, b'{"event":"view"}', 403),
        ({"Origin": "https://other.invalid"}, b'{"event":"view"}', 403),
        ({"Content-Type": "text/plain"}, b'{"event":"view"}', 400),
        ({"Content-Length": "257"}, b"x", 400),
        ({"Transfer-Encoding": "chunked"}, b"0\r\n\r\n", 400),
        ({}, b'{"event":"view","event":"view"}', 400),
        ({}, b"not json", 400),
    ],
)
def test_origin_and_framing_are_bounded(publication, headers, raw, expected):
    config, room, post, source = publication
    with site(config, room) as server:
        assert call(server, endpoint(source), headers=headers, raw=raw)[0] == expected
    assert list(post.parent.iterdir()) == [post]


def test_unknown_paths_disabled_feedback_and_explicit_public_origin(publication):
    config, room, _, source = publication
    with site(config, room) as server:
        for path in ("/api/outputs/../feedback", "/api/outputs/" + "0" * 64 + "/feedback"):
            assert call(server, path, {"event": "view"})[0] == 404
        assert call(server, "/history", {"event": "view"})[0] == 405
    with site(dataclasses.replace(config, feedback_enabled=False), room) as server:
        assert call(server, endpoint(source), {"event": "view"})[0] == 405
        assert call(server, endpoint(source))[0] == 404
        assert b'id="pub-feedback"' not in call(server, f"/outputs/{source['id']}")[2]
    with site(
        dataclasses.replace(config, public_origin="https://publication.example"), room
    ) as server:
        assert (
            call(
                server,
                endpoint(source),
                {"event": "view"},
                headers={"Origin": "https://publication.example"},
            )[0]
            == 200
        )


def test_output_versions_share_feedback_without_changing_evidence(publication):
    config, room, post, original = publication
    with site(config, room) as server:
        call(server, endpoint(original), {"event": "view"})
        post.write_text("# Revised publication\n\nA new version.\n")
        collect(config, room)
        updated = next(
            source for source in room.sources(kind="output") if source["id"] != original["id"]
        )
        result = json.loads(call(server, endpoint(updated))[2])
        assert result["views"] == 1
        assert room.source(original["id"])["text"].startswith("# A publication")
        assert b'id="pub-feedback"' in call(server, f"/sources/{updated['id']}")[2]


@pytest.mark.parametrize(
    "extra",
    [
        {"feedback_enabled": "yes"},
        {"feedback_enabled": True},
        {"public_origin": "https://example.test/path"},
        {"public_origin": "https://user:pass@example.test"},
        {"public_origin": "https://example.test/#fragment"},
        {"public_origin": "*"},
    ],
)
def test_feedback_configuration_rejects_ambiguous_writes(tmp_path, extra):
    path = tmp_path / "config.json"
    path.write_text(
        json.dumps({"world": "local", "database": str(tmp_path / "newsroom.sqlite"), **extra})
    )
    with pytest.raises(ValueError):
        load(path)


def test_readiness_rejects_enabled_feedback_without_directory_write_access(
    publication, tmp_path, monkeypatch, capsys
):
    from scripts import public_site
    from tests.test_history_api import serving

    config, _, post, _ = publication
    with serving({}) as upstream:
        path = tmp_path / "feedback-config.json"
        path.write_text(
            json.dumps(
                {
                    "world": config.world,
                    "database": str(config.database),
                    "outputs": str(config.outputs),
                    "feedback_enabled": True,
                    "history_port": upstream.server_address[1],
                }
            )
        )
        monkeypatch.setattr(public_site.os, "access", lambda path, mode: False)
        assert public_site.main(["--config", str(path), "check"]) == 1
    result = json.loads(capsys.readouterr().out)
    assert result["history_connected"] and result["feedback_enabled"]
    assert not result["ready"] and not result["feedback_directory_writable"]
    assert list(post.parent.iterdir()) == [post]
