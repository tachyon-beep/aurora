/* Previews: one text-only tooltip for action rows, attempt lines, between-turn rows and
   navigator rows, following WCAG 2.2 SC 1.4.13. It opens 350 ms after the pointer
   rests on a trigger or at once when keyboard focus reaches it; it stays while the
   pointer is over the trigger or the preview, or the trigger keeps focus, and closes
   300 ms after every one of those has ended, or at once on Escape. */
import { $, clip, count, el, ending, hms, lifeName, plural, span, stream, tree } from "./dom.js";
import { aborted, api, query, S } from "./app.js";
import { ITEM, ROW_TAGS, rowTitle } from "./stream.js";
// ---------------------------------------------------------------- constants
export const HOVER_OPEN = 350;
export const CLOSE_GRACE = 300;
export const GAP = 8;
export const EDGE = 8;
export const HINT = "Click or press Enter to pin";
const TRIGGERS = ".arow, .attempt, .between, .tr[data-key], .lifeitem[data-life] > .life";
const RESULT_STATES = {
  none: "No result indexed",
  unmatched: "Result not matched",
  ambiguous: "Result cannot be matched uniquely",
};

const pv = $("pv");
const inner = el("div", "pv-in"); // scrolls when the viewport is short; the bridge on #pv stays
inner.tabIndex = -1; // a scrolling box is never a Tab stop: the preview holds no controls
pv.append(inner);
let opener = null; // the trigger whose preview is open
let hoverTarget = null; // the trigger under the pointer
let hoverP = false; // the pointer is over the preview
let focusTarget = null; // the trigger holding keyboard focus
let openTimer = 0;
let closeTimer = 0;
let scrolling = false;
let scrollTimer = 0;
let token = 0;
let cacheGen = -1;
const cache = new Map();

// ---------------------------------------------------------------- triggers
/* The trigger an event target belongs to. A navigator life row's trigger is its
   treeitem, which is what takes focus and carries aria-describedby. */
export function triggerOf(node) {
  if (!node || node.nodeType !== 1) return null;
  if (!stream.contains(node) && !tree.contains(node)) return null;
  const hit = node.closest(TRIGGERS);
  if (hit) return hit.classList.contains("life") ? hit.parentElement : hit;
  return node.matches(".lifeitem[data-life]") ? node : null;
}

function anchorOf(src) {
  return src.classList.contains("lifeitem") ? src.firstElementChild : src;
}

function held() {
  if (!opener) return false;
  return hoverTarget === opener || hoverP || focusTarget === opener;
}

// ---------------------------------------------------------------- open and close
function open(src) {
  if (!src.isConnected) return;
  clearTimeout(openTimer);
  clearTimeout(closeTimer);
  if (opener === src && !pv.hidden) {
    placePreview();
    return;
  }
  release();
  opener = src;
  src.setAttribute("aria-describedby", pv.id);
  src.classList.add("previewing");
  token += 1;
  fill(src, token);
  pv.hidden = false;
  placePreview();
}

function release() {
  if (opener) {
    opener.removeAttribute("aria-describedby");
    opener.classList.remove("previewing");
  }
  opener = null;
  hoverP = false;
}

/* Close the open preview. A pending hover open for another trigger is left running:
   the old preview's grace period ends before the new trigger's 350 ms have. */
function close() {
  clearTimeout(closeTimer);
  token += 1;
  release();
  pv.hidden = true;
  pv.classList.remove("away");
  inner.replaceChildren();
}

/* The all-conditions close: 300 ms after the last hold ends, and only if none has
   come back in the meantime. */
function maybeClose() {
  clearTimeout(closeTimer);
  closeTimer = setTimeout(() => {
    if (!held()) close();
  }, CLOSE_GRACE);
}

/* Escape: close the open preview at once without moving focus or the pointer.
   Returns whether there was one to close. */
export function dismissPreview() {
  clearTimeout(openTimer);
  if (!opener) return false;
  close();
  return true;
}

/* Close for a reason outside the preview's own holds: a pin, a view change, a host
   change. */
export function closePreview() {
  clearTimeout(openTimer);
  hoverTarget = null;
  close();
}

// ---------------------------------------------------------------- events
function enter(src) {
  hoverTarget = src;
  clearTimeout(openTimer);
  if (opener === src) {
    clearTimeout(closeTimer);
    return;
  }
  if (scrolling) return;
  openTimer = setTimeout(() => {
    if (hoverTarget !== src || scrolling) return;
    // A preview held by focus takes precedence over pointer movement elsewhere.
    if (opener && focusTarget === opener && opener !== src) return;
    open(src);
  }, HOVER_OPEN);
}

function leave(src) {
  if (hoverTarget === src) hoverTarget = null;
  clearTimeout(openTimer);
  if (opener === src) maybeClose();
}

function onPointerOver(event) {
  if (event.pointerType === "touch") return;
  const src = triggerOf(event.target);
  if (!src || src === triggerOf(event.relatedTarget)) return;
  enter(src);
}

function onPointerOut(event) {
  const src = triggerOf(event.target);
  if (!src || src === triggerOf(event.relatedTarget)) return;
  leave(src);
}

/* Keyboard focus opens at once. Focus from a pointer press does not: the pointer's
   own hover already governs that preview, and the press activates the row. */
function onFocusIn(event) {
  const src = triggerOf(event.target);
  if (!src || src !== event.target) return;
  if (!src.matches(":focus-visible")) return;
  focusTarget = src;
  open(src);
}

function onFocusOut(event) {
  const src = triggerOf(event.target);
  if (!src || src !== event.target) return;
  if (focusTarget === src) focusTarget = null;
  if (opener === src) maybeClose();
}

/* Scrolling suppresses hover opens and closes a preview held only by hover, since its
   trigger has moved from under the pointer; a focus-held preview follows its trigger. */
function onScroll() {
  scrolling = true;
  clearTimeout(scrollTimer);
  scrollTimer = setTimeout(() => {
    scrolling = false;
  }, 150);
  clearTimeout(openTimer);
  if (!opener) return;
  if (focusTarget === opener) {
    placePreview();
    return;
  }
  hoverTarget = null;
  close();
}

for (const root of [stream, tree]) {
  root.addEventListener("pointerover", onPointerOver);
  root.addEventListener("pointerout", onPointerOut);
  root.addEventListener("focusin", onFocusIn);
  root.addEventListener("focusout", onFocusOut);
  root.addEventListener("scroll", onScroll, { passive: true });
  // A trigger removed by a redraw makes its preview invalid.
  new MutationObserver(() => {
    if (opener && !opener.isConnected) {
      if (focusTarget === opener) focusTarget = null;
      if (hoverTarget === opener) hoverTarget = null;
      close();
    }
  }).observe(root, { childList: true, subtree: true });
}
pv.addEventListener("pointerenter", () => {
  hoverP = true;
  clearTimeout(closeTimer);
});
pv.addEventListener("pointerleave", () => {
  hoverP = false;
  maybeClose();
});
window.addEventListener("resize", () => placePreview());

// ---------------------------------------------------------------- placement
function threeLane(row) {
  const acts = row.closest(".lane.acts");
  const body = row.closest(".tb-b");
  const say = body && body.querySelector(".lane.say");
  if (!acts || !say) return false;
  return acts.getBoundingClientRect().left >= say.getBoundingClientRect().right;
}

/* Left of the action list in the three-lane layout, right of a navigator row,
   otherwise below the row or above it near the viewport bottom. It never covers its
   opener and stays inside the viewport; its ::before bridge spans the gap. */
export function placePreview() {
  if (!opener || pv.hidden) return;
  if (!opener.isConnected) {
    close();
    return;
  }
  const r = anchorOf(opener).getBoundingClientRect();
  const inTree = tree.contains(opener);
  const box = (inTree ? tree : stream).getBoundingClientRect();
  pv.classList.toggle("away", !(r.height > 0 && r.bottom > box.top && r.top < box.bottom));
  inner.style.maxHeight = "";
  const vw = window.innerWidth;
  const vh = window.innerHeight;
  const w = pv.offsetWidth;
  let h = pv.offsetHeight;
  let left;
  let top;
  let side = null;
  const cap = (room) => {
    if (h <= room) return;
    inner.style.maxHeight = `${Math.max(room - (pv.offsetHeight - inner.offsetHeight), 0)}px`;
    h = room;
  };
  const beside = (x) => {
    cap(vh - 2 * EDGE);
    left = x;
    top = Math.min(Math.max(EDGE, r.top), vh - h - EDGE);
  };
  if (inTree && r.right + GAP + w <= vw - EDGE) {
    beside(r.right + GAP);
    side = "right";
  } else if (opener.classList.contains("arow") && threeLane(opener) && r.left - GAP - w >= EDGE) {
    beside(r.left - GAP - w);
    side = "left";
  }
  if (!side) {
    left = Math.min(Math.max(EDGE, r.left), vw - w - EDGE);
    const below = vh - EDGE - (r.bottom + GAP);
    const above = r.top - GAP - EDGE;
    if (h <= below || below >= above) {
      side = "below";
      cap(below);
      top = r.bottom + GAP;
    } else {
      side = "above";
      cap(above);
      top = r.top - GAP - h;
    }
  }
  pv.dataset.side = side;
  pv.style.left = `${Math.round(left)}px`;
  pv.style.top = `${Math.round(top)}px`;
}

// ---------------------------------------------------------------- content
function head(title, facts, plain) {
  const ph = el("div", "ph");
  ph.append(el("b", plain ? "plain" : null, title));
  if (facts) ph.append(el("span", "dim", facts));
  return ph;
}

function label(strong, rest) {
  const node = el("div", "lbl num");
  if (strong) node.append(el("strong", null, strong));
  if (rest) node.append(strong ? ` · ${rest}` : rest);
  return node;
}

/* What the preview shows of a bounded text: some of its lines, or, when one long line
   was cut at the character bound (the server marks the cut with …), its first characters. */
function showing(part) {
  if (!part || part.text == null) return null;
  if (part.lines_shown < part.lines_total) {
    return `showing ${count(part.lines_shown)} of ${plural(part.lines_total, "line", "lines")}`;
  }
  if (part.text.endsWith("…")) return `showing the first ${plural([...part.text].length - 1, "character", "characters")}`;
  return null;
}

function text(value, cls) {
  return el("pre", cls || null, value);
}

/* Only rows whose activation pins show the hint; navigator rows bring their entry to the
   reading line instead. */
function hint(parts, src) {
  if (src && tree.contains(src)) return;
  parts.push(el("div", "hint", HINT));
}

function setContent(parts) {
  inner.replaceChildren(...parts);
  placePreview();
}

function lifeOf(src) {
  const block = src.closest(".tb");
  return block ? ITEM.get(block) : null;
}

/* What a trigger previews: a call, an entry, or a navigator life row's own facts. */
function describe(src) {
  if (src.classList.contains("lifeitem")) return { life: S.lives.get(src.dataset.life) || null };
  if (src.classList.contains("arow")) {
    const id = src.dataset.call;
    const at = id.lastIndexOf(":call:");
    return { key: id.slice(0, at), call: Number(id.slice(at + 6)), turn: lifeOf(src) };
  }
  return { key: src.dataset.key, call: null, nav: tree.contains(src) ? src.dataset.kind : null };
}

function fill(src, my) {
  const what = describe(src);
  if (!what.key) {
    setContent(lifeParts(what.life));
    return;
  }
  if (cacheGen !== S.gen) {
    cache.clear();
    cacheGen = S.gen;
  }
  const id = `${S.rev}|${what.key}|${what.call || ""}`;
  const known = cache.get(id);
  if (known) {
    setContent(partsFor(src, what, known));
    return;
  }
  setContent([el("div", "lbl", "Loading preview")]);
  const gen = S.gen;
  api(query("/api/preview", { host: S.host, rev: S.rev, key: what.key, call: what.call }), { channel: "preview" })
    .then((res) => {
      if (gen !== S.gen) return;
      cache.set(id, res);
      if (my === token && opener === src) setContent(partsFor(src, what, res));
    })
    .catch((err) => {
      if (aborted(err) || my !== token || opener !== src) return;
      setContent([el("div", "lbl fault", "Couldn't load preview")]);
    });
}

function partsFor(src, what, res) {
  if (what.call) return callParts(what, res);
  if (src.classList.contains("attempt") || what.nav === "attempt") return attemptParts(src, res);
  if (what.nav === "turn") return turnParts(src, res);
  return entryParts(src, res);
}

function where(result, ordinal) {
  if (result.life_ordinal != null && result.life_ordinal !== ordinal) {
    return `${lifeName(result.life_ordinal)} · Turn ${result.turn}`;
  }
  return `Turn ${result.turn}`;
}

function editLine(edit) {
  const size = `+${edit.added ?? 0} −${edit.removed ?? 0}`;
  if (edit.kind !== "source") return label("Self-edit", `line edit · ${size}`);
  if (!edit.against) return label("Self-edit", `${size} · No earlier recorded write`);
  const against = `${lifeName(edit.against.life_ordinal)}, Turn ${edit.against.turn}`;
  return label("Self-edit", `${size} against the previous recorded write (${against})`);
}

function callParts(what, res) {
  const turn = what.turn;
  const facts = [];
  if (turn) {
    facts.push(`${lifeName(turn.life_ordinal)} · Turn ${turn.turn}`);
    facts.push(`call ${what.call} of ${turn.actions.length}`);
  } else {
    facts.push(`call ${what.call}`);
  }
  const parts = [head(res.name, facts.join(" · "))];
  if (res.edit) parts.push(editLine(res.edit));
  const args = res.args || {};
  const shown = showing(args);
  parts.push(label("Arguments", shown || plural(args.chars || 0, "character", "characters")));
  parts.push(text(args.text || ""));
  const result = res.result || { state: "none" };
  if (result.state === "paired") {
    const rest = [`first recorded in ${where(result, turn ? turn.life_ordinal : null)}`];
    const more = showing(result);
    if (more) rest.push(more);
    parts.push(label("Result", rest.join(" · ")));
    parts.push(text(result.text == null ? "" : result.text, "res"));
  } else {
    parts.push(label("Result", RESULT_STATES[result.state] || RESULT_STATES.none));
  }
  hint(parts, null);
  return parts;
}

function entryTime(src) {
  const item = ITEM.get(src);
  if (item && item.epoch != null) return `${hms(item.epoch)} UTC`;
  const time = src.querySelector(".t");
  return time ? time.textContent : "";
}

function attemptParts(src, res) {
  const turn = lifeOf(src);
  const nav = tree.contains(src);
  const n = nav ? src.querySelector(".x").textContent.match(/attempt (\d+)/) : null;
  const attempt = src.classList.contains("attempt")
    ? (turn && turn.refused.find((r) => r.key === src.dataset.key)) || null
    : null;
  const number = attempt ? attempt.attempt : n ? n[1] : null;
  const facts = [];
  if (turn) facts.push(`${lifeName(turn.life_ordinal)} · Turn ${turn.turn}`);
  else if (nav) facts.push(navPlace(src));
  if (attempt) facts.push(`${hms(attempt.epoch)} UTC`);
  else if (nav) facts.push(entryTime(src));
  const parts = [head(number ? `Attempt ${number}` : "Attempt", facts.filter(Boolean).join(" · "), true)];
  const outcome = el("div", "lbl");
  outcome.append(el("strong", res.outcome === "Reply recorded" ? null : "fault", res.outcome));
  if (res.outcome !== "Reply recorded" && res.outcome !== "No reply recorded") outcome.append(" · no reply recorded");
  parts.push(outcome);
  if (res.error) parts.push(text(res.error));
  if (res.reasoning) {
    parts.push(label("Reasoning", showing(res.reasoning)));
    parts.push(text(res.reasoning.text));
  }
  hint(parts, src);
  return parts;
}

function navPlace(src) {
  const item = src.closest(".lifeitem");
  const life = item ? S.lives.get(item.dataset.life) : null;
  const n = src.querySelector(".n");
  const turn = n && n.textContent ? ` · Turn ${n.textContent}` : "";
  return life ? `${lifeName(life.ordinal)}${turn}` : "";
}

function turnParts(src, res) {
  const n = src.querySelector(".n");
  const item = src.closest(".lifeitem");
  const life = item ? S.lives.get(item.dataset.life) : null;
  const facts = [life ? lifeName(life.ordinal) : null, entryTime(src), res.outcome].filter(Boolean);
  const parts = [head(n && n.textContent ? `Turn ${n.textContent}` : "Turn", facts.join(" · "), true)];
  if (res.reasoning) {
    parts.push(label("Reasoning", showing(res.reasoning)));
    parts.push(text(res.reasoning.text));
  } else {
    parts.push(label(null, "No reasoning recorded"));
    if (res.reply) {
      parts.push(label("Output", showing(res.reply)));
      parts.push(text(res.reply.text));
    }
  }
  if (res.error) parts.push(text(res.error));
  return parts;
}

function entryParts(src, res) {
  const item = ITEM.get(src);
  const title = item ? rowTitle(item) : ROW_TAGS[res.kind] || "Entry";
  const facts = [entryTime(src)];
  if (item && item.life) facts.push(`recorded during ${lifeName(S.ordinals.get(item.life))}`);
  else if (!item) facts.push(navPlace(src));
  const parts = [head(title, facts.filter(Boolean).join(" · "), true)];
  if (res.prompt) {
    parts.push(label("Request", ["last message", showing(res.prompt)].filter(Boolean).join(" · ")));
    parts.push(text(res.prompt.text));
  }
  if (res.reply) {
    parts.push(label("Reply", showing(res.reply)));
    parts.push(text(res.reply.text, "res"));
  } else if (res.kind !== "unreadable") {
    parts.push(label(null, res.outcome));
  }
  if (res.error) parts.push(text(res.error));
  hint(parts, src);
  return parts;
}

const SUMMARY_STATES = {
  recording: "Summary is written when this life ends",
  no_entries: "No indexed entries for this life",
  withdrawn: "Summary withdrawn: this life no longer has an ending tombstone",
  absent: "No summary written",
};

function lifeParts(life) {
  if (!life) return [el("div", "lbl", "Couldn't load preview")];
  const facts = [ending(life)];
  if (life.empty) facts.push(span(life.began_epoch, life.ended_epoch));
  else facts.push(span(life.first_epoch, life.last_epoch));
  if (life.empty) facts.push("No indexed entries");
  else facts.push(plural(life.turns, "turn", "turns"));
  if (life.self_edits) facts.push(plural(life.self_edits, "self-edit", "self-edits"));
  if (life.errors) facts.push(plural(life.errors, "error", "errors"));
  if (life.inexact) facts.push("Boundaries inexact");
  const parts = [head(lifeName(life.ordinal), facts.join(" · "), true)];
  const line = el("div", "lbl acc");
  if (life.accomplishment) {
    line.append(el("span", "ailabel", "AI"), " ", clip(life.accomplishment, 400));
  } else {
    line.append(SUMMARY_STATES[life.summary_status] || "No summary written");
  }
  parts.push(line);
  return parts;
}
