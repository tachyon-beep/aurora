import time

import pytest

from stage import blog


def test_first_heading():
    assert blog.first_heading("intro\n\n# The *title*\n\n## sub") == "The *title*"
    assert blog.first_heading("no heading") is None
    assert blog.first_heading("```\n# not a heading\n```\n# real") == "real"


def _blog(tmp_path):
    diode = tmp_path / "diode"
    (diode / "blog").mkdir(parents=True)
    return diode


def test_list_posts_missing_folder(tmp_path):
    assert blog.list_posts(str(tmp_path)) == ([], False)
    with pytest.raises(FileNotFoundError):
        blog.list_posts(str(tmp_path / "nowhere"))


def test_list_posts_newest_first_md_only_and_capped(tmp_path, monkeypatch):
    diode = _blog(tmp_path)
    for stem in ("20260817_100000_000000", "20260817_120000_000000", "20260817_110000_000000"):
        (diode / "blog" / f"{stem}.md").write_text("# t", encoding="utf-8")
    (diode / "blog" / "notes.txt").write_text("no", encoding="utf-8")
    names, truncated = blog.list_posts(str(diode))
    assert names == ["20260817_120000_000000", "20260817_110000_000000", "20260817_100000_000000"]
    assert truncated is False
    monkeypatch.setattr(blog, "POSTS_MAX", 2)
    names, truncated = blog.list_posts(str(diode))
    assert names == ["20260817_120000_000000", "20260817_110000_000000"]
    assert truncated is True


def test_list_posts_skips_symlinks_and_directories(tmp_path):
    diode = _blog(tmp_path)
    outside = tmp_path / "outside.md"
    outside.write_text("# secret", encoding="utf-8")
    (diode / "blog" / "20260817_120000_000000.md").symlink_to(outside)
    (diode / "blog" / "20260817_110000_000000.md").mkdir()
    (diode / "blog" / "20260817_100000_000000.md").write_text("# ok", encoding="utf-8")
    assert blog.list_posts(str(diode)) == (["20260817_100000_000000"], False)


@pytest.mark.parametrize(
    "total,page,expected",
    [
        (0, 1, (0, 0, 1)),
        (0, 2, None),
        (10, 1, (0, 10, 1)),
        (11, 1, (0, 10, 2)),
        (11, 2, (10, 11, 2)),
        (11, 3, None),
        (5, 0, None),
        (5, -1, None),
    ],
)
def test_paginate(total, page, expected):
    assert blog.paginate(total, page) == expected


@pytest.mark.parametrize(
    "line,text",
    [("# Tide", "Tide"), ("## Tide ##  ", "Tide"), ("# C# notes", "C# notes"), ("# ###", "")],
)
def test_a_heading_drops_only_its_closing_marks(line, text):
    assert blog.first_heading(line) == text


def test_a_heading_full_of_spaces_is_read_quickly():
    started = time.monotonic()
    assert blog.first_heading("# a" + " " * 60_000 + "b").endswith("b")
    assert time.monotonic() - started < 2
