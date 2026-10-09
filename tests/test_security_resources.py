import http.client
import json
import threading
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

import viewer
from stage import blog, data, server, summary


@contextmanager
def serving(instance):
    threading.Thread(target=instance.serve_forever, daemon=True).start()
    try:
        yield instance.server_port
    finally:
        instance.shutdown()
        instance.server_close()


def get(port, path, hosts):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    conn.putrequest("GET", path, skip_host=True)
    for host in hosts:
        conn.putheader("Host", host)
    conn.endheaders()
    response = conn.getresponse()
    body = response.read()
    conn.close()
    return response.status, body


@pytest.mark.parametrize("path", ["/", "/api/turns"])
@pytest.mark.parametrize(
    "hosts",
    [
        [],
        ["evil.example"],
        ["localhost.evil"],
        ["localhost", "localhost"],
        ["localhost,evil"],
        ["localhost:0"],
        ["localhost:65536"],
        ["127.1"],
    ],
)
def test_viewer_refuses_nonlocal_or_ambiguous_authorities(tmp_path, monkeypatch, path, hosts):
    monkeypatch.setattr(viewer, "TRANSCRIPT_DIR", str(tmp_path))
    (tmp_path / viewer.TRANSCRIPT_NAME).write_text(
        json.dumps({"request": {}, "response": {"error": "private synthetic record"}}) + "\n"
    )
    with serving(viewer.make_server(0)) as port:
        status, body = get(port, path, hosts)
    assert status == 421
    assert b"private synthetic record" not in body


@pytest.mark.parametrize("host", ["localhost", "LOCALHOST:18123", "127.0.0.1:18123", "[::1]:18123"])
def test_viewer_accepts_loopback_with_remapped_ports(host):
    with serving(viewer.make_server(0)) as port:
        assert get(port, "/api/turns", [host])[0] == 200


def test_viewer_pages_without_losing_physical_indices(tmp_path, monkeypatch):
    monkeypatch.setattr(viewer, "PAGE_MAX_TURNS", 3)
    monkeypatch.setattr(viewer, "PAGE_MAX_BYTES", 3000)
    path = tmp_path / "turns.jsonl"
    with path.open("w") as out:
        for index in range(10):
            out.write(json.dumps({"timestamp": str(index), "request": {}, "response": {}}) + "\n")
    seen = []
    cursor = 0
    while cursor < 10:
        turns, total, next_cursor = viewer.load_turn_page(path, cursor)
        assert total == 10 and next_cursor > cursor
        assert len(turns) <= 3
        seen.extend(turn["index"] for turn in turns)
        cursor = next_cursor
    assert seen == list(range(10))


def test_viewer_bounds_large_lines_and_reports_them_explicitly(tmp_path, monkeypatch):
    monkeypatch.setattr(viewer, "LINE_MAX_BYTES", 1024)
    path = tmp_path / "turns.jsonl"
    huge = json.dumps({"request": {}, "response": {"error": "😀" * 100_000}}).encode()
    path.write_bytes(huge + b'\n{"request": {}, "response": {}}\n')
    turns, total, cursor = viewer.load_turn_page(path, 0)
    assert (total, cursor) == (2, 2)
    assert [turn["index"] for turn in turns] == [0, 1]
    assert "too large" in turns[0]["response"]["error"]["message"]
    assert len(json.dumps(turns)) < 1024
    path.write_bytes(huge)
    assert viewer.load_turn_page(path, 0) == ([], 0, 0)


def test_directory_budget_counts_irrelevant_entries_and_closes_iterator(monkeypatch):
    seen = []
    closed = []

    @contextmanager
    def entries(_path):
        def names():
            for index in range(100):
                seen.append(index)
                yield SimpleNamespace(name=f"irrelevant-{index}")

        try:
            yield names()
        finally:
            closed.append(True)

    monkeypatch.setattr(data, "DIRECTORY_ENTRIES_MAX", 4)
    monkeypatch.setattr(data.os, "scandir", entries)
    with pytest.raises(data.DirectoryLimitError):
        data.tombstone_paths("/synthetic")
    assert len(seen) == 5 and closed == [True]


@pytest.mark.parametrize(
    "reader",
    [
        data.tombstone_paths,
        data.diode_activity,
        data.diode_published,
        data.diode_spoken,
        blog.list_posts,
        summary._tombstone_notes,
    ],
)
def test_all_directory_readers_fail_without_partial_counts(tmp_path, monkeypatch, reader):
    for directory in ("tombstones", "output", "published", "spoken", "blog"):
        child = tmp_path / directory
        child.mkdir()
        for index in range(5):
            (child / f"irrelevant-{index}").touch()
    monkeypatch.setattr(data, "DIRECTORY_ENTRIES_MAX", 4)
    with pytest.raises(data.DirectoryLimitError):
        reader(str(tmp_path))


@pytest.mark.parametrize("route", ["/api/stream", "/api/lineage", "/blog"])
def test_public_directory_overflow_is_an_explicit_unavailable_response(monkeypatch, route):
    def refuse(*args):
        raise data.DirectoryLimitError()

    monkeypatch.setattr(server, "cached_stream_snapshot", refuse)
    monkeypatch.setattr(server, "lineage_snapshot", refuse)
    monkeypatch.setattr(server, "blog_response", refuse)
    with serving(server.make_server(0, server.StreamHandler)) as port:
        status, body = get(port, route, ["localhost"])
        assert get(port, "/", ["localhost"])[0] == 200
    assert status == 503 and json.loads(body) == {"error": "directory_limit"}


def test_blog_cache_bounds_unicode_storage_replacement_and_expiry(monkeypatch):
    monkeypatch.setattr(blog, "POST_CACHE_BYTES", 5000)
    monkeypatch.setattr(blog, "POST_CACHE_ENTRY_BYTES", 3000)
    now = [1.0]
    monkeypatch.setattr(blog, "_clock", lambda: now[0])
    for index in range(50):
        blog._store_post(("root", str(index)), {"html": "😀" * 400})
    assert sum(blog._cache_bytes(k, v[0]) for k, v in blog._post_cache.items()) <= 5000
    key = next(iter(blog._post_cache))
    blog._store_post(key, {"html": "😀" * 10_000})
    assert key not in blog._post_cache
    key = next(iter(blog._post_cache))
    now[0] += blog.POST_CACHE_TTL + 1
    assert blog._cached_post(key) is None and key not in blog._post_cache


def test_blog_expansion_reports_oversized_post_and_preserves_normal_markdown():
    attack = ("# \n" * 10922 + "😀").encode()
    rendered = blog._render_post("a" * 64, attack)
    assert "too large" in rendered["html"] and len(rendered["html"]) < 100
    normal = blog._render_post("normal", b"# Hello\n\n**World** <script>\n")
    assert "<strong>World</strong>" in normal["html"]
    assert "&lt;script&gt;" in normal["html"]


def test_blog_render_permit_is_held_through_response_write(monkeypatch):
    monkeypatch.setattr(server, "_blog_permit", threading.BoundedSemaphore(1))
    writes = []
    handler = object.__new__(server.StreamHandler)
    handler.path = "/blog"
    monkeypatch.setattr(server, "blog_response", lambda query: (200, "post"))

    def send(status, body, **kwargs):
        acquired = server._blog_permit.acquire(blocking=False)
        if acquired:
            server._blog_permit.release()
        writes.append((status, acquired))
        raise OSError("disconnected")

    handler._send = send
    with pytest.raises(OSError):
        handler.do_GET()
    assert writes == [(200, False)]
    assert server._blog_permit.acquire(blocking=False)
    server._blog_permit.release()


def test_pages_actions_are_immutable_without_changing_deployment_contract():
    from pathlib import Path
    import re

    text = Path(".github/workflows/pages.yml").read_text()
    uses = re.findall(r"uses: (actions/[a-z-]+)@([^\s]+)", text)
    assert len(uses) == 4
    assert all(re.fullmatch("[a-f0-9]{40}", revision) for _, revision in uses)
    assert "path: site" in text and "pages: write" in text and "id-token: write" in text
