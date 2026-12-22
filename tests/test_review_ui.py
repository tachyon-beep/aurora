import json
from pathlib import Path

import pytest

from tests.test_history_site import CHROME, _dump_dom


def render(tmp_path, route, script, *, size="1440,900"):
    assets = Path(__file__).resolve().parents[1] / "review"
    page = (assets / "page.html").read_text()
    for asset in assets.iterdir():
        if asset.suffix in {".css", ".js", ".svg"}:
            (tmp_path / asset.name).write_bytes(asset.read_bytes())
            page = page.replace(f'"/{asset.name}"', f'"{asset.name}"')
    fixture = tmp_path / "index.html"
    fixture.write_text(page.replace("</body>", f"<script>{script}</script></body>"))
    return _dump_dom(fixture.as_uri() + route, tmp_path, size)


@pytest.mark.skipif(not CHROME.exists(), reason="headless Chrome is not installed")
@pytest.mark.parametrize(
    "route",
    ["", "#fleet", "#agent/3/overview", "#press", "#outputs", "#agent/1/telemetry"],
)
def test_solo_dashboard_omits_roster_and_press(tmp_path, route):
    script = """
    window.fetch = async (url) => {
      if (url.includes("path=press") || url.includes("/agent/3/") || url.includes("diag/streams"))
        document.body.dataset.unwanted = "true";
      if (url === "/api/fleet") return Response.json({mode: "live", run_id: "run",
        agents: [{agent: 1, model: "bolt", solo: true, stage: {stats: {}}}]});
      if (url === "/api/review") return Response.json({report: {
        headline: "An early start", standfirst: "A new agent takes a look around.", cutoff: 123
      }});
      return Response.json({posts: [], page: 1});
    };
    """
    dom = render(tmp_path, route, script, size="390,844")
    body = dom.split("<body", 1)[1].split("<script", 1)[0]
    assert "data-unwanted" not in body
    assert "Fleet overview" not in body and "Shared press" not in body
    assert 'class="agent-nav" hidden' in body
    assert 'href="#review"' in body and 'href="#cameras"' in body
    assert 'href="#outputs"' in body
    if route in {"#press", "#outputs"}:
        assert "<h2>Diode</h2>" in body
    elif route == "#agent/1/telemetry":
        assert "Request telemetry" in body and "Recorded streams" not in body
    else:
        assert "Recent turns" in body and 'href="#agent/1/activity"' in body
        assert "An early start" in body


@pytest.mark.skipif(not CHROME.exists(), reason="headless Chrome is not installed")
def test_shared_press_displays_recent_text_and_images_as_data(tmp_path):
    script = """
    window.fetch = async (url) => {
      if (url === "/api/fleet") return Response.json({mode: "live",
        agents: [{agent: 1, model: "fixture", stage: {stats: {}}}]});
      if (url.includes("/browse?root=press")) return Response.json({entries: [
        {name: "ink.md", mtime: 1, size: 32}, {name: "tide.png", mtime: 2, size: 1234},
        {name: "omit.html", mtime: 4}, {name: "folder.md", is_dir: true, mtime: 9}
      ]});
      if (url.includes("/file?root=press&path=ink.md"))
        return Response.json({content: "<em>High water</em>"});
      return Response.json({roots: [], feeds: [], posts: [], page: 1});
    };
    """
    dom = render(tmp_path, "#fleet", script)
    press = dom.split('<div class="press-grid">', 1)[1].split("</section>", 1)[0]
    assert press.index("tide.png") < press.index("ink.md")
    assert "/media?root=press&amp;path=tide.png" in press
    assert "&lt;em&gt;High water&lt;/em&gt;" in press
    assert "omit.html" not in press and "folder.md" not in press


@pytest.mark.skipif(not CHROME.exists(), reason="headless Chrome is not installed")
def test_provider_summary_is_visible_when_agent_overview_opens(tmp_path):
    agent = {"agent": 1, "model": "gpt-6.1-terra", "effort": "xhigh", "stage": {"stats": {}}}
    fleet = json.dumps({"mode": "live", "agents": [agent]})
    turn = {"seq": 9, "key": "k9", "kind": "turn", "turn": 4, "life": 2, "epoch": 1}
    turn |= {"reasoning_summary": "**Plan**\n\nA visible observation.", "actions": []}
    script = f"""
    window.fetch = async (url) => Response.json(
      url.includes("/activity?") ? {{entries: [{json.dumps(turn)}]}} : {fleet});
    """
    dom = render(tmp_path, "#agent/1/overview", script)
    assert "gpt-6.1-terra · xhigh" in dom
    assert '<p class="thought">Plan A visible observation.</p>' in dom


@pytest.mark.skipif(not CHROME.exists(), reason="headless Chrome is not installed")
def test_live_review_picks_up_a_saved_report_without_relabeling_it(tmp_path):
    script = """
    let reviews = 0;
    window.fetch = async (url) => Response.json(url === "/api/fleet"
      ? {mode: "live", agents: []}
      : {report: ++reviews === 1 ? null : {
        model: "gpt-6.2-astra", effort: "medium", cutoff: 123,
        trends: ["The agents compared notes."], agents: []
      }});
    const defer = window.setTimeout;
    window.setTimeout = (fn, ms) => defer(fn, reviews === 1 ? 50 : ms);
    document.getElementById("review-link").focus();
    """
    dom = render(tmp_path, "#review", script)
    assert "<p>The agents compared notes.</p>" in dom
    assert 'id="subtitle">gpt-6.2-astra · medium reasoning' in dom


@pytest.mark.skipif(not CHROME.exists(), reason="headless Chrome is not installed")
def test_newspaper_keeps_the_open_edition_when_a_new_one_arrives(tmp_path):
    script = """
    let n = 0;
    window.fetch = async url => {
      if (url === "/api/fleet") return Response.json({mode:"live", agents:[
        {agent:1, model:"gpt-6.3-astra", effort:"high"}
      ]});
      n++;
      const id = n===1 ? "1000000" : "2000000";
      return Response.json({editions:n===1?[id]:["1000000",id],selected:id,report:{
        cutoff:n===1?1:2, model:"gpt-6.3-astra",effort:"medium",section:"The tide",
        headline:n===1?"<em>Low tide</em>":"Later report",standfirst:"A survey.",
        lead:["First paragraph.","Second paragraph."], trends:["A detailed account."],
        agents:[{agent:1,headline:"A tool",brief:"Checking time.",paragraph:"A fuller note.",
          evidence_at:"2026-12-20T10:00:00+00:00", lives:[{number:1,status:"current",sampled:5,turns:7}]}]
      }});
    };
    const later = window.setTimeout;
    window.setTimeout = (fn, ms) => later(fn, n===1 ? 100 : ms);
    """
    dom = render(tmp_path, "#review", script)
    assert "&lt;em&gt;Low tide&lt;/em&gt;" in dom
    assert "<p>A detailed account.</p>" in dom and "<p>A fuller note.</p>" in dom
    assert "5 of 7 turns sampled" in dom
    assert "New edition" in dom and "#review?edition=2000000" in dom
    assert 'id="issue-state">Archive edition' in dom and "Next review expected" not in dom
    assert "at=2026-12-20T10%3A00%3A00%2B00%3A00" in dom


@pytest.mark.skipif(not CHROME.exists(), reason="headless Chrome is not installed")
def test_fleet_uses_shared_token_scale_and_lively_cameras(tmp_path):
    script = """
    window.fetch = async url => {
      if(url === "/api/fleet") return Response.json({mode:"live",captured_at:10000,
        agents:[1,2].map(n=>({agent:n,model:"gpt-6.1-terra",effort:n===1?"medium":"xhigh",
         stage:{stats:{incarnation:1},pulse:{buckets:[0,n===1?1000:500]}}}))});
      if(url==="/api/cameras") return Response.json({feeds:[1,2,3,4,5].map(n=>({
        feed:String(n), captured_epoch:9999, lively:n===1?null:9000+n,
        title:"Camera "+n, url:"/api/cameras/"+n+"/001.jpg"
      }))});
      if(url.endsWith("/recent"))return Response.json({entries:[{
        seq:50, key:"entry50", epoch:9950, output:"Writing a play",actions:[]}]});
      return Response.json({entries:[],roots:[],posts:[]});
    };
    """
    dom = render(tmp_path, "#fleet", script, size="390,844")
    view = dom.split('id="view"', 1)[1]
    assert "Terra Medium" in view and "Terra XHigh" in view
    assert "Tokens per 30 seconds" in view and "Request pulse" not in view
    assert "height: 22px" in view and "height: 11px" in view
    assert view.index("Camera 5") < view.index("Camera 4") < view.index("Camera 3")
    assert "Camera 1" not in view and "Camera 2" not in view
    assert "Writing a play" in view and "around=entry50" in view


@pytest.mark.skipif(not CHROME.exists(), reason="headless Chrome is not installed")
def test_camera_frames_load_serially_and_preserve_attribution(tmp_path):
    script = """
    let pending = 0, peak = 0, loaded = 0;
    HTMLImageElement.prototype.decode = function() {
      peak = Math.max(peak,++pending);
      return new Promise(resolve => setTimeout(() => {
        pending--;
        loaded++;
        document.body.dataset.measured = peak + "/" + loaded;
        resolve();
      },30));
    };
    window.fetch=async url=> Response.json(url==="/api/fleet"
      ? {mode:"live",agents:[]}
      : {feeds:[1,2,3,4].map(n=>({feed:String(n),captured_epoch:99,credit:"Publisher",
            source:"https://example.org/",url:"/api/cameras/"+n+"/001.jpg"}))});
    """
    dom = render(tmp_path, "#cameras", script)
    assert 'data-measured="1/4"' in dom
    assert dom.count('href="https://example.org/"') == 4


@pytest.mark.skipif(not CHROME.exists(), reason="headless Chrome is not installed")
def test_roster_cache_share_weights_by_input_and_paused_has_no_live_updates(tmp_path):
    script = """
    window.fetch=async url=>{
      if (url==="/api/fleet") return Response.json({mode:"paused",captured_at:1000,
        agents:[{agent:1,stage:{stats:{}}},{agent:2,stage:{stats:{}}}]});
      if (url.endsWith("/recent")) return Response.json({entries:[], cache:
        url.includes("/1/")?{prompt:100,cached:0}:{prompt:900,cached:800}});
      return Response.json({entries:[],roots:[],feeds:[],posts:[]});
    };
    """
    dom = render(tmp_path, "#fleet", script)
    assert "80.0%" in dom and "cached input" in dom
    assert ">Paused</span>" in dom
    assert "Mark seen" not in dom


@pytest.mark.skipif(not CHROME.exists(), reason="headless Chrome is not installed")
def test_known_archive_stays_quiet_and_uses_the_selected_issue(tmp_path):
    script = """
    let checks = 0;
    window.fetch = async url => {
      if (url === "/api/fleet") return Response.json({mode:"live",agents:[]});
      const latest = ++checks > 1;
      document.body.dataset.checks = checks;
      return Response.json({editions:["1000000","2000000"],selected:latest?"2000000":"1000000",
        report:{cutoff:latest?2:1,model:"astra",effort:"medium",trends:["First"],agents:[]}});
    };
    const later = window.setTimeout;
    window.setTimeout = (fn, ms) => later(fn, checks===1 ? 100 : ms);
    """
    dom = render(tmp_path, "#review?edition=1000000", script)
    assert 'data-checks="2"' in dom
    assert 'No. 1 · <span id="issue-state">Archive edition</span>' in dom
    assert "New edition" not in dom


@pytest.mark.skipif(not CHROME.exists(), reason="headless Chrome is not installed")
def test_mark_seen_can_reopen_recent_history_and_navigation_does_not_hold_updates(tmp_path):
    script = """
    window.fetch=async url=>{
      if (url==="/api/fleet") return Response.json({mode:"live",captured_at:1000,
        run_id:"fixture",agents:[{agent:1,stage:{stats:{}}}]});
      if (url.endsWith("/recent")) return Response.json({entries:[
        {key:"key",epoch:999,output:"A new story",actions:[]}
      ]});
      return Response.json({entries:[],roots:[],feeds:[],posts:[]});
    };
    document.getElementById("fleet-link").focus();
    const observer = new MutationObserver(() => {
      const state = document.body.dataset;
      const view = document.querySelector('#view[aria-busy="false"]');
      if (!view) return;
      const mark = view.querySelector(".highlight-foot button");
      if (!state.before && mark) {
        state.before = document.getElementById("status").textContent;
        mark.click();
      } else if (state.before && !state.cleared && !view.querySelector(".highlight")) {
        state.cleared = "yes";
        view.querySelector(".highlight-foot a")?.click();
      } else if (state.cleared && view.querySelector(".highlight")) {
        state.reopened = "yes";
        observer.disconnect();
      }
    });
    observer.observe(document.body, {childList:true,subtree:true});
    """
    dom = render(tmp_path, "#fleet", script)
    assert 'data-before="Live"' in dom
    assert 'data-cleared="yes"' in dom and 'data-reopened="yes"' in dom
    assert 'href="#fleet">Since last visit' in dom and "Recent highlights" in dom


@pytest.mark.skipif(not CHROME.exists(), reason="headless Chrome is not installed")
def test_highlights_offer_a_distinct_story_when_the_roster_shows_the_last_reply(tmp_path):
    script = r"""
    window.fetch=async url=>{
      if (url==="/api/fleet") return Response.json({mode:"paused",captured_at:1000,
        agents:[{agent:1,stage:{stats:{}}}]});
      if (url.endsWith("/recent")) return Response.json({entries:[
        {key:"new",epoch:990,output:"The newest reply",seq:4,actions:[]},
        {key:"same",epoch:980,output:"The newest reply",seq:3,actions:[]},
        {key:"story",epoch:950,output:"# The notebook\n\n## A tide table",seq:2,actions:[]},
        {key:"old",epoch:10,output:"",seq:1,actions:[{name:"done"}]}
      ]});
      return Response.json({entries:[],roots:[],feeds:[],posts:[]});
    };
    """
    dom = render(tmp_path, "#fleet", script).split("<noscript>", 1)[0]
    assert "The notebook · A tide table" in dom and "around=story" in dom
    assert dom.count("The newest reply") == 1 and "around=new" in dom
    assert "End this life" not in dom


@pytest.mark.skipif(not CHROME.exists(), reason="headless Chrome is not installed")
@pytest.mark.parametrize(
    "query,error,label",
    [
        ("path=unknown", "directory_not_found", "This folder is unavailable."),
        ("path=output&file=output%2Fold.txt", "file_not_found", "Back to folder"),
    ],
)
def test_missing_file_browser_item_keeps_navigation(tmp_path, query, error, label):
    script = """
    window.fetch = async (url) => {
      if (url === "/api/fleet") return Response.json({mode: "live",
        agents: [{agent: 1, solo: true, stage: {stats: {}}}]});
      if (url.endsWith("/roots")) return Response.json({roots: ["diode"]});
      return Response.json({error: ERROR}, {status: 404});
    };
    """.replace("ERROR", json.dumps(error))
    dom = render(tmp_path, "#agent/1/files?root=diode&" + query, script)
    body = dom.split("<body", 1)[1].split("<script", 1)[0]
    assert label in body and 'aria-label="File path"' in body
    assert "HTTP 404" not in body


@pytest.mark.skipif(not CHROME.exists(), reason="headless Chrome is not installed")
@pytest.mark.parametrize(
    "route,roots,responses,expected,absent",
    [
        ("#agent/1/files", ["diode"], {}, "Browse evidence", "Compare agent.py to stock"),
        (
            "#agent/1/files?diff=1",
            ["work"],
            {"diff": [404, {"error": "mirror_unavailable"}]},
            "Back to folder",
            "Records unavailable",
        ),
        (
            "#outputs",
            [],
            {"blog": [404, {"error": "publication_disabled"}]},
            "Blog publishing is disabled",
            "The blog is unavailable.",
        ),
        (
            "#agent/1/telemetry",
            [],
            {"recent": [503, {"error": "indexing"}]},
            "The transcript index is being prepared",
            "No indexed core requests with cache usage.",
        ),
        (
            "#agent/1/telemetry",
            [],
            {"recent": [503, {"error": "source_unavailable"}]},
            "Cache usage measurements are unavailable.",
            "No indexed core requests with cache usage.",
        ),
        (
            "#agent/1/telemetry",
            [],
            {"recent": [200, {"cache": {"measured": 0}}]},
            "No indexed core requests with cache usage.",
            "Cache usage measurements are unavailable.",
        ),
    ],
)
def test_optional_evidence_states(tmp_path, route, roots, responses, expected, absent):
    script = """
    window.fetch = async (url) => {
      if (url === "/api/fleet") return Response.json({mode: "live",
        agents: [{agent: 1, solo: true, stage: {stats: {}}}]});
      if (url.endsWith("/roots")) return Response.json({roots: ROOTS});
      const item = RESPONSES[url.split("?")[0].split("/").at(-1)];
      return item ? Response.json(item[1], {status: item[0]}) : Response.json({});
    };
    """.replace("ROOTS", json.dumps(roots)).replace("RESPONSES", json.dumps(responses))
    body = render(tmp_path, route, script).split("<body", 1)[1].split("<script", 1)[0]
    assert expected in body and absent not in body


@pytest.mark.skipif(not CHROME.exists(), reason="headless Chrome is not installed")
def test_camera_poll_discovers_first_feed(tmp_path):
    script = """
    const defer = window.setTimeout;
    window.setTimeout = (cb, ms, ...args) => defer(cb, ms === 60000 ? 600 : ms, ...args);
    let calls = 0;
    window.fetch = async (url) => {
      if (url === "/api/fleet") return Response.json({mode:"live",
        agents:[{agent:1, solo:true, stage:{stats:{}}}]});
      if (url === "/api/cameras")
        return Response.json({feeds: ++calls === 1 ? [] : [{feed:"1", title:"First camera"}]});
      return Response.json({roots:[]});
    };
    """
    body = render(tmp_path, "#cameras", script).split("<body", 1)[1].split("<script", 1)[0]
    assert "First camera" in body
    assert 'hidden="">No sensor frames were captured.' in body


@pytest.mark.skipif(not CHROME.exists(), reason="headless Chrome is not installed")
@pytest.mark.parametrize("solo", [True, False])
def test_solo_issue_fills_the_column_with_earlier_dispatches(tmp_path, solo):
    script = """{
    const ids = ["1000000", "2000000", "3000000", "4000000", "5000000"];
    const soloRun = %s;
    const asked = [];
    const report = id => ({cutoff: Number(id) / 1e6, model: "astra", effort: "medium",
      trends: ["Overview."], agents: [{agent: 1, headline: "Report " + id.slice(0, 1),
        brief: "Brief " + id.slice(0, 1), paragraph: "Note.", lives: []}]});
    window.fetch = async url => {
      if (url === "/api/fleet") return Response.json({mode: "paused", run_id: "run",
        agents: [{agent: 1, model: "bolt", solo: soloRun, stage: {stats: {}}}]});
      const edition = new URL(url, location.href).searchParams.get("edition");
      if (edition) asked.push(edition);
      document.body.dataset.asked = asked.join(",");
      const id = edition || ids.at(-1);
      return Response.json({editions: ids, selected: id, report: report(id)});
    };
    }""" % ("true" if solo else "false")
    dom = render(tmp_path, "#review", script)
    body = dom.split("<body", 1)[1].split("<script", 1)[0]
    assert "Report 5" in body
    if solo:
        assert "From earlier editions" in body and "<h2>Dispatches</h2>" in body
        order = [body.index("Report " + n) for n in "5432"]
        assert order == sorted(order)
        assert "Report 1" not in body
        for n in "432":
            assert f'href="#review?edition={n}000000"' in body
            assert f">No. {n} · " in body
    else:
        assert "From earlier editions" not in body and "Report 4" not in body
        assert 'data-asked=""' in body


@pytest.mark.skipif(not CHROME.exists(), reason="headless Chrome is not installed")
@pytest.mark.parametrize("reply", [None, "A written reply."])
def test_a_record_without_a_reply_still_opens(tmp_path, reply):
    entry = {"seq": 6, "epoch": 1, "actions": [{"name": "list_dir", "pos": 1}]}
    shown = reply and {"text": reply, "lines_shown": 1, "lines_total": 1}
    script = f"""
    const entry = {json.dumps(entry)}, reply = {json.dumps(shown)};
    window.fetch = async (url) => {{
      if (url === "/api/fleet") return Response.json({{mode: "live",
        agents: [{{agent: 1, model: "qwen", solo: true, stage: {{stats: {{}}}}}}]}});
      if (url.includes("/entry?")) return Response.json(entry);
      if (url.includes("/preview?")) return Response.json({{reply}});
      if (url.includes("/field?")) return reply
        ? Response.json({{text: reply.text, page: 1, pages: 1}})
        : Response.json({{error: "field_unavailable"}}, {{status: 404}});
      return Response.json({{}});
    }};
    """
    dom = render(tmp_path, "#agent/1/history?timeline=1&key=abc&field=output", script)
    body = dom.split("<body", 1)[1].split("<script", 1)[0]
    assert "HTTP 404" not in body
    assert ">list_dir</a>" in body
    assert (">Reply</a>" in body) == bool(reply)
    assert (reply or "only called tools here and wrote no reply") in body


@pytest.mark.skipif(not CHROME.exists(), reason="headless Chrome is not installed")
@pytest.mark.parametrize("size", ["1440,900", "390,844"])
def test_reading_page_shows_recorded_text_as_data_and_folds_long_text(tmp_path, size):
    script = """
    window.fetch = async (url) => {
      if (url === "/api/fleet") return Response.json({mode: "live", run_id: "run",
        agents: [{agent: 1, model: "bolt", solo: true, stage: {stats: {}}}]});
      if (url.includes("/reading")) return Response.json({life: "b", ordinal: 2, open: true,
        lives: [{life: "a", ordinal: 1}, {life: "b", ordinal: 2}], has_earlier: false,
        has_later: false, turns: [{seq: 7, key: "k7", turn: 1, kind: "turn", epoch: 1,
          reasoning: {text: "<img src=x onerror=alert(1)> I should look", chars: 40},
          reply: null, summary: null, prompt: null, error: null,
          calls: [{pos: 1, name: "run_command", state: "paired",
            arguments: [{name: "command", text: "line\\n".repeat(40), chars: 9000}],
            result: {text: "it worked", chars: 9}}]}]});
      return Response.json({});
    };
    new MutationObserver(() => {
      const view = document.querySelector('#view[aria-busy="false"]');
      if (!view || document.body.dataset.wide) return;
      const root = document.documentElement;
      document.body.dataset.wide = root.scrollWidth - root.clientWidth;
      const expand = [...view.querySelectorAll("button")].find((b) => b.textContent === "Expand all");
      document.body.dataset.folded = view.querySelectorAll(".part.long:not(.open)").length;
      expand.click();
      document.body.dataset.opened = view.querySelectorAll(".part.long.open").length;
    }).observe(document.getElementById("view"), {attributes: true});
    """
    dom = render(tmp_path, "#agent/1/read", script, size=size)
    body = dom.split("<body", 1)[1].split("<script", 1)[0]
    assert "&lt;img src=x onerror=alert(1)&gt; I should look" in body
    assert "it worked" in body and "Previous life" in body
    assert "First 200 of 9,000 characters" in body
    assert 'data-folded="1"' in body and 'data-opened="1"' in body
    assert 'data-wide="0"' in body


@pytest.mark.skipif(not CHROME.exists(), reason="headless Chrome is not installed")
@pytest.mark.parametrize("size", ["1440,900", "390,844"])
def test_newspaper_sets_what_was_intended_beside_what_happened(tmp_path, size):
    script = """
    window.fetch = async (url) => {
      if (url === "/api/fleet") return Response.json({mode: "live", run_id: "run",
        agents: [{agent: 1, model: "bolt", solo: true, stage: {stats: {}}}]});
      return Response.json({editions: ["1000000"], selected: "1000000", report: {
        cutoff: 1, model: "astra", effort: "medium", section: "Tides", headline: "A clock",
        standfirst: "It ticks.", lead: ["One.", "Two."], trends: ["Three.", "Four."],
        agents: [{agent: 1, headline: "Clock", brief: "Built.", paragraph: "Long.",
          evidence_at: null, lives: [{number: 1, status: "current", turns: 40, sampled: 24,
          new_turns: 12}], intent: [
            {intended: "Build <b>a clock</b>", happened: "It ran", status: "achieved",
              evidence_at: "2026-12-20T10:00:00+00:00"},
            {intended: "Sync the time", happened: "No network", status: "failed",
              evidence_at: null}]}]}});
    };
    """
    dom = render(tmp_path, "#review", script, size=size)
    aims = dom.split('class="aims"', 1)[1].split("</section>", 1)[0]
    assert "Build &lt;b&gt;a clock&lt;/b&gt;" in aims and "It ran" in aims
    assert "Achieved" in aims and "Did not work" in aims
    assert aims.count("See the turn") == 1
    assert "12 new since the last edition" in dom


SOLO = """if (url === "/api/fleet") return Response.json({mode: "paused", run_id: "run",
  captured_at: 100, agents: [{agent: 1, model: "bolt", solo: true, stage: {stats: {incarnation: 1,
  turns_this_life: 7, turns_this_life_exact: true, self_edits_this_life: 2, errors_this_life: 3}}}]});"""


@pytest.mark.skipif(not CHROME.exists(), reason="headless Chrome is not installed")
def test_the_first_page_explains_the_experiment_and_says_what_was_done(tmp_path):
    rows = [
        {"seq": 9, "key": "k9", "kind": "turn", "turn": 7, "life": 1, "epoch": 3, "stream": "core"},
        {"seq": 8, "key": "k8", "kind": "attempt", "turn": 7, "life": 1, "epoch": 2},
        {"seq": 7, "key": "k7", "kind": "stream", "turn": None, "life": None, "epoch": 1},
    ]
    rows[0]["actions"] = [
        {"name": "run_command", "arg": "ls <b>/state</b>"},
        {"name": "edit_file", "arg": "agent.py", "self_edit": 1},
        {"name": "diode_news", "arg": ""},
        {"name": "constructor", "arg": ""},
    ]
    rows[1]["error"] = "offline"
    script = f"""
    window.fetch = async (url) => {{
      {SOLO}
      if (url.includes("/activity?")) return Response.json({{entries: {json.dumps(rows)}}});
      return Response.json({{report: {{headline: "An early start", cutoff: 1}}}});
    }};
    """
    dom = render(tmp_path, "", script)
    view = dom.split('id="view"', 1)[1].split("<script", 1)[0]
    assert "experiment with one AI agent" in view and "A life is one conversation" in view
    assert view.index("experiment with one") < view.index("An early start") < view.index("Turns")
    for name, value in (("Turns", 7), ("Self-edits", 2), ("Failed requests", 3)):
        assert f"<span>{name}</span><strong>{value}</strong>" in view
    assert "<strong>Run command</strong><code>ls &lt;b&gt;/state&lt;/b&gt;</code>" in view
    assert "changes its own code" in view and "Diode: news" in view
    assert "<strong>constructor</strong>" in view
    assert 'href="#agent/1/read?around=k9">Turn 7</a>' in view
    assert "Turn 7, earlier attempt" in view and "The request failed: offline" in view
    assert 'href="#agent/1/activity?key=k7">Model call 7</a>' in view
    assert "xchange" not in view
    sections = dom.split('id="sections"', 1)[1].split("</nav>", 1)[0]
    assert sections.index("Lives") < sections.index("Advanced") < sections.index("Files")
    assert '<optgroup label="Advanced">' in dom


@pytest.mark.skipif(not CHROME.exists(), reason="headless Chrome is not installed")
@pytest.mark.parametrize("route", ["#agnet/1/read", "#agent/1/nothing", "#constructor"])
def test_an_unknown_address_says_so(tmp_path, route):
    script = f"window.fetch = async (url) => {{ {SOLO} return Response.json({{}}); }};"
    dom = render(tmp_path, route, script)
    assert '<h1 id="heading">Page not found</h1>' in dom
    assert "There is no page at this address." in dom and "Recent turns" not in dom


@pytest.mark.skipif(not CHROME.exists(), reason="headless Chrome is not installed")
def test_a_search_marks_the_match_as_text(tmp_path):
    row = {"seq": 9, "key": "k9", "kind": "turn", "turn": 7, "life": 1, "epoch": 3, "actions": []}
    row["match"] = {"field": "input", "text": ["<i>a", "gull", " flew</i>"]}
    row["output"] = "A reply that does not hold the word."
    script = f"""
    window.fetch = async (url) => {{
      {SOLO}
      return Response.json({{entries: [{json.dumps(row)}], streams: ["core"]}});
    }};
    """
    dom = render(tmp_path, "#agent/1/activity?q=gull", script)
    assert "Result or message</strong> &lt;i&gt;a<mark>gull</mark> flew&lt;/i&gt;" in dom
    view = dom.split('id="view"', 1)[1].split("<script", 1)[0]
    assert "Turns that match" in view and "does not hold" not in view


@pytest.mark.skipif(not CHROME.exists(), reason="headless Chrome is not installed")
def test_back_returns_to_the_same_place(tmp_path):
    script = f"""
    const rows = Array.from({{length: 40}}, (_, n) => ({{seq: 99 - n, key: "k" + n, kind: "turn",
      turn: 99 - n, life: 1, epoch: 1, output: "Line ".repeat(60), actions: []}}));
    const part = {{text: "A thought", chars: 9}};
    // Headless Chrome draws no frames while it only prints the page.
    window.requestAnimationFrame = (step) => setTimeout(step, 0);
    window.fetch = async (url) => {{
      {SOLO}
      if (url.includes("/reading")) return Response.json({{life: "a", ordinal: 1, open: true,
        lives: [{{life: "a", ordinal: 1}}], turns: rows.map((r) => ({{...r, reasoning: part, calls: []}}))}});
      return Response.json({{entries: rows, streams: ["core"]}});
    }};
    const seen = document.body.dataset, settled = (section, done) => {{
      const ready = seen.section === section && location.hash.startsWith("#agent/1/" + section) &&
        document.querySelector('#view[aria-busy="false"] .rowline');
      setTimeout(ready ? done : () => settled(section, done), 100);
    }};
    settled("activity", () => {{
      window.scrollTo(0, 1500);
      const link = [...document.querySelectorAll(".rowline .agent-link")]
        .find((a) => a.getBoundingClientRect().top > 0);
      seen.opened = link.hash;
      link.click();
      settled("read", () => {{
        seen.focused = document.activeElement.dataset.key;
        window.scrollTo(0, 0);
        history.back();
        settled("activity", () => {{
          seen.back = Math.round(scrollY);
          seen.kept = history.state.y;
        }});
      }});
    }});
    """
    dom = render(tmp_path, "#agent/1/activity", script)
    body = dom.split("<body", 1)[1].split(">", 1)[0]
    assert 'data-back="1500"' in body and 'data-kept="1500"' in body
    key = body.split("around=", 1)[1].split('"', 1)[0]
    assert f'data-focused="{key}"' in body


@pytest.mark.skipif(not CHROME.exists(), reason="headless Chrome is not installed")
@pytest.mark.parametrize("found,opened", [(1, "read"), (2, "activity"), (0, "activity")])
def test_a_link_by_time_opens_one_turn_or_the_list(tmp_path, found, opened):
    script = f"""
    const row = {{seq: 9, key: "k9", kind: "turn", turn: 7, life: 1, epoch: 3, actions: []}};
    window.fetch = async (url) => {{
      {SOLO}
      if (url.includes("/reading")) return Response.json({{life: "a", ordinal: 1, open: true,
        lives: [{{life: "a", ordinal: 1}}], turns: [{{...row, calls: []}}]}});
      return Response.json({{entries: Array({found}).fill(row), streams: ["core"]}});
    }};
    """
    dom = render(tmp_path, "#agent/1/read?at=2026-12-20T10:00:00Z", script)
    title = {"read": "Read", "activity": "Transcript"}[opened]
    assert f'<h1 id="heading">{title}</h1>' in dom
    view = dom.split('id="view"', 1)[1].split("<script", 1)[0]
    assert view.count(">Turn 7<") == max(found, 0)


@pytest.mark.skipif(not CHROME.exists(), reason="headless Chrome is not installed")
def test_a_server_in_front_that_answers_with_a_page_is_explained(tmp_path):
    script = """
    window.fetch = async () => new Response("<h1>Aurora is between runs</h1>", {status: 503});
    """
    dom = render(tmp_path, "#review", script)
    assert "Aurora is starting or between runs. Try again in a few minutes." in dom
