import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

DEPLOY = Path(__file__).resolve().parents[1] / "review" / "deploy"


@pytest.mark.skipif(not shutil.which("caddy"), reason="needs Caddy")
def test_gateway_uses_only_private_socket_and_overwrites_trusted_peer():
    ip = "192.168.1.240"
    subnet = "192.168.1.0/24"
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
        else:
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
            "X-Aurora-Peer": ["{http.request.remote.host}"],
        }
