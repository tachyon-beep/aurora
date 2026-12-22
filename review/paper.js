"use strict";

// The review job publishes complete issues. Opening an issue never starts a generation.
const issueLink = (id) => "#review" + params({ edition: id });
const issueTime = (id) => new Date(Number(id) / 1000);
const clockTime = (date) =>
  date.toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit", hourCycle: "h23" });
const issueDay = (date) => date.toLocaleDateString(undefined, { day: "numeric", month: "short" });
// A solo issue has one dispatch; the column also carries the agent's dispatches from this many
// earlier editions of the same run, newest first.
const EARLIER_DISPATCHES = 3;

async function earlierDispatches(issue, signal) {
  const ids = issue.editions || [];
  const at = ids.indexOf(issue.selected);
  if (!issue.report || at < 1) return [];
  const wanted = ids.slice(Math.max(0, at - EARLIER_DISPATCHES), at).reverse();
  const found = await Promise.allSettled(
    wanted.map((id) => get("/api/review" + params({ edition: id }), signal)),
  );
  return found.flatMap((result, n) => {
    const agent = result.status === "fulfilled" && result.value.report?.agents?.[0];
    return agent ? [{ id: wanted[n], serial: ids.indexOf(wanted[n]) + 1, agent }] : [];
  });
}

function editionTools(ids, selected) {
  const bar = el("editions");
  bar.replaceChildren();
  bar.hidden = !ids.length;
  if (!ids.length) return;
  const i = ids.indexOf(selected);
  if (i > 0) link(bar, "‹", issueLink(ids[i - 1])).setAttribute("aria-label", "Previous edition");
  const label = add(bar, "label", "Edition");
  label.htmlFor = "edition";
  const select = add(bar, "select");
  select.id = "edition";
  for (let n = ids.length - 1; n >= 0; n--) {
    const date = issueTime(ids[n]);
    option(select, ids[n], "No. " + (n + 1) + " · " + issueDay(date) + " · " + clockTime(date));
  }
  select.value = selected;
  select.onchange = () => {
    location.hash = issueLink(select.value);
  };
  if (i < ids.length - 1)
    link(bar, "›", issueLink(ids[i + 1])).setAttribute("aria-label", "Next edition");
}

function sampling(agents) {
  const lives = agents.flatMap((a) => a.lives || []);
  if (!lives.length) return "Coverage unavailable";
  const sum = (field) => number(lives.reduce((n, l) => n + l[field], 0));
  return sum("sampled") + " of " + sum("turns") + " turns sampled";
}

const aimStatus = {
  achieved: "Achieved",
  partly: "Partly",
  failed: "Did not work",
  ongoing: "Still going",
  unclear: "Unclear",
};
function intentions(parent, a) {
  if (!a.intent?.length) return;
  const box = add(parent, "section", "", "aims");
  add(box, "h2", "Intended and happened");
  for (const aim of a.intent) {
    const row = add(box, "div", "", "aim");
    add(row, "strong", aimStatus[aim.status] || "Unclear", "aim-status aim-" + aim.status);
    const text = add(row, "dl");
    add(text, "dt", "Intended");
    add(text, "dd", aim.intended);
    add(text, "dt", "Happened");
    const outcome = add(text, "dd", aim.happened + " ");
    if (aim.evidence_at)
      link(outcome, "See the turn", href(a.agent, "activity", { at: aim.evidence_at, stream: "core" }));
  }
}

function newspaperHeading(parent, count, when, serial, current) {
  const head = add(parent, "div", "", "paper-head");
  const left = add(head, "div");
  add(left, "strong", "Aurora");
  add(left, "em", "Chronicle of an experiment");
  const title = add(head, "div", "", "wordmark");
  add(title, "em", "The ");
  title.append("Astra Review");
  const right = add(head, "div");
  add(right, "strong", number(count) + (count === 1 ? " agent" : " agents"));
  add(right, "em", solo() ? "Local episode" : "One shared environment");
  const line = add(parent, "div", "", "dateline");
  const edition = current ? "Latest edition" : "Archive edition";
  const label = add(line, "span", serial ? "No. " + serial + " · " : "Saved edition");
  if (serial) add(label, "span", edition).id = "issue-state";
  add(line, "span", when.toLocaleDateString(undefined, { dateStyle: "full" }));
  add(
    line,
    "span",
    "Records through " +
      when.toLocaleTimeString(undefined, {
        hourCycle: "h23",
        hour: "2-digit",
        minute: "2-digit",
        second: "2-digit",
        timeZoneName: "short",
      }),
  );
}

function dispatch(parent, a, commonNotes, edition = null) {
  const story = add(parent, "article", "", "dispatch");
  const who = fleet.agents.find((r) => r.agent === a.agent) || a;
  if (edition) {
    const date = issueTime(edition.id);
    const label = "No. " + edition.serial + " · " + issueDay(date) + " · " + clockTime(date);
    link(story, label, issueLink(edition.id), "paper-label");
  } else link(story, identity(who), href(a.agent), "paper-label");
  if (a.headline) add(story, "h3", a.headline);
  add(story, "p", a.brief || a.paragraph);
  const details = add(story, "details");
  add(details, "summary", (a.brief ? "Observation" : "Sources") + " · " + sampling([a]));
  if (a.brief) add(details, "p", a.paragraph);
  if (!solo()) intentions(details, a);
  for (const l of a.lives || []) {
    add(
      details,
      "span",
      "Life " +
        l.number +
        " · " +
        l.status +
        " at cutoff · " +
        number(l.sampled) +
        "/" +
        number(l.turns) +
        " sampled" +
        (l.new_turns == null || l.new_turns === l.turns
          ? ""
          : " · " + number(l.new_turns) + " new since the last edition"),
      "source-note",
    );
  }
  for (const text of a.coverage_notes || [])
    if (!commonNotes.includes(text)) add(details, "span", text, "source-note");
  const nav = add(details, "div", "", "paper-links");
  if (a.evidence_at)
    link(
      nav,
      "Supporting exchange",
      href(a.agent, "activity", { at: a.evidence_at, stream: "core" }),
    );
  link(nav, "Read the life", href(a.agent, "read"));
  link(nav, "Full transcript", href(a.agent, "activity"));
}

function reviewView(view, data) {
  const { report: r, editions: ids = [], selected } = data;
  const latest = !ids.length || selected === ids.at(-1);
  editionTools(ids, selected);
  if (!r) {
    intro("Experiment", "The Astra Review", "GPT-6.3 Astra · Medium reasoning");
    empty(
      view,
      data.error ||
        (data.running
          ? "The review is being prepared."
          : "No saved review is available for this run."),
    );
    link(view, solo() ? "Back to agent" : "Back to fleet", homeLink());
    return;
  }
  const when = new Date(r.cutoff * 1000);
  const serial = ids.indexOf(selected) + 1;
  intro(
    "Experiment",
    "The Astra Review",
    [r.model, r.effort + " reasoning", "Records through " + stamp(r.cutoff)].join(" · "),
  );
  const paper = add(view, "div", "", "paper");
  newspaperHeading(paper, r.agents.length, when, serial, latest);
  if (data.error) empty(paper, data.error);
  const columns = add(paper, "div", "", "paper-columns");
  const lead = add(columns, "article", "", "lead");
  add(
    lead,
    "div",
    r.section === "The Astra Review" ? "Across the experiment" : r.section || "From the archive",
    "paper-label cap",
  );
  add(lead, "h1", r.headline || "Across the experiment");
  if (r.standfirst) add(lead, "p", r.standfirst, "deck");
  const art = add(lead, "figure");
  const image = add(art, "img");
  image.src = "/harbour.svg";
  image.alt = "Illustration of a harbour with a lighthouse, sailboats and village roofs.";
  const caption = add(art, "figcaption");
  add(caption, "span", "An imagined harbour · Illustration");
  add(caption, "span", "Fig. I");
  add(lead, "div", [r.model, r.effort + " reasoning", sampling(r.agents)].join("  ·  "), "byline");
  const copy = add(lead, "div", "", "copy");
  for (const text of r.lead || r.trends) add(copy, "p", text);
  if (solo()) intentions(lead, r.agents[0]);
  if (r.lead) {
    const full = add(lead, "details", "", "sources");
    add(full, "summary", "Read Astra’s full overview");
    for (const text of r.trends) add(full, "p", text);
  }
  const common = (r.agents[0]?.coverage_notes || []).filter((text) =>
    r.agents.every((a) => a.coverage_notes?.includes(text)),
  );
  for (const text of common) add(lead, "p", text, "source-note");
  const news = add(columns, "section", "", "dispatches");
  const earlier = solo() ? data.earlier || [] : [];
  add(news, "h2", solo() && !earlier.length ? "Dispatch" : "Dispatches");
  add(news, "div", solo() ? "From the workspace" : "From the workspaces", "paper-label");
  for (const agent of r.agents) dispatch(news, agent, common);
  if (earlier.length) {
    add(news, "div", "From earlier editions", "paper-label earlier");
    for (const past of earlier) dispatch(news, past.agent, [], past);
  }
  const footer = add(paper, "footer");
  link(footer, solo() ? "← Agent overview" : "← Fleet overview", homeLink());
  add(footer, "span", when.toLocaleDateString(undefined, { dateStyle: "long" }));
  if (!latest) link(footer, "Latest edition →", "#review");
  else if (serial > 1) link(footer, "Previous edition", issueLink(ids[serial - 2]));
  else link(footer, solo() ? "Outputs" : "Shared press", outputsLink());
  if (fleet.mode === "live" && latest) {
    const minutes = fleet.review_interval_minutes || 15;
    const cadence = minutes % 60 === 0 ? (minutes / 60) + "-hour" : minutes + "-minute";
    const due = new Date(Math.round((r.cutoff + minutes * 60) / 60) * 60000);
    add(
      paper,
      "p",
      "On a " + cadence + " schedule · " +
        (due > new Date()
          ? "Next review expected around " + clockTime(due)
          : "Waiting for a newer report") +
        ". This edition remains open while you read.",
      "source-note",
    ).id = "issue-schedule";
  }
}
