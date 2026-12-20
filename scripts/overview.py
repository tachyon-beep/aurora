"""Serve one page showing every host at once.

Each host's stage renders that host alone. With several hosts an operator wants
them side by side: what each is saying and doing, and what the whole container
is up to. This page carries one tab per host, each a plain reading of that
host's turns - its reasoning and its replies, with tool calls named rather than
transcribed - and a last tab where a model watches every host and commentates.

This runs on the host rather than in a container, and reads nothing but the
loopback APIs each stage already serves. It mounts no volume the agent can
reach, adds no channel to or from the agent, and is shipped into no image:
every figure here is already on a page the operator can open. Keeping it
outside the stack is what lets it be started and stopped without disturbing a
running lineage.

    python scripts/overview.py            # 127.0.0.1:8099
    python scripts/overview.py --port 9100

The commentary model is the stage's own summary model when one is configured,
falling back to the pump's. It is an operator-side observer: it never writes
anywhere the agent can read, so it cannot become a voice inside the agent's
world.

The diode is deliberately reported once, under the whole container rather than
under any host. It is one shared volume with one shared hourly budget, and it
records no per-command host, so a per-host figure would attribute every host's
activity to each of them in turn.
"""

import argparse
import json
import os
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from build_compose import primary_model
from build_console_seed import env_value, source_path  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_PORT = 8099
FETCH_TIMEOUT = 8.0
TRANSCRIPT_TURNS = 60
COMMENTARY_TURNS = 22
COMMENTARY_INTERVAL = 180.0
COMMENTARY_MAX_TOKENS = 4000
FORCE_REFRESH_INTERVAL = 60.0
monotonic = time.monotonic


def _env(name, default=""):
    return (env_value(name, source_path(REPO_ROOT)) or default).strip()


def host_count():
    """How many hosts the operator's environment file configures."""
    raw = _env("AURORA_HOSTS")
    try:
        return max(1, int(raw))
    except ValueError:
        return 1


def stream_port(n):
    """The stage stream port for host n, matching scripts/build_compose.py."""
    return 8091 + 10 * (n - 1)


def viewer_port(n):
    return 8090 + 10 * (n - 1)


def console_port(n):
    return 8092 + 10 * (n - 1)


def console_token(n):
    """The stage console token for host n, with the per-host override."""
    return _env(f"HOST{n}_STAGE_CONSOLE_TOKEN") or _env("STAGE_CONSOLE_TOKEN")


def configured_model(n):
    """The main model the operator configured for host n's pump.

    The stage reports the model of the most recent call, which is whichever
    model a declared stream used when the last act went through one. That is
    accurate but reads as the host's own model, so the pump's configured model
    is read here from the same place the recorder gets it.
    """
    return primary_model(n, _env)


def configured_effort(n):
    """Match the global effort for host 1 and the entrypoint overrides for later hosts."""
    override = _env(f"HOST{n}_REASONING_EFFORT") if n > 1 else ""
    return (override or _env("REASONING_EFFORT")).lower()


def _get_json(url, timeout=FETCH_TIMEOUT):
    with urllib.request.urlopen(url, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def fetch(n):
    """One host's stream payload, or a record of why it is not answering."""
    try:
        payload = _get_json(f"http://127.0.0.1:{stream_port(n)}/api/stream")
        return {"host": n, "up": True, "data": payload}
    except (urllib.error.URLError, OSError, ValueError, json.JSONDecodeError) as exc:
        return {"host": n, "up": False, "error": type(exc).__name__, "detail": str(exc)[:200]}


def collect(count):
    """Every host's payload, gathered concurrently so one slow stage cannot stall the page."""
    with ThreadPoolExecutor(max_workers=max(1, count)) as pool:
        return sorted(pool.map(fetch, range(1, count + 1)), key=lambda r: r["host"])


def _dig(payload, *path, default=None):
    node = payload
    for key in path:
        if not isinstance(node, dict):
            return default
        node = node.get(key)
        if node is None:
            return default
    return node


# ---------------------------------------------------------------- transcript


def _tool_summary(call):
    """One tool call as a short phrase: the name, and the arguments that matter.

    The point is to say what happened without transcribing it. Long argument
    blobs are the noisiest thing in a transcript and the least informative, so
    only a few identifying fields survive.
    """
    name = call.get("name") or "tool"
    try:
        args = json.loads(call.get("arguments") or "{}")
    except (ValueError, TypeError):
        args = {}
    if not isinstance(args, dict):
        args = {}
    bits = []
    for key in ("mode", "line_number", "path", "socket", "host", "query", "command", "discard"):
        if key in args and args[key] not in ("", None):
            bits.append(f"{key}={str(args[key])[:40]}")
    return name, ", ".join(bits[:3])


def blocks_from_turns(turns):
    """Turn the raw turn list into something a person can read top to bottom.

    Turns arrive newest first and each may carry reasoning, a reply, tool calls,
    or nothing at all. Runs of consecutive turns that only called the same tool
    are collapsed into one line with a count: an agent inserting fourteen lines
    one call at a time is one action to a reader, not fourteen.
    """
    ordered = sorted([t for t in turns if isinstance(t, dict)], key=lambda t: t.get("epoch") or 0)
    blocks = []
    for turn in ordered:
        stamp = (turn.get("timestamp") or "")[11:19]
        reasoning = (turn.get("reasoning") or "").strip()
        content = (turn.get("content") or "").strip()
        calls = turn.get("tool_calls") or []
        if turn.get("kind") == "subcall":
            blocks.append(
                {"type": "subcall", "at": stamp, "text": (turn.get("prompt") or "").strip()[:1500]}
            )
            continue
        if reasoning:
            blocks.append({"type": "think", "at": stamp, "text": reasoning[:6000]})
        if content:
            blocks.append({"type": "say", "at": stamp, "text": content[:6000]})
        for call in calls:
            name, detail = _tool_summary(call)
            last = blocks[-1] if blocks else None
            if (
                last
                and last["type"] == "did"
                and last["name"] == name
                and not content
                and not reasoning
            ):
                last["count"] += 1
                if detail and len(last["details"]) < 3:
                    last["details"].append(detail)
                last["at"] = stamp
            else:
                blocks.append(
                    {
                        "type": "did",
                        "at": stamp,
                        "name": name,
                        "count": 1,
                        "details": [detail] if detail else [],
                    }
                )
        if turn.get("error"):
            blocks.append({"type": "error", "at": stamp, "text": str(turn["error"])[:600]})
    return blocks


def fetch_transcript(n, limit=TRANSCRIPT_TURNS):
    """The recent turns of host n's current incarnation, as readable blocks."""
    token = console_token(n)
    port = console_port(n)
    if not token:
        return {"host": n, "up": False, "error": "no STAGE_CONSOLE_TOKEN configured"}
    query = urllib.parse.urlencode({"token": token})
    try:
        incs = _get_json(f"http://127.0.0.1:{port}/api/diag/incarnations?{query}")
        lives = incs.get("incarnations") or []
        if not lives:
            return {"host": n, "up": True, "blocks": [], "life": None, "total": 0}
        current = next((li for li in lives if li.get("current")), lives[-1])
        life = current.get("ordinal")
        detail_query = urllib.parse.urlencode(
            {"life": life, "offset": 0, "limit": limit, "token": token}
        )
        detail = _get_json(
            f"http://127.0.0.1:{port}/api/diag/incarnation?{detail_query}", timeout=25
        )
        return {
            "host": n,
            "up": True,
            "life": life,
            "total": detail.get("total"),
            "blocks": blocks_from_turns(detail.get("turns") or []),
        }
    except (urllib.error.URLError, OSError, ValueError, json.JSONDecodeError) as exc:
        return {"host": n, "up": False, "error": f"{type(exc).__name__}: {str(exc)[:160]}"}


# ---------------------------------------------------------------- commentary


def summary_endpoint():
    """The (url, key, model) the commentator speaks through.

    The stage's own summary model when the operator configured one, else the
    pump's upstream. Never the agent's: this runs on the host and writes
    nowhere the agent can read.
    """
    if _env("STAGE_SUMMARY_BASE_URL"):
        base, key = _env("STAGE_SUMMARY_BASE_URL"), _env("STAGE_SUMMARY_API_KEY")
    else:
        base, key = _env("LLM_BASE_URL"), _env("LLM_API_KEY")
    model = _env("STAGE_SUMMARY_MODEL") or _env("LLM_MODEL")
    if not base or not model:
        return None
    return base.rstrip("/") + "/chat/completions", key, model


def _digest(count):
    """What the commentator is shown: each host's recent activity, compressed."""
    with ThreadPoolExecutor(max_workers=max(1, count)) as pool:
        transcripts = list(
            pool.map(lambda n: fetch_transcript(n, COMMENTARY_TURNS), range(1, count + 1))
        )
    stats = {r["host"]: r for r in collect(count)}
    lines = []
    for tr in transcripts:
        n = tr["host"]
        data = (stats.get(n) or {}).get("data") or {}
        s = data.get("stats") or {}
        lines.append(f"\n=== HOST {n} ===")
        lines.append(
            f"model={configured_model(n)} incarnation={s.get('incarnation')} "
            f"turns_this_life={s.get('turns_this_life')} "
            f"self_edits={s.get('self_edits_this_life')} errors={s.get('error_count')}"
        )
        if not tr.get("up"):
            lines.append(f"(unreachable: {tr.get('error')})")
            continue
        for b in (tr.get("blocks") or [])[-40:]:
            if b["type"] == "think":
                lines.append(f"[thinks] {b['text'][:700]}")
            elif b["type"] == "say":
                lines.append(f"[says] {b['text'][:700]}")
            elif b["type"] == "did":
                extra = f" ({'; '.join(b['details'])})" if b["details"] else ""
                times = f" x{b['count']}" if b["count"] > 1 else ""
                lines.append(f"[does] {b['name']}{times}{extra}")
            elif b["type"] == "subcall":
                lines.append(f"[asks a sub-model] {b['text'][:300]}")
            elif b["type"] == "error":
                lines.append(f"[error] {b['text'][:300]}")
    return "\n".join(lines)[:60000]


PROMPT = """You are commentating on a live experiment, for an operator watching it run.

{subject} inside ONE shared container. Each has its own working tree, its own
model connection and its own life cycle, but they share /state, /diode, /pump and each other's
files, and they can see one another. They were given no task. Everything they are doing, they
chose.

Below is a compressed reading of what each has recently thought, said and done.

Write a commentary with these parts, in markdown, no preamble:

## The room
Two or three sentences on what the group as a whole is doing right now, and whether they are
working together or separately.

## Each host
One short paragraph per host that is up. What is it working on, what has it just achieved or just
failed at, and how does that relate to what the others are doing? Name specifics.

## What changed
The most interesting development - a capability gained, a discovery made, a collaboration formed,
a mistake being repeated.

## Watch for
One or two things an operator should keep an eye on, including anything that looks like it is
going wrong.

Be concrete and factual. Quote them briefly where a quote is telling. Do not flatter them and do
not narrate in a breathless voice; you are a knowledgeable observer, not a hype man. If a host is
idle or stuck, say so plainly.
"""


def build_prompt(count):
    """The commentator's system prompt, naming the actual host count."""
    if count == 1:
        subject = "1 autonomous agent runs"
    else:
        subject = f"{count} autonomous agents run"
    return PROMPT.format(subject=subject)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect handler that refuses every redirect.

    urllib's default handler re-sends the request to the new location with the
    Authorization header intact, which would hand the summariser credential to
    any host the configured endpoint chose to name.
    """

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def open_model_request(request, timeout):
    """Open a model request without following redirects; the seam tests replace."""
    return urllib.request.build_opener(_NoRedirect).open(request, timeout=timeout)


class Commentator:
    """Generates commentary on a timer, and serves the last one it produced."""

    def __init__(self, count):
        self.count = count
        self.lock = threading.Lock()
        self.last_forced = None
        self.last_attempt = None
        self.state = {"text": "", "generated_at": None, "model": None, "error": None, "busy": False}

    def snapshot(self):
        with self.lock:
            return dict(self.state)

    def maybe_refresh(self, force=False):
        """Start a generation when due; return whether one was started."""
        with self.lock:
            if self.state["busy"]:
                return False
            now = monotonic()
            last = self.last_attempt
            if not force and last is not None and now - last < COMMENTARY_INTERVAL:
                return False
            self.last_attempt = now
            self.state["busy"] = True
        threading.Thread(target=self._generate, daemon=True).start()
        return True

    def try_forced_refresh(self):
        """Force a generation; "limited", "busy" or "started".

        The interval slot is spent only when a generation actually started.
        """
        with self.lock:
            now = monotonic()
            last = self.last_forced
            if last is not None and now - last < FORCE_REFRESH_INTERVAL:
                return "limited"
        if not self.maybe_refresh(force=True):
            return "busy"
        with self.lock:
            self.last_forced = now
        return "started"

    def _generate(self):
        endpoint = summary_endpoint()
        try:
            if endpoint is None:
                raise RuntimeError(
                    "no commentary model configured: set STAGE_SUMMARY_MODEL or LLM_MODEL"
                )
            url, key, model = endpoint
            body = {
                "model": model,
                "messages": [
                    {"role": "system", "content": build_prompt(self.count)},
                    {"role": "user", "content": _digest(self.count)},
                ],
                "max_tokens": COMMENTARY_MAX_TOKENS,
            }
            headers = {"Content-Type": "application/json"}
            if key:
                headers["Authorization"] = f"Bearer {key}"
            req = urllib.request.Request(
                url, data=json.dumps(body).encode("utf-8"), headers=headers
            )
            try:
                with open_model_request(req, 240) as response:
                    data = json.loads(response.read().decode("utf-8"))
            except urllib.error.HTTPError as exc:
                if not 300 <= exc.code < 400:
                    raise
                exc.close()
                raise RuntimeError(
                    f"the commentary endpoint answered HTTP {exc.code}, a redirect,"
                    " which is not followed"
                ) from None
            text = (data["choices"][0]["message"].get("content") or "").strip()
            if not text:
                usage = json.dumps(data.get("usage") or {})[:200]
                raise RuntimeError(
                    f"the model returned no text; it may have spent its budget on reasoning ({usage})"
                )
            with self.lock:
                self.state.update(
                    {"text": text, "generated_at": time.time(), "model": model, "error": None}
                )
        except Exception as exc:
            with self.lock:
                self.state["error"] = f"{type(exc).__name__}: {str(exc)[:300]}"
                self.state["generated_at"] = time.time()
        finally:
            with self.lock:
                self.state["busy"] = False


# --------------------------------------------------------------- summarising


def summarise(results):
    """The per-host rows and the container-wide totals the header renders."""
    hosts = []
    totals = {"tokens_window": 0, "requests_window": 0, "self_edits": 0, "errors": 0}
    for result in results:
        n = result["host"]
        row = {
            "host": n,
            "up": result["up"],
            "stream_port": stream_port(n),
            "viewer_port": viewer_port(n),
            "model": configured_model(n),
        }
        if not result["up"]:
            row["error"] = result.get("error", "unreachable")
            hosts.append(row)
            continue
        payload = result["data"]
        stats = payload.get("stats") or {}
        pulse = payload.get("pulse") or {}
        row.update(
            {
                "last_model": stats.get("model"),
                "incarnation": stats.get("incarnation"),
                "turns_life": stats.get("turns_this_life"),
                "self_edits": stats.get("self_edits_this_life"),
                "error_count": stats.get("error_count"),
                "last_epoch": stats.get("last_epoch"),
                "now": payload.get("now"),
                "code_added": _dig(payload, "code", "added", default=0),
                "code_removed": _dig(payload, "code", "removed", default=0),
                "tokens_window": pulse.get("tokens_window") or 0,
                "requests_window": pulse.get("requests_window") or 0,
                "in_flight": len(pulse.get("in_flight") or []),
            }
        )
        totals["tokens_window"] += row["tokens_window"]
        totals["requests_window"] += row["requests_window"]
        totals["self_edits"] += row["self_edits"] or 0
        totals["errors"] += row["error_count"] or 0
        hosts.append(row)

    live = [r for r in results if r["up"]]
    shared = {}
    if live:
        diode = live[0]["data"].get("diode") or {}
        shared = {
            "operations_total": diode.get("operations_total") or 0,
            "published_total": diode.get("published_total") or 0,
            "spoken_total": diode.get("spoken_total") or 0,
        }
    totals["hosts_up"] = len(live)
    totals["hosts_total"] = len(results)
    return {
        "hosts": hosts,
        "shared_diode": shared,
        "totals": totals,
        "now": max([h.get("now") or 0 for h in hosts if h.get("now")] or [0]),
    }


PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>aurora - all hosts</title>
<style>
 :root{--bg:#0d1117;--panel:#161b22;--line:#272e3a;--ink:#e6edf3;--dim:#8b949e;
   --live:#3fb950;--idle:#d29922;--down:#f85149;--accent:#58a6ff;--think:#7d8590}
 *{box-sizing:border-box}
 body{margin:0;background:var(--bg);color:var(--ink);
   font:13px/1.6 ui-monospace,SFMono-Regular,Menlo,Consolas,monospace}
 header{padding:12px 18px 0;border-bottom:1px solid var(--line);position:sticky;top:0;
   background:var(--bg);z-index:3}
 .tots{display:flex;gap:20px;align-items:baseline;flex-wrap:wrap;padding-bottom:11px}
 h1{font-size:13px;margin:0;letter-spacing:.14em;text-transform:uppercase;color:var(--dim)}
 .tot{color:var(--dim);font-size:12px} .tot b{color:var(--ink);font-weight:600}
 nav{display:flex;gap:2px;flex-wrap:wrap}
 nav button{background:none;border:0;border-bottom:2px solid transparent;color:var(--dim);
   font:inherit;font-size:12.5px;padding:7px 15px;cursor:pointer;display:flex;gap:7px;
   align-items:center}
 nav button:hover{color:var(--ink)}
 nav button[aria-selected=true]{color:var(--ink);border-bottom-color:var(--accent)}
 .dot{width:7px;height:7px;border-radius:50%;flex:none;background:var(--dim)}
 .dot.live{background:var(--live)} .dot.idle{background:var(--idle)}
 .dot.down{background:var(--down)}
 main{padding:16px 18px 60px;max-width:1060px}
 .strip{display:flex;gap:20px;flex-wrap:wrap;padding:10px 13px;background:var(--panel);
   border:1px solid var(--line);border-radius:7px;margin-bottom:16px}
 .strip div{min-width:0} .strip .k{color:var(--dim);font-size:10px;text-transform:uppercase;
   letter-spacing:.07em}
 .strip .v{font-size:15px;font-weight:600;font-variant-numeric:tabular-nums}
 .v.warn{color:var(--down)}
 .blk{margin:0 0 13px;padding-left:13px;border-left:2px solid var(--line)}
 .blk .at{color:var(--dim);font-size:10.5px;letter-spacing:.05em}
 .think{border-left-color:#30363d}
 .think .body{color:var(--think);font-style:italic;white-space:pre-wrap;word-break:break-word}
 .say{border-left-color:var(--accent)}
 .say .body{color:var(--ink);white-space:pre-wrap;word-break:break-word}
 .did{border-left-color:#3d444d}
 .did .body{color:#9aa4ae} .did .name{color:var(--ink)}
 .did .det{color:var(--dim);font-size:11.5px}
 .subcall{border-left-color:#8957e5} .subcall .body{color:#b392f0;white-space:pre-wrap}
 .err{border-left-color:var(--down)} .err .body{color:var(--down);white-space:pre-wrap}
 .muted{color:var(--dim)}
 .commentary{background:var(--panel);border:1px solid var(--line);border-radius:8px;
   padding:18px 20px;line-height:1.75}
 .commentary h2{font-size:12px;letter-spacing:.11em;text-transform:uppercase;color:var(--accent);
   margin:22px 0 8px;border-bottom:1px solid var(--line);padding-bottom:5px}
 .commentary h2:first-child{margin-top:0}
 .commentary p{margin:0 0 11px}
 .commentary code{background:#0b0f15;padding:1px 5px;border-radius:3px}
 .commentary strong{color:#fff}
 .bar{display:flex;gap:14px;align-items:center;margin-bottom:14px;flex-wrap:wrap}
 button.act{background:var(--panel);border:1px solid var(--line);color:var(--ink);font:inherit;
   font-size:12px;padding:5px 13px;border-radius:5px;cursor:pointer}
 button.act:hover{border-color:var(--accent)} button.act:disabled{opacity:.5;cursor:default}
 a{color:var(--accent);text-decoration:none} a:hover{text-decoration:underline}
 @media (prefers-reduced-motion:no-preference){.dot.live{animation:p 2s infinite}}
 @keyframes p{50%{opacity:.4}}
</style></head><body>
<header>
  <div class="tots">
    <h1>aurora</h1>
    <span class="tot"><b id="up">-</b> up</span>
    <span class="tot">tokens/hr <b id="tok">-</b></span>
    <span class="tot">requests/hr <b id="req">-</b></span>
    <span class="tot">self-edits <b id="edits">-</b></span>
    <span class="tot">errors <b id="err">-</b></span>
    <span class="tot" style="margin-left:auto" id="clock">-</span>
  </div>
  <nav id="tabs"></nav>
</header>
<main id="panel"></main>
<script>
const esc = s => String(s==null?"":s).replace(/[&<>"']/g,
  c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const num = n => (n==null?"-":Number(n).toLocaleString());
let HOSTS = 4, active = "h1", stats = {};

function tabs(){
  const el = document.getElementById("tabs");
  let html = "";
  for(let n=1;n<=HOSTS;n++){
    const s = stats[n]||{};
    const quiet = stats.now && s.last_epoch ? (stats.now - s.last_epoch) : 9999;
    const cls = !s.up ? "down" : ((s.in_flight>0 || quiet<120) ? "live" : "idle");
    html += '<button role="tab" data-t="h'+n+'" aria-selected="'+(active==="h"+n)+'">'
          + '<span class="dot '+cls+'"></span>host '+n+'</button>';
  }
  html += '<button role="tab" data-t="c" aria-selected="'+(active==="c")+'">commentator</button>';
  el.innerHTML = html;
  el.querySelectorAll("button").forEach(b =>
    b.onclick = () => { active = b.dataset.t; tabs(); render(); });
}

function historyLink(n){
  return '<a href="http://127.0.0.1:8098/history?host='+n+'" target="_blank">Agent history &#8599;</a>';
}

function strip(n){
  const s = stats[n]||{};
  if(!s.up) return '<div class="strip"><div><div class="k">host '+n+'</div>'
    + '<div class="v warn">unreachable</div></div>'
    + '<div style="margin-left:auto;align-self:center">'+historyLink(n)+'</div></div>';
  const f = (k,v,w) => '<div><div class="k">'+k+'</div><div class="v '+(w||"")+'">'+v+'</div></div>';
  return '<div class="strip">'
    + f("model", esc(s.model||"?"))
    + f("incarnation", num(s.incarnation))
    + f("turns this life", num(s.turns_life))
    + f("self-edits", num(s.self_edits))
    + f("lines +/-", num(s.code_added)+"/"+num(s.code_removed))
    + f("errors", num(s.error_count), s.error_count?"warn":"")
    + f("tokens/hr", num(s.tokens_window))
    + '<div style="margin-left:auto;align-self:center">'
    + '<a href="http://127.0.0.1:'+s.stream_port+'/" target="_blank">stage &#8599;</a> &nbsp; '
    + '<a href="http://127.0.0.1:'+s.viewer_port+'/" target="_blank">viewer &#8599;</a> &nbsp; '
    + historyLink(n) + '</div></div>';
}

function blockHtml(b){
  if(b.type==="think") return '<div class="blk think"><div class="at">'+esc(b.at)
    +' thinking</div><div class="body">'+esc(b.text)+'</div></div>';
  if(b.type==="say") return '<div class="blk say"><div class="at">'+esc(b.at)
    +' says</div><div class="body">'+esc(b.text)+'</div></div>';
  if(b.type==="did"){
    const times = b.count>1 ? ' &times;'+b.count : "";
    const det = (b.details && b.details.length)
      ? ' <span class="det">('+esc(b.details.join("; "))+')</span>' : "";
    return '<div class="blk did"><div class="body">'+esc(b.at)+' &nbsp;used <span class="name">'
      + esc(b.name)+'</span>'+times+det+'</div></div>';
  }
  if(b.type==="subcall") return '<div class="blk subcall"><div class="at">'+esc(b.at)
    +' asked a sub-model</div><div class="body">'+esc(b.text)+'</div></div>';
  if(b.type==="error") return '<div class="blk err"><div class="at">'+esc(b.at)
    +' error</div><div class="body">'+esc(b.text)+'</div></div>';
  return "";
}

function md(t){
  // Deliberately small: headings, bold, inline code, paragraphs. The commentary
  // is model-written text, escaped first and never inserted as raw markup.
  const lines = esc(t).split("\\n");
  let out = "", para = [];
  const flush = () => { if(para.length){ out += "<p>"+para.join("<br>")+"</p>"; para=[]; } };
  for(const raw of lines){
    const line = raw.replace(/\\s+$/,"");
    if(/^#{2,3}\\s+/.test(line)){ flush(); out += "<h2>"+line.replace(/^#{2,3}\\s+/,"")+"</h2>"; }
    else if(!line.trim()){ flush(); }
    else para.push(line.replace(/^[-*]\\s+/,"&bull; "));
  }
  flush();
  return out.replace(/\\*\\*([^*]+)\\*\\*/g,"<strong>$1</strong>")
            .replace(/`([^`]+)`/g,"<code>$1</code>");
}

async function renderCommentary(){
  const p = document.getElementById("panel");
  p.innerHTML = '<div class="bar"><button class="act" id="regen">regenerate now</button>'
    + '<span class="muted" id="cmeta">loading...</span></div>'
    + '<div class="commentary" id="cbody"><span class="muted">...</span></div>';
  document.getElementById("regen").onclick = async (e) => {
    e.target.disabled = true; e.target.textContent = "thinking...";
    await fetch("/api/commentary/refresh", {method:"POST", cache:"no-store"});
    setTimeout(() => { if(active==="c") renderCommentary(); }, 2000);
  };
  try{
    const d = await (await fetch("/api/commentary", {cache:"no-store"})).json();
    document.getElementById("cbody").innerHTML = d.text
      ? md(d.text)
      : (d.error ? '<span class="muted">'+esc(d.error)+'</span>'
                 : '<span class="muted">The commentator is writing its first pass over all '
                   + HOSTS + ' hosts. This takes a moment; the page will pick it up.</span>');
    const meta = [];
    if(d.model) meta.push(d.model);
    if(d.generated_at) meta.push(new Date(d.generated_at*1000).toLocaleTimeString());
    if(d.busy) meta.push("refreshing");
    if(d.text && d.error) meta.push("last refresh failed");
    document.getElementById("cmeta").textContent = meta.join(" \\u00b7 ");
  }catch(e){
    document.getElementById("cbody").innerHTML = '<span class="muted">commentary unavailable</span>';
  }
}

async function render(){
  if(active==="c") return renderCommentary();
  const p = document.getElementById("panel");
  const n = parseInt(active.slice(1),10);
  const head = strip(n);
  if(!p.dataset.host || p.dataset.host !== String(n)){
    p.innerHTML = head + '<div class="muted">loading transcript...</div>';
    p.dataset.host = String(n);
  }
  try{
    const d = await (await fetch("/api/transcript?host="+n, {cache:"no-store"})).json();
    if(!d.up){ p.innerHTML = head + '<div class="muted">transcript unavailable: '
      + esc(d.error||"") + '</div>'; return; }
    const blocks = d.blocks||[];
    const body = blocks.map(blockHtml).join("")
      || '<div class="muted">no turns yet in this incarnation</div>';
    p.innerHTML = head + '<div class="muted" style="margin-bottom:12px">incarnation '
      + esc(d.life) + ' \\u00b7 the last ' + blocks.length + ' moments of ' + num(d.total)
      + ' turns</div>' + body;
  }catch(e){ p.innerHTML = head + '<div class="muted">transcript unavailable</div>'; }
}

async function poll(){
  try{
    const d = await (await fetch("/api/all", {cache:"no-store"})).json();
    HOSTS = d.totals.hosts_total;
    stats = {now: d.now};
    d.hosts.forEach(h => stats[h.host] = h);
    document.getElementById("up").textContent = d.totals.hosts_up+"/"+d.totals.hosts_total;
    document.getElementById("tok").textContent = num(d.totals.tokens_window);
    document.getElementById("req").textContent = num(d.totals.requests_window);
    document.getElementById("edits").textContent = num(d.totals.self_edits);
    document.getElementById("err").textContent = num(d.totals.errors);
    document.getElementById("clock").textContent = new Date().toLocaleTimeString();
    tabs();
  }catch(e){ document.getElementById("clock").textContent = "aggregator unreachable"; }
}
(async () => {
  await poll(); tabs(); render();
  setInterval(poll, 6000);
  setInterval(() => { if(active!=="c") render(); }, 15000);
  setInterval(() => { if(active==="c") renderCommentary(); }, 60000);
})();
</script></body></html>
"""


class Handler(BaseHTTPRequestHandler):
    hosts = 1
    commentator = None

    def _allowed_origins(self):
        port = self.server.server_address[1]
        return {f"http://127.0.0.1:{port}", f"http://localhost:{port}"}

    def _check_host(self):
        """Refuse a request whose Host is not this loopback server; True when accepted."""
        port = self.server.server_address[1]
        host = self.headers.get("Host")
        if host not in (f"127.0.0.1:{port}", f"localhost:{port}"):
            return self._reject(421, "host", host)
        if self.headers.get("Origin") == "null":
            return self._reject(403, "origin", "null")
        return True

    def _reject(self, status, what, value):
        print(f"overview: rejected request, {what} {value!r}", file=sys.stderr, flush=True)
        self._send(status, "text/plain", b"misdirected request" if status == 421 else b"forbidden")
        return False

    def do_POST(self):
        """Forced regeneration: 200 started, 429 within a minute of the last,
        409 when a generation is already running (the slot is not spent)."""
        if not self._check_host():
            return
        route = urllib.parse.urlparse(self.path).path
        if route != "/api/commentary/refresh":
            self._send(404, "text/plain", b"not found")
            return
        origin = self.headers.get("Origin")
        if origin is not None and origin not in self._allowed_origins():
            self._reject(403, "origin", origin)
            return
        outcome = self.commentator.try_forced_refresh()
        if outcome == "limited":
            self._send(429, "text/plain", b"refresh limited to one per minute")
            return
        if outcome == "busy":
            self._send(409, "text/plain", b"a generation is already running")
            return
        self._json(self.commentator.snapshot())

    def do_GET(self):
        if not self._check_host():
            return
        parsed = urllib.parse.urlparse(self.path)
        route, query = parsed.path, urllib.parse.parse_qs(parsed.query)
        if route == "/":
            self._send(200, "text/html; charset=utf-8", PAGE.encode("utf-8"))
        elif route == "/api/all":
            self._json(summarise(collect(self.hosts)))
        elif route == "/api/transcript":
            try:
                n = int(query.get("host", ["1"])[0])
            except ValueError:
                n = 1
            self._json(fetch_transcript(min(max(1, n), self.hosts)))
        elif route == "/api/commentary":
            self.commentator.maybe_refresh()
            self._json(self.commentator.snapshot())
        elif route == "/favicon.ico":
            self._send(204, "image/x-icon", b"")
        else:
            self._send(404, "text/plain", b"not found")

    def _json(self, payload):
        self._send(200, "application/json", json.dumps(payload).encode("utf-8"), no_store=True)

    def _send(self, status, content_type, body, no_store=False):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        if no_store:
            self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def main(argv=None):
    parser = argparse.ArgumentParser(description="One page showing every Aurora host.")
    parser.add_argument(
        "--port", type=int, default=int(os.environ.get("OVERVIEW_PORT", DEFAULT_PORT))
    )
    parser.add_argument("--hosts", type=int, default=None, help="default: AURORA_HOSTS from .env")
    args = parser.parse_args(argv)

    Handler.hosts = args.hosts or host_count()
    Handler.commentator = Commentator(Handler.hosts)
    endpoint = summary_endpoint()
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    print(f"aurora overview: {Handler.hosts} host(s)")
    print(f"  commentator: {endpoint[2] if endpoint else 'not configured'}")
    print(f"  http://127.0.0.1:{args.port}/")
    Handler.commentator.maybe_refresh()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
