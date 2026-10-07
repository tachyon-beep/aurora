"""The unified reader and public routes in the repository's offline Chrome harness."""

import base64
import dataclasses
import json
import os
from pathlib import Path

import pytest

from aurora_public.collect import collect
from aurora_public.newsroom import Newsroom
from tests.test_history_api import Host, serving
from tests.test_history_site import CHROME, _Browser, _Page
from tests.test_public_live_site import settings, site

pytestmark = pytest.mark.skipif(not CHROME.exists(), reason="headless Chrome is not installed")


@pytest.fixture(scope="module")
def public_browser_site(tmp_path_factory):
    root = tmp_path_factory.mktemp("public-browser")
    host = Host(root / "reader")
    host.index()
    host.summarise()
    blog = root / "blog"
    blog.mkdir()
    (blog / "20261005_120000_000000.md").write_text(
        "# A note for the next life\n\nSynthetic publication for browser verification.\n\n"
        "| Task | State |\n| --- | --- |\n| Counter | Under observation |\n\n"
        "<script>window.fixtureInjection = true</script>\n"
    )
    with serving({1: host.runtime()}) as upstream:
        config = dataclasses.replace(
            settings(root, host, upstream.server_address[1], blog), fixture=True
        )
        room = Newsroom(config.database, config.world, fixture=True)
        collect(config, room)
        key = host.key(16)
        source = next(s for s in room.sources() if s.get("key") == key)
        room.apply(
            [
                {
                    "action": "publish",
                    "slug": "recorded-edit",
                    "headline": "A recorded edit takes shape",
                    "standfirst": "A synthetic report backed by the indexed fixture.",
                    "body": [
                        "This is a synthetic QA story, not a report from the running experiment."
                    ],
                    "topic": "Tools",
                    "kind": "lead",
                    "source_ids": [source["id"]],
                }
            ],
            expected_edition=0,
            expected_state_version=0,
        )
        with site(config, room) as server:
            yield server, key, room


def capture(browser, page, name):
    directory = os.environ.get("AURORA_PUBLIC_QA_ARTIFACTS")
    if directory:
        destination = Path(directory)
        destination.mkdir(parents=True, exist_ok=True)
        result = browser.call("Page.captureScreenshot", {"format": "png"}, page._session)
        (destination / name).write_bytes(base64.b64decode(result["data"]))


@pytest.mark.parametrize(
    "width,height", [(1280, 720), (390, 844), (320, 720), (768, 1024), (960, 540)]
)
def test_integrated_reader_fits_viewport_and_preserves_pinned_deep_links(
    public_browser_site, tmp_path, width, height
):
    server, key, _ = public_browser_site
    url = f"http://127.0.0.1:{server.server_address[1]}/content?host=1&entry={key}&pin={key}:call:1"
    browser = _Browser(tmp_path)
    try:
        page = _Page(browser, url, width, height)
        page.resize(width, height)
        state = json.loads(
            page.run("""
            await until(() => document.querySelector('#insp-body')?.textContent.includes('Changed line 427'));
            await wait(150);
            const r = (id) => document.getElementById(id).getBoundingClientRect();
            return JSON.stringify({width:innerWidth,height:innerHeight,path:location.pathname,
              query:location.search, title:document.getElementById('insp-title').textContent,
              selected:document.querySelector('.pub-nav [aria-current]').textContent,
              pageWidth:document.documentElement.scrollWidth,pageHeight:document.documentElement.scrollHeight,
              inspectorRight:r('insp').right,readerBottom:r('stream').bottom,
              readerHeight:r('stream').height,main:!!document.querySelector('[role=main]')});
        """)
        )
        assert (state["width"], state["height"]) == (width, height)
        assert state["path"] == "/history"
        assert f"entry={key}" in state["query"] and "pin=" in state["query"]
        assert state["selected"] == "Content" and state["main"]
        assert "write_file" in state["title"]
        capture(browser, page, f"content-{width}x{height}.png")
        assert state["pageWidth"] <= width + 1 and state["pageHeight"] <= height + 1, state
        assert state["inspectorRight"] <= width + 1 and state["readerBottom"] <= height + 1
        assert state["readerHeight"] >= 100
        capture(browser, page, f"content-{width}x{height}.png")
        page.run(
            "document.getElementById('insp-close').click(); document.getElementById('keyhelp').focus();"
        )
        page.press("Enter")
        assert page.run("return !!(await until(() => !document.getElementById('help').hidden));")
        page.press("Escape")
        if page.run("return !document.getElementById('help').hidden;"):
            # Reader shortcuts dismiss a hover preview before the help dialog.
            page.press("Escape")
        assert page.run("return document.getElementById('help').hidden;")
    finally:
        browser.close()


@pytest.mark.parametrize("width,height", [(1280, 720), (390, 844), (320, 720)])
def test_public_navigation_and_output_evidence_are_keyboard_accessible(
    public_browser_site, tmp_path, width, height
):
    server, _, room = public_browser_site
    base = f"http://127.0.0.1:{server.server_address[1]}"
    browser = _Browser(tmp_path)
    try:
        page = _Page(browser, base + "/", width, height)
        page.resize(width, height)
        report = json.loads(
            page.run("""
          await until(()=>document.querySelector('.pub-lead'));
          return JSON.stringify({width:innerWidth,scroll:document.documentElement.scrollWidth,
             selected:document.querySelector('[aria-current=page]').textContent,
             first:document.querySelector('a').textContent, fixture:document.querySelector('.pub-badge').textContent});
        """)
        )
        assert report["width"] == width and report["scroll"] <= width
        assert report["selected"] == "Broadsheet" and report["first"] == "Skip to content"
        assert "synthetic" in report["fixture"]
        capture(browser, page, f"broadsheet-{width}x{height}.png")
        page.run("document.querySelector('.pub-nav a[href=\"/outputs\"]').focus();")
        page.press("Enter")
        assert page.run("return !!(await until(()=>document.querySelector('.pub-output h2 a')));")
        page.run("document.querySelector('.pub-output h2 a').focus();")
        page.press("Enter")
        content = json.loads(
            page.run("""
          await until(()=>document.querySelector('.pub-prose details'));
          return JSON.stringify({width:innerWidth,scroll:document.documentElement.scrollWidth,
             text:document.body.textContent, script:!!window.fixtureInjection,
             selected:document.querySelector('[aria-current=page]').textContent});
        """)
        )
        assert content["selected"] == "Outputs" and not content["script"]
        assert "author unverified" in content["text"]
        assert content["scroll"] <= width
        capture(browser, page, f"output-{width}x{height}.png")
        page.run("document.querySelector('summary').focus();")
        page.press("Enter")
        assert page.run("return document.querySelector('details').open;")
        assert room.snapshot()["edition"] == 1
    finally:
        browser.close()
