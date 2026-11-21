import json
from pathlib import Path

import pytest

from tests.test_history_site import CHROME, _dump_dom


@pytest.mark.skipif(not CHROME.exists(), reason="headless Chrome is not installed")
def test_provider_summary_is_visible_when_agent_overview_opens(tmp_path):
    assets = Path(__file__).resolve().parents[1] / "review"
    turn = {"reasoning": "Reasoning summary\n\nA visible observation."}
    agent = {"agent": 1, "stage": {"stats": {}, "turns": [turn]}}
    fleet = json.dumps({"mode": "paused", "agents": [agent]})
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
    assert "<p>A visible observation.</p>" in dom
    assert 'data-summary-visible="true"' in dom
