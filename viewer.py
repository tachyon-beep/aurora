import os
import json
import http.server
import socketserver
import urllib.parse
import re
import threading

TRANSCRIPT_DIR = os.environ.get("TRANSCRIPT_DIR", "/transcripts")
TRANSCRIPT_NAME = "agent_life_transcript.jsonl"
VIEWER_PORT = int(os.environ.get("VIEWER_PORT", "8090"))
LINE_MAX_BYTES = 262_144
PAGE_MAX_BYTES = 524_288
PAGE_MAX_TURNS = 64
MAX_IN_FLIGHT_REQUESTS = 2
_LOCAL_AUTHORITY = re.compile(r"(?:localhost|127\.0\.0\.1|\[::1\])(?::([0-9]{1,5}))?", re.I)
SECURITY_HEADERS = {
    "Cache-Control": "no-store",
    "Pragma": "no-cache",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": (
        "default-src 'none'; "
        "script-src 'unsafe-inline'; "
        "style-src 'unsafe-inline'; "
        "connect-src 'self'; "
        "img-src 'self' data:; "
        "base-uri 'none'; "
        "form-action 'none'; "
        "frame-ancestors 'none'"
    ),
}


def _summarize_turn(entry, index):
    request = entry.get("request", {}) if isinstance(entry, dict) else {}
    response = entry.get("response", {}) if isinstance(entry, dict) else {}

    request_messages = []
    for msg in request.get("messages", []) or []:
        tool_calls = []
        for tc in msg.get("tool_calls", []) or []:
            fn = tc.get("function", {}) or {}
            tool_calls.append({"name": fn.get("name"), "arguments": fn.get("arguments")})
        request_messages.append(
            {
                "role": msg.get("role", "unknown"),
                "name": msg.get("name"),
                "content": msg.get("content"),
                "tool_calls": tool_calls,
            }
        )

    reasoning = None
    content = None
    resp_tool_calls = []
    error = response.get("error")
    choices = response.get("choices") or []
    if choices:
        message = choices[0].get("message", {}) or {}
        reasoning = message.get("reasoning_content") or message.get("reasoning")
        if summary := message.get("reasoning_summary"):
            reasoning = f"Reasoning summary\n\n{summary}"
        content = message.get("content")
        for tc in message.get("tool_calls", []) or []:
            fn = tc.get("function", {}) or {}
            resp_tool_calls.append({"name": fn.get("name"), "arguments": fn.get("arguments")})

    return {
        "index": index,
        "timestamp": entry.get("timestamp") if isinstance(entry, dict) else None,
        "model": request.get("model"),
        "request_messages": request_messages,
        "response": {
            "reasoning": reasoning,
            "content": content,
            "tool_calls": resp_tool_calls,
            "error": error,
        },
    }


def _unavailable_turn(index, message):
    return {
        "index": index,
        "timestamp": None,
        "model": None,
        "request_messages": [],
        "response": {
            "reasoning": None,
            "content": None,
            "tool_calls": [],
            "error": {"message": message},
        },
    }


class _TranscriptIndex:
    """Index every 64th line offset and count only newly appended bytes."""

    stride = 64

    def __init__(self):
        self.version = None
        self.retry_index = None
        self.identity = None
        self.generation = ""
        self.prefix = b""
        self.scanned = 0
        self.complete = 0
        self.line_end = 0
        self.offsets = [0]

    def refresh(self, handle):
        stat = os.fstat(handle.fileno())
        identity = (stat.st_dev, stat.st_ino)
        version = (identity, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
        if self.version == version:
            return self.total
        prefix = handle.read(min(stat.st_size, 256))
        if (
            identity != self.identity
            or stat.st_size < self.scanned
            or not prefix.startswith(self.prefix)
        ):
            self.__init__()
            self.identity = identity
            self.generation = os.urandom(12).hex()
        self.version = version
        self.retry_index = None
        self.prefix = prefix
        handle.seek(self.scanned)
        while self.scanned < stat.st_size:
            chunk = handle.read(min(1_048_576, stat.st_size - self.scanned))
            if not chunk:
                break
            for newline in re.finditer(b"\n", chunk):
                self.complete += 1
                self.line_end = self.scanned + newline.end()
                if self.complete % self.stride == 0:
                    self.offsets.append(self.line_end)
            self.scanned += len(chunk)
        return self.total

    @property
    def total(self):
        if self.retry_index is not None:
            return self.retry_index
        return self.complete + int(self.scanned > self.line_end)


_index = _TranscriptIndex()
_index_lock = threading.Lock()


def _cursor_page(transcript_path, since, generation=None):
    turns = []
    unparsed = None
    next_index = None
    retained = 0
    try:
        with _index_lock, open(transcript_path, "rb") as f:
            total = _index.refresh(f)
            current_generation = _index.generation
            if generation and generation != current_generation:
                since = 0
            if since >= total:
                return [], total, total, current_generation
            block = since // _index.stride
            f.seek(_index.offsets[block])
            for index in range(block * _index.stride, total):
                raw = f.readline(LINE_MAX_BYTES + 1)
                oversized = len(raw) > LINE_MAX_BYTES
                complete = raw.endswith(b"\n")
                if oversized and not complete:
                    while tail := f.readline(65_536):
                        if tail.endswith(b"\n"):
                            complete = True
                            break
                if index < since:
                    continue
                if len(turns) >= PAGE_MAX_TURNS:
                    next_index = index
                    break
                if oversized:
                    if not complete:
                        unparsed = index
                        continue
                    turn = _unavailable_turn(
                        index, "This transcript record is too large to display."
                    )
                else:
                    line = raw.strip()
                    if not line:
                        continue
                    try:
                        entry = json.loads(line)
                    except (ValueError, RecursionError):
                        unparsed = index
                        continue
                    try:
                        turn = _summarize_turn(entry, index)
                    except (TypeError, AttributeError, RecursionError):
                        turn = _unavailable_turn(
                            index, "This transcript record cannot be displayed."
                        )
                unparsed = None
                size = len(json.dumps(turn).encode("utf-8"))
                if size > PAGE_MAX_BYTES:
                    turn = _unavailable_turn(
                        index, "This transcript record is too large to display."
                    )
                    size = len(json.dumps(turn).encode("utf-8"))
                if turns and retained + size > PAGE_MAX_BYTES:
                    next_index = index
                    break
                retained += size
                turns.append(turn)
            if unparsed is not None and unparsed == total - 1:
                _index.retry_index = unparsed
                total = unparsed
    except OSError:
        return [], 0, 0, ""
    return (
        turns,
        total,
        min(next_index, total) if next_index is not None else total,
        current_generation,
    )


def load_turn_page(transcript_path, since):
    """Return a bounded page, physical line count and next undisplayed index."""
    return _cursor_page(transcript_path, max(0, since))[:3]


def load_turns(transcript_path, since):
    """The first bounded page from since and the physical line count."""
    turns, total, _next = load_turn_page(transcript_path, since)
    return turns, total


PAGE_HTML = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<link rel="icon" href="data:,">
<title>aurora transcript</title>
<style>
  :root {
    color-scheme: dark;
    --bg: #101316;
    --panel: #171c20;
    --panel-2: #1f252b;
    --text: #eef3f6;
    --muted: #a6b0b8;
    --subtle: #79848c;
    --border: #303941;
    --focus: #77bdfb;
    --accent: #66d9c2;
    --tool: #f0bd68;
    --error: #ff8d8d;
    --error-bg: #2a1719;
    --shadow: rgb(0 0 0 / 0.22);
    --radius: 6px;
    --font-ui: system-ui, -apple-system, "Segoe UI", Roboto, Arial, sans-serif;
    --font-code: ui-monospace, "SFMono-Regular", Menlo, Consolas, monospace;
  }

  * { box-sizing: border-box; }

  body {
    margin: 0;
    background: var(--bg);
    color: var(--text);
    font: 0.875rem/1.55 var(--font-ui);
  }

  .topbar {
    position: sticky;
    top: 0;
    z-index: 2;
    background: color-mix(in srgb, var(--panel) 94%, black);
    border-bottom: 1px solid var(--border);
    box-shadow: 0 8px 24px var(--shadow);
  }

  header {
    display: grid;
    gap: 0.75rem;
    padding: 0.875rem 1rem 0.625rem;
  }

  h1 {
    margin: 0;
    font-size: 1rem;
    line-height: 1.25;
    font-weight: 700;
  }

  .meta {
    display: flex;
    flex-wrap: wrap;
    gap: 0.5rem;
    align-items: center;
    color: var(--muted);
  }

  .pill {
    display: inline-flex;
    min-height: 1.75rem;
    align-items: center;
    border: 1px solid var(--border);
    border-radius: 999px;
    padding: 0.2rem 0.65rem;
    background: var(--panel-2);
    color: var(--muted);
  }

  #count { color: var(--accent); }

  #status.paused {
    border-color: color-mix(in srgb, var(--tool) 55%, var(--border));
    color: var(--tool);
  }

  .toolbar {
    display: grid;
    grid-template-columns: 1fr;
    gap: 0.625rem;
    padding: 0 1rem 0.875rem;
  }

  .control-row {
    display: flex;
    flex-wrap: wrap;
    gap: 0.625rem;
    align-items: center;
  }

  .searchbox { min-width: min(100%, 18rem); flex: 1 1 18rem; }

  input,
  select,
  button {
    min-height: 2.75rem;
    border: 1px solid var(--border);
    border-radius: var(--radius);
    background: #11171b;
    color: var(--text);
    font: inherit;
  }

  input,
  select {
    width: 100%;
    padding: 0.5rem 0.7rem;
  }

  select { max-width: 12rem; }

  button {
    cursor: pointer;
    padding: 0.5rem 0.85rem;
    background: #22313b;
    color: var(--text);
  }

  button:hover,
  input:hover,
  select:hover { border-color: color-mix(in srgb, var(--focus) 55%, var(--border)); }

  button:focus-visible,
  input:focus-visible,
  select:focus-visible,
  details > summary:focus-visible {
    outline: 2px solid var(--focus);
    outline-offset: 2px;
  }

  button[hidden] { display: none; }

  #clearFiltersButton {
    min-width: 5.5rem;
  }

  .filter-label {
    color: var(--muted);
    font-size: 0.8125rem;
  }

  #feed {
    display: grid;
    gap: 0.625rem;
    padding: 1rem;
  }

  #empty,
  #noMatches {
    color: var(--muted);
    padding: 2rem 1rem;
  }

  .card {
    border: 1px solid var(--border);
    border-left: 4px solid var(--border);
    border-radius: var(--radius);
    background: var(--panel);
    padding: 0.75rem;
    overflow: hidden;
  }

  .card[hidden] { display: none; }

  .card.error {
    border-color: color-mix(in srgb, var(--error) 45%, var(--border));
    border-left-color: var(--error);
    background: color-mix(in srgb, var(--error-bg) 48%, var(--panel));
  }

  .card.latest { border-left-color: var(--focus); }

  .head {
    display: grid;
    grid-template-columns: auto auto auto auto minmax(0, 1fr);
    gap: 0.5rem;
    align-items: baseline;
  }

  .turnno,
  .ts,
  .model,
  .what {
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .turnno { color: var(--subtle); font-family: var(--font-code); }
  .ts { color: var(--muted); font-family: var(--font-code); }
  .model { color: var(--focus); font-family: var(--font-code); }
  .what { color: var(--muted); }

  .badge {
    display: inline-flex;
    min-height: 1.35rem;
    align-items: center;
    border: 1px solid var(--border);
    border-radius: 999px;
    padding: 0 0.45rem;
    font-size: 0.75rem;
    color: var(--muted);
    background: #12181d;
  }

  .badge.tool { color: var(--tool); border-color: color-mix(in srgb, var(--tool) 45%, var(--border)); }
  .badge.reply { color: var(--accent); border-color: color-mix(in srgb, var(--accent) 45%, var(--border)); }
  .badge.error { color: var(--error); border-color: color-mix(in srgb, var(--error) 45%, var(--border)); }

  .msg,
  .reasoning,
  .content,
  .tool,
  .err,
  pre.raw {
    font-family: var(--font-code);
    font-size: 0.8125rem;
  }

  .msg { margin: 0.35rem 0; }
  .role { color: var(--accent); }
  .name { color: var(--subtle); }
  .reasoning { color: var(--muted); font-style: italic; white-space: pre-wrap; margin: 0.45rem 0; }
  .content { color: var(--text); white-space: pre-wrap; overflow-wrap: anywhere; }
  .tool { color: var(--tool); white-space: pre-wrap; overflow-wrap: anywhere; margin: 0.45rem 0; }
  .err { color: var(--error); white-space: pre-wrap; overflow-wrap: anywhere; margin: 0.45rem 0; }

  details { margin: 0.45rem 0 0; }

  details > summary {
    cursor: pointer;
    color: var(--muted);
    font-size: 0.8125rem;
    min-height: 1.75rem;
    padding: 0.25rem 0;
  }

  details .content,
  details .msg { margin-top: 0.35rem; }

  pre.raw {
    background: #0b0f12;
    color: #b1decf;
    padding: 0.75rem;
    overflow: auto;
    max-height: 22rem;
    margin: 0.35rem 0 0;
    border-radius: var(--radius);
    border: 1px solid #263038;
  }

  .sr-only {
    position: absolute;
    width: 1px;
    height: 1px;
    overflow: hidden;
    clip: rect(0 0 0 0);
    white-space: nowrap;
  }

  @media (min-width: 48rem) {
    header {
      grid-template-columns: minmax(0, 1fr) auto;
      align-items: center;
    }

    .toolbar {
      grid-template-columns: minmax(18rem, 1fr) auto;
      align-items: center;
    }

    #feed { padding: 1rem 1.25rem; }
  }

  @media (max-width: 42rem) {
    .head {
      grid-template-columns: auto 1fr;
      align-items: center;
    }

    .head .ts { justify-self: end; }
    .head .badge { grid-column: 1; }
    .head .model { grid-column: 2; }
    .head .what { grid-column: 1 / -1; white-space: normal; }
    select { max-width: none; }
  }

  @media (prefers-reduced-motion: reduce) {
    * { scroll-behavior: auto !important; }
  }
</style>
</head>
<body>
<div class="topbar">
  <header>
    <div>
      <h1>aurora transcript</h1>
      <div class="meta">
        <span id="count" class="pill" aria-live="polite">0 turns</span>
        <span id="visibleCount" class="pill" aria-live="polite">0 shown</span>
        <span id="status" class="pill" aria-live="polite">following live</span>
      </div>
    </div>
    <button type="button" id="followButton" hidden>Follow live</button>
  </header>
  <div class="toolbar" aria-label="Transcript controls">
    <div class="searchbox" role="search">
      <label for="searchInput" class="sr-only">Search turns</label>
      <input id="searchInput" type="search" autocomplete="off" placeholder="Search turns" aria-keyshortcuts="/">
    </div>
    <div class="control-row">
      <label class="filter-label" for="typeFilter">Type</label>
      <select id="typeFilter" aria-label="Filter turns">
        <option value="all">All turns</option>
        <option value="tool">Tools</option>
        <option value="reply">Replies</option>
        <option value="error">Errors</option>
      </select>
      <button type="button" id="clearFiltersButton" hidden>Clear</button>
    </div>
  </div>
</div>
<main id="feed" aria-label="Transcript turns"></main>
<div id="empty">waiting for the agent...</div>
<div id="noMatches" hidden>No matching turns</div>
<div id="live" class="sr-only" aria-live="polite"></div>
<script>
let have = 0;
let generation = '';
let following = true;
let polling = false;
let newWhilePaused = 0;
const feed = document.getElementById('feed');
const statusEl = document.getElementById('status');
const countEl = document.getElementById('count');
const visibleCountEl = document.getElementById('visibleCount');
const emptyEl = document.getElementById('empty');
const noMatchesEl = document.getElementById('noMatches');
const liveEl = document.getElementById('live');
const followButton = document.getElementById('followButton');
const searchInput = document.getElementById('searchInput');
const typeFilter = document.getElementById('typeFilter');
const clearFiltersButton = document.getElementById('clearFiltersButton');

function esc(s){
  return (s==null?'':String(s)).replace(/[&<>]/g, c=>({'&':'&amp;','<':'&lt;','>':'&gt;'}[c]));
}

function nearBottom(){
  return window.innerHeight + window.scrollY >= document.body.scrollHeight - 48;
}

function fmtTs(s){
  const m = /T(\d\d:\d\d:\d\d)/.exec(s||'');
  return m ? m[1] : (s||'');
}

function response(t){ return (t && t.response) || {}; }
function toolCalls(r){ return (r && r.tool_calls) || []; }
function messages(t){ return (t && t.request_messages) || []; }

function turnKind(t){
  const r = response(t);
  if (r.error) return 'error';
  if (toolCalls(r).length) return 'tool';
  if (r.content) return 'reply';
  return 'turn';
}

function kindLabel(kind){
  return ({error:'error', tool:'tool', reply:'reply', turn:'turn'})[kind] || 'turn';
}

function summaryText(t){
  const r = response(t);
  const calls = toolCalls(r);
  if (r.error) return 'error';
  if (calls.length) return 'assistant: tool ' + calls.map(c=>c.name||'(unnamed)').join(', ');
  if (r.reasoning && !r.content) return 'assistant: reasoning';
  if (r.content) return 'assistant: ' + preview(r.content, 90);
  return 'turn';
}

function preview(s, n){
  s = (s==null?'':String(s)).replace(/\s+/g,' ').trim();
  return s.length>n ? s.slice(0,n)+'...' : s;
}

function collectSearchText(t){
  const r = response(t);
  const parts = [fmtTs(t.timestamp), t.model, summaryText(t), turnKind(t), r.reasoning, r.content];
  for (const c of toolCalls(r)) parts.push(c.name, c.arguments);
  for (const m of messages(t)){
    parts.push(m.role, m.name, m.content);
    for (const c of m.tool_calls || []) parts.push(c.name, c.arguments);
  }
  if (r.error) parts.push(JSON.stringify(r.error));
  return parts.filter(Boolean).join(' ').toLowerCase();
}

function turnCountText(total){
  return total + (total===1 ? ' turn' : ' turns');
}

function shownCountText(visible, total){
  if (total === 0) return '0 shown';
  return visible === total ? total + ' shown' : visible + ' of ' + total + ' shown';
}

function render(t){
  const r = response(t);
  const kind = turnKind(t);
  const card = document.createElement('article');
  card.className = 'card' + (kind === 'error' ? ' error' : '');
  card.dataset.kind = kind;
  card.dataset.search = collectSearchText(t);
  const prev = feed.querySelector('.card.latest');
  if (prev) prev.classList.remove('latest');
  card.classList.add('latest');

  let html = '<div class="head"><span class="turnno">#'+esc((t.index||0)+1)+'</span>'
    + '<span class="ts">'+esc(fmtTs(t.timestamp))+'</span>'
    + '<span class="badge '+esc(kind)+'">'+esc(kindLabel(kind))+'</span>'
    + '<span class="model">'+esc(t.model||'')+'</span>'
    + '<span class="what">'+esc(summaryText(t))+'</span></div>';

  if (r.reasoning) html += '<div class="reasoning">'+esc(r.reasoning)+'</div>';
  for (const c of toolCalls(r)){
    html += '<div class="tool">'+esc(c.name||'(unnamed)')+' '+esc(c.arguments||'')+'</div>';
  }
  if (r.error) html += '<div class="err">'+esc(JSON.stringify(r.error))+'</div>';

  if (r.content){
    const p = preview(r.content, 72);
    html += '<details><summary>reply'+(p?': '+esc(p):'')+'</summary>'
      + '<div class="content">'+esc(r.content)+'</div></details>';
  }

  if (messages(t).length){
    let ctx = '';
    for (const m of messages(t)){
      let line = '<div class="msg"><span class="role">'+esc(m.role)+'</span>'
        + (m.name?' <span class="name">('+esc(m.name)+')</span>':'') + ' ';
      if (m.content) line += '<span class="content">'+esc(m.content)+'</span>';
      for (const c of m.tool_calls || []){
        line += '<span class="tool">'+esc(c.name||'(unnamed)')+' '+esc(c.arguments||'')+'</span>';
      }
      line += '</div>';
      ctx += line;
    }
    html += '<details><summary>context - '+messages(t).length+' messages</summary>'+ctx+'</details>';
  }

  html += '<details><summary>raw json</summary><pre class="raw">'+esc(JSON.stringify(t, null, 2))+'</pre></details>';

  card.innerHTML = html;
  feed.appendChild(card);
}

function filtersActive(){
  return Boolean(searchInput.value.trim()) || typeFilter.value !== 'all';
}

function applyFilters(){
  const q = searchInput.value.trim().toLowerCase();
  const type = typeFilter.value;
  let visible = 0;
  const total = feed.querySelectorAll('.card').length;
  for (const card of feed.querySelectorAll('.card')){
    const okType = type === 'all' || card.dataset.kind === type;
    const okSearch = !q || card.dataset.search.includes(q);
    const show = okType && okSearch;
    card.hidden = !show;
    if (show) visible += 1;
  }
  visibleCountEl.textContent = shownCountText(visible, total);
  clearFiltersButton.hidden = !filtersActive();
  noMatchesEl.hidden = visible > 0 || total === 0;
}

function resetFeed(){
  feed.replaceChildren();
  have = 0;
  newWhilePaused = 0;
  emptyEl.style.display = '';
  countEl.textContent = turnCountText(0);
  liveEl.textContent = turnCountText(0);
  applyFilters();
  setStatus();
}

function focusSearch(){
  searchInput.focus();
  searchInput.select();
}

function clearFilters(){
  searchInput.value = '';
  typeFilter.value = 'all';
  applyFilters();
}

function isTypingTarget(el){
  if (!el) return false;
  const tag = el.tagName;
  return tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || el.isContentEditable;
}

function setStatus(){
  if (following){
    statusEl.textContent = 'following live';
    statusEl.className = 'pill';
    followButton.hidden = true;
    followButton.textContent = 'Follow live';
  } else {
    statusEl.textContent = newWhilePaused ? newWhilePaused + ' new turns' : 'paused';
    statusEl.className = 'pill paused';
    followButton.hidden = false;
    followButton.textContent = newWhilePaused ? 'Follow ' + newWhilePaused + ' new' : 'Follow live';
  }
}

async function fetchTurns(since){
  const res = await fetch('/api/turns?since='+since+'&generation='+encodeURIComponent(generation));
  if (!res.ok) return null;
  return await res.json();
}

async function poll(){
  if (polling) return;
  polling = true;
  try {
    let data = await fetchTurns(have);
    if (!data) return;
    if (generation && generation !== data.generation){
      resetFeed();
    } else if (typeof data.total === 'number' && data.total < have){
      resetFeed();
      data = await fetchTurns(0);
      if (!data) return;
    }
    generation = data.generation;
    if (typeof data.total === 'number'){
      emptyEl.style.display = data.total > 0 ? 'none' : '';
      countEl.textContent = turnCountText(data.total);
    }
    if (data.turns && data.turns.length){
      const wasNear = nearBottom();
      for (const t of data.turns) render(t);
      have = data.next;
      liveEl.textContent = turnCountText(data.total);
      applyFilters();
      if (following && wasNear) window.scrollTo({ top: document.body.scrollHeight, behavior: 'auto' });
      else if (!following){ newWhilePaused += data.turns.length; setStatus(); }
    } else if (typeof data.total === 'number') {
      have = data.next;
      applyFilters();
    }
  } catch (e) {
    return;
  } finally {
    polling = false;
  }
}

function follow(){
  following = true;
  newWhilePaused = 0;
  setStatus();
  window.scrollTo({ top: document.body.scrollHeight, behavior: 'auto' });
}

window.addEventListener('scroll', ()=>{
  if (nearBottom()){
    if(!following){ following = true; newWhilePaused = 0; setStatus(); }
  } else if (following){
    following = false;
    setStatus();
  }
});
followButton.addEventListener('click', follow);
searchInput.addEventListener('input', applyFilters);
typeFilter.addEventListener('change', applyFilters);
clearFiltersButton.addEventListener('click', clearFilters);
document.addEventListener('keydown', e=>{
  if (e.key === '/' && !e.ctrlKey && !e.metaKey && !e.altKey && !isTypingTarget(e.target)){
    e.preventDefault();
    focusSearch();
  } else if (e.key === 'Escape' && filtersActive()){
    clearFilters();
  }
});

poll();
setStatus();
applyFilters();
setInterval(poll, 2000);
</script>
</body>
</html>
"""


class ViewerHandler(http.server.BaseHTTPRequestHandler):
    timeout = 10

    def log_message(self, *args):
        pass

    def _send(self, status, body, content_type):
        encoded = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(encoded)))
        for name, value in SECURITY_HEADERS.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(encoded)

    def do_GET(self):
        hosts = self.headers.get_all("Host") or []
        authority = _LOCAL_AUTHORITY.fullmatch(hosts[0].strip()) if len(hosts) == 1 else None
        if authority is None or (
            authority.group(1) is not None and not 1 <= int(authority.group(1)) <= 65535
        ):
            self._send(421, '{"error":"misdirected_request"}', "application/json")
            return
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path == "/":
            self._send(200, PAGE_HTML, "text/html; charset=utf-8")
            return
        if parsed.path == "/api/turns":
            since = 0
            query = urllib.parse.parse_qs(parsed.query)
            if query.get("since"):
                try:
                    since = int(query["since"][0])
                except ValueError:
                    since = 0
            transcript_path = os.path.join(TRANSCRIPT_DIR, TRANSCRIPT_NAME)
            turns, total, next_index, generation = _cursor_page(
                transcript_path, max(0, since), query.get("generation", [None])[0]
            )
            self._send(
                200,
                json.dumps(
                    {"turns": turns, "total": total, "next": next_index, "generation": generation}
                ),
                "application/json",
            )
            return
        self._send(404, "not found", "text/plain")


class _Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True

    def __init__(self, *args, **kwargs):
        self._permits = threading.BoundedSemaphore(MAX_IN_FLIGHT_REQUESTS)
        super().__init__(*args, **kwargs)

    def process_request(self, request, client_address):
        if not self._permits.acquire(blocking=False):
            try:
                request.settimeout(1)
                request.sendall(b"HTTP/1.0 503 Service Unavailable\r\nContent-Length: 0\r\n\r\n")
            except OSError:
                pass
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self._permits.release()
            self.shutdown_request(request)

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._permits.release()


def make_server(port):
    return _Server(("0.0.0.0", port), ViewerHandler)


def main():
    server = make_server(VIEWER_PORT)
    print(
        f"transcript viewer on http://localhost:{VIEWER_PORT} (reading {TRANSCRIPT_DIR}/{TRANSCRIPT_NAME})"
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
