"""The history page's static files: what they may contain, and that they render.

The page shows recorded text that the agent wrote, so the static checks pin the rules
that keep that text inert (no HTML sinks, no inline script or style under the CSP, no
remote assets) and the desktop-only layout. The script is a set of ES modules, each
served by name from the server's allow-list. The DOM checks render the page in headless
Chrome against a served, indexed fixture and are skipped where Chrome is not installed.
"""

import fcntl
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from aurora_history import fixtures
from aurora_history.indexer import Indexer
from aurora_history.server import STATIC, HostRuntime
from aurora_history.sources import DirectorySource
from aurora_history.store import Store
from stage.data import parse_epoch
from tests.test_history_api import Host, request, serving

SITE = Path(__file__).resolve().parent.parent / "aurora_history" / "site"
CHROME = Path("/usr/bin/google-chrome")
SCRIPTS = sorted(SITE.glob("*.js"))
TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
}


def _read(name: str) -> str:
    return (SITE / name).read_text(encoding="utf-8")


def test_site_is_split_into_modules():
    names = {path.name for path in SCRIPTS}
    assert {"app.js", "dom.js", "stream.js", "header.js", "navigator.js", "keyboard.js"} <= names


def test_site_has_no_html_injection_sinks():
    for path in SCRIPTS:
        text = path.read_text(encoding="utf-8")
        assert not re.search(r"innerHTML|outerHTML|insertAdjacentHTML|document\.write", text), (
            path.name
        )


def test_site_loads_no_remote_assets():
    for path in sorted(SITE.iterdir()):
        text = path.read_text(encoding="utf-8")
        assert "http://" not in text, path.name
        assert "https://" not in text, path.name


def test_site_is_desktop_only():
    css = _read("style.css")
    for query in re.findall(r"@media[^{]*", css):
        for width in re.findall(r"max-width:\s*(\d+)px", query):
            assert int(width) >= 1000, query
    assert not re.search(r"\bzoom\s*:", css)
    assert not re.search(r"transform:\s*scale", css)
    for path in SCRIPTS:
        script = path.read_text(encoding="utf-8")
        assert not re.search(r"\.zoom\b|transform\s*=\s*[\"'`]scale", script), path.name


def test_index_has_no_inline_script_or_style():
    html = _read("index.html")
    assert not re.search(r"<style\b", html, re.IGNORECASE)
    assert not re.search(r"\sstyle\s*=", html, re.IGNORECASE)
    assert not re.search(r"\son[a-z]+\s*=", html, re.IGNORECASE)
    scripts = re.findall(r"<script\b([^>]*)>(.*?)</script>", html, re.IGNORECASE | re.DOTALL)
    assert len(scripts) == 1, "the page loads one entry module"
    attributes, body = scripts[0]
    assert 'type="module"' in attributes
    assert 'src="/static/app.js"' in attributes
    assert body.strip() == ""
    assert '<link rel="stylesheet" href="/static/style.css">' in html


def test_script_sets_no_inline_style_attributes():
    """The CSP allows CSSOM property writes but not style attributes or style elements."""
    for path in SCRIPTS:
        script = path.read_text(encoding="utf-8")
        assert not re.search(r"setAttribute\(\s*[\"']style[\"']", script), path.name
        assert not re.search(r"createElement\(\s*[\"']style[\"']", script), path.name
        assert not re.search(r"\.style\.cssText\s*=", script), path.name


def test_static_allow_list_names_every_site_file():
    """Each site file is served by its own name and type; nothing else under site/ is."""
    served = {name: kind for name, kind in STATIC.values()}
    on_disk = {path.name for path in SITE.iterdir()}
    assert set(served) == on_disk
    for route, (name, kind) in STATIC.items():
        assert kind == TYPES[Path(name).suffix], route
        expected = "/history" if name == "index.html" else f"/static/{name}"
        assert route == expected
    for path in SCRIPTS:
        for target in re.findall(r"""from\s+["']([^"']+)["']""", path.read_text(encoding="utf-8")):
            assert re.fullmatch(r"\./[a-z]+\.js", target), (path.name, target)
            assert f"/static/{target[2:]}" in STATIC, (path.name, target)


def test_static_files_are_served_with_their_types(served):
    _, server = served
    for route, (name, kind) in STATIC.items():
        status, headers, body = request(server, route)
        assert status == 200, route
        assert headers["Content-Type"] == kind, route
        assert body == (SITE / name).read_bytes(), route


def _dump_dom(url: str, tmp_path: Path, size: str = "1920,1080") -> str:
    result = subprocess.run(
        [
            str(CHROME),
            "--headless=new",
            f"--user-data-dir={tmp_path / 'chrome-profile'}",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-gpu",
            f"--window-size={size}",
            "--virtual-time-budget=8000",
            "--dump-dom",
            url,
        ],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stderr[-2000:]
    return result.stdout


@pytest.fixture(scope="module")
def served(tmp_path_factory):
    host = Host(tmp_path_factory.mktemp("site-dom"))
    host.index()
    host.summarise()
    with serving({1: host.runtime()}) as server:
        yield host, server


@pytest.mark.skipif(not CHROME.exists(), reason="headless Chrome is not installed")
def test_headless_dom_renders_turns_and_boundary(served, tmp_path):
    _, server = served
    port = server.server_address[1]
    dom = _dump_dom(f"http://127.0.0.1:{port}/history?host=1", tmp_path)
    for text in (
        'class="tb',
        "Reply recorded",
        "Life 1",
        "Declared ending",
        "Recorded note",
        "AI summary",
    ):
        assert text in dom, text


@pytest.mark.skipif(not CHROME.exists(), reason="headless Chrome is not installed")
def test_headless_dom_renders_the_structure_later_tasks_extend(served, tmp_path):
    _, server = served
    port = server.server_address[1]
    dom = _dump_dom(f"http://127.0.0.1:{port}/history?host=1", tmp_path)
    assert re.search(r'<nav class="nav[^"]*"[^>]*>', dom)
    assert 'role="tree"' in dom
    assert re.search(r'<aside class="insp[^"]*"', dom)
    assert re.search(r'<article class="tb[^"]*"[^>]*data-key="[0-9a-f]{64}', dom)
    assert re.search(r'class="lifestart[^"]*"[^>]*data-life="first"', dom)
    assert re.search(r'class="boundary[^"]*"[^>]*data-life="first"', dom)
    assert re.search(r'<button[^>]*class="arow[^"]*"[^>]*data-call="[0-9a-f]{64}:call:1"', dom)
    assert "Start of indexed history" in dom
    assert "Boundaries from 4 tombstones" in dom
    assert 'aria-current="location"' in dom
    assert "Summary is written when this life ends" in dom
    assert "No indexed entries for this life" in dom
    assert "Unplaced entries" in dom


@pytest.mark.skipif(not CHROME.exists(), reason="headless Chrome is not installed")
def test_headless_entry_link_opens_its_neighbourhood(served, tmp_path):
    host, server = served
    port = server.server_address[1]
    key = host.key(19)
    dom = _dump_dom(f"http://127.0.0.1:{port}/history?host=1&entry={key}", tmp_path)
    assert f'data-key="{key}"' in dom
    assert re.search(r'id="crumb"[^>]*>(?:(?!</h2>).)*Turn 8', dom, re.DOTALL)


# A long history, read end to end in a driven browser.

LONG_LIVES = 8
LONG_TURNS = 30
SCROLL_THROUGH = """
(async () => {
  const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
  for (let i = 0; i < 200 && !document.querySelector("#stream .tb"); i += 1) await wait(50);
  const stream = document.getElementById("stream");
  const edge = (id) => document.getElementById(id).textContent;
  const seen = new Set();
  let most = 0;
  const look = () => {
    const blocks = stream.querySelectorAll(".tb");
    most = Math.max(most, blocks.length);
    for (const block of blocks) seen.add(block.dataset.key);
  };
  for (const dir of [1, -1]) {
    const end = dir > 0 ? "edge-after" : "edge-before";
    const text = dir > 0 ? "End of indexed history" : "Start of indexed history";
    for (let step = 0; step < 1500; step += 1) {
      const before = stream.scrollTop;
      stream.scrollTop += dir * stream.clientHeight;
      await wait(40);
      look();
      if (stream.scrollTop === before && edge(end).startsWith(text)) break;
    }
  }
  return JSON.stringify({ most, seen: seen.size, top: edge("edge-before") });
})()
"""


def _long_history(root: Path) -> HostRuntime:
    """Lives of 30 turns each, with a sub-call now and then, indexed without summaries."""
    rec = fixtures._Recorder(parse_epoch(fixtures.FIXTURE_BASE))
    for life in range(LONG_LIVES):
        rec.begin_life()
        for turn in range(LONG_TURNS):
            text = f"Life {life + 1} turn {turn + 1}: list the directory."
            rec.turn_entry(text, "", [("list_dir", {"path": "."}, fixtures.LISTING)])
            if turn % 7 == 3:
                rec.single("core", fixtures._count_prompt("one two three"), "3")
        rec.end_life(f"Life {life + 1} ended after {LONG_TURNS} turns.")
    transcripts = root / "transcripts"
    transcripts.mkdir(parents=True)
    lines = b"".join(line + b"\n" for line in rec.lines)
    (transcripts / fixtures.LIVE_NAME).write_bytes(lines)
    tombstones = root / "telemetry" / "work" / "tombstones"
    tombstones.mkdir(parents=True)
    for pid, (epoch, text) in enumerate(rec.tombstones, start=1000):
        path = tombstones / fixtures._tombstone_name(epoch, pid)
        path.write_text(text, encoding="utf-8")
        os.utime(path, (epoch, epoch))
    store = Store(root / "state" / "index.sqlite")
    source = DirectorySource(transcripts, root / "telemetry")
    indexer = Indexer(store, source, root / "state" / "segments")
    assert indexer.cycle()["error"] is None
    return HostRuntime(
        n=1, store=store, indexer=indexer, worker=None, status={"status": "ok", "detail": None}
    )


def _above(fd: int, floor: int) -> int:
    moved = fcntl.fcntl(fd, fcntl.F_DUPFD, floor)
    os.close(fd)
    return moved


# Runs in the child: put the pipe ends on descriptors 3 and 4, then become Chrome.
LAUNCH = "import os, sys; os.dup2(int(sys.argv[1]), 3); os.dup2(int(sys.argv[2]), 4); "
LAUNCH += "os.execv(sys.argv[3], sys.argv[3:])"


class _Browser:
    """Headless Chrome driven over its debugging pipe, so a page can be scrolled.

    Chrome reads protocol commands from descriptor 3 and writes replies to descriptor 4,
    each message ended by a NUL byte.
    """

    def __init__(self, tmp_path: Path):
        to_chrome, self._command = os.pipe()
        self._reply, from_chrome = os.pipe()
        # Keep the child's ends clear of 3 and 4, so placing one cannot close the other.
        to_chrome, from_chrome = (_above(fd, 10) for fd in (to_chrome, from_chrome))
        self._process = subprocess.Popen(
            [
                sys.executable,
                "-c",
                LAUNCH,
                str(to_chrome),
                str(from_chrome),
                str(CHROME),
                "--headless=new",
                "--remote-debugging-pipe",
                "--no-first-run",
                "--no-default-browser-check",
                "--disable-gpu",
                "--window-size=1920,1080",
                f"--user-data-dir={tmp_path / 'chrome-pipe'}",
                "about:blank",
            ],
            pass_fds=(to_chrome, from_chrome),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        os.close(to_chrome)
        os.close(from_chrome)
        self._next = 0
        self._buffer = b""

    def call(self, method: str, params: dict | None = None, session: str | None = None):
        self._next += 1
        message = {"id": self._next, "method": method, "params": params or {}}
        if session:
            message["sessionId"] = session
        os.write(self._command, json.dumps(message).encode() + b"\0")
        while True:
            while b"\0" not in self._buffer:
                chunk = os.read(self._reply, 65536)
                assert chunk, "Chrome closed its debugging pipe"
                self._buffer += chunk
            raw, self._buffer = self._buffer.split(b"\0", 1)
            reply = json.loads(raw)
            if reply.get("id") == self._next:
                assert "error" not in reply, reply
                return reply["result"]

    def close(self):
        os.close(self._command)
        os.close(self._reply)
        self._process.kill()
        self._process.wait(timeout=30)


@pytest.mark.skipif(not CHROME.exists(), reason="headless Chrome is not installed")
def test_reading_the_whole_stream_keeps_the_mounted_turns_bounded(tmp_path):
    runtime = _long_history(tmp_path / "long")
    with serving({1: runtime}, worker_enabled=False) as server:
        url = f"http://127.0.0.1:{server.server_address[1]}/history?host=1"
        browser = _Browser(tmp_path)
        try:
            target = browser.call(
                "Target.createTarget",
                {"url": "about:blank", "newWindow": True, "width": 1920, "height": 1080},
            )
            session = browser.call(
                "Target.attachToTarget", {"targetId": target["targetId"], "flatten": True}
            )["sessionId"]
            # Navigating after attaching means the evaluation runs in the page's document.
            browser.call("Page.navigate", {"url": url}, session)
            result = browser.call(
                "Runtime.evaluate",
                {"expression": SCROLL_THROUGH, "awaitPromise": True, "returnByValue": True},
                session,
            )
        finally:
            browser.close()
    report = json.loads(result["result"]["value"])
    assert report["seen"] == LONG_LIVES * LONG_TURNS
    assert report["most"] <= 60
    assert report["top"] == "Start of indexed history"
