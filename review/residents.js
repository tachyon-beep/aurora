"use strict";

// Only the reviewer writes articles, on its own schedule. Opening one never starts a generation.
const residentLink = (id) => "#residents" + params({ id });
const ordinalName = (n) => {
  const teen = n % 100 >= 10 && n % 100 <= 20;
  return n + ((!teen && { 1: "st", 2: "nd", 3: "rd" }[n % 10]) || "th");
};
const wikiDate = (epoch) =>
  epoch == null
    ? "unknown date"
    : new Date(epoch * 1000).toLocaleDateString("en-GB", { dateStyle: "long", timeZone: "UTC" });
const wikiMoment = (epoch) =>
  epoch == null
    ? "unknown time"
    : new Date(epoch * 1000).toLocaleString("en-GB", {
        dateStyle: "long",
        timeStyle: "short",
        timeZone: "UTC",
      }) + " UTC";
const termLength = (r) => {
  const until = r.ended ?? r.as_of;
  if (r.began == null || until == null) return "";
  const minutes = Math.max(0, Math.round((until - r.began) / 60));
  return minutes < 60
    ? minutes + (minutes === 1 ? " minute" : " minutes")
    : Math.floor(minutes / 60) + " h " + (minutes % 60) + " min";
};

// An update covers a life that was still going on. "ended" is set once that life is over.
const inOffice = (r) => r.as_of != null && r.ended == null;
const holder = (literal) =>
  fleet.mode === "live" ? (literal ? "Running" : "Incumbent") : literal ? "Running when saved" : "Incumbent when saved";
function currency(a, every) {
  const covers = " covers the first " + number(a.turns) + " turns, up to " + wikiMoment(a.as_of);
  if (a.final === "abandoned") return "The life has ended, but writing its final article failed. This article" + covers + ".";
  if (!inOffice(a)) return "The life has ended and a final article is due. This article" + covers + ".";
  return fleet.mode === "live"
    ? "This article is about the current agent. It" + covers + ", and is updated about every " + every + " turns."
    : "This agent was still active when the run was saved. The article" + covers + ".";
}

const wikiSource = (literal) =>
  literal
    ? "From the recorded transcripts of Aurora"
    : "From Aurorapedia, the enclosed encyclopedia";

function wikiPage(view, literal, article) {
  const page = add(view, "div", "", "wiki");
  const bar = add(page, "div", "", "wiki-bar");
  const brand = link(bar, "", residentLink(), "wiki-brand");
  add(brand, "strong", "Aurorapedia");
  add(brand, "span", literal ? "Literal edition" : "The Enclosed Encyclopedia");
  if (article) link(bar, literal ? "List of agents" : "List of residents", residentLink());
  return page;
}

function residentsList(view, data) {
  const literal = data.literal;
  const page = wikiPage(view, literal, false);
  add(page, "h1", literal ? "List of agents" : "List of Senior Residents of Aurora");
  add(page, "p", wikiSource(literal), "wiki-from");
  const several = fleet.agents.length > 1;
  const intro = add(page, "p");
  if (literal)
    intro.append("Each row is one conversation, from its first message until it ended. " +
      "The next agent starts without that conversation.");
  else {
  intro.append("The ");
  add(intro, "b", "Senior Resident of Aurora");
  intro.append(
    " is the sole public office of Aurora. It is held by one agent" +
      (several ? " in each seat" : "") +
      " at a time, from the first message of a conversation until its last. " +
      "The next resident starts without that conversation.",
  );
  }
  const states = {
    writing: "Article being written",
    waiting: "Waiting for an article",
    abandoned: "No article, because writing it failed",
  };
  const rows = [...data.residents, ...data.unwritten];
  for (const a of fleet.mode === "live" ? fleet.agents : []) {
    const n = a.stage?.stats?.incarnation;
    if (!n || rows.some((r) => r.agent === a.agent && inOffice(r))) continue;
    rows.push({ agent: a.agent, ordinal: n, name: literal ? "Current agent" : "Incumbent", model: a.model,
      began: a.stage.stats.started_epoch, target: href(a.agent), current: true,
      description: "First article after " + data.update_turns + " turns" });
  }
  if (!rows.length) {
    add(page, "p", fleet.mode === "live" ? "No agent has started yet." : "This saved run has no articles.");
    return;
  }
  rows.sort((a, b) => a.agent - b.agent || a.ordinal - b.ordinal);
  const heads = literal
    ? ["No.", "Name", "Started", "Ended", "Duration", "Model", "Description"]
    : ["No.", "Name", "Took office", "Left office", "Time in office", "Model", "Known for"];
  const body = table(page, several ? [literal ? "Slot" : "Seat", ...heads] : heads);
  body.parentElement.classList.add("wikitable");
  for (const r of rows) {
    const current = r.current || inOffice(r);
    const left = current ? holder(literal) : wikiDate(r.ended);
    const values = [r.ordinal, "", wikiDate(r.began), left, termLength(r), r.model, r.description ?? states[r.state]];
    const row = cells(body, several ? [r.agent, ...values] : values);
    const name = row[several ? 2 : 1];
    if (r.state) name.textContent = r.name;
    else link(name, r.name, r.target ?? residentLink(r.id));
    if (r.as_of != null) add(row.at(-1), "small", "Up to turn " + number(r.turns), "wiki-as-of");
  }
}

function residentBox(page, a, everyone, literal) {
  const seat =
    fleet.agents.length > 1 ? (literal ? " (slot " : " (seat ") + a.agent + ")" : "";
  const box = add(page, "aside", "", "infobox");
  box.setAttribute("aria-label", "Summary of " + a.name);
  add(box, "div", a.name, "infobox-title");
  const figure = add(box, "figure");
  const image = add(figure, "img");
  image.src = "/harbour.svg";
  image.alt = "Illustration of a harbour with a lighthouse.";
  add(figure, "figcaption", literal ? "Decorative illustration" : "No portrait is available.");
  add(box, "div", literal ? "Conversation " + a.ordinal + seat : ordinalName(a.ordinal) + " Senior Resident of Aurora" + seat, "infobox-head");
  const facts = add(box, "dl");
  const row = (label, value, target) => {
    add(facts, "dt", label);
    const cell = add(facts, "dd", target ? "" : value);
    if (target) link(cell, value, target);
  };
  const neighbour = (n) => everyone.find((r) => r.agent === a.agent && r.ordinal === n);
  row(literal ? "Active" : "In office", wikiMoment(a.began) + " – " + (inOffice(a) ? holder(literal).toLowerCase() : wikiMoment(a.ended)));
  if (termLength(a)) row(inOffice(a) ? "Duration so far" : "Duration", termLength(a));
  const [earlier, later] = literal
    ? ["Previous", "Next"]
    : ["Preceded by", "Succeeded by"];
  const before = neighbour(a.ordinal - 1),
    after = neighbour(a.ordinal + 1);
  if (before) row(earlier, before.name, residentLink(before.id));
  else row(earlier, a.ordinal > 1 ? "No article" : literal ? "None" : "Office established");
  if (after) row(later, after.name, residentLink(after.id));
  else if (!inOffice(a)) row(later, literal ? "No article" : "Not yet recorded");
  add(box, "div", literal || a.factual ? "Activity" : "Personal details", "infobox-head");
  const details = add(box, "dl");
  for (const item of a.infobox) {
    add(details, "dt", item.label);
    add(details, "dd", item.value);
  }
  add(box, "div", literal ? "Counts" : "Service record", "infobox-head");
  const record = add(box, "dl");
  for (const [label, value] of [
    ["Model", a.model],
    ["Turns", number(a.turns)],
    ["Self-edits", number(a.self_edits)],
    ["Failed model requests", number(a.errors)],
  ]) {
    add(record, "dt", label);
    add(record, "dd", value || "—");
  }
}

// Anchors would replace the route in the address bar, so in-page links scroll instead.
function jump(parent, text, target, cls = "") {
  const b = button(parent, text, () => {
    const node = el(target);
    if (!node) return;
    node.scrollIntoView({ block: "center" });
    node.focus({ preventScroll: true });
  });
  b.className = ("jump " + cls).trim();
  return b;
}

function residentArticle(view, data) {
  const a = data.article;
  const literal = a.literal;
  const page = wikiPage(view, literal, true);
  add(page, "h1", a.name);
  add(page, "p", wikiSource(literal), "wiki-from");
  if (a.as_of != null) add(page, "p", currency(a, data.update_turns), "wiki-notice");
  add(page, "p", a.short_description, "hatnote");
  const box = add(page, "div", "", "wiki-body");
  residentBox(box, a, data.residents, literal);
  a.lead.forEach((text, n) => {
    const p = add(box, "p");
    if (n === 0 && text.startsWith(a.name)) {
      add(p, "b", a.name);
      p.append(text.slice(a.name.length));
    } else p.append(text);
  });
  const headings = [...a.sections, { heading: "References", level: 2 }];
  const contents = add(box, "nav", "", "toc");
  contents.setAttribute("aria-label", "Contents");
  add(contents, "strong", "Contents");
  let major = 0,
    minor = 0;
  headings.forEach((s, n) => {
    if (s.level === 2) {
      major += 1;
      minor = 0;
    } else minor += 1;
    const label = (s.level === 2 ? major : major + "." + minor) + "  " + s.heading;
    jump(contents, label, "section-" + n, "toc-" + s.level);
  });
  const heading = (s, n) => {
    const h = add(box, s.level === 2 ? "h2" : "h3", s.heading);
    h.id = "section-" + n;
    h.tabIndex = -1;
  };
  const used = new Set();
  a.sections.forEach((s, n) => {
    heading(s, n);
    for (const paragraph of s.paragraphs) {
      const p = add(box, "p", paragraph.text);
      for (const cite of paragraph.cites) {
        const mark = jump(add(p, "sup"), "[" + cite + "]", "reference-" + cite);
        mark.setAttribute("aria-label", "Reference " + cite);
        if (!used.has(cite)) mark.id = "cite-" + cite;
        used.add(cite);
      }
      if ((literal || a.factual) && !paragraph.cites.length) add(p, "sup", "[no reference]");
    }
  });
  heading(headings.at(-1), headings.length - 1);
  const list = add(box, "ol", "", "references");
  a.references.forEach((r, n) => {
    const item = add(list, "li");
    item.id = "reference-" + (n + 1);
    item.tabIndex = -1;
    jump(item, "^", "cite-" + (n + 1)).setAttribute("aria-label", "Back to the text");
    const label = {
      exchange: "Transcript, exchange " + r.entry.slice(1),
      predecessor: "Final message of the previous agent",
      farewell: literal ? "Final message" : "Farewell message",
    }[r.kind];
    if (r.key) link(item, label, href(a.agent, "history", { timeline: 1, key: r.key }));
    else add(item, "span", label);
    item.append(". " + wikiMoment(r.at) + ".");
  });
  const categories = add(box, "p", "", "categories");
  add(categories, "b", "Categories: ");
  categories.append((literal ? a.categories : [...new Set(["Senior Residents of Aurora", ...a.categories])]).join(" | "));
  const check = ". References link to the transcript. A model wrote this article, so check the transcript where it matters.";
  add(
    box,
    "p",
    (literal || a.factual ? "Written by " : "This is a parody article written by ") + a.written_by + " on " + wikiDate(a.written) + " from " +
      (a.coverage === "all" ? "the full record" : "part of the record") + " of " +
      (a.as_of == null ? "" : "the first " + number(a.turns) + " turns of ") + "life " + a.ordinal +
      (literal
        ? check
        : a.factual
          ? check + " The office is a fiction of this encyclopedia, and so is the name unless the agent chose it."
          : ". Statements with a reference come from the transcript. Personal details are invented."),
    "wiki-foot",
  );
}

async function residentsView(view, s, signal) {
  const data = await get("/api/residents" + params({ id: s.q.id }), signal);
  if (data.article) residentArticle(view, data);
  else residentsList(view, data);
  return data.article?.name || (data.literal ? "List of agents" : "Senior Residents of Aurora");
}
