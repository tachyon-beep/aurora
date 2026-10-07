/* The history page's entry module: the state object S, api(), the address and its
   history entries, hosts and the snapshot, workspaces and boot. */
import { $, button, count, el, main, plural, stream, tree } from "./dom.js";
import {
  BLOCKS,
  checkEdges,
  clearStream,
  focusHeading,
  goTo,
  preserveAnchor,
  restoreAnchor,
  showHostUnavailable,
  spy,
} from "./stream.js";
import { copyLink, flash, setLoading, stepLife, stepTurn, updateHeader } from "./header.js";
import {
  ensureTabStop,
  findLife,
  followReading,
  goToTurn,
  loadLives,
  pauseFollowing,
  restoreNav,
  saveNav,
  updateFollow,
} from "./navigator.js";
import { toggleHelp } from "./keyboard.js";
import { closeInspector, currentPin, pinPages, restorePin } from "./inspector.js";
import { followPosition, resetOverview, restoreOverview, saveOverview, showView } from "./overview.js";
import { closePreview } from "./preview.js";
import { RevisionFollower } from "./live.js";
// ---------------------------------------------------------------- constants
const DEFAULT_VIEW = document.body.dataset.defaultView === "overview" ? "overview" : "turns";
export const NAV_MIN = 220;
export const STREAM_MIN = 680;
export const INSP_W = 420;
export const NAV_STRIP = 36;

// ---------------------------------------------------------------- api
export class ApiError extends Error {
  constructor(status, body) {
    super(`HTTP ${status}`);
    this.status = status;
    this.body = body || {};
  }
}
export const channels = new Map();

/* One JSON request. A request on a named channel aborts the older request on that
   channel, so a late answer can never land over a newer one. */
export async function api(path, opts) {
  const channel = opts && opts.channel;
  const ctl = new AbortController();
  const signal = opts && opts.signal;
  const cancel = () => ctl.abort();
  if (signal) {
    if (signal.aborted) ctl.abort();
    else signal.addEventListener("abort", cancel, { once: true });
  }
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
    if (ctl.signal.aborted) throw new DOMException("Request aborted", "AbortError");
    if (!res.ok) throw new ApiError(res.status, body);
    return body;
  } finally {
    if (signal) signal.removeEventListener("abort", cancel);
    if (channel && channels.get(channel) === ctl) channels.delete(channel);
  }
}
export function abortChannels(prefix) {
  for (const [name, ctl] of [...channels]) {
    if (!prefix || name.startsWith(prefix)) {
      ctl.abort();
      channels.delete(name);
    }
  }
}
export function aborted(err) {
  return err && err.name === "AbortError";
}
export function query(path, params) {
  const out = new URLSearchParams();
  for (const [name, value] of Object.entries(params)) {
    if (value !== null && value !== undefined && value !== false && value !== "") {
      out.set(name, String(value));
    }
  }
  return `${path}?${out.toString()}`;
}

// ---------------------------------------------------------------- state
export const S = {
  host: null, // the selected host number
  hosts: [], // /api/hosts rows
  worker: "off",
  rev: null, // the index revision this workspace reads
  pos: null, // the reading position: {type, life, cursor, key, attempt, el, virtual}
  placing: false, // a position chosen in Overview is being brought to the reading line
  lifeMemory: new Map(), // life identity -> last position read inside it
  following: true, // the navigator keeps the reading marker in view
  pins: [], // inspector pin history; the open pin is the last
  view: "turns", // the reader's mode tab: "turns" or "overview"
  ov: null, // Overview's loaded pages and coverage (overview.js)
  gen: 0, // workspace generation; answers for an older one are dropped
  explicit: null, // an explicitly selected attempt or standalone entry: {el, key}
  lives: new Map(), // identity -> LifeRow
  livesByIx: new Map(), // ix -> LifeRow
  ordinals: new Map(), // identity -> ordinal, learned from stream items
  turnOf: new Map(), // entry key -> {ordinal, turn}
  entryLabels: new Map(), // entry key -> "Sub-call 12:03", for citations outside a turn
  navSeq: 0, // explicit navigation sequence; an older navigation's answer is dropped
  anchor: null, // {el, offset}: the reading anchor's offset from the reading line
  totalLives: null,
  tombstones: 0,
  undatable: 0,
  unplaced: 0,
  workspaces: new Map(), // host -> {target, rev, lifeMemory, nav, ov}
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

// ---------------------------------------------------------------- URL
export function readUrl() {
  const p = new URLSearchParams(location.search);
  const int = (name) => {
    const v = p.get(name);
    return v && /^\d+$/.test(v) ? Number(v) : null;
  };
  const target = { host: int("host"), rev: int("rev"), pin: p.get("pin") || null };
  if (target.pin && int("pinpage") > 1) target.pinpage = int("pinpage");
  if (["overview", "turns"].includes(p.get("view"))) target.view = p.get("view");
  if (p.get("entry")) target.entry = p.get("entry");
  else if (p.get("life")) {
    target.life = p.get("life");
    if (p.get("at") === "end") target.at = "end";
  } else if (p.get("latest") === "1") target.latest = true;
  else if (p.get("unplaced") === "1") target.unplaced = true;
  if (!target.view) {
    const selected = target.entry || target.life || target.latest || target.unplaced || target.pin;
    target.view = selected ? "turns" : DEFAULT_VIEW;
  }
  return target;
}

export function posParams(pos) {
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

export function pageUrl(opts) {
  const withRev = !opts || opts.rev !== false;
  const params = { host: S.host, ...posParams(S.pos) };
  const pin = currentPin();
  if (pin) params.pin = pin.id;
  if (pin && pinPages(pin) > 1) params.pinpage = pinPages(pin);
  if (S.view === "overview" || DEFAULT_VIEW === "overview") params.view = S.view;
  if (withRev && S.rev != null) params.rev = S.rev;
  return query("/history", params);
}

/* The link a target names, for a workspace whose target did not open: the reader keeps
   the address they asked for. */
export function targetUrl(target) {
  const params = { host: S.host };
  if (target.entry) params.entry = target.entry;
  else if (target.life) {
    params.life = target.life;
    if (target.at) params.at = target.at;
  } else if (target.latest) params.latest = 1;
  else if (target.unplaced) params.unplaced = 1;
  if (target.pin) params.pin = target.pin;
  if (target.pin && target.pinpage > 1) params.pinpage = target.pinpage;
  const view = target.view || S.view;
  if (view === "overview" || DEFAULT_VIEW === "overview") params.view = view;
  if (S.rev != null) params.rev = S.rev;
  return query("/history", params);
}

export function replaceUrl(url) {
  if (S.host == null) return;
  try {
    history.replaceState({ history: 1 }, "", url || pageUrl());
  } catch (err) {
    /* a sandboxed frame may refuse; the page still reads */
  }
}

export function pushUrl(url) {
  if (S.host == null) return;
  try {
    history.pushState({ history: 1 }, "", url || pageUrl());
  } catch (err) {
    /* as above */
  }
}

// ---------------------------------------------------------------- layout
/* The navigator's width as laid out (260 px, or 300 px from 1,600 px); never less than
   its 220 px minimum. */
export function navWidth() {
  const value = parseFloat(getComputedStyle(document.documentElement).getPropertyValue("--nav-w"));
  return Math.max(NAV_MIN, Number.isFinite(value) ? value : NAV_MIN);
}

/* The one window rule: the navigator collapses to its strip when the viewport cannot
   hold the navigator's minimum, a 680 px stream and the open inspector. Then the header
   fit: when the global row, the reader header and the turn header together take more
   than a quarter of the viewport height, the turn header stops sticking; when the global
   row and the reader header alone still do, the reader header is released too. */
export function fitLayout() {
  preserveAnchor(() => {
    const inspecting = !$("insp").hidden;
    const need = navWidth() + STREAM_MIN + (inspecting ? INSP_W : 0);
    const collapse = window.innerWidth < need;
    main.classList.toggle("navcollapsed", collapse);
    main.classList.toggle("inspecting", inspecting);
    // Collapsed, the inspector narrows the stream only while 680 px remain beside it.
    const overlay = collapse && window.innerWidth - NAV_STRIP - INSP_W < STREAM_MIN;
    main.classList.toggle("overlay", overlay);
    if (!collapse) main.classList.remove("navshown");
    $("navstrip").hidden = !collapse;
    $("hidenav").hidden = !(collapse && main.classList.contains("navshown"));
    // Natural heights: a released header keeps its height while it is scrolled away.
    const header = stream.querySelector(".tb-h");
    const fixed = $("top").offsetHeight + $("rh").offsetHeight;
    const quarter = window.innerHeight / 4;
    stream.classList.toggle("unstick", fixed + (header ? header.offsetHeight : 0) > quarter);
    $("reader").classList.toggle("release", fixed > quarter);
    setReaderAway($("reader").classList.contains("away"));
  });
}

/* A released reader header scrolls away with the content while the reader reads down
   and comes back when they scroll up or focus enters it: strictly unsticky, it would sit
   above the whole loaded stream and be out of reach while reading. Only the reader's own
   wheel and keys move it, never the page's own scrolling, and the stream keeps its
   scroll offset, so the reading position does not change. It stays in the page, so Tab
   still reaches its controls. */
export function setReaderAway(away) {
  const reader = $("reader");
  const rh = $("rh");
  const active = document.activeElement;
  const kept = rh.contains(active) && active.matches(":focus-visible");
  const on = !!away && reader.classList.contains("release") && !kept;
  reader.classList.toggle("away", on);
  rh.style.marginTop = on ? `-${rh.offsetHeight}px` : "";
  // An overlaid inspector covers the stream, never the reader header's controls.
  const overlay = main.classList.contains("overlay") && main.classList.contains("inspecting");
  $("insp").style.top = overlay && !on ? `${rh.offsetHeight}px` : "";
}

const SCROLL_DOWN = new Set(["PageDown", " ", "ArrowDown", "End"]);
const SCROLL_UP = new Set(["PageUp", "ArrowUp", "Home"]);

function wireReaderRelease() {
  const panes = $("reader").querySelector(".panes");
  const move = (away) => {
    if (!$("reader").classList.contains("release")) return;
    if (away === $("reader").classList.contains("away")) return;
    setReaderAway(away);
    checkEdges();
  };
  panes.addEventListener(
    "wheel",
    (event) => {
      if (event.deltaY) move(event.deltaY > 0);
    },
    { passive: true },
  );
  panes.addEventListener("keydown", (event) => {
    if (event.altKey || event.ctrlKey || event.metaKey) return;
    const target = event.target;
    if (target.closest && target.closest("button, a, input, select, textarea, summary")) return;
    if (SCROLL_DOWN.has(event.key) && !event.shiftKey) move(true);
    else if (SCROLL_UP.has(event.key) || (event.key === " " && event.shiftKey)) move(false);
  });
  $("rh").addEventListener("focusin", () => move(false));
  // Notices and a wrapping crumb change the header space without a window resize.
  let frame = 0;
  const refit = () => {
    if (frame) return;
    frame = requestAnimationFrame(() => {
      frame = 0;
      fitLayout();
    });
  };
  const observer = new ResizeObserver(refit);
  observer.observe($("top"));
  observer.observe($("rh"));
}

// ---------------------------------------------------------------- hosts and snapshot
export function hostRow(n) {
  return S.hosts.find((h) => h.n === n) || null;
}

export function noTokenText(n) {
  return `HOST${n}_STAGE_CONSOLE_TOKEN or STAGE_CONSOLE_TOKEN is not set`;
}

export async function loadHosts(options) {
  const opts = options || {};
  const res = await api("/api/hosts", { channel: "hosts", signal: opts.signal });
  if (opts.accept && !opts.accept()) return res;
  S.hosts = res.hosts || [];
  S.worker = res.worker;
  renderHostSelect();
  renderSnapshot();
  renderHostNotices();
  return res;
}

export function renderHostSelect() {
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

export function renderSnapshot() {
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
    if (row.status === "unreachable" || row.status === "no_token" || row.status === "world_changed") {
      box.classList.add("fault");
    }
  }
  text.textContent = parts.join(" · ");
}

export function setNotice(key, build) {
  if (build) S.notices.set(key, build);
  else S.notices.delete(key);
  renderNotices();
}

/* In Overview the coverage line carries the summaries-off sentence, so the page notice
   for it is left out there and the sentence is said once. */
export function renderNotices() {
  const box = $("notice");
  box.replaceChildren();
  for (const [key, make] of S.notices) {
    if (key === "summaries" && S.view === "overview") continue;
    box.append(make());
  }
  box.hidden = !box.childNodes.length;
}

export function noticeLine(parts) {
  const line = el("div", "nline");
  for (const part of parts) line.append(part);
  return line;
}

export function renderHostNotices() {
  const row = hostRow(S.host);
  if (row && row.status === "no_token") {
    setNotice("host", () => noticeLine([
      el("span", "fault", `Host ${S.host}: ${noTokenText(S.host)}.`),
      " The indexed history stays readable. ",
      button("linkish", "Retry", retryHosts),
    ]));
  } else if (row && row.status === "world_changed") {
    setNotice("host", () => noticeLine([
      el("span", "fault", `Host ${S.host}'s index was built from an earlier world.`),
      " ",
      el("span", "detail", row.detail || ""),
      " The indexed history stays readable.",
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

export async function checkSummariesOff() {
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

export async function retryHosts() {
  try {
    await loadHosts();
    flash("Host status read again");
  } catch (err) {
    if (!aborted(err)) flash("Couldn't read the host list");
  }
}

/* Ask whether the index has a newer revision. It never moves the position: a newer
   revision is offered, and opening it is the reader's choice. */
export async function checkNew() {
  if (liveFollower) return liveFollower.checkNow();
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

export function revisionGone(newest) {
  setNotice("revision", () => noticeLine([
    el("span", "fault", `Revision ${S.rev} is no longer stored.`),
    " ",
    button("btn small", `Open revision ${newest}`, () => openRevision(newest)),
  ]));
}

export function noticeRevisionReplaced(old, newest) {
  setNotice("revision", () => noticeLine([`Revision ${old} is no longer stored; showing revision ${newest}.`]));
}

export async function openRevision(rev) {
  if (liveFollower) liveFollower.pause();
  setNotice("revision", null);
  const target = targetFromPos();
  const memory = S.lifeMemory;
  await openWorkspace(S.host, { ...target, rev }, { push: true, focus: true, lifeMemory: memory });
}

export function targetFromPos() {
  const params = posParams(S.pos);
  const target = {};
  if (params.entry) target.entry = params.entry;
  if (params.life) target.life = params.life;
  if (params.at) target.at = params.at;
  if (params.unplaced) target.unplaced = true;
  if (S.pos && S.pos.attempt) target.attemptKey = S.pos.attempt;
  return target;
}

// ---------------------------------------------------------------- workspaces
/* A host's workspace, kept while another host is read: its view, the reading position
   with its offset, the pin with its loaded pages, the navigator and Overview. */
export function saveWorkspace() {
  if (S.host == null) return;
  const target = targetFromPos();
  const memory = S.pos && S.pos.life ? S.lifeMemory.get(S.pos.life) : null;
  if (memory && memory.offset) target.offset = memory.offset;
  const pin = currentPin();
  if (pin) {
    target.pin = pin.id;
    if (pinPages(pin) > 1) target.pinpage = pinPages(pin);
  }
  target.view = S.view;
  S.workspaces.set(S.host, {
    target,
    rev: S.rev,
    lifeMemory: S.lifeMemory,
    nav: saveNav(),
    ov: saveOverview(),
  });
}

export function resetWorkspace() {
  S.gen += 1;
  abortChannels();
  S.pos = null;
  S.placing = false;
  S.explicit = null;
  S.lives = new Map();
  S.livesByIx = new Map();
  S.ordinals = new Map();
  S.turnOf = new Map();
  S.entryLabels = new Map();
  S.anchor = null;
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
  closePreview();
  resetOverview();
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
export async function openWorkspace(host, target, opts) {
  const options = opts || {};
  if (liveFollower && !options.live) liveFollower.pause();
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
  const restore = options.restore || null;
  if (restore) restoreOverview(restore.ov);
  const gen = S.gen;
  const navigation = S.navSeq + 1;
  const opened = await goTo(target, {
    push: options.push,
    focus: options.focus,
    initial: true,
    reload: true,
    attempt: target.attemptKey,
    offset: target.offset,
    page: options.page,
  });
  if (gen !== S.gen || (options.live && (navigation !== S.navSeq || options.signal?.aborted))) return false;
  if (!opened) keepAddress();
  renderSnapshot();
  renderHostNotices();
  const life = S.pos && S.pos.life;
  // A saved navigator read at this revision comes back as it was; otherwise it is read.
  if (restore && restore.nav && restore.rev != null && restore.rev === S.rev) restoreNav(restore.nav);
  else {
    const cancel = () => abortChannels("lives-");
    if (options.signal) options.signal.addEventListener("abort", cancel, { once: true });
    try {
      await loadLives(life ? { around: life } : { start: 1 }, "replace");
    } finally {
      if (options.signal) options.signal.removeEventListener("abort", cancel);
    }
  }
  if (gen !== S.gen || (options.live && (navigation !== S.navSeq || options.signal?.aborted))) return false;
  if (target.pin) restorePin(target.pin, { focus: !!options.focus, pages: target.pinpage });
  // The view a link names, else the one this host was left in; a host opened for the first
  // time keeps the view being read. An address that did not open keeps the one the reader
  // asked for (keepAddress above).
  const view = target.view || (options.fromUrl ? DEFAULT_VIEW : S.view);
  if (view === "overview") showView("overview", { url: opened });
  else if (S.view === "overview") showView("turns", { reposition: false, url: opened });
  checkEdges();
  return opened;
}

export function switchHost(n) {
  if (n === S.host) return;
  saveWorkspace();
  const saved = S.workspaces.get(n);
  const target = saved ? { ...saved.target, rev: saved.rev } : {};
  openWorkspace(n, target, {
    push: true,
    focus: false,
    lifeMemory: saved ? saved.lifeMemory : null,
    restore: saved || null,
  });
}

// ---------------------------------------------------------------- controls
export function wire() {
  wireReaderRelease();
  $("prev").addEventListener("click", () => stepTurn(-1));
  $("next").addEventListener("click", () => stepTurn(1));
  $("prevlife").addEventListener("click", () => stepLife(-1));
  $("nextlife").addEventListener("click", () => stepLife(1));
  $("copylink").addEventListener("click", copyLink);
  $("check").addEventListener("click", checkNew);
  $("keyhelp").addEventListener("click", () => toggleHelp());
  $("help-close").addEventListener("click", () => toggleHelp(false));
  $("insp-close").addEventListener("click", () => closeInspector());
  $("latest").addEventListener("click", () => {
    resumeLatest();
  });
  $("host").addEventListener("change", (event) => switchHost(Number(event.target.value)));
  $("earlier").addEventListener("click", () => {
    pauseFollowing();
    if (S.nav.rows.length) loadLives({ before: S.nav.rows[0].ix }, "prepend");
  });
  $("later").addEventListener("click", () => {
    pauseFollowing();
    if (S.nav.rows.length) loadLives({ after: S.nav.rows[S.nav.rows.length - 1].ix }, "append");
  });
  $("backto").addEventListener("click", followReading);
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
    if (S.view === "overview") {
      const heading = $("ov-title");
      (heading || $("overview")).focus();
      return;
    }
    const node = S.pos && S.pos.el && S.pos.el.isConnected ? S.pos.el : stream.querySelector(BLOCKS);
    if (node) focusHeading(node);
    else stream.focus();
  });
  let resizeFrame = 0;
  window.addEventListener("resize", () => {
    restoreAnchor();
    fitLayout();
    if (resizeFrame) return;
    resizeFrame = requestAnimationFrame(() => {
      resizeFrame = 0;
      spy();
      checkEdges();
    });
  });
  window.addEventListener("popstate", onPopState);
}

export function onPopState() {
  if (liveFollower) liveFollower.pause();
  const url = readUrl();
  const host = url.host || (S.hosts[0] && S.hosts[0].n) || 1;
  const pinId = url.pin;
  if (host !== S.host || (url.rev != null && url.rev !== S.rev)) {
    if (host !== S.host) saveWorkspace();
    const saved = host !== S.host ? S.workspaces.get(host) : null;
    openWorkspace(host, url, {
      push: false,
      focus: true,
      fromUrl: true,
      lifeMemory: saved ? saved.lifeMemory : S.lifeMemory,
      restore: saved && (url.rev == null || url.rev === saved.rev) ? saved : null,
    });
    return;
  }
  goTo(url, { push: false, focus: true, attempt: null }).then((opened) => {
    const open = currentPin();
    if (pinId && (!open || open.id !== pinId)) restorePin(pinId, { pages: url.pinpage });
    else if (!pinId && open) closeInspector({ silent: true });
    showView(url.view === "overview" ? "overview" : "turns", { url: false, reposition: false });
    if (opened) followPosition();
    // The stream rewrote the address before the view was restored; state it once more.
    if (opened) replaceUrl();
  });
}

// ---------------------------------------------------------------- integrated fresh records
export let liveFollower = null;

function liveState() {
  return { host: S.host, revision: S.rev, generation: S.gen, navigation: S.navSeq,
    inspecting: !!currentPin() || !$("insp").hidden, ready: true,
    view: S.view, visible: !document.hidden,
    position: S.pos ? [S.pos.type, S.pos.life, S.pos.cursor, S.pos.key, S.pos.attempt].join(":") : null };
}

async function refreshLatest(before, revision, signal, accept) {
  const page = await api(query("/api/stream", {
    host: before.host, rev: revision, latest: 1, limit: 100,
  }), { channel: "live-latest", signal });
  if (!accept()) return false;
  if (!page || !Array.isArray(page.items) || !page.items.length || page.missing
    || !Number.isSafeInteger(page.revision) || page.revision < 1
    || (revision != null && page.revision !== revision)) return false;
  const view = S.view;
  const opened = await openWorkspace(before.host, { latest: true, rev: page.revision, view }, {
    push: false, focus: false, live: true, page, signal,
  });
  if (!opened) return false;
  const after = liveState();
  try {
    await loadHosts({ signal, accept: () => !signal.aborted && liveFollower.same(after) });
  } catch (error) {
    /* Host metadata is a courtesy; the accepted recorded snapshot remains readable. */
  }
  return liveFollower.same(after);

}

export function resumeLatest() {
  if (!liveFollower) return goTo({ latest: true }, { reload: true });
  closeInspector({ silent: true });
  return liveFollower.resume();
}

let lastLiveNotice = null;
function liveNotice(result) {
  const key = `${result.type}:${result.revision || ""}`;
  if (S.notices.has("live") && lastLiveNotice === key) return;
  lastLiveNotice = key;
  setNotice("live", () => {
    const text = result.type === "available"
      ? `Revision ${result.revision} is available. Your reading position is preserved. `
      : result.type === "error" ? "Couldn't check for fresh records. Retrying shortly. "
        : "Automatic latest updates are paused. Your reading position is preserved. ";
    const resume = button("linkish", "Resume latest", resumeLatest);
    resume.dataset.liveResume = "1";
    return noticeLine([text, resume]);
  });
}

function wireLive(url) {
  if (DEFAULT_VIEW !== "overview") return;
  liveFollower = new RevisionFollower({
    state: liveState,
    check: (before, signal) => api(query("/api/revision", {
      host: before.host, since: before.revision,
    }), { channel: "live-revision", signal }).catch((error) => {
      if (error.status === 409 && error.body && Number.isSafeInteger(error.body.revision)) {
        return { revision: error.body.revision, changed: true };
      }
      throw error;
    }),
    refresh: refreshLatest,
    notice: liveNotice,
    clearNotice: () => setNotice("live", null),
  });
  const deliberate = (event) => {
    const target = event.target.closest ? event.target : event.target.parentElement;
    if (!target || target.closest("#latest, #check, [data-live-resume]")) return;
    if (target.closest("#main, #reader, #nav, #insp")) liveFollower.pause();
  };
  document.addEventListener("click", deliberate, true);
  document.addEventListener("pointerdown", deliberate, true);
  document.addEventListener("wheel", deliberate, { capture: true, passive: true });
  document.addEventListener("touchstart", deliberate, { capture: true, passive: true });
  document.addEventListener("keydown", (event) => {
    if (event.altKey && !event.ctrlKey && !event.metaKey && S.view !== "overview"
      && ["ArrowUp", "ArrowDown"].includes(event.key)
      && !(event.target.closest && event.target.closest("input, textarea, select, [contenteditable]"))) {
      liveFollower.pause();
    }
    if (["PageUp", "PageDown", "ArrowUp", "ArrowDown", "Home", "End", " ", "Enter"].includes(event.key)) {
      deliberate(event);
    }
  }, true);
  document.addEventListener("focusin", (event) => {
    deliberate(event);
  });
  document.addEventListener("visibilitychange", () => liveFollower.setVisible(!document.hidden));
  window.addEventListener("pagehide", () => liveFollower.stop());
  window.addEventListener("pageshow", (event) => {
    if (event.persisted) liveFollower.start();
  });
  const selected = url.rev != null || url.entry || url.life || url.pin || url.unplaced;
  liveFollower.setVisible(!document.hidden);
  liveFollower.start(!selected);
}

// ---------------------------------------------------------------- boot
export async function boot() {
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
  await openWorkspace(host, url, { push: false, focus: false, fromUrl: true });
  fitLayout();
  wireLive(url);
}

boot();
