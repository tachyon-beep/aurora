/* The navigator tree: life rows paged 50 at a time, turn rows per life, the reading
   marker and following, tree keyboard support, Find life and Go to turn. */
import {
  $,
  button,
  clip,
  count,
  el,
  ending,
  esc,
  hm,
  lifeName,
  plural,
  span,
  tree,
} from "./dom.js";
import { aborted, api, query, S } from "./app.js";
import { goTo, ordinalOf, pinEntry, rememberLife } from "./stream.js";
import { updateHeader } from "./header.js";
import { selectLife, showView } from "./overview.js";
// ---------------------------------------------------------------- constants
export const LIFE_PAGE = 50;
export const TURN_ROWS = 200;

// ---------------------------------------------------------------- tree
/* One life's loaded window of navigator rows. busy and failed name the request in
   flight or the one that failed ("first", "around", "earlier" or "later"); tried is the
   entry key last loaded around, so a key the window cannot hold is not asked for again. */
export function navTurns(identity) {
  let entry = S.nav.turns.get(identity);
  if (!entry) {
    entry = {
      rows: [],
      hasEarlier: false,
      hasLater: false,
      loading: null,
      busy: null,
      failed: null,
      loaded: false,
      tried: null,
    };
    S.nav.turns.set(identity, entry);
  }
  return entry;
}

/* The reading position's entry key when it lies in this life. */
function readingKey(identity) {
  const pos = S.pos;
  if (!pos || pos.life !== identity || (pos.type !== "turn" && pos.type !== "entry")) return null;
  return pos.attempt || pos.key || null;
}

/* The reader's own choice wins; otherwise only the reading life is expanded. */
export function isExpanded(life) {
  if (life.empty) return false;
  const choice = S.nav.expanded.get(life.identity);
  if (choice !== undefined) return choice;
  return !!(S.pos && S.pos.life === life.identity);
}

export function treeBusy() {
  return tree.matches(":hover") || tree.contains(document.activeElement);
}

export async function loadLives(params, how) {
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
  followMarker();
  return true;
}

/* The navigator as a host's workspace keeps it: its window of lives, the turn rows read,
   the reader's expansions, its scroll and whether it follows the reading position. */
export function saveNav() {
  const nav = S.nav;
  if (!nav.loaded) return null;
  return {
    rows: nav.rows,
    hasEarlier: nav.hasEarlier,
    hasLater: nav.hasLater,
    expanded: new Map(nav.expanded),
    turns: nav.turns,
    scroll: tree.scrollTop,
    following: S.following,
    totals: [S.totalLives, S.tombstones, S.undatable, S.unplaced],
  };
}

/* Put a saved navigator back as it was, at the revision it was read at. A request the
   old workspace left in flight was dropped with it, so that window is read again. */
export function restoreNav(saved) {
  for (const row of saved.rows) rememberLife(row);
  [S.totalLives, S.tombstones, S.undatable, S.unplaced] = saved.totals;
  for (const entry of saved.turns.values()) {
    if (entry.loading) {
      entry.loading = null;
      entry.busy = null;
    }
  }
  Object.assign(S.nav, {
    rows: saved.rows,
    hasEarlier: saved.hasEarlier,
    hasLater: saved.hasLater,
    loaded: true,
    failed: false,
    expanded: new Map(saved.expanded),
    turns: saved.turns,
  });
  S.following = saved.following;
  updateFollow();
  renderTree();
  S.nav.progUntil = Date.now() + 400;
  tree.scrollTop = saved.scroll;
  if (S.pos && S.pos.life) ensureLifeOpen(S.pos.life);
  updateHeader();
  markNav();
  followMarker();
}

/* Load a window of one life's navigator rows: its first rows, the rows around an entry,
   or the page before or after the loaded window. Resolves true when rows were read. */
export function loadTurns(identity, how, key) {
  const entry = navTurns(identity);
  if (entry.loading) return entry.loading;
  const gen = S.gen;
  const mode = how || "first";
  const params = { host: S.host, rev: S.rev, life: identity, limit: TURN_ROWS };
  if (mode === "later" && entry.rows.length) params.after = entry.rows[entry.rows.length - 1].seq;
  if (mode === "earlier" && entry.rows.length) params.before = entry.rows[0].seq;
  if (mode === "around") {
    params.around = key;
    entry.tried = key;
  }
  entry.busy = mode;
  entry.failed = null;
  let added = null;
  let fallback = false;
  entry.loading = (async () => {
    try {
      const res = await api(query("/api/turns", params));
      if (gen !== S.gen) return false;
      const have = new Set(entry.rows.map((r) => r.seq));
      const rows = (res.rows || []).filter((r) => mode === "first" || mode === "around" || !have.has(r.seq));
      if (mode === "later") {
        added = rows.length ? rows[0].key : null;
        entry.rows = entry.rows.concat(rows);
        entry.hasLater = !!res.has_later;
      } else if (mode === "earlier") {
        // The row beside the window it extends, so a keyboard reader continues from there.
        added = rows.length ? rows[rows.length - 1].key : null;
        entry.rows = rows.concat(entry.rows);
        entry.hasEarlier = !!res.has_earlier;
      } else {
        entry.rows = rows;
        entry.hasEarlier = !!res.has_earlier;
        entry.hasLater = !!res.has_later;
      }
      entry.loaded = true;
      return true;
    } catch (err) {
      if (gen !== S.gen) return false;
      // An entry this life does not hold is not retried; the life's first rows still load.
      if (mode === "around" && err.status === 404) fallback = !entry.loaded;
      else entry.failed = mode;
      return false;
    } finally {
      if (gen === S.gen) {
        entry.loading = null;
        entry.busy = null;
        if (fallback) {
          loadTurns(identity, "first");
        } else {
          refreshGroup(identity, added);
          followMarker();
        }
      }
    }
  })();
  queueMicrotask(() => refreshGroup(identity));
  return entry.loading;
}

/* A life's first window: around the reading position when it lies in this life. */
export function loadFirstTurns(identity) {
  const key = readingKey(identity);
  return key ? loadTurns(identity, "around", key) : loadTurns(identity, "first");
}

/* Repeat the request that failed, or page in the slot's direction. */
function pageTurns(identity, slot) {
  const entry = navTurns(identity);
  if (entry.loading) return;
  if (slot === "earlier") {
    if (entry.hasEarlier || entry.failed === "earlier") loadTurns(identity, "earlier");
    return;
  }
  if (entry.failed === "around") loadTurns(identity, "around", entry.tried);
  else if (entry.failed === "first") loadFirstTurns(identity);
  else if (entry.failed === "later" || entry.hasLater) loadTurns(identity, "later");
}

/* Redraw one expanded life's rows in place. Focus stays on the same row or paging
   control; once a page has loaded, a focused paging control hands focus to the first
   new row. Rows added above keep the rows below where they were. */
export function refreshGroup(identity, added) {
  const item = tree.querySelector(`.lifeitem[data-life="${esc(identity)}"]`);
  const life = S.lives.get(identity);
  if (!item || !life || item.getAttribute("aria-expanded") !== "true") return;
  const group = item.querySelector(":scope > [role=group]");
  if (!group) return;
  const active = group.contains(document.activeElement) ? document.activeElement : null;
  const focusKey = active ? active.dataset.key || null : null;
  const focusSlot = active ? active.dataset.slot || null : null;
  const ref = group.querySelector(".tr[data-key]");
  const refKey = ref ? ref.dataset.key : null;
  const refTop = ref ? ref.getBoundingClientRect().top : 0;
  group.replaceChildren();
  fillTurnRows(group, life);
  const again = refKey ? group.querySelector(`.tr[data-key="${esc(refKey)}"]`) : null;
  if (again) {
    const delta = again.getBoundingClientRect().top - refTop;
    if (Math.abs(delta) >= 1) {
      S.nav.progUntil = Date.now() + 400;
      tree.scrollTop += delta;
    }
  }
  let target = null;
  if (focusSlot && added) target = group.querySelector(`.tr[data-key="${esc(added)}"]`);
  if (!target && focusSlot) target = group.querySelector(`.tr[data-slot="${focusSlot}"]`);
  if (!target && focusKey) target = group.querySelector(`.tr[data-key="${esc(focusKey)}"]`);
  // A paging control that is gone with nothing added leaves focus on the nearest row.
  if (!target && focusSlot) {
    const rows = group.querySelectorAll(".tr[data-key]");
    target = rows.length ? rows[focusSlot === "earlier" ? 0 : rows.length - 1] : item;
  }
  if (target) {
    S.nav.progUntil = Date.now() + 400;
    focusItem(target, !(focusSlot && added));
  }
  markNav();
}

export function lifeMeta(life) {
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

export let navIds = 0;

export function renderLifeItem(life) {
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

export function navRowItem(cls) {
  const row = el("div", `tr ${cls || ""}`.trim());
  row.setAttribute("role", "treeitem");
  row.setAttribute("aria-level", "2");
  row.tabIndex = -1;
  return row;
}

/* A paging control at one end of a life's rows. Its slot ("earlier" or "later") is its
   identity whether it offers a page, reports loading or offers Retry, so focus on it
   survives every redraw. */
function slotRow(life, slot, text, cls) {
  const row = navRowItem(cls);
  row.textContent = text;
  row.dataset.slot = slot;
  row.dataset.life = life.identity;
  return row;
}

export function fillTurnRows(group, life) {
  const entry = navTurns(life.identity);
  if (!entry.loaded && !entry.loading && !entry.failed) loadFirstTurns(life.identity);
  const busy = entry.busy;
  const failed = entry.failed;
  if (busy === "earlier") {
    const row = slotRow(life, "earlier", "Loading earlier turns", "note");
    row.setAttribute("aria-disabled", "true");
    group.append(row);
  } else if (failed === "earlier") {
    group.append(slotRow(life, "earlier", "Couldn't load earlier turns · Retry", "more err"));
  } else if (entry.hasEarlier) {
    group.append(slotRow(life, "earlier", "Earlier turns", "more"));
  }
  for (const r of entry.rows) group.append(renderNavRow(r));
  if (busy && busy !== "earlier") {
    const text = busy === "later" ? "Loading later turns" : "Loading turns";
    const row = slotRow(life, "later", text, "note");
    row.setAttribute("aria-disabled", "true");
    group.append(row);
  } else if (failed && failed !== "earlier") {
    const text = failed === "later" ? "Couldn't load later turns · Retry" : "Couldn't load turns · Retry";
    group.append(slotRow(life, "later", text, "more err"));
  } else if (entry.hasLater) {
    group.append(slotRow(life, "later", "Later turns", "more"));
  }
}

export function renderNavRow(r) {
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
export function renderTree() {
  const nav = S.nav;
  const focused = tree.contains(document.activeElement) ? document.activeElement : null;
  const focusKey = focused ? focused.dataset.key || null : null;
  const focusSlot = focused && !focusKey ? focused.dataset.slot || null : null;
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
  else if (focusSlot) {
    refocus = tree.querySelector(`.tr[data-slot="${focusSlot}"][data-life="${esc(focusLife)}"]`)
      || tree.querySelector(`.lifeitem[data-life="${esc(focusLife)}"]`);
  } else if (focusLife) refocus = tree.querySelector(`.lifeitem[data-life="${esc(focusLife)}"]`);
  if (refocus) refocus.focus({ preventScroll: true });
  markNav();
  ensureTabStop();
}

/* Bring the tree's expansion in line with the reading life. While the pointer is over
   the tree or focus is inside it, the rebuild waits until they leave, so rows never
   move under the reader's hand. */
export function syncExpansion() {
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
  followMarker();
}

export function ensureLifeOpen(identity) {
  const life = S.lives.get(identity);
  if (life && isExpanded(life)) {
    const entry = navTurns(identity);
    if (!entry.loaded && !entry.loading && !entry.failed) loadFirstTurns(identity);
  }
  syncExpansion();
}

/* Following needs the reading entry's own row: when the loaded window of its life does
   not hold it, the window around that entry is loaded instead. */
function ensureMarkerRow() {
  const pos = S.pos;
  const key = pos && pos.life ? readingKey(pos.life) : null;
  if (!key) return;
  const life = S.lives.get(pos.life);
  if (!life || !isExpanded(life)) return;
  const entry = navTurns(pos.life);
  if (!entry.loaded || entry.loading || entry.failed || entry.tried === key) return;
  if (entry.rows.some((r) => r.key === key)) return;
  loadTurns(pos.life, "around", key);
}

/* Back to reading position: resume following, asking once more for the reading entry's
   rows even where an earlier request could not place them. */
export function followReading() {
  S.following = true;
  updateFollow();
  const life = S.pos && S.pos.life;
  if (life && S.nav.turns.has(life)) navTurns(life).tried = null;
  if (life && !S.nav.rows.some((row) => row.identity === life)) loadLives({ around: life }, "replace");
  else followMarker();
}

export function onReadingLifeChange(identity) {
  if (!S.nav.loaded || S.host == null) return;
  if (identity == null) {
    markNav();
    return;
  }
  if (!inWindow(identity)) {
    loadWindowFor(identity);
    return;
  }
  ensureLifeOpen(identity);
}

function inWindow(identity) {
  return S.nav.rows.some((life) => life.identity === identity);
}

/* A reading life outside the loaded window replaces the window around it, but never
   while the pointer is over the tree or focus is inside it; it waits until they leave. */
function loadWindowFor(identity) {
  if (!S.following) return;
  if (treeBusy()) {
    S.nav.pendingWindow = true;
    return;
  }
  S.nav.pendingWindow = false;
  loadLives({ around: identity }, "replace");
}

export function markerRow() {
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
export function markNav() {
  for (const node of tree.querySelectorAll('[aria-current="location"]')) node.removeAttribute("aria-current");
  for (const node of tree.querySelectorAll(".cur")) node.classList.remove("cur");
  for (const node of tree.querySelectorAll(".rd")) node.remove();
  for (const node of tree.querySelectorAll(".life.reading")) node.classList.remove("reading");
  const marker = markerRow();
  if (S.pos && S.pos.life) {
    const lifeItem = tree.querySelector(`.lifeitem[data-life="${esc(S.pos.life)}"]`);
    if (lifeItem) lifeItem.firstElementChild.classList.add("reading");
  }
  if (!marker) {
    // With no reading marker the tree still keeps exactly one tab stop.
    ensureTabStop();
    return;
  }
  marker.setAttribute("aria-current", "location");
  const visual = marker.classList.contains("lifeitem") ? marker.firstElementChild : marker;
  visual.classList.add("cur");
  const tag = el("span", "rd", "Reading");
  if (visual.classList.contains("life")) (visual.querySelector(".ln") || visual).append(tag);
  else visual.append(tag);
  if (!tree.contains(document.activeElement)) {
    for (const node of tree.querySelectorAll('[tabindex="0"]')) node.tabIndex = -1;
    marker.tabIndex = 0;
  }
}

export function ensureTabStop() {
  if (tree.querySelector('[tabindex="0"]')) return;
  const first = tree.querySelector("[role=treeitem]");
  if (first) first.tabIndex = 0;
}

/* Following keeps the reading marker in view, scrolling it to a third of the tree's
   height only when it is out of view, and never moves the tree while the pointer is
   over it or focus is inside it. */
export function followMarker() {
  if (!S.following) return;
  if (treeBusy()) return;
  ensureMarkerRow();
  let marker = markerRow();
  if (!marker) return;
  if (marker.classList.contains("lifeitem")) marker = marker.firstElementChild;
  const box = tree.getBoundingClientRect();
  const r = marker.getBoundingClientRect();
  const sticky = 44;
  if (r.top < box.top + sticky || r.bottom > box.bottom - 8) {
    S.nav.progUntil = Date.now() + 400;
    tree.scrollTop += r.top - box.top - box.height / 3;
  }
}

export function updateFollow() {
  $("backto").hidden = S.following;
  $("follow-state").textContent = S.following ? "Following reading position" : "Following paused";
}

export function pauseFollowing() {
  if (!S.following) return;
  S.following = false;
  updateFollow();
}

export function visibleItems() {
  return [...tree.querySelectorAll("[role=treeitem]")].filter((node) => !node.closest("[role=group][hidden]"));
}

export function focusItem(node, still) {
  if (!node) return;
  for (const other of tree.querySelectorAll('[tabindex="0"]')) other.tabIndex = -1;
  node.tabIndex = 0;
  node.focus(still ? { preventScroll: true } : undefined);
}

export function setExpanded(item, open) {
  const identity = item.dataset.life;
  if (!identity || item.getAttribute("aria-expanded") === null) return;
  S.nav.expanded.set(identity, open);
  renderTree();
  const again = tree.querySelector(`.lifeitem[data-life="${esc(identity)}"]`);
  if (again && tree.contains(document.activeElement)) focusItem(again);
}

export function activateNavItem(item) {
  if (item.dataset.slot) {
    pageTurns(item.dataset.life, item.dataset.slot);
    return;
  }
  if (item.classList.contains("lifeitem") && item.dataset.life && S.view === "overview") {
    selectLife(item.dataset.life);
    return;
  }
  if (S.view === "overview") showView("turns", { reposition: false });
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

/* Bring a life's remembered position to the reading line, or its start block when it has
   not been read. Resolves as goTo does. */
export function resumeLife(identity, opts) {
  const memory = S.lifeMemory.get(identity);
  if (!memory) return goTo({ life: identity }, { ...opts });
  const options = { ...opts, offset: memory.offset };
  switch (memory.type) {
    case "life_end":
      return goTo({ life: identity, at: "end" }, options);
    case "turn":
      return goTo({ entry: memory.attempt || memory.key, attemptKey: memory.attempt || null }, options);
    case "entry":
      return goTo({ entry: memory.key }, options);
    default:
      return goTo({ life: identity }, options);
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
export const settleTree = () =>
  setTimeout(() => {
    if (treeBusy()) return;
    if (S.nav.pendingWindow) {
      const life = S.pos && S.pos.life;
      S.nav.pendingWindow = false;
      if (life && !inWindow(life)) {
        loadWindowFor(life);
        return;
      }
    }
    if (S.nav.pending) syncExpansion();
    followMarker();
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

// ---------------------------------------------------------------- find life, go to turn
export function showFindOut(parts) {
  const box = $("findout");
  box.replaceChildren();
  for (const part of parts) box.append(part);
  box.hidden = !parts.length;
}

export async function findLife(text) {
  const value = text.trim();
  if (!value || S.host == null) return;
  const gen = S.gen;
  const seq = S.navSeq;
  try {
    const res = await api(query("/api/find", { host: S.host, rev: S.rev, life: value }), { channel: "find" });
    if (gen !== S.gen || seq !== S.navSeq) return;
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

export async function goToTurn(text) {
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
  const seq = S.navSeq;
  try {
    const res = await api(query("/api/find", { host: S.host, rev: S.rev, in: identity, turn: value }), { channel: "find" });
    if (gen !== S.gen || seq !== S.navSeq) return;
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
