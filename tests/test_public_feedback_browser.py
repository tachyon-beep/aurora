"""Publication feedback driven through Chrome and the local fixture HTTP endpoint."""

import dataclasses
import json

import pytest

from aurora_public.collect import collect
from aurora_public.newsroom import Newsroom
from tests.test_history_api import Host, request, serving
from tests.test_history_site import CHROME, _Browser, _Page
from tests.test_public_live_site import settings, site

pytestmark = pytest.mark.skipif(not CHROME.exists(), reason="headless Chrome is not installed")


@pytest.fixture(scope="module")
def feedback_site(tmp_path_factory):
    root = tmp_path_factory.mktemp("publication-feedback-browser")
    host = Host(root / "reader")
    host.index()
    blog = root / "blog"
    blog.mkdir()
    (blog / "20261005_120000_000000.md").write_text(
        "# A shared publication\n\nA synthetic publication for feedback verification.\n\n"
        "<script>window.publicationExecuted = true</script>\n"
    )
    with serving({1: host.runtime()}) as upstream:
        config = dataclasses.replace(
            settings(root, host, upstream.server_address[1], blog),
            fixture=True,
            feedback_enabled=True,
        )
        room = Newsroom(config.database, config.world, fixture=True)
        collect(config, room)
        source = room.outputs()[0]
        with site(config, room) as server:
            yield server, source, room


def counts(server, source):
    status, headers, body = request(server, f"/api/outputs/{source['id']}/feedback")
    assert status == 200, body
    assert headers["Cache-Control"] == "no-store"
    result = json.loads(body)
    return {"views": result["views"], "reacts": result["reacts"]}


def open_publication(browser, server, source):
    url = f"http://127.0.0.1:{server.server_address[1]}/outputs/{source['id']}"
    page = _Page(browser, url, 390, 844)
    assert page.run("""
      return !!(await until(() => {
        const button = document.querySelector('#pub-feedback button');
        return button && !button.disabled;
      }));
    """)
    return page


def test_only_publication_open_records_one_view_and_count_reads_do_not_inflate_it(
    feedback_site, tmp_path
):
    server, source, room = feedback_site
    before = counts(server, source)
    browser = _Browser(tmp_path)
    try:
        base = f"http://127.0.0.1:{server.server_address[1]}"
        for route in ("/outputs", "/", "/history?host=1&latest=1"):
            page = _Page(browser, base + route, 390, 844)
            assert page.run("""
              await until(() => document.querySelector('.pub-header'));
              return !document.querySelector('#pub-feedback') &&
                !document.querySelector('script[src^="/public/feedback.js"]');
            """)
            assert counts(server, source) == before
        page = open_publication(browser, server, source)
        opened = counts(server, source)
        assert opened["views"] == before["views"] + 1
        assert opened["reacts"] == before["reacts"]
        for _ in range(5):
            assert counts(server, source) == opened
        assert page.run("""
          await wait(250);
          return !window.publicationExecuted && document.querySelector('h1').textContent === 'A shared publication';
        """)
        assert counts(server, source) == opened
        assert room.snapshot()["edition"] == 0
        assert room.attempts() == []
    finally:
        browser.close()


def test_repeated_reactions_are_explicit_keyboard_accessible_and_update_live_counts(
    feedback_site, tmp_path
):
    server, source, _ = feedback_site
    browser = _Browser(tmp_path)
    try:
        page = open_publication(browser, server, source)
        before = counts(server, source)
        expected = before["reacts"]["thumbsup"] + 2
        page.run("""
          const button = document.querySelector('[data-reaction="thumbsup"]');
          button.focus(); button.click(); button.click();
        """)
        assert page.run(f"""
          return !!(await until(() => document.querySelector('[data-reaction="thumbsup"] .pub-feedback-count').textContent === '{expected}'));
        """)
        heart_before = before["reacts"]["heart"]
        page.run("document.querySelector('[data-reaction=" + '"heart"' + "]').focus();")
        page.press("Enter")
        assert page.run(f"""
          return !!(await until(() => document.querySelector('[data-reaction="heart"] .pub-feedback-count').textContent === '{heart_before + 1}'));
        """)
        state = json.loads(
            page.run("""
          const root = document.querySelector('#pub-feedback');
          return JSON.stringify({
            labels: [...root.querySelectorAll('button')].map(button => button.getAttribute('aria-label')),
            keys: [...root.querySelectorAll('button')].map(button => button.dataset.reaction),
            live: root.querySelector('[role=status]').getAttribute('aria-live'),
            focused: document.activeElement.dataset.reaction,
            status: root.querySelector('[role=status]').textContent,
            width: document.documentElement.scrollWidth, viewport: innerWidth
          });
        """)
        )
        assert state["keys"] == ["thumbsup", "heart", "thinking", "surprised"]
        expected_counts = before["reacts"] | {"thumbsup": expected, "heart": heart_before + 1}
        assert state["labels"] == [
            f"{label}: {expected_counts[key]} {'reaction' if expected_counts[key] == 1 else 'reactions'}"
            for key, label in (
                ("thumbsup", "Like"),
                ("heart", "Love"),
                ("thinking", "Thoughtful"),
                ("surprised", "Surprised"),
            )
        ]
        assert state["live"] == "polite"
        assert state["focused"] == "heart"
        assert "Love:" in state["status"]
        assert state["width"] <= state["viewport"]
        after = counts(server, source)
        assert after["views"] == before["views"]
        assert after["reacts"] == before["reacts"] | {
            "thumbsup": expected,
            "heart": heart_before + 1,
        }
    finally:
        browser.close()


def test_reload_adds_one_view_and_preserves_reactions(feedback_site, tmp_path):
    server, source, _ = feedback_site
    browser = _Browser(tmp_path)
    try:
        page = open_publication(browser, server, source)
        before_reload = counts(server, source)
        browser.call("Page.reload", {}, page._session)
        assert page.run(f"""
          return !!(await until(() => document.querySelector('[data-feedback-views]')?.textContent === '{before_reload["views"] + 1} views'));
        """)
        after_reload = counts(server, source)
        assert after_reload["views"] == before_reload["views"] + 1
        assert after_reload["reacts"] == before_reload["reacts"]
        assert page.run("return document.querySelectorAll('#pub-feedback button').length;") == 4
    finally:
        browser.close()


def test_duplicate_module_initialization_does_not_add_views_or_double_reaction_handlers(
    feedback_site, tmp_path
):
    server, source, _ = feedback_site
    browser = _Browser(tmp_path)
    try:
        page = open_publication(browser, server, source)
        before = counts(server, source)
        assert page.run("""
          const script = document.createElement('script');
          script.type = 'module'; script.src = '/public/feedback.js?duplicate=1';
          const loaded = new Promise((resolve) => {
            script.onload = () => resolve(true); script.onerror = () => resolve(false);
          });
          document.head.append(script);
          return await loaded;
        """)
        assert counts(server, source) == before
        expected = before["reacts"]["thinking"] + 1
        assert page.run(f"""
          document.querySelector('[data-reaction="thinking"]').click();
          return !!(await until(() => document.querySelector('[data-reaction="thinking"] .pub-feedback-count').textContent === '{expected}'));
        """)
        assert page.run("return document.querySelectorAll('#pub-feedback button').length;") == 4
        after = counts(server, source)
        assert after["views"] == before["views"]
        assert after["reacts"]["thinking"] == expected
    finally:
        browser.close()


def test_mutation_errors_remain_gentle_and_are_never_retried(feedback_site, tmp_path, monkeypatch):
    server, source, _ = feedback_site
    before = counts(server, source)
    attempted = []

    def unavailable(source, event, reaction=None):
        attempted.append({"event": event} | ({"reaction": reaction} if reaction else {}))
        raise OSError("Simulated unavailable feedback persistence")

    monkeypatch.setattr(server.RequestHandlerClass.feedback, "record", unavailable)
    browser = _Browser(tmp_path)
    try:
        url = f"http://127.0.0.1:{server.server_address[1]}/outputs/{source['id']}"
        page = _Page(browser, url)
        assert page.run("""
          return !!(await until(() => document.querySelector('[data-feedback-status]')?.textContent.includes('unavailable right now')));
        """)
        page.run("await wait(250);")
        assert attempted == [{"event": "view"}]
        assert page.run("""
          document.querySelector('[data-reaction="surprised"]').click();
          const failed = await until(() => document.querySelector('[data-feedback-status]').textContent.includes('could not be confirmed'));
          await wait(250);
          return !!failed;
        """)
        assert attempted == [{"event": "view"}, {"event": "reaction", "reaction": "surprised"}]
        assert counts(server, source) == before
        assert (
            page.run("return document.querySelector('h1').textContent;") == "A shared publication"
        )
    finally:
        browser.close()
