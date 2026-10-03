/* The reader header: the position crumb, Previous/Next turn and life, the position
   within the life, Copy link and the Loading state. */
import { $, cursorIx, el, ENDINGS, hm, hms, lifeName, stamp, stream } from "./dom.js";
import { api, pageUrl, query, S } from "./app.js";
import {
  bring,
  goTo,
  ITEM,
  lifeFacts,
  loadEdge,
  ordinalOf,
  rememberLife,
  rowTitle,
} from "./stream.js";
import { LIFE_PAGE } from "./navigator.js";
import { overviewCrumb } from "./overview.js";
// ---------------------------------------------------------------- loading state
export function setLoading(text) {
  const node = $("loadstate");
  node.textContent = text || "";
  node.hidden = !text;
}

export let statusTimer = 0;
export function flash(text) {
  setLoading(text);
  clearTimeout(statusTimer);
  statusTimer = setTimeout(() => setLoading(null), 4000);
}

// ---------------------------------------------------------------- position and steps
/* The position's turn number: from its mounted block, or for a position chosen in
   Overview and not yet placed in the stream, from the turns the page has learned. */
export function posTurn(pos) {
  if (!pos) return null;
  const item = pos.el ? ITEM.get(pos.el) : null;
  if (item && item.turn != null) return item.turn;
  const at = S.turnOf.get(pos.attempt) || S.turnOf.get(pos.key);
  return at ? at.turn : null;
}

export function crumbText() {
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
      const turn = posTurn(pos);
      return `${life}${turn == null ? "" : ` · Turn ${turn}`}${refused ? ` · attempt ${refused.attempt}` : ""}`;
    }
    case "entry":
      return `${pos.life ? life : "Unplaced entries"} · ${rowTitle(item)} ${item.epoch == null ? "" : hm(item.epoch)}`.trim();
    case "unplaced":
      return "Unplaced entries";
    default:
      return life;
  }
}

export function updateHeader() {
  renderCrumb();
  renderSteps();
  $("copylink").disabled = !S.pos;
}

export function renderCrumb() {
  const crumb = $("crumb");
  crumb.replaceChildren();
  if (S.host == null) return;
  if (S.view === "overview") {
    overviewCrumb(crumb);
    return;
  }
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
      if (!pos.el) break;
      const tomb = item.tombstone || {};
      small.append(`${ENDINGS[tomb.ending_kind] || "Ending unknown"} · ${stamp(tomb.epoch)}`);
      break;
    }
    case "turn": {
      crumb.append(el("span", null, life));
      const turn = posTurn(pos);
      if (turn != null) {
        arrow();
        crumb.append(el("span", null, `Turn ${turn}`));
      }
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
      if (!pos.el) break;
      if (item.attempt_count > 1) small.append(`attempt ${attemptNo} of ${item.attempt_count} · `);
      small.append(`${hms(epoch)}${epoch == null ? "" : " UTC"} · `);
      small.append(el("b", outcome === "Reply recorded" ? null : "fault", outcome));
      break;
    }
    case "entry": {
      crumb.append(el("span", null, pos.life ? life : "Unplaced entries"));
      if (!pos.el) break;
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

export function adjacentTurn(dir) {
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

export function lifeIx() {
  return S.pos ? cursorIx(S.pos.cursor) : null;
}

/* Whether the next (or previous) turn lies in another life: the button then names the
   crossing. */
export function crossesLife(dir) {
  const pos = S.pos;
  if (!pos) return false;
  const near = adjacentTurn(dir);
  if (near) return near.dataset.life !== pos.life;
  if (pos.type === "unplaced" || !pos.life) return dir < 0;
  const life = S.lives.get(pos.life);
  if (dir > 0) {
    if (pos.type === "life_end") return true;
    if (pos.type === "turn" && life) return posTurn(pos) >= life.turns;
    return !!(life && life.empty);
  }
  if (pos.type === "life_start") return true;
  if (pos.type === "turn") return posTurn(pos) === 1;
  return !!(life && life.empty);
}

export function renderSteps() {
  const pos = S.pos;
  const prev = $("prev");
  const next = $("next");
  const prevLife = $("prevlife");
  const nextLife = $("nextlife");
  const st = S.stream;
  if (!pos) {
    for (const b of [prev, next, prevLife, nextLife]) b.disabled = true;
    $("pos").textContent = "";
    $("stepnote").textContent = "";
    return;
  }
  const nextCross = crossesLife(1);
  const prevCross = crossesLife(-1);
  next.disabled = !adjacentTurn(1) && !st.hasLater;
  prev.disabled = !adjacentTurn(-1) && !st.hasEarlier;
  next.textContent = nextCross && !next.disabled ? "Next life · Turn 1" : "Next turn";
  prev.textContent = prevCross && !prev.disabled ? "Previous life · last turn" : "Previous turn";
  const notes = [];
  if (prev.disabled) notes.push("No earlier turn is indexed");
  if (next.disabled) notes.push("No later turn is indexed");
  const ix = lifeIx();
  const total = S.totalLives;
  const inUnplaced = total != null && ix >= total;
  prevLife.disabled = ix == null || ix <= 0 || total == null;
  nextLife.disabled = ix == null || total == null || ix + 1 >= total || inUnplaced;
  if (ix === 0) notes.push("This is the first indexed life");
  if (total != null && ix + 1 >= total && !inUnplaced) notes.push("This is the last indexed life");
  // Why a step is unavailable, in visible text the disabled buttons are described by.
  $("stepnote").textContent = notes.join(" · ");
  for (const b of [prev, next, prevLife, nextLife]) {
    if (b.disabled) b.setAttribute("aria-describedby", "stepnote");
    else b.removeAttribute("aria-describedby");
  }

  const parts = [];
  const life = S.lives.get(pos.life);
  const turn = pos.type === "turn" ? posTurn(pos) : null;
  if (turn != null) parts.push(life ? `Turn ${turn} of ${life.turns}` : `Turn ${turn}`);
  if (pos.life && total != null && life) parts.push(`${lifeName(life.ordinal)} of ${total}`);
  if (!pos.life) parts.push("Unplaced entries");
  $("pos").textContent = parts.join(" · ");
}

export async function stepTurn(dir) {
  if (!S.pos) return;
  // A newer navigation made while this one waits wins: the step is then dropped.
  const seq = S.navSeq;
  let target = adjacentTurn(dir);
  const edge = dir > 0 ? "after" : "before";
  for (let i = 0; !target && i < 3; i += 1) {
    const can = dir > 0 ? S.stream.hasLater : S.stream.hasEarlier;
    if (!can || !(await loadEdge(edge))) break;
    if (seq !== S.navSeq) return;
    target = adjacentTurn(dir);
  }
  if (seq !== S.navSeq) return;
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
  if (seq !== S.navSeq) return;
  if (!life) {
    flash(dir > 0 ? "No later turn is indexed" : "No earlier turn is indexed");
    return;
  }
  await goTo({ life: life.identity, at: dir > 0 ? null : "end" }, { pick: dir > 0 ? "first" : "last", reload: true });
}

export async function neighbourLifeWithTurns(dir) {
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

export async function lifeAt(ix) {
  if (S.livesByIx.has(ix)) return S.livesByIx.get(ix);
  const node = stream.querySelector(`.lifestart[data-ix="${ix}"]`);
  if (node) return ITEM.get(node).life;
  try {
    const res = await api(query("/api/lives", { host: S.host, rev: S.rev, before: ix + 1, limit: 1 }));
    for (const row of res.lives) rememberLife(row);
  } catch (err) {
    return null;
  }
  return S.livesByIx.get(ix) || null;
}

export async function stepLife(dir) {
  const ix = lifeIx();
  if (ix == null || S.totalLives == null) return;
  const want = Math.min(ix, S.totalLives) + dir;
  if (want < 0 || want >= S.totalLives) {
    flash(dir > 0 ? "This is the last indexed life" : "This is the first indexed life");
    return;
  }
  const seq = S.navSeq;
  const life = await lifeAt(want);
  if (seq !== S.navSeq) return;
  if (life) goTo({ life: life.identity }, {});
}

export async function copyLink() {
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
