import json

from aurora_public.collect import collect
from aurora_public.newsroom import Newsroom
from aurora_public.upstream import HistoryUpstream
from tests.test_history_api import Host, request, serving
from tests.test_public_live_site import settings, site


def publish(source):
    return {
        "action": "publish",
        "slug": "source-story",
        "headline": "Original headline",
        "standfirst": "Original account",
        "body": ["Original saved article."],
        "topic": "Evidence",
        "kind": "lead",
        "source_ids": [source["id"]],
    }


def test_idle_collection_keeps_source_reader_links_available(tmp_path):
    host = Host(tmp_path / "host")
    host.index()
    with serving({1: host.runtime()}) as upstream:
        config = settings(tmp_path, host, upstream.server_address[1])
        room = Newsroom(config.database, config.world)
        collect(config, room)
        source = room.sources()[0]
        collect(config, room)
        assert room.snapshot()["health"]["host-1"]["status"] == "empty"
        with site(config, room) as server:
            code, headers, _ = request(server, f"/read/{source['id']}")
            assert code == 302 and headers["Location"] == source["reader_href"]


def test_reader_rejects_changed_current_anchor_even_when_target_hash_exists(tmp_path, monkeypatch):
    host = Host(tmp_path / "host")
    host.index()
    config = settings(tmp_path, host)
    room = Newsroom(config.database, config.world)
    collect(config, room)
    source = room.sources()[0]
    upstream = HistoryUpstream(8098)
    called = []

    def changed(target):
        called.append(target)
        # A copied old anchor exists in a different world but is no longer first.
        return (
            200,
            json.dumps({"host": 1, "key": source["metadata"]["anchor"], "seq": 2}).encode(),
            "application/json",
            {},
        )

    monkeypatch.setattr(upstream, "get", changed)
    assert upstream.verified_reader(source) is None
    assert len(called) == 1


def test_archived_edition_links_to_its_saved_article_version(tmp_path):
    host = Host(tmp_path / "host")
    host.index()
    config = settings(tmp_path, host)
    room = Newsroom(config.database, config.world)
    collect(config, room)
    source = room.sources()[0]
    room.apply([publish(source)])
    room.apply(
        [
            {
                "action": "correct",
                "slug": "source-story",
                "headline": "Corrected headline",
                "body": ["Corrected saved article."],
                "source_ids": [source["id"]],
                "correction": "The original account needed qualification.",
            }
        ]
    )
    with site(config, room) as server:
        assert b"/stories/source-story?version=1" in request(server, "/editions/1")[2]
        old = request(server, "/stories/source-story?version=1")[2]
        current = request(server, "/stories/source-story")[2]
        assert b"Original saved article" in old and b"Corrected saved article" not in old
        assert b"Read the current version and corrections" in old
        assert b"Corrected saved article" in current and b"Correction" in current
        assert request(server, "/stories/source-story?version=999")[0] == 404
        assert request(server, "/stories/source-story?version=bad")[0] == 400
