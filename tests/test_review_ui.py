import json
from pathlib import Path

import pytest

from tests.test_history_site import CHROME, _dump_dom


@pytest.mark.skipif(not CHROME.exists(), reason="headless Chrome is not installed")
def test_shared_press_displays_recent_text_and_images_as_data(tmp_path):
    assets = Path(__file__).resolve().parents[1] / "review"
    page = (assets / "page.html").read_text()
    fixture = tmp_path / "index.html"
    script = """<script>
    window.fetch = async (url) => {
      if (url === "/api/fleet") return Response.json({mode: "live",
        agents: [{agent: 1, model: "fixture", stage: {stats: {}}}]});
      if (url.includes("/browse?root=diode&path=press")) return Response.json({entries: [
        {name: "ink.md", mtime: 1, size: 32}, {name: "tide.png", mtime: 2, size: 1234},
        {name: "omit.html", mtime: 4}, {name: "folder.md", is_dir: true, mtime: 9}
      ]});
      if (url.includes("/file?root=diode&path=press%2Fink.md"))
        return Response.json({content: "<em>High water</em>"});
      return Response.json({roots: [], feeds: [], posts: [], page: 1});
    };
    </script><script defer src="ui.js"></script>"""
    fixture.write_text(
        page.replace('<script defer src="/ui.js"></script>', script).replace(
            'href="/ui.css"', 'href="ui.css"'
        )
    )
    for name in ("ui.js", "ui.css"):
        (tmp_path / name).write_bytes((assets / name).read_bytes())
    dom = _dump_dom(fixture.as_uri() + "#fleet", tmp_path)
    press = dom.split('<div class="press-grid">', 1)[1].split("</section>", 1)[0]
    assert press.index("tide.png") < press.index("ink.md")
    assert "/media?root=diode&amp;path=press%2Ftide.png" in press
    assert "&lt;em&gt;High water&lt;/em&gt;" in press
    assert "omit.html" not in press and "folder.md" not in press


@pytest.mark.skipif(not CHROME.exists(), reason="headless Chrome is not installed")
def test_provider_summary_is_visible_when_agent_overview_opens(tmp_path):
    assets = Path(__file__).resolve().parents[1] / "review"
    turn = {"reasoning": "Reasoning summary\n\nA visible observation."}
    agent = {
        "agent": 1,
        "model": "gpt-6.1-terra",
        "effort": "xhigh",
        "stage": {"stats": {}, "turns": [turn]},
    }
    fleet = json.dumps({"mode": "live", "agents": [agent]})
    page = (
        (assets / "page.html")
        .read_text()
        .replace(
            '<script defer src="/ui.js"></script>',
            f"<script>window.fetch = async () => Response.json({fleet});</script>"
            '<script defer src="ui.js"></script>',
        )
    )
    (tmp_path / "ui.js").write_bytes((assets / "ui.js").read_bytes())
    (tmp_path / "ui.css").write_bytes((assets / "ui.css").read_bytes())
    fixture = tmp_path / "index.html"
    fixture.write_text(
        page.replace('href="/ui.css"', 'href="ui.css"').replace(
            "</body>",
            """<script>new MutationObserver(() => {
          const paragraph = document.querySelector(".reasoning-summary p");
          document.body.dataset.summaryVisible = Boolean(paragraph &&
            !paragraph.closest("details:not([open])") && paragraph.getBoundingClientRect().height);
        }).observe(document.body, {childList: true, subtree: true});</script></body>""",
        )
    )
    dom = _dump_dom(fixture.as_uri() + "#agent/1/overview", tmp_path)
    assert "gpt-6.1-terra · xhigh" in dom
    assert "<p>A visible observation.</p>" in dom
    assert 'data-summary-visible="true"' in dom


@pytest.mark.skipif(not CHROME.exists(), reason="headless Chrome is not installed")
def test_live_review_picks_up_a_saved_report_without_relabeling_it(tmp_path):
    assets = Path(__file__).resolve().parents[1] / "review"
    fixture = tmp_path / "index.html"
    page = (assets / "page.html").read_text()
    script = """<script>
    let reviews = 0;
    window.fetch = async (url) => Response.json(url === "/api/fleet"
      ? {mode: "live", agents: []}
      : {report: ++reviews === 1 ? null : {
        model: "gpt-6.2-astra", effort: "medium", cutoff: 123,
        trends: ["The agents compared notes."], agents: []
      }});
    const defer = window.setTimeout;
    window.setTimeout = (fn, ms) => defer(fn, reviews === 1 ? 50 : ms);
    </script><script defer src="ui.js"></script>"""
    fixture.write_text(
        page.replace('<script defer src="/ui.js"></script>', script)
        .replace('href="/ui.css"', 'href="ui.css"')
        .replace(
            "</body>", '<script>document.getElementById("review-link").focus()</script></body>'
        )
    )
    (tmp_path / "ui.js").write_bytes((assets / "ui.js").read_bytes())
    (tmp_path / "ui.css").write_bytes((assets / "ui.css").read_bytes())
    dom = _dump_dom(fixture.as_uri() + "#review", tmp_path)
    assert "<p>The agents compared notes.</p>" in dom
    assert 'id="subtitle">gpt-6.2-astra · medium reasoning' in dom
