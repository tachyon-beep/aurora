import io
import os
import subprocess
import tarfile
from pathlib import Path

import pytest

from scripts import copy_corpus_scores


ROOT = Path(__file__).resolve().parents[1]
SCORE = b"**kern\n4c\n*-\n"


def _extracted(tmp_path):
    extracted = tmp_path / "extracted"
    repository = extracted / "score-repo"
    repository.mkdir(parents=True)
    destination = tmp_path / "notation" / "fixture"
    destination.parent.mkdir()
    return extracted, repository, destination


def test_regular_scores_preserve_paths_bytes_and_readable_permissions(tmp_path):
    extracted, repository, destination = _extracted(tmp_path)
    for composer in ("first", "second"):
        directory = repository / composer
        directory.mkdir()
        (directory / "same.krn").write_bytes(SCORE)
    (repository / "README.md").write_text("provider prose")
    (repository / "rendered.pdf").write_bytes(b"rendering")
    copy_corpus_scores.copy_scores(extracted, destination)
    assert {p.relative_to(destination).as_posix() for p in destination.rglob("*.krn")} == {
        "first/same.krn",
        "second/same.krn",
    }
    assert all(p.read_bytes() == SCORE for p in destination.rglob("*.krn"))
    assert not (destination / "README.md").exists()
    assert not (destination / "rendered.pdf").exists()
    assert destination.stat().st_mode & 0o777 == 0o755
    assert (destination / "first/same.krn").stat().st_mode & 0o777 == 0o644


def test_score_and_directory_links_and_special_files_are_excluded(tmp_path):
    extracted, repository, destination = _extracted(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "private.krn").write_text("synthetic private marker")
    (repository / "absolute.krn").symlink_to(outside / "private.krn")
    (repository / "relative.krn").symlink_to("../../outside/private.krn")
    (repository / "internal.krn").symlink_to("normal.krn")
    (repository / "ancestor").symlink_to(outside, target_is_directory=True)
    (repository / "broken.krn").symlink_to("missing")
    os.mkfifo(repository / "pipe.krn")
    (repository / "normal.krn").write_bytes(SCORE)
    copy_corpus_scores.copy_scores(extracted, destination)
    assert [p.name for p in destination.iterdir()] == ["normal.krn"]
    assert (destination / "normal.krn").read_bytes() == SCORE


@pytest.mark.parametrize("root_kind", ["link", "file", "multiple"])
def test_invalid_archive_root_is_rejected_without_publishing(tmp_path, root_kind):
    extracted, repository, destination = _extracted(tmp_path)
    if root_kind == "multiple":
        (extracted / "extra").mkdir()
    else:
        repository.rmdir()
        if root_kind == "link":
            outside = tmp_path / "outside"
            outside.mkdir()
            (outside / "private.krn").write_text("synthetic private marker")
            repository.symlink_to(outside, target_is_directory=True)
        else:
            repository.write_bytes(SCORE)
    with pytest.raises((OSError, ValueError)):
        copy_corpus_scores.copy_scores(extracted, destination)
    assert not destination.exists()
    assert list(destination.parent.iterdir()) == []


def test_failed_import_can_be_retried_without_an_incomplete_cache_hit(tmp_path, monkeypatch):
    extracted, repository, destination = _extracted(tmp_path)
    (repository / "normal.krn").write_bytes(SCORE)
    original = copy_corpus_scores.shutil.copyfileobj

    def fail(source, target):
        target.write(b"partial")
        raise OSError("synthetic interrupted copy")

    monkeypatch.setattr(copy_corpus_scores.shutil, "copyfileobj", fail)
    with pytest.raises(OSError, match="interrupted"):
        copy_corpus_scores.copy_scores(extracted, destination)
    assert not destination.exists()
    assert list(destination.parent.iterdir()) == []
    monkeypatch.setattr(copy_corpus_scores.shutil, "copyfileobj", original)
    copy_corpus_scores.copy_scores(extracted, destination)
    assert (destination / "normal.krn").read_bytes() == SCORE


def test_existing_destination_link_is_not_followed_or_replaced(tmp_path):
    extracted, repository, destination = _extracted(tmp_path)
    (repository / "normal.krn").write_bytes(SCORE)
    outside = tmp_path / "outside"
    outside.mkdir()
    destination.symlink_to(outside, target_is_directory=True)
    with pytest.raises(FileExistsError):
        copy_corpus_scores.copy_scores(extracted, destination)
    assert destination.is_symlink()
    assert list(outside.iterdir()) == []


@pytest.mark.parametrize("top_level_link", [False, True])
def test_fetch_kern_rejects_archive_links_without_network_or_private_files(
    tmp_path, top_level_link
):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "private.krn").write_text("synthetic private marker")
    archive = tmp_path / "scores.tar.gz"
    with tarfile.open(archive, "w:gz") as tar:
        link = tarfile.TarInfo("repo" if top_level_link else "repo/leak.krn")
        link.type = tarfile.SYMTYPE
        link.linkname = str(outside if top_level_link else outside / "private.krn")
        tar.addfile(link)
        if not top_level_link:
            normal = tarfile.TarInfo("repo/composer/normal.krn")
            normal.size = len(SCORE)
            tar.addfile(normal, io.BytesIO(SCORE))
    binaries = tmp_path / "bin"
    binaries.mkdir()
    curl = binaries / "curl"
    curl.write_text('#!/bin/sh\nexec cat "$CORPUS_TEST_TAR"\n')
    curl.chmod(0o755)
    script = (ROOT / "scripts/fetch_corpus.sh").read_text()
    function = "fetch_kern() {" + script.split("fetch_kern() {", 1)[1].split("\n}\n", 1)[0]
    output = tmp_path / "out"
    (output / "notation").mkdir(parents=True)
    result = subprocess.run(
        [
            "sh",
            "-c",
            "set -eu\nREPO_DIR=$1\nOUT=$2\n"
            + function
            + "\n}\nfetch_kern fixture synthetic/repo main\n"
            + "fetch_kern fixture synthetic/repo main\n",
            "fixture",
            str(ROOT),
            str(output),
        ],
        env={
            "PATH": f"{binaries}:/usr/bin:/bin",
            "TMPDIR": str(tmp_path),
            "CORPUS_TEST_TAR": str(archive),
        },
        capture_output=True,
        timeout=10,
    )
    destination = output / "notation/fixture"
    if top_level_link:
        assert result.returncode != 0
        assert not destination.exists()
    else:
        assert result.returncode == 0, result.stderr.decode()
        assert (destination / "composer/normal.krn").read_bytes() == SCORE
        assert not (destination / "leak.krn").exists()
