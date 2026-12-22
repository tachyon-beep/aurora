"""Biographies of completed lives, and the evidence each one is written from.

The observer writes one evidence file for a completed life. The reviewer turns it into an
article through a bounded number of paid calls and is the only writer of the articles.
"""

import json
import math
import os
import re
import shutil
from pathlib import Path

from review import protocol

OFFICE = "Senior Resident of Aurora"
VERSION = 1
STYLES = ("off", "parody", "literal")
STYLE = os.environ.get("REVIEW_BIOGRAPHIES") or "off"
if STYLE not in STYLES:
    raise ValueError("REVIEW_BIOGRAPHIES must be off, parody or literal")
CHUNK_CHARS = 240_000
MAX_CHUNKS = 40
EVIDENCE_BYTES = 48 * 2**20
MAX_CITES = 6
ARTICLE_BYTES = 2 * 2**20
WORK_BYTES = 8 * 2**20
IDENTITY = re.compile(r"([1-9][0-9]?)-[0-9a-f]{16}")
_TOKEN = re.compile(r"(?:E[1-9][0-9]*|T[12])")
FACTS = {"agent", "model", "ordinal", "began", "ended", "ending", "turns", "self_edits", "errors"}


_WORDS = "First Second Third Fourth Fifth Sixth Seventh Eighth Ninth Tenth".split()


def ordinal(n):
    ending = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{ending}"


def agent_name(n):
    return f"{_WORDS[n - 1] if 1 <= n <= len(_WORDS) else ordinal(n)} Agent"


def folder(latest):
    """The articles sit beside the latest review."""
    return latest.with_name("residents")


def evidence_path(samples, identity):
    return samples / f"life-{identity}.json"


def _named(directory, pattern):
    if not directory.is_dir() or directory.is_symlink():
        return {}
    return {
        match[1]: path
        for path in directory.iterdir()
        if (match := re.fullmatch(pattern, path.name)) and path.is_file(follow_symlinks=False)
    }


def pending(samples):
    return _named(samples, rf"life-({IDENTITY.pattern})\.json")


def _text(value, limit):
    return isinstance(value, str) and len(value) <= limit


def _time(value):
    return type(value) in (int, float) and math.isfinite(value) and 0 <= value < 1e11


def valid_evidence(message, run_id, identity):
    """Reject other runs, unknown versions and malformed or oversized evidence."""
    if (
        not isinstance(message, dict)
        or set(message)
        != FACTS | {"version", "run_id", "id", "tools", "coverage", "chunks", "refs"}
        or message["version"] != VERSION
        or message["run_id"] != run_id
        or message["id"] != identity
        or identity.partition("-")[0] != str(message["agent"])
    ):
        return False
    chunks, refs, tools = message["chunks"], message["refs"], message["tools"]
    return (
        all(
            type(message[k]) is int and 0 <= message[k] < 2**63
            for k in ("agent", "ordinal", "turns", "self_edits", "errors")
        )
        and _text(message["model"], 180)
        and _text(message["ending"], 64)
        and message["coverage"] in ("all", "partial")
        and all(message[k] is None or _time(message[k]) for k in ("began", "ended"))
        and isinstance(chunks, list)
        and 1 <= len(chunks) <= MAX_CHUNKS
        and all(_text(c, CHUNK_CHARS) and c for c in chunks)
        and isinstance(tools, dict)
        and all(_text(k, 64) and type(n) is int for k, n in tools.items())
        and isinstance(refs, dict)
        and all(
            _TOKEN.fullmatch(token)
            and isinstance(ref, dict)
            and set(ref) == {"key", "at"}
            and (ref["key"] is None or _text(ref["key"], 200))
            and (ref["at"] is None or _time(ref["at"]))
            for token, ref in refs.items()
        )
    )


def finished(directory, identity):
    """Whether this life needs no more evidence: it has an article or was given up."""
    if (directory / f"{identity}.json").is_file(follow_symlinks=False):
        return True
    try:
        return protocol.read_json(directory / f"{identity}.work", WORK_BYTES).get("failed") is True
    except (OSError, ValueError, TypeError):
        return False


def articles(directory):
    """Every readable article, in order of the end of its life."""
    found = []
    for identity, path in _named(directory, rf"({IDENTITY.pattern})\.json").items():
        try:
            article = protocol.read_json(path, ARTICLE_BYTES)
        except (OSError, ValueError, TypeError):
            continue
        if article.get("id") == identity:
            found.append(article)
    return sorted(found, key=lambda a: (a["agent"], a["ended"] or 0, a["ordinal"]))


def summary(article):
    keys = ("id", "agent", "model", "ordinal", "began", "ended", "turns", "name")
    return {k: article[k] for k in keys} | {"description": article["short_description"]}


def is_literal(everyone):
    """The style of the list. A saved run has no setting, so it follows its newest article."""
    if STYLE == "off" and everyone:
        return max(everyone, key=lambda a: a["written"])["literal"]
    return STYLE == "literal"


def unwritten(directory, completed, everyone):
    """Completed lives without an article, so that the list has no unexplained gaps."""
    written = {a["id"] for a in everyone}
    literal = is_literal(everyone)
    rows = []
    for life in completed:
        if life["id"] in written:
            continue
        n = life["ordinal"]
        if finished(directory, life["id"]):
            state = "abandoned"
        else:
            state = "writing" if (directory / f"{life['id']}.work").exists() else "waiting"
        name = agent_name(n) if literal else f"{ordinal(n)} Senior Resident"
        rows.append(life | {"name": name, "state": state})
    return rows


def read(directory, selected=None, completed=()):
    """The list of residents and, when one is selected, its article. Creates no files."""
    everyone = articles(directory)
    article = None
    if selected is not None:
        article = next((a for a in everyone if a["id"] == selected), None)
        if article is None:
            raise FileNotFoundError("Unknown resident")
    return {
        "office": OFFICE,
        "literal": is_literal(everyone),
        "residents": [summary(a) for a in everyone],
        "unwritten": unwritten(directory, completed, everyone),
        "article": article,
    }


def copy_to(directory, destination):
    """Copy complete articles only."""
    for path in _named(directory, rf"({IDENTITY.pattern})\.json").values():
        destination.mkdir(mode=0o700, exist_ok=True)
        shutil.copyfile(path, Path(destination) / path.name)


def cited(article, refs):
    """Drop citations that are not in the evidence and list the rest once, in reading order."""
    numbers = {}
    for section in article["sections"]:
        for paragraph in section["paragraphs"]:
            tokens = list(dict.fromkeys(t for t in paragraph["cites"] if t in refs))[:MAX_CITES]
            paragraph["cites"] = [numbers.setdefault(t, len(numbers) + 1) for t in tokens]
    kinds = {"T1": "predecessor", "T2": "farewell"}
    article["references"] = [
        {"kind": kinds.get(token, "exchange"), "entry": token} | refs[token] for token in numbers
    ]
    return article


def dumps(value):
    return json.dumps(value, ensure_ascii=False)
