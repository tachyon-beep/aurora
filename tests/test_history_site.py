"""The history page's static files: what they may contain, and that they render.

The page shows recorded text that the agent wrote, so the static checks pin the rules
that keep that text inert (no HTML sinks, no inline script or style under the CSP, no
remote assets) and the desktop-only layout. The DOM check renders the page in headless
Chrome against a served, indexed fixture and is skipped where Chrome is not installed.
"""

import re
import subprocess
from pathlib import Path

import pytest

from tests.test_history_api import Host, serving

SITE = Path(__file__).resolve().parent.parent / "aurora_history" / "site"
CHROME = Path("/usr/bin/google-chrome")
FILES = ("index.html", "style.css", "app.js")


def _read(name: str) -> str:
    return (SITE / name).read_text(encoding="utf-8")


def test_site_has_no_html_injection_sinks():
    assert not re.search(r"innerHTML|outerHTML|insertAdjacentHTML|document\.write", _read("app.js"))


def test_site_loads_no_remote_assets():
    for name in FILES:
        text = _read(name)
        assert "http://" not in text, name
        assert "https://" not in text, name


def test_site_is_desktop_only():
    css = _read("style.css")
    for query in re.findall(r"@media[^{]*", css):
        for width in re.findall(r"max-width:\s*(\d+)px", query):
            assert int(width) >= 1000, query
    assert not re.search(r"\bzoom\s*:", css)
    assert not re.search(r"transform:\s*scale", css)
    script = _read("app.js")
    assert not re.search(r"\.zoom\b|transform\s*=\s*[\"'`]scale", script)


def test_index_has_no_inline_script_or_style():
    html = _read("index.html")
    assert not re.search(r"<style\b", html, re.IGNORECASE)
    assert not re.search(r"\sstyle\s*=", html, re.IGNORECASE)
    assert not re.search(r"\son[a-z]+\s*=", html, re.IGNORECASE)
    scripts = re.findall(r"<script\b([^>]*)>(.*?)</script>", html, re.IGNORECASE | re.DOTALL)
    assert scripts, "the page loads its script"
    for attributes, body in scripts:
        assert 'src="/static/app.js"' in attributes
        assert body.strip() == ""
    assert '<link rel="stylesheet" href="/static/style.css">' in html


def test_script_sets_no_inline_style_attributes():
    """The CSP allows CSSOM property writes but not style attributes or style elements."""
    script = _read("app.js")
    assert not re.search(r"setAttribute\(\s*[\"']style[\"']", script)
    assert not re.search(r"createElement\(\s*[\"']style[\"']", script)
    assert not re.search(r"\.style\.cssText\s*=", script)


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
