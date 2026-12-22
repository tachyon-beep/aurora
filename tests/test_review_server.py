import base64
import hashlib
import http.client
import json
import threading
from contextlib import contextmanager

import pytest

from review.records import RecordResponse
from review.server import Handler, ObserverServer, SavedFleet, operator_password, visitor


@contextmanager
def observer(tmp_path):
    (tmp_path / "fleet.json").write_text(json.dumps({"agents": [{"agent": 1, "stage": {}}]}))
    with ObserverServer(("127.0.0.1", 0), Handler) as server:
        server.behind_proxy = False
        server.fleet = SavedFleet(tmp_path)
        server.report_path = tmp_path / "review.json"
        server.auth = b"Basic " + base64.b64encode(b"observer:fixture")
        server.authorities = {f"127.0.0.1:{server.server_port}"}

        class Records:
            def get(self, agent, route, params):
                return RecordResponse.json([agent, route, params])

        server.records = Records()
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join(timeout=2)


def test_observer_auth_paths_and_read_only_methods(tmp_path):
    with observer(tmp_path) as server:
        conn = http.client.HTTPConnection(*server.server_address, timeout=3)

        def request(method, path, headers=None):
            conn.request(method, path, headers=headers or {})
            response = conn.getresponse()
            return response.status, response.read()

        auth = {"Authorization": server.auth.decode()}
        assert request("GET", "/api/fleet")[0] == 401
        assert request("GET", "/api/fleet", auth | {"Host": "unknown.example"})[0] == 403
        assert json.loads(request("GET", "/api/fleet", auth)[1])["mode"] == "paused"
        assert request("HEAD", "/ui.js", auth) == (200, b"")
        assert json.loads(request("GET", "/api/agent/10/browse?root=diode", auth)[1]) == [
            10,
            "browse",
            {"root": "diode"},
        ]
        assert request("GET", "/api/agent/0/browse", auth)[0] == 404
        assert request("GET", "/../.env", auth)[0] == 404
        assert json.loads(request("GET", "/api/review", auth)[1])["report"] is None
        assert not server.report_path.exists()
        for method in ["POST", "PUT", "PATCH", "DELETE"]:
            assert request(method, "/api/review", auth)[0] == 405
        conn.close()


def test_a_saved_run_serves_its_residents(tmp_path):
    with observer(tmp_path) as server:
        conn = http.client.HTTPConnection(*server.server_address, timeout=3)
        conn.request("GET", "/api/residents", headers={"Authorization": server.auth.decode()})
        response = conn.getresponse()
        assert response.status == 200
        assert json.loads(response.read())["residents"] == []
        conn.close()


def test_operator_password_is_private_persistent_and_distinct(tmp_path):
    path = tmp_path / "password"
    first = operator_password(path)
    assert len(first) >= 24 and first == operator_password(path)
    assert path.stat().st_mode & 0o777 == 0o600
    assert operator_password(tmp_path / "second") != first


def test_saved_fleet_rejects_missing_agent_ids(tmp_path):
    (tmp_path / "fleet.json").write_text('{"agents":[{"agent":2}]}')
    with pytest.raises(ValueError, match="agents"):
        SavedFleet(tmp_path)


def test_paused_fleet_reconciles_delayed_stage_counts_after_indexing(tmp_path):
    rows = [
        {"agent": n, "stage": {"stats": {"incarnation": 2, "turns_this_life": 1}}}
        for n in range(1, 4)
    ]
    (tmp_path / "fleet.json").write_text(json.dumps({"agents": rows}))

    class Archived:
        def prepare(self):
            pass

        def get(self, n, route, params):
            assert route == "lives" and params["limit"] == "1"
            life = {
                "ordinal": 1 if n == 2 else 2,
                "open": True,
                "inexact": n == 3,
                "turns": 4,
                "self_edits": 1,
                "errors": 3,
            }
            return RecordResponse.json({"lives": [life]})

    saved = SavedFleet(tmp_path)
    saved.prepare(Archived())
    agents = saved.fleet()["agents"]
    assert agents[0]["stage"]["stats"]["turns_this_life"] == 4
    assert agents[0]["stage"]["stats"]["errors_this_life"] == 3
    assert agents[0]["stage"]["stats"]["count_source"] == "archived_transcript"
    assert agents[1:] == rows[1:]


def test_login_throttle_is_per_peer_and_expires(tmp_path, monkeypatch):
    with observer(tmp_path) as server:
        monkeypatch.setattr("review.server.time.monotonic", lambda: 100)
        for _ in range(12):
            assert server.auth_status("one", b"wrong") == 401
        assert server.auth_status("one", server.auth) == 429
        assert server.auth_status("two", server.auth) == 200
        for _ in range(40):
            assert server.auth_status("three", b"") == 401
        assert server.auth_status("three", server.auth) == 200
        monkeypatch.setattr("review.server.time.monotonic", lambda: 161)
        assert server.auth_status("one", server.auth) == 200


def test_wrong_passwords_are_counted_for_a_person_not_for_one_of_their_addresses():
    assert visitor("203.0.113.5") == visitor("::ffff:203.0.113.5") == "203.0.113.5"
    assert visitor("2001:db8:1:2:3::4") == visitor("2001:db8:1:2:ffff::9") == "2001:db8:1:2::/64"
    assert visitor("2001:db8:1:3::4") != visitor("2001:db8:1:2::4")
    assert visitor("fe80::1%eth0") == "fe80::/64" and visitor("gateway") == "gateway"


def test_a_person_without_a_login_reads_words_and_a_script_reads_json(tmp_path):
    with observer(tmp_path) as server:
        conn = http.client.HTTPConnection(*server.server_address, timeout=3)

        def request(path, accept, auth=""):
            conn.request("GET", path, headers={"Accept": accept, "Authorization": auth})
            response = conn.getresponse()
            return response.status, response.headers, response.read().decode()

        page = "text/html,application/xhtml+xml"
        status, headers, body = request("/", page)
        assert status == 401 and headers["WWW-Authenticate"].startswith("Basic ")
        assert "needs a name and a password" in body and "{" not in body.split("</style>")[1]
        style = body.split("<style>")[1].split("</style>")[0].encode()
        digest = base64.b64encode(hashlib.sha256(style).digest()).decode()
        assert f"style-src 'sha256-{digest}'" in headers["Content-Security-Policy"]
        assert "default-src 'self'" in headers["Content-Security-Policy"]
        assert json.loads(request("/api/fleet", page)[2]) == {"error": "operator_sign_in_required"}
        for _ in range(12):
            assert request("/", page, "Basic wrong")[0] == 401
        status, headers, body = request("/", page, server.auth.decode())
        assert status == 429 and "too many wrong passwords" in body
        assert headers["Retry-After"] == "60"
        assert json.loads(request("/", "*/*", server.auth.decode())[2]) == {
            "error": "too_many_attempts"
        }
        conn.close()


def test_review_url_reads_only_saved_editions_and_serves_local_art(tmp_path):
    from review import editions

    with observer(tmp_path) as server:
        editions.publish(server.report_path, {"cutoff": 100, "headline": "Early"})
        editions.publish(server.report_path, {"cutoff": 101, "headline": "Late"})
        conn = http.client.HTTPConnection(*server.server_address, timeout=3)

        def read(path):
            conn.request("GET", path, headers={"Authorization": server.auth.decode()})
            response = conn.getresponse()
            return response.status, response.getheader("Content-Type"), response.read()

        latest = json.loads(read("/api/review")[2])
        assert latest["report"]["headline"] == "Late"
        assert latest["editions"] == ["100000000", "101000000"]
        assert not latest["running"]
        early = json.loads(read("/api/review?edition=100000000")[2])
        assert early["report"]["headline"] == "Early"
        assert early["selected"] == "100000000"
        assert read("/api/review?edition=../other")[0] == 404
        assert read("/api/review?edition=9999")[0] == 404
        status, mime, artwork = read("/harbour.svg")
        assert status == 200 and mime.startswith("image/svg+xml")
        assert b"<svg" in artwork and b"<script" not in artwork
        conn.close()
