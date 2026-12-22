"use strict";
const el = (id) => document.getElementById(id);
const sectionLabels = {
  overview: "Overview",
  read: "Read",
  activity: "Transcript",
  history: "Lives",
  files: "Files",
  media: "Infrastructure activity",
  telemetry: "Telemetry",
};
const advanced = ["files", "media", "telemetry"];
const fmt = new Intl.NumberFormat();
const number = (n) => (typeof n === "number" ? fmt.format(n) : "—");
const stampFormat = new Intl.DateTimeFormat(undefined, {
  day: "numeric",
  month: "short",
  year: "numeric",
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
  hourCycle: "h23",
});
const stamp = (n) => {
  if (n == null) return "—";
  const d = new Date(typeof n === "number" ? n * 1000 : n);
  return Number.isNaN(d.getTime()) ? "—" : stampFormat.format(d);
};
const bytes = (n) => {
  if (n == null) return "—";
  const units = ["B", "KiB", "MiB", "GiB", "TiB"];
  let step = 0;
  while (n >= 1024 && step < units.length - 1) {
    n /= 1024;
    step++;
  }
  return (step ? n.toFixed(1) : n) + " " + units[step];
};
const duration = (seconds) =>
  seconds < 3600
    ? Math.floor(seconds / 60) + " min " + Math.floor(seconds % 60) + " s"
    : Math.floor(seconds / 3600) + " h " + Math.floor((seconds % 3600) / 60) + " min";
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
function spark(parent, ns, sharedMax) {
  if (!ns?.length) return;
  const s = add(parent, "span", "", "spark");
  const max = sharedMax ?? Math.max(...ns, 1);
  s.setAttribute("role", "img");
  s.title =
    "Tokens per 30 seconds · oldest first · " +
    ns.map(number).join(" / ") +
    " · " +
    (sharedMax ? "Fleet" : "Agent") +
    " scale to " +
    number(max);
  s.setAttribute("aria-label", s.title);
  ns.forEach((n) => {
    const i = add(s, "i");
    i.style.height = (22 * n) / max + "px";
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
    const messages = {
      edition_not_found: "That edition is unavailable. Open the latest edition to see the archive.",
      resident_not_found: "There is no article at that address. Open the list of residents.",
      indexing: "The transcript index is being prepared. Try again in a moment.",
      operator_sign_in_required: "Your sign-in is no longer valid. Reload the page to sign in again.",
      too_many_attempts:
        "There were too many wrong passwords from your connection. Wait one minute, then reload the page.",
    };
    // A server in front of the dashboard answers in its own words while the dashboard is down.
    const message =
      messages[problem.error] ||
      (!problem.error && [502, 503, 504].includes(response.status)
        ? "Aurora is starting or between runs. Try again in a few minutes."
        : "The record could not be read (HTTP " + response.status + ").");
    throw Object.assign(new Error(message), { code: problem.error, status: response.status });
  }
  return response.json();
}
function localState() {
  const [raw, query = ""] = location.hash.slice(1).split("?");
  const [, id, section] = raw.split("/");
  const q = Object.fromEntries(new URLSearchParams(query));
  let page = ["review", "residents", "press", "cameras"].includes(raw) ? raw : "missing";
  if (raw === "" || raw === "fleet") page = "fleet";
  if (raw === "outputs") page = "press";
  if (/^agent\/\d+(?:\/|$)/.test(raw) && (!section || Object.hasOwn(sectionLabels, section)))
    page = "agent";
  if (page === "fleet" && q.blogPage) page = "press";
  if (solo()) {
    delete q.stream;
    if (page === "fleet" || (page === "agent" && Number(id) !== 1))
      return { page: "agent", agent: 1, section: "overview", q: {} };
  }
  return {
    page,
    agent: Number(id),
    section: section || "overview",
    q,
  };
}
let fleet = null,
  controller = null,
  timer = null;
function solo() {
  return fleet?.agents.length === 1 && fleet.agents[0].solo === true;
}
const outputsLink = () => (solo() ? "#outputs" : "#press");
const homeLink = () => (solo() ? href(1) : "#fleet");
function current(node, yes) {
  if (yes) node.setAttribute("aria-current", "page");
  else node.removeAttribute("aria-current");
}
function agentDestination(agent, state) {
  if (state.page !== "agent") return href(agent);
  const filters =
    state.section === "activity"
      ? { q: state.q.q, stream: state.q.stream, since: state.q.since }
      : state.section === "history"
        ? { find: state.q.find }
        : {};
  return href(agent, state.section, filters);
}
let previousNavigation = "";
function names(state) {
  const signature = JSON.stringify([
    state,
    solo(),
    fleet.agents.map((a) => [a.agent, a.model, a.effort]),
  ]);
  if (signature === previousNavigation) return;
  previousNavigation = signature;
  const nav = el("agents"),
    selector = el("scope");
  document.querySelector(".agent-nav").hidden = solo();
  document.querySelector(".brand").href = homeLink();
  const home = el("fleet-link"),
    outputs = el("press-link");
  home.href = homeLink();
  home.textContent = solo() ? "Agent overview" : "Fleet overview";
  outputs.href = outputsLink();
  outputs.textContent = solo() ? "Outputs" : "Shared press";
  // A saved run carries no setting, so its articles stay reachable.
  const biographies = fleet.biographies ?? "parody",
    residentsOption = document.querySelector('#scope [value="residents"]');
  el("residents-link").hidden = residentsOption.hidden = biographies === "off";
  el("residents-link").textContent = residentsOption.textContent =
    biographies === "literal" ? "Past agents" : "Senior Residents";
  el("home-option").textContent = home.textContent;
  el("home-option").value = solo() ? "1" : "fleet";
  el("outputs-option").textContent = outputs.textContent;
  el("outputs-option").value = outputsLink().slice(1);
  nav.replaceChildren();
  selector.querySelectorAll("[data-agent]").forEach((item) => item.remove());
  for (const a of solo() ? [] : fleet.agents) {
    const n = a.agent;
    const ln = link(nav, "", agentDestination(n, state));
    badge(ln, a);
    add(ln, "span", shortModel(a));
    ln.title = "Agent " + n + " · " + modelLabel(a);
    current(ln, state.page === "agent" && state.agent === n);
    const o = add(selector, "option", identity(a));
    o.dataset.agent = n;
    o.value = String(n);
  }
  selector.value = state.page === "agent" ? String(state.agent)
    : state.page === "press" ? outputsLink().slice(1) : state.page;
  for (const name of ["fleet", "review", "residents", "press", "cameras"])
    current(el(name + "-link"), state.page === name);
  if (solo()) current(home, state.page === "agent");
  const bar = el("sections"),
    sections = el("section-scope");
  bar.replaceChildren();
  sections.replaceChildren();
  el("section-picker").hidden = bar.hidden = state.page !== "agent";
  if (!bar.hidden) {
    const more = document.createElement("optgroup");
    more.label = "Advanced";
    for (const [s, label] of Object.entries(sectionLabels)) {
      if (s === advanced[0]) add(bar, "span", "Advanced", "sections-more");
      current(link(bar, label, href(state.agent, s)), s === state.section);
      option(advanced.includes(s) ? more : sections, s, label);
    }
    sections.append(more);
    sections.value = state.section;
    sections.onchange = () => {
      location.hash = href(state.agent, sections.value);
    };
  }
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
// Every page names a record in the same way. A turn is one reply and the actions in it.
function recordName(r) {
  if (r.kind === "turn") return "Turn " + r.turn;
  if (r.kind === "attempt") return "Turn " + r.turn + ", earlier attempt";
  return "Model call " + r.seq;
}
// These name what was asked for. A call can still fail, so none of them claims a result.
const deeds = {
  read_file: "Read file",
  write_file: "Write file",
  edit_file: "Edit file",
  list_dir: "List folder",
  run_command: "Run command",
  migrate: "Restart with new code",
  context: "Check context usage",
  compact: "Shorten the conversation",
  reset_context: "End this conversation",
  reset_workspace: "Erase the workspace",
  done: "End this life",
  reset: "Erase the workspace",
};
function deed(name) {
  const service = /^(diode|video)_(.+)$/.exec(name);
  if (service) return (service[1] === "diode" ? "Diode: " : "Video: ") + service[2];
  return Object.hasOwn(deeds, name) ? deeds[name] : name;
}
function actionLine(parent, action) {
  const line = add(parent, "p", "", "deed");
  add(line, "strong", deed(action.name));
  if (action.arg) add(line, "code", action.arg);
  if (action.self_edit) add(line, "span", "changes its own code", "tag");
}
const foundIn = {
  output: "Reply",
  reasoning: "Reasoning",
  summary: "Reasoning summary",
  call: "Action",
  input: "Result or message",
  prompt: "Request",
};
function matchLine(parent, match) {
  const line = add(parent, "p", "", "match");
  add(line, "strong", foundIn[match.field] || match.field);
  const [before, hit, after] = match.text;
  line.append(" " + before);
  add(line, "mark", hit);
  line.append(after);
}
function turnRow(box, r, agent, { q = {}, life = true } = {}) {
  const row = add(box, "article", "", "row");
  const line = add(row, "div", "", "rowline");
  const record = href(agent, "activity", { ...q, key: r.key });
  link(line, recordName(r), r.life == null ? record : href(agent, "read", { around: r.key }), "agent-link");
  if (life && r.life != null) add(line, "span", "Life " + r.life, "tag");
  if (r.stream && r.stream !== "core") add(line, "span", r.stream, "tag");
  add(line, "time", stamp(r.epoch));
  link(line, "Full record", record, "record-link");
  if (r.error) add(row, "p", "The request failed: " + r.error, "warn");
  const thought = r.reasoning_summary || r.reasoning;
  if (r.match) matchLine(row, r.match);
  else if (r.output) replyPreview(row, r.output, agent, { ...q, key: r.key });
  else if (thought) add(row, "p", excerpt(thought, 170), "thought");
  for (const action of r.actions || []) actionLine(row, action);
}
// Going back restores the place in the list. A page that was opened directly has no list behind it.
function backLink(parent, text, target) {
  const back = link(parent, text, target, "btn");
  back.onclick = (e) => {
    if (e.ctrlKey || e.metaKey || e.shiftKey || history.state?.from !== back.hash) return;
    e.preventDefault();
    history.back();
  };
}
function replyPreview(row, text, agent, query) {
  const long = text.length > 600 || text.split("\n", 14).length > 12;
  add(row, "p", long ? excerpt(text, 460) : text, "summary");
  if (long)
    link(
      row,
      "Read full reply",
      href(agent, "activity", { ...query, field: "output" }),
      "agent-link",
    );
}

function about(view) {
  const several = fleet.agents.length > 1;
  add(
    view,
    "p",
    several
      ? "Aurora is an experiment with " +
          number(fleet.agents.length) +
          " AI agents in one closed container. Each keeps its own files and can rewrite its own " +
          "program. Nobody gives them a task. This site is a read-only record of what they do."
      : "Aurora is an experiment with one AI agent. It runs in a closed container, keeps its own " +
          "files and can rewrite its own program. Nobody gives it a task. This site is a read-only " +
          "record of what it does.",
    "about",
  );
  meta(
    view,
    "A life is one conversation, from its first message until it ends. A turn is one reply and the actions in it.",
  ).classList.add("about-terms");
}
function overview(view, a, review, recent) {
  const s = a.stage || {},
    stats = s.stats || {};
  if (solo()) about(view);
  if (a.error) add(view, "p", a.error, "warn");
  if (!s.stats)
    empty(
      view,
      "This agent has no captured counts. The transcript and files may still be available.",
    );
  const top = solo() ? add(view, "div", "", "fleet-top") : null;
  if (top) frontPage(top, review);
  const summary = top ? add(top, "div", "", "solo-summary") : view;
  metrics(summary, [
    ["Life", number(stats.incarnation), "Current conversation"],
    [
      "Turns",
      number(stats.turns_this_life),
      stats.turns_this_life_exact ? "In this life" : "In recent records",
    ],
    ["Self-edits", number(stats.self_edits_this_life), "Changes to its own code"],
    ["Failed requests", number(stats.errors_this_life), "No answer from its model"],
  ]);
  const c = s.commentary || {},
    beat = c.play?.phrase,
    colour = c.colour?.text;
  if (s.story?.text || beat || colour) {
    const p = panel(summary, fleet.mode === "live" ? "Right now" : "When this was saved");
    if (colour) add(p, "p", colour);
    if (beat)
      meta(
        p,
        ["Last action: " + beat, stamp(c.play.epoch ?? stats.last_epoch), c.colour?.evidence]
          .filter(Boolean)
          .join(" · "),
      );
    if (s.story?.text) {
      add(p, "p", s.story.text);
      meta(p, [s.story.model, stamp(s.story.generated_at)].filter(Boolean).join(" · "));
    }
  }
  const p = panel(view, "Recent turns");
  const ways = add(p, "div", "", "tools");
  link(ways, "Read this life", href(a.agent, "read"), "btn");
  link(ways, "Search the full transcript", href(a.agent, "activity"));
  if (!recent) empty(p, "The transcript is being prepared. Try again in a moment.");
  else if (!recent.entries?.length) empty(p, "No turns are recorded yet.");
  for (const r of recent?.entries || []) turnRow(p, r, a.agent, { life: false });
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
  const { q = "", stream = "", before, at, since } = s.q;
  const data = await get(
    endpoint(s.agent, "activity", { q, stream, before, at, since, limit: 40 }),
    signal,
  );
  if (signal.aborted) return;
  if (at && !before && !data.has_earlier && data.entries.length === 1) {
    const key = data.entries[0].key;
    const selected = { ...s, q: { key, field: s.q.field } };
    history.replaceState(history.state, "", href(s.agent, "activity", selected.q));
    await inspect(view, selected, signal);
    return;
  }
  if (at || since) {
    const scope = add(view, "div", "", "tools");
    meta(scope, at ? "Recorded at " + stamp(at) : "Since " + stamp(Number(since)));
    link(scope, "Clear time filter", href(s.agent, "activity", { q, stream }));
  }
  const form = add(view, "form", "", "filters transcript-filters");
  const sl = add(form, "label", "Stream");
  sl.hidden = solo();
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
  inp.setAttribute("aria-label", "Search transcript");
  inp.maxLength = 200;
  inp.value = q;
  inp.placeholder = "Text or tool name";
  add(form, "button", "Search").type = "submit";
  form.onsubmit = (e) => {
    e.preventDefault();
    location.hash = href(s.agent, "activity", { q: inp.value.trim(), stream: select.value, since });
  };
  select.onchange = () => form.requestSubmit();
  const box = panel(view, q ? "Turns that match" : "Turns, newest first");
  if (!data.entries?.length) {
    empty(
      box,
      at
        ? "Nothing is indexed at this time yet. Recent activity can take a moment to appear."
        : "No matching turns.",
    );
    if (at) button(box, "Check again", () => refresh());
  } else if (at) meta(box, "Several records share this time. Select one to read it.");
  for (const r of data.entries || []) turnRow(box, r, s.agent, { q: s.q });
  const nav = add(box, "div", "", "tools");
  if (before) localLink(nav, s, "Newest matching", { q, stream, at, since });
  if (data.has_earlier && data.entries?.length)
    localLink(nav, s, "Older", { q, stream, at, since, before: data.entries.at(-1).seq });
}
async function inspect(view, s, signal) {
  const { key, field, page, call, compare } = s.q;
  const without = { ...s.q };
  for (const k of ["key", "field", "page", "call", "compare"]) delete without[k];
  backLink(
    add(view, "div", "", "tools"),
    s.section === "history" ? "Back to the lives" : "Back to the transcript",
    href(s.agent, s.section, without),
  );
  const req = (path, q = {}) => get(endpoint(s.agent, path, { key, ...q }), signal);
  const [entry, preview] = await Promise.all([req("entry"), req("preview")]);
  const settled = entry.kind === "loop" && entry.attempt_count != null;
  const kind = !settled ? entry.kind : entry.attempt === entry.attempt_count ? "turn" : "attempt";
  const place = entry.life ? "Life " + entry.life_ordinal + " · " : "";
  const p = panel(view, "Full record · " + place + recordName({ ...entry, kind }));
  const adjacent = add(p, "div", "", "tools");
  if (entry.life) link(adjacent, "Read in context", href(s.agent, "read", { around: entry.key }), "btn");
  for (const [label, name] of [
    ["Previous record", "earlier"],
    ["Next record", "later"],
  ]) {
    if (entry[name]) link(adjacent, label, href(s.agent, "activity", { key: entry[name] }), "btn");
  }
  meta(
    p,
    [stamp(entry.epoch), entry.stream, entry.model, entry.outcome].filter(Boolean).join(" · "),
  );
  const tools = add(p, "div", "", "tools");
  const hasReply = !!preview.reply;
  for (const [name, id] of [
    ["Request", "request"],
    ...(hasReply ? [["Reply", "output"]] : []),
    ["Recorded JSON", "raw"],
  ])
    localLink(tools, s, name, { ...without, key, field: id });
  link(tools, "Download record", endpoint(s.agent, "raw", { key }), "btn").download =
    "record.json";
  if (field === "output" && !hasReply) {
    const b = panel(view, "Field · output");
    add(
      b,
      "p",
      entry.actions?.length
        ? "The model only called tools here and wrote no reply."
        : "No reply was recorded here.",
    );
  } else if (field) {
    const f = await req("field", { field, page });
    const b = panel(view, "Field · " + field);
    if (field === "output") add(b, "p", f.text || "(empty)", "reply-text");
    else add(b, "pre", f.text || "(empty)");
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
  if (preview.reply?.text && field !== "output") {
    summary(p, "Reply", preview.reply.text);
    if (preview.reply.lines_shown < preview.reply.lines_total || preview.reply.text.endsWith("…"))
      localLink(p, s, "Read full reply", { ...without, key, field: "output" }, "agent-link");
  }
  if (preview.reasoning?.text) {
    note(p, "Recorded reasoning", preview.reasoning.text).open = true;
    localLink(p, s, "Read full reasoning", { ...without, key, field: "reasoning" }, "agent-link");
  }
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
      add(article, "h3", "Records without a life");
      meta(article, number(item.count) + " with no usable time");
    } else if (item.key) {
      const line = add(article, "div", "", "rowline");
      localLink(
        line,
        s,
        item.type === "turn"
          ? "Life " + item.life_ordinal + " · Turn " + item.turn
          : "Model call " + item.seq,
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
  const header = panel(view, life ? "Turns of this life" : "Lives");
  if (life) {
    const ways = add(header, "div", "", "tools");
    localLink(ways, s, "All lives", {});
    link(ways, "Read this life", href(s.agent, "read", { life, after: 0 }), "btn");
    const { rows, has_later, has_earlier } = await req("turns", { life, after, before, limit: 50 });
    const jump = add(header, "form", "", "filters");
    const lab = add(jump, "label", "Go to turn");
    const input = add(lab, "input");
    input.type = "number";
    input.min = "1";
    input.required = true;
    input.style.width = "7rem";
    add(jump, "button", "Find").type = "submit";
    jump.onsubmit = (e) => {
      e.preventDefault();
      location.hash = href(s.agent, "read", { life, turn: input.value });
    };
    const body = table(header, ["Turn", "Recorded action", "Time"]);
    for (const r of rows) {
      const c = cells(body, ["", r.label && deed(r.label), stamp(r.epoch)]);
      c[1].className = "wrap";
      link(c[0], recordName(r), href(s.agent, "read", { life, around: r.key }), "agent-link");
    }
    if (!rows.length) empty(header);
    const nav = add(header, "div", "", "tools");
    if (has_earlier && rows.length)
      localLink(nav, s, "Earlier turns", { life, before: rows[0].seq });
    if (has_later && rows.length)
      localLink(nav, s, "Later turns", { life, after: rows.at(-1).seq });
    return;
  }
  const [data, coverage] = await Promise.all([
    req("lives", { limit: 50, after: lifeAfter, before: lifeBefore, summaries: 1 }),
    req("coverage"),
  ]);
  meta(
    header,
    [
      number(data.total) + (data.total === 1 ? " life" : " lives"),
      coverage.with_summary && number(coverage.with_summary) + " with a summary",
      data.unplaced && number(data.unplaced) + " records without a life",
    ]
      .filter(Boolean)
      .join(" · "),
  );
  const tools = add(header, "div", "", "tools");
  localLink(tools, s, "Chronological record", { timeline: 1 });
  if (data.unplaced) localLink(tools, s, "See records without a life", { timeline: 1, unplaced: 1 });
  const form = add(header, "form", "", "filters");
  const lab = add(form, "label", "Find life");
  const input = add(lab, "input");
  input.type = "search";
  input.placeholder = "Number, date or text";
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
        number(l.self_edits) + " self-edits",
        number(l.errors) + " failed requests",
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
    option(select, r, !solo() && ["diode", "press", "sense", "video"].includes(r) ? r + " (shared)" : r);
  select.value = root;
  select.onchange = () => {
    location.hash = href(s.agent, "files", { root: select.value });
  };
  if (diff) {
    localLink(filters, s, "Back to folder", { root, path });
    if (!roots.includes("work")) {
      empty(box, "The workspace mirror is unavailable for comparison.");
      return;
    }
    try {
      const d = await req("diff");
      add(box, "pre", d.diff || "Source matches the stock copy.");
    } catch (err) {
      if (signal.aborted) return;
      empty(box, ["work_unavailable", "mirror_unavailable"].includes(err.code)
        ? "The workspace mirror is unavailable for comparison."
        : "The source comparison could not be loaded.");
    }
    return;
  }
  if (roots.includes("work"))
    localLink(filters, s, "Compare agent.py to stock", { root, path, diff: 1 });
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
    let f;
    try {
      f = await req("file", { root, path: file, tail });
    } catch (err) {
      if (err.status !== 404 || !["file_not_found", "path_not_found"].includes(err.code)) throw err;
      empty(box, "This file is unavailable.");
      localLink(box, s, "Back to folder", { root, path });
      return;
    }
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
  let f;
  try {
    f = await req("browse", { root, path });
  } catch (err) {
    if (err.status !== 404 || !["directory_not_found", "path_not_found"].includes(err.code)) throw err;
    empty(box, "This folder is unavailable. Choose another directory or use the path above.");
    return;
  }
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
  meta(box, "Diode and video requests, and tool calls whose arguments name an infrastructure path.");
  const data = await get(
    endpoint(s.agent, "activity", { infrastructure: "1", before: s.q.before, limit: 40 }),
    signal,
  );
  for (const r of data.entries) turnRow(box, r, s.agent);
  if (!data.entries.length) empty(box, "No matching tool calls in this window.");
  if (data.has_earlier) localLink(box, s, "Older", { before: data.entries.at(-1).seq });
  const nav = add(box, "div", "", "tools");
  link(nav, solo() ? "View cameras" : "View shared cameras", "#cameras", "btn");
  link(nav, solo() ? "View outputs" : "View shared outputs", outputsLink(), "btn");
}
// Stage has two public request slots. Load one frame at a time so the other
// remains available for normal stage activity during a gallery refresh.
let frameQueue = Promise.resolve();
function updatePhoto(row, feed) {
  const caption = row.querySelector(".frame-time") || add(row, "p", "", "meta frame-time");
  const change = row.querySelector(".change-time") || add(row, "span", "", "change-time");
  change.textContent = feed.lively ? "Last change · " + stamp(feed.lively) : "No change recorded";
  caption.textContent = feed.captured_epoch
    ? "Frame · " + stamp(feed.captured_epoch)
    : "No frame captured.";
  if (!feed.url || !/^\/api\/(?:agent\/\d+\/media\?|cameras\/\d+\/\d+\.jpg$)/.test(feed.url)) {
    row.querySelector("img")?.remove();
    return;
  }
  const im = row.querySelector("img") || add(row, "img", "", "media-item");
  if (im.dataset.capture === String(feed.captured_epoch) && !im.hidden) return;
  im.alt = feed.title || "Latest frame from feed " + feed.feed;
  im.onerror = () => {
    im.hidden = true;
    caption.textContent = "Frame unavailable.";
  };
  im.hidden = false;
  im.dataset.capture = String(feed.captured_epoch);
  im.dataset.pending = feed.url;
}

function loadFrames(view) {
  for (const im of view.querySelectorAll(".camera-grid img[data-pending]")) {
    const { capture, pending } = im.dataset;
    delete im.dataset.pending;
    frameQueue = frameQueue.then(async () => {
      if (!im.isConnected || im.dataset.capture !== capture) return;
      im.src = pending;
      try {
        await im.decode();
      } catch {
        /* onerror supplies the failure state. */
      }
    });
  }
}

function cameraRows(grid, feeds) {
  const existing = new Map([...grid.children].map((row) => [row.dataset.camera, row]));
  for (const f of feeds) {
    let row = existing.get(String(f.feed));
    if (!row) {
      row = add(grid, "article", "", "article");
      row.dataset.camera = f.feed;
      add(row, "h3", f.title || "Feed " + f.feed);
      if (f.credit && f.source?.startsWith("https://")) link(row, f.credit, f.source);
      if (f.license_url?.startsWith("https://")) link(row, "Usage terms", f.license_url);
    }
    updatePhoto(row, f);
    existing.delete(String(f.feed));
  }
  for (const old of existing.values()) old.remove();
}

function cameraPanel(view, data, full = false) {
  const box = panel(view, full ? "All camera feeds" : "Recently lively cameras");
  const feeds = data?.feeds || [];
  const lively = feeds
    .filter((f) => f.url && f.captured_epoch && f.lively)
    .sort((a, b) => b.lively - a.lively || b.captured_epoch - a.captured_epoch);
  const visible = full ? feeds : lively.slice(0, 3);
  if (!full)
    link(
      box,
      feeds.length ? "View all " + feeds.length + " cameras →" : "Open cameras →",
      "#cameras",
      "panel-link",
    );
  if (!data) {
    empty(box, "Camera status unavailable.");
    return;
  }
  if (data.preview) meta(box, "Independent live preview during a paused experiment.");
  if (!full && !visible.length) {
    empty(box, "No scene changes recorded yet.");
    return;
  }
  const grid = add(box, "div", "", "camera-grid");
  if (!full) grid.classList.add("featured");
  const noFrames = full ? empty(box, "No sensor frames were captured.") : null;
  const details = meta(box, "Changes are flagged by the liveliness sensor. Frames retain publisher overlays.");
  function update(rows) {
    cameraRows(grid, rows);
    details.hidden = !rows.length;
    if (noFrames) noFrames.hidden = !!rows.length;
  }
  update(visible);
  return { grid, update };
}

async function cameraView(view, source, signal) {
  const [data, roots] = await Promise.all([
    get("/api/cameras", signal),
    source ? get(endpoint(source.agent, "roots"), signal).catch(() => null) : null,
  ]);
  const { grid, update } = cameraPanel(view, data, true);
  const nav = add(view, "div", "", "tools");
  for (const root of ["sense", "video"])
    if (roots?.roots?.includes(root))
      link(nav, "Browse " + root + " files", href(source.agent, "files", { root }), "btn");
  if (data.preview || fleet.mode === "live") {
    const poll = async () => {
      if (signal.aborted || !grid.isConnected) return;
      try {
        if (!document.hidden) {
          const current = await get("/api/cameras", signal);
          if (!signal.aborted) {
            update(current.feeds);
            loadFrames(grid);
            el("notice").textContent = "";
          }
        }
      } catch {
        if (!signal.aborted)
          el("notice").textContent = "Camera update unavailable. Showing the last frames.";
      }
      if (!signal.aborted) setTimeout(poll, 60000);
    };
    setTimeout(poll, 60000);
  }
}
async function pressEditions(agent, signal) {
  const folder = { root: "press", path: "" };
  const { entries } = await get(endpoint(agent, "browse", folder), signal);
  const latest = entries
    .filter((e) => !e.is_dir && /\.(txt|md|png|jpe?g|gif|webp)$/i.test(e.name))
    .sort((a, b) => b.mtime - a.mtime)
    .slice(0, 6);
  return Promise.all(
    latest.map(async (entry) => {
      const path = entry.name;
      const item = { ...entry, path, href: href(agent, "files", { ...folder, file: path }) };
      if (!/\.(txt|md)$/i.test(entry.name)) return { ...item, image: true };
      try {
        const file = await get(endpoint(agent, "file", { root: "press", path }), signal);
        if (!file.binary) {
          const text = file.content || "";
          item.preview = text.slice(0, 800) + (text.length > 800 || file.truncated ? "…" : "");
        }
      } catch {
        // A publication can disappear between the directory listing and the read.
      }
      return item;
    }),
  );
}
function sharedPress(view, agent, editions, full = false) {
  const box = panel(view, "Shared press");
  const folder = href(agent, "files", { root: "press" });
  box.classList.add("press");
  if (!editions?.length) box.classList.add("quiet");
  link(box, full ? "Browse files →" : "All publications →", full ? folder : "#press", "panel-link");
  if (!editions?.length) {
    empty(box, editions ? "No text or images published yet." : "Publications unavailable.");
    return;
  }
  const grid = add(box, "div", "", "press-grid");
  for (const item of editions.slice(0, full ? 6 : 3)) {
    const sheet = add(grid, "article");
    link(add(sheet, "h3"), item.name, item.href);
    meta(sheet, stamp(item.mtime) + " · " + bytes(item.size));
    if (item.image) mediaElement(link(sheet, "", item.href), agent, "press", item.path);
    else add(sheet, "p", item.preview ?? "Preview unavailable.");
  }
}
async function sharedMedia(view, s, signal, stage) {
  const full = s.page === "press";
  const [sensors, blog] = await Promise.allSettled([
    full ? null : get("/api/cameras", signal),
    get(endpoint(s.agent, "blog", { page: s.q.blogPage }), signal),
  ]);
  if (signal.aborted) return;
  if (!full) cameraPanel(view, sensors.value);
  if (!full) {
    const compact = add(view, "div", "", "shared-links");
    link(compact, "Shared diode, audio and blog →", "#press");
    if (stage?.diode?.outputs?.length)
      meta(compact, "Latest diode output · " + stamp(stage.diode.outputs[0].epoch));
    if (blog.value?.posts?.length)
      link(compact, "Latest post · " + blog.value.posts[0].title, "#press?blogPage=1");
    return;
  }
  const d = stage?.diode || {};
  const p = panel(view, solo() ? "Diode" : "Shared diode");
  meta(p, "Each request is a tool call in the record of the agent that made it.");
  const nav = add(p, "div", "", "tools");
  for (const a of fleet.agents)
    link(nav, solo() ? "Requests" : "Agent " + a.agent + " requests", href(a.agent, "media"), "btn");
  for (const path of ["published", "spoken", "blog"])
    link(
      nav,
      path.charAt(0).toUpperCase() + path.slice(1),
      href(s.agent, "files", { root: "diode", path }),
      "btn",
    );
  // Older runs saved results as files that did not identify the requester.
  const body = d.outputs?.length && table(p, ["Command", "Argument", "Time"]);
  for (const o of d.outputs || []) {
    const c = cells(body, ["", o.argument || "—", stamp(o.epoch)]);
    c[1].className = "wrap";
    link(
      c[0],
      o.command || o.name,
      href(s.agent, "files", { root: "diode", path: "output", file: "output/" + o.name }),
    );
  }
  if (d.published?.length) {
    const b = panel(view, solo() ? "Publications" : "Shared publications");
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
    const b = panel(view, solo() ? "Audio" : "Shared audio");
    for (const o of d.spoken) {
      add(b, "p", o.text || o.name);
      mediaElement(b, s.agent, "diode", "spoken/" + o.name);
    }
  }
  const b = panel(view, solo() ? "Blog" : "Shared blog");
  if (blog.status !== "fulfilled")
    empty(b, blog.reason?.code === "publication_disabled"
      ? "Blog publishing is disabled for this agent."
      : "The blog is unavailable.");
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
    if (result.page > 1) link(paging, "Previous posts", outputsLink() + "?blogPage=" + (result.page - 1));
    if (result.page < result.pages)
      link(paging, "More posts", outputsLink() + "?blogPage=" + (result.page + 1));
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
  meta(p, "Tokens per 30 seconds · agent scale");
  spark(p, pulse.buckets);
  const b = table(p, ["Stream", "Requests / h", "Tokens / h", "Failed / h", "In flight"]);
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
  let usage;
  let cacheMessage = "Cache usage measurements are unavailable.";
  try {
    usage = (await req("recent")).cache;
    if (usage?.measured === 0) cacheMessage = "No indexed core requests with cache usage.";
  } catch (err) {
    if (err.code === "indexing") cacheMessage = err.message;
  }
  if (signal.aborted) return;
  const cache = panel(view, "Prompt cache");
  if (usage?.measured) {
    metrics(cache, [
      ["Cached share", cacheRate(usage), "Indexed core requests"],
      ["Input tokens", number(usage.prompt)],
      ["Cached tokens", number(usage.cached)],
      ["Uncached tokens", number(usage.prompt - usage.cached)],
    ]);
    meta(
      cache,
      number(usage.measured) +
        " core requests with usage · " +
        number(usage.missing) +
        " missing or invalid · Cached share uses total cached input divided by total measured input.",
    );
  } else empty(cache, cacheMessage);
  const code = panel(view, "Source changes");
  if (stage.code?.available)
    meta(
      code,
      "agent.py · +" +
        number(stage.code.added) +
        " / −" +
        number(stage.code.removed) +
        " lines compared with the original",
    );
  if (stage.code?.available) link(code, "Open source diff", href(s.agent, "files", { diff: 1 }));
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
  const [vols, streams, past] = await Promise.allSettled([
    req("diag/volumes"),
    solo() ? null : req("diag/streams"),
    req(fleet.mode === "live" ? "lineage" : "lives", { limit: 100 }),
  ]);
  if (signal.aborted) return;
  const allLives =
    past.status === "fulfilled"
      ? (past.value.lives || []).map((l) => ({
          ...l,
          current: l.current ?? l.open,
          edits: l.edits ?? l.self_edits,
          began_epoch: l.began_epoch ?? l.first_epoch,
        }))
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
    const body = table(lives, ["Life", "Duration", "Turns", "Self-edits", "Ending"]);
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
          secs == null ? "—" : duration(secs),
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
  if (solo()) return;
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
    el("updates").contains(document.activeElement) ||
    !!view.querySelector("details[open]") ||
    window.getSelection()?.isCollapsed === false ||
    window.scrollY > 100
  );
}

function canFollow(state) {
  return state.page === "fleet" || (state.page === "agent" && state.section === "overview");
}

function status(text) {
  if (el("status").textContent !== text) el("status").textContent = text;
}

function showReading() {
  if (!fleet || fleet.mode !== "live" || !canFollow(localState()) || el("notice").textContent)
    return;
  const held = reading(el("view"));
  status(held ? "Reading" : "Live");
  const updates = el("updates");
  if (held && !updates.children.length)
    button(updates, "Refresh", () => {
      window.scrollTo(0, 0);
      refresh();
    });
  else if (!held && updates.children.length) updates.replaceChildren();
}

function watchEdition(issue, signal) {
  const newest = issue.editions?.at(-1);
  const poll = async () => {
    if (signal.aborted) return;
    try {
      if (!document.hidden) {
        const current = await get("/api/review", signal);
        if (signal.aborted) return;
        el("notice").textContent = "";
        if (current.report && !issue.report) {
          refresh();
          return;
        }
        if (current.report?.cutoff > issue.report?.cutoff && current.selected !== newest) {
          const updates = el("updates");
          const target = issueLink(current.selected);
          if (updates.firstChild?.hash !== target) {
            updates.replaceChildren();
            link(updates, "New edition →", target);
            const label = el("issue-state");
            if (label) label.textContent = "Archive edition";
            const schedule = el("issue-schedule");
            if (schedule) schedule.textContent = "A newer edition is available above.";
          }
        }
      }
    } catch {
      if (!signal.aborted)
        el("notice").textContent =
          "Could not check for a new edition. The displayed issue is saved.";
    }
    if (!signal.aborted) timer = setTimeout(poll, 60000);
  };
  timer = setTimeout(poll, 60000);
}

function missingView(view) {
  empty(view, "There is no page at this address. The link may be incomplete or mistyped.");
  const ways = add(view, "div", "", "tools");
  link(ways, solo() ? "Agent overview" : "Fleet overview", homeLink(), "btn");
  link(ways, "The Astra Review", "#review");
}

// The browser cannot restore a position itself, because each page is filled in after it opens.
// The position is kept with the history entry, so Back, Forward and Reload return to it.
history.scrollRestoration = "manual";
let returnTo = history.state?.y ?? null,
  placeTimer = null;
function keepPlace() {
  clearTimeout(placeTimer);
  if (el("view").getAttribute("aria-busy") === "true") return;
  history.replaceState({ ...history.state, y: Math.round(window.scrollY) }, "");
}

async function agentView(content, s, data, signal) {
  const a = data.agents.find((r) => r.agent === s.agent);
  if (!a) throw new Error("This agent is outside the captured run.");
  switch (s.section) {
    case "overview": {
      const [review, recent] = await Promise.all([
        solo() ? get("/api/review", signal).catch(() => null) : null,
        get(endpoint(a.agent, "activity", { stream: "core", limit: 12 }), signal).catch(() => null),
      ]);
      overview(content, a, review, recent);
      break;
    }
    case "read":
      await readingView(content, s, signal);
      break;
    case "activity":
      await activity(content, s, signal);
      break;
    case "history":
      await historyView(content, s, signal);
      break;
    case "files":
      await files(content, s, signal);
      break;
    case "media":
      await mediaView(content, s, signal);
      break;
    case "telemetry":
      await telemetry(content, s, signal, a.stage || {});
      break;
  }
  return a;
}

async function refresh(background = false) {
  clearTimeout(timer);
  controller?.abort();
  const own = new AbortController();
  const { signal } = own;
  controller = own;
  let s = localState();
  const view = el("view");
  view.setAttribute("aria-busy", "true");
  if (!background) {
    document.body.dataset.page = s.page;
    document.body.dataset.section = s.page === "agent" ? s.section : "";
    el("notice").textContent = "";
    el("updates").replaceChildren();
    el("editions").hidden = true;
    status("Loading");
    view.replaceChildren();
    add(view, "p", "Reading records…", "load");
  }
  try {
    const next = fleet?.mode === "paused" ? fleet : await get("/api/fleet", signal);
    if (signal.aborted || (background && reading(view))) return;
    const previous = fleet;
    fleet = next;
    s = localState();
    document.body.dataset.page = s.page;
    document.body.dataset.section = s.page === "agent" ? s.section : "";
    const content = document.createDocumentFragment();
    const source = fleet.agents.find((a) => a.stage?.stats) || fleet.agents[0];
    let selected = null,
      issue = null,
      resident = "";
    if (s.page === "fleet") await fleetView(content, s, signal);
    if (s.page === "missing") missingView(content);
    if (s.page === "review") {
      issue = await get("/api/review" + params({ edition: s.q.edition }), signal);
      if (solo()) issue.earlier = await earlierDispatches(issue, signal);
    }
    if (s.page === "residents") resident = await residentsView(content, s, signal);
    if (s.page === "agent") selected = await agentView(content, s, next, signal);
    if (s.page === "cameras") await cameraView(content, source, signal);
    if (s.page === "press" && source) {
      if (!solo()) {
        const items = await pressEditions(source.agent, signal).catch(() => null);
        sharedPress(content, source.agent, items, true);
      }
      await sharedMedia(content, { ...s, agent: source.agent }, signal, source.stage);
    }
    if (signal.aborted) return;
    if (background && reading(view)) {
      fleet = previous;
      return;
    }
    el("notice").textContent = "";
    names(s);
    if (s.page === "review") {
      if (issue.selected && !s.q.edition)
        history.replaceState(history.state, "", issueLink(issue.selected));
      reviewView(content, issue);
    } else if (resident) intro("Experiment", resident, "");
    else if (selected)
      intro(
        solo() ? "Solo episode" : identity(selected),
        sectionLabels[s.section],
        [modelLabel(selected), capture()].filter(Boolean).join(" · "),
      );
    else
      intro(
        "Experiment",
        {
          fleet: "Fleet overview",
          cameras: "Cameras",
          press: solo() ? "Outputs" : "Shared press",
          missing: "Page not found",
        }[s.page],
        s.page === "missing" ? "" : capture(),
      );
    view.replaceChildren(content);
    if (returnTo != null) window.scrollTo(0, returnTo);
    returnTo = null;
    loadFrames(view);
    if (s.page === "fleet") rememberVisit();
    if (fleet.mode === "live") {
      if (issue) {
        status(issue.report ? "Saved edition" : "Waiting");
        watchEdition(issue, signal);
      } else if (canFollow(s)) showReading();
      else {
        status(s.page === "cameras" ? "Camera feed" : "Reading");
        button(el("updates"), "Refresh", () => refresh());
      }
    } else status(fleet.mode === "paused" ? "Paused" : "Snapshot");
  } catch (err) {
    if (signal.aborted) return;
    status("Unavailable");
    el("notice").textContent =
      err instanceof TypeError
        ? "Unable to reach the observer. Check the connection and try again."
        : err.message || "Unable to read experiment records.";
    if (!background) {
      intro("Experiment", "Records unavailable", "");
      view.replaceChildren();
      const actions = add(view, "div", "", "tools");
      button(actions, "Try again", () => refresh());
      if (s.page === "review" && s.q.edition) link(actions, "Latest edition", "#review");
      link(actions, solo() ? "Agent overview" : "Fleet overview", homeLink());
    }
  } finally {
    if (!signal.aborted) {
      view.setAttribute("aria-busy", "false");
      if (fleet?.mode === "live" && canFollow(s)) {
        const poll = () => {
          if (signal.aborted) return;
          if (reading(view)) {
            timer = setTimeout(poll, 5000);
            return;
          }
          refresh(true);
        };
        timer = setTimeout(poll, 20000);
      }
    }
  }
}
for (const event of [
  "scroll",
  "focusin",
  "focusout",
  "selectionchange",
  "visibilitychange",
  "toggle",
])
  document.addEventListener(event, () => requestAnimationFrame(showReading), {
    passive: true,
    capture: true,
  });
window.addEventListener(
  "scroll",
  () => {
    clearTimeout(placeTimer);
    const page = location.hash;
    placeTimer = setTimeout(() => page === location.hash && keepPlace(), 150);
  },
  { passive: true },
);
document.addEventListener("click", (e) => e.target.closest?.("a") && keepPlace(), { capture: true });
window.addEventListener("pagehide", keepPlace);
window.addEventListener("hashchange", (e) => {
  clearTimeout(placeTimer);
  returnTo = history.state?.y ?? null;
  if (!history.state) history.replaceState({ from: new URL(e.oldURL).hash }, "");
  if (returnTo == null) window.scrollTo(0, 0);
  refresh();
});
refresh();
