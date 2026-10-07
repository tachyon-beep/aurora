/* AI summaries as the stream's life start blocks and Overview's cards both show them:
   the state copy, the summary with its badges and citations, Summary details (what the
   summary covered and what it cites), and the recorded action ledger. One renderer
   serves both places. */
import { button, clip, count, duration, el, hm, plural, sep, stamp } from "./dom.js";
import { api, query, S } from "./app.js";
import { ROW_TAGS } from "./stream.js";
// ---------------------------------------------------------------- constants
export const ACTIVITY = {
  off: "Worker off",
  queued: "Queued",
  writing: "Writing",
  failed: "Last attempt failed",
  budget: "Budget paused",
};
const COVERAGE = { all: "All indexed inputs", partial: "Partial inputs" };
const FRESHNESS = { current: "Current for selected snapshot", older: "Older snapshot" };
const TURN_PAGE = 200;
const TURN_PAGES = 5; // citation labels read at most 1,000 navigator rows of a life

// ---------------------------------------------------------------- states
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

// ---------------------------------------------------------------- the summary
const NO_DETAIL = "coverage details were not recorded for this version";

/* How many of the life's indexed entries the version covered, or null for a version
   stored before that was recorded. */
function detailOf(view) {
  const detail = view.version && view.version.coverage_detail;
  return detail && typeof detail.covered === "number" && typeof detail.expected === "number" ? detail : null;
}

function coveredText(detail) {
  return `${count(detail.covered)} of ${count(detail.expected)} indexed entries covered`;
}

/* The coverage fact: its state and, where recorded, the size of what it covered. */
function coverageText(view) {
  const coverage = COVERAGE[view.coverage];
  if (!coverage) return "Coverage unavailable";
  const detail = detailOf(view);
  return `${coverage} · ${detail ? coveredText(detail) : NO_DETAIL}`;
}

function badges(head, view) {
  const coverage = COVERAGE[view.coverage];
  const detail = detailOf(view);
  // A partial summary says how large its gap is before its accomplishment line is read.
  const text = coverage === COVERAGE.partial && detail ? `${coverage} · ${coveredText(detail)}` : coverage;
  head.append(el("span", coverage === COVERAGE.all ? "badge ok" : coverage ? "badge warn" : "badge old", text || "Coverage unavailable"));
  const freshness = FRESHNESS[view.freshness];
  head.append(el("span", view.freshness === "current" ? "badge ok" : "badge old", freshness || "Freshness unavailable"));
  if (view.activity && view.activity !== "idle") {
    const cls = view.activity === "failed" ? "badge bad" : "badge old";
    head.append(el("span", cls, ACTIVITY[view.activity] || view.activity));
  }
}

function metaLine(version) {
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
  return meta.join(" · ");
}

/* The AI summary: its label, badges and metadata, its paragraphs with citations, and
   Summary details. The accomplishment line is the first sentence of the last paragraph. */
export function renderAiSummary(view, life) {
  const version = view.version;
  const box = el("div", "ai");
  const head = el("div", "ai-h");
  head.append(el("span", "ailabel", "AI summary"), el("span", null, "what it did and accomplished"));
  badges(head, view);
  box.append(head, el("div", "ai-meta num", metaLine(version)));
  const prose = el("div", "prose");
  const paragraphs = version.paragraphs || [];
  paragraphs.forEach((paragraph, pi) => {
    const p = el("p");
    paragraph.forEach((sentence, si) => {
      if (si) p.append(" ");
      const accomplishment = pi === paragraphs.length - 1 && si === 0;
      p.append(accomplishment ? el("span", "acc", sentence.text) : document.createTextNode(sentence.text));
      for (const cite of sentence.cites || []) p.append(renderCite(cite, life));
    });
    prose.append(p);
  });
  box.append(prose, renderDetails(view, life));
  return box;
}

function cited(version) {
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

function sourceItem(c, life) {
  const li = el("li");
  li.append(renderCite({ ...c, partial: false }, life));
  if (c.type === "tombstone") li.append(` ${c.label}`);
  if (c.partial) li.append(" ", el("span", "badge warn", "Partly read"));
  return li;
}

function entryChip(key, life) {
  return renderCite({ type: "entry", key }, life);
}

/* What the summary covered (its stored manifest, and how much of the life that was)
   and, separately, what it cites. Omitted ranges are named by their first and last
   entries, labelled by turn where the turn is known. */
function renderSources(box, version, life) {
  const manifest = version.manifest;
  const detail = detailOf({ version });
  if (Array.isArray(manifest)) {
    const entries = manifest.filter((c) => c.type === "entry");
    const partly = detail ? (detail.partly || []) : entries.filter((c) => c.partial).map((c) => c.key);
    box.append(el("h4", null, "Sources covered"));
    const list = el("ul", "num sources");
    const line = el("li");
    if (detail) line.append(coveredText(detail));
    else line.append(plural(entries.length, "indexed entry", "indexed entries"), ` · ${NO_DETAIL}`);
    list.append(line);
    const omitted = detail ? detail.omitted || [] : [];
    for (const range of omitted) {
      const li = el("li", null, "Omitted: ");
      li.append(entryChip(range.first_key, life));
      if (range.last_key && range.last_key !== range.first_key) li.append(" – ", entryChip(range.last_key, life));
      li.append(` · ${plural(range.count, "entry", "entries")}`);
      list.append(li);
    }
    if (partly.length) {
      const li = el("li", null, "Partly read: ");
      partly.forEach((key, i) => {
        if (i) li.append(", ");
        li.append(entryChip(key, life));
      });
      list.append(li);
    }
    for (const c of manifest.filter((m) => m.type === "tombstone")) list.append(sourceItem(c, life));
    if (manifest.some((c) => c.type === "ledger")) list.append(el("li", null, "Action ledger"));
    box.append(list);
  }
  const shown = cited(version);
  box.append(el("h4", null, `Cited in this summary · ${count(shown.length)}`));
  const list = el("ul", "num sources");
  for (const c of shown) list.append(sourceItem(c, life));
  box.append(list);
}

function renderDetails(view, life) {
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
  fact("Source coverage", coverageText(view));
  fact("Version freshness", FRESHNESS[view.freshness] || "Freshness unavailable");
  fact("Generation", ACTIVITY[view.activity] || "Idle");
  if (view.job) {
    let job = `${view.job.state} · ${plural(view.job.attempts, "attempt", "attempts")}`;
    if (view.job.last_error) job += ` · ${clip(view.job.last_error, 200)}`;
    fact("Last job", job);
  }
  box.append(facts);
  renderSources(box, version, life);
  if (version.ledger) box.append(renderLedger(version.ledger, life));
  return box;
}

/* A ledger citation opens Summary details and the ledger inside it. */
export function openLedger(link) {
  const box = link.closest(".ai");
  const outer = box && box.querySelector("details.sumdetails");
  const ledger = outer && outer.querySelector("details.ledger");
  if (!ledger) return;
  outer.open = true;
  ledger.open = true;
  ledger.querySelector("summary").focus();
}

// ---------------------------------------------------------------- citations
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
    // The cited note's digest: a different version at the boundary is never shown as it.
    if (cite.digest) a.dataset.digest = cite.digest;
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
const reading = new Set();

function chipKeys(version) {
  const keys = new Set();
  for (const sentence of (version.paragraphs || []).flat()) {
    for (const c of sentence.cites || []) if (c.type === "entry") keys.add(c.key);
  }
  for (const c of version.manifest || []) if (c.type === "entry" && c.partial) keys.add(c.key);
  const detail = version.coverage_detail;
  if (detail) {
    for (const range of detail.omitted || []) keys.add(range.first_key).add(range.last_key);
    for (const key of detail.partly || []) keys.add(key);
  }
  keys.delete(undefined);
  keys.delete(null);
  return [...keys];
}

/* Lives whose summaries show entries not yet known have their navigator rows read, a
   page of 200 at a time up to 1,000 rows, and every chip on the page is relabelled. A
   life is marked labelled only after a successful read, so a failure can be retried.
   Pairs are [LifeRow, SummaryView]. */
export async function labelCitations(pairs) {
  if (labelGen !== S.gen) {
    labelled.clear();
    reading.clear();
    labelGen = S.gen;
  }
  const gen = S.gen;
  for (const [life, view] of pairs) {
    const version = view && view.version;
    if (!version || labelled.has(life.identity) || reading.has(life.identity)) continue;
    const keys = chipKeys(version);
    const unknown = () => keys.some((key) => !S.turnOf.has(key) && !S.entryLabels.has(key));
    if (!unknown()) continue;
    reading.add(life.identity);
    let read = true;
    try {
      let after = 0;
      for (let page = 0; page < TURN_PAGES && unknown(); page += 1) {
        const params = { host: S.host, rev: S.rev, life: life.identity, after, limit: TURN_PAGE };
        const res = await api(query("/api/turns", params));
        if (gen !== S.gen) return;
        for (const row of res.rows) {
          if (row.turn != null) S.turnOf.set(row.key, { ordinal: life.ordinal, turn: row.turn });
          else S.entryLabels.set(row.key, `${ROW_TAGS[row.kind] || "Entry"} ${hm(row.epoch)}`);
        }
        if (!res.has_later || !res.rows.length) break;
        after = res.rows[res.rows.length - 1].seq;
      }
    } catch (err) {
      read = false;
    }
    if (gen !== S.gen) return;
    reading.delete(life.identity);
    if (read) labelled.add(life.identity);
    relabelCites(document);
  }
}

// ---------------------------------------------------------------- the ledger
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
