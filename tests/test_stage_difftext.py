"""Comparisons of text that an agent wrote must stay correct and must end soon."""

import difflib
import random
import time
from pathlib import Path

import pytest

from stage import difftext

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("name", ["agent.py", "chassis.py", "docker-compose.yml"])
@pytest.mark.parametrize("n", [0, 1, 3])
def test_ordinary_edits_give_the_same_diff_as_difflib(name, n):
    old = (ROOT / name).read_text(encoding="utf-8").splitlines()
    pick = random.Random(n)
    new = [line + " " * (pick.random() < 0.1) for line in old if pick.random() > 0.1]
    pair = (old, new, "before", "after")
    assert list(difftext.unified_diff(*pair, n=n, lineterm="")) == list(
        difflib.unified_diff(*pair, n=n, lineterm="")
    )
    assert not list(difftext.unified_diff(old, old))
    assert list(difftext.unified_diff([], ["a\n"])) == list(difflib.unified_diff([], ["a\n"]))


def test_texts_made_to_be_slow_still_give_a_complete_diff():
    old = [str(i % 101) for i in range(20_000)]
    new = [str(-i % 101) for i in range(20_000)]
    started = time.monotonic()
    lines = list(difftext.unified_diff(old, new, n=0))[2:]
    assert time.monotonic() - started < 20
    # Every line is still accounted for: what was not matched is shown as changed.
    removed = sum(line.startswith("-") for line in lines)
    added = sum(line.startswith("+") for line in lines)
    assert removed == added > 0


def test_a_matcher_over_its_limit_reports_no_matches():
    same = ["{}"] * 50_000
    matcher = difftext.BoundedMatcher(same, same, autojunk=False)
    assert [block.size for block in matcher.get_matching_blocks()] == [0]
