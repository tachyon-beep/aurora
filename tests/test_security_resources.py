from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from stage import blog, data


def test_directory_budget_counts_irrelevant_entries_and_closes_iterator(monkeypatch):
    seen = []
    closed = []

    @contextmanager
    def entries(_path):
        def names():
            for index in range(100):
                seen.append(index)
                yield SimpleNamespace(name=f"irrelevant-{index}")

        try:
            yield names()
        finally:
            closed.append(True)

    monkeypatch.setattr(data, "DIRECTORY_ENTRIES_MAX", 4)
    monkeypatch.setattr(data.os, "scandir", entries)
    with pytest.raises(data.DirectoryLimitError):
        data.tombstone_paths("/synthetic")
    assert len(seen) == 5 and closed == [True]


@pytest.mark.parametrize(
    "reader",
    [
        data.tombstone_paths,
        data.diode_activity,
        data.diode_published,
        data.diode_spoken,
        blog.list_posts,
    ],
)
def test_all_directory_readers_fail_without_partial_counts(tmp_path, monkeypatch, reader):
    for directory in ("tombstones", "output", "published", "spoken", "blog"):
        child = tmp_path / directory
        child.mkdir()
        for index in range(5):
            (child / f"irrelevant-{index}").touch()
    monkeypatch.setattr(data, "DIRECTORY_ENTRIES_MAX", 4)
    with pytest.raises(data.DirectoryLimitError):
        reader(str(tmp_path))


def test_pages_actions_are_immutable_without_changing_deployment_contract():
    from pathlib import Path
    import re

    text = Path(".github/workflows/pages.yml").read_text()
    uses = re.findall(r"uses: (actions/[a-z-]+)@([^\s]+)", text)
    assert len(uses) == 4
    assert all(re.fullmatch("[a-f0-9]{40}", revision) for _, revision in uses)
    assert "path: site" in text and "pages: write" in text and "id-token: write" in text
