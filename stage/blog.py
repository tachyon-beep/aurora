"""Listing and dating for the posts an agent publishes.

The agent writes the posts. The dashboard shows them as plain text.
"""

import datetime
import os
import re

from stage.data import contained_file, directory_names

POST_READ_BYTES = 65_536
POSTS_MAX = 1000
POSTS_PER_PAGE = 10


_FENCE_OPEN = re.compile(r"\A {0,3}(`{3,}|~{3,})[ \t]*([^\s`]*).*\Z")
_HEADING = re.compile(r"\A {0,3}(#{1,6})[ \t]+(.*)\Z")


def _heading_text(match):
    """A heading's text without its closing # marks. Plain strips stay linear on long lines."""
    return match.group(2).rstrip(" \t").rstrip("#").rstrip(" \t")


def _fence_closes(line, fence):
    stripped = line.strip()
    return stripped.startswith(fence[0] * len(fence)) and set(stripped) == {fence[0]}


def _lines(text):
    """text split into lines, with CRLF and lone CR normalised to LF first."""
    return text.replace("\r\n", "\n").replace("\r", "\n").split("\n")


def first_heading(text):
    """The text of the first ATX heading outside a code fence, or None."""
    fence = None
    for line in _lines(text):
        if fence is not None:
            if _fence_closes(line, fence):
                fence = None
            continue
        m = _FENCE_OPEN.match(line)
        if m:
            fence = m.group(1)
            continue
        m = _HEADING.match(line)
        if m:
            return _heading_text(m)
    return None


_STAMP_FORMAT = "%Y%m%d_%H%M%S_%f"


def _stamp_epoch(name):
    try:
        parsed = datetime.datetime.strptime(name, _STAMP_FORMAT)
    except ValueError:
        return None
    return parsed.replace(tzinfo=datetime.timezone.utc).timestamp()


def _stamp_label(name, epoch):
    if epoch is None:
        return name
    when = datetime.datetime.fromtimestamp(epoch, datetime.timezone.utc)
    return when.strftime("%Y-%m-%d %H:%M:%S UTC")


def list_posts(diode_dir):
    """(post stems newest first, truncated) for the regular .md files under blog/."""
    blog_dir = os.path.join(diode_dir, "blog")
    try:
        names = sorted((n for n in directory_names(blog_dir) if n.endswith(".md")), reverse=True)
    except FileNotFoundError:
        if os.path.islink(blog_dir) or not os.path.isdir(diode_dir):
            raise
        return [], False
    truncated = len(names) > POSTS_MAX
    kept = []
    for name in names[:POSTS_MAX]:
        if contained_file(diode_dir, os.path.join(blog_dir, name)) is not None:
            kept.append(name[: -len(".md")])
    return kept, truncated


def paginate(total, page, per_page=POSTS_PER_PAGE):
    """(start, end, pages) for a 1-based page over total items, or None when out of range."""
    pages = max(1, -(-total // per_page))
    if not isinstance(page, int) or page < 1 or page > pages:
        return None
    start = (page - 1) * per_page
    return start, min(total, start + per_page), pages
