"""Only the public reader's local Overview/Turns control changes its landing mode."""

import json

import pytest

from tests.test_history_site import CHROME, KEYS, _Browser, _Page
from tests.test_public_browser import capture, public_browser_site as _public_browser_site

public_browser_site = _public_browser_site

pytestmark = pytest.mark.skipif(not CHROME.exists(), reason="headless Chrome is not installed")


def selected(page, view):
    return page.run(
        f"""
        const app = await import('/static/app.js');
        const ready = await until(() => app.S.pos && app.S.view === {json.dumps(view)} &&
          new URLSearchParams(location.search).get('view') === {json.dumps(view)});
        if (!ready) throw new Error('Reader view did not settle');
        return app.S.view;
        """
    )


@pytest.mark.parametrize(
    "route,width,height",
    [
        ("/content", 1280, 900),
        ("/history?host=1", 1280, 900),
        ("/content?host=1&rev=1", 1280, 900),
        ("/content", 390, 844),
    ],
)
def test_plain_public_reader_opens_overview_first(
    public_browser_site, tmp_path, route, width, height
):
    server, _, _ = public_browser_site
    browser = _Browser(tmp_path)
    try:
        page = _Page(browser, f"http://127.0.0.1:{server.server_address[1]}{route}", width, height)
        page.resize(width, height)
        assert selected(page, "overview") == "overview"
        state = json.loads(
            page.run("""
            await until(() => document.querySelector('.ov-life'));
            return JSON.stringify({
              tabs: [...document.querySelectorAll('#tabs [role=tab]')].map(x => x.textContent),
              selected: document.querySelector('#tabs [aria-selected=true]').id,
              current: document.querySelector('.pub-nav [aria-current]').textContent,
              nav: [...document.querySelectorAll('.pub-nav a')].map(x => x.textContent),
              overviewHidden: document.getElementById('overview').hidden,
              streamInert: document.getElementById('stream').inert,
              copy: document.getElementById('copylink').textContent});
            """)
        )
        assert state == {
            "tabs": ["Overview", "Turns"],
            "selected": "tab-ov",
            "current": "Content",
            "nav": ["Broadsheet", "About", "Content", "Outputs"],
            "overviewHidden": False,
            "streamInert": True,
            "copy": "Copy link",
        }
        capture(browser, page, f"content-overview-{width}.png")
    finally:
        browser.close()


@pytest.mark.parametrize(
    "selection,view",
    [
        ("view=turns", "turns"),
        ("entry", "turns"),
        ("pinned", "turns"),
        ("life=first", "turns"),
        ("latest=1", "turns"),
        ("unplaced=1", "turns"),
        ("pinned-overview", "overview"),
    ],
)
def test_explicit_turn_and_evidence_links_keep_their_view(
    public_browser_site, tmp_path, selection, view
):
    server, key, _ = public_browser_site
    if selection == "entry":
        selection = f"entry={key}&rev=1"
    elif selection in ("pinned", "pinned-overview"):
        selection = f"entry={key}&pin={key}:call:1&rev=1" + (
            "&view=overview" if view == "overview" else ""
        )
    browser = _Browser(tmp_path)
    try:
        page = _Page(
            browser, f"http://127.0.0.1:{server.server_address[1]}/content?host=1&{selection}"
        )
        assert selected(page, view) == view
        assert page.run("return document.querySelector('#tabs [aria-selected=true]').id;") == (
            "tab-ov" if view == "overview" else "tab-turns"
        )
        assert page.run("return document.getElementById('overview').hidden;") == (
            view != "overview"
        )
        if "entry=" in selection:
            assert page.run("return new URLSearchParams(location.search).get('entry');") == key
        if "pin=" in selection:
            assert page.run(
                "return !!(await until(()=>document.getElementById('insp-body').textContent.includes('Changed line 427')));"
            )
    finally:
        browser.close()


def test_tab_keyboard_order_and_back_forward_preserve_selection(
    public_browser_site, tmp_path, monkeypatch
):
    monkeypatch.setitem(KEYS, "ArrowRight", {"code": "ArrowRight", "windowsVirtualKeyCode": 39})
    monkeypatch.setitem(KEYS, "Home", {"code": "Home", "windowsVirtualKeyCode": 36})
    server, key, _ = public_browser_site
    browser = _Browser(tmp_path)
    try:
        page = _Page(browser, f"http://127.0.0.1:{server.server_address[1]}/content")
        assert selected(page, "overview") == "overview"
        page.run("document.getElementById('tab-ov').focus();")
        page.press("ArrowRight")
        assert page.run("return document.activeElement.id;") == "tab-turns"
        assert (
            page.run("return document.querySelector('#tabs [aria-selected=true]').id;") == "tab-ov"
        )
        page.press("Enter")
        assert selected(page, "turns") == "turns"
        page.press("Home")
        assert page.run("return document.activeElement.id;") == "tab-ov"
        page.press("Enter")
        assert selected(page, "overview") == "overview"
        original = page.run("return location.search;")
        page.run(
            f"""
            const stream = await import('/static/stream.js');
            const overview = await import('/static/overview.js');
            await stream.goTo({{entry: {json.dumps(key)}}}, {{push:true,focus:false}});
            overview.showView('turns');
            """
        )
        assert selected(page, "turns") == "turns"
        page.run("history.back();")
        assert selected(page, "overview") == "overview"
        assert page.run("return location.search;") == original
        page.run("history.forward();")
        assert selected(page, "turns") == "turns"
        assert page.run("return new URLSearchParams(location.search).get('entry');") == key
    finally:
        browser.close()
