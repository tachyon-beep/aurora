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
import select
import subprocess
import time
import sys
from pathlib import Path

import pytest

from aurora_history import config, fixtures
from aurora_history.indexer import Indexer
from aurora_history.server import STATIC, HostRuntime
from aurora_history.sources import DirectorySource
from aurora_history.store import Store
from aurora_history.summaries import DemoWriter
from aurora_history.worker import Worker
from stage.data import parse_epoch
from tests.test_history_api import Host, get, request, serving

SITE = Path(__file__).resolve().parent.parent / "aurora_history" / "site"
CHROME = Path(os.environ.get("AURORA_TEST_CHROME", "/usr/bin/google-chrome"))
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
    assert {
        "app.js",
        "dom.js",
        "stream.js",
        "header.js",
        "navigator.js",
        "keyboard.js",
        "preview.js",
        "inspector.js",
        "overview.js",
        "summary.js",
    } <= names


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


def _two_call_turn(host, server) -> str:
    """The fixture's turn with two tool calls (Life 2, Turn 7: write_file, validate)."""
    key = host.key(16)
    names = [action["name"] for action in get(server, f"/api/entry?host=1&key={key}")["actions"]]
    assert names == ["write_file", "validate"]
    return key


def _region(dom: str, start: str, end: str) -> str:
    """The serialised DOM from one marker to the next, so an assertion reads one region."""
    at = dom.index(start)
    return dom[at : dom.index(end, at)]


@pytest.mark.skipif(not CHROME.exists(), reason="headless Chrome is not installed")
def test_headless_pin_link_opens_inspector(served, tmp_path):
    host, server = served
    port = server.server_address[1]
    key = _two_call_turn(host, server)
    url = f"http://127.0.0.1:{port}/history?host=1&entry={key}&pin={key}:call:1"
    dom = _dump_dom(url, tmp_path, "2560,1440")
    aside = re.search(r'<aside class="insp"[^>]*>', dom).group(0)
    assert " hidden" not in aside
    inspector = _region(dom, '<aside class="insp"', "</aside>")
    title = _region(inspector, 'id="insp-title"', "</h2>")
    assert "write_file" in title
    assert "call 1 of 2" in title
    assert "Life 2 · Turn 7" in title
    assert "Bring to reading line" in inspector
    assert "Arguments" in inspector
    assert "line_number" in inspector
    assert "Result first recorded in Turn 8" in inspector
    assert "Changed line 427" in inspector
    for link in ("Input received", "Request as sent", "Record details", "Raw JSON"):
        assert link in inspector, link
    assert "Download full text" in inspector
    assert re.search(r'class="arow[^"]*\bpinned\b[^"]*"[^>]*data-call="' + key + ':call:1"', dom)


@pytest.mark.skipif(not CHROME.exists(), reason="headless Chrome is not installed")
def test_headless_overview_renders_cards(served, tmp_path):
    _, server = served
    port = server.server_address[1]
    dom = _dump_dom(f"http://127.0.0.1:{port}/history?host=1&view=overview", tmp_path)
    assert re.search(
        r'id="tab-ov"[^>]*aria-selected="true"|aria-selected="true"[^>]*id="tab-ov"', dom
    )
    panel = re.search(r'<div class="overview"[^>]*id="overview"[^>]*>', dom).group(0)
    assert " hidden" not in panel
    overview = dom[dom.index('id="overview"') :]
    assert "3 of 3 ended lives have summaries" in overview
    assert "0 partial" in overview
    assert "1 life with no indexed entries" in overview
    assert "AI summary" in overview
    assert "Summary details" in overview
    assert "Read turns" in overview
    assert "No indexed entries for this life" in overview
    assert "Locate current life" in dom
    assert "Read current turn" in dom


@pytest.mark.skipif(not CHROME.exists(), reason="headless Chrome is not installed")
def test_headless_overview_with_summaries_off(tmp_path):
    """The worker is off and nothing was summarised: the state matrix's copy, no counts."""
    host = Host(tmp_path / "off", enabled=False)
    host.index()
    with serving({1: host.runtime()}, worker_enabled=False) as server:
        url = f"http://127.0.0.1:{server.server_address[1]}/history?host=1&view=overview"
        dom = _dump_dom(url, tmp_path)
    overview = dom[dom.index('id="overview"') :]
    coverage = _region(overview, 'id="ov-cov"', "</div>")
    assert "Summaries are off; recorded turns are available." in coverage
    assert "The summary worker must be enabled by the operator." in coverage
    assert "1 life with no indexed entries" in coverage
    assert "ended lives have summaries" not in coverage
    assert "No summary written" in overview
    assert "No indexed entries for this life" in overview
    assert "AI summary" not in overview
    # Said once: the page notice gives way to the coverage line in Overview.
    assert dom.count("Summaries are off; recorded turns are available.") == 1


@pytest.mark.skipif(not CHROME.exists(), reason="headless Chrome is not installed")
def test_headless_missing_life_keeps_one_tree_tab_stop(served, tmp_path):
    _, server = served
    port = server.server_address[1]
    dom = _dump_dom(f"http://127.0.0.1:{port}/history?host=1&life=after:no-such-note.txt", tmp_path)
    assert "Exact record unavailable" in dom
    tree = _region(dom, 'id="tree"', 'class="nav-f"')
    assert "Life 1" in tree
    assert tree.count('tabindex="0"') == 1


@pytest.mark.skipif(not CHROME.exists(), reason="headless Chrome is not installed")
def test_headless_malformed_entry_key_is_unavailable(served, tmp_path):
    _, server = served
    port = server.server_address[1]
    dom = _dump_dom(f"http://127.0.0.1:{port}/history?host=1&entry=not-a-key", tmp_path)
    assert "Exact record unavailable" in dom
    assert "Couldn't load the history" not in dom


@pytest.mark.skipif(not CHROME.exists(), reason="headless Chrome is not installed")
def test_headless_step_buttons_explain_their_boundary(served, tmp_path):
    _, server = served
    port = server.server_address[1]
    dom = _dump_dom(f"http://127.0.0.1:{port}/history?host=1", tmp_path)
    note = _region(dom, 'id="stepnote"', "</span>")
    assert "No earlier turn is indexed" in note
    assert "This is the first indexed life" in note
    for button in ("prev", "prevlife"):
        tag = re.search(rf'<button[^>]*id="{button}"[^>]*>', dom).group(0)
        assert "disabled" in tag
        assert 'aria-describedby="stepnote"' in tag
    assert 'aria-describedby="stepnote"' not in re.search(
        r'<button[^>]*id="next"[^>]*>', dom
    ).group(0)


@pytest.mark.skipif(not CHROME.exists(), reason="headless Chrome is not installed")
def test_headless_navigator_collapses_when_its_width_and_a_stream_do_not_fit(served, tmp_path):
    """The navigator is 260 px below 1,600 px: 260 + 680 needs 940 px, not 220 + 680."""
    _, server = served
    port = server.server_address[1]
    narrow = _dump_dom(f"http://127.0.0.1:{port}/history?host=1", tmp_path, "920,900")
    assert re.search(r'<div class="main[^"]*\bnavcollapsed\b', narrow)
    wide = _dump_dom(f"http://127.0.0.1:{port}/history?host=1", tmp_path, "960,900")
    assert not re.search(r'<div class="main[^"]*\bnavcollapsed\b', wide)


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
    return _indexed(root, rec)


def _indexed(root: Path, rec) -> HostRuntime:
    """A recorder's lines and tombstones written as a host's files, indexed without
    summaries."""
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

    def call(
        self, method: str, params: dict | None = None, session: str | None = None, timeout=60.0
    ):
        """One protocol command and its reply; a reply that does not come within the
        timeout fails the test rather than hanging the suite."""
        self._next += 1
        message = {"id": self._next, "method": method, "params": params or {}}
        if session:
            message["sessionId"] = session
        os.write(self._command, json.dumps(message).encode() + b"\0")
        deadline = time.monotonic() + timeout
        while True:
            while b"\0" not in self._buffer:
                left = deadline - time.monotonic()
                ready, _, _ = select.select([self._reply], [], [], max(left, 0))
                if not ready:
                    raise TimeoutError(f"no reply to {method} within {timeout} s")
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


# Previews and the inspector, driven by real key events.

# Tests that import the page's modules do so only after the page has rendered, so they
# share the instances the page's own entry module created.
UNTIL = """
const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const until = async (check) => {
  for (let i = 0; i < 200; i += 1) {
    const value = check();
    if (value) return value;
    await wait(50);
  }
  return null;
};
"""
KEYS = {
    "Enter": {"code": "Enter", "windowsVirtualKeyCode": 13, "text": "\r"},
    "Escape": {"code": "Escape", "windowsVirtualKeyCode": 27},
    "PageDown": {"code": "PageDown", "windowsVirtualKeyCode": 34},
}


class _Page:
    """One page in a driven browser: evaluate scripts and press keys."""

    def __init__(self, browser: _Browser, url: str, width: int = 1920, height: int = 1080):
        self._browser = browser
        target = browser.call(
            "Target.createTarget",
            {"url": "about:blank", "newWindow": True, "width": width, "height": height},
        )
        self._session = browser.call(
            "Target.attachToTarget", {"targetId": target["targetId"], "flatten": True}
        )["sessionId"]
        # A background target gets no focus events unless focus is emulated.
        browser.call("Emulation.setFocusEmulationEnabled", {"enabled": True}, self._session)
        browser.call("Page.navigate", {"url": url}, self._session)

    def run(self, body: str):
        """Run an async function body (with wait and until in scope); return its value."""
        expression = f"(async () => {{ {UNTIL} {body} }})()"
        result = self._browser.call(
            "Runtime.evaluate",
            {"expression": expression, "awaitPromise": True, "returnByValue": True},
            self._session,
        )
        assert "exceptionDetails" not in result, result
        return result["result"].get("value")

    def mouse(self, x: float, y: float):
        params = {"type": "mouseMoved", "x": x, "y": y}
        self._browser.call("Input.dispatchMouseEvent", params, self._session)

    def wheel(self, x: float, y: float, delta: float):
        """Turn the mouse wheel over a point: a positive delta reads down."""
        params = {"type": "mouseWheel", "x": x, "y": y, "deltaX": 0, "deltaY": delta}
        self._browser.call("Input.dispatchMouseEvent", params, self._session)

    def resize(self, width: int, height: int):
        """Change the viewport, which the page sees as a window resize."""
        params = {"width": width, "height": height, "deviceScaleFactor": 1, "mobile": False}
        self._browser.call("Emulation.setDeviceMetricsOverride", params, self._session)

    def press(self, key: str):
        spec = KEYS[key]
        down = {"type": "keyDown", "key": key, **spec}
        up = {"type": "keyUp", "key": key, "code": spec["code"]}
        up["windowsVirtualKeyCode"] = spec["windowsVirtualKeyCode"]
        self._browser.call("Input.dispatchKeyEvent", down, self._session)
        self._browser.call("Input.dispatchKeyEvent", up, self._session)


@pytest.fixture
def page(served, tmp_path):
    host, server = served
    key = _two_call_turn(host, server)
    url = f"http://127.0.0.1:{server.server_address[1]}/history?host=1&entry={key}"
    browser = _Browser(tmp_path)
    try:
        yield _Page(browser, url), key
    finally:
        browser.close()


FOCUS_ROW = """
const row = await until(() => document.querySelector('.arow[data-call="KEY:call:1"]'));
if (!row) return "no row";
row.focus();
const pv = document.getElementById("pv");
await until(() => !pv.hidden && pv.textContent.includes("Click or press Enter to pin"));
return JSON.stringify({
  focused: document.activeElement === row,
  hidden: pv.hidden,
  role: pv.getAttribute("role"),
  describedby: row.getAttribute("aria-describedby"),
  pvId: pv.id,
  text: pv.textContent,
  focusable: pv.querySelectorAll('a, button, input, select, textarea, [tabindex]:not([tabindex="-1"])').length,
  visibility: getComputedStyle(pv).visibility,
});
"""


@pytest.mark.skipif(not CHROME.exists(), reason="headless Chrome is not installed")
def test_preview_opens_on_focus(page):
    driven, key = page
    report = json.loads(driven.run(FOCUS_ROW.replace("KEY", key)))
    assert report["focused"]
    assert not report["hidden"]
    assert report["role"] == "tooltip"
    assert report["describedby"] == report["pvId"]
    assert report["visibility"] == "visible"
    assert report["focusable"] == 0
    assert "write_file" in report["text"]
    assert "Result · first recorded in Turn 8" in report["text"]


@pytest.mark.skipif(not CHROME.exists(), reason="headless Chrome is not installed")
def test_escape_dismisses_a_preview_without_moving_focus(page):
    driven, key = page
    assert json.loads(driven.run(FOCUS_ROW.replace("KEY", key)))["hidden"] is False
    driven.press("Escape")
    after = json.loads(
        driven.run(
            f"""
            const row = document.querySelector('.arow[data-call="{key}:call:1"]');
            const pv = document.getElementById("pv");
            await until(() => pv.hidden);
            await wait(400);
            return JSON.stringify({{
              hidden: pv.hidden,
              focused: document.activeElement === row,
              describedby: row.getAttribute("aria-describedby"),
            }});
            """
        )
    )
    assert after == {"hidden": True, "focused": True, "describedby": None}


@pytest.mark.skipif(not CHROME.exists(), reason="headless Chrome is not installed")
def test_inspector_returns_focus_to_its_opener(page):
    driven, key = page
    driven.run(FOCUS_ROW.replace("KEY", key))
    driven.press("Enter")
    opened = json.loads(
        driven.run(
            """
            const insp = document.getElementById("insp");
            await until(() => !insp.hidden && insp.textContent.includes("Changed line 427"));
            return JSON.stringify({
              hidden: insp.hidden,
              active: document.activeElement.id,
              title: document.getElementById("insp-title").textContent,
              bring: insp.textContent.includes("Bring to reading line"),
              preview: document.getElementById("pv").hidden,
              link: decodeURIComponent(location.search),
            });
            """
        )
    )
    assert opened["hidden"] is False
    assert opened["active"] == "insp-title"
    assert opened["title"] == "Life 2 · Turn 7 · write_file · call 1 of 2"
    assert opened["bring"]
    assert opened["preview"] is True
    assert f"pin={key}:call:1" in opened["link"]
    driven.press("Escape")
    closed = json.loads(
        driven.run(
            f"""
            const insp = document.getElementById("insp");
            await until(() => insp.hidden);
            const row = document.querySelector('.arow[data-call="{key}:call:1"]');
            return JSON.stringify({{
              hidden: insp.hidden,
              focused: document.activeElement === row,
              link: location.search,
            }});
            """
        )
    )
    assert closed["hidden"] is True
    assert closed["focused"] is True
    assert "pin=" not in closed["link"]


# Fix round 1: the Task 8 review's findings.


def _lives(server) -> list[dict]:
    return get(server, "/api/lives?host=1&start=1&limit=200")["lives"]


MEASURE_ANCHOR = """
const block = await until(() => document.querySelector('.tb[data-key="KEY"]'));
await wait(400);
const stream = document.getElementById("stream");
return JSON.stringify({
  top: block.getBoundingClientRect().top - stream.getBoundingClientRect().top,
  lanes: getComputedStyle(block.querySelector(".tb-b")).gridTemplateColumns.split(" ").length,
  crumb: document.getElementById("crumb").textContent,
});
"""


@pytest.mark.skipif(not CHROME.exists(), reason="headless Chrome is not installed")
def test_resize_keeps_the_reading_anchor(page):
    driven, key = page
    script = MEASURE_ANCHOR.replace("KEY", key)
    wide = json.loads(driven.run(script))
    driven.resize(1440, 900)
    narrow = json.loads(driven.run(script))
    driven.resize(1920, 1080)
    again = json.loads(driven.run(script))
    assert (wide["lanes"], narrow["lanes"]) == (3, 1)
    assert abs(narrow["top"] - wide["top"]) <= 2, (wide, narrow)
    assert abs(again["top"] - wide["top"]) <= 2, (wide, again)
    for state in (wide, narrow, again):
        assert "Life 2" in state["crumb"] and "Turn 7" in state["crumb"]


@pytest.mark.skipif(not CHROME.exists(), reason="headless Chrome is not installed")
def test_a_superseded_navigation_never_moves_the_position(served, page):
    _, server = served
    driven, key = page
    life4 = _lives(server)[3]["identity"]
    report = json.loads(
        driven.run(
            f"""
            await until(() => document.querySelector('.tb[data-key="{key}"]'));
            await wait(300);
            const st = await import("/static/stream.js");
            const far = st.goTo({{ life: {json.dumps(life4)} }}, {{ reload: true }});
            const near = await st.goTo({{ entry: "{key}" }}, {{}});
            const farResult = await far;
            await wait(600);
            return JSON.stringify({{
              near, far: farResult,
              crumb: document.getElementById("crumb").textContent,
              url: decodeURIComponent(location.search),
              loading: document.getElementById("loadstate").hidden,
            }});
            """
        )
    )
    assert report["near"] is True
    assert report["far"] is False
    assert "Life 2" in report["crumb"] and "Turn 7" in report["crumb"]
    assert f"entry={key}" in report["url"]
    assert report["loading"] is True


@pytest.mark.skipif(not CHROME.exists(), reason="headless Chrome is not installed")
def test_citations_are_labelled_by_turn_with_distinct_names(served, page):
    _, server = served
    driven, _ = page
    life2 = _lives(server)[1]["identity"]
    report = json.loads(
        driven.run(
            f"""
            const start = await until(
              () => document.querySelector('.lifestart[data-life={json.dumps(life2)}]'));
            await until(() => start.querySelectorAll("a.cite[data-key]").length);
            await wait(300);
            const st = await import("/static/stream.js");
            const sm = await import("/static/summary.js");
            const {{ S }} = await import("/static/app.js");
            const names = () => [...start.querySelectorAll("a.cite[data-key]")].map(
              (a) => [a.dataset.key, a.textContent, a.getAttribute("aria-label")]);
            const shown = names();
            S.turnOf.clear();
            S.entryLabels.clear();
            sm.relabelCites(document);
            const unknown = names();
            const item = st.ITEM.get(start);
            await sm.labelCitations([[item.life, item.summary]]);
            return JSON.stringify({{ shown, unknown, fetched: names() }});
            """
        )
    )
    shown = report["shown"]
    assert shown
    for _, text, name in shown:
        assert re.fullmatch(r"T\d+", text), text
        assert re.fullmatch(r"Turn \d+", name), name
    keys = {key for key, _, _ in shown}
    assert len({name for _, _, name in report["unknown"]}) == len(keys)
    assert all(text == "Entry" for _, text, _ in report["unknown"])
    assert report["fetched"] == shown


@pytest.mark.skipif(not CHROME.exists(), reason="headless Chrome is not installed")
def test_back_shows_the_pin_state_of_the_restored_entry(served, page):
    host, server = served
    driven, key = page
    later = host.key(19)
    assert get(server, f"/api/entry?host=1&key={later}")["turn"] == 8
    driven.run(FOCUS_ROW.replace("KEY", key))
    driven.press("Enter")
    driven.run(
        f"""
        const insp = document.getElementById("insp");
        await until(() => !insp.hidden && insp.textContent.includes("Changed line"));
        document.getElementById("insp-close").click();
        const st = await import("/static/stream.js");
        await st.goTo({{ entry: "{later}" }}, {{}});
        await wait(200);
        document.querySelector('.arow[data-call="{later}:call:1"]').click();
        await until(() => decodeURIComponent(location.search).includes("pin={later}:call:1"));
        return 1;
        """
    )
    report = json.loads(
        driven.run(
            """
            history.back();
            await wait(1200);
            return JSON.stringify({
              url: decodeURIComponent(location.search),
              hidden: document.getElementById("insp").hidden,
            });
            """
        )
    )
    assert f"entry={key}" in report["url"]
    assert "pin=" not in report["url"]
    assert report["hidden"] is True


@pytest.mark.skipif(not CHROME.exists(), reason="headless Chrome is not installed")
def test_the_first_life_can_be_read_by_index(page):
    driven, _ = page
    report = json.loads(
        driven.run(
            """
            await until(() => document.querySelector("#tree .lifeitem"));
            const header = await import("/static/header.js");
            const { S } = await import("/static/app.js");
            await until(() => S.livesByIx.size);
            S.livesByIx.delete(0);
            for (const node of document.querySelectorAll('.lifestart[data-ix="0"]')) {
              node.removeAttribute("data-ix");
            }
            const life = await header.lifeAt(0);
            return JSON.stringify(life && { ix: life.ix, identity: life.identity });
            """
        )
    )
    assert report == {"ix": 0, "identity": "first"}


@pytest.mark.skipif(not CHROME.exists(), reason="headless Chrome is not installed")
def test_escape_closes_the_inspector_with_focus_elsewhere(page):
    driven, key = page
    driven.run(FOCUS_ROW.replace("KEY", key))
    driven.press("Enter")
    driven.run(
        f"""
        const insp = document.getElementById("insp");
        await until(() => !insp.hidden && document.activeElement.id === "insp-title");
        document.querySelector('.tb[data-key="{key}"] h3').focus();
        return 1;
        """
    )
    driven.press("Escape")
    report = json.loads(
        driven.run(
            f"""
            const insp = document.getElementById("insp");
            await until(() => insp.hidden);
            const heading = document.querySelector('.tb[data-key="{key}"] h3');
            return JSON.stringify({{ hidden: insp.hidden, kept: document.activeElement === heading }});
            """
        )
    )
    assert report == {"hidden": True, "kept": True}


@pytest.mark.skipif(not CHROME.exists(), reason="headless Chrome is not installed")
def test_continue_reading_keeps_focus_on_its_button(tmp_path):
    rec = fixtures._Recorder(parse_epoch(fixtures.FIXTURE_BASE))
    rec.begin_life()
    reasoning = "".join(f"Line {n} of a long note about the listing.\n" for n in range(1200))
    rec.turn_entry(reasoning, "Listed.", [("list_dir", {"path": "."}, fixtures.LISTING)])
    rec.end_life("Listed the directory.")
    runtime = _indexed(tmp_path / "long-field", rec)
    with serving({1: runtime}, worker_enabled=False) as server:
        browser = _Browser(tmp_path)
        try:
            driven = _Page(browser, f"http://127.0.0.1:{server.server_address[1]}/history?host=1")
            report = json.loads(
                driven.run(
                    """
                    const more = await until(() => document.querySelector("#stream .more button"));
                    const text = more.closest(".lane").querySelector(".text");
                    const before = text.textContent.length;
                    more.focus();
                    more.click();
                    await until(() => text.textContent.length > before);
                    await wait(100);
                    return JSON.stringify({
                      grew: text.textContent.length > before,
                      kept: document.activeElement === more,
                      label: more.textContent,
                    });
                    """
                )
            )
        finally:
            browser.close()
    assert report["grew"]
    assert report["kept"], report
    assert report["label"].startswith("Continue reading · page 2 of")


@pytest.mark.skipif(not CHROME.exists(), reason="headless Chrome is not installed")
def test_the_tree_waits_for_the_pointer_before_moving_its_window(tmp_path):
    rec = fixtures._Recorder(parse_epoch(fixtures.FIXTURE_BASE))
    for life in range(60):
        rec.begin_life()
        rec.turn_entry(f"Life {life + 1}: list the directory.", "", [("list_dir", {}, "a.txt")])
        rec.end_life(f"Life {life + 1} listed the directory.")
    runtime = _indexed(tmp_path / "many", rec)
    with serving({1: runtime}, worker_enabled=False) as server:
        last = _lives(server)[-1]["identity"]
        browser = _Browser(tmp_path)
        try:
            driven = _Page(browser, f"http://127.0.0.1:{server.server_address[1]}/history?host=1")
            spot = json.loads(
                driven.run(
                    """
                    const row = await until(() => document.querySelector("#tree .lifeitem .life"));
                    await wait(300);
                    const r = row.getBoundingClientRect();
                    return JSON.stringify({ x: r.left + 20, y: r.top + 10 });
                    """
                )
            )
            driven.mouse(spot["x"], spot["y"])
            held = json.loads(
                driven.run(
                    f"""
                    const st = await import("/static/stream.js");
                    await st.goTo({{ life: {json.dumps(last)} }}, {{ reload: true }});
                    await wait(800);
                    const first = document.querySelector("#tree .lifeitem b").textContent;
                    const hovered = document.getElementById("tree").matches(":hover");
                    return JSON.stringify({{ first, hovered }});
                    """
                )
            )
            driven.mouse(1500, 600)
            moved = driven.run(
                """
                const first = () => document.querySelector("#tree .lifeitem b").textContent;
                await until(() => first() !== "Life 1");
                return first();
                """
            )
        finally:
            browser.close()
    assert held == {"first": "Life 1", "hovered": True}
    assert moved != "Life 1"


@pytest.mark.skipif(not CHROME.exists(), reason="headless Chrome is not installed")
def test_the_browser_client_times_out_rather_than_hanging(tmp_path):
    browser = _Browser(tmp_path)
    try:
        driven = _Page(browser, "about:blank")
        never = {"expression": "new Promise(() => {})", "awaitPromise": True}
        with pytest.raises(TimeoutError):
            browser.call("Runtime.evaluate", never, driven._session, timeout=2)
    finally:
        browser.close()


# Fix round 2: the Task 9 review's findings.


def _evidence_history(root: Path) -> HostRuntime:
    """One life whose calls carry a 40-line source, a long one-line argument, a 20-line
    result and a 3,000-character result written outside the Basic Multilingual Plane."""
    rec = fixtures._Recorder(parse_epoch(fixtures.FIXTURE_BASE))
    rec.begin_life()
    source = "".join(f"line {n}: text\n" for n in range(1, 41))
    listing = "".join(f"file{n}.txt\n" for n in range(1, 21))
    rec.turn_entry("Write the source.", "", [("write_file", {"content": source}, listing)])
    rec.turn_entry("Count the words.", "", [("count_words", {"text": "word " * 600}, "600")])
    rec.turn_entry("Read it back.", "", [("read_file", {}, "\U0001d465" * 3000)])
    rec.turn_entry("Done.", "", [("list_dir", {"path": "."}, fixtures.LISTING)])
    rec.end_life("Wrote the source.")
    return _indexed(root, rec)


def _turn_keys(server) -> list[str]:
    items = get(server, "/api/stream?host=1&start=1&limit=100")["items"]
    return [item["key"] for item in items if item["type"] == "turn"]


def _open(browser, server, query: str):
    return _Page(browser, f"http://127.0.0.1:{server.server_address[1]}/history?host=1{query}")


FAIL_FETCH = """
if (!window.__fetch) window.__fetch = window.fetch;
window.__failing = ROUTE;
window.fetch = (url, opts) => window.__failing && String(url).includes(window.__failing)
  ? Promise.reject(new TypeError("offline")) : window.__fetch(url, opts);
"""


def _failing(route: str) -> str:
    return FAIL_FETCH.replace("ROUTE", json.dumps(route))


def test_summary_rendering_is_shared():
    """Start blocks and Overview cards render summaries through one module."""
    for name in ("stream.js", "overview.js"):
        script = _read(name)
        assert re.search(r'import \{[^}]*\brenderSummary\b[^}]*\} from "\./summary\.js"', script)
        assert "function renderAiSummary" not in script
        assert '"Summary details"' not in script


@pytest.mark.skipif(not CHROME.exists(), reason="headless Chrome is not installed")
def test_closing_the_inspector_in_overview_keeps_focus_on_the_page(served, page):
    _, server = served
    driven, key = page
    life2 = _lives(server)[1]["identity"]
    driven.run(FOCUS_ROW.replace("KEY", key))
    driven.press("Enter")
    driven.run(
        """
        const insp = document.getElementById("insp");
        await until(() => !insp.hidden && insp.textContent.includes("Changed line"));
        document.getElementById("tab-ov").click();
        await until(() => document.querySelector(".ov-life"));
        await wait(300);
        document.getElementById("insp-title").focus();
        return 1;
        """
    )
    driven.press("Escape")
    report = json.loads(
        driven.run(
            f"""
            await until(() => document.getElementById("insp").hidden);
            const a = document.activeElement;
            const card = document.querySelector('.ov-life[data-life={json.dumps(life2)}] h3');
            return JSON.stringify({{ tag: a.tagName, card: a === card }});
            """
        )
    )
    assert report == {"tag": "H3", "card": True}


@pytest.mark.skipif(not CHROME.exists(), reason="headless Chrome is not installed")
def test_closing_returns_focus_to_the_open_pins_remounted_opener(page):
    driven, key = page
    driven.run(FOCUS_ROW.replace("KEY", key))
    driven.press("Enter")
    report = json.loads(
        driven.run(
            f"""
            const insp = document.getElementById("insp");
            await until(() => !insp.hidden && insp.textContent.includes("Changed line"));
            document.querySelector('.arow[data-call="{key}:call:2"]').click();
            await until(() => document.getElementById("insp-title").textContent.includes("validate"));
            const old = document.querySelector('.arow[data-call="{key}:call:2"]');
            const again = old.cloneNode(true);
            old.replaceWith(again);
            document.getElementById("insp-close").click();
            await until(() => insp.hidden);
            const a = document.activeElement;
            return JSON.stringify({{ call: a.dataset.call || null, same: a === again }});
            """
        )
    )
    assert report == {"call": f"{key}:call:2", "same": True}


@pytest.mark.skipif(not CHROME.exists(), reason="headless Chrome is not installed")
def test_headless_summary_details_show_sources_covered_and_cited(served, tmp_path):
    _, server = served
    port = server.server_address[1]
    dom = _dump_dom(f"http://127.0.0.1:{port}/history?host=1&view=overview", tmp_path)
    overview = dom[dom.index('id="overview"') :]
    for text in ("Sources covered", "indexed entries", "Action ledger", "Cited in this summary"):
        assert text in overview, text
    turns = _dump_dom(f"http://127.0.0.1:{port}/history?host=1", tmp_path)
    start = _region(turns, 'class="lifestart"', 'class="tb"')
    assert "Summary details" in start
    assert "Sources covered" in start


@pytest.mark.skipif(not CHROME.exists(), reason="headless Chrome is not installed")
def test_navigator_rows_show_no_pin_hint(page):
    driven, _ = page
    report = json.loads(
        driven.run(
            """
            const pv = document.getElementById("pv");
            const texts = {};
            for (const [name, selector] of [
              ["life", '.lifeitem[data-life="first"]'],
              ["attempt", '.tr[data-kind="attempt"]'],
              ["subcall", '.tr[data-kind="subcall"]'],
              ["turn", '.tr[data-kind="turn"]'],
            ]) {
              const row = await until(() => document.querySelector(selector));
              row.focus();
              await until(() => !pv.hidden && !pv.textContent.includes("Loading preview"));
              await wait(150);
              texts[name] = pv.textContent;
            }
            return JSON.stringify(texts);
            """
        )
    )
    assert set(report) == {"life", "attempt", "subcall", "turn"}
    for name, text in report.items():
        assert text, name
        assert "Click or press Enter to pin" not in text, (name, text)
    assert "AI" in report["life"]
    assert "Attempt" in report["attempt"]


@pytest.mark.skipif(not CHROME.exists(), reason="headless Chrome is not installed")
def test_a_preview_shows_its_bounded_text_in_full(tmp_path):
    runtime = _evidence_history(tmp_path / "evidence")
    with serving({1: runtime}, worker_enabled=False) as server:
        source, words = _turn_keys(server)[:2]
        browser = _Browser(tmp_path)
        try:
            driven = _open(browser, server, f"&entry={source}")
            report = json.loads(
                driven.run(
                    f"""
                    const pv = document.getElementById("pv");
                    const look = async (call) => {{
                      const row = await until(() => document.querySelector(`.arow[data-call="${{call}}"]`));
                      row.focus();
                      await until(() => !pv.hidden && pv.textContent.includes("Click or press Enter"));
                      await wait(150);
                      const cut = [...pv.querySelectorAll("pre")].some((p) => p.scrollHeight > p.clientHeight + 1
                        || p.scrollWidth > p.clientWidth + 1);
                      return {{ text: pv.textContent, cut }};
                    }};
                    const src = await look("{source}:call:1");
                    const one = await look("{words}:call:1");
                    return JSON.stringify({{ src, one }});
                    """
                )
            )
        finally:
            browser.close()
    assert report["src"]["cut"] is False
    assert "showing 12 of 40 lines" in report["src"]["text"]
    assert "showing 8 of 20 lines" in report["src"]["text"]
    assert "line 12: text" in report["src"]["text"]
    assert report["one"]["cut"] is False
    assert "showing the first 1,199 characters" in report["one"]["text"]


@pytest.mark.skipif(not CHROME.exists(), reason="headless Chrome is not installed")
def test_the_accomplishment_line_is_the_last_paragraphs_first_sentence(page):
    driven, _ = page
    report = json.loads(
        driven.run(
            """
            await until(() => document.querySelector("#tree .lifeitem"));
            const sm = await import("/static/summary.js");
            const view = (paragraphs) => ({
              status: "available", coverage: "all", freshness: "current", activity: "idle",
              version: { id: "v1", template: "life-accomplishment/1", written_at: 20,
                         life_ended_at: 10, model: "m", paragraphs, ledger: null, manifest: [] },
            });
            const s = (text) => ({ text, cites: [] });
            const acc = (paragraphs) => [...sm.renderAiSummary(view(paragraphs), null)
              .querySelectorAll(".acc")].map((n) => n.textContent);
            return JSON.stringify({
              one: acc([[s("It listed the directory."), s("It ended.")]]),
              two: acc([[s("It listed the directory.")], [s("It accomplished a listing."), s("It ended.")]]),
            });
            """
        )
    )
    assert report == {"one": ["It listed the directory."], "two": ["It accomplished a listing."]}


@pytest.mark.skipif(not CHROME.exists(), reason="headless Chrome is not installed")
def test_headless_inspector_uses_the_spec_labels(served, tmp_path):
    host, server = served
    port = server.server_address[1]
    changed = None
    for seq in range(1, 29):
        details = get(server, f"/api/entry?host=1&key={host.key(seq)}")
        change = details["tools_change"]
        if change and change["added"]:
            changed = (details["key"], change)
            break
    assert changed is not None
    key, change = changed
    removed = ", ".join(change["removed"]) or "none"
    dom = _dump_dom(
        f"http://127.0.0.1:{port}/history?host=1&entry={key}&pin={key}:details", tmp_path
    )
    inspector = _region(dom, '<aside class="insp"', "</aside>")
    assert f"Added: {', '.join(change['added'])} · Removed: {removed}" in inspector
    raw = _dump_dom(f"http://127.0.0.1:{port}/history?host=1&entry={key}&pin={key}:raw", tmp_path)
    assert "Download full text" in _region(raw, '<aside class="insp"', "</aside>")


@pytest.mark.skipif(not CHROME.exists(), reason="headless Chrome is not installed")
def test_a_failed_comparison_read_offers_retry(tmp_path):
    runtime = _evidence_history(tmp_path / "evidence")
    with serving({1: runtime}, worker_enabled=False) as server:
        source = _turn_keys(server)[0]
        browser = _Browser(tmp_path)
        try:
            driven = _open(browser, server, f"&entry={source}")
            report = json.loads(
                driven.run(
                    f"""
                    const row = await until(() => document.querySelector('.arow[data-call="{source}:call:1"]'));
                    {_failing("/api/preview")}
                    row.click();
                    const insp = document.getElementById("insp");
                    await until(() => insp.textContent.includes("Couldn't load the comparison"));
                    const failed = insp.querySelector(".iedit").textContent;
                    window.__failing = null;
                    [...insp.querySelectorAll(".iedit button")].find((b) => b.textContent === "Retry").click();
                    await until(() => insp.textContent.includes("No earlier recorded write"));
                    return JSON.stringify({{ failed, after: insp.querySelector(".iedit").textContent }});
                    """
                )
            )
        finally:
            browser.close()
    assert "Couldn't load the comparison" in report["failed"]
    assert "Retry" in report["failed"]
    assert "No earlier recorded write" in report["after"]
    assert "Couldn't load" not in report["after"]


@pytest.mark.skipif(not CHROME.exists(), reason="headless Chrome is not installed")
def test_back_is_named_from_the_pin_not_its_render(page):
    driven, key = page
    label = driven.run(
        f"""
        const row = await until(() => document.querySelector('.arow[data-call="{key}:call:1"]'));
        await wait(300);
        {_failing("/api/entry")}
        row.click();
        const insp = document.getElementById("insp");
        await until(() => insp.textContent.includes("Couldn't load this record"));
        window.__failing = null;
        document.querySelector('.arow[data-call="{key}:call:2"]').click();
        await until(() => insp.textContent.includes("agent.py: no syntax errors"));
        return [...insp.querySelectorAll("button")].map((b) => b.textContent).find((t) => t.startsWith("Back"));
        """
    )
    assert label == "Back to write_file"


@pytest.mark.skipif(not CHROME.exists(), reason="headless Chrome is not installed")
def test_copy_never_writes_into_a_closed_inspector(page):
    driven, key = page
    status = driven.run(
        f"""
        const row = await until(() => document.querySelector('.arow[data-call="{key}:call:1"]'));
        row.click();
        const insp = document.getElementById("insp");
        await until(() => insp.textContent.includes("Changed line"));
        if (!window.__fetch) window.__fetch = window.fetch;
        window.fetch = (url, opts) => String(url).includes("/api/field")
          ? new Promise((resolve) => setTimeout(() => resolve(window.__fetch(url, opts)), 600))
          : window.__fetch(url, opts);
        [...insp.querySelectorAll("button")].find((b) => b.textContent === "Copy full text").click();
        document.getElementById("insp-close").click();
        await wait(1500);
        return document.getElementById("insp-status").textContent;
        """
    )
    assert status == ""


@pytest.mark.skipif(not CHROME.exists(), reason="headless Chrome is not installed")
def test_headless_full_text_is_offered_by_code_points(tmp_path):
    runtime = _evidence_history(tmp_path / "evidence")
    with serving({1: runtime}, worker_enabled=False) as server:
        after = _turn_keys(server)[3]
        messages = get(server, f"/api/entry?host=1&key={after}")["input"]["messages"]
        (long,) = [m for m in messages if m["chars"] == 3000]
        assert len(long["text"]) == 2000
        port = server.server_address[1]
        dom = _dump_dom(
            f"http://127.0.0.1:{port}/history?host=1&entry={after}&pin={after}:input", tmp_path
        )
    assert "Full text · 3,000 characters" in _region(dom, '<aside class="insp"', "</aside>")


@pytest.mark.skipif(not CHROME.exists(), reason="headless Chrome is not installed")
def test_citation_labelling_retries_after_a_failed_read(served, page):
    _, server = served
    driven, _ = page
    life2 = _lives(server)[1]["identity"]
    report = json.loads(
        driven.run(
            f"""
            const start = await until(
              () => document.querySelector('.lifestart[data-life={json.dumps(life2)}]'));
            await until(() => start.querySelector("a.cite[data-key]"));
            await wait(300);
            const st = await import("/static/stream.js");
            const sm = await import("/static/summary.js");
            const {{ S }} = await import("/static/app.js");
            const labels = () => [...start.querySelectorAll(".prose a.cite[data-key]")].map((a) => a.textContent);
            S.turnOf.clear();
            S.entryLabels.clear();
            sm.relabelCites(document);
            const item = st.ITEM.get(start);
            {_failing("/api/turns")}
            await sm.labelCitations([[item.life, item.summary]]);
            const failed = labels();
            window.__failing = null;
            await sm.labelCitations([[item.life, item.summary]]);
            return JSON.stringify({{ failed, retried: labels() }});
            """
        )
    )
    assert report["failed"] and all(text == "Entry" for text in report["failed"])
    assert all(re.fullmatch(r"T\d+", text) for text in report["retried"]), report


@pytest.mark.skipif(not CHROME.exists(), reason="headless Chrome is not installed")
def test_citation_labels_page_beyond_two_hundred_rows(tmp_path):
    """A citation of the 207th navigator row of its life is labelled from the second page
    of that life's rows. Nothing else on the page teaches its turn."""
    rec = fixtures._Recorder(parse_epoch(fixtures.FIXTURE_BASE))
    rec.begin_life()
    rec.turn_entry("List the directory.", "", [("list_dir", {"path": "."}, fixtures.LISTING)])
    for _ in range(205):
        rec.single("core", fixtures._count_prompt("one two"), "2")
    rec.turn_entry("List it again.", "", [("list_dir", {"path": "."}, fixtures.LISTING)])
    rec.end_life("Listed the directory twice.")
    runtime = _indexed(tmp_path / "rows", rec)
    with serving({1: runtime}, worker_enabled=False) as server:
        first = get(server, "/api/turns?host=1&life=first&limit=200")
        assert first["has_later"]
        later = get(server, f"/api/turns?host=1&life=first&after={first['rows'][-1]['seq']}")
        (row,) = [r for r in later["rows"] if r["turn"] == 2]
        browser = _Browser(tmp_path)
        try:
            driven = _open(browser, server, "")
            label = driven.run(
                f"""
                await until(() => document.querySelector("#tree .lifeitem"));
                await wait(300);
                const sm = await import("/static/summary.js");
                const {{ S }} = await import("/static/app.js");
                S.turnOf.clear();
                S.entryLabels.clear();
                const cite = {{ type: "entry", key: "{row["key"]}" }};
                const view = {{ version: {{ paragraphs: [[{{ text: "It listed.", cites: [cite] }}]], manifest: [] }} }};
                await sm.labelCitations([[S.lives.get("first"), view]]);
                return sm.citeLabel(cite.key);
                """
            )
        finally:
            browser.close()
    assert label == "T2"


@pytest.mark.skipif(not CHROME.exists(), reason="headless Chrome is not installed")
def test_locating_an_unloaded_life_keeps_open_disclosures_and_cards(served, page):
    _, server = served
    driven, _ = page
    last = _lives(server)[4]["identity"]
    report = json.loads(
        driven.run(
            f"""
            await until(() => document.querySelector("#tree .lifeitem"));
            document.getElementById("tab-ov").click();
            await until(() => document.querySelectorAll(".ov-life").length === 5);
            const ov = await import("/static/overview.js");
            const {{ S }} = await import("/static/app.js");
            const card = (identity) => document.querySelector(`.ov-life[data-life="${{CSS.escape(identity)}}"]`);
            const unload = () => {{
              S.ov.rows = S.ov.rows.slice(0, 4);
              card({json.dumps(last)}).remove();
            }};
            card("first").querySelector("details.sumdetails").open = true;
            unload();
            await ov.locate({json.dumps(last)}, {{ focus: false }});
            const kept = card("first").querySelector("details.sumdetails").open;
            const loaded = !!card({json.dumps(last)});
            unload();
            {_failing("/api/lives")}
            await ov.locate({json.dumps(last)}, {{ focus: false }});
            const jump = document.getElementById("ov-jump");
            return JSON.stringify({{
              kept, loaded, cards: document.querySelectorAll(".ov-life").length,
              retry: !jump.hidden && jump.textContent.includes("Retry loading"),
              stillOpen: card("first").querySelector("details.sumdetails").open,
            }});
            """
        )
    )
    assert report == {"kept": True, "loaded": True, "cards": 4, "retry": True, "stillOpen": True}


@pytest.mark.skipif(not CHROME.exists(), reason="headless Chrome is not installed")
def test_the_turns_tab_adds_no_history_entry(served, page):
    _, server = served
    driven, _ = page
    life4 = _lives(server)[3]["identity"]
    driven.run(
        f"""
        await until(() => document.querySelector("#tree .lifeitem"));
        document.getElementById("tab-ov").click();
        await until(() => document.querySelectorAll(".ov-life").length);
        document.querySelector('.lifeitem[data-life={json.dumps(life4)}]').focus();
        return 1;
        """
    )
    driven.press("Enter")
    report = json.loads(
        driven.run(
            """
            await wait(500);
            const before = history.length;
            document.getElementById("tab-turns").click();
            await until(() => document.getElementById("crumb").textContent.includes("Life 4"));
            await wait(300);
            return JSON.stringify({ before, after: history.length,
              crumb: document.getElementById("crumb").textContent });
            """
        )
    )
    assert report["after"] == report["before"]
    assert "Life 4" in report["crumb"]


# The final fix wave: the whole-change review's and the UX review's findings.


def _many_rows(root: Path) -> HostRuntime:
    """One life of 208 navigator rows: a turn, 205 sub-calls, then two more turns."""
    rec = fixtures._Recorder(parse_epoch(fixtures.FIXTURE_BASE))
    rec.begin_life()
    rec.turn_entry("List the directory.", "", [("list_dir", {"path": "."}, fixtures.LISTING)])
    for _ in range(205):
        rec.single("core", fixtures._count_prompt("one two"), "2")
    rec.turn_entry("List it again.", "", [("list_dir", {"path": "."}, fixtures.LISTING)])
    rec.turn_entry("List it once more.", "", [("list_dir", {"path": "."}, fixtures.LISTING)])
    rec.end_life("Listed the directory three times.")
    return _indexed(root, rec)


def _all_rows(server, life: str = "first") -> list[dict]:
    """Every navigator row of a life, read a page after a page."""
    rows: list[dict] = []
    after = 0
    while True:
        page = get(server, f"/api/turns?host=1&life={life}&after={after}&limit=200")
        rows += page["rows"]
        if not page["has_later"]:
            return rows
        after = rows[-1]["seq"]


DELAY_FETCH = """
if (!window.__fetch) window.__fetch = window.fetch;
window.__slow = ROUTE;
window.fetch = (url, opts) => window.__slow && String(url).includes(window.__slow)
  ? new Promise((resolve) => setTimeout(() => resolve(window.__fetch(url, opts)), 700))
  : window.__fetch(url, opts);
"""


def _slow(route: str) -> str:
    return DELAY_FETCH.replace("ROUTE", json.dumps(route))


@pytest.mark.skipif(not CHROME.exists(), reason="headless Chrome is not installed")
def test_replacing_the_pin_mid_copy_clears_the_copy_status(page):
    driven, key = page
    status = driven.run(
        f"""
        const row = await until(() => document.querySelector('.arow[data-call="{key}:call:1"]'));
        row.click();
        const insp = document.getElementById("insp");
        const status = document.getElementById("insp-status");
        await until(() => insp.textContent.includes("Changed line"));
        {_slow("/api/field")}
        [...insp.querySelectorAll("button")].find((b) => b.textContent === "Copy full text").click();
        await until(() => status.textContent === "Copying the full text");
        document.querySelector('.arow[data-call="{key}:call:2"]').click();
        await wait(1600);
        return status.textContent;
        """
    )
    assert status == ""


@pytest.mark.skipif(not CHROME.exists(), reason="headless Chrome is not installed")
def test_keyboard_paging_keeps_focus_in_the_navigator(tmp_path):
    runtime = _many_rows(tmp_path / "rows")
    with serving({1: runtime}, worker_enabled=False) as server:
        rows = _all_rows(server)
        assert len(rows) == 208
        browser = _Browser(tmp_path)
        try:
            driven = _open(browser, server, "")
            driven.run(
                f"""
                const slot = () => document.querySelector('#tree .tr[data-slot="later"]');
                await until(slot);
                await wait(300);
                // The initial workspace render can replace the first row we saw.
                (await until(slot)).focus();
                {_failing("/api/turns")}
                return 1;
                """
            )
            driven.press("Enter")
            failed = json.loads(
                driven.run(
                    """
                    const slot = () => document.querySelector('#tree .tr[data-slot="later"]');
                    await until(() => slot() && slot().textContent.includes("Retry"));
                    return JSON.stringify({ text: slot().textContent, kept: document.activeElement === slot() });
                    """
                )
            )
            driven.run(f"window.__failing = null; {_slow('/api/turns')} return 1;")
            driven.press("Enter")
            loading = json.loads(
                driven.run(
                    """
                    const slot = () => document.querySelector('#tree .tr[data-slot="later"]');
                    await until(() => slot() && slot().textContent.startsWith("Loading"));
                    return JSON.stringify({ text: slot().textContent, kept: document.activeElement === slot() });
                    """
                )
            )
            moved = json.loads(
                driven.run(
                    f"""
                    const row = () => document.querySelector('#tree .tr[data-key="{rows[200]["key"]}"]');
                    await until(() => row() && document.activeElement === row());
                    const tree = document.getElementById("tree");
                    return JSON.stringify({{
                      focused: document.activeElement === row(),
                      stops: tree.querySelectorAll('[tabindex="0"]').length,
                      slot: !!tree.querySelector('.tr[data-slot="later"]'),
                    }});
                    """
                )
            )
        finally:
            browser.close()
    assert failed == {"text": "Couldn't load later turns · Retry", "kept": True}
    assert loading == {"text": "Loading later turns", "kept": True}
    assert moved == {"focused": True, "stops": 1, "slot": False}


@pytest.mark.skipif(not CHROME.exists(), reason="headless Chrome is not installed")
def test_the_navigator_follows_a_reading_entry_beyond_its_first_rows(tmp_path):
    runtime = _many_rows(tmp_path / "rows")
    with serving({1: runtime}, worker_enabled=False) as server:
        rows = _all_rows(server)
        (turn2,) = [r for r in rows if r["turn"] == 2 and r["kind"] == "turn"]
        assert rows.index(turn2) >= 200
        browser = _Browser(tmp_path)
        try:
            driven = _open(browser, server, f"&entry={turn2['key']}")
            report = json.loads(
                driven.run(
                    f"""
                    const tree = document.getElementById("tree");
                    const row = () => tree.querySelector('.tr[data-key="{turn2["key"]}"]');
                    await until(() => row() && row().getAttribute("aria-current") === "location");
                    await wait(300);
                    const r = row().getBoundingClientRect();
                    const t = tree.getBoundingClientRect();
                    const keyed = tree.querySelectorAll(".tr[data-key]");
                    return JSON.stringify({{
                      reading: row().textContent.includes("Reading"),
                      visible: r.top >= t.top && r.bottom <= t.bottom,
                      earlier: !!tree.querySelector('.tr[data-slot="earlier"]'),
                      first: keyed[0].dataset.key,
                      follow: document.getElementById("follow-state").textContent,
                    }});
                    """
                )
            )
            first = [r["key"] for r in rows].index(report["first"])
            assert first > 0
            driven.run(
                """
                document.querySelector('#tree .tr[data-slot="earlier"]').focus();
                return 1;
                """
            )
            driven.press("Enter")
            earlier = driven.run(
                f"""
                const row = () => document.querySelector('#tree .tr[data-key="{rows[first - 1]["key"]}"]');
                await until(() => row() && document.activeElement === row());
                return document.activeElement.dataset.key;
                """
            )
        finally:
            browser.close()
    assert report["reading"] and report["visible"] and report["earlier"]
    assert report["follow"] == "Following reading position"
    assert earlier == rows[first - 1]["key"]


LONG_NOTE = (
    "Listed the directory and read the listing back to check every name in it. "
    "The word counter registered on the second attempt and returned a count as text. "
    "Validation passed on agent.py before the run ended."
)


@pytest.mark.skipif(not CHROME.exists(), reason="headless Chrome is not installed")
def test_a_boundary_offers_its_full_recorded_note(tmp_path):
    rec = fixtures._Recorder(parse_epoch(fixtures.FIXTURE_BASE))
    rec.begin_life()
    rec.turn_entry("List the directory.", "", [("list_dir", {"path": "."}, fixtures.LISTING)])
    rec.end_life(LONG_NOTE)
    runtime = _indexed(tmp_path / "note", rec)
    with serving({1: runtime}, worker_enabled=False) as server:
        browser = _Browser(tmp_path)
        try:
            driven = _open(browser, server, "")
            report = json.loads(
                driven.run(
                    """
                    const b = await until(() => document.querySelector(".boundary"));
                    const full = b.querySelector("details.fullnote");
                    return JSON.stringify({
                      excerpt: b.querySelector(".note:not(.full)").textContent,
                      summary: full.querySelector("summary").textContent,
                      open: full.open,
                      text: full.querySelector(".note").textContent,
                    });
                    """
                )
            )
        finally:
            browser.close()
    assert report["summary"] == "Show full note"
    assert report["open"] is False
    assert report["text"] == LONG_NOTE
    assert len(report["excerpt"]) < len(LONG_NOTE)


@pytest.mark.skipif(not CHROME.exists(), reason="headless Chrome is not installed")
def test_a_tombstone_citation_opens_the_cited_note_or_says_it_is_unavailable(served, page):
    _, server = served
    driven, _ = page
    life2 = _lives(server)[1]
    report = json.loads(
        driven.run(
            f"""
            const start = await until(
              () => document.querySelector('.lifestart[data-life={json.dumps(life2["identity"])}]'));
            const cite = await until(() => start.querySelector(
              'a.cite[data-go="tombstone"][data-label={json.dumps(life2["ending_label"])}]'));
            await wait(300);
            const boundary = () => document.querySelector(
              '.boundary[data-life={json.dumps(life2["identity"])}]');
            cite.click();
            await until(() => document.activeElement.matches(".boundary .note.full"));
            const full = boundary().querySelector("details.fullnote");
            const opened = {{
              open: full.open,
              inBoundary: boundary().contains(document.activeElement),
              digest: cite.dataset.digest,
              notice: !!boundary().querySelector(".noteversion"),
            }};
            cite.dataset.digest = "0".repeat(64);
            cite.click();
            await until(() => document.activeElement.matches(".noteversion"));
            const other = {{
              open: full.open,
              text: document.activeElement.textContent,
              inBoundary: boundary().contains(document.activeElement),
            }};
            return JSON.stringify({{ opened, other }});
            """
        )
    )
    assert report["opened"] == {
        "open": True,
        "inBoundary": True,
        "digest": report["opened"]["digest"],
        "notice": False,
    }
    assert re.fullmatch(r"[0-9a-f]{64}", report["opened"]["digest"])
    assert report["other"] == {
        "open": False,
        "text": "This version of the note is unavailable",
        "inBoundary": True,
    }


COVERAGE_VIEWS = """
await until(() => document.querySelector("#tree .lifeitem"));
const sm = await import("/static/summary.js");
const view = (coverage, detail) => ({
  status: "available", coverage, freshness: "current", activity: "idle",
  version: { id: "v1", template: "life-accomplishment/1", written_at: 20, life_ended_at: 10,
             model: "m", paragraphs: [[{ text: "It listed the directory.", cites: [] }]],
             ledger: null, coverage_detail: detail,
             manifest: [{ type: "entry", key: "FIRST" }, { type: "entry", key: "PART", partial: true }] },
});
const read = (node) => ({
  badge: node.querySelector(".ai-h .badge").textContent,
  coverage: [...node.querySelectorAll(".facts dt")].find((d) => d.textContent === "Source coverage")
    .nextElementSibling.textContent,
  sources: [...node.querySelector(".sources").children].map((li) => li.textContent),
  keys: [...node.querySelector(".sources").querySelectorAll("a.cite[data-key]")].map((a) => a.dataset.key),
});
const detail = { covered: 40, expected: 52, partly: ["PART"],
                 omitted: [{ first_key: "FIRST", last_key: "LAST", count: 12 }] };
return JSON.stringify({
  partial: read(sm.renderAiSummary(view("partial", detail), null)),
  unrecorded: read(sm.renderAiSummary(view("partial", null), null)),
});
"""


@pytest.mark.skipif(not CHROME.exists(), reason="headless Chrome is not installed")
def test_partial_inputs_say_how_much_was_covered(page):
    driven, key = page
    first, last, part = key, "b" * 64, "c" * 64
    script = COVERAGE_VIEWS.replace("FIRST", first).replace("LAST", last).replace("PART", part)
    report = json.loads(driven.run(script))
    partial = report["partial"]
    assert partial["badge"] == "Partial inputs · 40 of 52 indexed entries covered"
    assert partial["coverage"] == "Partial inputs · 40 of 52 indexed entries covered"
    assert partial["sources"][0] == "40 of 52 indexed entries covered"
    assert re.fullmatch(r"Omitted: T7 – Entry · 12 entries", partial["sources"][1])
    assert partial["sources"][2] == "Partly read: Entry"
    assert partial["keys"] == [first, last, part]
    unrecorded = report["unrecorded"]
    assert unrecorded["badge"] == "Partial inputs"
    note = "coverage details were not recorded for this version"
    assert unrecorded["coverage"] == f"Partial inputs · {note}"
    assert unrecorded["sources"][0] == f"2 indexed entries · {note}"
    assert unrecorded["sources"][1] == "Partly read: Entry"


@pytest.mark.skipif(not CHROME.exists(), reason="headless Chrome is not installed")
def test_a_partial_summary_names_its_omitted_range(tmp_path):
    host = Host(tmp_path / "partial")
    host.index()
    settings = config.Settings(enabled=True, model="demo", chunk_chars=700, max_chunks=2)
    host.worker = Worker(host.store, DemoWriter(), settings, host.indexer.state, host.clock)
    host.summarise()
    with serving({1: host.runtime()}) as server:
        life2 = _lives(server)[1]["identity"]
        summary = get(server, f"/api/lives?host=1&around={life2}&limit=1&summaries=1")
        (row,) = [life for life in summary["lives"] if life["identity"] == life2]
        detail = row["summary"]["version"]["coverage_detail"]
        assert row["summary"]["coverage"] == "partial" and detail["omitted"]
        browser = _Browser(tmp_path)
        try:
            driven = _open(browser, server, "&view=overview")
            report = json.loads(
                driven.run(
                    f"""
                    const card = await until(
                      () => document.querySelector('.ov-life[data-life={json.dumps(life2)}]'));
                    const chips = () => [...card.querySelectorAll(".sources li")]
                      .filter((li) => li.textContent.startsWith("Omitted"))
                      .flatMap((li) => [...li.querySelectorAll("a.cite")]);
                    await until(() => chips().length && chips().every((a) => a.textContent !== "Entry"));
                    return JSON.stringify({{
                      badge: card.querySelector(".ai-h .badge").textContent,
                      first: card.querySelector(".sources li").textContent,
                      omitted: chips().map((a) => [a.dataset.key, a.textContent]),
                    }});
                    """
                )
            )
        finally:
            browser.close()
    covered = f"{detail['covered']} of {detail['expected']} indexed entries covered"
    assert report["badge"] == f"Partial inputs · {covered}"
    assert report["first"] == covered
    (gap,) = detail["omitted"]
    assert [key for key, _ in report["omitted"]] == [gap["first_key"], gap["last_key"]]
    for _, label in report["omitted"]:
        assert re.fullmatch(r"T\d+|(Sub-call|Stream request|Loop entry) \d\d:\d\d", label), label


@pytest.mark.skipif(not CHROME.exists(), reason="headless Chrome is not installed")
def test_closing_brings_an_opener_scrolled_away_back_into_view(page):
    driven, key = page
    report = json.loads(
        driven.run(
            f"""
            const row = await until(() => document.querySelector('.arow[data-call="{key}:call:1"]'));
            await wait(300);
            row.click();
            const insp = document.getElementById("insp");
            await until(() => !insp.hidden && insp.textContent.includes("Changed line"));
            const stream = document.getElementById("stream");
            stream.scrollTop += 3 * stream.clientHeight;
            await wait(400);
            const away = row.getBoundingClientRect().bottom < stream.getBoundingClientRect().top;
            document.getElementById("insp-close").click();
            await until(() => insp.hidden);
            await wait(200);
            const a = document.activeElement;
            const r = a.getBoundingClientRect();
            const box = stream.getBoundingClientRect();
            const head = a.closest(".tb").querySelector(".tb-h").getBoundingClientRect();
            return JSON.stringify({{
              away,
              same: a === row,
              inView: r.top >= box.top && r.bottom <= box.bottom,
              clear: r.top >= head.bottom,
            }});
            """
        )
    )
    assert report == {"away": True, "same": True, "inView": True, "clear": True}


def _long_result(root: Path) -> HostRuntime:
    """One life whose first call has a result of three field pages."""
    rec = fixtures._Recorder(parse_epoch(fixtures.FIXTURE_BASE))
    rec.begin_life()
    text = "".join(f"line {n}: text of the file\n" for n in range(1, 1701))
    rec.turn_entry("Read the file.", "", [("read_file", {}, text)])
    rec.turn_entry("Done.", "", [("list_dir", {"path": "."}, fixtures.LISTING)])
    rec.end_life("Read the file.")
    return _indexed(root, rec)


@pytest.mark.skipif(not CHROME.exists(), reason="headless Chrome is not installed")
def test_load_more_hands_focus_to_the_appended_page(tmp_path):
    runtime = _long_result(tmp_path / "long-result")
    with serving({1: runtime}, worker_enabled=False) as server:
        key = _turn_keys(server)[0]
        pages = get(server, f"/api/field?host=1&key={key}&field=result:1&page=1")["pages"]
        assert pages == 3
        browser = _Browser(tmp_path)
        try:
            driven = _open(browser, server, f"&entry={key}&pin={key}:call:1")
            reports = []
            for _ in range(2):
                driven.run(
                    """
                    const insp = document.getElementById("insp");
                    const more = await until(() => [...insp.querySelectorAll("button")]
                      .find((b) => b.textContent.startsWith("Load more") && !b.hidden));
                    more.focus();
                    return 1;
                    """
                )
                driven.press("Enter")
                reports.append(
                    json.loads(
                        driven.run(
                            """
                            await until(() => document.activeElement.matches(".pagemark"));
                            await wait(100);
                            const a = document.activeElement;
                            const box = document.getElementById("insp-body").getBoundingClientRect();
                            const r = a.getBoundingClientRect();
                            const more = [...document.querySelectorAll("#insp button")]
                              .some((b) => b.textContent.startsWith("Load more") && !b.hidden);
                            const next = a.nextSibling ? a.nextSibling.textContent.slice(0, 12) : "";
                            return JSON.stringify({
                              mark: a.textContent, next,
                              inView: r.top >= box.top && r.bottom <= box.bottom,
                              more,
                            });
                            """
                        )
                    )
                )
        finally:
            browser.close()
    assert reports[0]["mark"] == "page 2 of 3" and reports[0]["inView"] and reports[0]["more"]
    assert reports[1]["mark"] == "page 3 of 3" and reports[1]["inView"]
    assert reports[1]["more"] is False


@pytest.mark.skipif(not CHROME.exists(), reason="headless Chrome is not installed")
def test_choosing_a_life_in_overview_moves_the_position_and_its_link(served, page):
    _, server = served
    driven, key = page
    turns = [r for r in get(server, "/api/turns?host=1&life=first")["rows"] if r["kind"] == "turn"]
    target = turns[1]
    scroll = driven.run(
        f"""
        await until(() => document.querySelector('.tb[data-key="{key}"]'));
        const st = await import("/static/stream.js");
        await st.goTo({{ entry: "{target["key"]}" }}, {{}});
        await wait(300);
        await st.goTo({{ entry: "{key}" }}, {{}});
        await wait(300);
        document.getElementById("tab-ov").click();
        await until(() => document.querySelectorAll(".ov-life").length);
        await wait(300);
        document.querySelector('.lifeitem[data-life="first"]').focus();
        return document.getElementById("stream").scrollTop;
        """
    )
    driven.press("Enter")
    chosen = json.loads(
        driven.run(
            """
            await until(() => document.querySelector('.ov-life.cur[data-life="first"]'));
            await wait(500);
            const app = await import("/static/app.js");
            const marked = document.querySelector('#tree [aria-current="location"]');
            return JSON.stringify({
              url: decodeURIComponent(location.search),
              link: decodeURIComponent(app.pageUrl({ rev: false })),
              markerLife: marked.closest(".lifeitem").dataset.life,
              scroll: document.getElementById("stream").scrollTop,
              crumb: document.getElementById("crumb").textContent,
              read: document.getElementById("ov-read").textContent,
              focusedRow: document.activeElement.dataset.life || null,
              length: history.length,
            });
            """
        )
    )
    shown = json.loads(
        driven.run(
            """
            document.getElementById("tab-turns").click();
            await until(() => document.getElementById("crumb").textContent.includes("Life 1"));
            await wait(400);
            return JSON.stringify({
              crumb: document.getElementById("crumb").textContent,
              url: decodeURIComponent(location.search),
              length: history.length,
            });
            """
        )
    )
    assert f"entry={target['key']}" in chosen["url"] and "view=overview" in chosen["url"]
    assert f"entry={target['key']}" in chosen["link"] and "rev=" not in chosen["link"]
    assert chosen["markerLife"] == "first"
    assert chosen["scroll"] == scroll
    assert "Overview" in chosen["crumb"]
    assert chosen["read"] == "Read current turn · Life 1 / Turn 2"
    assert chosen["focusedRow"] == "first"
    assert "Life 1" in shown["crumb"] and "Turn 2" in shown["crumb"]
    assert f"entry={target['key']}" in shown["url"] and "view=" not in shown["url"]
    assert shown["length"] == chosen["length"]


RESULT_STATE = """
const insp = document.getElementById("insp");
if (!insp) return null;
const result = [...insp.querySelectorAll(".ifield")].find((f) => f.querySelector("h3").textContent === "Result");
return result && JSON.stringify({
  meta: result.querySelector(".ifh .dim").textContent,
  more: !result.querySelector("button.btn.small:not(.tools button)").hidden,
  chars: result.querySelector("pre").textContent.length,
  scroll: document.getElementById("insp-body").scrollTop,
});
"""


@pytest.mark.skipif(not CHROME.exists(), reason="headless Chrome is not installed")
def test_back_and_pin_links_keep_a_fields_loaded_pages(tmp_path):
    runtime = _long_result(tmp_path / "long-result")
    with serving({1: runtime}, worker_enabled=False) as server:
        key = _turn_keys(server)[0]
        browser = _Browser(tmp_path)
        try:
            driven = _open(browser, server, f"&entry={key}&pin={key}:call:1")
            read = json.loads(
                driven.run(
                    """
                    const insp = await until(() => document.getElementById("insp"));
                    const more = () => [...insp.querySelectorAll("button")]
                      .find((b) => b.textContent.startsWith("Load more") && !b.hidden);
                    for (let i = 0; i < 2; i += 1) {
                      const button = await until(more);
                      const pages = insp.querySelectorAll(".pagemark").length;
                      button.click();
                      await until(() => insp.querySelectorAll(".pagemark").length > pages);
                    }
                    await wait(200);
                    const body = document.getElementById("insp-body");
                    body.scrollTop = 1500;
                    await wait(100);
                    const app = await import("/static/app.js");
                    return JSON.stringify({
                      scroll: body.scrollTop,
                      link: decodeURIComponent(app.pageUrl({ rev: false })),
                      address: decodeURIComponent(location.search),
                    });
                    """
                )
            )
            driven.run(
                """
                const insp = document.getElementById("insp");
                [...insp.querySelectorAll(".ilinks button")].find((b) => b.textContent === "Raw JSON").click();
                await until(() => document.getElementById("insp-title").textContent.includes("Raw JSON"));
                await until(() => [...insp.querySelectorAll("button")].find((b) => b.textContent.startsWith("Back")));
                await wait(300);
                [...insp.querySelectorAll("button")].find((b) => b.textContent.startsWith("Back")).click();
                return 1;
                """
            )
            back = json.loads(
                driven.run(
                    f"""
                    const state = () => {{ {RESULT_STATE} }};
                    await until(() => {{ const s = state(); return s && JSON.parse(s).meta.includes("pages 1–3"); }});
                    await until(() => document.getElementById("insp-body").scrollTop > 0);
                    await wait(200);
                    return state();
                    """
                )
            )
            linked = _open(browser, server, read["link"].split("?", 1)[1].replace("host=1", "", 1))
            opened = json.loads(
                linked.run(
                    f"""
                    const state = () => {{ {RESULT_STATE} }};
                    await until(() => {{ const s = state(); return s && JSON.parse(s).meta.includes("pages 1–3"); }});
                    return state();
                    """
                )
            )
        finally:
            browser.close()
    assert "pinpage=3" in read["link"] and "pinpage=3" in read["address"]
    assert back["meta"].endswith("pages 1–3 of 3") and back["more"] is False
    assert abs(back["scroll"] - read["scroll"]) <= 2, (back, read)
    assert opened["meta"] == back["meta"] and opened["more"] is False
    assert opened["chars"] == back["chars"]


@pytest.mark.skipif(not CHROME.exists(), reason="headless Chrome is not installed")
def test_switching_hosts_restores_each_hosts_workspace(tmp_path):
    one, two = Host(tmp_path / "one"), Host(tmp_path / "two", n=2)
    for host in (one, two):
        host.index()
        host.summarise()
    key = one.key(16)
    with serving({1: one.runtime(), 2: two.runtime()}) as server:
        browser = _Browser(tmp_path)
        try:
            port = server.server_address[1]
            url = f"http://127.0.0.1:{port}/history?host=1&entry={key}"
            driven = _Page(browser, url, 1440, 700)
            before = json.loads(
                driven.run(
                    f"""
                    const stream = document.getElementById("stream");
                    const block = await until(() => document.querySelector('.tb[data-key="{key}"]'));
                    await wait(400);
                    stream.scrollTop += 60;
                    await wait(400);
                    const top = block.getBoundingClientRect().top - stream.getBoundingClientRect().top;
                    document.querySelector('.arow[data-call="{key}:call:1"]').click();
                    const insp = document.getElementById("insp");
                    await until(() => insp.textContent.includes("Changed line"));
                    const life1 = document.querySelector('#tree .lifeitem[data-life="first"]');
                    life1.querySelector(".tw").click();
                    await until(() => document.querySelector(
                      '#tree .lifeitem[data-life="first"] [role=group] .tr[data-key]'));
                    document.getElementById("tab-ov").click();
                    const panel = document.getElementById("overview");
                    const card = await until(() => panel.querySelector('.ov-life[data-life="first"]'));
                    await wait(300);
                    card.querySelector("details.sumdetails").open = true;
                    const labelled = () => [...panel.querySelectorAll("a.cite[data-key]")]
                      .every((a) => a.textContent !== "Entry");
                    await until(labelled);
                    panel.scrollTop = 500;
                    await wait(300);
                    const ov = await import("/static/overview.js");
                    const saved = ov.saveOverview();
                    const app = await import("/static/app.js");
                    app.switchHost(2);
                    await until(() => app.S.host === 2 && panel.querySelector(".ov-life"));
                    await wait(500);
                    const away = {{
                      insp: insp.hidden,
                      open: !!panel.querySelector("details.sumdetails[open]"),
                    }};
                    app.switchHost(1);
                    await until(() => app.S.host === 1 && !insp.hidden
                      && insp.textContent.includes("Changed line")
                      && panel.querySelector('.ov-life[data-life="first"] details.sumdetails[open]'));
                    await until(labelled);
                    await wait(500);
                    return JSON.stringify({{ top, saved, away }});
                    """
                )
            )
            back = json.loads(
                driven.run(
                    f"""
                    const ov = await import("/static/overview.js");
                    const app = await import("/static/app.js");
                    const expanded = document.querySelector('#tree .lifeitem[data-life="first"]')
                      .getAttribute("aria-expanded");
                    const restored = {{
                      view: document.getElementById("tab-ov").getAttribute("aria-selected"),
                      anchor: ov.saveOverview().anchor,
                      title: document.getElementById("insp-title").textContent,
                      url: decodeURIComponent(location.search),
                      expanded,
                      key: app.S.pos && app.S.pos.key,
                    }};
                    document.getElementById("tab-turns").click();
                    await wait(500);
                    const stream = document.getElementById("stream");
                    const block = document.querySelector('.tb[data-key="{key}"]');
                    restored.top = block.getBoundingClientRect().top - stream.getBoundingClientRect().top;
                    return JSON.stringify(restored);
                    """
                )
            )
        finally:
            browser.close()
    assert before["away"] == {"insp": True, "open": False}
    assert before["saved"]["anchor"] is not None
    assert back["view"] == "true"
    assert back["anchor"]["identity"] == before["saved"]["anchor"]["identity"]
    assert abs(back["anchor"]["offset"] - before["saved"]["anchor"]["offset"]) <= 2
    assert "write_file" in back["title"] and "call 1 of 2" in back["title"]
    assert f"pin={key}:call:1" in back["url"] and "host=1" in back["url"]
    assert back["expanded"] == "true"
    assert back["key"] == key
    assert abs(back["top"] - before["top"]) <= 2, (before["top"], back["top"])


HEADER_STATE = """
const reader = document.getElementById("reader").getBoundingClientRect();
const rh = document.getElementById("rh").getBoundingClientRect();
const insp = document.getElementById("insp").getBoundingClientRect();
const stream = document.getElementById("stream");
return JSON.stringify({
  release: document.getElementById("reader").classList.contains("release"),
  away: document.getElementById("reader").classList.contains("away"),
  unstick: stream.classList.contains("unstick"),
  shown: Math.round(rh.bottom - reader.top),
  height: Math.round(rh.height),
  inspTop: Math.round(insp.top - reader.top),
  scroll: stream.scrollTop,
  crumb: document.getElementById("crumb").textContent,
});
"""


@pytest.mark.skipif(not CHROME.exists(), reason="headless Chrome is not installed")
def test_header_space_is_released_at_a_short_viewport(tmp_path):
    """1920 x 1080 at 200 % zoom is 960 x 540 CSS px. With a notice the global row and
    the reader header alone exceed a quarter of the height: the turn header stops
    sticking, and the reader header scrolls away while reading down."""
    host = Host(tmp_path / "short")
    host.index()
    host.summarise()
    runtime = host.runtime()
    runtime.status = {"status": "unreachable", "detail": "live: the stage console did not answer"}
    key = host.key(16)
    with serving({1: runtime}) as server:
        port = server.server_address[1]
        url = f"http://127.0.0.1:{port}/history?host=1&entry={key}&pin={key}:call:1"
        browser = _Browser(tmp_path)
        try:
            driven = _Page(browser, url, 960, 540)

            def state():
                return json.loads(driven.run(HEADER_STATE))

            driven.run(
                """
                await until(() => document.getElementById("notice")?.hidden === false);
                const insp = document.getElementById("insp");
                await until(() => !insp.hidden && insp.textContent.includes("Changed line"));
                await wait(600);
                return 1;
                """
            )
            start = state()
            for _ in range(3):
                driven.wheel(300, 420, 120)
            driven.run("await wait(500); return 1;")
            read = state()
            toggled = json.loads(
                driven.run(
                    """
                    const st = await import("/static/stream.js");
                    const app = await import("/static/app.js");
                    const block = () => st.blockAt(st.readingY());
                    const before = { block: block(), key: app.S.pos.key, scroll: document.getElementById("stream").scrollTop };
                    app.setReaderAway(false);
                    await wait(200);
                    const shown = { block: block(), key: app.S.pos.key, scroll: document.getElementById("stream").scrollTop };
                    app.setReaderAway(true);
                    await wait(200);
                    const away = { block: block(), key: app.S.pos.key, scroll: document.getElementById("stream").scrollTop };
                    return JSON.stringify({
                      sameBlock: before.block === shown.block && shown.block === away.block,
                      sameKey: before.key === shown.key && shown.key === away.key,
                      sameScroll: before.scroll === shown.scroll && shown.scroll === away.scroll,
                    });
                    """
                )
            )
            driven.wheel(300, 420, -120)
            driven.run("await wait(400); return 1;")
            up = state()
            driven.run('document.getElementById("stream").focus(); return 1;')
            driven.press("PageDown")
            driven.run("await wait(400); return 1;")
            again = state()
            focused = json.loads(
                driven.run(
                    """
                    const copy = document.getElementById("copylink");
                    copy.focus();
                    await wait(300);
                    const r = copy.getBoundingClientRect();
                    const reader = document.getElementById("reader").getBoundingClientRect();
                    return JSON.stringify({
                      focused: document.activeElement === copy,
                      inView: r.top >= reader.top && r.bottom <= innerHeight,
                    });
                    """
                )
            )
            revealed = state()
            wide = _Page(browser, url, 1920, 1080)
            wide.run(
                """
                await until(() => document.getElementById("notice")?.hidden === false);
                await until(() => document.querySelector(".tb"));
                await wait(600);
                return 1;
                """
            )
            large = json.loads(wide.run(HEADER_STATE))
        finally:
            browser.close()
    assert start["release"] and start["unstick"] and not start["away"]
    assert start["shown"] == start["height"] and start["inspTop"] == start["height"]
    assert read["scroll"] > start["scroll"], "the wheel reached the stream"
    assert read["away"] and read["shown"] <= 0 and read["inspTop"] == 0
    assert toggled == {"sameBlock": True, "sameKey": True, "sameScroll": True}
    assert not up["away"] and up["shown"] == up["height"]
    assert again["away"] and again["scroll"] > up["scroll"]
    assert focused == {"focused": True, "inView": True}
    assert not revealed["away"] and revealed["shown"] == revealed["height"]
    assert revealed["crumb"] == again["crumb"]
    assert not large["release"] and not large["unstick"] and not large["away"]


@pytest.mark.skipif(not CHROME.exists(), reason="headless Chrome is not installed")
def test_a_keyboard_retry_of_a_one_page_field_keeps_focus_on_the_field(page):
    driven, key = page
    driven.run(
        f"""
        const row = await until(() => document.querySelector('.arow[data-call="{key}:call:1"]'));
        await wait(300);
        {_failing("/api/field")}
        row.click();
        const insp = document.getElementById("insp");
        const field = () => [...insp.querySelectorAll(".ifield")]
          .find((f) => f.querySelector("h3").textContent === "Arguments");
        await until(() => field() && field().textContent.includes("Couldn't load this field"));
        window.__failing = null;
        [...field().querySelectorAll("button")].find((b) => b.textContent === "Retry").focus();
        return 1;
        """
    )
    driven.press("Enter")
    report = json.loads(
        driven.run(
            """
            const insp = document.getElementById("insp");
            const field = [...insp.querySelectorAll(".ifield")]
              .find((f) => f.querySelector("h3").textContent === "Arguments");
            await until(() => !field.textContent.includes("Couldn't load"));
            await wait(200);
            const a = document.activeElement;
            const r = a.getBoundingClientRect();
            const box = document.getElementById("insp-body").getBoundingClientRect();
            return JSON.stringify({
              tag: a.tagName,
              heading: a === field.querySelector("h3"),
              inView: r.top >= box.top && r.bottom <= box.bottom,
            });
            """
        )
    )
    assert report == {"tag": "H3", "heading": True, "inView": True}


@pytest.mark.skipif(not CHROME.exists(), reason="headless Chrome is not installed")
def test_a_life_chosen_in_overview_outlasts_a_navigation_still_loading(served, page):
    _, server = served
    driven, key = page
    life5 = _lives(server)[4]["identity"]
    driven.run(
        f"""
        await until(() => document.querySelector('.tb[data-key="{key}"]'));
        await wait(300);
        {_slow("/api/stream")}
        // A Turns navigation to a life that is not mounted, still loading ...
        const st = await import("/static/stream.js");
        window.__pending = st.goTo({{ life: {json.dumps(life5)} }}, {{ reload: true }});
        await until(() => !document.getElementById("loadstate").hidden);
        // ... while the reader opens Overview and chooses Life 1 there.
        document.getElementById("tab-ov").click();
        await until(() => document.querySelectorAll(".ov-life").length);
        document.querySelector('#tree .lifeitem[data-life="first"]').focus();
        return 1;
        """
    )
    driven.press("Enter")
    report = json.loads(
        driven.run(
            """
            const landed = await window.__pending;
            await wait(500);
            const app = await import("/static/app.js");
            return JSON.stringify({
              url: decodeURIComponent(location.search),
              link: decodeURIComponent(app.pageUrl({ rev: false })),
              life: app.S.pos.life,
              current: document.querySelector(".ov-life.cur").dataset.life,
              loading: document.getElementById("loadstate").hidden,
              landed,
            });
            """
        )
    )
    assert "life=first" in report["url"] and "life=first" in report["link"], report
    assert report["life"] == "first" and report["current"] == "first"
    assert report["loading"] is True and report["landed"] is False
