import base64
import http.client
import json
import os
import shutil
import socket
import subprocess
import threading
import time
from pathlib import Path

import pytest

from review.records import RecordResponse
from review.server import Handler, SavedFleet, UnixObserverServer

DEPLOY = Path(__file__).resolve().parents[1] / "review" / "deploy"


@pytest.mark.skipif(not shutil.which("caddy"), reason="needs Caddy")
def test_gateway_uses_only_private_socket_and_overwrites_trusted_peer():
    ip = "192.168.0.10"
    subnet = "192.168.0.0/24"
    config = json.loads(
        subprocess.check_output(
            ["caddy", "adapt", "--config", str(DEPLOY / "Caddyfile")],
            env=dict(os.environ, OBSERVER_LAN_IP=ip, AURORA_LAN_CIDR=subnet),
        )
    )
    assert config["admin"]["disabled"]
    servers = {s["listen"][0]: s for s in config["apps"]["http"]["servers"].values()}
    assert set(servers) == {":8088", ":8089"}
    for addr, server in servers.items():
        assert server["protocols"] == ["h1", "h2"]
        assert server["automatic_https"]["disable_redirects"]
        routes = server["routes"]
        if addr == ":8088":
            assert set(routes[1]["match"][0]["not"][0]["host"]) == {"localhost", "127.0.0.1"}
            assert routes[1]["handle"][0]["status_code"] == 403
            # The port is published on loopback only, so a private peer is the host itself.
            assert server["trusted_proxies"]["source"] == "static"
            assert "0.0.0.0/0" not in server["trusted_proxies"]["ranges"]
            peer = "{http.vars.client_ip}"
        else:
            assert "trusted_proxies" not in server
            peer = "{http.request.remote.host}"
            assert set(routes[0]["match"][0]["host"]) == {ip, "aurora.home.arpa"}
            assert server["tls_connection_policies"][0]["default_sni"] == ip
            assert routes[1]["handle"][0]["routes"][0]["handle"][0]["status_code"] == 403
            routes = routes[0]["handle"][0]["routes"]
            assert routes[1]["match"][0]["not"][0]["remote_ip"]["ranges"] == [subnet]
            assert routes[1]["handle"][0]["status_code"] == 403
        assert routes[-2]["match"][0]["not"][0]["method"] == ["GET", "HEAD"]
        assert routes[-2]["handle"][0]["status_code"] == 405
        proxy = routes[-1]["handle"][0]
        assert proxy["upstreams"] == [{"dial": "unix//run/observer/http.sock"}]
        assert proxy["headers"]["request"]["set"] == {
            "Host": ["observer.internal"],
            "X-Aurora-Peer": [peer],
        }


def free_port():
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


@pytest.fixture
def public_site(tmp_path):
    """The example public proxy, the shipped gateway and an observer, joined as in a deployment."""
    outer, inner, network = free_port(), free_port(), free_port()
    gateway = (DEPLOY / "Caddyfile").read_text()
    gateway = gateway.replace(":8088", f":{inner}").replace(":8089", f":{network}")
    gateway = gateway.replace("/run/observer/http.sock", str(tmp_path / "http.sock"))
    edge = (DEPLOY / "edge.Caddyfile.example").read_text()
    edge = edge.replace("https://aurora.example.org:443", f"http://aurora.example.org:{outer}")
    edge = edge.replace("127.0.0.1:8088", f"127.0.0.1:{inner}")
    edge = "\n".join(line for line in edge.splitlines() if not line.startswith("\ttls "))
    running = {}

    def start(name, text):
        path = tmp_path / name
        path.write_text(text)
        env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path), "XDG_DATA_HOME": str(tmp_path)}
        env |= {"OBSERVER_LAN_IP": "127.0.0.1", "AURORA_LAN_CIDR": "127.0.0.1/32"}
        running[name] = subprocess.Popen(
            ["caddy", "run", "--adapter", "caddyfile", "--config", str(path)],
            env=env,
            stderr=subprocess.DEVNULL,
        )

    def stop(name):
        process = running.pop(name)
        process.terminate()
        process.wait(timeout=10)

    def request(path="/", port=outer, host="aurora.example.org", **headers):
        for _ in range(100):
            try:
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
                names = {name.replace("_", "-"): value for name, value in headers.items()}
                conn.request("GET", path, headers={"Host": host} | names)
                response = conn.getresponse()
                return response.status, response.headers, response.read().decode()
            except ConnectionRefusedError:
                time.sleep(0.1)
        pytest.fail("Caddy did not start")

    start("gateway", gateway)
    start("edge", edge)
    try:
        yield request, stop, inner, tmp_path / "http.sock"
    finally:
        for name in list(running):
            stop(name)


@pytest.mark.skipif(not shutil.which("caddy"), reason="needs Caddy")
def test_wrong_passwords_lock_out_one_visitor_of_the_public_address(public_site, tmp_path):
    request, stop, inner, path = public_site
    (tmp_path / "fleet.json").write_text(json.dumps({"agents": [{"agent": 1, "stage": {}}]}))
    with UnixObserverServer(str(path), Handler) as server:
        server.behind_proxy = True
        server.authorities = {"observer.internal"}
        server.auth = b"Basic " + base64.b64encode(b"observer:fixture")
        server.fleet = SavedFleet(tmp_path)
        server.records = type("Records", (), {"get": lambda *_: RecordResponse.json({})})()
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            right, wrong = server.auth.decode(), "Basic d3Jvbmc="
            for _ in range(20):
                assert request(Cf_Connecting_Ip="203.0.113.5")[0] == 401
            for _ in range(12):
                assert request(Cf_Connecting_Ip="203.0.113.5", Authorization=wrong)[0] == 401
            # An address that the visitor wrote does not help, and other people are not affected.
            locked = {"Cf_Connecting_Ip": "203.0.113.5", "Authorization": right}
            assert request("/api/fleet", X_Forwarded_For="203.0.113.77", **locked)[0] == 429
            assert (
                request("/api/fleet", Cf_Connecting_Ip="203.0.113.6", Authorization=right)[0] == 200
            )
            assert request("/api/fleet", inner, "127.0.0.1", Authorization=right)[0] == 200
            assert set(server.failures) == {"203.0.113.5"}
        finally:
            server.shutdown()


@pytest.mark.skipif(not shutil.which("caddy"), reason="needs Caddy")
def test_visitors_read_a_page_while_the_experiment_is_down(public_site):
    request, stop, inner, _ = public_site
    status, headers, body = request("/", inner, "localhost")
    assert status == 503 and "Aurora is starting" in body and headers["Retry-After"] == "60"
    assert "Aurora is starting" in request()[2]
    stop("gateway")
    status, headers, body = request()
    assert status == 503 and "Aurora is between runs" in body
    assert headers["Content-Type"].startswith("text/html")
    assert headers["Cache-Control"] == "no-store" or "no-store" in headers["Cache-Control"]
