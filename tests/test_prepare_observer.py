"""Provisioning is idempotent and only shares individual files with the service user."""

import os
import shutil
import subprocess

import pytest

from scripts import prepare_observer as provision


@pytest.fixture
def source(tmp_path, monkeypatch):
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    monkeypatch.setattr(provision, "ROOT", checkout)
    for setting in (
        "AURORA_EDGE_DATA",
        "AURORA_EDGE_UID",
        "AURORA_SECRET_DIR",
        "AURORA_ASSETS_DIR",
        "AURORA_VOLUMES_DIR",
    ):
        monkeypatch.delenv(setting, raising=False)
    env = checkout / ".env"
    env.write_text("LLM_BASE_URL=https://api.openai.com/v1\nLLM_API_KEY=secret_for_fixture\n")
    return env


@pytest.mark.skipif(not shutil.which("setfacl"), reason="requires Linux ACL tools")
def test_local_secrets_are_private_idempotent_and_opt_in(source, tmp_path, capsys):
    private = provision.prepare(source)
    login = private / "observer_password"
    key = private / "review_key"
    assert private.stat().st_mode & 0o777 == 0o700
    original = login.read_text()
    assert len(original.strip()) >= 24
    assert key.read_bytes() == b""
    previous_login = tmp_path / "old-login"
    previous_login.write_text("existing-login\n")
    previous_login.chmod(0o600)
    provision.prepare(source, password_file=previous_login, use_model_key=True)
    assert login.read_text() == previous_login.read_text()
    assert login.stat().st_ino != previous_login.stat().st_ino
    assert previous_login.stat().st_mode & 0o777 == 0o600
    assert key.read_text() == "secret_for_fixture\n"
    assert key.stat().st_ino != source.stat().st_ino
    before = [f.stat().st_ino for f in (login, key)]
    provision.prepare(source)
    assert [f.stat().st_ino for f in (login, key)] == before
    if os.getuid() != provision.SERVICE_UID:
        for f in (login, key):
            acl = subprocess.check_output(["getfacl", "-cpn", f], text=True)
            assert f"user:{provision.SERVICE_UID}:r--" in acl
            assert "group::---" in acl and "other::---" in acl
    dedicated = tmp_path / "dedicated"
    dedicated.write_text("different\n")
    provision.prepare(source, review_file=dedicated)
    assert key.read_text() == dedicated.read_text()
    assert key.stat().st_ino != dedicated.stat().st_ino
    provision.prepare(source, disable=True)
    assert key.read_bytes() == b""
    assert login.read_text() == "existing-login\n"
    assert not capsys.readouterr().out


@pytest.mark.parametrize(
    "settings",
    [
        "AURORA_SECRET_DIR=./volumes/edge/two",
        "AURORA_EDGE_DATA=./volumes/private",
        "AURORA_EDGE_DATA=./volumes/telemetry_3/data",
        "AURORA_SECRET_DIR=./volumes/state/data/new",
        "AURORA_SECRET_DIR=./volumes/corpus",
        "AURORA_SECRET_DIR=./books/sub",
        "AURORA_EDGE_DATA=./garden_export",
        "AURORA_EDGE_DATA=.",
        "AURORA_EDGE_UID=0",
    ],
)
def test_refuses_mixed_mounts_before_creating_files(source, settings):
    source.write_text(settings)
    with pytest.raises(SystemExit):
        provision.prepare(source)
    assert list(source.parent.iterdir()) == [source]


@pytest.mark.parametrize("mode", ["link", "hardlink", "symlink-parent", "group-readable"])
def test_existing_permissions_and_links_are_never_widened(source, tmp_path, mode):
    target = tmp_path / "unrelated"
    target.write_text("existing")
    target.chmod(0o600)
    folder = provision.secret_directory(source)
    folder.parent.mkdir()
    if mode == "symlink-parent":
        folder.symlink_to(tmp_path)
    else:
        folder.mkdir(mode=0o700)
        if mode == "link":
            (folder / "observer_password").symlink_to(target)
        elif mode == "hardlink":
            (folder / "observer_password").hardlink_to(target)
        else:
            folder.chmod(0o750)
    with pytest.raises(SystemExit):
        provision.prepare(source)
    assert target.read_text() == "existing"
    assert target.stat().st_mode & 0o777 == 0o600
    if mode == "group-readable":
        assert folder.stat().st_mode & 0o777 == 0o750


def test_explicit_copy_rejects_a_different_upstream_and_invalid_file(source, tmp_path):
    source.write_text("LLM_BASE_URL=https://other.invalid/v1\nLLM_API_KEY=other-upstream\n")
    with pytest.raises(SystemExit, match="OpenAI"):
        provision.prepare(source, use_model_key=True)
    bad = tmp_path / "bad"
    bad.write_text("extra\nline")
    with pytest.raises(SystemExit, match="single"):
        provision.prepare(source, review_file=bad)
    assert not provision.secret_directory(source).exists()
