import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from scripts import overview

DEPLOY = Path(__file__).resolve().parents[1] / "review" / "deploy"


@pytest.mark.skipif(not shutil.which("caddy"), reason="needs Caddy")
def test_lan_routes_keep_agent_services_on_loopback():
    ip = "192.168.1.240"
    subnet = "192.168.1.0/24"
    config = subprocess.check_output(
        ["caddy", "adapt", "--config", str(DEPLOY / "agents.caddy"), "--adapter", "caddyfile"],
        env=dict(os.environ, OBSERVER_LAN_IP=ip, AURORA_LAN_CIDR=subnet),
    )
    servers = json.loads(config)["apps"]["http"]["servers"]
    ports = {
        port(n)
        for n in range(1, 5)
        for port in (overview.viewer_port, overview.stream_port, overview.console_port)
    }
    assert sorted(s["listen"] for s in servers.values()) == sorted(
        [["127.0.0.1:8088"]] + [[f"{ip}:{p}"] for p in ports | {8089}]
    )
    for server in servers.values():
        port = int(server["listen"][0].split(":")[1])
        site = server["routes"][0]
        if port == 8088:
            assert set(site["match"][0]["host"]) == {"localhost", "127.0.0.1"}
            proxy = site["handle"][0]["routes"][-1]["handle"][-1]
            assert proxy["upstreams"] == [{"dial": "127.0.0.1:18088"}]
            assert proxy["headers"]["request"]["set"]["Host"] == ["127.0.0.1:18088"]
            continue
        assert server["tls_connection_policies"]
        assert set(site["match"][0]["host"]) == {ip, "aurora.home.arpa"}
        routes = site["handle"][0]["routes"]
        deny_lan, deny_method, *proxies = [
            r for r in routes if r["handle"][0]["handler"] != "headers"
        ]
        assert deny_lan["match"][0]["not"][0]["remote_ip"]["ranges"] == [subnet]
        assert deny_lan["handle"][0]["status_code"] == 403
        assert deny_method["match"][0]["not"][0]["method"] == ["GET", "HEAD"]
        assert deny_method["handle"][0]["status_code"] == 405
        handlers = [h for r in proxies for h in r["handle"]]
        upstream = f"127.0.0.1:{port if port in ports else 18088}"
        assert handlers[-1]["upstreams"] == [{"dial": upstream}]
        assert handlers[-1]["headers"]["request"]["set"]["Host"] == [upstream]
        if port in ports:
            assert len(handlers) == 2
            assert handlers[0]["upstreams"] == [{"dial": "127.0.0.1:18088"}]
            assert "Authorization" in handlers[-1]["headers"]["request"]["delete"]
