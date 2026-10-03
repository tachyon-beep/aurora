/* Agent history: one host's recorded history read as a continuous stream of turns.
   Every block is built from the read-only JSON API with DOM methods; recorded text only
   ever reaches the page through textContent or text nodes. Sections: constants and DOM
   helpers, formatting, api, state, URL, layout, stream (render, mount, paging, eviction,
   reading position), header, navigator, hosts and snapshot, inspector, keyboard, boot. */
"use strict";
(function () {
  // ---------------------------------------------------------------- constants, helpers
  const STREAM_PAGE = 40;
  const LIFE_PAGE = 50;
  const TURN_ROWS = 200;
  const MAX_TURN_BLOCKS = 60;
  const MAX_ROWS = 200;
  const MAX_LIFE_BLOCKS = 40;
  const READ_LINE = 96;
  const NAV_MIN = 220;
  const STREAM_MIN = 680;
  const INSP_W = 420;
  const NAV_STRIP = 36;
  const BLOCKS = ".lifestart, .tb, .boundary, .unplaced";

  const $ = (id) => document.getElementById(id);

  function el(tag, cls, text) {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function button(cls, text, onClick) {
    const node = el("button", cls, text);
    node.type = "button";
    if (onClick) node.addEventListener("click", onClick);
    return node;
  }

  function sep(parent) {
    parent.append(" · ");
  }

  function esc(value) {
    return window.CSS && CSS.escape ? CSS.escape(value) : String(value).replace(/["\\]/g, "\\$&");
  }

  // ---------------------------------------------------------------- formatting
  function iso(epoch) {
    return new Date(epoch * 1000).toISOString();
  }
  function hms(epoch) {
    return epoch == null ? "time not recorded" : iso(epoch).slice(11, 19);
  }
  function hm(epoch) {
    return epoch == null ? "—" : iso(epoch).slice(11, 16);
  }
  function day(epoch) {
    return iso(epoch).slice(0, 10);
  }
  function stamp(epoch) {
    return epoch == null ? "time not recorded" : `${day(epoch)} ${hms(epoch)} UTC`;
  }
  function span(a, b) {
    if (a == null && b == null) return "times not recorded";
    if (a == null || b == null) return stamp(a == null ? b : a);
    if (day(a) === day(b)) return `${day(a)} ${hms(a)}–${hms(b)} UTC`;
    return `${stamp(a)} – ${stamp(b)}`;
  }
  function duration(seconds) {
    const s = Math.max(0, Math.round(seconds));
    if (s < 60) return `${s} s`;
    const m = Math.floor(s / 60);
    if (m < 60) return s % 60 ? `${m} min ${s % 60} s` : `${m} min`;
    const h = Math.floor(m / 60);
    if (h < 48) return m % 60 ? `${h} h ${m % 60} min` : `${h} h`;
    const d = Math.floor(h / 24);
    return h % 24 ? `${d} d ${h % 24} h` : `${d} d`;
  }
  function count(n) {
    return Number(n).toLocaleString("en-US");
  }
  function plural(n, one, many) {
    return `${count(n)} ${n === 1 ? one : many}`;
  }
  function clip(text, n) {
    const value = String(text);
    return value.length > n ? value.slice(0, n - 1) + "…" : value;
  }
  const ENDINGS = { declared: "Declared ending", harness: "Harness ending", unknown: "Ending unknown" };
  function ending(life) {
    if (!life) return "";
    if (life.ending_label == null) return "No tombstone yet";
    return ENDINGS[life.ending_kind] || "Ending unknown";
  }
  function lifeName(ordinal) {
    return ordinal == null ? "Life" : `Life ${ordinal}`;
  }
  function cursorIx(cursor) {
    return cursor ? Number(String(cursor).split(".")[0]) : null;
  }

  // ---------------------------------------------------------------- api
  class ApiError extends Error {
    constructor(status, body) {
      super(`HTTP ${status}`);
      this.status = status;
      this.body = body || {};
    }
  }
  const channels = new Map();

  /* One JSON request. A request on a named channel aborts the older request on that
     channel, so a late answer can never land over a newer one. */
  async function api(path, opts) {
    const channel = opts && opts.channel;
    const ctl = new AbortController();
    if (channel) {
      const old = channels.get(channel);
      if (old) old.abort();
      channels.set(channel, ctl);
    }
    try {
      const res = await fetch(path, {
        signal: ctl.signal,
        headers: { Accept: "application/json" },
        cache: "no-store",
        credentials: "same-origin",
      });
      let body = null;
      try {
        body = await res.json();
      } catch (err) {
        if (ctl.signal.aborted) throw err;
        body = null;
      }
      if (!res.ok) throw new ApiError(res.status, body);
      return body;
    } finally {
      if (channel && channels.get(channel) === ctl) channels.delete(channel);
    }
  }
  function abortChannels(prefix) {
    for (const [name, ctl] of [...channels]) {
      if (!prefix || name.startsWith(prefix)) {
        ctl.abort();
        channels.delete(name);
      }
    }
  }
  function aborted(err) {
    return err && err.name === "AbortError";
  }
  function query(path, params) {
    const out = new URLSearchParams();
    for (const [name, value] of Object.entries(params)) {
      if (value !== null && value !== undefined && value !== false && value !== "") {
        out.set(name, String(value));
      }
    }
    return `${path}?${out.toString()}`;
  }

  // ---------------------------------------------------------------- state
  const S = {
    host: null, // the selected host number
    hosts: [], // /api/hosts rows
    worker: "off",
    rev: null, // the index revision this workspace reads
    pos: null, // the reading position: {type, life, cursor, key, attempt, el}
    lifeMemory: new Map(), // life identity -> last position read inside it
    following: true, // the navigator keeps the reading marker in view
    pins: [], // inspector pin history; the open pin is the last
    gen: 0, // workspace generation; answers for an older one are dropped
    explicit: null, // an explicitly selected attempt or standalone entry: {el, key}
    lives: new Map(), // identity -> LifeRow
    livesByIx: new Map(), // ix -> LifeRow
    ordinals: new Map(), // identity -> ordinal, learned from stream items
    turnOf: new Map(), // entry key -> {ordinal, turn}
    totalLives: null,
    tombstones: 0,
    undatable: 0,
    unplaced: 0,
    workspaces: new Map(), // host -> {target, rev, lifeMemory}
    notices: new Map(),
    stream: {
      gen: 0,
      mounted: false, // whether any item is mounted between the edges
      hasEarlier: false,
      hasLater: false,
      loading: { before: null, after: null },
      failed: { before: false, after: false },
    },
    nav: {
      rows: [], // LifeRows in the loaded window
      hasEarlier: false,
      hasLater: false,
      loaded: false,
      failed: false,
      expanded: new Map(), // identity -> bool, the reader's choice
      turns: new Map(), // identity -> {rows, hasLater, loading, failed}
      progUntil: 0,
      pending: false, // an expansion change waits for the pointer or focus to leave
    },
  };

  const stream = $("stream");
  const tree = $("tree");
  const main = $("main");

  // ---------------------------------------------------------------- URL
  function readUrl() {
    const p = new URLSearchParams(location.search);
    const int = (name) => {
      const v = p.get(name);
      return v && /^\d+$/.test(v) ? Number(v) : null;
    };
    const target = { host: int("host"), rev: int("rev"), pin: p.get("pin") || null };
    if (p.get("entry")) target.entry = p.get("entry");
    else if (p.get("life")) {
      target.life = p.get("life");
      if (p.get("at") === "end") target.at = "end";
    } else if (p.get("latest") === "1") target.latest = true;
    else if (p.get("unplaced") === "1") target.unplaced = true;
    return target;
  }

  function posParams(pos) {
    if (!pos) return {};
    switch (pos.type) {
      case "life_start":
        return { life: pos.life };
      case "life_end":
        return { life: pos.life, at: "end" };
      case "turn":
        return { entry: pos.attempt || pos.key };
      case "entry":
        return { entry: pos.key };
      case "unplaced":
        return { unplaced: 1 };
      default:
        return {};
    }
  }

  function pageUrl(opts) {
    const withRev = !opts || opts.rev !== false;
    const params = { host: S.host, ...posParams(S.pos) };
    const pin = currentPin();
    if (pin) params.pin = pin.id;
    if (withRev && S.rev != null) params.rev = S.rev;
    return query("/history", params);
  }

  /* The link a target names, for a workspace whose target did not open: the reader keeps
     the address they asked for. */
  function targetUrl(target) {
    const params = { host: S.host };
    if (target.entry) params.entry = target.entry;
    else if (target.life) {
      params.life = target.life;
      if (target.at) params.at = target.at;
    } else if (target.latest) params.latest = 1;
    else if (target.unplaced) params.unplaced = 1;
    if (target.pin) params.pin = target.pin;
    if (S.rev != null) params.rev = S.rev;
    return query("/history", params);
  }

  function replaceUrl(url) {
    if (S.host == null) return;
    try {
      history.replaceState({ history: 1 }, "", url || pageUrl());
    } catch (err) {
      /* a sandboxed frame may refuse; the page still reads */
    }
  }

  function pushUrl(url) {
    if (S.host == null) return;
    try {
      history.pushState({ history: 1 }, "", url || pageUrl());
    } catch (err) {
      /* as above */
    }
  }

  // ---------------------------------------------------------------- layout
  /* The one window rule: the navigator collapses to its strip when the viewport cannot
     hold the navigator's minimum, a 680 px stream and the open inspector. */
  function fitLayout() {
    preserveAnchor(() => {
      const inspecting = !$("insp").hidden;
      const need = NAV_MIN + STREAM_MIN + (inspecting ? INSP_W : 0);
      const collapse = window.innerWidth < need;
      main.classList.toggle("navcollapsed", collapse);
      main.classList.toggle("inspecting", inspecting);
      // Collapsed, the inspector narrows the stream only while 680 px remain beside it.
      const overlay = collapse && window.innerWidth - NAV_STRIP - INSP_W < STREAM_MIN;
      main.classList.toggle("overlay", overlay);
      // An overlaid inspector covers the stream, never the reader header's controls.
      $("insp").style.top = overlay ? `${$("rh").offsetHeight}px` : "";
      if (!collapse) main.classList.remove("navshown");
      $("navstrip").hidden = !collapse;
      $("hidenav").hidden = !(collapse && main.classList.contains("navshown"));
      const header = stream.querySelector(".tb-h");
      const sticky = $("rh").offsetHeight + (header ? header.offsetHeight : 0);
      stream.classList.toggle("unstick", sticky > window.innerHeight / 4);
    });
  }

  function readingLine() {
    if (stream.classList.contains("unstick")) return READ_LINE;
    const header = stream.querySelector(".tb-h");
    return Math.max(READ_LINE, header ? header.offsetHeight + 8 : 0);
  }

  function readingY() {
    return stream.getBoundingClientRect().top + readingLine();
  }

  /* Run a DOM change while keeping the reading anchor where it is on screen: the
     anchor's offset from the reading line is measured before and restored after. */
  function preserveAnchor(change) {
    const anchor = S.pos && S.pos.el && S.pos.el.isConnected ? S.pos.el : blockAt(readingY());
    if (!anchor || anchor.parentNode !== stream) {
      change();
      return;
    }
    // Whole-pixel layout offsets, so repeated changes cannot accumulate rounding drift.
    const before = anchor.offsetTop - stream.scrollTop;
    change();
    if (anchor.isConnected) {
      const want = anchor.offsetTop - before;
      if (want !== stream.scrollTop) stream.scrollTop = want;
    }
  }

  // ---------------------------------------------------------------- stream: rendering
  const ITEM = new WeakMap();

  function learn(item) {
    if (item.type === "life_start" || item.type === "life_end") {
      rememberLife(item.life);
    } else if (item.type === "turn") {
      S.ordinals.set(item.life, item.life_ordinal);
      S.turnOf.set(item.key, { ordinal: item.life_ordinal, turn: item.turn });
      for (const r of item.refused) S.turnOf.set(r.key, { ordinal: item.life_ordinal, turn: item.turn });
    }
  }

  function rememberLife(life) {
    if (!life) return;
    S.lives.set(life.identity, life);
    S.livesByIx.set(life.ix, life);
    S.ordinals.set(life.identity, life.ordinal);
  }

  function ordinalOf(identity) {
    if (identity == null) return null;
    const life = S.lives.get(identity);
    if (life) return life.ordinal;
    return S.ordinals.has(identity) ? S.ordinals.get(identity) : null;
  }

  function renderItem(item) {
    learn(item);
    let node;
    switch (item.type) {
      case "life_start":
        node = renderLifeStart(item);
        break;
      case "life_end":
        node = renderBoundary(item);
        break;
      case "turn":
        node = renderTurn(item);
        break;
      case "row":
        node = renderRow(item);
        break;
      case "unplaced_start":
        node = renderUnplaced(item);
        break;
      default:
        return null;
    }
    node.dataset.cursor = item.cursor;
    ITEM.set(node, item);
    return node;
  }

  function lifeFacts(life) {
    const parts = [];
    if (life.empty) {
      parts.push("No indexed entries");
      parts.push(`boundary interval ${span(life.began_epoch, life.ended_epoch)}`);
    } else {
      parts.push(plural(life.turns, "turn", "turns"));
      if (life.subcalls) parts.push(plural(life.subcalls, "sub-call", "sub-calls"));
      if (life.stream_requests) {
        parts.push(plural(life.stream_requests, "stream request", "stream requests"));
      }
      if (life.errors) parts.push(plural(life.errors, "error", "errors"));
      if (life.self_edits) parts.push(plural(life.self_edits, "self-edit", "self-edits"));
      parts.push(`recorded ${span(life.first_epoch, life.last_epoch)}`);
    }
    parts.push(ending(life));
    return parts.join(" · ");
  }

  function renderLifeStart(item) {
    const life = item.life;
    const node = el("section", "lifestart");
    node.dataset.life = life.identity;
    node.dataset.ix = String(life.ix);
    const head = el("div", "lh");
    const h = el("h3", null, lifeName(life.ordinal));
    h.tabIndex = -1;
    head.append(h, el("span", "dim num", lifeFacts(life)));
    if (life.inexact) head.append(el("span", "badge warn", "Boundaries inexact"));
    node.append(head);
    node.append(renderSummary(item.summary || { status: life.summary_status }, life));
    return node;
  }

  const ACTIVITY = {
    off: "Worker off",
    queued: "Queued",
    writing: "Writing",
    failed: "Last attempt failed",
    budget: "Budget paused",
  };

  function renderSummary(view, life) {
    switch (view.status) {
      case "recording":
        return el("p", "sumstate", "Summary is written when this life ends");
      case "no_entries":
        return el("p", "sumstate", "No indexed entries for this life");
      case "withdrawn":
        return el("p", "sumstate", "Summary withdrawn: this life no longer has an ending tombstone");
      case "available":
        if (view.version) return renderAiSummary(view, life);
        return el("p", "sumstate", "No summary written");
      default:
        return renderNoSummary(view);
    }
  }

  function renderNoSummary(view) {
    const node = el("p", "sumstate", "No summary written");
    const activity = view.activity;
    if (activity === "failed") {
      sep(node);
      node.append(el("span", "fault", "Last attempt failed"));
      const job = view.job;
      if (job && job.attempts) {
        sep(node);
        node.append(plural(job.attempts, "attempt", "attempts"));
      }
      if (job && job.last_error) {
        sep(node);
        node.append(clip(job.last_error, 200));
      }
    } else if (activity && activity !== "idle" && activity !== "off") {
      sep(node);
      node.append(ACTIVITY[activity] || activity);
    }
    return node;
  }

  function renderAiSummary(view, life) {
    const version = view.version;
    const box = el("div", "ai");
    const head = el("div", "ai-h");
    head.append(el("span", "ailabel", "AI summary"));
    head.append(el("span", null, "what it did and accomplished"));
    const meta = [version.template];
    if (version.written_at != null) {
      let written = `written ${stamp(version.written_at)}`;
      if (version.life_ended_at != null && version.written_at >= version.life_ended_at) {
        written += `, ${duration(version.written_at - version.life_ended_at)} after the life ended`;
      }
      meta.push(written);
    }
    if (version.model) meta.push(`model ${version.model}`);
    meta.push(`version ${String(version.id).slice(0, 8)}`);
    head.append(el("span", "num", meta.join(" · ")));
    if (view.coverage === "all") head.append(el("span", "badge ok", "All indexed inputs"));
    else if (view.coverage === "partial") head.append(el("span", "badge warn", "Partial inputs"));
    else head.append(el("span", "badge old", "Coverage unavailable"));
    if (view.freshness === "current") head.append(el("span", "badge ok", "Current for selected snapshot"));
    else if (view.freshness === "older") head.append(el("span", "badge old", "Older snapshot"));
    else head.append(el("span", "badge old", "Freshness unavailable"));
    if (view.activity && view.activity !== "idle") {
      const cls = view.activity === "failed" ? "badge bad" : "badge old";
      head.append(el("span", cls, ACTIVITY[view.activity] || view.activity));
    }
    box.append(head);

    const prose = el("div", "prose");
    (version.paragraphs || []).forEach((paragraph, pi) => {
      const p = el("p");
      paragraph.forEach((sentence, si) => {
        if (si) p.append(" ");
        const text = pi === 1 && si === 0 ? el("span", "acc", sentence.text) : document.createTextNode(sentence.text);
        p.append(text);
        for (const cite of sentence.cites || []) p.append(renderCite(cite, life));
      });
      prose.append(p);
    });
    box.append(prose);
    if (version.ledger) box.append(renderLedger(version.ledger, life));
    return box;
  }

  function entryHref(key) {
    return query("/history", { host: S.host, entry: key });
  }

  function citeLabel(key) {
    const at = S.turnOf.get(key);
    return at ? `T${at.turn}` : "Entry";
  }

  function renderCite(cite, life) {
    if (cite.type === "entry") {
      const a = el("a", "cite", citeLabel(cite.key) + (cite.partial ? " · partly read" : ""));
      a.href = entryHref(cite.key);
      a.dataset.go = "entry";
      a.dataset.key = cite.key;
      return a;
    }
    if (cite.type === "tombstone") {
      const a = el("a", "cite", "Tombstone");
      const ended = life && life.ending_label === cite.label ? life.identity : null;
      a.href = ended
        ? query("/history", { host: S.host, life: ended, at: "end" })
        : query("/history", { host: S.host, life: `after:${cite.label}` });
      a.dataset.go = "tombstone";
      a.dataset.label = cite.label;
      if (ended) a.dataset.life = ended;
      return a;
    }
    const b = button("cite linkish", "Ledger");
    b.dataset.go = "ledger";
    return b;
  }

  function ledgerTurn(entry, life) {
    const a = el("a", null, entry.turn == null ? "entry" : `Turn ${entry.turn}`);
    a.href = entryHref(entry.key);
    a.dataset.go = "entry";
    a.dataset.key = entry.key;
    if (entry.turn != null && life) S.turnOf.set(entry.key, { ordinal: life.ordinal, turn: entry.turn });
    return a;
  }

  function renderLedger(ledger, life) {
    const details = el("details", "ledger");
    const calls = (ledger.tools || []).reduce((n, t) => n + t.count, 0);
    const facts = ["Action ledger", "recorded, not AI", plural(calls, "call", "calls")];
    const edits = ledger.self_edits || [];
    const refusals = ledger.refusals || [];
    const writes = ledger.writes || [];
    if (edits.length) facts.push(plural(edits.length, "self-edit", "self-edits"));
    if (refusals.length) facts.push(plural(refusals.length, "refused attempt", "refused attempts"));
    if (ledger.errors) facts.push(plural(ledger.errors, "error", "errors"));
    details.append(el("summary", null, facts.join(" · ")));
    const list = (title, rows, fill) => {
      if (!rows.length) return;
      details.append(el("h4", null, title));
      const ul = el("ul", "num");
      for (const row of rows) {
        const li = el("li");
        fill(li, row);
        ul.append(li);
      }
      details.append(ul);
    };
    list("Tool calls", ledger.tools || [], (li, t) => li.append(`${t.name} × ${count(t.count)}`));
    list("Self-edits", edits, (li, e) => {
      li.append(ledgerTurn(e, life));
      if (e.kind) li.append(` · ${e.kind}`);
      if (e.added != null || e.removed != null) li.append(` · +${e.added ?? 0} −${e.removed ?? 0}`);
      const fns = e.functions;
      if (fns) {
        for (const [label, names] of [["added", fns.added], ["removed", fns.removed], ["changed", fns.changed]]) {
          if (names && names.length) li.append(` · ${label}: ${names.join(", ")}`);
        }
      }
    });
    list("Refused attempts", refusals, (li, r) => {
      li.append(ledgerTurn(r, life), ` · ${r.outcome}`);
    });
    list("Calls naming /state, /pump or /diode", writes, (li, w) => {
      li.append(ledgerTurn(w, life), ` · ${w.tool} · ${w.target}`);
    });
    if (ledger.errors) details.append(el("p", null, `Errors: ${count(ledger.errors)}`));
    return details;
  }

  function renderBoundary(item) {
    const life = item.life;
    const tomb = item.tombstone || {};
    const node = el("section", "boundary");
    node.dataset.life = life.identity;
    node.dataset.ix = String(life.ix);
    const head = el("div", "bh");
    const h = el("h3", null, `${lifeName(life.ordinal)} ended`);
    h.tabIndex = -1;
    const kind = ENDINGS[tomb.ending_kind] || "Ending unknown";
    const facts = [kind, stamp(tomb.epoch != null ? tomb.epoch : life.ended_epoch)];
    if (tomb.label) facts.push(tomb.label);
    head.append(h, el("span", "dim num", facts.join(" · ")));
    if (life.inexact) head.append(el("span", "inexact", "Boundaries inexact"));
    node.append(head);
    if (tomb.note != null) {
      node.append(el("div", "lbl dim", "Recorded note"));
      node.append(el("div", "note", tomb.note));
    }
    if (item.gap_seconds != null) {
      const next = life.ordinal + 1;
      const at = tomb.epoch != null ? tomb.epoch + item.gap_seconds : null;
      let text = `${lifeName(next)}'s first entry is ${duration(item.gap_seconds)} later`;
      if (at != null) text += `, at ${hms(at)} UTC`;
      node.append(el("div", "gap dim num", text + "."));
    }
    return node;
  }

  function callsText(n) {
    if (!n) return "no calls";
    return plural(n, "call", "calls");
  }

  function outcomeClass(outcome) {
    return outcome === "Reply recorded" ? "ok" : "bad";
  }

  function renderTurn(item) {
    const node = el("article", "tb");
    node.dataset.key = item.key;
    node.dataset.life = item.life;
    node.dataset.turn = String(item.turn);
    const head = el("div", "tb-h");
    const h = el("h3", null, `Turn ${item.turn}`);
    h.tabIndex = -1;
    head.append(h);
    if (item.attempt_count > 1) head.append(el("span", null, `attempt ${item.attempt} of ${item.attempt_count}`));
    head.append(el("span", "num", `${hms(item.epoch)}${item.epoch == null ? "" : " UTC"}`));
    head.append(el("span", outcomeClass(item.outcome), item.outcome));
    head.append(el("span", null, callsText(item.actions.length)));
    if (item.self_edits) head.append(el("span", "se", "Self-edit"));
    node.append(head);

    for (const r of item.refused) node.append(renderAttemptLine(item, r));

    const body = el("div", "tb-b");
    if (!item.reasoning) body.classList.add("noreason");
    body.append(renderLane("think", "Reasoning", item.reasoning, item.key, "reasoning", "No reasoning recorded"));
    body.append(renderLane("say", "Output", item.output, item.key, "output", "No response text"));
    body.append(renderActions(item));
    node.append(body);
    node.append(renderFooter(item));
    return node;
  }

  function renderAttemptLine(item, r) {
    let text = `Attempt ${r.attempt} · ${r.outcome} at ${hms(r.epoch)}`;
    if (r.outcome !== "No reply recorded") text += " · no reply recorded";
    if (r.error) text += ` · ${clip(r.error, 120)}`;
    const line = button("attempt num", text, () => selectAttempt(line, r.key));
    line.dataset.key = r.key;
    line.dataset.pin = `${r.key}:details`;
    return line;
  }

  function renderLane(kind, label, field, key, name, absent) {
    const lane = el("div", `lane ${kind}`);
    lane.append(el("span", "k", label));
    if (!field || field.chars === 0) {
      lane.append(el("p", "notext", absent));
      return lane;
    }
    const prose = el("div", "prose");
    const text = el("div", "text", field.text);
    prose.append(text);
    lane.append(prose);
    if (field.pages > 1) lane.append(continueControl(key, name, field.pages, text));
    return lane;
  }

  /* A field longer than one page shows its first page and appends the rest on request,
     inside the block, keeping the reading line where it was. */
  function continueControl(key, name, pages, target) {
    const box = el("div", "more");
    let page = 1;
    const status = el("span", "fault");
    status.hidden = true;
    const btn = button("btn small", `Continue reading · page 1 of ${pages}`, async () => {
      const gen = S.gen;
      btn.disabled = true;
      status.hidden = true;
      try {
        const res = await api(query("/api/field", { host: S.host, rev: S.rev, key, field: name, page: page + 1 }));
        if (gen !== S.gen || !target.isConnected) return;
        preserveAnchor(() => target.append(document.createTextNode(res.text)));
        page += 1;
        if (page >= pages) {
          const hadFocus = box.contains(document.activeElement);
          box.remove();
          const heading = target.closest(".tb") && target.closest(".tb").querySelector("h3");
          if (hadFocus && heading) heading.focus({ preventScroll: true });
        }
        else btn.textContent = `Continue reading · page ${page} of ${pages}`;
      } catch (err) {
        if (gen !== S.gen) return;
        status.textContent = `Couldn't load page ${page + 1}`;
        status.hidden = false;
        btn.textContent = "Retry";
      } finally {
        btn.disabled = false;
      }
    });
    box.append(btn, status);
    return box;
  }

  function resultLine(action, ordinal) {
    const res = el("span", "res");
    const result = action.result || { state: "none" };
    const size = action.edit && (action.edit.added != null || action.edit.removed != null)
      ? `+${action.edit.added ?? 0} −${action.edit.removed ?? 0}`
      : null;
    if (result.state === "paired") {
      res.append("→ ");
      const where = result.life_ordinal != null && result.life_ordinal !== ordinal
        ? `${lifeName(result.life_ordinal)} · Turn ${result.turn}`
        : `Turn ${result.turn}`;
      res.append(el("b", null, where));
      if (size) res.append(` · ${size}`);
      if (result.line != null) res.append(` · ${result.line}`);
      return res;
    }
    res.classList.add("nores");
    const label = {
      none: "No result indexed",
      unmatched: "Result not matched",
      ambiguous: "Result cannot be matched uniquely",
    }[result.state] || "No result indexed";
    res.append(size ? `${size} · ${label}` : label);
    return res;
  }

  function renderActions(item) {
    const lane = el("div", "lane acts");
    const n = item.actions.length;
    if (!n) {
      lane.append(el("span", "k", "Actions"), el("p", "notext", "No tool calls"));
      return lane;
    }
    lane.append(el("span", "k", `Actions · ${callsText(n)}`));
    const list = el("div", "alist");
    for (const action of item.actions) {
      const row = button("arow");
      row.dataset.call = action.id;
      row.append(el("span", "ix", action.pos));
      const hd = el("span", "hd");
      hd.append(el("span", "nm", action.name));
      if (action.arg) hd.append(el("span", "ar", action.arg));
      row.append(hd);
      row.append(action.self_edit ? el("span", "mk", "Self-edit") : el("span"));
      row.append(resultLine(action, item.life_ordinal));
      row.addEventListener("click", () => {
        pin(action.id, row, `${lifeName(item.life_ordinal)} · Turn ${item.turn} · ${action.name} · call ${action.pos} of ${n}`);
      });
      list.append(row);
    }
    lane.append(list);
    return lane;
  }

  function renderFooter(item) {
    const foot = el("div", "tb-f");
    const input = item.input || {};
    let inputText;
    if (input.identical_to_attempt != null) inputText = `No new input · same request as attempt ${input.identical_to_attempt}`;
    else if (input.new == null) inputText = "Input received";
    else inputText = `Input ${count(input.new)} new`;
    const origin = `${lifeName(item.life_ordinal)} · Turn ${item.turn}`;
    const links = [
      [inputText, "input", "Input received"],
      [input.sent == null ? "Request" : `Request ${count(input.sent)} sent`, "request", "Request as sent"],
      ["Record details", "details", "Record details"],
      ["Raw JSON", "raw", "Raw JSON"],
    ];
    for (const [text, part, title] of links) {
      const id = `${item.key}:${part}`;
      const b = button(null, text);
      b.dataset.pin = id;
      b.addEventListener("click", () => pin(id, b, `${origin} · ${title}`));
      foot.append(b);
    }
    return foot;
  }

  const ROW_TAGS = { subcall: "Sub-call", stream: "Stream request", unreadable: "Unreadable entry", loop: "Loop entry" };

  function rowTitle(item) {
    const tag = ROW_TAGS[item.kind] || "Entry";
    return item.kind === "stream" && item.stream ? `${tag} · ${item.stream}` : tag;
  }

  function renderRow(item) {
    const row = button("between");
    row.dataset.key = item.key;
    if (item.life) row.dataset.life = item.life;
    row.append(el("span", "tag", rowTitle(item)));
    row.append(el("span", "num", item.epoch == null ? "no time" : hm(item.epoch)));
    if (item.prompt) row.append(el("span", "pr", `"${clip(item.prompt, 90)}"`));
    if (item.kind === "stream" && item.life) row.append(el("span", null, "recorded during this life"));
    if (item.reply_chars != null) row.append(el("span", "num", `reply ${plural(item.reply_chars, "character", "characters")}`));
    if (item.kind !== "unreadable" && item.outcome && item.outcome !== "Reply recorded") {
      row.append(el("span", "bad", item.outcome));
    }
    row.addEventListener("click", () => selectRow(row));
    return row;
  }

  function renderUnplaced(item) {
    const node = el("section", "unplaced");
    const h = el("h3", null, "Unplaced entries");
    h.tabIndex = -1;
    node.append(h);
    node.append(el("p", "dim", `${plural(item.count, "entry", "entries")} that cannot be placed in a life, because the entry or a tombstone has no usable time. No life is invented for them.`));
    return node;
  }

  // ---------------------------------------------------------------- stream: mounting and paging
  const edgeTop = el("div", "edge");
  const edgeBottom = el("div", "edge");
  edgeTop.id = "edge-before";
  edgeBottom.id = "edge-after";

  function clearStream() {
    const st = S.stream;
    st.gen += 1;
    abortChannels("edge-");
    st.mounted = false;
    st.hasEarlier = false;
    st.hasLater = false;
    st.loading = { before: null, after: null };
    st.failed = { before: false, after: false };
    S.explicit = null;
    stream.replaceChildren();
  }

  function buildItems(items) {
    const nodes = document.createDocumentFragment();
    for (const item of items) {
      const block = renderItem(item);
      if (block) nodes.append(block);
    }
    return nodes;
  }

  /* Replace the stream with one page, the neighbourhood of a target. */
  function mountFresh(page) {
    clearStream();
    const st = S.stream;
    st.hasEarlier = !!page.has_earlier;
    st.hasLater = !!page.has_later;
    stream.append(edgeTop, buildItems(page.items), edgeBottom);
    st.mounted = page.items.length > 0;
    renderEdges();
  }

  function mountEdge(page, dir) {
    const st = S.stream;
    if (dir === "before") st.hasEarlier = !!page.has_earlier;
    else st.hasLater = !!page.has_later;
    if (!page.items.length) return;
    const nodes = buildItems(page.items);
    if (dir === "before") preserveAnchor(() => edgeTop.after(nodes));
    else edgeBottom.before(nodes);
    evict();
  }

  function renderEdges() {
    renderEdge("before");
    renderEdge("after");
  }

  /* The top edge sits above the reading anchor, so any change to its height is made
     while the anchor is held in place. */
  function renderEdge(dir) {
    if (dir === "before") preserveAnchor(() => drawEdge(dir));
    else drawEdge(dir);
  }

  function drawEdge(dir) {
    const st = S.stream;
    const node = dir === "before" ? edgeTop : edgeBottom;
    node.replaceChildren();
    node.className = "edge";
    const has = dir === "before" ? st.hasEarlier : st.hasLater;
    if (st.loading[dir]) {
      node.textContent = dir === "before" ? "Loading earlier turns" : "Loading later turns";
    } else if (st.failed[dir]) {
      node.classList.add("fault");
      node.append(dir === "before" ? "Couldn't load earlier turns" : "Couldn't load later turns");
      sep(node);
      node.append(
        button("linkish", "Retry", () => {
          st.failed[dir] = false;
          loadEdge(dir).then(checkEdges);
        }),
      );
    } else if (has) {
      node.classList.add("idle");
    } else if (dir === "before") {
      node.classList.add("end");
      node.textContent = "Start of indexed history";
    } else {
      node.classList.add("end");
      node.append("End of indexed history");
      sep(node);
      node.append(button("linkish", "Check for new records", checkNew));
    }
  }

  function firstItem() {
    const node = edgeTop.isConnected ? edgeTop.nextElementSibling : null;
    return node && node !== edgeBottom ? node : null;
  }

  function lastItem() {
    const node = edgeBottom.isConnected ? edgeBottom.previousElementSibling : null;
    return node && node !== edgeTop ? node : null;
  }

  function edgeCursor(dir) {
    const node = dir === "before" ? firstItem() : lastItem();
    return node ? node.dataset.cursor : null;
  }

  /* Load the next page beyond a loaded edge. A failure leaves a Retry row at that edge and
     never reads as the end of history. Resolves true when a page was mounted. */
  function loadEdge(dir) {
    const st = S.stream;
    if (st.loading[dir]) return st.loading[dir];
    const has = dir === "before" ? st.hasEarlier : st.hasLater;
    const cursor = edgeCursor(dir);
    if (!has || !cursor || S.host == null) return Promise.resolve(false);
    const gen = st.gen;
    const promise = (async () => {
      try {
        const page = await api(
          query("/api/stream", { host: S.host, rev: S.rev, [dir]: cursor, limit: STREAM_PAGE }),
          { channel: `edge-${dir}` },
        );
        if (gen !== st.gen) return false;
        mountEdge(page, dir);
        st.failed[dir] = false;
        return page.items.length > 0;
      } catch (err) {
        if (aborted(err) || gen !== st.gen) return false;
        if (err.status === 409) revisionGone(err.body.revision);
        st.failed[dir] = true;
        return false;
      } finally {
        if (gen === st.gen) {
          st.loading[dir] = null;
          renderEdge(dir);
          updateHeader();
        }
      }
    })();
    st.loading[dir] = promise;
    renderEdge(dir);
    return promise;
  }

  /* Loading is triggered by the viewport's distance to a loaded edge: within two
     viewport heights, the next page in that direction is requested. */
  function checkEdges() {
    const st = S.stream;
    if (!st.mounted || S.host == null) return;
    const box = stream.getBoundingClientRect();
    const reach = 2 * stream.clientHeight;
    if (st.hasEarlier && !st.loading.before && !st.failed.before) {
      if (edgeTop.getBoundingClientRect().bottom > box.top - reach) {
        loadEdge("before").then((ok) => ok && checkEdges());
      }
    }
    if (st.hasLater && !st.loading.after && !st.failed.after) {
      if (edgeBottom.getBoundingClientRect().top < box.bottom + reach) {
        loadEdge("after").then((ok) => ok && checkEdges());
      }
    }
  }

  function overBudget() {
    return (
      stream.querySelectorAll(".tb").length > MAX_TURN_BLOCKS ||
      stream.querySelectorAll(".between").length > MAX_ROWS ||
      stream.querySelectorAll(".lifestart, .boundary").length > MAX_LIFE_BLOCKS
    );
  }

  function holdsProtected(node) {
    const keep = [S.pos && S.pos.el, document.activeElement, pinOpener()];
    return keep.some((other) => other && node.contains(other));
  }

  /* Over the mounted budget, unmount blocks from the loaded end farther from the reading
     line, one at a time, and that end becomes loadable again. A block is unmounted only
     beyond four viewport heights from the reading line, so an unmounted edge is never
     close enough to be reloaded at once, and never when it holds the reading anchor,
     focus or the inspector's opener. */
  function evict() {
    const st = S.stream;
    const keep = 4 * stream.clientHeight;
    let removedTop = false;
    let removedBottom = false;
    while (overBudget()) {
      const y = readingY();
      const first = firstItem();
      const last = lastItem();
      if (!first || first === last) break;
      const above = y - first.getBoundingClientRect().bottom;
      const below = last.getBoundingClientRect().top - y;
      const candidates = [];
      if (above > keep && !holdsProtected(first)) candidates.push(["top", first, above]);
      if (below > keep && !holdsProtected(last)) candidates.push(["bottom", last, below]);
      if (!candidates.length) break;
      candidates.sort((a, b) => b[2] - a[2]);
      const [side, victim] = candidates[0];
      if (side === "top") {
        preserveAnchor(() => victim.remove());
        removedTop = true;
      } else {
        victim.remove();
        removedBottom = true;
      }
    }
    if (removedTop) st.hasEarlier = true;
    if (removedBottom) st.hasLater = true;
    renderEdges();
  }

  // ---------------------------------------------------------------- stream: reading position
  function blocksList() {
    return stream.querySelectorAll(BLOCKS);
  }

  /* The block crossing a screen y, by binary search over the mounted blocks. Between-turn
     rows are not blocks: a row crossing the line keeps the surrounding position. */
  function blockAt(y) {
    const blocks = blocksList();
    let lo = 0;
    let hi = blocks.length - 1;
    let found = -1;
    while (lo <= hi) {
      const mid = (lo + hi) >> 1;
      if (blocks[mid].getBoundingClientRect().top <= y) {
        found = mid;
        lo = mid + 1;
      } else {
        hi = mid - 1;
      }
    }
    if (found < 0) return null;
    const r = blocks[found].getBoundingClientRect();
    return r.bottom > y ? blocks[found] : null;
  }

  function posFor(node, attempt) {
    const item = ITEM.get(node);
    if (!item) return null;
    const base = { cursor: item.cursor, el: node, key: null, attempt: null };
    switch (item.type) {
      case "life_start":
        return { ...base, type: "life_start", life: item.life.identity };
      case "life_end":
        return { ...base, type: "life_end", life: item.life.identity };
      case "turn":
        return { ...base, type: "turn", life: item.life, key: item.key, attempt: attempt || null };
      case "row":
        return { ...base, type: "entry", life: item.life, key: item.key };
      case "unplaced_start":
        return { ...base, type: "unplaced", life: null };
      default:
        return null;
    }
  }

  function memoryOf(pos, offset) {
    return { type: pos.type, life: pos.life, key: pos.key, attempt: pos.attempt, cursor: pos.cursor, offset };
  }

  function setPosition(pos) {
    if (!pos) return;
    const previous = S.pos;
    S.pos = pos;
    if (pos.life) S.lifeMemory.set(pos.life, memoryOf(pos, 0));
    markSelection();
    updateHeader();
    markNav();
    if (!previous || previous.life !== pos.life) onReadingLifeChange(pos.life);
    followMarker(false);
  }

  function markSelection() {
    for (const node of stream.querySelectorAll(".between.selected, .attempt.selected")) {
      node.classList.remove("selected");
    }
    if (!S.explicit) return;
    const node = S.explicit.row || stream.querySelector(`.attempt[data-key="${esc(S.explicit.key)}"]`);
    if (node) node.classList.add("selected");
  }

  /* Scroll-driven selection: the element crossing the reading line becomes the
     position. An explicitly selected attempt or standalone entry stays the position
     until the line leaves its block or row. Gaps keep the previous position. */
  function spy() {
    if (!S.stream.mounted) return;
    const y = readingY();
    if (S.explicit) {
      const holder = S.explicit.el;
      const r = holder.isConnected ? holder.getBoundingClientRect() : null;
      if (r && r.top <= y && r.bottom > y) {
        rememberOffset(y);
        return;
      }
      S.explicit = null;
      markSelection();
      if (S.pos && S.pos.type === "turn" && S.pos.attempt) {
        S.pos = { ...S.pos, attempt: null };
        updateHeader();
        markNav();
        replaceUrl();
      }
    }
    const node = blockAt(y);
    if (!node) return;
    if (S.pos && node === S.pos.el && !(S.pos.type === "entry")) {
      rememberOffset(y);
      return;
    }
    const pos = posFor(node);
    if (!pos) return;
    setPosition(pos);
    rememberOffset(y);
    replaceUrl();
  }

  function rememberOffset(y) {
    const pos = S.pos;
    if (!pos || !pos.life || !pos.el || !pos.el.isConnected) return;
    const memory = S.lifeMemory.get(pos.life);
    if (memory) memory.offset = Math.max(0, y - pos.el.getBoundingClientRect().top);
  }

  let scrollFrame = 0;
  stream.addEventListener(
    "scroll",
    () => {
      if (scrollFrame) return;
      scrollFrame = requestAnimationFrame(() => {
        scrollFrame = 0;
        spy();
        checkEdges();
      });
    },
    { passive: true },
  );

  /* Bring an element to the reading line: its top sits just above the line, so the
     line crosses its header. */
  function place(node, offset) {
    const line = readingLine();
    const top = node.getBoundingClientRect().top - stream.getBoundingClientRect().top;
    const want = offset ? line - Math.min(offset, Math.max(node.offsetHeight - 4, 0)) : line - 16;
    stream.scrollTop += top - want;
  }

  function focusHeading(node) {
    const target = node.matches("button") ? node : node.querySelector("h3") || node;
    try {
      target.focus({ preventScroll: true });
    } catch (err) {
      target.focus();
    }
  }

  /* Explicit navigation to a mounted element: place it, make it the position, push or
     replace one history entry, resume following and focus its heading. */
  function bring(node, opts) {
    const options = opts || {};
    let holder = node;
    let attempt = options.attempt || null;
    if (node.classList.contains("attempt")) {
      holder = node.closest(".tb");
      attempt = node.dataset.key;
    }
    place(holder, options.offset);
    const pos = posFor(holder, attempt);
    S.explicit = null;
    if (attempt) S.explicit = { el: holder, key: attempt };
    else if (pos && pos.type === "entry") S.explicit = { el: holder, key: pos.key, row: holder };
    setPosition(pos);
    if (options.push === false) replaceUrl();
    else pushUrl();
    S.following = true;
    updateFollow();
    followMarker(true);
    if (options.focus !== false) focusHeading(holder);
    checkEdges();
  }

  function selectRow(row) {
    bring(row, {});
    pin(`${row.dataset.key}:details`, row, `${crumbText()} · Record details`);
  }

  function selectAttempt(line, key) {
    bring(line, { attempt: key });
    pin(`${key}:details`, line, `${crumbText()} · Record details`);
  }

  function findMounted(target) {
    if (target.entry) {
      const key = esc(target.entry);
      const node = stream.querySelector(`.tb[data-key="${key}"], .between[data-key="${key}"], .attempt[data-key="${key}"]`);
      return node || null;
    }
    if (target.life) {
      const cls = target.at === "end" ? ".boundary" : ".lifestart";
      return stream.querySelector(`${cls}[data-life="${esc(target.life)}"]`);
    }
    if (target.unplaced) return stream.querySelector(".unplaced");
    return null;
  }

  function targetParams(target) {
    if (target.entry) return { entry: target.entry };
    if (target.life) return { life: target.life, at: target.at || null };
    if (target.latest) return { latest: 1 };
    if (target.unplaced) return { unplaced: 1 };
    return { start: 1 };
  }

  function describeTarget(target) {
    if (target.entry) {
      const at = S.turnOf.get(target.entry);
      return at ? `Loading ${lifeName(at.ordinal)} · Turn ${at.turn}` : "Loading entry";
    }
    if (target.life) {
      const ordinal = ordinalOf(target.life);
      return `Loading ${lifeName(ordinal)}${target.at === "end" ? " · end" : ""}`;
    }
    if (target.latest) return "Loading the latest recorded entry";
    if (target.unplaced) return "Loading unplaced entries";
    return "Loading the earliest indexed life";
  }

  function setLoading(text) {
    const node = $("loadstate");
    node.textContent = text || "";
    node.hidden = !text;
  }

  let statusTimer = 0;
  function flash(text) {
    setLoading(text);
    clearTimeout(statusTimer);
    statusTimer = setTimeout(() => setLoading(null), 4000);
  }

  /* Explicit navigation to any target. A mounted target is brought at once; otherwise its
     neighbourhood is loaded while the prior stream stays, with a Loading state that never
     relabels old content as the new position. */
  async function goTo(target, opts) {
    const options = opts || {};
    const local = options.reload ? null : findMounted(target);
    if (local) {
      bring(local, { ...options, attempt: target.attemptKey || options.attempt });
      if (options.pinEntry) pinEntry(target.entry);
      return true;
    }
    const gen = S.gen;
    clearTimeout(statusTimer);
    setLoading(describeTarget(target));
    let page;
    try {
      page = await api(
        query("/api/stream", { host: S.host, rev: S.rev, ...targetParams(target), limit: STREAM_PAGE }),
        { channel: "target" },
      );
    } catch (err) {
      if (aborted(err) || gen !== S.gen) return false;
      setLoading(null);
      if (err.status === 409 && err.body && err.body.revision != null) {
        if (options.initial) {
          noticeRevisionReplaced(S.rev, err.body.revision);
          S.rev = err.body.revision;
          return goTo(target, options);
        }
        revisionGone(err.body.revision);
        return false;
      }
      if (err.status === 404 && err.body && err.body.error === "host_unavailable") {
        showHostUnavailable(S.host);
        return false;
      }
      if (options.initial || !S.stream.mounted) showStreamFailure(target);
      else flash("Couldn't load that part of the history · try again");
      return false;
    }
    if (gen !== S.gen) return false;
    setLoading(null);
    if (page.revision != null && S.rev == null) S.rev = page.revision;
    renderSnapshot();
    if (page.missing) {
      if (options.initial || !S.stream.mounted) showMissing(target);
      else flash(missingText(target));
      return false;
    }
    if (!page.items.length) {
      showEmptyHost();
      return false;
    }
    mountFresh(page);
    let node = page.target ? stream.querySelector(`[data-cursor="${esc(page.target)}"]`) : null;
    if (options.pick && target.life) {
      const turns = stream.querySelectorAll(`.tb[data-life="${esc(target.life)}"]`);
      if (turns.length) node = options.pick === "first" ? turns[0] : turns[turns.length - 1];
    }
    if (!node) node = stream.querySelector(BLOCKS);
    const attempt = page.target_attempt || null;
    bring(node, { ...options, attempt, offset: options.offset });
    if (options.pinEntry) pinEntry(target.entry);
    return true;
  }

  /* Activating an attempt or a between-turn row also pins its record in the inspector. */
  function pinEntry(key) {
    if (!key) return;
    const opener = stream.querySelector(
      `.attempt[data-key="${esc(key)}"], .between[data-key="${esc(key)}"]`,
    );
    if (opener) pin(`${key}:details`, opener, `${crumbText()} · Record details`);
  }

  function missingDetail(target) {
    if (target.entry) return "This entry is not in the indexed history";
    if (target.life) return "No life with that identity is in this revision";
    if (target.unplaced) return "There are no unplaced entries in this revision";
    return "This record is not in the indexed history";
  }

  function missingText(target) {
    return `Exact record unavailable: ${missingDetail(target).toLowerCase()}`;
  }

  function showPanel(title, lines, actions) {
    clearStream();
    const box = el("div", "empty");
    const h = el("h3", null, title);
    h.tabIndex = -1;
    box.append(h);
    for (const line of lines) box.append(el("p", null, line));
    if (actions && actions.length) {
      const row = el("div", "row2");
      for (const action of actions) row.append(action);
      box.append(row);
    }
    stream.append(box);
    S.pos = null;
    updateHeader();
    return box;
  }

  function otherHostButtons() {
    return S.hosts
      .filter((h) => h.n !== S.host)
      .map((h) => button("btn", `Open ${h.label}`, () => switchHost(h.n)));
  }

  function showEmptyHost() {
    const lines = [`Host ${S.host} has no indexed history yet.`];
    const row = hostRow(S.host);
    if (row && row.status === "no_token") lines.push(noTokenText(S.host));
    else if (row && row.status === "unreachable") lines.push(`Host ${S.host}'s console is unreachable.`);
    else if (row && row.indexing) lines.push("Indexing is in progress; Check for new records shows entries as they are indexed.");
    showPanel(`Host ${S.host}`, lines, [button("btn", "Check for new records", checkNew), ...otherHostButtons()]);
  }

  function showMissing(target) {
    showPanel("Exact record unavailable", [
      missingDetail(target) + (S.rev != null ? ` (revision ${S.rev}).` : "."),
      "No nearby record is substituted. Host and life navigation stay available.",
    ], [button("btn", "Open the earliest indexed life", () => goTo({ start: true }, { push: true }))]);
  }

  function showStreamFailure(target) {
    showPanel("Couldn't load the history", [`The reading stream for Host ${S.host} could not be read.`], [
      button("btn", "Retry", () => goTo(target, { initial: true, push: false })),
    ]);
  }

  function showHostUnavailable(n) {
    const known = S.hosts.map((h) => h.n);
    const lines = [`Host ${n} is unavailable.`];
    if (known.length) lines.push(`This page serves Host ${known[0]} to Host ${known[known.length - 1]}.`);
    showPanel(`Host ${n}`, lines, otherHostButtons());
    tree.replaceChildren();
  }

  // ---------------------------------------------------------------- header
  function crumbText() {
    const pos = S.pos;
    if (!pos) return `Host ${S.host}`;
    const item = ITEM.get(pos.el) || {};
    const life = lifeName(ordinalOf(pos.life));
    switch (pos.type) {
      case "life_start":
        return `${life} · start`;
      case "life_end":
        return `${life} · end`;
      case "turn": {
        const refused = pos.attempt ? (item.refused || []).find((r) => r.key === pos.attempt) : null;
        return `${life} · Turn ${item.turn}${refused ? ` · attempt ${refused.attempt}` : ""}`;
      }
      case "entry":
        return `${pos.life ? life : "Unplaced entries"} · ${rowTitle(item)} ${item.epoch == null ? "" : hm(item.epoch)}`.trim();
      case "unplaced":
        return "Unplaced entries";
      default:
        return life;
    }
  }

  function updateHeader() {
    renderCrumb();
    renderSteps();
    $("copylink").disabled = !S.pos;
  }

  function renderCrumb() {
    const crumb = $("crumb");
    crumb.replaceChildren();
    if (S.host == null) return;
    crumb.append(el("span", null, `Host ${S.host}`));
    const pos = S.pos;
    if (!pos) return;
    const item = ITEM.get(pos.el) || {};
    const life = lifeName(ordinalOf(pos.life));
    const arrow = () => crumb.append(el("span", "sep", "›"));
    const small = el("small", "num");
    arrow();
    switch (pos.type) {
      case "life_start": {
        crumb.append(el("span", null, `${life} · start`));
        const row = S.lives.get(pos.life);
        if (row) small.append(lifeFacts(row));
        break;
      }
      case "life_end": {
        crumb.append(el("span", null, `${life} · end`));
        const tomb = item.tombstone || {};
        small.append(`${ENDINGS[tomb.ending_kind] || "Ending unknown"} · ${stamp(tomb.epoch)}`);
        break;
      }
      case "turn": {
        crumb.append(el("span", null, life));
        arrow();
        crumb.append(el("span", null, `Turn ${item.turn}`));
        let attemptNo = item.attempt;
        let outcome = item.outcome;
        let epoch = item.epoch;
        if (pos.attempt) {
          const r = (item.refused || []).find((x) => x.key === pos.attempt);
          if (r) {
            attemptNo = r.attempt;
            outcome = r.outcome;
            epoch = r.epoch;
          }
        }
        if (item.attempt_count > 1) small.append(`attempt ${attemptNo} of ${item.attempt_count} · `);
        small.append(`${hms(epoch)}${epoch == null ? "" : " UTC"} · `);
        small.append(el("b", outcome === "Reply recorded" ? null : "fault", outcome));
        break;
      }
      case "entry": {
        crumb.append(el("span", null, pos.life ? life : "Unplaced entries"));
        arrow();
        crumb.append(el("span", null, `${rowTitle(item)}${item.epoch == null ? "" : " " + hm(item.epoch)}`));
        small.append(`${stamp(item.epoch)} · `);
        small.append(el("b", item.outcome === "Reply recorded" ? null : "fault", item.outcome));
        break;
      }
      case "unplaced":
        crumb.append(el("span", null, "Unplaced entries"));
        break;
      default:
        break;
    }
    if (small.childNodes.length) crumb.append(small);
  }

  function adjacentTurn(dir) {
    const pos = S.pos;
    if (!pos || !pos.el || !pos.el.isConnected) return null;
    const turns = stream.querySelectorAll(".tb");
    const ref = pos.el;
    if (dir > 0) {
      for (const t of turns) {
        if (t !== ref && ref.compareDocumentPosition(t) & Node.DOCUMENT_POSITION_FOLLOWING) return t;
      }
      return null;
    }
    for (let i = turns.length - 1; i >= 0; i -= 1) {
      const t = turns[i];
      if (t !== ref && ref.compareDocumentPosition(t) & Node.DOCUMENT_POSITION_PRECEDING) return t;
    }
    return null;
  }

  function lifeIx() {
    return S.pos ? cursorIx(S.pos.cursor) : null;
  }

  /* Whether the next (or previous) turn lies in another life: the button then names the
     crossing. */
  function crossesLife(dir) {
    const pos = S.pos;
    if (!pos) return false;
    const near = adjacentTurn(dir);
    if (near) return near.dataset.life !== pos.life;
    if (pos.type === "unplaced" || !pos.life) return dir < 0;
    const life = S.lives.get(pos.life);
    if (dir > 0) {
      if (pos.type === "life_end") return true;
      if (pos.type === "turn" && life) return ITEM.get(pos.el).turn >= life.turns;
      return !!(life && life.empty);
    }
    if (pos.type === "life_start") return true;
    if (pos.type === "turn") return ITEM.get(pos.el).turn === 1;
    return !!(life && life.empty);
  }

  function renderSteps() {
    const pos = S.pos;
    const prev = $("prev");
    const next = $("next");
    const prevLife = $("prevlife");
    const nextLife = $("nextlife");
    const st = S.stream;
    if (!pos) {
      for (const b of [prev, next, prevLife, nextLife]) b.disabled = true;
      $("pos").textContent = "";
      return;
    }
    const nextCross = crossesLife(1);
    const prevCross = crossesLife(-1);
    next.disabled = !adjacentTurn(1) && !st.hasLater;
    prev.disabled = !adjacentTurn(-1) && !st.hasEarlier;
    next.textContent = nextCross && !next.disabled ? "Next life · Turn 1" : "Next turn";
    prev.textContent = prevCross && !prev.disabled ? "Previous life · last turn" : "Previous turn";
    next.title = next.disabled ? "No later turn is indexed" : "";
    prev.title = prev.disabled ? "No earlier turn is indexed" : "";
    const ix = lifeIx();
    const total = S.totalLives;
    const inUnplaced = total != null && ix >= total;
    prevLife.disabled = ix == null || ix <= 0 || total == null;
    nextLife.disabled = ix == null || total == null || ix + 1 >= total || inUnplaced;
    prevLife.title = ix === 0 ? "This is the first indexed life" : "";
    nextLife.title = total != null && ix + 1 >= total ? "This is the last indexed life" : "";

    const parts = [];
    const life = S.lives.get(pos.life);
    if (pos.type === "turn") {
      const turn = ITEM.get(pos.el).turn;
      parts.push(life ? `Turn ${turn} of ${life.turns}` : `Turn ${turn}`);
    }
    if (pos.life && total != null && life) parts.push(`${lifeName(life.ordinal)} of ${total}`);
    if (!pos.life) parts.push("Unplaced entries");
    $("pos").textContent = parts.join(" · ");
  }

  async function stepTurn(dir) {
    if (!S.pos) return;
    let target = adjacentTurn(dir);
    const edge = dir > 0 ? "after" : "before";
    for (let i = 0; !target && i < 3; i += 1) {
      const can = dir > 0 ? S.stream.hasLater : S.stream.hasEarlier;
      if (!can || !(await loadEdge(edge))) break;
      target = adjacentTurn(dir);
    }
    if (target) {
      bring(target, {});
      return;
    }
    const can = dir > 0 ? S.stream.hasLater : S.stream.hasEarlier;
    if (!can) {
      flash(dir > 0 ? "No later turn is indexed" : "No earlier turn is indexed");
      return;
    }
    const life = await neighbourLifeWithTurns(dir);
    if (!life) {
      flash(dir > 0 ? "No later turn is indexed" : "No earlier turn is indexed");
      return;
    }
    await goTo({ life: life.identity, at: dir > 0 ? null : "end" }, { pick: dir > 0 ? "first" : "last", reload: true });
  }

  async function neighbourLifeWithTurns(dir) {
    let ix = lifeIx();
    if (ix == null) return null;
    for (let guard = 0; guard < 400; guard += 1) {
      ix += dir;
      if (ix < 0 || (S.totalLives != null && ix >= S.totalLives)) return null;
      let life = S.livesByIx.get(ix);
      if (!life) {
        const params = dir > 0 ? { after: ix - 1 } : { before: ix + 1 };
        try {
          const res = await api(query("/api/lives", { host: S.host, rev: S.rev, ...params, limit: LIFE_PAGE }));
          for (const row of res.lives) rememberLife(row);
        } catch (err) {
          return null;
        }
        life = S.livesByIx.get(ix);
        if (!life) return null;
      }
      if (life.turns > 0) return life;
    }
    return null;
  }

  async function lifeAt(ix) {
    if (S.livesByIx.has(ix)) return S.livesByIx.get(ix);
    const node = stream.querySelector(`.lifestart[data-ix="${ix}"]`);
    if (node) return ITEM.get(node).life;
    try {
      const res = await api(query("/api/lives", { host: S.host, rev: S.rev, after: ix - 1, limit: 1 }));
      for (const row of res.lives) rememberLife(row);
    } catch (err) {
      return null;
    }
    return S.livesByIx.get(ix) || null;
  }

  async function stepLife(dir) {
    const ix = lifeIx();
    if (ix == null || S.totalLives == null) return;
    const want = Math.min(ix, S.totalLives) + dir;
    if (want < 0 || want >= S.totalLives) {
      flash(dir > 0 ? "This is the last indexed life" : "This is the first indexed life");
      return;
    }
    const life = await lifeAt(want);
    if (life) goTo({ life: life.identity }, {});
  }

  async function copyLink() {
    if (!S.pos) return;
    const url = location.origin + pageUrl({ rev: false });
    const note = $("copied");
    try {
      await navigator.clipboard.writeText(url);
      note.textContent = "Link copied";
    } catch (err) {
      note.textContent = url;
    }
    clearTimeout(copyLink.timer);
    copyLink.timer = setTimeout(() => {
      note.textContent = "";
    }, 4000);
  }

  // ---------------------------------------------------------------- navigator
  function navTurns(identity) {
    let entry = S.nav.turns.get(identity);
    if (!entry) {
      entry = { rows: [], hasLater: false, loading: null, failed: false, loaded: false };
      S.nav.turns.set(identity, entry);
    }
    return entry;
  }

  /* The reader's own choice wins; otherwise only the reading life is expanded. */
  function isExpanded(life) {
    if (life.empty) return false;
    const choice = S.nav.expanded.get(life.identity);
    if (choice !== undefined) return choice;
    return !!(S.pos && S.pos.life === life.identity);
  }

  function treeBusy() {
    return tree.matches(":hover") || tree.contains(document.activeElement);
  }

  async function loadLives(params, how) {
    const gen = S.gen;
    const nav = S.nav;
    let res;
    try {
      res = await api(query("/api/lives", { host: S.host, rev: S.rev, ...params, limit: LIFE_PAGE }), { channel: `lives-${how}` });
    } catch (err) {
      if (aborted(err) || gen !== S.gen) return false;
      nav.failed = true;
      renderTree();
      return false;
    }
    if (gen !== S.gen) return false;
    nav.failed = false;
    if (S.rev == null && res.revision != null) S.rev = res.revision;
    S.totalLives = res.total;
    S.tombstones = res.tombstones;
    S.undatable = res.undatable_tombstones;
    S.unplaced = res.unplaced;
    for (const row of res.lives) rememberLife(row);
    if (how === "replace") {
      nav.rows = res.lives;
      nav.hasEarlier = res.has_earlier;
      nav.hasLater = res.has_later;
    } else if (how === "prepend") {
      nav.rows = res.lives.concat(nav.rows);
      nav.hasEarlier = res.has_earlier;
    } else {
      nav.rows = nav.rows.concat(res.lives);
      nav.hasLater = res.has_later;
    }
    nav.loaded = true;
    const before = tree.scrollHeight;
    renderTree();
    if (how === "prepend") {
      nav.progUntil = Date.now() + 400;
      tree.scrollTop += tree.scrollHeight - before;
    }
    if (S.pos && S.pos.life) ensureLifeOpen(S.pos.life);
    updateHeader();
    markNav();
    followMarker(false);
    return true;
  }

  async function loadTurns(identity, more) {
    const entry = navTurns(identity);
    if (entry.loading) return entry.loading;
    const gen = S.gen;
    const after = more && entry.rows.length ? entry.rows[entry.rows.length - 1].seq : null;
    entry.loading = (async () => {
      try {
        const res = await api(query("/api/turns", { host: S.host, rev: S.rev, life: identity, after, limit: TURN_ROWS }));
        if (gen !== S.gen) return false;
        entry.rows = more ? entry.rows.concat(res.rows) : res.rows;
        entry.hasLater = res.has_later;
        entry.failed = false;
        entry.loaded = true;
        return true;
      } catch (err) {
        if (gen !== S.gen) return false;
        entry.failed = true;
        return false;
      } finally {
        if (gen === S.gen) {
          entry.loading = null;
          refreshGroup(identity);
          followMarker(false);
        }
      }
    })();
    queueMicrotask(() => refreshGroup(identity));
    return entry.loading;
  }

  /* Redraw one expanded life's rows in place, keeping focus on the same row. */
  function refreshGroup(identity) {
    const item = tree.querySelector(`.lifeitem[data-life="${esc(identity)}"]`);
    const life = S.lives.get(identity);
    if (!item || !life || item.getAttribute("aria-expanded") !== "true") return;
    const group = item.querySelector(":scope > [role=group]");
    if (!group) return;
    const focused = group.contains(document.activeElement) ? document.activeElement.dataset.key : null;
    group.replaceChildren();
    fillTurnRows(group, life);
    if (focused) {
      const again = group.querySelector(`.tr[data-key="${esc(focused)}"]`);
      if (again) again.focus({ preventScroll: true });
    }
    markNav();
  }

  function lifeMeta(life) {
    const node = el("span", "lm num");
    if (life.empty) {
      node.append("No indexed entries");
    } else {
      node.append(plural(life.turns, "turn", "turns"));
      if (life.self_edits) node.append(` · ${plural(life.self_edits, "self-edit", "self-edits")}`);
      if (life.errors) {
        node.append(" · ");
        node.append(el("span", "fault", plural(life.errors, "error", "errors")));
      }
    }
    node.append(` · ${ending(life)}`);
    if (life.inexact) node.append(" · Boundaries inexact");
    return node;
  }

  let navIds = 0;

  function renderLifeItem(life) {
    const item = el("div", "lifeitem");
    item.setAttribute("role", "treeitem");
    item.setAttribute("aria-level", "1");
    item.dataset.life = life.identity;
    item.tabIndex = -1;
    const row = el("div", "life");
    const twisty = el("span", life.empty ? "tw none" : "tw");
    twisty.setAttribute("aria-hidden", "true");
    const name = el("b", null, lifeName(life.ordinal));
    navIds += 1;
    name.id = `nav-life-${navIds}`;
    item.setAttribute("aria-labelledby", name.id);
    const line = el("span", "ln");
    line.append(name);
    row.append(twisty, line, lifeMeta(life));
    item.append(row);
    if (!life.empty) {
      const open = isExpanded(life);
      item.setAttribute("aria-expanded", open ? "true" : "false");
      const group = el("div", "group");
      group.setAttribute("role", "group");
      group.hidden = !open;
      if (open) fillTurnRows(group, life);
      item.append(group);
    }
    return item;
  }

  function navRowItem(cls) {
    const row = el("div", `tr ${cls || ""}`.trim());
    row.setAttribute("role", "treeitem");
    row.setAttribute("aria-level", "2");
    row.tabIndex = -1;
    return row;
  }

  function fillTurnRows(group, life) {
    const entry = navTurns(life.identity);
    if (!entry.loaded && !entry.loading && !entry.failed) loadTurns(life.identity, false);
    for (const r of entry.rows) group.append(renderNavRow(r));
    if (entry.loading) {
      const note = navRowItem("note");
      note.textContent = "Loading turns";
      group.append(note);
    } else if (entry.failed) {
      const note = navRowItem("more err");
      note.textContent = "Couldn't load turns · Retry";
      note.dataset.action = "retry-turns";
      note.dataset.life = life.identity;
      group.append(note);
    } else if (entry.hasLater) {
      const more = navRowItem("more");
      more.textContent = "Later turns";
      more.dataset.action = "more-turns";
      more.dataset.life = life.identity;
      group.append(more);
    }
  }

  function renderNavRow(r) {
    const minor = r.kind === "subcall" || r.kind === "stream" || r.kind === "unreadable";
    const err = r.kind === "attempt" || r.kind === "unreadable" || (r.outcome && r.outcome !== "Reply recorded");
    const row = navRowItem(`${minor ? "minor" : ""} ${err ? "err" : ""}`);
    row.dataset.key = r.key;
    row.dataset.kind = r.kind;
    row.append(el("span", "n", r.turn == null || minor ? "" : r.turn));
    row.append(el("span", "t num", hm(r.epoch)));
    const x = el("span", "x");
    if (r.self_edit) {
      const mark = el("span", "ed", "✎");
      mark.setAttribute("aria-hidden", "true");
      x.append(mark, el("span", "sr", "Self-edit: "));
    }
    let label;
    if (r.kind === "attempt") label = `attempt ${r.attempt} · ${r.outcome}`;
    else if (r.kind === "subcall") label = `sub-call${r.label ? " · " + r.label : ""}`;
    else if (r.kind === "stream") label = `stream request${r.label ? " · " + r.label : ""}`;
    else if (r.kind === "unreadable") label = "Unreadable entry";
    else {
      label = r.label || (r.outcome === "Reply recorded" ? "no calls" : r.outcome);
      if (r.outcome && r.outcome !== "Reply recorded" && r.label) label = `${r.label} · ${r.outcome}`;
      if (r.attempt_count > 1) label += ` · attempt ${r.attempt}`;
    }
    x.append(label);
    row.append(x);
    return row;
  }

  /* Rebuild the tree from the loaded lives and turn rows, keeping the focused row. */
  function renderTree() {
    const nav = S.nav;
    const focused = tree.contains(document.activeElement) ? document.activeElement : null;
    const focusKey = focused ? focused.dataset.key || null : null;
    const focusLife = focused && !focusKey ? focused.dataset.life || null : null;
    nav.progUntil = Date.now() + 400;
    tree.replaceChildren();
    if (nav.failed && !nav.rows.length) {
      const note = el("div", "tr note err", "Couldn't load lives");
      tree.append(note);
    }
    for (const life of nav.rows) tree.append(renderLifeItem(life));
    if (!nav.hasLater && S.unplaced > 0) {
      const item = el("div", "lifeitem unplaceditem");
      item.setAttribute("role", "treeitem");
      item.setAttribute("aria-level", "1");
      item.dataset.unplaced = "1";
      item.tabIndex = -1;
      const row = el("div", "life");
      const twisty = el("span", "tw none");
      twisty.setAttribute("aria-hidden", "true");
      row.append(twisty, el("b", null, "Unplaced entries"), el("span", "lm num", plural(S.unplaced, "entry", "entries")));
      item.append(row);
      tree.append(item);
    }
    const nCount = $("nav-count");
    nCount.textContent = S.totalLives == null ? "" : plural(S.totalLives, "life", "lives");
    let bounds = S.totalLives == null ? "" : `Boundaries from ${plural(S.tombstones, "tombstone", "tombstones")}`;
    if (S.undatable) bounds += ` · ${count(S.undatable)} without a usable time`;
    $("nav-bounds").textContent = bounds;
    const range = $("nav-range");
    if (nav.rows.length && S.totalLives != null) {
      const a = nav.rows[0].ordinal;
      const b = nav.rows[nav.rows.length - 1].ordinal;
      range.textContent = `Lives ${a}–${b} of ${count(S.totalLives)}`;
    } else {
      range.textContent = nav.loaded ? "No lives indexed" : "";
    }
    $("earlier").disabled = !nav.hasEarlier;
    $("later").disabled = !nav.hasLater;
    let refocus = null;
    if (focusKey) refocus = tree.querySelector(`.tr[data-key="${esc(focusKey)}"]`);
    else if (focusLife) refocus = tree.querySelector(`.lifeitem[data-life="${esc(focusLife)}"]`);
    if (refocus) refocus.focus({ preventScroll: true });
    markNav();
  }

  /* Bring the tree's expansion in line with the reading life. While the pointer is over
     the tree or focus is inside it, the rebuild waits until they leave, so rows never
     move under the reader's hand. */
  function syncExpansion() {
    const stale = S.nav.rows.some((life) => {
      const item = tree.querySelector(`.lifeitem[data-life="${esc(life.identity)}"]`);
      const shown = item ? item.getAttribute("aria-expanded") === "true" : false;
      return !life.empty && shown !== isExpanded(life);
    });
    if (!stale) return;
    if (treeBusy()) {
      S.nav.pending = true;
      return;
    }
    S.nav.pending = false;
    renderTree();
    followMarker(false);
  }

  function ensureLifeOpen(identity) {
    const life = S.lives.get(identity);
    if (life && isExpanded(life)) {
      const entry = navTurns(identity);
      if (!entry.loaded && !entry.loading && !entry.failed) loadTurns(identity, false);
    }
    syncExpansion();
  }

  function onReadingLifeChange(identity) {
    if (!S.nav.loaded || S.host == null) return;
    if (identity == null) {
      markNav();
      return;
    }
    const inWindow = S.nav.rows.some((life) => life.identity === identity);
    if (!inWindow) {
      if (S.following) loadLives({ around: identity }, "replace");
      return;
    }
    ensureLifeOpen(identity);
  }

  function markerRow() {
    const pos = S.pos;
    if (!pos) return null;
    if (pos.type === "unplaced" || (!pos.life && pos.type === "entry")) {
      return tree.querySelector(".unplaceditem");
    }
    const item = tree.querySelector(`.lifeitem[data-life="${esc(pos.life)}"]`);
    if (!item) return null;
    if (pos.type === "turn" || pos.type === "entry") {
      const key = pos.attempt || pos.key;
      const group = item.querySelector(":scope > [role=group]");
      const row = group && !group.hidden ? group.querySelector(`.tr[data-key="${esc(key)}"]`) : null;
      if (row) return row;
    }
    return item;
  }

  /* The reading marker: the selected style, a left bar, aria-current and the visible
     text Reading. */
  function markNav() {
    for (const node of tree.querySelectorAll('[aria-current="location"]')) node.removeAttribute("aria-current");
    for (const node of tree.querySelectorAll(".cur")) node.classList.remove("cur");
    for (const node of tree.querySelectorAll(".rd")) node.remove();
    for (const node of tree.querySelectorAll(".life.reading")) node.classList.remove("reading");
    const marker = markerRow();
    if (S.pos && S.pos.life) {
      const lifeItem = tree.querySelector(`.lifeitem[data-life="${esc(S.pos.life)}"]`);
      if (lifeItem) lifeItem.firstElementChild.classList.add("reading");
    }
    if (!marker) return;
    marker.setAttribute("aria-current", "location");
    const visual = marker.classList.contains("lifeitem") ? marker.firstElementChild : marker;
    visual.classList.add("cur");
    const tag = el("span", "rd", "Reading");
    if (visual.classList.contains("life")) visual.querySelector(".ln").append(tag);
    else visual.append(tag);
    if (!tree.contains(document.activeElement)) {
      for (const node of tree.querySelectorAll('[tabindex="0"]')) node.tabIndex = -1;
      marker.tabIndex = 0;
    }
  }

  function ensureTabStop() {
    if (tree.querySelector('[tabindex="0"]')) return;
    const first = tree.querySelector("[role=treeitem]");
    if (first) first.tabIndex = 0;
  }

  /* Following keeps the reading marker in view, but never moves the tree while the
     pointer is over it or focus is inside it. */
  function followMarker(force) {
    if (!S.following) return;
    if (tree.matches(":hover") || tree.contains(document.activeElement)) return;
    let marker = markerRow();
    if (!marker) return;
    if (marker.classList.contains("lifeitem")) marker = marker.firstElementChild;
    const box = tree.getBoundingClientRect();
    const r = marker.getBoundingClientRect();
    const sticky = 44;
    if (force || r.top < box.top + sticky || r.bottom > box.bottom - 8) {
      if (r.top < box.top + sticky || r.bottom > box.bottom - 8) {
        S.nav.progUntil = Date.now() + 400;
        tree.scrollTop += r.top - box.top - box.height / 3;
      }
    }
  }

  function updateFollow() {
    $("backto").hidden = S.following;
    $("follow-state").textContent = S.following ? "Following reading position" : "Following paused";
  }

  function pauseFollowing() {
    if (!S.following) return;
    S.following = false;
    updateFollow();
  }

  function visibleItems() {
    return [...tree.querySelectorAll("[role=treeitem]")].filter((node) => !node.closest("[role=group][hidden]"));
  }

  function focusItem(node) {
    if (!node) return;
    for (const other of tree.querySelectorAll('[tabindex="0"]')) other.tabIndex = -1;
    node.tabIndex = 0;
    node.focus();
  }

  function setExpanded(item, open) {
    const identity = item.dataset.life;
    if (!identity || item.getAttribute("aria-expanded") === null) return;
    S.nav.expanded.set(identity, open);
    renderTree();
    const again = tree.querySelector(`.lifeitem[data-life="${esc(identity)}"]`);
    if (again && tree.contains(document.activeElement)) focusItem(again);
  }

  function activateNavItem(item) {
    if (item.dataset.action === "more-turns") {
      loadTurns(item.dataset.life, true);
      return;
    }
    if (item.dataset.action === "retry-turns") {
      navTurns(item.dataset.life).failed = false;
      loadTurns(item.dataset.life, false);
      return;
    }
    if (item.dataset.unplaced) {
      goTo({ unplaced: true }, {});
      return;
    }
    if (item.classList.contains("lifeitem")) {
      resumeLife(item.dataset.life);
      return;
    }
    const key = item.dataset.key;
    if (!key) return;
    const kind = item.dataset.kind;
    const pinned = kind !== "turn";
    if (kind === "attempt") goTo({ entry: key, attemptKey: key }, { pinEntry: true });
    else goTo({ entry: key }, { pinEntry: pinned });
  }

  function resumeLife(identity) {
    const memory = S.lifeMemory.get(identity);
    if (!memory) {
      goTo({ life: identity }, {});
      return;
    }
    const offset = memory.offset;
    switch (memory.type) {
      case "life_end":
        goTo({ life: identity, at: "end" }, { offset });
        break;
      case "turn":
        goTo({ entry: memory.attempt || memory.key, attemptKey: memory.attempt || null }, { offset });
        break;
      case "entry":
        goTo({ entry: memory.key }, { offset });
        break;
      default:
        goTo({ life: identity }, { offset });
    }
  }

  tree.addEventListener("click", (event) => {
    const item = event.target.closest("[role=treeitem]");
    if (!item) return;
    if (item.classList.contains("lifeitem") && event.target.closest(".tw")) {
      setExpanded(item, item.getAttribute("aria-expanded") !== "true");
      return;
    }
    activateNavItem(item);
  });

  tree.addEventListener("keydown", (event) => {
    if (event.altKey || event.ctrlKey || event.metaKey) return;
    const item = event.target.closest("[role=treeitem]");
    if (!item) return;
    const items = visibleItems();
    const i = items.indexOf(item);
    const isLife = item.classList.contains("lifeitem");
    const expanded = item.getAttribute("aria-expanded");
    switch (event.key) {
      case "ArrowDown":
        focusItem(items[i + 1]);
        break;
      case "ArrowUp":
        focusItem(items[i - 1]);
        break;
      case "Home":
        focusItem(items[0]);
        break;
      case "End":
        focusItem(items[items.length - 1]);
        break;
      case "ArrowRight":
        if (isLife && expanded === "false") setExpanded(item, true);
        else if (isLife && expanded === "true") focusItem(item.querySelector("[role=group] [role=treeitem]"));
        break;
      case "ArrowLeft":
        if (isLife && expanded === "true") setExpanded(item, false);
        else if (!isLife) focusItem(item.closest(".lifeitem"));
        break;
      case "Enter":
        activateNavItem(item);
        break;
      default:
        return;
    }
    event.preventDefault();
  });

  tree.addEventListener("focusin", ensureTabStop);
  const settleTree = () =>
    setTimeout(() => {
      if (treeBusy()) return;
      if (S.nav.pending) syncExpansion();
      followMarker(false);
    }, 0);
  tree.addEventListener("mouseleave", settleTree);
  tree.addEventListener("focusout", settleTree);
  tree.addEventListener(
    "scroll",
    () => {
      if (Date.now() < S.nav.progUntil) return;
      pauseFollowing();
    },
    { passive: true },
  );

  // ---------------------------------------------------------------- hosts and snapshot
  function hostRow(n) {
    return S.hosts.find((h) => h.n === n) || null;
  }

  function noTokenText(n) {
    return `HOST${n}_STAGE_CONSOLE_TOKEN or STAGE_CONSOLE_TOKEN is not set`;
  }

  async function loadHosts() {
    const res = await api("/api/hosts", { channel: "hosts" });
    S.hosts = res.hosts || [];
    S.worker = res.worker;
    renderHostSelect();
    renderSnapshot();
    renderHostNotices();
    return res;
  }

  function renderHostSelect() {
    const select = $("host");
    select.replaceChildren();
    for (const h of S.hosts) {
      const option = el("option", null, h.label);
      option.value = String(h.n);
      select.append(option);
    }
    if (S.host != null && !hostRow(S.host)) {
      const option = el("option", null, `Host ${S.host} (unavailable)`);
      option.value = String(S.host);
      option.disabled = true;
      select.append(option);
    }
    if (S.host != null) select.value = String(S.host);
  }

  function renderSnapshot() {
    const box = $("snap");
    const text = $("snap-text");
    const row = hostRow(S.host);
    box.classList.remove("demo", "indexing", "fault");
    const parts = [];
    if (row && row.status === "demo") {
      box.classList.add("demo");
      parts.push("Demo data");
    } else {
      parts.push("Snapshot");
    }
    if (S.rev != null) parts.push(`revision ${S.rev}`);
    if (row) {
      if (row.indexing) {
        box.classList.add("indexing");
        parts.push(row.entries ? `Indexing · entries 1–${count(row.entries)}` : "Indexing");
      } else if (row.waiting_for_archive) {
        box.classList.add("indexing");
        parts.push("waiting for an archive");
      } else if (row.revision != null) {
        parts.push(plural(row.entries, "entry", "entries"));
      }
      if (row.status === "unreachable" || row.status === "no_token") box.classList.add("fault");
    }
    text.textContent = parts.join(" · ");
  }

  function setNotice(key, build) {
    if (build) S.notices.set(key, build);
    else S.notices.delete(key);
    const box = $("notice");
    box.replaceChildren();
    for (const make of S.notices.values()) box.append(make());
    box.hidden = !S.notices.size;
  }

  function noticeLine(parts) {
    const line = el("div", "nline");
    for (const part of parts) line.append(part);
    return line;
  }

  function renderHostNotices() {
    const row = hostRow(S.host);
    if (row && row.status === "no_token") {
      setNotice("host", () => noticeLine([
        el("span", "fault", `Host ${S.host}: ${noTokenText(S.host)}.`),
        " The indexed history stays readable. ",
        button("linkish", "Retry", retryHosts),
      ]));
    } else if (row && row.status === "unreachable") {
      setNotice("host", () => noticeLine([
        el("span", "fault", `Host ${S.host}'s console is unreachable.`),
        " ",
        el("span", "detail", row.detail || ""),
        " The indexed history stays readable. ",
        button("linkish", "Retry", retryHosts),
      ]));
    } else {
      setNotice("host", null);
    }
    if (S.worker === "off") checkSummariesOff();
    else setNotice("summaries", null);
  }

  async function checkSummariesOff() {
    if (S.host == null || !hostRow(S.host)) return;
    const gen = S.gen;
    try {
      const res = await api(query("/api/coverage", { host: S.host, rev: S.rev }), { channel: "coverage" });
      if (gen !== S.gen) return;
      if (!res.with_summary) {
        setNotice("summaries", () => noticeLine([
          "Summaries are off; recorded turns are available. The summary worker is enabled by the operator.",
        ]));
      } else {
        setNotice("summaries", null);
      }
    } catch (err) {
      /* coverage is a courtesy here; the stream reports its own failures */
    }
  }

  async function retryHosts() {
    try {
      await loadHosts();
      flash("Host status read again");
    } catch (err) {
      if (!aborted(err)) flash("Couldn't read the host list");
    }
  }

  /* Ask whether the index has a newer revision. It never moves the position: a newer
     revision is offered, and opening it is the reader's choice. */
  async function checkNew() {
    if (S.host == null) return;
    const gen = S.gen;
    let res;
    try {
      res = await api(query("/api/revision", { host: S.host, since: S.rev }), { channel: "revision" });
    } catch (err) {
      if (aborted(err) || gen !== S.gen) return;
      if (err.status === 409 && err.body && err.body.revision != null) {
        revisionGone(err.body.revision);
        return;
      }
      flash("Couldn't check for new records");
      return;
    }
    if (gen !== S.gen) return;
    loadHosts().catch(() => {});
    const changed = S.rev == null ? res.revision != null : res.changed;
    if (!changed) {
      setNotice("revision", null);
      flash(S.rev == null ? "No records are indexed yet" : `No new records since revision ${S.rev}`);
      return;
    }
    setNotice("revision", () => {
      const parts = [`Revision ${res.revision} is available`];
      if (res.new_entries) parts.push(plural(res.new_entries, "new entry", "new entries"));
      if (res.boundaries_changed) parts.push("Life boundaries changed");
      return noticeLine([
        parts.join(" · ") + " ",
        button("btn small", `Open revision ${res.revision}`, () => openRevision(res.revision)),
        " ",
        button("linkish", "Dismiss", () => setNotice("revision", null)),
      ]);
    });
  }

  function revisionGone(newest) {
    setNotice("revision", () => noticeLine([
      el("span", "fault", `Revision ${S.rev} is no longer stored.`),
      " ",
      button("btn small", `Open revision ${newest}`, () => openRevision(newest)),
    ]));
  }

  function noticeRevisionReplaced(old, newest) {
    setNotice("revision", () => noticeLine([`Revision ${old} is no longer stored; showing revision ${newest}.`]));
  }

  async function openRevision(rev) {
    setNotice("revision", null);
    const target = targetFromPos();
    const memory = S.lifeMemory;
    await openWorkspace(S.host, { ...target, rev }, { push: true, focus: true, lifeMemory: memory });
  }

  function targetFromPos() {
    const params = posParams(S.pos);
    const target = {};
    if (params.entry) target.entry = params.entry;
    if (params.life) target.life = params.life;
    if (params.at) target.at = params.at;
    if (params.unplaced) target.unplaced = true;
    if (S.pos && S.pos.attempt) target.attemptKey = S.pos.attempt;
    return target;
  }

  // ---------------------------------------------------------------- inspector
  function currentPin() {
    return S.pins.length ? S.pins[S.pins.length - 1] : null;
  }

  function pinOpener() {
    const pin = currentPin();
    return pin && pin.opener && pin.opener.isConnected ? pin.opener : null;
  }

  function pinKey(id) {
    return String(id).split(":")[0];
  }

  /* Pin one item in the inspector. The pin keeps its own identity, independent of the
     reading position, and appears in Copy link while the inspector is open. */
  function pin(id, opener, origin) {
    const top = currentPin();
    if (!top || top.id !== id) S.pins.push({ id, opener, origin });
    else top.opener = opener;
    for (const node of stream.querySelectorAll(".arow.pinned")) node.classList.remove("pinned");
    if (opener && opener.classList.contains("arow")) opener.classList.add("pinned");
    renderInspector();
    $("insp").hidden = false;
    fitLayout();
    replaceUrl();
    $("insp-title").focus({ preventScroll: true });
  }

  function renderInspector() {
    const pin = currentPin();
    const body = $("insp-body");
    body.replaceChildren();
    if (!pin) return;
    $("insp-title").textContent = pin.origin || "Pinned record";
    const bringBack = button("btn", "Bring to reading line", () => {
      goTo({ entry: pinKey(pin.id) }, {});
    });
    const row = el("div", "row2");
    row.append(bringBack);
    body.append(row);
  }

  function closeInspector(opts) {
    if ($("insp").hidden) return;
    const opener = pinOpener();
    S.pins = [];
    for (const node of stream.querySelectorAll(".arow.pinned")) node.classList.remove("pinned");
    $("insp").hidden = true;
    $("insp-body").replaceChildren();
    fitLayout();
    if (opts && opts.silent) return;
    replaceUrl();
    if (opener) opener.focus({ preventScroll: true });
  }

  function restorePin(id) {
    if (!id) return;
    const node = stream.querySelector(`[data-call="${esc(id)}"], [data-pin="${esc(id)}"]`);
    if (node) {
      const block = node.closest(".tb");
      const item = block ? ITEM.get(block) : null;
      let origin = "Pinned record";
      if (item && node.dataset.call) {
        const action = item.actions.find((a) => a.id === id);
        if (action) {
          origin = `${lifeName(item.life_ordinal)} · Turn ${item.turn} · ${action.name} · call ${action.pos} of ${item.actions.length}`;
        }
      } else if (item) {
        origin = `${lifeName(item.life_ordinal)} · Turn ${item.turn} · ${node.textContent}`;
      }
      pin(id, node, origin);
    } else {
      pin(id, null, "Pinned record");
    }
  }

  // ---------------------------------------------------------------- workspaces
  function saveWorkspace() {
    if (S.host == null) return;
    S.workspaces.set(S.host, { target: targetFromPos(), rev: S.rev, lifeMemory: S.lifeMemory });
  }

  function resetWorkspace() {
    S.gen += 1;
    abortChannels();
    S.pos = null;
    S.explicit = null;
    S.lives = new Map();
    S.livesByIx = new Map();
    S.ordinals = new Map();
    S.turnOf = new Map();
    S.totalLives = null;
    S.tombstones = 0;
    S.undatable = 0;
    S.unplaced = 0;
    S.following = true;
    S.nav = {
      rows: [],
      hasEarlier: false,
      hasLater: false,
      loaded: false,
      failed: false,
      expanded: new Map(),
      turns: new Map(),
      progUntil: 0,
      pending: false, // an expansion change waits for the pointer or focus to leave
    };
    closeInspector({ silent: true });
    clearStream();
    tree.replaceChildren();
    $("nav-count").textContent = "";
    $("nav-bounds").textContent = "";
    $("nav-range").textContent = "";
    $("findout").hidden = true;
    setLoading(null);
    S.notices.clear();
    setNotice("none", null);
    updateFollow();
    updateHeader();
  }

  /* Open a host's workspace at a target. Old-host content is cleared before the new
     workspace is labelled. */
  async function openWorkspace(host, target, opts) {
    const options = opts || {};
    resetWorkspace();
    S.host = host;
    S.rev = target.rev || null;
    S.lifeMemory = options.lifeMemory || new Map();
    renderHostSelect();
    renderSnapshot();
    renderHostNotices();
    const keepAddress = () => (options.push ? pushUrl : replaceUrl)(targetUrl(target));
    if (S.hosts.length && !hostRow(host)) {
      showHostUnavailable(host);
      keepAddress();
      return;
    }
    const gen = S.gen;
    const opened = await goTo(target, {
      push: options.push,
      focus: options.focus,
      initial: true,
      reload: true,
      attempt: target.attemptKey,
      offset: target.offset,
    });
    if (gen !== S.gen) return;
    if (!opened) keepAddress();
    renderSnapshot();
    renderHostNotices();
    const life = S.pos && S.pos.life;
    await loadLives(life ? { around: life } : { start: 1 }, "replace");
    if (gen !== S.gen) return;
    if (target.pin) restorePin(target.pin);
    checkEdges();
  }

  function switchHost(n) {
    if (n === S.host) return;
    saveWorkspace();
    const saved = S.workspaces.get(n);
    const target = saved ? { ...saved.target, rev: saved.rev } : {};
    openWorkspace(n, target, { push: true, focus: false, lifeMemory: saved ? saved.lifeMemory : null });
  }

  // ---------------------------------------------------------------- find life, go to turn
  function showFindOut(parts) {
    const box = $("findout");
    box.replaceChildren();
    for (const part of parts) box.append(part);
    box.hidden = !parts.length;
  }

  async function findLife(text) {
    const value = text.trim();
    if (!value || S.host == null) return;
    const gen = S.gen;
    try {
      const res = await api(query("/api/find", { host: S.host, rev: S.rev, life: value }), { channel: "find" });
      if (gen !== S.gen) return;
      const found = res.candidates || [];
      for (const life of found) rememberLife(life);
      if (!found.length) {
        showFindOut([el("span", null, `No life matches "${clip(value, 40)}"`)]);
        return;
      }
      if (found.length === 1) {
        showFindOut([]);
        resumeLife(found[0].identity);
        return;
      }
      const parts = [el("span", null, `${found.length} lives match:`)];
      for (const life of found) {
        const b = button("cand", lifeName(life.ordinal), () => {
          showFindOut([]);
          resumeLife(life.identity);
        });
        const facts = [life.ending_label || "No tombstone yet"];
        if (life.first_epoch != null) facts.push(span(life.first_epoch, life.last_epoch));
        else if (life.began_epoch != null) facts.push(span(life.began_epoch, life.ended_epoch));
        b.append(el("span", null, facts.join(" · ")));
        parts.push(b);
      }
      showFindOut(parts);
    } catch (err) {
      if (!aborted(err) && gen === S.gen) showFindOut([el("span", null, "Couldn't search the lives")]);
    }
  }

  async function goToTurn(text) {
    const value = text.trim().replace(/^turn\s*/i, "");
    if (!value || !S.pos) return;
    if (!/^\d+$/.test(value)) {
      showFindOut([el("span", null, "Go to turn takes a turn number")]);
      return;
    }
    const identity = S.pos.life;
    if (!identity) {
      showFindOut([el("span", null, "Unplaced entries have no turns")]);
      return;
    }
    const life = S.lives.get(identity);
    if (life && life.empty) {
      showFindOut([el("span", null, `${lifeName(life.ordinal)} has no indexed entries`)]);
      return;
    }
    const gen = S.gen;
    try {
      const res = await api(query("/api/find", { host: S.host, rev: S.rev, in: identity, turn: value }), { channel: "find" });
      if (gen !== S.gen) return;
      if (!res.key) {
        showFindOut([el("span", null, `${lifeName(ordinalOf(identity))} has no Turn ${value}`)]);
        return;
      }
      showFindOut([]);
      goTo({ entry: res.key }, {});
    } catch (err) {
      if (!aborted(err) && gen === S.gen) showFindOut([el("span", null, "Couldn't look up that turn")]);
    }
  }

  // ---------------------------------------------------------------- stream clicks
  stream.addEventListener("click", async (event) => {
    const link = event.target.closest("[data-go]");
    if (!link || !stream.contains(link)) return;
    if (event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey) return;
    event.preventDefault();
    const kind = link.dataset.go;
    if (kind === "entry") {
      goTo({ entry: link.dataset.key }, {});
    } else if (kind === "tombstone") {
      let identity = link.dataset.life || null;
      if (!identity) {
        for (const life of S.lives.values()) if (life.ending_label === link.dataset.label) identity = life.identity;
      }
      if (!identity) {
        try {
          const res = await api(query("/api/find", { host: S.host, rev: S.rev, life: link.dataset.label }));
          const match = (res.candidates || []).find((life) => life.ending_label === link.dataset.label);
          if (match) identity = match.identity;
        } catch (err) {
          identity = null;
        }
      }
      if (identity) goTo({ life: identity, at: "end" }, {});
      else flash("That tombstone is not in this revision");
    } else if (kind === "ledger") {
      const details = link.closest(".ai") && link.closest(".ai").querySelector("details.ledger");
      if (details) {
        details.open = true;
        details.querySelector("summary").focus();
      }
    }
  });

  // ---------------------------------------------------------------- keyboard and controls
  function toggleHelp(open) {
    const help = $("help");
    const show = open === undefined ? help.hidden : open;
    help.hidden = !show;
    $("keyhelp").setAttribute("aria-expanded", show ? "true" : "false");
    if (show) $("help-title").focus();
    else $("keyhelp").focus();
  }

  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape") {
      if (!$("help").hidden) {
        toggleHelp(false);
        event.preventDefault();
      } else if (main.classList.contains("navshown")) {
        main.classList.remove("navshown");
        fitLayout();
        $("navstrip").focus();
      } else if (!$("insp").hidden && $("insp").contains(document.activeElement)) {
        closeInspector();
      }
      return;
    }
    if (!event.altKey || event.ctrlKey || event.metaKey) return;
    if (event.key !== "ArrowDown" && event.key !== "ArrowUp") return;
    const target = event.target;
    if (target && target.closest && target.closest("input, textarea, select, [contenteditable]")) return;
    event.preventDefault();
    const dir = event.key === "ArrowDown" ? 1 : -1;
    if (event.shiftKey) stepLife(dir);
    else stepTurn(dir);
  });

  function wire() {
    $("prev").addEventListener("click", () => stepTurn(-1));
    $("next").addEventListener("click", () => stepTurn(1));
    $("prevlife").addEventListener("click", () => stepLife(-1));
    $("nextlife").addEventListener("click", () => stepLife(1));
    $("copylink").addEventListener("click", copyLink);
    $("check").addEventListener("click", checkNew);
    $("keyhelp").addEventListener("click", () => toggleHelp());
    $("help-close").addEventListener("click", () => toggleHelp(false));
    $("insp-close").addEventListener("click", () => closeInspector());
    $("latest").addEventListener("click", () => goTo({ latest: true }, { reload: true }));
    $("host").addEventListener("change", (event) => switchHost(Number(event.target.value)));
    $("earlier").addEventListener("click", () => {
      pauseFollowing();
      if (S.nav.rows.length) loadLives({ before: S.nav.rows[0].ix }, "prepend");
    });
    $("later").addEventListener("click", () => {
      pauseFollowing();
      if (S.nav.rows.length) loadLives({ after: S.nav.rows[S.nav.rows.length - 1].ix }, "append");
    });
    $("backto").addEventListener("click", () => {
      S.following = true;
      updateFollow();
      const life = S.pos && S.pos.life;
      if (life && !S.nav.rows.some((row) => row.identity === life)) loadLives({ around: life }, "replace");
      else followMarker(true);
    });
    $("findlife").addEventListener("submit", (event) => {
      event.preventDefault();
      findLife($("findlife-q").value);
    });
    $("goturn").addEventListener("submit", (event) => {
      event.preventDefault();
      goToTurn($("goturn-q").value);
    });
    $("navstrip").addEventListener("click", () => {
      main.classList.add("navshown");
      fitLayout();
      tree.focus();
      ensureTabStop();
      const stop = tree.querySelector('[tabindex="0"]');
      if (stop) stop.focus();
    });
    $("hidenav").addEventListener("click", () => {
      main.classList.remove("navshown");
      fitLayout();
      $("navstrip").focus();
    });
    $("skip").addEventListener("click", (event) => {
      event.preventDefault();
      const node = S.pos && S.pos.el && S.pos.el.isConnected ? S.pos.el : stream.querySelector(BLOCKS);
      if (node) focusHeading(node);
      else stream.focus();
    });
    let resizeFrame = 0;
    window.addEventListener("resize", () => {
      if (resizeFrame) return;
      resizeFrame = requestAnimationFrame(() => {
        resizeFrame = 0;
        fitLayout();
        checkEdges();
      });
    });
    window.addEventListener("popstate", onPopState);
  }

  function onPopState() {
    const url = readUrl();
    const host = url.host || (S.hosts[0] && S.hosts[0].n) || 1;
    const pinId = url.pin;
    if (host !== S.host || (url.rev != null && url.rev !== S.rev)) {
      if (host !== S.host) saveWorkspace();
      const saved = host !== S.host ? S.workspaces.get(host) : null;
      openWorkspace(host, url, { push: false, focus: true, lifeMemory: saved ? saved.lifeMemory : S.lifeMemory });
      return;
    }
    goTo(url, { push: false, focus: true, attempt: null }).then(() => {
      const open = currentPin();
      if (pinId && (!open || open.id !== pinId)) restorePin(pinId);
      else if (!pinId && open) closeInspector({ silent: true });
    });
  }

  // ---------------------------------------------------------------- boot
  async function boot() {
    wire();
    fitLayout();
    updateFollow();
    const url = readUrl();
    try {
      await loadHosts();
    } catch (err) {
      setNotice("hosts", () => noticeLine([
        el("span", "fault", "Couldn't read the host list."),
        " ",
        button("linkish", "Retry", () => location.reload()),
      ]));
    }
    const host = url.host || (S.hosts[0] && S.hosts[0].n) || 1;
    await openWorkspace(host, url, { push: false, focus: false });
    fitLayout();
  }

  boot();
})();
