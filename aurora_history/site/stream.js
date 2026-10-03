/* The reading stream: blocks rendered from API items, paging at the loaded edges with
   anchored prepends and far-end unmounting, and the reading position at the reading line. */
import {
  button,
  clip,
  count,
  duration,
  el,
  ending,
  ENDINGS,
  esc,
  hm,
  hms,
  lifeName,
  plural,
  sep,
  span,
  stamp,
  stream,
  tree,
} from "./dom.js";
import {
  abortChannels,
  aborted,
  api,
  checkNew,
  hostRow,
  noticeRevisionReplaced,
  noTokenText,
  pushUrl,
  query,
  renderSnapshot,
  replaceUrl,
  revisionGone,
  S,
  switchHost,
} from "./app.js";
import { crumbText, flash, setLoading, statusTimer, updateHeader } from "./header.js";
import { currentPin, pin, pinOpener } from "./inspector.js";
import { followMarker, markNav, onReadingLifeChange, updateFollow } from "./navigator.js";
// ---------------------------------------------------------------- constants
export const STREAM_PAGE = 40;
export const MAX_TURN_BLOCKS = 60;
export const MAX_ROWS = 200;
export const MAX_LIFE_BLOCKS = 40;
export const READ_LINE = 96;
export const BLOCKS = ".lifestart, .tb, .boundary, .unplaced";
export const ENTRY_KEY = /^[0-9a-f]{64}(?:~(?:[2-9]|[1-9][0-9]+))?$/;

// ---------------------------------------------------------------- reading line and anchor
export function readingLine() {
  if (stream.classList.contains("unstick")) return READ_LINE;
  const header = stream.querySelector(".tb-h");
  return Math.max(READ_LINE, header ? header.offsetHeight + 8 : 0);
}

export function readingY() {
  return stream.getBoundingClientRect().top + readingLine();
}

/* Run a DOM change while keeping the reading anchor where it is on screen: the
   anchor's offset from the reading line is measured before and restored after. */
export function preserveAnchor(change) {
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

// ---------------------------------------------------------------- rendering
export const ITEM = new WeakMap();

export function learn(item) {
  if (item.type === "life_start" || item.type === "life_end") {
    rememberLife(item.life);
  } else if (item.type === "turn") {
    S.ordinals.set(item.life, item.life_ordinal);
    S.turnOf.set(item.key, { ordinal: item.life_ordinal, turn: item.turn });
    for (const r of item.refused) S.turnOf.set(r.key, { ordinal: item.life_ordinal, turn: item.turn });
  }
}

export function rememberLife(life) {
  if (!life) return;
  S.lives.set(life.identity, life);
  S.livesByIx.set(life.ix, life);
  S.ordinals.set(life.identity, life.ordinal);
}

export function ordinalOf(identity) {
  if (identity == null) return null;
  const life = S.lives.get(identity);
  if (life) return life.ordinal;
  return S.ordinals.has(identity) ? S.ordinals.get(identity) : null;
}

export function renderItem(item) {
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

export function lifeFacts(life) {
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

export function renderLifeStart(item) {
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

export const ACTIVITY = {
  off: "Worker off",
  queued: "Queued",
  writing: "Writing",
  failed: "Last attempt failed",
  budget: "Budget paused",
};

export function renderSummary(view, life) {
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

export function renderNoSummary(view) {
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

export function renderAiSummary(view, life) {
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

export function entryHref(key) {
  return query("/history", { host: S.host, entry: key });
}

/* A citation chip names the cited turn (T4); an entry outside any turn is named by its
   kind and time once the life's rows are read. Until then it reads Entry, and its
   accessible name carries the start of the key, so no two chips share one name. */
export function citeLabel(key) {
  const at = S.turnOf.get(key);
  if (at) return `T${at.turn}`;
  return S.entryLabels.get(key) || "Entry";
}

export function citeName(key) {
  const at = S.turnOf.get(key);
  if (at) return `Turn ${at.turn}`;
  return S.entryLabels.get(key) || `Entry ${key.slice(0, 8)}`;
}

function labelCite(a) {
  const partial = a.dataset.partial ? " · partly read" : "";
  a.textContent = citeLabel(a.dataset.key) + partial;
  a.setAttribute("aria-label", citeName(a.dataset.key) + (partial ? ", partly read" : ""));
}

export function renderCite(cite, life) {
  if (cite.type === "entry") {
    const a = el("a", "cite");
    a.href = entryHref(cite.key);
    a.dataset.go = "entry";
    a.dataset.key = cite.key;
    if (cite.partial) a.dataset.partial = "1";
    labelCite(a);
    return a;
  }
  if (cite.type === "tombstone") {
    const a = el("a", "cite", "Tombstone");
    a.setAttribute("aria-label", `Tombstone ${cite.label}`);
    let ended = life && life.ending_label === cite.label ? life.identity : null;
    if (!ended) {
      for (const known of S.lives.values()) if (known.ending_label === cite.label) ended = known.identity;
    }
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

/* Entry citations rendered before their turns were learned are relabelled once they are
   known: a life start block is rendered before the turns that follow it. */
export function relabelCites(root) {
  for (const a of root.querySelectorAll("a.cite[data-key]")) labelCite(a);
}

let labelGen = -1;
const labelled = new Set();

/* Lives whose summaries cite entries not yet known have their navigator rows read once
   per workspace (at most 200 rows each), and every chip on the page is relabelled.
   Pairs are [LifeRow, SummaryView]. */
export async function labelCitations(pairs) {
  if (labelGen !== S.gen) {
    labelled.clear();
    labelGen = S.gen;
  }
  const gen = S.gen;
  for (const [life, view] of pairs) {
    const version = view && view.version;
    if (!version || labelled.has(life.identity)) continue;
    const cites = version.paragraphs.flat().flatMap((s) => s.cites || []);
    const unknown = cites.some((c) => c.type === "entry" && !S.turnOf.has(c.key) && !S.entryLabels.has(c.key));
    if (!unknown) continue;
    labelled.add(life.identity);
    try {
      const res = await api(query("/api/turns", { host: S.host, rev: S.rev, life: life.identity, limit: MAX_ROWS }));
      if (gen !== S.gen) return;
      for (const row of res.rows) {
        if (row.turn != null) S.turnOf.set(row.key, { ordinal: life.ordinal, turn: row.turn });
        else S.entryLabels.set(row.key, `${ROW_TAGS[row.kind] || "Entry"} ${hm(row.epoch)}`);
      }
    } catch (err) {
      if (gen !== S.gen) return;
    }
    relabelCites(document);
  }
}

export function ledgerTurn(entry, life) {
  const a = el("a", null, entry.turn == null ? "entry" : `Turn ${entry.turn}`);
  a.href = entryHref(entry.key);
  a.dataset.go = "entry";
  a.dataset.key = entry.key;
  if (entry.turn != null && life) S.turnOf.set(entry.key, { ordinal: life.ordinal, turn: entry.turn });
  return a;
}

export function renderLedger(ledger, life) {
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

export function renderBoundary(item) {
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

export function callsText(n) {
  if (!n) return "no calls";
  return plural(n, "call", "calls");
}

export function outcomeClass(outcome) {
  return outcome === "Reply recorded" ? "ok" : "bad";
}

export function renderTurn(item) {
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

export function renderAttemptLine(item, r) {
  let text = `Attempt ${r.attempt} · ${r.outcome} at ${hms(r.epoch)}`;
  if (r.outcome !== "No reply recorded") text += " · no reply recorded";
  if (r.error) text += ` · ${clip(r.error, 120)}`;
  const line = button("attempt num", text, () => selectAttempt(line, r.key));
  line.dataset.key = r.key;
  line.dataset.pin = `${r.key}:details`;
  return line;
}

export function renderLane(kind, label, field, key, name, absent) {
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
export function continueControl(key, name, pages, target) {
  const box = el("div", "more");
  let page = 1;
  const status = el("span", "fault");
  status.hidden = true;
  let busy = false;
  // A busy flag rather than disabled: disabling the focused button would drop focus.
  const btn = button("btn small", `Continue reading · page 1 of ${pages}`, async () => {
    if (busy) return;
    const gen = S.gen;
    busy = true;
    btn.setAttribute("aria-disabled", "true");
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
      busy = false;
      btn.removeAttribute("aria-disabled");
    }
  });
  box.append(btn, status);
  return box;
}

export function resultLine(action, ordinal) {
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

export function renderActions(item) {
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
    const open = currentPin();
    if (open && open.id === action.id) row.classList.add("pinned");
    row.addEventListener("click", () => {
      pin(action.id, row, `${lifeName(item.life_ordinal)} · Turn ${item.turn} · ${action.name} · call ${action.pos} of ${n}`);
    });
    list.append(row);
  }
  lane.append(list);
  return lane;
}

export function renderFooter(item) {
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

export const ROW_TAGS = { subcall: "Sub-call", stream: "Stream request", unreadable: "Unreadable entry", loop: "Loop entry" };

export function rowTitle(item) {
  const tag = ROW_TAGS[item.kind] || "Entry";
  return item.kind === "stream" && item.stream ? `${tag} · ${item.stream}` : tag;
}

export function renderRow(item) {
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

export function renderUnplaced(item) {
  const node = el("section", "unplaced");
  const h = el("h3", null, "Unplaced entries");
  h.tabIndex = -1;
  node.append(h);
  node.append(el("p", "dim", `${plural(item.count, "entry", "entries")} that cannot be placed in a life, because the entry or a tombstone has no usable time. No life is invented for them.`));
  return node;
}

// ---------------------------------------------------------------- mounting and paging
export const edgeTop = el("div", "edge");
export const edgeBottom = el("div", "edge");
edgeTop.id = "edge-before";
edgeBottom.id = "edge-after";

export function clearStream() {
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

export function buildItems(items) {
  const nodes = document.createDocumentFragment();
  const summaries = [];
  for (const item of items) {
    const block = renderItem(item);
    if (block) nodes.append(block);
    if (item.type === "life_start" && item.summary) summaries.push([item.life, item.summary]);
  }
  relabelCites(nodes);
  if (summaries.length) queueMicrotask(() => labelCitations(summaries));
  return nodes;
}

/* Replace the stream with one page, the neighbourhood of a target. */
export function mountFresh(page) {
  clearStream();
  const st = S.stream;
  st.hasEarlier = !!page.has_earlier;
  st.hasLater = !!page.has_later;
  stream.append(edgeTop, buildItems(page.items), edgeBottom);
  st.mounted = page.items.length > 0;
  renderEdges();
}

export function mountEdge(page, dir) {
  const st = S.stream;
  if (dir === "before") st.hasEarlier = !!page.has_earlier;
  else st.hasLater = !!page.has_later;
  if (!page.items.length) return;
  const nodes = buildItems(page.items);
  if (dir === "before") preserveAnchor(() => edgeTop.after(nodes));
  else edgeBottom.before(nodes);
  evict();
}

export function renderEdges() {
  renderEdge("before");
  renderEdge("after");
}

/* The top edge sits above the reading anchor, so any change to its height is made
   while the anchor is held in place. */
export function renderEdge(dir) {
  if (dir === "before") preserveAnchor(() => drawEdge(dir));
  else drawEdge(dir);
}

export function drawEdge(dir) {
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

export function firstItem() {
  const node = edgeTop.isConnected ? edgeTop.nextElementSibling : null;
  return node && node !== edgeBottom ? node : null;
}

export function lastItem() {
  const node = edgeBottom.isConnected ? edgeBottom.previousElementSibling : null;
  return node && node !== edgeTop ? node : null;
}

export function edgeCursor(dir) {
  const node = dir === "before" ? firstItem() : lastItem();
  return node ? node.dataset.cursor : null;
}

/* Load the next page beyond a loaded edge. A failure leaves a Retry row at that edge and
   never reads as the end of history. Resolves true when a page was mounted. */
export function loadEdge(dir) {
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
export function checkEdges() {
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

export function overBudget() {
  return (
    stream.querySelectorAll(".tb").length > MAX_TURN_BLOCKS ||
    stream.querySelectorAll(".between").length > MAX_ROWS ||
    stream.querySelectorAll(".lifestart, .boundary").length > MAX_LIFE_BLOCKS
  );
}

export function holdsProtected(node) {
  const keep = [S.pos && S.pos.el, document.activeElement, pinOpener()];
  return keep.some((other) => other && node.contains(other));
}

/* Over the mounted budget, unmount blocks from the loaded end farther from the reading
   line, one at a time, and that end becomes loadable again. A block is unmounted only
   beyond four viewport heights from the reading line, so an unmounted edge is never
   close enough to be reloaded at once, and never when it holds the reading anchor,
   focus or the inspector's opener. */
export function evict() {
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

// ---------------------------------------------------------------- reading position
export function blocksList() {
  return stream.querySelectorAll(BLOCKS);
}

/* The block crossing a screen y, by binary search over the mounted blocks. Between-turn
   rows are not blocks: a row crossing the line keeps the surrounding position. */
export function blockAt(y) {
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

export function posFor(node, attempt) {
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

export function memoryOf(pos, offset) {
  return { type: pos.type, life: pos.life, key: pos.key, attempt: pos.attempt, cursor: pos.cursor, offset };
}

export function setPosition(pos) {
  if (!pos) return;
  const previous = S.pos;
  S.pos = pos;
  if (pos.life) S.lifeMemory.set(pos.life, memoryOf(pos, 0));
  markSelection();
  updateHeader();
  markNav();
  if (!previous || previous.life !== pos.life) onReadingLifeChange(pos.life);
  followMarker();
}

export function markSelection() {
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
export function spy() {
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

export function rememberOffset(y) {
  const pos = S.pos;
  if (!pos || !pos.el || !pos.el.isConnected) return;
  const offset = y - pos.el.getBoundingClientRect().top;
  // The anchor's offset from the reading line, kept so a window resize can restore it.
  S.anchor = { el: pos.el, offset };
  if (!pos.life) return;
  const memory = S.lifeMemory.get(pos.life);
  if (memory) memory.offset = Math.max(0, offset);
}

/* After the window is resized or zoomed, put the reading anchor back at its recorded
   offset from the reading line. The reflow has already happened when the resize event
   runs, so the offset is the one recorded before it, never one measured now. */
export function restoreAnchor() {
  const anchor = S.anchor;
  if (!anchor || !anchor.el.isConnected || !S.pos || anchor.el !== S.pos.el) return;
  const offset = Math.min(anchor.offset, Math.max(anchor.el.offsetHeight - 4, 0));
  const delta = anchor.el.getBoundingClientRect().top - (readingY() - offset);
  if (Math.abs(delta) >= 1) stream.scrollTop += delta;
}

export let scrollFrame = 0;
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
export function place(node, offset) {
  const line = readingLine();
  const top = node.getBoundingClientRect().top - stream.getBoundingClientRect().top;
  const want = offset ? line - Math.min(offset, Math.max(node.offsetHeight - 4, 0)) : line - 16;
  stream.scrollTop += top - want;
}

export function focusHeading(node) {
  const target = node.matches("button") ? node : node.querySelector("h3") || node;
  try {
    target.focus({ preventScroll: true });
  } catch (err) {
    target.focus();
  }
}

/* Explicit navigation to a mounted element: place it, make it the position, push or
   replace one history entry, resume following and focus its heading. */
export function bring(node, opts) {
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
  rememberOffset(readingY());
  if (options.push === false) replaceUrl();
  else pushUrl();
  S.following = true;
  updateFollow();
  followMarker();
  if (options.focus !== false) focusHeading(holder);
  checkEdges();
}

export function selectRow(row) {
  bring(row, {});
  pin(`${row.dataset.key}:details`, row, `${crumbText()} · Record details`);
}

export function selectAttempt(line, key) {
  bring(line, { attempt: key });
  pin(`${key}:details`, line, `${crumbText()} · Record details`);
}

export function findMounted(target) {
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

export function targetParams(target) {
  if (target.entry) return { entry: target.entry };
  if (target.life) return { life: target.life, at: target.at || null };
  if (target.latest) return { latest: 1 };
  if (target.unplaced) return { unplaced: 1 };
  return { start: 1 };
}

export function describeTarget(target) {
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

/* Explicit navigation to any target. A mounted target is brought at once; otherwise its
   neighbourhood is loaded while the prior stream stays, with a Loading state that never
   relabels old content as the new position. */
export async function goTo(target, opts) {
  const options = opts || {};
  // Each navigation supersedes the ones before it: their late answers are dropped.
  S.navSeq += 1;
  const seq = S.navSeq;
  if (target.entry && !ENTRY_KEY.test(target.entry)) {
    abortChannels("target");
    setLoading(null);
    if (options.initial || !S.stream.mounted) showMissing(target);
    else flash(missingText(target));
    return false;
  }
  const local = options.reload ? null : findMounted(target);
  if (local) {
    abortChannels("target");
    setLoading(null);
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
    if (aborted(err) || gen !== S.gen || seq !== S.navSeq) return false;
    setLoading(null);
    if (err.status === 400 && target.entry) {
      if (options.initial || !S.stream.mounted) showMissing(target);
      else flash(missingText(target));
      return false;
    }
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
  if (gen !== S.gen || seq !== S.navSeq) return false;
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
export function pinEntry(key) {
  if (!key) return;
  const opener = stream.querySelector(
    `.attempt[data-key="${esc(key)}"], .between[data-key="${esc(key)}"]`,
  );
  if (opener) pin(`${key}:details`, opener, `${crumbText()} · Record details`);
}

export function missingDetail(target) {
  if (target.entry) return "This entry is not in the indexed history";
  if (target.life) return "No life with that identity is in this revision";
  if (target.unplaced) return "There are no unplaced entries in this revision";
  return "This record is not in the indexed history";
}

export function missingText(target) {
  return `Exact record unavailable: ${missingDetail(target).toLowerCase()}`;
}

export function showPanel(title, lines, actions) {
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

export function otherHostButtons() {
  return S.hosts
    .filter((h) => h.n !== S.host)
    .map((h) => button("btn", `Open ${h.label}`, () => switchHost(h.n)));
}

export function showEmptyHost() {
  const lines = [`Host ${S.host} has no indexed history yet.`];
  const row = hostRow(S.host);
  if (row && row.status === "no_token") lines.push(noTokenText(S.host));
  else if (row && row.status === "unreachable") lines.push(`Host ${S.host}'s console is unreachable.`);
  else if (row && row.indexing) lines.push("Indexing is in progress; Check for new records shows entries as they are indexed.");
  showPanel(`Host ${S.host}`, lines, [button("btn", "Check for new records", checkNew), ...otherHostButtons()]);
}

export function showMissing(target) {
  showPanel("Exact record unavailable", [
    missingDetail(target) + (S.rev != null ? ` (revision ${S.rev}).` : "."),
    "No nearby record is substituted. Host and life navigation stay available.",
  ], [button("btn", "Open the earliest indexed life", () => goTo({ start: true }, { push: true }))]);
}

export function showStreamFailure(target) {
  showPanel("Couldn't load the history", [`The reading stream for Host ${S.host} could not be read.`], [
    button("btn", "Retry", () => goTo(target, { initial: true, push: false })),
  ]);
}

export function showHostUnavailable(n) {
  const known = S.hosts.map((h) => h.n);
  const lines = [`Host ${n} is unavailable.`];
  if (known.length) lines.push(`This page serves Host ${known[0]} to Host ${known[known.length - 1]}.`);
  showPanel(`Host ${n}`, lines, otherHostButtons());
  tree.replaceChildren();
}

// ---------------------------------------------------------------- citation clicks
stream.addEventListener("click", async (event) => {
  const link = event.target.closest("[data-go]");
  if (!link || !stream.contains(link)) return;
  if (event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey) return;
  event.preventDefault();
  const kind = link.dataset.go;
  if (kind === "entry") {
    goTo({ entry: link.dataset.key }, {});
  } else if (kind === "tombstone") {
    const seq = S.navSeq;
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
    if (seq !== S.navSeq) return;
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
