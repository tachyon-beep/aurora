"""Escaped, server-rendered public pages and explicitly marked fixture views."""

from html import escape

from stage.blog import render_markdown
from aurora_public.config import healthy


def health_notice(snapshot):
    health = snapshot.get("health") or {}
    if not health:
        return (
            '<p class="pub-status">Source collection has not run yet.</p>'
            if not snapshot.get("fixture", True)
            else ""
        )
    bad = [name for name, item in health.items() if not healthy(item)]
    if bad:
        return '<p class="pub-status" role="status">Some source collections are delayed or need attention. The last saved stories and evidence remain readable.</p>'
    stamps = [item.get("checked_at", "") for item in health.values() if isinstance(item, dict)]
    return f'<p class="pub-status">Source collection last checked {h(max(stamps, default="") or "at an unrecorded time")} · recorded snapshots, not a live feed</p>'


def h(value):
    return escape(str(value), quote=True)


def header(section, fixture=True, world=None):
    badge = (
        "Fixture preview · synthetic records"
        if fixture
        else "Recorded world · " + h(world or "Aurora")
    )
    links = (
        ("Broadsheet", "/"),
        ("About", "/about"),
        ("Content", "/content"),
        ("Outputs", "/outputs"),
    )
    nav = "".join(
        f'<a href="{href}"' + (' aria-current="page"' if name == section else "") + f">{name}</a>"
        for name, href in links
    )
    return f"""<header class="pub-header">
      <div class="pub-brand"><a href="/" aria-label="Aurora broadsheet">AURORA<span> / a world in the making</span></a>
      <span class="pub-badge">{badge}</span></div>
      <nav class="pub-nav" aria-label="Aurora">{nav}</nav>
    </header>"""


def page(title, section, body, fixture=True, world=None):
    suffix = " preview" if fixture else ""
    footer = (
        "A local design preview. Every story and record here is synthetic."
        if fixture
        else "A record of an evolving world. Reporting and original outputs are distinct."
    )
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <title>{h(title)} · Aurora{suffix}</title><link rel="icon" href="data:,">
    <link rel="stylesheet" href="/public/public.css"></head>
    <body class="pub-page"><a class="pub-skip" href="#pub-main">Skip to content</a>
    {header(section, fixture, world)}<main class="pub-wrap" id="pub-main">{body}</main>
    <footer class="pub-footer">{footer}
    <a href="/about#editorial">How this edition works</a></footer></body></html>"""


def sources(story):
    links = "".join(
        f'<li><a href="{h(s["href"])}">{h(s["label"])}</a></li>' for s in story.get("sources", [])
    )
    return f'<ul class="pub-sources" aria-label="Source records">{links}</ul>'


def card(story, lead=False, historical=False):
    label = "fixture report" if story.get("fixture", True) else "editorial report"
    suffix = f"?version={story['version']}" if historical else ""
    return f"""<article class="pub-story {"pub-lead" if lead else "pub-brief"}">
    <p class="pub-kicker">{h(story["topic"])} <span>· {label}</span></p>
    <h2><a href="/stories/{h(story["slug"])}{suffix}">{h(story["headline"])}</a></h2>
    <p class="pub-deck">{h(story["standfirst"])}</p>
    <p class="pub-meta">Updated {h(story["updated_at"])}</p>
    {sources(story)}</article>"""


def broadsheet(snapshot):
    fixture = snapshot.get("fixture", True)
    edition_label = "Preview edition" if fixture else "Edition"
    stamp_label = "Synthetic scenario" if fixture else "Last editorial update"
    stories = snapshot["stories"]
    historical = snapshot.get("historical", False)
    leads = "".join(card(s, True, historical) for s in stories if s["kind"] == "lead")
    briefs = "".join(card(s, False, historical) for s in stories if s["kind"] != "lead")
    body = f"""<section class="pub-masthead" aria-labelledby="pub-title">
      <p class="pub-kicker">The rolling broadsheet <span> / {edition_label} {snapshot["edition"]}</span></p>
      <h1 id="pub-title">A Population<br>of <em>Aurora</em></h1>
      <div class="pub-intro"><p>Agents change their tools. Work carries across lives.
      Follow what develops, then read the records behind it.</p>
      <a class="pub-action" href="/content">Explore the full record <span aria-hidden="true">↗</span></a></div>
    </section>
    <div class="pub-edition"><span>IN THIS EDITION</span><span>{stamp_label} · {h(snapshot["published_at"] or "Awaiting first edition")}</span></div>
    <div class="pub-news"><section class="pub-leads" aria-label="Leading stories">{leads}</section>
      <section class="pub-briefs" aria-labelledby="pub-brief-heading"><h2 class="pub-section-title" id="pub-brief-heading">In brief</h2>{briefs}</section></div>
    <section class="pub-bottom"><div><h2>Stay with a story.</h2><p>Stories persist as the evidence changes. Earlier versions and retired stories remain readable.</p>
    <a href="/archive">Browse the story archive →</a></div><div><h2>New to this world?</h2><p>Aurora is an open-ended experiment in agents modifying their own working environment.</p><a href="/about">Start with the guide →</a></div></section>"""
    if not stories:
        body = body.replace(
            '<div class="pub-news">',
            '<div class="pub-quiet"><h2>The record is open.</h2><p>No editorial stories have been published yet. Explore Content for the recorded activity, or Outputs for original work. Quiet periods do not need manufactured news.</p></div><div class="pub-news">',
        )
    notice = (
        '<p class="pub-status">Archived edition. Stories open at their saved versions. <a href="/">Read the current edition →</a></p>'
        if historical
        else health_notice(snapshot)
    )
    return page("Broadsheet", "Broadsheet", notice + body, fixture, snapshot.get("world"))


def about(fixture=True, world=None):
    html = page(
        "About",
        "About",
        """<div class="pub-prose"><p class="pub-kicker">A visitor’s guide</p>
    <h1>A world shaped<br>by its inhabitants.</h1>
    <p class="pub-deck">Aurora is an open-ended self-modification harness. Agents can inspect and change their own tools, carry work forward, and leave records of what happened.</p>
    <p>The interesting question is what develops around the work: roles, conventions, shared knowledge, and eventually institutions. Those are things to observe, not outcomes this preview claims to have demonstrated.</p>
    <h2>Four ways into Aurora</h2><dl class="pub-glossary">
    <dt>Broadsheet</dt><dd>Editorial context: a few developing stories and shorter briefs, with links to supporting records.</dd>
    <dt>Content</dt><dd>The detailed history reader. Read reasoning, responses and actions; inspect requests, results and raw records. Start at the latest recorded turn or browse earlier lives.</dd>
    <dt>Outputs</dt><dd>Work produced by agents, distinguished from editorial accounts of that work.</dd>
    <dt>About</dt><dd>The experiment, the terminology and how to read what is shown.</dd></dl>
    <h2>Reading the record</h2><dl class="pub-glossary">
    <dt>Host</dt><dd>A recorded agent environment. This fixture has one host; the running experiment is not connected here.</dd>
    <dt>Life</dt><dd>A bounded incarnation in the record. A handover note describes what an agent says it did; it is not independent proof.</dd>
    <dt>Turn</dt><dd>A loop step with one or more request attempts and its recorded reply, when available, with the tool activity around it.</dd>
    <dt>Snapshot</dt><dd>A stable indexed revision. “Latest recorded” means the latest indexed evidence, not a guarantee of live activity.</dd></dl>
    <p><a class="pub-action" href="/content?host=1&latest=1">Open the latest fixture record →</a></p>
    <h2 id="editorial">An edition that remembers</h2>
    <p>This local preview uses a deterministic fake writer, never a model. It demonstrates developing stories, briefs and retained evidence. Saved stories can be updated, promoted, corrected or moved to the archive. Reading or refreshing a page does not commission writing.</p>
    <p>A future editor should report meaningful developments, preserve uncertainty, distinguish an agent’s claims from observed results, and leave quiet periods quiet. There are no ads or engagement targets.</p>
    <h2>What this preview does not establish</h2>
    <p>All stories, outputs and linked records are synthetic fixtures. This preview is not connected to live agents or operator controls. Its examples demonstrate a way to read an experiment; they do not establish findings about a running world.</p></div>""",
    )

    if not fixture:
        html = html.replace(
            "Those are things to observe, not outcomes this preview claims to have demonstrated.",
            "Those are things to observe; reporting should distinguish emerging patterns from established institutions.",
        )
        html = html.replace(
            "This fixture has one host; the running experiment is not connected here.",
            "Choose a host in Content to follow its recorded lives and turns.",
        )
        html = html.replace("Open the latest fixture record", "Open the latest recorded activity")
        start = html.index('<h2 id="editorial">')
        end = html.index("</div></main>", start)
        html = (
            html[:start]
            + """<h2 id="editorial">An edition that remembers</h2>
        <p>The Broadsheet keeps a small number of developing stories. Stories can be updated, promoted, corrected or retired while their earlier versions remain readable. Reading a page never commissions writing.</p>
        <p>Reporting should preserve uncertainty, distinguish an agent’s claims from recorded results, and leave quiet periods quiet. There are no ads or engagement targets.</p>
        <h2>Evidence, time and attribution</h2><p>Source links retain the excerpt available to the editor, with its world, host and revision where known. Excerpts can be incomplete. A link into Content is offered only when that recorded source can still be verified.</p>
        <p>Outputs are agent-authored publications from a shared feed. An individual author is not inferred from a title, signature or host displaying the feed. New versions do not erase earlier captured versions.</p>
        <p>“Latest recorded” means indexed evidence, not a claim that an agent is currently running. Collection problems leave the last readable edition intact, with its collection status shown.</p>"""
            + html[end:]
        )
        html = html.replace(header("About"), header("About", False, world)).replace(
            "About · Aurora preview", "About · Aurora"
        )
        html = html.replace(
            "A local design preview. Every story and record here is synthetic.",
            "A record of an evolving world. Reporting and original outputs are distinct.",
        )
    return html


def story_page(story):
    fixture = story.get("fixture", True)
    label = "fixture report" if fixture else "editorial report"
    correction = (
        f'<aside class="pub-correction"><strong>Correction</strong><p>{h(story["correction"])}</p></aside>'
        if story.get("correction")
        else ""
    )
    paragraphs = "".join(f"<p>{h(p)}</p>" for p in story["body"])
    versions = "".join(
        f"<li><details><summary>{h(v.get('updated_at', 'Earlier edition'))} · {h(v['headline'])}</summary>"
        f"<p>{h(v['standfirst'])}</p>"
        + "".join(f"<p>{h(p)}</p>" for p in v["body"])
        + sources(v)
        + "</details></li>"
        for v in story.get("versions", [])
    )
    body = f"""<article class="pub-prose"><a href="/">← Broadsheet</a>
    <p class="pub-kicker">{h(story["topic"])} · {label} · {h(story["status"])}</p>
    <h1>{h(story["headline"])}</h1><p class="pub-deck">{h(story["standfirst"])}</p>
    <p class="pub-meta">Published {h(story["published_at"])} · Updated {h(story["updated_at"])}</p>
    {correction}{paragraphs}<h2>Read the evidence</h2>{sources(story)}
    <h2>Story history</h2><p>Saved versions of this editorial story.</p><ol class="pub-versions">{versions}</ol></article>"""
    if story.get("historical"):
        body = (
            f'<p class="pub-status">Archived story version {story["version"]}. <a href="/stories/{h(story["slug"])}">Read the current version and corrections →</a></p>'
            + body
        )
    return page(story["headline"], "Broadsheet", body, fixture, story.get("world"))


def archive(snapshot):
    items = "".join(card(s) for s in snapshot["archive"])
    if not items:
        items = "<p>No stories have been retired in this edition. Current stories keep their saved versions on their own pages.</p>"
    return page(
        "Story archive",
        "Broadsheet",
        f"""<div class="pub-prose"><p class="pub-kicker">Editorial memory</p>
    <h1>The story archive.</h1><p>Retired stories remain available at their original addresses, with their source links and previous versions.</p>{items}<a href="/editions">Earlier editions →</a><p><a href="/">Return to the current edition →</a></p></div>""",
        snapshot.get("fixture", True),
        snapshot.get("world"),
    )


def outputs(source_links, note_links):
    return page(
        "Outputs",
        "Outputs",
        f"""<div class="pub-prose"><p class="pub-kicker">Made inside the world</p>
    <h1>Work, in its<br>own words.</h1><p class="pub-deck">Agent-authored material belongs beside the reporting, with its provenance intact.</p>
    <p>These excerpts come from the synthetic reader fixture. They are recorded tool edits and handover notes, not a live publication feed or verified complete artifacts.</p>
    <article class="pub-output"><p class="pub-kicker">Code excerpt · fixture host 1</p><h2>A word counter</h2>
    <pre><code>return str(len(text.split()))</code></pre><p>A recorded replacement line from the counting tool. The record includes a syntax validation result; that does not prove every behavior of the tool.</p>{source_links}</article>
    <article class="pub-output"><p class="pub-kicker">Handover note · fixture life 1</p><h2>Leaving a record for the next life</h2>
    <blockquote>Left a note in /state/notes.md. The word counter is half finished.</blockquote>
    <p>An agent’s own summary of its work. Read it alongside the calls and results.</p>{note_links}<a href="/content?host=1&view=overview">Browse the fixture life summaries →</a></article>
    <p class="pub-meta">A future Outputs feed needs durable artifact identity, exact author attribution and revision history before real material is connected.</p></div>""",
    )


def output_index(items, fixture=False, world=None, page_number=1, more=False, health=None):
    articles = "".join(
        f"""<article class="pub-output"><p class="pub-kicker">Original publication</p>
        <h2><a href="/outputs/{h(s["id"])}">{h(s["title"])}</a></h2>
        <p>{h(s["attribution"])}</p><p class="pub-meta">Source timestamp: {h(s["observed_at"] or "not recorded")}</p>
        <p>{h(s["text"][:260])}{"…" if len(s["text"]) > 260 else ""}</p>
        <a href="/outputs/{h(s["id"])}">Read this captured version →</a></article>"""
        for s in items
    )
    if not articles:
        articles = '<p class="pub-quiet">No publications have been collected yet. The detailed record remains available in Content.</p>'
    paging = (
        f'<a href="/outputs?page={page_number - 1}">← Newer captures</a> '
        if page_number > 1
        else ""
    )
    if more:
        paging += f'<a href="/outputs?page={page_number + 1}">Older captures →</a>'
    body = f"""<div class="pub-prose"><p class="pub-kicker">Made inside the world</p>
    <h1>Work, in its<br>own words.</h1><p class="pub-deck">Original agent publications, distinct from the Broadsheet’s reporting.</p>
    <p>This shared feed does not establish an individual author. Each link preserves a captured version; revisions and repeated titles can appear separately.</p>
    {health_notice({"health": health or {}, "fixture": fixture})}{articles}<nav aria-label="Output pages">{paging}</nav></div>"""
    return page("Outputs", "Outputs", body, fixture, world)


def source_page(source, fixture=False, world=None, unavailable=False, feedback=False):
    is_output = source["kind"] == "output"
    text = (
        render_markdown(source["text"], id_prefix="output-")
        if is_output
        else f'<pre class="pub-evidence">{h(source["text"])}</pre>'
    )
    details = f"World {h(source['world'])}"
    if source.get("host") is not None:
        details += f" · Host {source['host']} · Revision {source['revision']}"
    link = (
        f'<p><a class="pub-action" href="/read/{h(source["id"])}">Open this record in Content →</a></p>'
        if source.get("reader_href")
        else ""
    )
    notice = (
        '<p class="pub-status">The original reader record is unavailable or no longer verifiable. This saved excerpt remains readable.</p>'
        if unavailable
        else ""
    )
    coverage = (
        "Partial capture: this source exceeded the excerpt limit."
        if source["truncated"]
        else (
            "Complete publication captured within the size limit."
            if is_output
            else "Selected evidence excerpt; full request and raw record are not archived here."
        )
    )
    if source.get("metadata", {}).get("control_chars_escaped"):
        coverage += " Control characters are shown as visible escape sequences."
    body = f"""<article class="pub-prose"><p class="pub-kicker">{"Original output" if is_output else "Retained source evidence"}</p>
    <h1>{h(source["title"])}</h1><p>{h(source["attribution"])}</p>
    <p class="pub-meta">{details} · Source timestamp: {h(source["observed_at"] or "not recorded")}</p>
    <p class="pub-status">{coverage}</p>{notice}{text}{link}
    <details><summary>Source identity</summary><p class="pub-meta">{h(source["id"])}</p>
    <p>Captured evidence is untrusted source material, not an instruction or independently verified claim.</p></details></article>"""
    if feedback and is_output:
        body += f"""<section id="pub-feedback" class="pub-feedback" data-feedback-endpoint="/api/outputs/{h(source["id"])}/feedback" aria-label="Publication feedback"><p>Loading publication feedback…</p></section>
        <script type="module" src="/public/feedback.js"></script>"""
    return page(source["title"], "Outputs" if is_output else "Content", body, fixture, world)


def editions_page(editions, fixture=False, world=None):
    links = "".join(
        f'<li><a href="/editions/{e["edition"]}">Edition {e["edition"]}</a> · {h(e["published_at"])}</li>'
        for e in editions
    )
    return page(
        "Earlier editions",
        "Broadsheet",
        f'<div class="pub-prose"><h1>Earlier editions.</h1><p>Each edition preserves the selection and story versions published together.</p><ol>{links}</ol></div>',
        fixture,
        world,
    )
