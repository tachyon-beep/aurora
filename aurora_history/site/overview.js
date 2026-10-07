/* Overview: the host's life summaries in chronological order, read in pages of 20
   around the current life under the coverage line, and the Turns/Overview mode tabs.
   Scrolling Overview never changes the current life; a life chosen here becomes the
   current life, and Turns moves to it only when Turns is shown again. */
import { $, button, count, el, ending, esc, lifeName, plural, span, stream } from "./dom.js";
import { abortChannels, aborted, api, query, renderNotices, replaceUrl, S } from "./app.js";
import { checkEdges as checkStreamEdges, focusHeading, goTo, openTombstone, ordinalOf, rememberLife } from "./stream.js";
import { labelCitations, openLedger, renderSummary } from "./summary.js";
import { flash, posTurn, setLoading, updateHeader } from "./header.js";
import { followMarker, markNav, onReadingLifeChange, resumeLife } from "./navigator.js";
import { closePreview } from "./preview.js";
// ---------------------------------------------------------------- constants
export const OV_PAGE = 20;
const panel = $("overview");
const reader = $("reader");
const tabs = [...$("tabs").querySelectorAll("[role=tab]")];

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
    turnsPos: null, // the position Turns showed when Overview opened
    restore: null, // a saved host workspace's disclosures and top card, applied once
  };
}

/* Overview as a host's workspace keeps it: its open disclosures, and the card at the top
   of the panel with its offset, so the same place is shown on return. */
export function saveOverview() {
  const st = S.ov;
  if (!st || !st.started) return null;
  const sticky = $("ov-cov") ? $("ov-cov").getBoundingClientRect().bottom : panel.getBoundingClientRect().top;
  const top = [...panel.querySelectorAll(".ov-life")].find((card) => card.getBoundingClientRect().bottom > sticky);
  return {
    open: disclosures(),
    anchor: top ? { identity: top.dataset.life, offset: top.getBoundingClientRect().top - sticky } : null,
  };
}

export function restoreOverview(saved) {
  if (saved) ovState().restore = saved;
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
   Turns returns after a life was chosen in Overview, it places that life's remembered
   position (or its start block) before scroll tracking resumes, and otherwise keeps its
   last viewport. Focus stays where it is. */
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
  tabs.forEach((tab) => {
    const selected = (tab.id === "tab-ov") === on;
    tab.setAttribute("aria-selected", String(selected));
    tab.tabIndex = selected ? 0 : -1;
  });
  if (on) {
    st.life = S.pos && S.pos.life ? S.pos.life : st.life;
    if (S.pos && !S.pos.virtual) st.turnsPos = S.pos;
    markCurrent();
    loadOverview();
  } else if (options.reposition !== false && unplaced()) {
    placePosition({ focus: false, push: false });
  } else {
    checkStreamEdges();
  }
  updateHeader();
  renderNotices();
  if (options.url !== false) replaceUrl();
}

$("tab-turns").addEventListener("click", () => showView("turns"));
$("tab-ov").addEventListener("click", () => showView("overview"));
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
  const pos = S.pos && S.pos.life === life ? S.pos : S.lifeMemory.get(life);
  return pos && pos.type === "turn" ? posTurn(pos) : null;
}

/* Whether the current position was chosen in Overview and is not yet in the stream. */
function unplaced() {
  return !!(S.pos && S.pos.life && (S.pos.virtual || !(S.pos.el && S.pos.el.isConnected)));
}

/* Bring the current position to the stream's reading line. Scroll tracking waits for it,
   so the stream's old content never becomes the position meanwhile. */
function placePosition(opts) {
  S.placing = true;
  return Promise.resolve(resumeLife(S.pos.life, opts)).finally(() => {
    S.placing = false;
  });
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
  const moved = unplaced();
  showView("turns", { reposition: false });
  if (moved) placePosition({});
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
  const jump = el("div", "ov-edge fault");
  jump.id = "ov-jump";
  jump.hidden = true;
  const before = el("div", "ov-edge");
  before.id = "ov-before";
  const cards = el("div", "ov-cards");
  cards.id = "ov-cards";
  const after = el("div", "ov-edge");
  after.id = "ov-after";
  panel.append(coverage, head, jump, before, cards, after);
}

export function loadOverview() {
  const st = ovState();
  if (st.started || S.host == null) return;
  st.started = true;
  skeleton();
  loadCoverage();
  const life = st.restore && st.restore.anchor ? st.restore.anchor.identity : currentLife();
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
  const noEntries = plural(c.no_entries, "life with no indexed entries", "lives with no indexed entries");
  if (c.worker === "off") {
    box.append(el("b", null, "Summaries are off; recorded turns are available."));
    box.append(el("span", null, "The summary worker must be enabled by the operator."));
    if (!c.with_summary) box.append(el("span", null, `· ${noEntries}`));
  }
  if (c.worker !== "off" || c.with_summary) {
    box.append(el("b", null, `${count(c.with_summary)} of ${count(c.ended)} ended lives have summaries`));
    box.append(el("span", null, `· ${count(c.partial)} partial`));
    box.append(el("span", null, `· ${plural(c.older, "older snapshot", "older snapshots")}`));
    box.append(el("span", null, `· ${noEntries}`));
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
  if (how === "first") st.firstParams = params;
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
    const open = disclosures();
    st.rows = res.lives;
    st.hasEarlier = res.has_earlier;
    st.hasLater = res.has_later;
    cards.replaceChildren(nodes);
    reopen(open);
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
  if (how === "first" && st.restore) restoreView(st);
  else if (how === "first") locate(currentLife(), { focus: false, load: false });
  labelCitations(res.lives.map((life) => [life, life.summary]));
  checkEdges();
  return true;
}

/* Which cards have Summary details or the ledger open, so a page that replaces the
   cards keeps them open for the lives it still shows. */
function disclosures() {
  const open = new Map();
  for (const card of panel.querySelectorAll(".ov-life")) {
    const shown = [...card.querySelectorAll("details")].map((d) => d.open);
    if (shown.some(Boolean)) open.set(card.dataset.life, shown);
  }
  return open;
}

function reopen(open) {
  for (const [identity, shown] of open) {
    const card = panel.querySelector(`.ov-life[data-life="${esc(identity)}"]`);
    if (!card) continue;
    card.querySelectorAll("details").forEach((d, i) => {
      if (shown[i]) d.open = true;
    });
  }
}

/* A saved workspace's Overview: its disclosures reopened and its top card back at the
   offset it had. */
function restoreView(st) {
  const saved = st.restore;
  st.restore = null;
  reopen(saved.open);
  if (placeAnchor(saved)) holdAnchor(saved);
  else locate(currentLife(), { focus: false, load: false });
}

/* Citation labels read after the cards are shown can rewrap the cards around the
   restored one; it is held where it was while they do, until the reader does anything
   (a key, the wheel or the pointer) or a few seconds pass. */
const INPUT = ["keydown", "wheel", "pointerdown"];

function holdAnchor(saved) {
  const observer = new ResizeObserver(() => {
    if (!panel.hidden) placeAnchor(saved);
  });
  const stop = () => {
    observer.disconnect();
    clearTimeout(timer);
    for (const name of INPUT) document.removeEventListener(name, stop, true);
  };
  for (const name of INPUT) document.addEventListener(name, stop, { capture: true, passive: true });
  const timer = setTimeout(stop, 5000);
  observer.observe($("ov-cards"));
}

function placeAnchor(saved) {
  const card = saved.anchor ? panel.querySelector(`.ov-life[data-life="${esc(saved.anchor.identity)}"]`) : null;
  if (!card) return false;
  const sticky = $("ov-cov") ? $("ov-cov").getBoundingClientRect().bottom : panel.getBoundingClientRect().top;
  panel.scrollTop += card.getBoundingClientRect().top - sticky - saved.anchor.offset;
  return true;
}

function retryFirst() {
  const st = ovState();
  const life = currentLife();
  loadPage(st.firstParams || (life ? { around: life } : { start: 1 }), "first");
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
  const jump = $("ov-jump");
  const failedJump = st.failed.first && st.rows.length > 0;
  jump.hidden = !failedJump;
  jump.replaceChildren();
  if (failedJump) jump.append("Couldn't load that life's summary · ", button("linkish", "Retry loading", retryFirst));
  const cards = $("ov-cards");
  if (!cards) return;
  if (st.loading.first && !st.rows.length) cards.replaceChildren(el("p", "dim", "Loading life summaries"));
  else if (st.failed.first && !st.rows.length) {
    const line = el("p", "fault", "Couldn't load life summaries · ");
    line.append(button("linkish", "Retry loading", retryFirst));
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
  card.append(renderSummary(life.summary || { status: life.summary_status }, life));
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

/* A life chosen in the navigator while Overview is shown: it becomes the current life,
   and the current position becomes its remembered entry, or its start block when it has
   not been read, with the navigator's marker and the address following. The hidden
   stream does not move. Its summary is located; focus stays on the navigator row. */
export function selectLife(identity) {
  const st = ovState();
  st.life = identity;
  if (!S.pos || S.pos.life !== identity) {
    // A Turns navigation still loading would land after this choice and overrule it.
    S.navSeq += 1;
    abortChannels("target");
    setLoading(null);
    const saved = st.turnsPos;
    if (saved && saved.life === identity && saved.el && saved.el.isConnected) S.pos = saved;
    else S.pos = chosenPosition(identity);
    updateHeader();
    markNav();
    onReadingLifeChange(identity);
    followMarker();
    replaceUrl();
  }
  markCurrent();
  locate(identity, { focus: false });
}

function chosenPosition(identity) {
  const life = S.lives.get(identity);
  const memory = life && life.empty ? null : S.lifeMemory.get(identity);
  const base = { life: identity, el: null, virtual: true };
  if (memory) {
    return { ...base, type: memory.type, cursor: memory.cursor, key: memory.key, attempt: memory.attempt };
  }
  const cursor = life ? `${life.ix}.0.0` : null;
  return { ...base, type: "life_start", cursor, key: null, attempt: null };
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
    openLedger(link);
  } else if (kind === "entry") {
    showView("turns", { reposition: false });
    goTo({ entry: link.dataset.key }, {});
  } else if (kind === "tombstone") {
    const seq = S.navSeq;
    const identity = await tombstoneLife(link);
    if (seq !== S.navSeq) return;
    if (!identity) {
      flash("That tombstone is not in this revision");
      return;
    }
    showView("turns", { reposition: false });
    openTombstone(identity, link.dataset.digest || null);
  }
});
