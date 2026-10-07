import json
import os
import stat
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from aurora_public.feedback import (
    MAX_COUNTER,
    MAX_SIDECAR_BYTES,
    REACTIONS,
    Feedback,
    FeedbackError,
)
from aurora_public.sources import collect_outputs


@pytest.fixture
def publication(tmp_path):
    root = tmp_path / "blog"
    root.mkdir()
    path = root / "20261005_120000_000001.md"
    path.write_text("# A publication\n\nRecorded notes, authored by an unverified agent.\n")
    source = collect_outputs(root, "test-world")["sources"][0]
    return root, path, source


_PROCESS_UPDATES = """
import json
import sys
from aurora_public.feedback import Feedback

feedback = Feedback(sys.argv[1], sys.argv[2])
source = json.loads(sys.argv[3])
for _ in range(int(sys.argv[4])):
    feedback.record(source)
    feedback.record(source, event="reaction", reaction="thinking")
"""


def test_read_missing_sidecar_has_no_filesystem_effect(publication):
    root, post, source = publication
    before = {path.name: (path.read_bytes(), path.stat().st_mtime_ns) for path in root.iterdir()}
    snapshot = Feedback(root, "test-world").read(source)
    assert snapshot["schema"] == 1
    assert snapshot["world"] == "test-world"
    assert snapshot["post"] == post.name
    assert len(snapshot["post_id"]) == 64
    assert snapshot["views"] == 0
    assert snapshot["reacts"] == dict.fromkeys(REACTIONS, 0)
    assert {
        path.name: (path.read_bytes(), path.stat().st_mtime_ns) for path in root.iterdir()
    } == before


def test_view_reactions_and_restarts_preserve_markdown_and_attribution(publication):
    root, post, source = publication
    original = post.read_bytes(), post.stat().st_mtime_ns
    feedback = Feedback(root, "test-world")
    assert feedback.record(source)["views"] == 1
    assert feedback.record(source)["views"] == 2
    for reaction in REACTIONS:
        assert feedback.record(source, event="reaction", reaction=reaction)["reacts"][reaction] == 1
    feedback.record(source, event="reaction", reaction="heart")
    snapshot = Feedback(root, "test-world").read(source)
    assert snapshot["views"] == 2
    assert snapshot["reacts"] == {"thumbsup": 1, "heart": 2, "thinking": 1, "surprised": 1}
    assert (post.read_bytes(), post.stat().st_mtime_ns) == original
    sidecar = root / (post.name + ".feedback.json")
    assert json.loads(sidecar.read_text()) == snapshot
    assert stat.S_IMODE(sidecar.stat().st_mode) == 0o644
    assert source["attribution"] == "Shared agent publication; author unverified"
    assert collect_outputs(root, "test-world")["sources"] == [source]
    assert not list(root.glob("*.tmp"))


def test_captured_content_versions_share_one_post_identity(publication):
    root, post, first = publication
    feedback = Feedback(root, "test-world")
    first_counts = feedback.record(first)
    post.write_text("# An amended publication\n\nThe same filename has revised content.\n")
    second = collect_outputs(root, "test-world")["sources"][0]
    assert second["id"] != first["id"]
    assert feedback.record(second)["post_id"] == first_counts["post_id"]
    assert feedback.read(first)["views"] == feedback.read(second)["views"] == 2


def test_threads_and_distinct_adapter_instances_do_not_lose_updates(publication):
    root, _, source = publication

    def update(_):
        feedback = Feedback(root, "test-world")
        feedback.record(source)
        feedback.record(source, event="reaction", reaction="heart")

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(update, range(80)))
    snapshot = Feedback(root, "test-world").read(source)
    assert snapshot["views"] == snapshot["reacts"]["heart"] == 80


def test_processes_use_the_same_publication_lock(publication):
    root, _, source = publication
    processes = []
    try:
        for _ in range(3):
            processes.append(
                subprocess.Popen(
                    [
                        sys.executable,
                        "-c",
                        _PROCESS_UPDATES,
                        str(root),
                        "test-world",
                        json.dumps(source),
                        "12",
                    ],
                    cwd=Path(__file__).resolve().parents[1],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                )
            )
        for process in processes:
            stdout, stderr = process.communicate(timeout=20)
            assert process.returncode == 0, (stdout, stderr)
    finally:
        for process in processes:
            if process.poll() is None:
                process.kill()
            process.communicate(timeout=5)
    snapshot = Feedback(root, "test-world").read(source)
    assert snapshot["views"] == snapshot["reacts"]["thinking"] == 36


def test_reads_during_updates_get_consistent_snapshots_without_transient_failures(publication):
    root, _, source = publication
    feedback = Feedback(root, "test-world")
    feedback.record(source)

    def updates():
        for _ in range(50):
            feedback.record(source)

    def reads():
        snapshots = [feedback.read(source) for _ in range(150)]
        assert all(1 <= snapshot["views"] <= 51 for snapshot in snapshots)
        assert all(snapshot["reacts"] == dict.fromkeys(REACTIONS, 0) for snapshot in snapshots)

    with ThreadPoolExecutor(max_workers=3) as pool:
        jobs = [pool.submit(updates), pool.submit(reads), pool.submit(reads)]
        for job in jobs:
            job.result()
    assert feedback.read(source)["views"] == 51


@pytest.mark.parametrize(
    "event,reaction",
    [
        ("invented", None),
        (None, None),
        ([], None),
        ("view", "heart"),
        ("reaction", None),
        ("reaction", "fire"),
        ("reaction", []),
    ],
)
def test_invalid_events_create_no_files(publication, event, reaction):
    root, _, source = publication
    before = set(root.iterdir())
    with pytest.raises(FeedbackError):
        Feedback(root, "test-world").record(source, event=event, reaction=reaction)
    assert set(root.iterdir()) == before


@pytest.mark.parametrize(
    "changes",
    [
        {"kind": "history"},
        {"world": "another-world"},
        {"id": "../../file"},
        {"id": "f" * 63},
        {"id": "g" * 64},
        {"id": None},
        {"metadata": None},
        {"metadata": {"filename": "../outside.md"}},
        {"metadata": {"filename": "/tmp/outside.md"}},
        {"metadata": {"filename": "nested/post.md"}},
        {"metadata": {"filename": "post\\outside.md"}},
        {"metadata": {"filename": "../.env"}},
        {"metadata": {"filename": "post..md"}},
        {"metadata": {"filename": ".hidden.md"}},
        {"metadata": {"filename": "bad\nname.md"}},
        {"metadata": {"filename": "image.png"}},
        {"metadata": {"filename": "é.md"}},
        {"metadata": {"filename": "p" * 201 + ".md"}},
    ],
)
def test_untrusted_sources_cannot_choose_arbitrary_paths(publication, changes):
    root, _, source = publication
    before = set(root.iterdir())
    feedback = Feedback(root, "test-world")
    with pytest.raises(FeedbackError):
        feedback.read(source | changes)
    with pytest.raises(FeedbackError):
        feedback.record(source | changes)
    assert set(root.iterdir()) == before


def test_deleted_or_nonregular_publications_are_not_given_sidecars(publication):
    root, post, source = publication
    post.unlink()
    with pytest.raises(FeedbackError):
        Feedback(root, "test-world").record(source)
    assert list(root.iterdir()) == []
    post.mkdir()
    with pytest.raises(FeedbackError):
        Feedback(root, "test-world").record(source)
    assert list(root.iterdir()) == [post]


def test_symlink_publication_and_parent_directory_are_rejected(publication, tmp_path):
    root, post, source = publication
    outside = tmp_path / "outside.md"
    outside.write_text("# External file\n")
    post.unlink()
    post.symlink_to(outside)
    with pytest.raises(FeedbackError):
        Feedback(root, "test-world").record(source)
    assert not (root / (post.name + ".feedback.json")).exists()
    assert outside.read_text() == "# External file\n"
    linked = tmp_path / "linked-blog"
    linked.symlink_to(root, target_is_directory=True)
    with pytest.raises(FeedbackError):
        Feedback(linked, "test-world").read(source)
    nested = tmp_path / "parent-link"
    nested.symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(FeedbackError):
        Feedback(nested / "blog", "test-world").record(source)


@pytest.mark.parametrize("suffix", [".feedback.json", ".feedback.lock"])
def test_symlink_sidecar_and_lock_are_rejected_without_touching_target(
    publication, tmp_path, suffix
):
    root, post, source = publication
    outside = tmp_path / "target.json"
    outside.write_bytes(b"Do not change this external target.\n")
    (root / (post.name + suffix)).symlink_to(outside)
    with pytest.raises(FeedbackError):
        Feedback(root, "test-world").record(source)
    assert outside.read_bytes() == b"Do not change this external target.\n"


def test_hardlinked_sidecar_and_publication_are_rejected(publication, tmp_path):
    root, post, source = publication
    feedback = Feedback(root, "test-world")
    sidecar = root / (post.name + ".feedback.json")
    external = tmp_path / "shared.json"
    external.write_text(json.dumps(feedback.read(source)))
    os.link(external, sidecar)
    before = external.read_bytes()
    with pytest.raises(FeedbackError):
        feedback.record(source)
    assert external.read_bytes() == sidecar.read_bytes() == before
    sidecar.unlink()
    os.link(post, tmp_path / "linked-post.md")
    with pytest.raises(FeedbackError):
        feedback.record(source)


@pytest.mark.parametrize(
    "changes",
    [
        {"schema": 2},
        {"schema": True},
        {"world": "different"},
        {"post": "different.md"},
        {"post_id": "f" * 64},
        {"views": -1},
        {"views": True},
        {"views": 1.5},
        {"views": MAX_COUNTER + 1},
        {"reacts": {"heart": 1}},
        {"reacts": dict.fromkeys(REACTIONS, -1)},
        {"reacts": dict.fromkeys(REACTIONS, True)},
        {"unexpected": "payload"},
    ],
)
def test_invalid_existing_sidecars_are_rejected_not_overwritten(publication, changes):
    root, post, source = publication
    feedback = Feedback(root, "test-world")
    sidecar = root / (post.name + ".feedback.json")
    sidecar.write_text(json.dumps(feedback.read(source) | changes))
    before = sidecar.read_bytes()
    with pytest.raises(FeedbackError):
        feedback.read(source)
    with pytest.raises(FeedbackError):
        feedback.record(source)
    assert sidecar.read_bytes() == before


@pytest.mark.parametrize(
    "raw", [b"not json", b"\xff", b"[]", b"{" + b"x" * MAX_SIDECAR_BYTES, b'{"views":1,"views":2}']
)
def test_malformed_duplicate_or_oversized_json_stays_unchanged(publication, raw):
    root, post, source = publication
    sidecar = root / (post.name + ".feedback.json")
    sidecar.write_bytes(raw)
    with pytest.raises(FeedbackError):
        Feedback(root, "test-world").record(source)
    assert sidecar.read_bytes() == raw


def test_counter_overflow_does_not_overwrite_sidecar(publication):
    root, post, source = publication
    feedback = Feedback(root, "test-world")
    snapshot = feedback.read(source)
    snapshot["views"] = MAX_COUNTER
    sidecar = root / (post.name + ".feedback.json")
    sidecar.write_text(json.dumps(snapshot))
    before = sidecar.read_bytes()
    with pytest.raises(FeedbackError, match="maximum"):
        feedback.record(source)
    assert sidecar.read_bytes() == before


def test_atomic_replace_failure_leaves_previous_counts_and_cleans_temporary(
    publication, monkeypatch
):
    root, post, source = publication
    feedback = Feedback(root, "test-world")
    feedback.record(source)
    sidecar = root / (post.name + ".feedback.json")
    before = sidecar.read_bytes()

    def fail(*args, **kwargs):
        raise OSError("simulated replace failure")

    monkeypatch.setattr(os, "replace", fail)
    with pytest.raises(FeedbackError):
        feedback.record(source)
    assert sidecar.read_bytes() == before
    assert not list(root.glob("*.tmp"))
