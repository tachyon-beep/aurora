"use strict";

function shortModel(a) {
  const raw = a.model || a.stage?.stats?.model || "";
  const family = /^gpt-[\d.]+-([a-z]+)$/i.exec(raw)?.[1];
  const title = (text) => text.charAt(0).toUpperCase() + text.slice(1);
  const level = a.effort === "xhigh" ? "XHigh" : title(a.effort || "");
  return [family ? title(family) : raw, level].filter(Boolean).join(" ") || "Agent";
}
const agentNo = (a) => String(a.agent).padStart(2, "0");
const identity = (a) => agentNo(a) + " · " + shortModel(a);

function badge(parent, a) {
  const mark = add(parent, "span", agentNo(a), "badge");
  mark.dataset.tone = (a.agent - 1) % 6;
  return mark;
}

function relative(at) {
  if (at == null || fleet.captured_at == null) return "Time unavailable";
  const delta = Math.max(0, Math.round(fleet.captured_at - at));
  const tail = fleet.mode === "paused" ? " before capture" : " ago";
  if (delta < 60) return delta + "s" + tail;
  if (delta < 3600) return Math.floor(delta / 60) + "m" + tail;
  if (delta < 86400) return Math.floor(delta / 3600) + "h" + tail;
  return stamp(at);
}

function timeLabel(parent, at) {
  const time = add(parent, "time", relative(at));
  time.title = stamp(at);
  return time;
}

function excerpt(text, cap = 116) {
  const line = String(text || "")
    .replace(/^(#{1,6}[ \t]+.+)\r?\n/gm, "$1 ·\n")
    .replace(/^#{1,6}[ \t]+/gm, "")
    .replace(/^---+$/gm, "")
    .replace(/\*{1,2}([^\n*]+)\*{1,2}/g, "$1")
    .replace(/\s+/g, " ")
    .trim();
  return line.length > cap
    ? (line.slice(0, cap).replace(/\s+\S*$/, "") || line.slice(0, cap)) + "…"
    : line;
}

function recordedAction(entry) {
  if (entry.error) return "A model request failed";
  const [first, ...rest] = entry.actions || [];
  if (first) {
    const text = deed(first.name) + (first.arg ? ": " + first.arg : "");
    return excerpt(text, 90) + (rest.length ? " · and " + rest.length + " more" : "");
  }
  return excerpt(entry.output) || "No reply recorded";
}
function resultLabel(entry) {
  if (entry.error) return "Error";
  if (entry.actions?.length) {
    const count = entry.actions.filter((a) => a.result_state === "paired").length;
    if (!count) return "No result recorded";
    return count === entry.actions.length ? "Result recorded" : "Partial results";
  }
  return entry.output ? "Reply" : "No visible reply";
}

// Store only an observation time, scoped to this run and browser. Polls do not
// move the baseline while the reader is on the page.
let visit = null;
function visitWindow() {
  const now = fleet.captured_at;
  if (!visit || visit.run !== fleet.run_id) {
    const key = "aurora/seen/" + fleet.run_id;
    let last = null;
    if (fleet.mode === "live" && fleet.run_id) {
      try {
        last = Number(localStorage.getItem(key));
      } catch {
        /* Storage disabled. */
      }
    }
    visit = { key, run: fleet.run_id, last: last > 0 && last <= now ? last : null };
  }
  return visit;
}
function rememberVisit() {
  if (fleet?.mode !== "live" || !fleet.run_id || !visit || document.hidden) return;
  try {
    localStorage.setItem(visit.key, String(fleet.captured_at));
  } catch {
    /* Optional. */
  }
}

function pickHighlight(entries, since) {
  const fresh = entries.filter((e) => e.epoch > since);
  if (!fresh.length) return;
  // The roster already links to the latest turn. Prefer another substantial
  // observation here, while keeping resets and errors conspicuous.
  const latest = recordedAction(fresh[0]);
  return (
    fresh.find((e) => e.actions.some((a) => ["reset_context", "reset_workspace", "done", "reset", "migrate"].includes(a.name))) ||
    fresh.find((e) => e.error) ||
    fresh.find((e) => e.output?.trim() && recordedAction(e) !== latest) ||
    fresh.find((e) => e.actions.some((a) => a.self_edit)) ||
    fresh[0]
  );
}

function frontPage(view, data) {
  const issue = add(view, "article", "", "front-page");
  const title = link(issue, "", "#review", "wordmark");
  add(title, "em", "The ");
  title.append("Astra Review");
  const report = data?.report;
  if (!report) {
    issue.classList.add("waiting");
    empty(issue, data ? "The first edition will appear here." : "Review unavailable.");
    link(issue, "Open the review →", "#review");
    return;
  }
  const label = data.editions?.length ? "No. " + data.editions.length : "Saved edition";
  add(issue, "div", label + " · " + stamp(report.cutoff), "paper-label");
  const image = add(issue, "img");
  image.src = "/harbour.svg";
  image.alt = "";
  link(add(issue, "h3"), report.headline || "Across the experiment", "#review");
  add(issue, "p", excerpt(report.standfirst || report.trends?.[0], 175));
  link(issue, "Read the edition →", "#review", "read-paper");
}

function highlights(view, rows, editions, source, period) {
  const card = add(view, "section", "", "highlights");
  const head = add(card, "div", "", "highlight-head");
  const visit = visitWindow();
  const last = period === "15m" ? null : visit.last;
  const since = last || fleet.captured_at - 900;
  add(head, "h2", last ? "Since your last visit" : "Recent highlights");
  const cut = add(head, "span", last ? "Since " + stamp(last) : "Last 15 minutes", "meta");
  cut.title =
    "Selected from the latest 40 turns of each agent and recent publications.";
  const events = [];
  let missing = 0;
  for (const { agent: a, recent } of rows) {
    if (!recent) missing++;
    const entry = pickHighlight(recent || [], since);
    if (entry)
      events.push({
        agent: a,
        at: entry.epoch,
        text: recordedAction(entry),
        url: href(a.agent, "read", { around: entry.key }),
      });
  }
  for (const item of editions.slice(0, 2)) {
    if (item.mtime > since) events.push({ at: item.mtime, text: item.name, url: item.href });
  }
  for (const post of source?.stage?.diode?.published?.slice(0, 2) || []) {
    if (post.epoch > since)
      events.push({
        at: post.epoch,
        text: post.name,
        url: href(source.agent, "files", {
          root: "diode",
          path: "published",
          file: "published/" + post.name,
        }),
      });
  }
  events.sort((a, b) => b.at - a.at);
  if (!events.length)
    empty(
      card,
      missing
        ? "Waiting for indexed activity."
        : "No new turns or publications in this window.",
    );
  const render = (box, event) => {
    const row = link(box, "", event.url, "highlight");
    if (event.agent) badge(row, event.agent);
    else add(row, "span", "P", "badge publication");
    const info = add(row, "span");
    add(info, "strong", event.agent ? shortModel(event.agent) : "Shared publication");
    add(info, "span", event.text);
    timeLabel(row, event.at);
  };
  for (const event of events.slice(0, 5)) render(card, event);
  if (events.length > 5) {
    const more = add(card, "details");
    add(more, "summary", "Show " + (events.length - 5) + " more");
    for (const event of events.slice(5)) render(more, event);
  }
  if (missing)
    meta(
      card,
      number(missing) + (missing === 1 ? " agent" : " agents") + " without an available index.",
    );
  const foot = add(card, "div", "", "highlight-foot");
  add(foot, "small", "Selected from up to 40 recent turns of each agent.");
  if (visit.last)
    link(
      foot,
      last ? "Last 15 minutes" : "Since last visit",
      last ? "#fleet?period=15m" : "#fleet",
    );
  if (events.length && fleet.mode === "live")
    button(foot, "Mark seen", () => {
      visit.last = fleet.captured_at;
      rememberVisit();
      if (period === "15m") location.hash = "#fleet";
      else refresh();
    });
}

function cacheRate(cache) {
  return cache?.prompt ? ((100 * cache.cached) / cache.prompt).toFixed(1) + "%" : "—";
}
function roster(view, rows) {
  const p = panel(view, "Agents");
  p.classList.add("fleet-roster");
  const body = table(p, [
    "Agent",
    "Latest activity",
    "Last seen",
    "Life",
    "Turns",
    "Tokens per 30 seconds",
  ]);
  const max = Math.max(
    1,
    ...rows.map(({ agent: a }) => Math.max(...(a.stage?.pulse?.buckets || []), 0)),
  );
  for (const { agent: a, recent } of rows) {
    const s = a.stage || {},
      stats = s.stats || {};
    const c = cells(body, [
      "",
      "",
      "",
      number(stats.incarnation),
      stats.turns_this_life == null
        ? "—"
        : number(stats.turns_this_life) + (stats.turns_this_life_exact ? "" : "+"),
      "",
    ]);
    const name = link(c[0], "", href(a.agent), "roster-name");
    badge(name, a);
    const who = add(name, "span");
    add(who, "strong", shortModel(a));
    if (a.model) add(who, "small", a.model);
    const latest = recent?.[0];
    const turn = s.turns?.at(-1);
    if (turn?.epoch && (!latest || turn.epoch > latest.epoch)) {
      const entry = { actions: turn.tool_calls, output: turn.content, error: turn.error };
      link(c[1], recordedAction(entry), href(a.agent));
      add(c[1], "small", "Not yet indexed");
      timeLabel(c[2], turn.epoch);
    } else if (latest) {
      link(c[1], recordedAction(latest), href(a.agent, "read", { around: latest.key }));
      add(c[1], "small", recordName(latest) + " · " + resultLabel(latest));
      timeLabel(c[2], latest.epoch);
    } else {
      add(c[1], "span", stats.last_epoch ? "Awaiting index" : "No activity recorded");
      timeLabel(c[2], stats.last_epoch);
    }
    if (a.error || !s.stats) add(c[1], "small", a.error || "Evidence unavailable", "warn");
    if (s.pulse?.buckets?.length) spark(c[5], s.pulse.buckets, max);
    else c[5].textContent = "Unavailable";
  }
  const stages = rows.map(({ agent: a }) => a.stage).filter((s) => s?.pulse);
  const total = (field) =>
    stages.length ? number(stages.reduce((sum, s) => sum + (s.pulse[field] || 0), 0)) : "—";
  const stats = add(p, "div", "", "fleet-numbers");
  const totals = rows.reduce(
    (t, row) => ({
      prompt: t.prompt + (row.cache?.prompt || 0),
      cached: t.cached + (row.cache?.cached || 0),
    }),
    { prompt: 0, cached: 0 },
  );
  // Only older runs count shared diode results. Tool calls belong to each agent's record.
  const shared = rows.find((r) => r.agent.stage?.diode)?.agent.stage.diode.operations_total;
  for (const [value, label] of [
    [number(stages.length) + " / " + rows.length, "reporting"],
    [total("requests_window"), "requests · 10 min"],
    [total("tokens_window"), "tokens · 10 min"],
    [cacheRate(totals), "cached input"],
    ...(shared ? [[number(shared), "shared diode operations"]] : []),
  ]) {
    const stat = add(stats, "span");
    add(stat, "strong", value);
    stat.append(" " + label);
  }
}

async function fleetView(view, state, signal) {
  const source = fleet.agents.find((a) => a.stage?.stats) || fleet.agents[0];
  const [data, rows, press] = await Promise.all([
    get("/api/review", signal).catch(() => null),
    Promise.all(
      fleet.agents.map(async (agent) => {
        const recent = await get(endpoint(agent.agent, "recent"), signal).catch(() => null);
        return { agent, recent: recent?.entries, cache: recent?.cache };
      }),
    ),
    source ? pressEditions(source.agent, signal).catch(() => null) : null,
  ]);
  if (signal.aborted) return;
  about(view);
  const top = add(view, "div", "", "fleet-top");
  frontPage(top, data);
  highlights(top, rows, press || [], source, state.q.period);
  roster(view, rows);
  if (source) {
    sharedPress(view, source.agent, press);
    await sharedMedia(view, { agent: source.agent, q: state.q }, signal, source.stage);
  }
}
