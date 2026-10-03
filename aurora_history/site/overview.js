/* Overview: the host's life summaries in chronological order, read in pages of 20
   around the current life under the coverage line, and the Turns/Overview mode tabs.
   Scrolling Overview never changes the current life; a life chosen here becomes the
   current life, and Turns moves to it only when Turns is shown again. */
import { $, button, clip, count, duration, el, ending, esc, lifeName, plural, span, stamp, stream } from "./dom.js";
import { aborted, api, query, replaceUrl, S } from "./app.js";
import {
  ACTIVITY,
  focusHeading,
  goTo,
  ITEM,
  ordinalOf,
  relabelCites,
  rememberLife,
  renderCite,
  renderLedger,
  renderSummary,
} from "./stream.js";
import { flash, updateHeader } from "./header.js";
import { resumeLife } from "./navigator.js";
import { closePreview } from "./preview.js";
// ---------------------------------------------------------------- constants
export const OV_PAGE = 20;
const TURN_ROWS = 200;
const panel = $("overview");
const reader = $("reader");
const tabs = [$("tab-turns"), $("tab-ov")];

function fresh() {
  return {
    started: false,
    rows: [],
    hasEarlier: false,
    hasLater: false,
    loading: { before: false, after: false, first: false },
    failed: { before: false, after: false, first: false },
    coverage: null,
    coverageFailed: false,
    life: null, // the current life as chosen in Overview
    labelled: new Set(), // lives whose turn numbers have been read for citation labels
  };
}

export function ovState() {
  if (!S.ov) S.ov = fresh();
  return S.ov;
}

export function resetOverview() {
  S.ov = fresh();
  panel.replaceChildren();
}

export function currentLife() {
  const st = ovState();
  return st.life || (S.pos && S.pos.life) || null;
}

// ---------------------------------------------------------------- view switching
/* Show Turns or Overview. Changing the view keeps the current life and position; when
   Turns returns after a life was chosen in Overview, it opens that life's remembered
   position. Focus stays where it is. */
export function showView(view, opts) {
  const options = opts || {};
  const want = view === "overview" ? "overview" : "turns";
  const st = ovState();
  if (S.view === want) {
    if (want === "overview") loadOverview();
    return;
  }
  S.view = want;
  const on = want === "overview";
  closePreview();
  reader.classList.toggle("ov", on);
  panel.hidden = !on;
  stream.inert = on;
  tabs.forEach((tab, i) => {
    const selected = (i === 1) === on;
    tab.setAttribute("aria-selected", String(selected));
    tab.tabIndex = selected ? 0 : -1;
  });
  if (on) {
    st.life = S.pos && S.pos.life ? S.pos.life : st.life;
    markCurrent();
    loadOverview();
  } else if (options.reposition !== false && st.life && S.pos && st.life !== S.pos.life) {
    resumeLife(st.life, { focus: false });
  }
  updateHeader();
  if (options.url !== false) replaceUrl();
}

tabs[0].addEventListener("click", () => showView("turns"));
tabs[1].addEventListener("click", () => showView("overview"));
/* Manual activation: arrows, Home and End move focus between the tabs; Enter or Space
   activates the focused one. */
$("tabs").addEventListener("keydown", (event) => {
  const i = tabs.indexOf(event.target);
  if (i < 0 || event.altKey || event.ctrlKey || event.metaKey) return;
  let next = null;
  if (event.key === "ArrowRight" || event.key === "ArrowLeft") next = tabs[1 - i];
  else if (event.key === "Home") next = tabs[0];
  else if (event.key === "End") next = tabs[1];
  if (!next) return;
  event.preventDefault();
  next.focus();
});

// ---------------------------------------------------------------- header
/* In Overview the reader header names the host, not a turn. */
export function overviewCrumb(crumb) {
  crumb.append(el("span", null, `Host ${S.host}`), el("span", "sep", "›"), el("span", null, "Overview"));
  crumb.append(el("small", null, "Life summaries · oldest first"));
  updateReadButton();
}

function currentTurn(life) {
  if (S.pos && S.pos.life === life) {
    if (S.pos.type !== "turn") return null;
    const item = ITEM.get(S.pos.el);
    return item ? item.turn : null;
  }
  const memory = S.lifeMemory.get(life);
  if (!memory || memory.type !== "turn") return null;
  const at = S.turnOf.get(memory.attempt || memory.key);
  return at ? at.turn : null;
}

export function updateReadButton() {
  const read = $("ov-read");
  const life = currentLife();
  read.disabled = !life;
  $("ov-locate").disabled = !life;
  if (!life) {
    read.textContent = "Read current turn";
    return;
  }
  const turn = currentTurn(life);
  read.textContent = `Read current turn · ${lifeName(ordinalOf(life))}${turn == null ? "" : ` / Turn ${turn}`}`;
}

function readCurrent() {
  const life = currentLife();
  const moved = life && S.pos && life !== S.pos.life;
  showView("turns", { reposition: false });
  if (moved) resumeLife(life, {});
  else if (S.pos && S.pos.el && S.pos.el.isConnected) focusHeading(S.pos.el);
}

$("ov-read").addEventListener("click", readCurrent);
$("ov-locate").addEventListener("click", () => locate(currentLife(), { focus: true }));

// ---------------------------------------------------------------- loading
function skeleton() {
  panel.replaceChildren();
  const coverage = el("div", "ov-meta num");
  coverage.id = "ov-cov";
  coverage.setAttribute("role", "status");
  coverage.setAttribute("aria-live", "polite");
  const head = el("div", "ov-head");
  const h = el("h3", null, "Life summaries");
  h.id = "ov-title";
  h.tabIndex = -1;
  head.append(h, el("span", "dim", "oldest first"));
  const before = el("div", "ov-edge");
  before.id = "ov-before";
  const cards = el("div", "ov-cards");
  cards.id = "ov-cards";
  const after = el("div", "ov-edge");
  after.id = "ov-after";
  panel.append(coverage, head, before, cards, after);
}

export function loadOverview() {
  const st = ovState();
  if (st.started || S.host == null) return;
  st.started = true;
  skeleton();
  loadCoverage();
  const life = currentLife();
  loadPage(life ? { around: life } : { start: 1 }, "first");
}

async function loadCoverage() {
  const st = ovState();
  const gen = S.gen;
  st.coverageFailed = false;
  renderCoverage();
  try {
    const res = await api(query("/api/coverage", { host: S.host, rev: S.rev }), { channel: "ov-coverage" });
    if (gen !== S.gen || st !== S.ov) return;
    st.coverage = res;
  } catch (err) {
    if (aborted(err) || gen !== S.gen || st !== S.ov) return;
    st.coverageFailed = true;
  }
  renderCoverage();
}

/* The coverage line counts ended lives with usable summaries; partial and older are
   qualifiers of that count, and lives with no indexed entries are counted apart. */
function renderCoverage() {
  const box = $("ov-cov");
  if (!box) return;
  const st = ovState();
  box.replaceChildren();
  if (st.coverageFailed) {
    box.append(el("span", "fault", "Summary coverage unavailable"), button("linkish", "Retry loading", loadCoverage));
    return;
  }
  const c = st.coverage;
  if (!c) {
    box.append("Loading summary coverage");
    return;
  }
  if (c.worker === "off") {
    box.append(el("b", null, "Summaries are off; recorded turns are available."));
    if (!c.with_summary) box.append(el("span", null, "The summary worker is enabled by the operator."));
  }
  if (c.worker !== "off" || c.with_summary) {
    box.append(el("b", null, `${count(c.with_summary)} of ${count(c.ended)} ended lives have summaries`));
    box.append(el("span", null, `· ${count(c.partial)} partial`));
    box.append(el("span", null, `· ${plural(c.older, "older snapshot", "older snapshots")}`));
    box.append(el("span", null, `· ${plural(c.no_entries, "life with no indexed entries", "lives with no indexed entries")}`));
    if (c.unplaced) box.append(el("span", null, `· ${plural(c.unplaced, "unplaced entry", "unplaced entries")}, in no life`));
    if (c.worker === "off") box.append(el("span", null, "· generation: Worker off"));
  }
}

/* One page of life rows with their summaries: the first page around the current life,
   then earlier or later pages at the loaded edges. A failed page keeps what is loaded
   and puts Retry loading at that edge. */
async function loadPage(params, how) {
  const st = ovState();
  const gen = S.gen;
  st.loading[how] = true;
  st.failed[how] = false;
  renderEdges();
  let res;
  try {
    res = await api(
      query("/api/lives", { host: S.host, rev: S.rev, summaries: 1, limit: OV_PAGE, ...params }),
      { channel: `ov-${how}` },
    );
  } catch (err) {
    if (aborted(err) || gen !== S.gen || st !== S.ov) return false;
    st.loading[how] = false;
    st.failed[how] = true;
    renderEdges();
    return false;
  }
  if (gen !== S.gen || st !== S.ov) return false;
  st.loading[how] = false;
  for (const row of res.lives) rememberLife(row);
  const cards = $("ov-cards");
  const nodes = document.createDocumentFragment();
  for (const life of res.lives) nodes.append(renderCard(life));
  if (how === "first") {
    st.rows = res.lives;
    st.hasEarlier = res.has_earlier;
    st.hasLater = res.has_later;
    cards.replaceChildren(nodes);
  } else if (how === "before") {
    st.rows = res.lives.concat(st.rows);
    st.hasEarlier = res.has_earlier;
    const height = panel.scrollHeight;
    cards.prepend(nodes);
    panel.scrollTop += panel.scrollHeight - height;
  } else {
    st.rows = st.rows.concat(res.lives);
    st.hasLater = res.has_later;
    cards.append(nodes);
  }
  renderEdges();
  updateReadButton();
  if (how === "first") locate(currentLife(), { focus: false, load: false });
  labelCitations(res.lives);
  checkEdges();
  return true;
}

function loadEdge(dir) {
  const st = ovState();
  if (!st.rows.length || st.loading[dir]) return;
  if (dir === "before") loadPage({ before: st.rows[0].ix }, "before");
  else loadPage({ after: st.rows[st.rows.length - 1].ix }, "after");
}

function renderEdges() {
  const st = ovState();
  for (const dir of ["before", "after"]) {
    const node = $(`ov-${dir}`);
    if (!node) continue;
    node.replaceChildren();
    node.className = "ov-edge";
    const has = dir === "before" ? st.hasEarlier : st.hasLater;
    if (st.loading[dir]) {
      node.textContent = dir === "before" ? "Loading earlier lives" : "Loading later lives";
    } else if (st.failed[dir]) {
      node.classList.add("fault");
      node.append(dir === "before" ? "Couldn't load earlier summaries" : "Couldn't load later summaries", " · ");
      node.append(button("linkish", "Retry loading", () => loadEdge(dir)));
    } else if (has) {
      node.append(button("btn small", dir === "before" ? "Earlier lives" : "Later lives", () => loadEdge(dir)));
    } else if (st.rows.length) {
      node.classList.add("end");
      node.textContent = dir === "before" ? "Start of indexed history" : "End of indexed history";
    }
  }
  const cards = $("ov-cards");
  if (!cards) return;
  if (st.loading.first && !st.rows.length) cards.replaceChildren(el("p", "dim", "Loading life summaries"));
  else if (st.failed.first && !st.rows.length) {
    const line = el("p", "fault", "Couldn't load life summaries · ");
    line.append(button("linkish", "Retry loading", () => {
      const life = currentLife();
      loadPage(life ? { around: life } : { start: 1 }, "first");
    }));
    cards.replaceChildren(line);
  } else if (!st.loading.first && !st.rows.length) {
    cards.replaceChildren(el("p", "dim", "No lives are indexed"));
  }
}

/* Load the next page when the reader comes within one viewport of a loaded edge. */
function checkEdges() {
  const st = ovState();
  if (panel.hidden || !st.rows.length) return;
  const reach = panel.clientHeight;
  if (st.hasEarlier && !st.loading.before && !st.failed.before && panel.scrollTop < reach) loadEdge("before");
  const bottom = panel.scrollHeight - panel.scrollTop - panel.clientHeight;
  if (st.hasLater && !st.loading.after && !st.failed.after && bottom < reach) loadEdge("after");
}

let scrollFrame = 0;
panel.addEventListener(
  "scroll",
  () => {
    if (scrollFrame) return;
    scrollFrame = requestAnimationFrame(() => {
      scrollFrame = 0;
      checkEdges();
    });
  },
  { passive: true },
);

/* Citation chips name turns, which Overview learns from each summarised life's turn
   rows, read once per life in this workspace. */
async function labelCitations(lives) {
  const st = ovState();
  const gen = S.gen;
  for (const life of lives) {
    const version = life.summary && life.summary.version;
    if (!version || st.labelled.has(life.identity)) continue;
    const keys = version.paragraphs.flat().flatMap((s) => s.cites || []).filter((c) => c.type === "entry");
    if (!keys.some((c) => !S.turnOf.has(c.key))) continue;
    st.labelled.add(life.identity);
    try {
      const res = await api(query("/api/turns", { host: S.host, rev: S.rev, life: life.identity, limit: TURN_ROWS }));
      if (gen !== S.gen || st !== S.ov) return;
      for (const row of res.rows) {
        if (row.turn != null) S.turnOf.set(row.key, { ordinal: life.ordinal, turn: row.turn });
      }
    } catch (err) {
      if (gen !== S.gen || st !== S.ov) return;
    }
    const card = panel.querySelector(`.ov-life[data-life="${esc(life.identity)}"]`);
    if (card) relabelCites(card);
  }
}

// ---------------------------------------------------------------- cards
function cardFacts(life) {
  const parts = [];
  if (life.empty) parts.push("No indexed entries", span(life.began_epoch, life.ended_epoch));
  else parts.push(plural(life.turns, "turn", "turns"), span(life.first_epoch, life.last_epoch));
  parts.push(ending(life));
  return parts.join(" · ");
}

function renderCard(life) {
  const card = el("section", "ov-life");
  card.dataset.life = life.identity;
  const h = el("h3");
  h.tabIndex = -1;
  h.append(el("span", null, lifeName(life.ordinal)), el("span", "dim num", cardFacts(life)));
  if (life.inexact) h.append(el("span", "badge warn", "Boundaries inexact"));
  const current = el("span", "curtag", "Current life");
  h.append(current);
  card.append(h);
  const view = life.summary || { status: life.summary_status };
  if (view.status === "available" && view.version) card.append(summaryBox(view, life));
  else card.append(renderSummary(view, life));
  if (!life.empty) {
    const row = el("div", "row2 ov-actions");
    row.append(button("btn", "Read turns", () => readTurns(life.identity)));
    card.append(row);
  }
  markCard(card);
  return card;
}

function markCard(card) {
  const on = card.dataset.life === currentLife();
  card.classList.toggle("cur", on);
  card.querySelector(".curtag").hidden = !on;
}

function markCurrent() {
  for (const card of panel.querySelectorAll(".ov-life")) markCard(card);
  updateReadButton();
}

/* A restored history entry names its own position; Overview's current life follows it. */
export function followPosition() {
  if (S.pos && S.pos.life) ovState().life = S.pos.life;
  markCurrent();
}

function badges(head, view) {
  if (view.coverage === "all") head.append(el("span", "badge ok", "All indexed inputs"));
  else if (view.coverage === "partial") head.append(el("span", "badge warn", "Partial inputs"));
  else head.append(el("span", "badge old", "Coverage unavailable"));
  if (view.freshness === "current") head.append(el("span", "badge ok", "Current for selected snapshot"));
  else if (view.freshness === "older") head.append(el("span", "badge old", "Older snapshot"));
  else head.append(el("span", "badge old", "Freshness unavailable"));
  if (view.activity && view.activity !== "idle") {
    head.append(el("span", view.activity === "failed" ? "badge bad" : "badge old", ACTIVITY[view.activity] || view.activity));
  }
}

function metaLine(version) {
  const parts = [version.template];
  if (version.written_at != null) {
    let written = `written ${stamp(version.written_at)}`;
    if (version.life_ended_at != null && version.written_at >= version.life_ended_at) {
      written += `, ${duration(version.written_at - version.life_ended_at)} after the life ended`;
    }
    parts.push(written);
  }
  if (version.model) parts.push(`model ${version.model}`);
  return parts.join(" · ");
}

function cite(c, life) {
  const node = renderCite(c, life);
  if (c.partial) node.dataset.partial = "1";
  return node;
}

function summaryBox(view, life) {
  const version = view.version;
  const box = el("div", "ai");
  const head = el("div", "ai-h");
  head.append(el("span", "ailabel", "AI summary"));
  badges(head, view);
  box.append(head, el("div", "ov-metaline num", metaLine(version)));
  const prose = el("div", "prose");
  (version.paragraphs || []).forEach((paragraph, pi) => {
    const p = el("p");
    paragraph.forEach((sentence, si) => {
      if (si) p.append(" ");
      p.append(pi === 1 && si === 0 ? el("span", "acc", sentence.text) : document.createTextNode(sentence.text));
      for (const c of sentence.cites || []) p.append(cite(c, life));
    });
    prose.append(p);
  });
  box.append(prose, detailsBox(view, life));
  return box;
}

/* The summary's sources: each entry and tombstone it cites, once, in order. */
function sources(version) {
  const seen = new Set();
  const out = [];
  for (const sentence of (version.paragraphs || []).flat()) {
    for (const c of sentence.cites || []) {
      if (c.type === "ledger") continue;
      const id = c.type === "entry" ? `e:${c.key}` : `t:${c.label}`;
      if (seen.has(id)) continue;
      seen.add(id);
      out.push(c);
    }
  }
  return out;
}

function detailsBox(view, life) {
  const version = view.version;
  const box = el("details", "sumdetails");
  box.append(el("summary", null, "Summary details"));
  const facts = el("dl", "facts num");
  const fact = (name, value) => facts.append(el("dt", null, name), el("dd", null, value));
  fact("Version", version.id);
  fact("Template", version.template);
  fact("Model", version.model || "not recorded");
  fact("Written", stamp(version.written_at));
  fact("Life ended", stamp(version.life_ended_at));
  const coverage = { all: "All indexed inputs", partial: "Partial inputs" }[view.coverage];
  const freshness = { current: "Current for selected snapshot", older: "Older snapshot" }[view.freshness];
  fact("Source coverage", coverage || "Coverage unavailable");
  fact("Version freshness", freshness || "Freshness unavailable");
  fact("Generation", ACTIVITY[view.activity] || "Idle");
  if (view.job) {
    let job = `${view.job.state} · ${plural(view.job.attempts, "attempt", "attempts")}`;
    if (view.job.last_error) job += ` · ${clip(view.job.last_error, 200)}`;
    fact("Last job", job);
  }
  box.append(facts);
  const cited = sources(version);
  const head = el("h4", null, `Sources · ${count(cited.length)}`);
  const list = el("ul", "num sources");
  for (const c of cited) {
    const li = el("li");
    li.append(cite({ ...c, partial: false }, life));
    if (c.type === "tombstone") li.append(` ${c.label}`);
    if (c.partial) li.append(" ", el("span", "badge warn", "Partly read"));
    list.append(li);
  }
  box.append(head, list);
  if (version.ledger) box.append(renderLedger(version.ledger, life));
  return box;
}

// ---------------------------------------------------------------- locating and citations
/* Scroll Overview to a life's summary, loading its page when it is not loaded. It never
   changes the current life or the Turns position. */
export async function locate(identity, opts) {
  if (!identity) return;
  const options = opts || {};
  let card = panel.querySelector(`.ov-life[data-life="${esc(identity)}"]`);
  if (!card && options.load !== false) {
    await loadPage({ around: identity }, "first");
    card = panel.querySelector(`.ov-life[data-life="${esc(identity)}"]`);
  }
  if (!card) return;
  // Clear of the sticky coverage line, so the located heading is never hidden under it.
  const sticky = $("ov-cov") ? $("ov-cov").offsetHeight : 0;
  panel.scrollTop += card.getBoundingClientRect().top - panel.getBoundingClientRect().top - sticky - 12;
  if (options.focus) card.querySelector("h3").focus({ preventScroll: true });
}

/* A life chosen in the navigator while Overview is shown: it becomes the current life and
   its summary is located; focus stays on the navigator row. */
export function selectLife(identity) {
  ovState().life = identity;
  markCurrent();
  locate(identity, { focus: false });
}

function readTurns(identity) {
  ovState().life = identity;
  showView("turns", { reposition: false });
  goTo({ life: identity }, {});
}

async function tombstoneLife(link) {
  if (link.dataset.life) return link.dataset.life;
  const label = link.dataset.label;
  for (const life of S.lives.values()) if (life.ending_label === label) return life.identity;
  try {
    const res = await api(query("/api/find", { host: S.host, rev: S.rev, life: label }));
    const match = (res.candidates || []).find((life) => life.ending_label === label);
    return match ? match.identity : null;
  } catch (err) {
    return null;
  }
}

panel.addEventListener("click", async (event) => {
  const link = event.target.closest("[data-go]");
  if (!link || !panel.contains(link)) return;
  if (event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey) return;
  event.preventDefault();
  const kind = link.dataset.go;
  if (kind === "ledger") {
    const box = link.closest(".ai");
    const outer = box && box.querySelector("details.sumdetails");
    const ledger = outer && outer.querySelector("details.ledger");
    if (!ledger) return;
    outer.open = true;
    ledger.open = true;
    ledger.querySelector("summary").focus();
  } else if (kind === "entry") {
    showView("turns", { reposition: false });
    goTo({ entry: link.dataset.key }, {});
  } else if (kind === "tombstone") {
    const identity = await tombstoneLife(link);
    if (!identity) {
      flash("That tombstone is not in this revision");
      return;
    }
    showView("turns", { reposition: false });
    goTo({ life: identity, at: "end" }, {});
  }
});
