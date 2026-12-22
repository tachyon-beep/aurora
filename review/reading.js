"use strict";

// One life as a continuous page: reasoning, reply, each action and the result it returned.
const readingParts = [
  ["reasoning", "Reasoning"],
  ["reply", "Replies"],
  ["action", "Actions"],
  ["result", "Results"],
];
// Kept while the page is open, so turning a page does not reset what the reader chose.
const readingChoice = { hidden: new Set(), expanded: false };
// A phone shows less of a long text and fewer turns at a time.
const phone = window.matchMedia("(max-width: 740px)");
const foldLines = () => (phone.matches ? 7 : 14);
const foldChars = () => (phone.matches ? 420 : 1400);
const PHONE_TURNS = 10;

function foldable(parent, part, label, shown, full, tag = "pre") {
  const box = add(parent, "div", "", "part part-" + part);
  if (label) add(box, "span", label, "part-label");
  const text = add(box, tag, shown.text, "part-text");
  const lines = foldLines();
  const long = shown.text.length > foldChars() || shown.text.split("\n", lines + 1).length > lines;
  const cut = shown.chars > shown.text.length;
  if (!long && !cut) return box;
  const foot = add(box, "div", "", "part-foot");
  if (long) {
    const fold = () => {
      const open = box.classList.toggle("open");
      toggle.textContent = open ? "Show less" : "Show all";
      toggle.setAttribute("aria-expanded", String(open));
    };
    const toggle = button(foot, "", fold);
    box.classList.add("long");
    box.classList.toggle("open", !readingChoice.expanded);
    fold();
    box.setOpen = (open) => {
      if (box.classList.contains("open") !== open) fold();
    };
  }
  if (cut) {
    meta(foot, "First " + number(shown.text.length) + " of " + number(shown.chars) + " characters");
    link(foot, "Full text", full);
  }
  return box;
}

function readingTurn(parent, t, s) {
  const field = (name) => href(s.agent, "activity", { key: t.key, field: name });
  const card = add(parent, "article", "", "read-turn");
  card.dataset.key = t.key;
  card.tabIndex = -1;
  const line = add(card, "div", "", "rowline");
  add(line, "h2", recordName(t));
  add(line, "time", stamp(t.epoch));
  link(line, "Full record", href(s.agent, "activity", { key: t.key }), "record-link");
  if (t.error) add(card, "p", "The request failed: " + t.error, "warn");
  if (t.prompt) foldable(card, "reply", "Asked", t.prompt, field("request"));
  if (t.reasoning) foldable(card, "reasoning", "Reasoning", t.reasoning, field("reasoning"), "div");
  if (t.summary)
    foldable(card, "reasoning", "Reasoning, summarised by the provider", t.summary, field("raw"), "div");
  if (t.reply) foldable(card, "reply", "Reply", t.reply, field("output"), "div");
  for (const call of t.calls) {
    const action = add(card, "section", "", "part-call");
    const head = add(action, "div", "", "rowline part part-action");
    add(head, "strong", call.name, "part-tool");
    if (call.self_edit) add(head, "span", "changes its own code", "tag");
    for (const a of call.arguments) {
      if (!a.text) continue;
      if (a.text.length <= 100 && !a.text.includes("\n") && a.chars === a.text.length)
        add(head, "code", a.name ? a.name + ": " + a.text : a.text, "part-short");
      else foldable(action, "action", a.name, a, field("args:" + call.pos));
    }
    if (call.result) foldable(action, "result", "Result", call.result, field("result:" + call.pos));
    else
      meta(
        add(action, "div", "", "part part-result"),
        call.state === "none" ? "No result is recorded yet." : "The result could not be matched.",
      );
  }
  if (!t.calls.length && !t.reply && !t.error) meta(card, "No reply or action was recorded.");
}

async function readingView(view, s, signal) {
  const { life, after, before, around, turn, at: time } = s.q;
  const req = (path, q) => get(endpoint(s.agent, path, q), signal);
  let target = around;
  if (life && turn && !around) target = (await req("find", { in: life, turn })).key;
  if (time && !around) {
    // The review names a turn by its time. Several records, or none, are a list to choose from.
    const { entries } = await req("activity", { at: time, stream: "core", limit: 2 });
    if (entries.length !== 1 || entries[0].life == null) {
      location.replace(href(s.agent, "activity", { at: time, stream: "core" }));
      return;
    }
    target = entries[0].key;
    history.replaceState(history.state, "", href(s.agent, "read", { around: target }));
  }
  const limit = phone.matches ? PHONE_TURNS : null;
  const data = await req("reading", { life, after, before, around: target, limit });
  // A reader who comes back keeps their place on the page. A new link goes to its turn.
  const jump = target && returnTo == null;
  const go = (q) => (location.hash = href(s.agent, "read", q));
  const at = data.lives.findIndex((l) => l.life === data.life);

  const bar = add(view, "div", "", "read-bar");
  const place = add(bar, "div", "", "tools");
  const chosen = add(add(place, "label", "Life "), "select");
  chosen.setAttribute("aria-label", "Life");
  for (const l of data.lives.slice().reverse())
    option(chosen, l.life, l.ordinal + (l === data.lives.at(-1) && data.open && at === data.lives.length - 1 ? " · current" : ""));
  chosen.value = data.life;
  chosen.onchange = () => go({ life: chosen.value, after: 0 });
  const find = add(place, "form", "", "filters");
  const input = add(add(find, "label", "Turn "), "input");
  input.type = "number";
  input.min = "1";
  input.required = true;
  add(find, "button", "Go").type = "submit";
  find.onsubmit = (e) => {
    e.preventDefault();
    go({ life: data.life, turn: input.value });
  };
  const parts = add(bar, "div", "", "tools");
  const list = document.createElement("div");
  for (const [part, label] of readingParts) {
    const box = add(parts, "label", "", "read-check");
    const check = add(box, "input");
    check.type = "checkbox";
    box.append(label);
    const apply = () => {
      if (check.checked) readingChoice.hidden.delete(part);
      else readingChoice.hidden.add(part);
      list.classList.toggle("hide-" + part, !check.checked);
    };
    check.checked = !readingChoice.hidden.has(part);
    apply();
    check.onchange = apply;
  }
  const expand = button(parts, "", () => {
    readingChoice.expanded = !readingChoice.expanded;
    for (const box of list.querySelectorAll(".part.long")) box.setOpen(readingChoice.expanded);
    name();
  });
  const name = () => (expand.textContent = readingChoice.expanded ? "Collapse all" : "Expand all");
  name();
  meta(parts, "Keys: j next turn, k previous turn").classList.add("read-keys");

  const pager = () => {
    const nav = add(view, "nav", "", "tools read-pager");
    nav.setAttribute("aria-label", "Turns");
    const id = { life: data.life };
    if (data.has_earlier) {
      localLink(nav, s, "First turns", { ...id, after: 0 });
      localLink(nav, s, "Earlier turns", { ...id, before: data.turns[0].seq });
    } else if (at > 0) localLink(nav, s, "Previous life", { life: data.lives[at - 1].life });
    if (data.has_later) {
      localLink(nav, s, "Later turns", { ...id, after: data.turns.at(-1).seq });
      localLink(nav, s, "Latest turns", id);
    } else if (at >= 0 && at < data.lives.length - 1)
      localLink(nav, s, "Next life", { life: data.lives[at + 1].life, after: 0 });
  };
  pager();
  view.append(list);
  list.classList.add("read-list");
  if (turn && !target) empty(list, "No matching turn in this life. Showing its latest turns.");
  if (!data.turns.length) empty(list, "No turns are recorded for this life.");
  for (const t of data.turns) readingTurn(list, t, s);
  if (data.turns.length) pager();
  if (jump)
    requestAnimationFrame(() => {
      if (!signal.aborted) focusTurn(list.querySelector('[data-key="' + CSS.escape(target) + '"]'));
    });
}

function focusTurn(card) {
  if (!card) return;
  card.focus({ preventScroll: true });
  card.scrollIntoView({ block: "start" });
}

document.addEventListener("keydown", (e) => {
  if ((e.key !== "j" && e.key !== "k") || e.ctrlKey || e.metaKey || e.altKey) return;
  if (e.target.closest?.("input, select, textarea")) return;
  const cards = [...document.querySelectorAll(".read-turn")];
  if (!cards.length) return;
  // Continue from the focused turn while it is on screen, otherwise from the one at the top.
  const spot = (card) => card.getBoundingClientRect();
  const focused = cards.indexOf(document.activeElement);
  const seen = focused >= 0 && spot(cards[focused]).bottom > 0 && spot(cards[focused]).top < innerHeight;
  const line = (document.querySelector(".read-bar")?.getBoundingClientRect().bottom ?? 0) + 24;
  const here = seen ? focused : cards.findLastIndex((card) => spot(card).top <= line);
  const next = cards[Math.max(0, here + (e.key === "j" ? 1 : -1))];
  if (next) focusTurn(next);
});
