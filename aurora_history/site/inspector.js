/* The inspector: one pinned item at a time, a tool call or one of an entry's evidence
   items (Input received, Request as sent, Record details, Raw JSON), with its own
   identity independent of the reading position and a pin history for Back. A response
   for a pin that is no longer the open one is dropped, so a late answer can never
   reopen a closed inspector or replace a newer pin. */
import { $, button, clip, count, el, esc, hm, lifeName, plural, stream } from "./dom.js";
import { aborted, api, fitLayout, query, replaceUrl, S } from "./app.js";
import { goTo, readingLine, ROW_TAGS } from "./stream.js";
import { closePreview } from "./preview.js";
import { showView } from "./overview.js";
// ---------------------------------------------------------------- constants
export const ITEMS = {
  input: "Input received",
  request: "Request as sent",
  details: "Record details",
  raw: "Raw JSON",
};
const PIN = /^([0-9a-f]{64}(?:~[0-9]+)?):(?:call:([0-9]+)|(input|request|details|raw))$/;
const RESULT_STATES = {
  none: "No result indexed",
  unmatched: "Result not matched",
  ambiguous: "Result cannot be matched uniquely",
};
const GROUPS = [
  ["new", "First observed here"],
  ["shown_differently", "Shown differently in this request"],
  ["ambiguous", "Occurrence ambiguous"],
];

const insp = $("insp");
const title = $("insp-title");
const body = $("insp-body");
const status = $("insp-status");
let token = 0;
let loads = []; // the initial page loads of the fields being rendered
let wrap = true;
let detailsGen = -1;
const detailsCache = new Map();

// ---------------------------------------------------------------- pins
/* A pin names an entry and one item within it: <key>:call:<pos>, or <key>:<item>. */
export function parsePin(id) {
  const match = PIN.exec(String(id || ""));
  if (!match) return null;
  return { key: match[1], call: match[2] ? Number(match[2]) : null, item: match[3] || "call" };
}

export function currentPin() {
  return S.pins.length ? S.pins[S.pins.length - 1] : null;
}

/* The pages loaded in the open pin's fields, for a pinpage link: the most loaded in any
   one field, or what a pinpage link asked for while it is still loading. */
export function pinPages(top) {
  if (!top) return 1;
  return Math.max(top.want || 1, ...Object.values(top.pages || {}), 1);
}

export function pinOpener() {
  const top = currentPin();
  return top && top.opener && top.opener.isConnected ? top.opener : null;
}

/* Pin one item. It replaces the inspector's content, adds to the pin history, appears in
   Copy link, and never changes the reading position. */
export function pin(id, opener, origin, opts) {
  const parsed = parsePin(id);
  if (!parsed) return false;
  closePreview();
  const top = currentPin();
  if (top && top.id === id) {
    if (opener) top.opener = opener;
    if (origin) top.origin = origin;
  } else {
    // The pin being left keeps its place, so Back returns to it as it was read.
    if (top && !insp.hidden) top.scroll = body.scrollTop;
    const life = opener && opener.closest("[data-life]") ? opener.closest("[data-life]").dataset.life : null;
    const want = opts && opts.pages > 1 ? opts.pages : null;
    S.pins.push({
      id,
      opener: opener || null,
      origin: origin || null,
      name: pinName(id, parsed),
      life,
      pages: {}, // field -> pages loaded
      want, // pages to load in each field, from a pinpage link
      scroll: 0,
      ...parsed,
    });
  }
  insp.hidden = false;
  markPinned();
  fitLayout();
  replaceUrl();
  render();
  if (!opts || opts.focus !== false) title.focus({ preventScroll: true });
  return true;
}

export function markPinned() {
  for (const node of stream.querySelectorAll(".arow.pinned")) node.classList.remove("pinned");
  const top = currentPin();
  if (!top || top.call == null || insp.hidden) return;
  const row = stream.querySelector(`.arow[data-call="${esc(top.id)}"]`);
  if (row) row.classList.add("pinned");
}

/* What Back names a pin by: its tool's name from the mounted action row, else its call
   position, or the evidence item's name. Never a render's result, which may go stale. */
function pinName(id, parsed) {
  if (parsed.call == null) return ITEMS[parsed.item];
  const row = stream.querySelector(`.arow[data-call="${esc(id)}"]`);
  const name = row && row.querySelector(".nm");
  return name ? name.textContent : `call ${parsed.call}`;
}

/* A pin= link: pin the item, with its row as the opener when that row is mounted. */
export function restorePin(id, opts) {
  const parsed = parsePin(id);
  if (!parsed) return;
  const key = esc(id);
  let opener = stream.querySelector(`.arow[data-call="${key}"], [data-pin="${key}"]`);
  if (!opener && parsed.item === "details") {
    opener = stream.querySelector(`.between[data-key="${esc(parsed.key)}"]`);
  }
  pin(id, opener, null, opts);
}

/* Whether focus can land on a node: on the page, laid out, outside the inspector and
   not inside the stream while Overview makes it inert. */
function focusable(node) {
  return !!node && node.isConnected && !insp.contains(node) && !node.closest("[inert]")
    && node.getClientRects().length > 0;
}

/* Where focus returns on close: the open pin's opener, found again by the pin's identity
   when a redraw or eviction replaced it, else that pin's block heading. Never an older
   pin's opener. */
function returnTarget(top) {
  if (!top) return null;
  if (focusable(top.opener)) return top.opener;
  const id = esc(top.id);
  const key = esc(top.key);
  let node = stream.querySelector(`.arow[data-call="${id}"], .tb-f [data-pin="${id}"], .attempt[data-pin="${id}"]`);
  if (!node && top.item === "details") node = stream.querySelector(`.between[data-key="${key}"], .attempt[data-key="${key}"]`);
  if (focusable(node)) return node;
  const block = stream.querySelector(`.tb[data-key="${key}"]`)
    || (stream.querySelector(`.attempt[data-key="${key}"]`) || { closest: () => null }).closest(".tb");
  const heading = block && block.querySelector("h3");
  return focusable(heading) ? heading : null;
}

/* With no opener to return to: in Overview the pin's life card, else Overview's heading;
   in Turns the reading position's heading; the reader heading as the last resort. */
function fallbackFocus(top) {
  const candidates = [];
  if (S.view === "overview") {
    const card = top && top.life ? $("overview").querySelector(`.ov-life[data-life="${esc(top.life)}"] h3`) : null;
    candidates.push(card, $("ov-title"), $("tab-ov"));
  } else if (S.pos && S.pos.el && S.pos.el.isConnected) {
    candidates.push(S.pos.el.matches("button") ? S.pos.el : S.pos.el.querySelector("h3") || S.pos.el);
  }
  candidates.push($("crumb"));
  for (const node of candidates) {
    if (!focusable(node)) continue;
    reveal(node);
    node.focus();
    if (document.activeElement === node) return;
  }
}

/* Closing is an explicit action, so a return target scrolled out of view is brought
   back into it first: in the stream to the reading line, clear of its block's sticky
   header; in Overview just below the sticky coverage line. */
function reveal(node) {
  const pane = node.closest("#stream, #overview");
  if (!pane) return;
  const box = pane.getBoundingClientRect();
  const r = node.getBoundingClientRect();
  let clear = 0;
  if (pane === stream) {
    const block = node.closest(".tb");
    const head = block && !stream.classList.contains("unstick") ? block.querySelector(".tb-h") : null;
    if (head && !head.contains(node)) clear = head.offsetHeight;
  } else if ($("ov-cov")) {
    clear = $("ov-cov").offsetHeight;
  }
  if (r.top >= box.top + clear && r.bottom <= box.bottom) return;
  const want = pane === stream ? Math.max(readingLine(), clear + 8) : clear + 12;
  pane.scrollTop += r.top - box.top - want;
}

export function closeInspector(opts) {
  if (insp.hidden) return;
  const top = currentPin();
  const target = returnTarget(top);
  token += 1;
  S.pins = [];
  insp.hidden = true;
  markPinned();
  body.replaceChildren();
  status.textContent = "";
  fitLayout();
  if (opts && opts.silent) return;
  replaceUrl();
  if (opts && opts.keepFocus) return;
  if (target) {
    reveal(target);
    target.focus();
  }
  if (!target || document.activeElement !== target) fallbackFocus(top);
}

function back() {
  if (S.pins.length < 2) return;
  S.pins.pop();
  markPinned();
  replaceUrl();
  render();
  title.focus({ preventScroll: true });
}

function bringToLine(entry) {
  if (S.view === "overview") showView("turns", { reposition: false });
  goTo({ entry }, {});
}

// ---------------------------------------------------------------- loading
function stale(my) {
  return my !== token || insp.hidden;
}

function details(key) {
  if (detailsGen !== S.gen) {
    detailsCache.clear();
    detailsGen = S.gen;
  }
  const id = `${S.rev}|${key}`;
  if (!detailsCache.has(id)) {
    const promise = api(query("/api/entry", { host: S.host, rev: S.rev, key }));
    detailsCache.set(id, promise);
    promise.catch(() => detailsCache.delete(id));
  }
  return detailsCache.get(id);
}

function field(key, name, page) {
  return api(query("/api/field", { host: S.host, rev: S.rev, key, field: name, page }));
}

function nameOf(entry) {
  return entry.name || (entry.call != null ? `call ${entry.call}` : ITEMS[entry.item]);
}

function titleFor(top, d) {
  const parts = [d.life_ordinal != null ? lifeName(d.life_ordinal) : d.life ? "Life" : "Unplaced entries"];
  if (d.turn != null) {
    parts.push(`Turn ${d.turn}`);
    if (d.attempt_count > 1) parts.push(`attempt ${d.attempt} of ${d.attempt_count}`);
  } else {
    parts.push(`${ROW_TAGS[d.kind] || "Entry"}${d.epoch == null ? "" : ` ${hm(d.epoch)}`}`);
  }
  if (top.call != null) {
    const action = d.actions.find((a) => a.pos === top.call);
    parts.push(action ? action.name : `call ${top.call}`, `call ${top.call} of ${d.actions.length}`);
  } else {
    parts.push(ITEMS[top.item]);
  }
  return parts.join(" · ");
}

// ---------------------------------------------------------------- rendering
async function render() {
  const top = currentPin();
  if (!top) return;
  token += 1;
  const my = token;
  body.replaceChildren();
  // A copy still running for the item this replaces never reports into the new one.
  status.textContent = "";
  body.classList.toggle("nowrap", !wrap);
  title.textContent = top.origin || "Pinned record";
  body.append(controls(top));
  const loading = el("p", "dim", "Loading");
  body.append(loading);
  let d;
  try {
    d = await details(top.key);
  } catch (err) {
    if (stale(my) || aborted(err)) return;
    loading.className = "fault";
    if (err.status === 404) {
      loading.textContent = "Exact record unavailable: this entry is not in the indexed history";
    } else {
      loading.textContent = "Couldn't load this record";
      loading.append(" · ", button("linkish", "Retry", render));
    }
    return;
  }
  if (stale(my)) return;
  title.textContent = titleFor(top, d);
  if (d.life) top.life = d.life;
  loading.remove();
  const parts = { call: renderCall, input: renderInput, request: renderRequest, details: renderDetails, raw: renderRaw };
  loads = [];
  parts[top.item](top, d, my);
  body.append(evidence(top));
  // Once its fields hold the pages it had, the pin returns to where it was read.
  const ready = loads;
  loads = [];
  await Promise.allSettled(ready);
  if (stale(my)) return;
  top.want = null;
  if (top.scroll) body.scrollTop = top.scroll;
}

function controls(top) {
  const row = el("div", "row2 insp-nav");
  row.append(button("btn", "Bring to reading line", () => bringToLine(top.key)));
  if (S.pins.length > 1) row.append(button("btn quiet", `Back to ${nameOf(S.pins[S.pins.length - 2])}`, back));
  const toggle = button("btn quiet", "Wrap lines", () => {
    wrap = !wrap;
    toggle.setAttribute("aria-pressed", String(wrap));
    body.classList.toggle("nowrap", !wrap);
  });
  toggle.setAttribute("aria-pressed", String(wrap));
  row.append(toggle);
  return row;
}

/* The links to the entry's other evidence; each pins its item in place of this one. */
function evidence(top) {
  const nav = el("div", "tb-f ilinks");
  nav.setAttribute("aria-label", "Evidence");
  for (const [item, text] of Object.entries(ITEMS)) {
    if (top.item === item) continue;
    const id = `${top.key}:${item}`;
    const link = button(null, text, () => pin(id, link, null));
    link.dataset.pin = id;
    nav.append(link);
  }
  return nav;
}

/* One recorded field, paged at 16,384 characters, with Load more, Copy full text (every
   page) and Download. */
function fieldBlock(heading, key, name, my, top) {
  const section = el("section", "ifield");
  const head = el("div", "ifh");
  const h = el("h3", null, heading);
  h.tabIndex = -1;
  const meta = el("span", "dim num", "Loading");
  head.append(h, meta);
  const tools = el("div", "row2 tools");
  const copy = button("btn small", "Copy full text", () => copyAll(key, name, copy, my));
  const download = el("a", "btn small", "Download full text");
  download.href = query("/api/download", { host: S.host, key, field: name });
  download.setAttribute("download", "");
  tools.append(copy, download);
  const pre = el("pre");
  const more = button("btn small", "Load more");
  more.hidden = true;
  const note = el("span", "fault");
  section.append(head, tools, pre, more, note);
  let page = 0;
  let total = 1;
  let busy = false;
  // A busy flag rather than disabled: disabling the focused button would drop focus.
  const load = async () => {
    if (busy) return false;
    busy = true;
    more.setAttribute("aria-disabled", "true");
    note.textContent = "";
    try {
      const res = await field(key, name, page + 1);
      if (stale(my)) return false;
      page = res.page;
      total = res.pages;
      if (top) {
        const before = pinPages(top);
        top.pages[name] = page;
        if (top === currentPin() && pinPages(top) !== before) replaceUrl();
      }
      // Each later page starts at a marker; Load more hands focus to it, at the text
      // that was just appended rather than the field's distant heading.
      let mark = null;
      if (page > 1) {
        mark = el("span", "pagemark num", `page ${page} of ${res.pages}`);
        mark.tabIndex = -1;
        pre.append(mark);
      }
      pre.append(document.createTextNode(res.text));
      let text = plural(res.chars, "character", "characters");
      if (res.pages > 1) text += page === 1 ? ` · page 1 of ${res.pages}` : ` · pages 1–${page} of ${res.pages}`;
      meta.textContent = text;
      const done = page >= res.pages;
      // Focus on Load more (or a first page's Retry) moves before the control can be
      // hidden: to the marker of the page appended, or, when the field ended on the page
      // it already shows, to the field's own heading beside it, scrolled into view.
      const focused = more.contains(document.activeElement);
      if (mark && focused) mark.focus();
      else if (done && focused) h.focus();
      more.hidden = done;
      more.textContent = `Load more · page ${page + 1} of ${res.pages}`;
      return true;
    } catch (err) {
      if (stale(my)) return false;
      if (page === 0 && err.status === 404) {
        meta.textContent = "No text recorded for this field";
        tools.hidden = true;
        pre.hidden = true;
        return false;
      }
      note.textContent = page === 0 ? "Couldn't load this field" : `Couldn't load page ${page + 1}`;
      more.textContent = "Retry";
      more.hidden = false;
      return false;
    } finally {
      busy = false;
      more.removeAttribute("aria-disabled");
    }
  };
  more.addEventListener("click", load);
  // A pin read before, or opened from a pinpage link, loads the pages it had.
  const want = top ? Math.max(top.pages[name] || 0, top.want || 0, 1) : 1;
  loads.push((async () => {
    let ok = await load();
    while (ok && page < want && page < total) ok = await load();
  })());
  return section;
}

async function copyAll(key, name, control, my) {
  if (control.getAttribute("aria-disabled") === "true") return;
  control.setAttribute("aria-disabled", "true");
  status.textContent = "Copying the full text";
  let message;
  try {
    const first = await field(key, name, 1);
    let text = first.text;
    for (let page = 2; page <= first.pages && !stale(my); page += 1) text += (await field(key, name, page)).text;
    if (stale(my)) return;
    await navigator.clipboard.writeText(text);
    message = `Copied ${plural(first.chars, "character", "characters")}`;
  } catch (err) {
    message = "Couldn't copy the text; Download full text saves the whole field";
  } finally {
    control.removeAttribute("aria-disabled");
  }
  if (!stale(my)) status.textContent = message;
}

function sub(text, cls) {
  return el("p", `insp-sub num${cls ? ` ${cls}` : ""}`, text);
}

function renderCall(top, d, my) {
  const action = d.actions.find((a) => a.pos === top.call);
  if (!action) {
    body.append(sub(`Exact record unavailable: this entry has no call ${top.call}`, "fault"));
    return;
  }
  const line = el("p", "insp-sub ph");
  line.append(el("b", null, action.name));
  if (action.arg) line.append(el("span", "dim", action.arg));
  if (action.self_edit) line.append(el("span", "mk", "Self-edit"));
  body.append(line);
  const result = action.result || { state: "none" };
  if (result.state === "paired") {
    const where = result.life_ordinal != null && result.life_ordinal !== d.life_ordinal
      ? `${lifeName(result.life_ordinal)} · Turn ${result.turn}`
      : `Turn ${result.turn}`;
    body.append(sub(`Result first recorded in ${where}`));
  }
  if (action.edit) body.append(editBlock(top, action, my));
  body.append(fieldBlock("Arguments", top.key, `args:${top.call}`, my, top));
  if (result.state === "paired") {
    body.append(fieldBlock("Result", top.key, `result:${top.call}`, my, top));
  } else {
    const section = el("section", "ifield");
    const head = el("div", "ifh");
    head.append(el("h3", null, "Result"), el("span", "dim", RESULT_STATES[result.state] || RESULT_STATES.none));
    section.append(head);
    body.append(section);
  }
}

/* A self-edit's size. A whole-source write names the previous recorded write it was
   measured against, read from its preview, and can be compared with it; a genesis line
   edit, or a first whole-source write, has nothing to compare with. */
function editBlock(top, action, my) {
  const box = el("div", "iedit");
  const size = `+${action.edit.added ?? 0} −${action.edit.removed ?? 0}`;
  if (action.edit.kind !== "source") {
    box.append(sub(`Self-edit · line edit · ${size}`));
    return box;
  }
  const line = sub(`Self-edit · ${size}`);
  const problem = el("p", "fault");
  problem.hidden = true;
  box.append(line, problem);
  const read = () => {
    api(query("/api/preview", { host: S.host, rev: S.rev, key: top.key, call: top.call }))
      .then((res) => {
        if (stale(my)) return;
        // A Retry that had focus hands it to the line it brought in.
        if (problem.contains(document.activeElement)) {
          line.tabIndex = -1;
          line.focus({ preventScroll: true });
        }
        problem.replaceChildren();
        problem.hidden = true;
        const against = res.edit && res.edit.against;
        if (!against) {
          line.textContent = `Self-edit · ${size} · No earlier recorded write`;
          return;
        }
        const where = `${lifeName(against.life_ordinal)}, Turn ${against.turn}`;
        line.textContent = `Self-edit · ${size} against the previous recorded write (${where})`;
        box.append(compareControl(top, my));
      })
      .catch(() => {
        if (stale(my)) return;
        const hadFocus = problem.contains(document.activeElement);
        problem.replaceChildren("Couldn't load the comparison · ");
        const retry = button("linkish", "Retry", read);
        problem.append(retry);
        problem.hidden = false;
        if (hadFocus) retry.focus({ preventScroll: true });
      });
  };
  read();
  return box;
}

function compareControl(top, my) {
  const box = el("div", "icompare");
  const out = el("div");
  let busy = false;
  const compare = button("btn small", "Compare with previous recorded write", async () => {
    if (busy) return;
    busy = true;
    out.replaceChildren(el("p", "dim", "Loading the comparison"));
    try {
      const res = await api(query("/api/compare", { host: S.host, rev: S.rev, key: top.key, call: top.call }));
      if (stale(my)) return;
      const hadFocus = compare.contains(document.activeElement);
      out.replaceChildren();
      const head = el("h3", null, "Compared with the previous recorded write");
      head.tabIndex = -1;
      out.append(head);
      if (!res.against) {
        out.append(el("p", "dim", "No earlier recorded write"));
      } else {
        out.append(el("p", "dim num", `${lifeName(res.against.life_ordinal)} · Turn ${res.against.turn}`));
        out.append(diffBlock(res.diff));
      }
      compare.remove();
      if (hadFocus) head.focus({ preventScroll: true });
    } catch (err) {
      if (stale(my)) return;
      out.replaceChildren(el("p", "fault", "Couldn't load the comparison"));
    } finally {
      busy = false;
    }
  });
  box.append(compare, out);
  return box;
}

function diffBlock(diff) {
  const pre = el("pre", "diff");
  for (const line of String(diff || "").split("\n")) {
    const cls = line.startsWith("+") && !line.startsWith("+++") ? "add"
      : line.startsWith("-") && !line.startsWith("---") ? "del" : null;
    pre.append(el("span", cls, `${line}\n`));
  }
  return pre;
}

export function countsSentence(input) {
  const parts = [`Request sent ${plural(input.sent ?? 0, "message", "messages")}`];
  if (input.prev_sent != null) parts.push(`previous loop request sent ${count(input.prev_sent)}`);
  parts.push(`${count(input.new ?? 0)} first observed here`);
  if (input.not_sent_again != null) parts.push(`${count(input.not_sent_again)} not sent again`);
  return parts.join(" · ");
}

function renderInput(top, d, my) {
  const input = d.input;
  if (!input) {
    body.append(sub(d.kind === "unreadable" ? "Unreadable entry" : "No input is recorded for this entry", "dim"));
    return;
  }
  if (input.identical_to_attempt != null) {
    body.append(sub(`No new input; same request as attempt ${input.identical_to_attempt}`));
  }
  body.append(sub(countsSentence(input)));
  if (d.compact_discards && d.compact_discards.length) {
    const line = el("p", "insp-sub dim num");
    line.append("Recorded compact(discard=true) calls earlier in this life: ");
    d.compact_discards.forEach((call, i) => {
      if (i) line.append(", ");
      const id = `${call.key}:call:${call.pos}`;
      const link = button("linkish", `Turn ${call.turn}`, () => pin(id, link, null));
      line.append(link);
    });
    body.append(line);
  }
  for (const [kind, heading] of GROUPS) {
    const messages = (input.messages || []).filter((m) => m.status === kind);
    if (!messages.length) continue;
    const section = el("section", "ifield");
    const head = el("div", "ifh");
    head.append(el("h3", null, heading), el("span", "dim num", count(messages.length)));
    section.append(head);
    for (const message of messages) section.append(messageBlock(top, message, my));
    body.append(section);
  }
}

function messageBlock(top, m, my) {
  const key = top.key;
  const box = el("div", "msg");
  const facts = [`message ${m.pos}`, m.role];
  if (m.name) facts.push(m.name);
  if (m.tool_call_id) facts.push(m.tool_call_id);
  facts.push(plural(m.chars, "character", "characters"));
  box.append(el("div", "lbl num", facts.join(" · ")));
  if (m.status === "shown_differently" && m.first_text != null) {
    box.append(el("div", "lbl", "First observed as"), el("pre", null, m.first_text));
    box.append(el("div", "lbl", "Shown in this request as"));
  }
  const pre = el("pre", null, m.text);
  box.append(pre);
  if (m.chars > [...(m.text || "")].length) {
    const name = `input:${m.pos}`;
    // A message whose full text was opened before opens again with the pages it had.
    if (top.pages[name]) {
      box.append(fieldBlock(`Message ${m.pos}`, key, name, my, top));
      pre.remove();
      return box;
    }
    const full = button("btn small", `Full text · ${plural(m.chars, "character", "characters")}`, () => {
      const block = fieldBlock(`Message ${m.pos}`, key, name, my, top);
      pre.replaceWith(block);
      full.remove();
      block.querySelector("h3").focus({ preventScroll: true });
    });
    box.append(full);
  }
  return box;
}

function renderRequest(top, d, my) {
  const tools = (d.request && d.request.tools) || [];
  const messages = d.request ? d.request.messages : null;
  const facts = [];
  if (messages != null) facts.push(plural(messages, "message", "messages"));
  facts.push(plural(tools.length, "registered tool", "registered tools"));
  body.append(sub(facts.join(" · "), "dim"));
  body.append(fieldBlock("Request as sent", top.key, "request", my, top));
}

function usageText(usage) {
  if (!usage || typeof usage !== "object") return null;
  const parts = [];
  for (const [name, label] of [["prompt_tokens", "prompt"], ["completion_tokens", "completion"], ["total_tokens", "total"]]) {
    if (typeof usage[name] === "number") parts.push(`${label} ${count(usage[name])}`);
  }
  return parts.length ? `${parts.join(" · ")} tokens` : null;
}

function renderDetails(top, d) {
  const facts = el("dl", "facts num");
  const fact = (name, value) => {
    if (value == null || value === "") return;
    facts.append(el("dt", null, name), el("dd", null, value));
  };
  fact("Entry key", d.key);
  fact("Recorded", d.timestamp || "time not recorded");
  fact("Segment", `${d.segment} · line ${count(d.line)}`);
  fact("Kind", ROW_TAGS[d.kind] || d.kind);
  fact("Stream", d.stream);
  fact("Model", d.model);
  fact("Outcome", d.outcome);
  fact("HTTP status", d.status == null ? null : String(d.status));
  fact("Error", d.error == null ? null : clip(d.error, 2000));
  fact("Usage", usageText(d.usage));
  if (d.request && d.request.messages != null) fact("Request", plural(d.request.messages, "message", "messages"));
  body.append(facts);

  const tools = (d.request && d.request.tools) || [];
  const section = el("section", "ifield");
  const head = el("div", "ifh");
  head.append(el("h3", null, "Registered tools"), el("span", "dim num", count(tools.length)));
  section.append(head);
  if (tools.length) section.append(el("p", "mono", tools.join(", ")));
  const change = d.tools_change;
  if (change) {
    // The change since the previous loop request of this life.
    const list = (names) => (names.length ? names.join(", ") : "none");
    section.append(el("p", null, `Added: ${list(change.added)} · Removed: ${list(change.removed)}`));
  }
  body.append(section);

  if (d.actions && d.actions.length) {
    const calls = el("section", "ifield");
    const callsHead = el("div", "ifh");
    callsHead.append(el("h3", null, "Tool calls"), el("span", "dim num", count(d.actions.length)));
    calls.append(callsHead);
    const list = el("div", "row2");
    for (const action of d.actions) {
      const id = action.id;
      const text = `${action.pos} ${action.name}${action.arg ? ` · ${action.arg}` : ""}`;
      const link = button("btn small", text, () => pin(id, link, null));
      list.append(link);
    }
    calls.append(list);
    body.append(calls);
  }
}

function renderRaw(top, d, my) {
  body.append(fieldBlock("Raw JSON", top.key, "raw", my, top));
}
