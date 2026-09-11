"""Serve one page showing every host at once.

Each host's stage renders that host alone. With several hosts an operator wants
them side by side: which are alive, what each is working on, how much each has
rewritten itself, and what the whole container is spending.

This runs on the host rather than in a container, and reads nothing but the
loopback stream API each stage already serves. It mounts no volume, holds no
credential, and adds no channel to or from the agent: every figure below is
already on a page the operator can open. Keeping it outside the stack is also
what lets it be started and stopped without disturbing a running lineage.

    python scripts/overview.py            # 127.0.0.1:8099
    python scripts/overview.py --port 9100

The diode is deliberately reported once, under the whole container rather than
under any host. It is one shared volume with one shared hourly budget, and it
records no per-command host, so a per-host figure would attribute every host's
activity to each of them in turn.
"""

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from build_console_seed import env_value, source_path  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_PORT = 8099
FETCH_TIMEOUT = 6.0


def host_count(source=None):
    """How many hosts the operator's environment file configures."""
    if source is None:
        source = source_path(REPO_ROOT)
    raw = (env_value("AURORA_HOSTS", source) or "").strip()
    try:
        return max(1, int(raw))
    except ValueError:
        return 1


def configured_model(n, source=None):
    """The main model the operator configured for host n.

    The stage reports the model of the most recent call, which is the vision or
    text model whenever a host's last act went through a declared stream socket.
    That is accurate but reads as the host's own model, so the pump's configured
    model is read here from the same place the recorder gets it: HOSTn_LLM_MODEL
    if set, else the unsuffixed global, exactly as the compose override resolves.
    """
    if source is None:
        source = source_path(REPO_ROOT)
    if n > 1:
        own = (env_value(f"HOST{n}_LLM_MODEL", source) or "").strip()
        if own:
            return own
    return (env_value("LLM_MODEL", source) or "").strip() or None


def stream_port(n):
    """The stage stream port for host n, matching scripts/build_compose.py."""
    return 8091 + 10 * (n - 1)


def viewer_port(n):
    return 8090 + 10 * (n - 1)


def fetch(n):
    """One host's stream payload, or a record of why it is not answering."""
    url = f"http://127.0.0.1:{stream_port(n)}/api/stream"
    try:
        with urllib.request.urlopen(url, timeout=FETCH_TIMEOUT) as response:
            return {"host": n, "up": True, "data": json.loads(response.read().decode("utf-8"))}
    except (urllib.error.URLError, OSError, ValueError, json.JSONDecodeError) as exc:
        return {"host": n, "up": False, "error": type(exc).__name__, "detail": str(exc)[:200]}


def collect(count):
    """Every host's payload, gathered concurrently so one slow stage cannot stall the page."""
    with ThreadPoolExecutor(max_workers=max(1, count)) as pool:
        results = list(pool.map(fetch, range(1, count + 1)))
    return sorted(results, key=lambda r: r["host"])


def _dig(payload, *path, default=None):
    node = payload
    for key in path:
        if not isinstance(node, dict):
            return default
        node = node.get(key)
        if node is None:
            return default
    return node


def summarise(results):
    """The per-host rows and the container-wide totals the page renders.

    Totals that belong to the container rather than to a host - the diode's
    counters, which no host owns - are taken once from whichever host reports
    them rather than summed, since every stage reads the same shared volume.
    """
    hosts = []
    tokens = 0
    requests = 0
    edits = 0
    errors = 0
    for result in results:
        row = {
            "host": result["host"],
            "up": result["up"],
            "stream_port": stream_port(result["host"]),
            "viewer_port": viewer_port(result["host"]),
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
                "model": configured_model(result["host"]),
                "last_model": stats.get("model"),
                "incarnation": stats.get("incarnation"),
                "turns_life": stats.get("turns_this_life"),
                "turns_total": stats.get("transcript_turns"),
                "self_edits": stats.get("self_edits_this_life"),
                "self_calls": stats.get("self_calls"),
                "lives_ended": stats.get("lives_ended"),
                "error_count": stats.get("error_count"),
                "last_epoch": stats.get("last_epoch"),
                "started_epoch": stats.get("started_epoch"),
                "now": payload.get("now"),
                "code_added": _dig(payload, "code", "added", default=0),
                "code_removed": _dig(payload, "code", "removed", default=0),
                "latest_edit": _dig(payload, "code", "latest_edit", "excerpt"),
                "tokens_window": pulse.get("tokens_window") or 0,
                "requests_window": pulse.get("requests_window") or 0,
                "in_flight": len(pulse.get("in_flight") or []),
                "turn": _last_turn(payload),
                "subcalls": _subcalls(payload),
            }
        )
        tokens += row["tokens_window"]
        requests += row["requests_window"]
        edits += row["self_edits"] or 0
        errors += row["error_count"] or 0
        hosts.append(row)

    live = [r for r in results if r["up"]]
    shared = {}
    if live:
        diode = live[0]["data"].get("diode") or {}
        shared = {
            "operations_total": diode.get("operations_total") or 0,
            "published_total": diode.get("published_total") or 0,
            "spoken_total": diode.get("spoken_total") or 0,
            "outputs": (diode.get("outputs") or [])[:6],
        }
    return {
        "hosts": hosts,
        "shared_diode": shared,
        "totals": {
            "hosts_up": len(live),
            "hosts_total": len(results),
            "tokens_window": tokens,
            "requests_window": requests,
            "self_edits": edits,
            "errors": errors,
        },
    }


def _last_turn(payload):
    """The most recent turn that says something, with the kind of turn it was.

    A host's turns are of two kinds. A "loop" turn is the agent's own, and
    carries its content and reasoning. A "subcall" is a request the agent made
    through one of its declared stream sockets, and carries only the prompt it
    sent. Reading turns[-1] alone shows an empty cell whenever a host's most
    recent act was a sub-call, which is exactly when it is most interesting, so
    walk back to the last turn with text and say which kind it was.
    """
    turns = [t for t in (payload.get("turns") or []) if isinstance(t, dict)]
    for turn in reversed(turns):
        for field in ("content", "reasoning", "text", "body", "excerpt", "summary", "prompt"):
            value = turn.get(field)
            if isinstance(value, str) and value.strip():
                return {
                    "kind": turn.get("kind") or "turn",
                    "field": field,
                    "text": value.strip()[:600],
                }
    return None


def _subcalls(payload):
    """How many of the shown turns went out through a declared stream socket."""
    turns = payload.get("turns") or []
    return sum(1 for t in turns if isinstance(t, dict) and t.get("kind") == "subcall")


PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>aurora - all hosts</title>
<style>
 :root{
   --bg:#0d1117; --panel:#161b22; --line:#272e3a; --ink:#e6edf3; --dim:#8b949e;
   --live:#3fb950; --idle:#d29922; --down:#f85149; --accent:#58a6ff;
 }
 *{box-sizing:border-box}
 body{margin:0;background:var(--bg);color:var(--ink);
   font:13px/1.5 ui-monospace,SFMono-Regular,Menlo,Consolas,monospace}
 header{padding:14px 18px;border-bottom:1px solid var(--line);display:flex;
   gap:22px;align-items:baseline;flex-wrap:wrap;position:sticky;top:0;
   background:var(--bg);z-index:2}
 h1{font-size:14px;margin:0;letter-spacing:.14em;text-transform:uppercase;color:var(--dim)}
 .tot{color:var(--dim)} .tot b{color:var(--ink);font-weight:600}
 .grid{display:grid;gap:14px;padding:18px;align-items:start;
   grid-template-columns:repeat(auto-fit,minmax(330px,1fr))}
 .card{background:var(--panel);border:1px solid var(--line);border-radius:8px;
   padding:14px;display:flex;flex-direction:column;gap:10px;min-width:0}
 .card.down{opacity:.55;border-color:var(--down)}
 .hd{display:flex;align-items:baseline;gap:9px}
 .hd .n{font-size:15px;font-weight:700;letter-spacing:.04em}
 .hd .model{color:var(--accent);font-size:12px;overflow:hidden;
   text-overflow:ellipsis;white-space:nowrap}
 .dot{width:8px;height:8px;border-radius:50%;flex:none}
 .dot.live{background:var(--live);box-shadow:0 0 7px var(--live)}
 .dot.idle{background:var(--idle)} .dot.down{background:var(--down)}
 .kv{display:grid;grid-template-columns:repeat(3,1fr);gap:8px}
 .kv div{min-width:0}
 .kv .k{color:var(--dim);font-size:10px;text-transform:uppercase;letter-spacing:.07em}
 .kv .v{font-size:17px;font-weight:600;font-variant-numeric:tabular-nums}
 .v.warn{color:var(--down)}
 .bar{height:3px;background:#21262d;border-radius:2px;overflow:hidden}
 .bar i{display:block;height:100%;background:var(--accent)}
 .turn{background:#0b0f15;border:1px solid var(--line);border-radius:6px;
   padding:9px;color:var(--dim);font-size:11.5px;white-space:pre-wrap;
   max-height:130px;overflow:auto;word-break:break-word}
 .lbl{color:var(--dim);font-size:10px;text-transform:uppercase;letter-spacing:.07em}
 a{color:var(--accent);text-decoration:none;font-size:11px} a:hover{text-decoration:underline}
 .links{display:flex;gap:12px;margin-top:auto;padding-top:4px}
 .shared{margin:0 18px 22px;background:var(--panel);border:1px solid var(--line);
   border-radius:8px;padding:14px}
 .shared h2{font-size:11px;margin:0 0 4px;color:var(--dim);letter-spacing:.1em;
   text-transform:uppercase}
 .note{color:var(--dim);font-size:11px;margin-bottom:10px}
 .out{font-size:11.5px;color:var(--dim);border-top:1px solid var(--line);
   padding:5px 0;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
 @media (prefers-reduced-motion:no-preference){.dot.live{animation:p 2s infinite}}
 @keyframes p{50%{opacity:.45}}
</style></head><body>
<header>
  <h1>aurora &middot; all hosts</h1>
  <span class="tot"><b id="up">-</b> up</span>
  <span class="tot">tokens/hr <b id="tok">-</b></span>
  <span class="tot">requests/hr <b id="req">-</b></span>
  <span class="tot">self-edits <b id="edits">-</b></span>
  <span class="tot">errors <b id="err">-</b></span>
  <span class="tot" style="margin-left:auto" id="clock">-</span>
</header>
<div class="grid" id="grid"></div>
<div class="shared">
  <h2>shared by every host</h2>
  <div class="note">One container, one diode, one budget. The diode records no
    per-command host, so these belong to the container rather than to any single
    agent &mdash; a per-host figure would credit every host's work to each of them.</div>
  <div class="kv" style="grid-template-columns:repeat(3,minmax(0,160px))">
    <div><div class="k">diode operations</div><div class="v" id="ops">-</div></div>
    <div><div class="k">published</div><div class="v" id="pub">-</div></div>
    <div><div class="k">spoken</div><div class="v" id="spk">-</div></div>
  </div>
  <div id="outs" style="margin-top:10px"></div>
</div>
<script>
const esc = s => String(s==null?"":s).replace(/[&<>"']/g,
  c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const num = n => (n==null?"-":Number(n).toLocaleString());
const ago = (then, now) => {
  if(!then||!now) return "-";
  const s = Math.max(0, Math.round(now-then));
  if(s<60) return s+"s"; if(s<3600) return Math.floor(s/60)+"m "+(s%60)+"s";
  return Math.floor(s/3600)+"h "+Math.floor((s%3600)/60)+"m";
};
function card(h, now){
  if(!h.up) return `<div class="card down"><div class="hd"><span class="dot down"></span>
    <span class="n">host ${h.host}</span><span class="model">${esc(h.error||"unreachable")}</span></div>
    <div class="turn">No answer from 127.0.0.1:${h.stream_port}. The stage may still be
    starting, or this host is not running.</div></div>`;
  const quiet = now && h.last_epoch ? (now - h.last_epoch) : 9999;
  const cls = h.in_flight>0 ? "live" : (quiet<120 ? "live" : "idle");
  const pct = Math.min(100, Math.round((h.tokens_window||0)/40000));
  return `<div class="card">
    <div class="hd"><span class="dot ${cls}"></span><span class="n">host ${h.host}</span>
      <span class="model" title="configured main model">${esc(h.model||"?")}</span></div>
    ${h.last_model && h.last_model!==h.model
      ? `<div class="lbl" style="margin-top:-4px">last call went to <span style="color:var(--accent)">${esc(h.last_model)}</span> &middot; a declared stream</div>`
      : ""}
    <div class="kv">
      <div><div class="k">turns (life)</div><div class="v">${num(h.turns_life)}</div></div>
      <div><div class="k">self-edits</div><div class="v">${num(h.self_edits)}</div></div>
      <div><div class="k">errors</div><div class="v ${h.error_count?"warn":""}">${num(h.error_count)}</div></div>
      <div><div class="k">incarnation</div><div class="v">${num(h.incarnation)}</div></div>
      <div><div class="k">lines +/-</div><div class="v" style="font-size:14px">${num(h.code_added)}/${num(h.code_removed)}</div></div>
      <div><div class="k">last turn</div><div class="v" style="font-size:14px">${ago(h.last_epoch, now)}</div></div>
    </div>
    <div><div class="lbl">tokens this hour &middot; ${num(h.tokens_window)}</div>
      <div class="bar"><i style="width:${pct}%"></i></div></div>
    <div><div class="lbl">latest ${h.turn?esc(h.turn.kind==="subcall"?"turn \u00b7 stream sub-call":"turn"):"turn"}${h.subcalls?` \u00b7 ${h.subcalls} sub-calls shown`:""}</div>
      <div class="turn">${esc(h.turn?h.turn.text:"(nothing yet)")}</div></div>
    <div class="links"><a href="http://127.0.0.1:${h.stream_port}/" target="_blank">stage &#8599;</a>
      <a href="http://127.0.0.1:${h.viewer_port}/" target="_blank">viewer &#8599;</a></div>
  </div>`;
}
async function tick(){
  try{
    const r = await fetch("/api/all", {cache:"no-store"});
    const d = await r.json();
    const now = d.now;
    document.getElementById("grid").innerHTML = d.hosts.map(h=>card(h,now)).join("");
    document.getElementById("up").textContent = d.totals.hosts_up+"/"+d.totals.hosts_total;
    document.getElementById("tok").textContent = num(d.totals.tokens_window);
    document.getElementById("req").textContent = num(d.totals.requests_window);
    document.getElementById("edits").textContent = num(d.totals.self_edits);
    document.getElementById("err").textContent = num(d.totals.errors);
    const s = d.shared_diode||{};
    document.getElementById("ops").textContent = num(s.operations_total);
    document.getElementById("pub").textContent = num(s.published_total);
    document.getElementById("spk").textContent = num(s.spoken_total);
    document.getElementById("outs").innerHTML = (s.outputs||[]).map(o=>
      `<div class="out">${esc(typeof o==="string"?o:(o.name||o.command||JSON.stringify(o)))}</div>`).join("");
    document.getElementById("clock").textContent = new Date().toLocaleTimeString();
  }catch(e){ document.getElementById("clock").textContent = "aggregator unreachable"; }
}
tick(); setInterval(tick, 4000);
</script></body></html>
"""


class Handler(BaseHTTPRequestHandler):
    hosts = 1

    def do_GET(self):
        route = self.path.split("?", 1)[0]
        if route == "/":
            self._send(200, "text/html; charset=utf-8", PAGE.encode("utf-8"))
        elif route == "/api/all":
            payload = summarise(collect(self.hosts))
            payload["now"] = max(
                [h.get("now") or 0 for h in payload["hosts"] if h.get("now")] or [0]
            )
            self._send(200, "application/json", json.dumps(payload).encode("utf-8"), no_store=True)
        elif route == "/favicon.ico":
            self._send(204, "image/x-icon", b"")
        else:
            self._send(404, "text/plain", b"not found")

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
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    ports = ", ".join(str(stream_port(n)) for n in range(1, Handler.hosts + 1))
    print(f"aurora overview: {Handler.hosts} host(s) from {ports}")
    print(f"  http://127.0.0.1:{args.port}/")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
