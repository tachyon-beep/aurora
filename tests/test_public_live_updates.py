"""Offline scheduling contracts and integrated-reader browser refresh checks."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.test_history_site import CHROME, _Browser, _Page
from tests.test_public_browser import public_browser_site as public_browser_site

LIVE = Path(__file__).resolve().parents[1] / "aurora_history" / "site" / "live.js"
NODE = shutil.which("node")


def run_controller(body):
    if not NODE:
        pytest.skip("Node is not installed")
    harness = r"""
      import assert from 'node:assert/strict';
      import {RevisionFollower} from LIVE;
      let state={host:1,revision:1,generation:1,navigation:1,ready:true,inspecting:false,
        view:'overview',position:'life-1',visible:true};
      const notices=[],timers=new Map(); let sequence=0;
      const defaults={state:()=>({...state}),check:async()=>({revision:1,changed:false}),
        refresh:async()=>true,notice:n=>notices.push(n),clearNotice:()=>notices.push({type:'clear'}),
        setTimer:(fn,delay)=>{const id=++sequence;timers.set(id,{fn,delay});return id;},
        clearTimer:id=>timers.delete(id),interval:1000,maximum:8000,timeout:1000};
      const waitMicro=async()=>{for(let i=0;i<8;i++)await Promise.resolve();};
      const latestDelay=()=>[...timers.values()].at(-1)?.delay;
    """.replace("LIVE", json.dumps(LIVE.as_uri()))
    result = subprocess.run(
        [NODE, "--input-type=module", "-e", harness + body],
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert result.returncode == 0, result.stderr + result.stdout


def test_live_controller_following_refreshes_and_paused_selection_only_notifies():
    run_controller("""
      let moves=0;
      const follower=new RevisionFollower({...defaults,
        check:async()=>({revision:2,changed:true,new_entries:1}),
        refresh:async(before,revision,signal,accept)=>{assert(accept());moves++;state.revision=revision;return true;}});
      follower.start(true);await follower.poll();assert.equal(moves,1);assert.equal(state.revision,2);
      assert.equal(latestDelay(),1000);follower.pause();
      state.revision=1;await follower.poll();assert.equal(moves,1);
      assert.equal(notices.at(-1).type,'available');assert.equal(notices.at(-1).revision,2);
      follower.stop();assert.equal(timers.size,0);
    """)


@pytest.mark.parametrize(
    "field,value",
    [
        ("host", 2),
        ("generation", 2),
        ("navigation", 2),
        ("view", "turns"),
        ("position", "earlier-life"),
        ("revision", 2),
    ],
)
def test_live_controller_discards_navigation_and_host_races(field, value):
    run_controller(f"""
      let resolve,moves=0;
      const follower=new RevisionFollower({{...defaults,
        check:()=>new Promise(done=>resolve=done),refresh:async()=>{{moves++;return true;}}}});
      follower.start(true);const pending=follower.poll();
      state[{json.dumps(field)}]={json.dumps(value)};
      resolve({{revision:3,changed:true}});await pending;
      assert.equal(moves,0);assert(!notices.some(n=>n.type==='available'));
      follower.stop();
    """)


def test_live_controller_no_overlap_hidden_abort_and_stopped_cleanup():
    run_controller("""
      let resolve,calls=0,signal;
      const follower=new RevisionFollower({...defaults,check:(before,s)=>{calls++;signal=s;
        return new Promise(done=>resolve=done);}});
      follower.start(true);const pending=follower.poll();await follower.poll();await follower.checkNow();
      assert.equal(calls,1);follower.setVisible(false);assert(signal.aborted);assert.equal(timers.size,0);
      follower.setVisible(true);await follower.poll();assert.equal(calls,1);
      resolve({revision:2,changed:true});await pending;assert(!notices.some(n=>n.type==='available'));
      assert.equal(latestDelay(),1000);follower.stop();assert.equal(timers.size,0);
      await follower.poll();assert.equal(calls,1);
    """)


def test_live_controller_errors_timeout_empty_and_success_have_bounded_backoff():
    run_controller("""
      let mode='error';
      const follower=new RevisionFollower({...defaults,check:async()=>{
        if(mode==='error')throw Error('offline');
        return {revision:mode==='empty'?null:1,changed:false};}});
      follower.start(true);
      for(const expected of [2000,4000,8000,8000]){await follower.poll();assert.equal(latestDelay(),expected);}
      assert.equal(notices.at(-1).type,'error');mode='ok';await follower.poll();assert.equal(latestDelay(),1000);
      mode='empty';await follower.poll();assert.equal(latestDelay(),2000);follower.stop();
      let resolve,signal;
      const timed=new RevisionFollower({...defaults,check:(before,s)=>{signal=s;return new Promise(done=>resolve=done);}});
      timed.start(true);const pending=timed.poll();
      const timeout=[...timers.values()].find(t=>t.delay===1000);timeout.fn();assert(signal.aborted);
      resolve({revision:2,changed:true});await pending;assert.equal(notices.at(-1).type,'error');assert.equal(latestDelay(),2000);timed.stop();
    """)


def test_live_controller_pause_during_refresh_blocks_commit_and_resume_requests_latest():
    run_controller("""
      let resolve,commits=0,latest=[];
      const follower=new RevisionFollower({...defaults,check:async()=>({revision:2,changed:true}),
        refresh:async(before,revision,signal,accept)=>{latest.push(revision);
          await new Promise(done=>resolve=done);if(!accept())return false;
          commits++;state.revision=revision||3;state.generation++;return true;}});
      follower.start(true);const pending=follower.poll();await waitMicro();assert(follower.refreshing);
      follower.pause();resolve();await pending;assert.equal(commits,0);assert.equal(state.revision,1);
      const resumed=follower.resume();await waitMicro();resolve();await resumed;
      assert.equal(commits,1);assert.deepEqual(latest,[2,null]);assert(follower.following);follower.stop();
    """)


def browser_page(public_browser_site, tmp_path, query=""):
    server, _, _ = public_browser_site
    browser = _Browser(tmp_path)
    page = _Page(browser, f"http://127.0.0.1:{server.server_address[1]}/content{query}")
    try:
        ready = page.run("""
            const app=await import('/static/app.js');
            await until(()=>app.liveFollower);await wait(100);return !!app.liveFollower;
        """)
        assert ready, "Integrated reader did not start fresh-record checks"
    except Exception:
        browser.close()
        raise
    return browser, page


@pytest.mark.skipif(not CHROME.exists(), reason="headless Chrome is not installed")
@pytest.mark.parametrize(
    "selection",
    [
        "?rev=1",
        "?life=missing-life",
        "?unplaced=1",
        "?entry={key}",
        "?entry={key}&pin={key}:call:1",
    ],
)
def test_integrated_explicit_selection_pauses_and_latest_intentionally_resumes(
    public_browser_site,
    tmp_path,
    selection,
):
    selection = selection.replace("{key}", public_browser_site[1])
    browser, page = browser_page(public_browser_site, tmp_path, selection)
    try:
        report = json.loads(
            page.run("""
          const app=await import('/static/app.js');await until(()=>app.liveFollower);
          const before={rev:app.S.rev,pos:app.S.pos?.cursor,following:app.liveFollower.following};
          const oldCheck=app.liveFollower.check;app.liveFollower.check=async()=>({revision:999,changed:true});
          await app.liveFollower.poll();app.liveFollower.check=oldCheck;
          const paused={rev:app.S.rev,pos:app.S.pos?.cursor,notice:document.querySelector('#notice').textContent};
          document.getElementById('latest').click();await until(()=>!app.liveFollower.running);
          const resumed=app.liveFollower.following;
          app.liveFollower.stop();return JSON.stringify({before,paused,resumed});
        """)
        )
        assert report["before"]["following"] is False
        assert report["paused"]["rev"] == report["before"]["rev"]
        assert report["paused"].get("pos") == report["before"].get("pos")
        assert "999 is available" in report["paused"]["notice"]
        assert report["resumed"] is True
    finally:
        browser.close()


@pytest.mark.skipif(not CHROME.exists(), reason="headless Chrome is not installed")
def test_integrated_default_follows_prefetched_snapshot_and_scroll_pause_preserves_position(
    public_browser_site,
    tmp_path,
):
    browser, page = browser_page(public_browser_site, tmp_path)
    try:
        report = json.loads(
            page.run("""
          const app=await import('/static/app.js');await until(()=>app.liveFollower);
          const follower=app.liveFollower;let refreshes=0,metadataReads=0;
          const originalFetch=window.fetch;
          window.fetch=async(url,options)=>{
            const parsed=new URL(url,location.href);
            if(parsed.pathname==='/api/revision')return new Response(JSON.stringify({revision:2,changed:true,new_entries:1}));
            if(parsed.pathname==='/api/hosts'){const body=await(await originalFetch(url,options)).json();
              body.hosts[0].revision=2;body.hosts[0].entries++;metadataReads++;return new Response(JSON.stringify(body));}
            if(parsed.pathname==='/api/stream'&&parsed.searchParams.get('rev')==='2'){
              parsed.searchParams.set('rev','1');const res=await originalFetch(parsed,options);const body=await res.json();
              body.revision=2;refreshes++;return new Response(JSON.stringify(body));
            }
            if(parsed.searchParams.get('rev')==='2')parsed.searchParams.set('rev','1');
            return originalFetch(parsed,options);
          };
          const followingBefore=follower.following;await follower.poll();await wait(100);
          const updated={rev:app.S.rev,view:app.S.view,refreshes,following:follower.following,
            metadataReads,hostRevision:app.hostRow(1).revision};
          document.getElementById('overview').dispatchEvent(new WheelEvent('wheel',{deltaY:100,bubbles:true}));
          const position=app.S.pos?.cursor,revision=app.S.rev;
          follower.check=async()=>({revision:3,changed:true,new_entries:1});await follower.poll();
          const paused={rev:app.S.rev,pos:app.S.pos?.cursor,following:follower.following,
            notice:document.querySelector('#notice').textContent};
          follower.stop();window.fetch=originalFetch;
          return JSON.stringify({followingBefore,updated,position,revision,paused});
        """)
        )
        assert report["followingBefore"] is True
        assert report["updated"] == {
            "rev": 2,
            "view": "overview",
            "refreshes": 1,
            "following": True,
            "metadataReads": 1,
            "hostRevision": 2,
        }
        assert report["paused"]["following"] is False
        assert report["paused"]["rev"] == report["revision"]
        assert report["paused"]["pos"] == report["position"]
        assert "3 is available" in report["paused"]["notice"]
    finally:
        browser.close()


@pytest.mark.skipif(not CHROME.exists(), reason="headless Chrome is not installed")
def test_expired_revision_retry_preserves_requested_overview_and_pin(public_browser_site, tmp_path):
    key = public_browser_site[1]
    query = f"?host=1&entry={key}&rev=999&view=overview&pin={key}:call:1"
    browser, page = browser_page(public_browser_site, tmp_path, query)
    try:
        report = json.loads(
            page.run("""
          const app=await import('/static/app.js');await until(()=>!document.getElementById('insp').hidden);
          await until(()=>document.querySelector('#insp-title').textContent.includes('write_file'));
          const state={rev:app.S.rev,view:app.S.view,navRows:app.S.nav.rows.length,
            pin:app.S.pins.at(-1)?.id,paused:!app.liveFollower.following,
            title:document.querySelector('#insp-title').textContent};
          app.liveFollower.stop();return JSON.stringify(state);
        """)
        )
        assert report["rev"] == 1
        assert report["view"] == "overview"
        assert report["navRows"] > 0
        assert report["pin"] == key + ":call:1"
        assert report["paused"] is True
        assert "write_file" in report["title"]
    finally:
        browser.close()


@pytest.mark.skipif(not CHROME.exists(), reason="headless Chrome is not installed")
def test_delayed_latest_prefetch_cannot_replace_a_deliberately_selected_life(
    public_browser_site, tmp_path
):
    browser, page = browser_page(public_browser_site, tmp_path)
    try:
        report = json.loads(
            page.run("""
          const app=await import('/static/app.js'),follower=app.liveFollower;
          const originalFetch=window.fetch;let release;
          const oldPage=await (await originalFetch('/api/stream?host=1&rev=1&latest=1')).json();
          window.fetch=async(url,options)=>{
            const parsed=new URL(url,location.href);
            if(parsed.pathname==='/api/revision')return new Response(JSON.stringify({revision:2,changed:true}));
            if(parsed.pathname==='/api/stream'&&parsed.searchParams.get('rev')==='2'){
              await new Promise(done=>release=done);return new Response(JSON.stringify({...oldPage,revision:2}));
            }
            return originalFetch(url,options);
          };
          const pending=follower.poll();await until(()=>release);
          const choice=document.querySelectorAll('#tree .lifeitem')[1];choice.click();
          const chosen={rev:app.S.rev,life:app.S.pos.life,position:app.S.pos.cursor,view:app.S.view};
          release();await pending;await wait(100);
          const final={rev:app.S.rev,life:app.S.pos.life,position:app.S.pos.cursor,view:app.S.view};
          const paused=!follower.following;follower.stop();window.fetch=originalFetch;
          return JSON.stringify({chosen,final,paused});
        """)
        )
        assert report["final"] == report["chosen"]
        assert report["final"]["rev"] == 1
        assert report["paused"] is True
    finally:
        browser.close()


@pytest.mark.skipif(not CHROME.exists(), reason="headless Chrome is not installed")
def test_tab_choice_during_delayed_refresh_navigation_load_is_preserved(
    public_browser_site, tmp_path
):
    browser, page = browser_page(public_browser_site, tmp_path)
    try:
        report = json.loads(
            page.run("""
          const app=await import('/static/app.js'),follower=app.liveFollower;
          const originalFetch=window.fetch;let release;
          window.fetch=async(url,options)=>{
            const parsed=new URL(url,location.href);
            if(parsed.pathname==='/api/revision')return new Response(JSON.stringify({revision:2,changed:true}));
            const newer=parsed.searchParams.get('rev')==='2';
            if(newer)parsed.searchParams.set('rev','1');
            if(newer&&parsed.pathname==='/api/lives'&&!parsed.searchParams.has('summaries')){
              await new Promise(done=>release=done);
            }
            const res=await originalFetch(parsed,options);
            if(newer&&parsed.pathname==='/api/stream'){
              const body=await res.json();body.revision=2;return new Response(JSON.stringify(body));
            }
            return res;
          };
          const pending=follower.poll();await until(()=>release);
          document.getElementById('tab-turns').click();const chosen=app.S.view;
          release();await pending;await wait(100);
          const final={view:app.S.view,chosen,paused:!follower.following,
            selected:document.getElementById('tab-turns').getAttribute('aria-selected')};
          follower.stop();window.fetch=originalFetch;return JSON.stringify(final);
        """)
        )
        assert report == {"view": "turns", "chosen": "turns", "paused": True, "selected": "true"}
    finally:
        browser.close()


@pytest.mark.skipif(not CHROME.exists(), reason="headless Chrome is not installed")
def test_reader_visibility_and_pagehide_abort_pending_checks_and_clear_timers(
    public_browser_site, tmp_path
):
    browser, page = browser_page(public_browser_site, tmp_path)
    try:
        report = json.loads(
            page.run("""
          const app=await import('/static/app.js'),follower=app.liveFollower;
          let resolve,signal,calls=0;
          follower.check=(before,s)=>{calls++;signal=s;return new Promise(done=>resolve=done);};
          const before=app.S.rev,pending=follower.poll();
          Object.defineProperty(document,'hidden',{configurable:true,value:true});
          document.dispatchEvent(new Event('visibilitychange'));
          const hidden={aborted:signal.aborted,timer:follower.timer,deadline:follower.deadline};
          resolve({revision:999,changed:true});await pending;
          const preserved=app.S.rev===before;
          delete document.hidden;document.dispatchEvent(new Event('visibilitychange'));
          const next=follower.poll();window.dispatchEvent(new PageTransitionEvent('pagehide'));
          const stopped={aborted:signal.aborted,timer:follower.timer,deadline:follower.deadline,stopped:follower.stopped};
          resolve({revision:999,changed:true});await next;await follower.poll();
          return JSON.stringify({hidden,preserved,stopped,calls});
        """)
        )
        assert report["hidden"] == {"aborted": True, "timer": None, "deadline": None}
        assert report["stopped"] == {
            "aborted": True,
            "timer": None,
            "deadline": None,
            "stopped": True,
        }
        assert report["preserved"] is True
        assert report["calls"] == 2
    finally:
        browser.close()


@pytest.mark.skipif(not CHROME.exists(), reason="headless Chrome is not installed")
def test_overview_disclosure_or_reading_focus_pauses_without_replacing_content(
    public_browser_site, tmp_path
):
    browser, page = browser_page(public_browser_site, tmp_path)
    try:
        report = json.loads(
            page.run("""
          const app=await import('/static/app.js'),follower=app.liveFollower;
          const summary=await until(()=>document.querySelector('#overview details summary'));
          const before={revision:app.S.rev,position:app.S.pos.cursor};summary.click();
          const details=summary.parentElement;const opened=details.open;
          follower.check=async()=>({revision:999,changed:true});await follower.poll();
          const final={revision:app.S.rev,position:app.S.pos.cursor,opened:details.open,
            sameNode:details.isConnected,following:follower.following};
          follower.stop();return JSON.stringify({before,opened,final});
        """)
        )
        assert report["opened"] is True
        assert report["final"] == {
            **report["before"],
            "opened": True,
            "sameNode": True,
            "following": False,
        }
    finally:
        browser.close()
