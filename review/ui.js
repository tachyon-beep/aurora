"use strict";
const el = (id) => document.getElementById(id);
const sectionLabels = {
  overview: "Overview",
  activity: "Transcript",
  history: "Lives",
  files: "Files",
  media: "Infrastructure activity",
  telemetry: "Telemetry",
};
const fmt = new Intl.NumberFormat();
const number = (n) => (typeof n === "number" ? fmt.format(n) : "—");
const stamp = (n) => {
  if (n == null) return "—";
  const d = new Date(typeof n === "number" ? n * 1000 : n);
  return Number.isNaN(d.getTime())
    ? "—"
    : d.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "medium" });
};
const bytes = (n) =>
  n == null
    ? "—"
    : n >= 1048576
      ? (n / 1048576).toFixed(1) + " MiB"
      : n >= 1024
        ? (n / 1024).toFixed(1) + " KiB"
        : n + " B";
function add(parent, tag, value = "", cls = "") {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  node.textContent = value;
  parent.append(node);
  return node;
}
function link(parent, name, href, cls = "") {
  const node = add(parent, "a", name, cls);
  node.href = href;
  return node;
}
function panel(parent, name) {
  const box = add(parent, "section", "", "panel");
  add(box, "h2", name);
  return box;
}
function empty(parent, text = "No records in this view.") {
  return add(parent, "p", text, "empty");
}
function meta(parent, text) {
  return add(parent, "p", text, "meta");
}
function note(parent, name, value) {
  if (!value) return;
  const d = add(parent, "details");
  add(d, "summary", name);
  add(d, "pre", typeof value === "string" ? value : JSON.stringify(value, null, 2));
  return d;
}
function reasoningSummary(parent, value) {
  if (!value) return;
  const d = add(parent, "section", "", "reasoning-summary");
  add(d, "h3", "Provider reasoning summary");
  for (const paragraph of value.split(/\n\s*\n/)) {
    const heading = /^\*\*([^\n]+)\*\*$/.exec(paragraph.trim());
    if (heading) add(d, "strong", heading[1]);
    else if (paragraph.trim()) add(d, "p", paragraph.trim());
  }
}
function summary(parent, name, value) {
  if (value) {
    add(parent, "h3", name);
    add(parent, "p", value, "summary");
  }
}
function metrics(parent, items) {
  const grid = add(parent, "div", "", "metrics");
  for (const [k, v, detail] of items) {
    const m = add(grid, "div", "", "metric");
    add(m, "span", k);
    add(m, "strong", v);
    if (detail) add(m, "small", detail);
  }
}
function table(parent, labels) {
  const t = add(add(parent, "div", "", "table-wrap"), "table");
  const tr = add(add(t, "thead"), "tr");
  for (const l of labels) {
    const h = add(tr, "th", l);
    h.scope = "col";
  }
  return add(t, "tbody");
}
function cells(body, values) {
  const row = add(body, "tr");
  return values.map((value) => add(row, "td", value ?? "—"));
}
function spark(parent, ns) {
  if (!ns?.length) return;
  const s = add(parent, "span", "", "spark");
  s.setAttribute("aria-label", "Request counts by 30-second interval: " + ns.join(", "));
  s.title = s.getAttribute("aria-label");
  const max = Math.max(...ns, 1);
  ns.forEach((n) => {
    const i = add(s, "i");
    i.style.height = (n ? Math.max(3, (22 * n) / max) : 1) + "px";
  });
}
function params(obj) {
  const p = new URLSearchParams();
  for (const [k, v] of Object.entries(obj || {}))
    if (v !== null && v !== undefined && v !== "") p.set(k, String(v));
  return p.size ? "?" + p : "";
}
function href(agent, section = "overview", q = {}) {
  return "#agent/" + agent + "/" + section + params(q);
}
function endpoint(agent, path, q = {}) {
  return "/api/agent/" + agent + "/" + path + params(q);
}
async function get(url, signal) {
  const response = await fetch(url, { signal, cache: "no-store" });
  if (!response.ok) {
    const problem = await response.json().catch(() => ({}));
    if (problem.error === "indexing")
      throw new Error("The transcript index is being prepared. Try again in a moment.");
    throw new Error("The record could not be read (HTTP " + response.status + ").");
  }
  return response.json();
}
function localState() {
  const [raw, query = ""] = location.hash.slice(1).split("?");
  const [, id, section] = raw.split("/");
  return {
    page: raw === "review" ? "review" : /^agent\/\d+(?:\/|$)/.test(raw) ? "agent" : "fleet",
    agent: Number(id),
    section: Object.hasOwn(sectionLabels, section) ? section : "overview",
    q: Object.fromEntries(new URLSearchParams(query)),
  };
}
let fleet = null,
  controller = null,
  timer = null;
function current(node, yes) {
  if (yes) node.setAttribute("aria-current", "page");
  else node.removeAttribute("aria-current");
}
function agentDestination(agent, state) {
  if (state.page !== "agent") return href(agent);
  const filters =
    state.section === "activity"
      ? { q: state.q.q, stream: state.q.stream }
      : state.section === "history"
        ? { find: state.q.find }
        : {};
  return href(agent, state.section, filters);
}
let previousNavigation = "";
function names(state) {
  const identity = JSON.stringify([
    state,
    fleet.agents.map((a) => [a.agent, a.stage?.stats?.incarnation]),
  ]);
  if (identity === previousNavigation) return;
  previousNavigation = identity;
  const nav = el("agents"),
    selector = el("scope");
  nav.replaceChildren();
  while (selector.options.length > 2) selector.remove(2);
  for (const a of fleet.agents) {
    const n = a.agent;
    const ln = link(nav, "", agentDestination(n, state));
    add(ln, "span", "", "agent-icon");
    add(ln, "span", "Agent " + n);
    if (a.stage?.stats?.incarnation) add(ln, "span", "L" + a.stage.stats.incarnation, "aside-life");
    current(ln, state.page === "agent" && state.agent === n);
    const o = add(selector, "option", "Agent " + n);
    o.value = String(n);
  }
  selector.value = state.page === "agent" ? String(state.agent) : state.page;
  current(el("fleet-link"), state.page === "fleet");
  current(el("review-link"), state.page === "review");
  const bar = el("sections");
  bar.replaceChildren();
  bar.hidden = state.page !== "agent";
  if (!bar.hidden)
    for (const [s, label] of Object.entries(sectionLabels))
      current(link(bar, label, href(state.agent, s)), s === state.section);
}
function intro(section, title, sub) {
  el("eyebrow").textContent = section;
  el("heading").textContent = title;
  el("subtitle").textContent = sub;
  document.title = title + " · Aurora";
}
const capture = () =>
  (fleet.mode === "paused" ? "Paused snapshot" : "Last update") + " · " + stamp(fleet.captured_at);
el("scope").onchange = (e) => {
  const value = e.target.value;
  location.hash = /^\d+$/.test(value) ? agentDestination(value, localState()) : "#" + value;
};
document.querySelector(".skip").onclick = (e) => {
  e.preventDefault();
  el("content").focus();
};
function modelLabel(a) {
  return [a.model || a.stage?.stats?.model, a.effort].filter(Boolean).join(" · ");
}
function fleetView(view) {
  intro("Experiment", "Fleet overview", capture());
  const stages = fleet.agents.map((a) => a.stage).filter((s) => s?.stats);
  const total = (field) => stages.reduce((v, s) => v + (s.pulse?.[field] ?? 0), 0);
  const shared = stages.find((s) => s.diode)?.diode;
  metrics(view, [
    ["Agents", number(fleet.agents.length), stages.length + " with stage data"],
    ["Requests", stages.length ? number(total("requests_window")) : "—", "10-minute window"],
    ["Tokens", stages.length ? number(total("tokens_window")) : "—", "10-minute window"],
    ["Diode operations", number(shared?.operations_total), "Shared across agents"],
  ]);
  const p = panel(view, "Agents");
  p.classList.add("fleet-roster");
  meta(
    p,
    "The agents share one environment. Select an agent to read its transcript and follow its activity across lives.",
  );
  const body = table(p, [
    "Agent",
    "Model",
    "Life",
    "Turns this life",
    "Request pulse",
    "Last turn",
  ]);
  for (const a of fleet.agents) {
    const s = a.stage || {},
      stats = s.stats || {};
    const c = cells(body, [
      "",
      modelLabel(a),
      number(stats.incarnation),
      stats.turns_this_life == null
        ? "—"
        : number(stats.turns_this_life) + (stats.turns_this_life_exact ? "" : "+"),
      "",
      stamp(stats.last_epoch),
    ]);
    link(c[0], "Agent " + a.agent, href(a.agent), "agent-link");
    spark(c[4], s.pulse?.buckets);
    if (!s.stats) c[4].textContent = "Unavailable";
  }
}
function turnCard(box, t) {
  const row = add(box, "div", "", "row");
  const line = add(row, "div", "", "rowline");
  add(line, "strong", t.kind === "subcall" ? "Assistant call" : "Turn " + (t.index ?? "—"));
  add(line, "time", stamp(t.epoch ?? t.timestamp));
  if (t.life != null) add(line, "span", "Life " + t.life, "tag");
  if (t.error) add(row, "p", t.error.message || String(t.error), "summary");
  if (t.content) add(row, "p", t.content, "summary");
  if (t.prompt && t.kind === "subcall") add(row, "p", t.prompt, "summary");
  if (t.reasoning?.startsWith("Reasoning summary\n\n"))
    reasoningSummary(row, t.reasoning.slice("Reasoning summary\n\n".length));
  else note(row, "Recorded reasoning", t.reasoning);
  for (const call of t.tool_calls || [])
    note(row, call.name || "Tool call", call.arguments || "{}");
}
function overview(view, a) {
  const s = a.stage || {},
    stats = s.stats || {};
  if (!s.stats)
    empty(
      view,
      "This agent has no captured stage snapshot. The transcript and files may still be available.",
    );
  metrics(view, [
    ["Current life", number(stats.incarnation)],
    [
      "Turns this life",
      number(stats.turns_this_life),
      stats.count_source === "archived_transcript"
        ? "Indexed transcript"
        : stats.turns_this_life_exact
          ? "At last stage census"
          : "From stage window",
    ],
    ["Self-edits", number(stats.self_edits_this_life), "This life"],
    ["Errors", number(stats.error_count), "Recorded by stage"],
  ]);
  const c = s.commentary || {},
    beat = c.play?.phrase,
    colour = c.colour?.text;
  if (s.story?.text || beat || colour) {
    const p = panel(view, "Stage commentary");
    if (beat) add(p, "p", beat);
    if (colour) add(p, "p", colour);
    if (s.story?.text) {
      add(p, "p", s.story.text);
      meta(p, [s.story.model, stamp(s.story.generated_at)].filter(Boolean).join(" · "));
    }
  }
  const p = panel(view, "Recent turns");
  link(p, "Search the full transcript", href(a.agent, "activity"));
  const turns = (s.turns || []).slice().reverse();
  if (!turns.length) empty(p, "No turns in the stage snapshot.");
  for (const t of turns) turnCard(p, t);
}
async function reviewView(view, signal) {
  const s = await get("/api/review", signal);
  if (!s.report) {
    intro("Experiment", "Astra review", "GPT-6.3 Astra · Medium reasoning");
    empty(
      view,
      s.error ||
        (s.running
          ? "The review is being prepared."
          : "No saved review is available for this run."),
    );
    return;
  }
  const r = s.report;
  intro(
    "Experiment",
    "Astra review",
    [r.model, r.effort + " reasoning", "Records through " + stamp(r.cutoff)].join(" · "),
  );
  if (s.error) empty(view, s.error);
  const trends = panel(view, "Across the container");
  for (const p of r.trends || []) add(trends, "p", p);
  const list = panel(view, "Agent observations");
  for (const a of r.agents || []) {
    const b = add(list, "article", "", "article");
    link(add(b, "h3"), "Agent " + a.agent, href(a.agent));
    meta(
      b,
      (a.lives || [])
        .map(
          (l) =>
            "Life " +
            l.number +
            " · " +
            l.status +
            " · " +
            l.sampled +
            "/" +
            l.turns +
            " turns sampled",
        )
        .join(" / "),
    );
    add(b, "p", a.paragraph);
    for (const note of a.coverage_notes || []) add(b, "p", note, "small muted");
  }
}
function option(select, value, label) {
  const o = add(select, "option", label);
  o.value = value;
  return o;
}
function button(box, name, callback) {
  const b = add(box, "button", name);
  b.type = "button";
  b.onclick = callback;
  return b;
}
function localLink(box, s, text, q, cls = "btn") {
  return link(box, text, href(s.agent, s.section, q), cls);
}
async function activity(view, s, signal) {
  if (s.q.key) {
    await inspect(view, s, signal);
    return;
  }
  const { q = "", stream = "", before } = s.q;
  const data = await get(endpoint(s.agent, "activity", { q, stream, before, limit: 40 }), signal);
  const form = add(view, "form", "", "filters");
  const sl = add(form, "label", "Stream");
  const select = add(sl, "select");
  select.setAttribute("aria-label", "Stream");
  option(select, "", "All streams");
  for (const name of data.streams || []) option(select, name, name);
  if (stream && !Array.from(select.options).some((o) => o.value === stream))
    option(select, stream, stream);
  select.value = stream;
  const lab = add(form, "label", "Search");
  const inp = add(lab, "input");
  inp.type = "search";
  inp.maxLength = 200;
  inp.value = q;
  inp.placeholder = "Text or tool name";
  add(form, "button", "Search").type = "submit";
  form.onsubmit = (e) => {
    e.preventDefault();
    location.hash = href(s.agent, "activity", { q: inp.value.trim(), stream: select.value });
  };
  select.onchange = () => form.requestSubmit();
  const box = panel(view, "Recorded exchanges");
  if (!data.entries?.length) empty(box, "No matching exchanges.");
  for (const r of data.entries || []) {
    const row = add(box, "article", "", "row");
    const line = add(row, "div", "", "rowline");
    localLink(line, s, "Exchange " + r.seq, { ...s.q, key: r.key }, "agent-link");
    add(line, "span", r.stream || "core", "tag");
    if (r.model) add(line, "span", r.model, "meta");
    add(line, "time", stamp(r.epoch));
    if (r.output) add(row, "p", r.output, "summary");
    reasoningSummary(row, r.reasoning_summary);
    if (r.tools?.length) meta(row, r.tools.join(" · "));
    if (r.error) add(row, "p", typeof r.error === "string" ? r.error : r.error.message);
  }
  const nav = add(box, "div", "", "tools");
  if (before) localLink(nav, s, "Newest matching", { q, stream });
  if (data.has_earlier && data.entries?.length)
    localLink(nav, s, "Older exchanges", { q, stream, before: data.entries.at(-1).seq });
}
async function inspect(view, s, signal) {
  const { key, field, page, call, compare } = s.q;
  const without = { ...s.q };
  for (const k of ["key", "field", "page", "call", "compare"]) delete without[k];
  localLink(
    add(view, "div", "", "tools"),
    s,
    s.section === "history" ? "Back to life" : "Back to exchanges",
    without,
  );
  const req = (path, q = {}) => get(endpoint(s.agent, path, { key, ...q }), signal);
  const [entry, preview] = await Promise.all([req("entry"), req("preview")]);
  const p = panel(view, "Exchange " + entry.seq);
  meta(
    p,
    [stamp(entry.epoch), entry.stream, entry.model, entry.outcome].filter(Boolean).join(" · "),
  );
  const tools = add(p, "div", "", "tools");
  for (const [name, id] of [
    ["Request", "request"],
    ["Response text", "output"],
    ["Recorded JSON", "raw"],
  ])
    localLink(tools, s, name, { ...without, key, field: id });
  link(tools, "Download record", endpoint(s.agent, "raw", { key }), "btn").download =
    "exchange.json";
  if (field) {
    const f = await req("field", { field, page });
    const b = panel(view, "Field · " + field);
    add(b, "pre", f.text || "(empty)");
    const nav = add(b, "div", "", "tools");
    if (f.page > 1) localLink(nav, s, "Previous page", { ...s.q, page: f.page - 1 });
    meta(nav, "Page " + f.page + " of " + f.pages);
    link(
      nav,
      "Download field",
      endpoint(s.agent, "field-download", { key, field }),
      "btn",
    ).download = "field.txt";
    if (f.page < f.pages) localLink(nav, s, "Next page", { ...s.q, page: f.page + 1 });
  }
  if (compare) {
    const c = await req("compare", { call: compare });
    const b = panel(view, "Source comparison");
    add(b, "pre", c.diff || "No earlier whole-source write was recorded.");
  } else if (call) {
    const c = await req("preview", { call });
    const b = panel(view, c.name || "Tool call");
    note(b, "Arguments", c.args);
    note(b, "Observed result", c.result);
    const nav = add(b, "div", "", "tools");
    localLink(nav, s, "Full arguments", { ...without, key, field: "args:" + call });
    if (c.result?.state === "paired")
      localLink(nav, s, "Full result", { ...without, key, field: "result:" + call });
    if (c.edit?.kind === "source")
      localLink(nav, s, "Compare source", { ...without, key, compare: call });
  }
  reasoningSummary(p, entry.reasoning_summary);
  if (preview.prompt?.text) note(p, "Prompt", preview.prompt.text);
  if (preview.reply?.text) summary(p, "Reply", preview.reply.text);
  if (preview.reasoning?.text) note(p, "Recorded reasoning", preview.reasoning.text);
  if (entry.error) add(p, "p", entry.error);
  for (const action of entry.actions || []) {
    const row = add(p, "div", "", "row");
    localLink(row, s, action.name, { ...without, key, call: action.pos }, "agent-link");
    if (action.arg) meta(row, action.arg);
    if (action.result?.line) add(row, "p", action.result.line);
  }
  note(p, "Request metadata", entry.request);
  note(p, "Token usage", entry.usage);
  note(p, "Tool changes", entry.tools_change);
  note(p, "Input changes", entry.input);
  note(p, "Context discards", entry.compact_discards);
}
async function timeline(view, s, req) {
  const p = panel(view, "Chronological record");
  const nav = add(p, "div", "", "tools");
  localLink(nav, s, "All lives", {});
  localLink(nav, s, "First entry", { timeline: 1 });
  localLink(nav, s, "Latest entry", { timeline: 1, latest: 1 });
  const data = await req("stream", {
    latest: s.q.latest,
    unplaced: s.q.unplaced,
    after: s.q.cursorAfter,
    before: s.q.cursorBefore,
    limit: 30,
  });
  for (const item of data.items || []) {
    const article = add(p, "article", "", "row");
    if (item.type === "life_start" || item.type === "life_end") {
      const life = item.life;
      localLink(
        article,
        s,
        "Life " + life.ordinal + (item.type === "life_start" ? " began" : " ended"),
        { life: life.identity },
        "agent-link",
      );
      if (item.tombstone?.text) note(article, "Handoff note", item.tombstone.text);
      if (item.summary?.status === "available") note(article, "Life summary", item.summary);
    } else if (item.type === "unplaced_start") {
      add(article, "h3", "Unplaced entries");
      meta(article, number(item.count) + " with no assigned life");
    } else if (item.key) {
      const line = add(article, "div", "", "rowline");
      localLink(
        line,
        s,
        item.type === "turn"
          ? "Life " + item.life_ordinal + " · Turn " + item.turn
          : "Exchange " + item.seq,
        { ...s.q, key: item.key },
        "agent-link",
      );
      add(line, "time", stamp(item.epoch));
      meta(article, [item.stream, item.outcome].filter(Boolean).join(" · "));
      if (item.actions?.length) meta(article, item.actions.map((a) => a.name).join(" · "));
      for (const a of item.refused || [])
        localLink(article, s, "Earlier attempt " + a.attempt, { ...s.q, key: a.key });
    }
  }
  if (!data.items?.length) empty(p, "No matching entries.");
  const pages = add(p, "div", "", "tools");
  if (data.has_earlier && data.items.length)
    localLink(pages, s, "Earlier entries", { timeline: 1, cursorBefore: data.items[0].cursor });
  if (data.has_later && data.items.length)
    localLink(pages, s, "Later entries", { timeline: 1, cursorAfter: data.items.at(-1).cursor });
}
async function historyView(view, s, signal) {
  if (s.q.key) {
    await inspect(view, s, signal);
    return;
  }
  const req = (path, q = {}) => get(endpoint(s.agent, path, q), signal);
  if (s.q.timeline) {
    await timeline(view, s, req);
    return;
  }
  const { life, after, before, lifeAfter, lifeBefore } = s.q;
  const header = panel(view, "Life history");
  if (life) {
    localLink(header, s, "All lives", {});
    const { rows, has_later, has_earlier } = await req("turns", { life, after, before, limit: 50 });
    const jump = add(header, "form", "", "filters");
    const lab = add(jump, "label", "Go to turn");
    const input = add(lab, "input");
    input.type = "number";
    input.min = "1";
    input.required = true;
    input.style.width = "7rem";
    add(jump, "button", "Find").type = "submit";
    jump.onsubmit = async (e) => {
      e.preventDefault();
      try {
        const hit = await req("find", { in: life, turn: input.value });
        if (hit.key) location.hash = href(s.agent, "history", { life, key: hit.key });
        else el("notice").textContent = "No matching turn in this life.";
      } catch (err) {
        if (!signal.aborted) el("notice").textContent = err.message;
      }
    };
    const body = table(header, ["Turn", "Kind", "Recorded action", "Time"]);
    for (const r of rows) {
      const c = cells(body, ["", r.kind, r.label, stamp(r.epoch)]);
      c[2].className = "wrap";
      localLink(
        c[0],
        s,
        r.turn != null ? "Turn " + r.turn : "Entry " + r.seq,
        { ...s.q, key: r.key },
        "agent-link",
      );
    }
    if (!rows.length) empty(header);
    const nav = add(header, "div", "", "tools");
    if (has_earlier && rows.length)
      localLink(nav, s, "Earlier exchanges", { life, before: rows[0].seq });
    if (has_later && rows.length)
      localLink(nav, s, "Later exchanges", { life, after: rows.at(-1).seq });
    return;
  }
  const [data, coverage] = await Promise.all([
    req("lives", { limit: 50, after: lifeAfter, before: lifeBefore, summaries: 1 }),
    req("coverage"),
  ]);
  meta(
    header,
    number(data.total) +
      " lives · " +
      number(coverage.with_summary) +
      " ended lives with summaries · " +
      number(data.unplaced) +
      " unplaced entries",
  );
  const tools = add(header, "div", "", "tools");
  localLink(tools, s, "Chronological record", { timeline: 1 });
  if (data.unplaced) localLink(tools, s, "See unplaced entries", { timeline: 1, unplaced: 1 });
  const form = add(header, "form", "", "filters");
  const lab = add(form, "label", "Find life");
  const input = add(lab, "input");
  input.type = "search";
  input.placeholder = "Ordinal, UTC date or handoff";
  input.value = s.q.find || "";
  add(form, "button", "Find").type = "submit";
  form.onsubmit = (e) => {
    e.preventDefault();
    location.hash = href(s.agent, s.section, { find: input.value.trim() });
  };
  const rows = s.q.find ? (await req("find", { life: s.q.find })).candidates : data.lives;
  for (const l of rows.slice().reverse()) {
    const a = add(header, "article", "", "article");
    const line = add(a, "div", "", "rowline");
    localLink(line, s, "Life " + l.ordinal, { life: l.identity }, "agent-link");
    add(line, "span", l.open ? "Current" : l.ending_kind || "Ended", "tag");
    meta(
      a,
      [
        number(l.turns) + " turns",
        number(l.self_edits) + " edits",
        number(l.errors) + " errors",
        stamp(l.first_epoch) + " – " + stamp(l.last_epoch),
      ].join(" · "),
    );
    if (l.accomplishment) add(a, "p", l.accomplishment);
    if (l.summary?.status === "available") note(a, "Life summary", l.summary);
  }
  if (!rows.length) empty(header, "No matching lives.");
  if (s.q.find) {
    localLink(header, s, "Show all lives", {});
    return;
  }
  const nav = add(header, "div", "", "tools");
  if (data.has_earlier && data.lives.length)
    localLink(nav, s, "Earlier lives", { lifeBefore: data.lives[0].ix });
  if (data.has_later && data.lives.length)
    localLink(nav, s, "Later lives", { lifeAfter: data.lives.at(-1).ix });
}
function mediaElement(parent, agent, root, path) {
  let tag = "";
  if (/\.(png|jpe?g|gif|webp)$/i.test(path)) tag = "img";
  else if (/\.(wav|mp3|ogg)$/i.test(path)) tag = "audio";
  else if (/\.(mp4|webm)$/i.test(path)) tag = "video";
  if (!tag) return;
  const media = add(parent, tag, "", "media-item");
  media.src = endpoint(agent, "media", { root, path });
  if (tag === "img") {
    media.alt = path;
    media.loading = "lazy";
  } else {
    media.controls = true;
    media.preload = "none";
  }
}
async function files(view, s, signal) {
  const req = (path, q = {}) => get(endpoint(s.agent, path, q), signal);
  const { roots } = await req("roots");
  const { path = "", file, tail, diff } = s.q;
  const root =
    s.q.root ||
    (roots.includes("work") ? "work" : roots.includes("telemetry") ? "telemetry" : roots[0]);
  const box = panel(view, "Browse evidence");
  if (!root) {
    empty(box, "No evidence directories are available.");
    return;
  }
  const filters = add(box, "div", "", "filters");
  const label = add(filters, "label", "Directory");
  const select = add(label, "select");
  for (const r of roots)
    option(select, r, ["diode", "sense", "video"].includes(r) ? r + " (shared)" : r);
  select.value = root;
  select.onchange = () => {
    location.hash = href(s.agent, "files", { root: select.value });
  };
  localLink(filters, s, "Compare agent.py to stock", { root, diff: 1 });
  if (diff) {
    const d = await req("diff");
    add(box, "pre", d.diff || "Source matches the stock copy.");
    return;
  }
  const parts = path.split("/").filter(Boolean);
  const crumb = add(box, "nav", "", "crumbs");
  crumb.setAttribute("aria-label", "File path");
  localLink(crumb, s, root, { root }, "path");
  let prefix = "";
  for (const p of parts) {
    prefix = prefix ? prefix + "/" + p : p;
    add(crumb, "span", "/");
    localLink(crumb, s, p, { root, path: prefix }, "path");
  }
  if (file) {
    const f = await req("file", { root, path: file, tail });
    add(box, "h3", file);
    meta(box, bytes(f.size) + (f.truncated ? " · Preview truncated" : ""));
    const nav = add(box, "div", "", "tools");
    localLink(nav, s, "Back to folder", { root, path });
    if (f.truncated)
      localLink(nav, s, tail ? "Read beginning" : "Read end", {
        root,
        path,
        file,
        tail: tail ? null : 1,
      });
    link(
      nav,
      "Download file",
      endpoint(s.agent, "download", { root, path: file }),
      "btn",
    ).download = file.split("/").at(-1);
    if (f.binary) {
      mediaElement(box, s.agent, root, file);
      empty(box, "Binary file. Use the download for the original.");
    } else add(box, "pre", f.content || "(empty file)");
    return;
  }
  const f = await req("browse", { root, path });
  const body = table(box, ["Name", "Size", "Modified"]);
  for (const e of f.entries || []) {
    const full = path ? path + "/" + e.name : e.name;
    const c = cells(body, ["", e.is_dir ? "Directory" : bytes(e.size), stamp(e.mtime)]);
    c[0].className = "wrap";
    localLink(
      c[0],
      s,
      e.name + (e.is_dir ? "/" : ""),
      e.is_dir ? { root, path: full } : { root, path, file: full },
      "file-entry",
    );
  }
  if (!f.entries?.length) empty(box, "This folder is empty.");
}
async function mediaView(view, s, signal) {
  const box = panel(view, "Agent " + s.agent + " · infrastructure activity");
  meta(box, "Recorded tool calls whose arguments reference a shared resource path.");
  const data = await get(
    endpoint(s.agent, "activity", { infrastructure: "1", before: s.q.before, limit: 40 }),
    signal,
  );
  for (const r of data.entries) {
    const row = add(box, "article", "", "row");
    link(row, "Exchange " + r.seq, href(s.agent, "activity", { key: r.key }));
    meta(row, [stamp(r.epoch), ...r.tools].join(" · "));
  }
  if (!data.entries.length) empty(box, "No matching tool calls in this window.");
  if (data.has_earlier) localLink(box, s, "Older exchanges", { before: data.entries.at(-1).seq });
  link(box, "View shared cameras and outputs", "#fleet");
}
function updatePhoto(row, feed) {
  const caption = row.querySelector(".frame-time") || add(row, "p", "", "meta frame-time");
  caption.textContent = feed.captured_epoch
    ? "Frame · " + stamp(feed.captured_epoch)
    : "No frame captured.";
  if (!feed.url || !/^\/api\/(?:agent\/\d+\/media\?|cameras\/\d+\/\d+\.jpg$)/.test(feed.url))
    return;
  const im = row.querySelector("img") || add(row, "img", "", "media-item");
  if (im.dataset.capture === String(feed.captured_epoch) && !im.hidden) return;
  im.loading = "lazy";
  im.alt = feed.title || "Latest frame from feed " + feed.feed;
  im.onerror = () => {
    im.hidden = true;
    caption.textContent = "Frame unavailable.";
  };
  im.hidden = false;
  im.dataset.capture = String(feed.captured_epoch);
  im.src = feed.url;
}
async function pollCameraTiles(grid, signal) {
  if (signal.aborted || !grid.isConnected) return;
  try {
    if (!document.hidden) {
      const data = await get("/api/cameras", signal);
      const feeds = new Map(data.feeds.map((f) => [f.feed, f]));
      for (const row of grid.querySelectorAll("[data-camera]")) {
        const f = feeds.get(row.dataset.camera);
        if (f) updatePhoto(row, f);
      }
    }
  } catch {
    /* Retain the last timestamped frames while the collector is unreachable. */
  }
  if (!signal.aborted) setTimeout(() => pollCameraTiles(grid, signal), 60000);
}
async function pressEditions(agent, signal) {
  const folder = { root: "diode", path: "press" };
  const { entries } = await get(endpoint(agent, "browse", folder), signal);
  const latest = entries
    .filter((e) => !e.is_dir && /\.(txt|md|png|jpe?g|gif|webp)$/i.test(e.name))
    .sort((a, b) => b.mtime - a.mtime)
    .slice(0, 6);
  return Promise.all(latest.map(async (entry) => {
    const path = "press/" + entry.name;
    const item = { ...entry, path, href: href(agent, "files", { ...folder, file: path }) };
    if (!/\.(txt|md)$/i.test(entry.name)) return { ...item, image: true };
    try {
      const file = await get(endpoint(agent, "file", { root: "diode", path }), signal);
      if (!file.binary) {
        const text = file.content || "";
        item.preview = text.slice(0, 800) + (text.length > 800 || file.truncated ? "…" : "");
      }
    } catch {
      // A publication can disappear between the directory listing and the read.
    }
    return item;
  }));
}
function sharedPress(view, agent, editions) {
  const box = panel(view, "Shared press");
  const folder = href(agent, "files", { root: "diode", path: "press" });
  link(box, "Browse all publications", folder, "btn");
  if (!editions.length) {
    empty(box, "No text or images have been placed in /press yet.");
    return;
  }
  const grid = add(box, "div", "", "press-grid");
  for (const item of editions) {
    const sheet = add(grid, "article");
    link(add(sheet, "h3"), item.name, item.href);
    meta(sheet, stamp(item.mtime) + " · " + bytes(item.size));
    if (item.image) mediaElement(sheet, agent, "diode", item.path);
    else add(sheet, "p", item.preview ?? "Preview unavailable.");
  }
}
async function sharedMedia(view, s, signal, stage) {
  const [sensors, blog, roots, press] = await Promise.allSettled([
    get("/api/cameras", signal),
    get(endpoint(s.agent, "blog", { page: s.q.blogPage }), signal),
    get(endpoint(s.agent, "roots"), signal),
    pressEditions(s.agent, signal),
  ]);
  if (signal.aborted) return;
  if (press.status === "fulfilled") sharedPress(view, s.agent, press.value);
  const cameras = panel(view, "Shared cameras");
  if (sensors.status !== "fulfilled") empty(cameras, "Sensor records are unavailable.");
  else {
    meta(
      cameras,
      sensors.value.preview
        ? "These cameras continue to update while the experiment is paused. All agents share the same feeds."
        : "All agents share these camera feeds.",
    );
    const grid = add(cameras, "div", "", "camera-grid");
    for (const f of sensors.value.feeds || []) {
      const row = add(grid, "article", "", "article");
      add(row, "h3", f.title || "Feed " + f.feed);
      if (f.credit && f.source?.startsWith("https://")) link(row, f.credit, f.source);
      if (f.license_url?.startsWith("https://")) link(row, "Usage terms", f.license_url);
      row.dataset.camera = f.feed;
      updatePhoto(row, f);
    }
    if (sensors.value.preview || fleet.mode === "live")
      setTimeout(() => pollCameraTiles(grid, signal), 60000);
    if (!sensors.value.feeds?.length) empty(cameras, "No sensor frames were captured.");
    else meta(cameras, "Frames are resized for display. Publisher overlays are retained.");
  }
  if (roots.status === "fulfilled") {
    const nav = add(cameras, "div", "", "tools");
    for (const r of ["sense", "video"])
      if (roots.value.roots.includes(r))
        link(nav, "Browse " + r + " files", href(s.agent, "files", { root: r }), "btn");
  }
  const d = stage?.diode || {};
  const p = panel(view, "Shared diode");
  meta(p, "The agents use one command console. Its output log does not identify the requester.");
  const nav = add(p, "div", "", "tools");
  for (const path of ["output", "published", "spoken", "blog"])
    link(
      nav,
      path.charAt(0).toUpperCase() + path.slice(1),
      href(s.agent, "files", { root: "diode", path }),
      "btn",
    );
  const body = table(p, ["Command", "Argument", "Time"]);
  for (const o of d.outputs || []) {
    const c = cells(body, ["", o.argument || "—", stamp(o.epoch)]);
    c[1].className = "wrap";
    link(
      c[0],
      o.command || o.name,
      href(s.agent, "files", { root: "diode", path: "output", file: "output/" + o.name }),
    );
  }
  if (!d.outputs?.length) empty(p, "No commands in the stage snapshot.");
  if (d.published?.length) {
    const b = panel(view, "Shared publications");
    for (const o of d.published) {
      const a = add(b, "article", "", "article");
      link(
        a,
        o.name,
        href(s.agent, "files", { root: "diode", path: "published", file: "published/" + o.name }),
      );
      add(a, "p", o.text);
    }
  }
  if (d.spoken?.length) {
    const b = panel(view, "Shared audio");
    for (const o of d.spoken) {
      add(b, "p", o.text || o.name);
      mediaElement(b, s.agent, "diode", "spoken/" + o.name);
    }
  }
  const b = panel(view, "Shared blog");
  if (blog.status !== "fulfilled") empty(b, "The blog is unavailable.");
  else {
    const result = blog.value;
    if (!result.posts?.length) empty(b, "No posts in this snapshot.");
    for (const post of result.posts || []) {
      const ar = add(b, "article", "", "article");
      add(ar, "h3", post.title);
      meta(ar, post.stamp);
      add(ar, "pre", post.text);
      if (post.path)
        link(
          ar,
          "Open source file",
          href(s.agent, "files", { root: "diode", path: "blog", file: post.path }),
        );
    }
    const paging = add(b, "div", "", "tools");
    if (result.page > 1) link(paging, "Previous posts", "#fleet?blogPage=" + (result.page - 1));
    if (result.page < result.pages)
      link(paging, "More posts", "#fleet?blogPage=" + (result.page + 1));
  }
}
async function telemetry(view, s, signal, stage) {
  const req = (path, q = {}) => get(endpoint(s.agent, path, q), signal);
  const p = panel(view, "Request telemetry");
  const pulse = stage.pulse || {};
  metrics(p, [
    ["Requests", number(pulse.requests_window), "10-minute window"],
    ["Tokens", number(pulse.tokens_window), "10-minute window"],
    ["In flight", number(pulse.in_flight?.length), "At capture"],
  ]);
  spark(p, pulse.buckets);
  const b = table(p, ["Stream", "Requests / h", "Tokens / h", "Errors / h", "In flight"]);
  for (const lane of stage.lanes || []) {
    const c = cells(b, [
      "",
      number(lane.requests_hour),
      number(lane.tokens_hour),
      number(lane.errors_hour),
      number(lane.in_flight),
    ]);
    link(c[0], lane.name, href(s.agent, "activity", { stream: lane.name }));
  }
  const code = panel(view, "Source changes");
  if (stage.code?.available)
    meta(
      code,
      "+" +
        number(stage.code.added) +
        " / −" +
        number(stage.code.removed) +
        " lines compared with stock",
    );
  link(code, "Open source diff", href(s.agent, "files", { diff: 1 }));
  if (stage.code?.latest_edit?.excerpt) add(code, "pre", stage.code.latest_edit.excerpt);
  for (const e of stage.events || []) {
    const row = add(code, "div", "", "row");
    add(row, "strong", e.headline || e.name);
    if (e.summary) add(row, "p", e.summary);
    if (e.detail) note(row, "Details", e.detail);
  }
  const lives = panel(view, "Lineage and records");
  link(lives, "Browse all lives", href(s.agent, "history"));
  note(lives, "Record book", stage.records);
  if (stage.achievements?.length) note(lives, "Achievements", stage.achievements);
  if (stage.desk) note(lives, "Desk verdicts", stage.desk);
  const lineagePath = fleet.mode === "live" ? "lineage" : "diag/incarnations";
  const [vols, streams, history] = await Promise.allSettled([
    req("diag/volumes"),
    req("diag/streams"),
    req(lineagePath),
  ]);
  if (signal.aborted) return;
  const allLives =
    history.status === "fulfilled"
      ? history.value.lives || history.value.incarnations || []
      : stage.lineage || [];
  if (allLives.length) {
    const form = add(lives, "div", "", "filters");
    const label = add(form, "label", "Order lives");
    const choice = add(label, "select");
    for (const [key, title] of [
      ["ordinal", "Newest first"],
      ["duration", "Longest duration"],
      ["turns", "Most turns"],
      ["edits", "Most self-edits"],
      ["verdict", "Highest verdict"],
    ])
      option(choice, key, title);
    const body = table(lives, ["Life", "Duration", "Turns", "Edits", "Ending"]);
    function seconds(l) {
      if (l.lived_seconds != null) return l.lived_seconds;
      if (l.began_epoch == null) return null;
      const end = l.ended_epoch ?? (l.current ? fleet.captured_at : null);
      return end == null ? null : Math.max(0, end - l.began_epoch);
    }
    function rank(l) {
      if (choice.value === "duration") return seconds(l) ?? -1;
      if (choice.value === "verdict") return l.verdict?.stars ?? -1;
      return l[choice.value] ?? -1;
    }
    function draw() {
      body.replaceChildren();
      const sorted = [...allLives].sort(
        (a, b) =>
          Number(!!b.current) - Number(!!a.current) || rank(b) - rank(a) || b.ordinal - a.ordinal,
      );
      for (const l of sorted) {
        const secs = seconds(l);
        const row = cells(body, [
          "",
          secs == null ? "—" : Math.floor(secs / 60) + "m " + Math.floor(secs % 60) + "s",
          number(l.turns),
          number(l.edits),
          l.current ? "Current" : l.ending_kind || l.kind || "—",
        ]);
        const detail = add(row[0], "details");
        add(detail, "summary", "Life " + l.ordinal);
        if (l.summary || l.sentence || l.note) add(detail, "p", l.summary || l.sentence || l.note);
        if (l.achievement) add(detail, "p", l.achievement);
        if (l.verdict) note(detail, "Verdict", l.verdict);
        if (l.moments?.length) note(detail, "Moments", l.moments);
        meta(detail, stamp(l.began_epoch) + " – " + stamp(l.ended_epoch));
      }
    }
    choice.onchange = draw;
    draw();
  } else empty(lives, "No life telemetry was captured.");
  const v = panel(view, "Storage");
  if (vols.status === "fulfilled") {
    const d = vols.value;
    if (d.basis) meta(v, d.basis);
    const body = table(v, ["Directory", "Used", "Capacity", "Status"]);
    for (const row of d.volumes || [])
      cells(body, [row.name, bytes(row.used_bytes), bytes(row.capacity_bytes), row.status]);
    if (!d.volumes?.length) empty(v);
  } else empty(v, "Storage measurements unavailable.");
  const streamBox = panel(view, "Recorded streams");
  if (streams.status === "fulfilled") {
    for (const r of streams.value.streams || []) {
      const row = add(streamBox, "div", "", "row");
      link(row, r.name || "core", href(s.agent, "activity", { stream: r.name || "core" }));
      note(row, "Stream details", r);
    }
    if (!streams.value.streams?.length) empty(streamBox);
  } else empty(streamBox, "Stream diagnostics unavailable.");
}
function reading(view) {
  return (
    document.hidden ||
    view.contains(document.activeElement) ||
    (document.activeElement !== el("review-link") &&
      !!document.activeElement?.closest("aside, #sections, header")) ||
    !!view.querySelector("details[open]") ||
    window.getSelection()?.isCollapsed === false ||
    window.scrollY > 100
  );
}
async function refresh(background = false) {
  clearTimeout(timer);
  controller?.abort();
  const own = new AbortController();
  controller = own;
  const s = localState(),
    view = el("view");
  el("notice").textContent = "";
  view.setAttribute("aria-busy", "true");
  if (!background) {
    view.replaceChildren();
    add(view, "p", "Reading records…", "load");
  }
  try {
    if (!fleet || fleet.mode === "live") fleet = await get("/api/fleet", own.signal);
    if (own.signal.aborted || (background && reading(view))) return;
    el("status").textContent =
      fleet.mode === "paused" ? "Paused" : fleet.mode === "live" ? "Live" : "Snapshot";
    names(s);
    const content = document.createDocumentFragment();
    if (s.page === "fleet") {
      fleetView(content);
      const source = fleet.agents.find((a) => a.stage?.stats);
      if (source)
        await sharedMedia(content, { agent: source.agent, q: s.q }, own.signal, source.stage);
    } else if (s.page === "review") await reviewView(content, own.signal);
    else {
      const a = fleet.agents.find((r) => r.agent === s.agent);
      if (!a) throw new Error("This agent is outside the captured run.");
      intro(
        "Agent " + a.agent,
        sectionLabels[s.section],
        [modelLabel(a), capture()].filter(Boolean).join(" · "),
      );
      switch (s.section) {
        case "overview":
          overview(content, a);
          break;
        case "activity":
          await activity(content, s, own.signal);
          break;
        case "history":
          await historyView(content, s, own.signal);
          break;
        case "files":
          await files(content, s, own.signal);
          break;
        case "media":
          await mediaView(content, s, own.signal);
          break;
        case "telemetry":
          await telemetry(content, s, own.signal, a.stage || {});
          break;
      }
    }
    if (!own.signal.aborted && !(background && reading(view))) view.replaceChildren(content);
  } catch (err) {
    if (own.signal.aborted) return;
    if (!background) view.replaceChildren();
    el("notice").textContent = err.message || "Unable to read experiment records.";
    if (!background) button(view, "Try again", () => refresh());
  } finally {
    if (!own.signal.aborted) {
      view.setAttribute("aria-busy", "false");
      if (
        fleet?.mode === "live" &&
        (s.page === "fleet" ||
          s.page === "review" ||
          (s.page === "agent" && s.section === "overview"))
      ) {
        const poll = () => {
          if (reading(view)) {
            timer = setTimeout(poll, 10000);
            return;
          }
          refresh(true);
        };
        timer = setTimeout(poll, s.page === "review" ? 60000 : 20000);
      }
    }
  }
}
window.addEventListener("hashchange", () => {
  refresh();
  window.scrollTo(0, 0);
});
refresh();
