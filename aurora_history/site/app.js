/* The history page's entry module: the state object S, api(), the address and its
   history entries, hosts and the snapshot, the inspector's pins, workspaces and boot. */
import { $, button, count, el, esc, lifeName, main, plural, stream, tree } from "./dom.js";
import {
  BLOCKS,
  checkEdges,
  clearStream,
  focusHeading,
  goTo,
  ITEM,
  preserveAnchor,
  showHostUnavailable,
} from "./stream.js";
import { copyLink, flash, setLoading, stepLife, stepTurn, updateHeader } from "./header.js";
import {
  ensureTabStop,
  findLife,
  followMarker,
  goToTurn,
  loadLives,
  pauseFollowing,
  updateFollow,
} from "./navigator.js";
import { toggleHelp } from "./keyboard.js";
// ---------------------------------------------------------------- constants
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

// ---------------------------------------------------------------- URL
export function readUrl() {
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
/* The one window rule: the navigator collapses to its strip when the viewport cannot
   hold the navigator's minimum, a 680 px stream and the open inspector. */
export function fitLayout() {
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

// ---------------------------------------------------------------- hosts and snapshot
export function hostRow(n) {
  return S.hosts.find((h) => h.n === n) || null;
}

export function noTokenText(n) {
  return `HOST${n}_STAGE_CONSOLE_TOKEN or STAGE_CONSOLE_TOKEN is not set`;
}

export async function loadHosts() {
  const res = await api("/api/hosts", { channel: "hosts" });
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
    if (row.status === "unreachable" || row.status === "no_token") box.classList.add("fault");
  }
  text.textContent = parts.join(" · ");
}

export function setNotice(key, build) {
  if (build) S.notices.set(key, build);
  else S.notices.delete(key);
  const box = $("notice");
  box.replaceChildren();
  for (const make of S.notices.values()) box.append(make());
  box.hidden = !S.notices.size;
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

// ---------------------------------------------------------------- inspector
export function currentPin() {
  return S.pins.length ? S.pins[S.pins.length - 1] : null;
}

export function pinOpener() {
  const pin = currentPin();
  return pin && pin.opener && pin.opener.isConnected ? pin.opener : null;
}

export function pinKey(id) {
  return String(id).split(":")[0];
}

/* Pin one item in the inspector. The pin keeps its own identity, independent of the
   reading position, and appears in Copy link while the inspector is open. */
export function pin(id, opener, origin) {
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

export function renderInspector() {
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

export function closeInspector(opts) {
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

export function restorePin(id) {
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
export function saveWorkspace() {
  if (S.host == null) return;
  S.workspaces.set(S.host, { target: targetFromPos(), rev: S.rev, lifeMemory: S.lifeMemory });
}

export function resetWorkspace() {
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
export async function openWorkspace(host, target, opts) {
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

export function switchHost(n) {
  if (n === S.host) return;
  saveWorkspace();
  const saved = S.workspaces.get(n);
  const target = saved ? { ...saved.target, rev: saved.rev } : {};
  openWorkspace(n, target, { push: true, focus: false, lifeMemory: saved ? saved.lifeMemory : null });
}

// ---------------------------------------------------------------- controls
export function wire() {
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

export function onPopState() {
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
  await openWorkspace(host, url, { push: false, focus: false });
  fitLayout();
}

boot();
