import os

import pytest


@pytest.fixture(autouse=True)
def _chdir_repo_root(monkeypatch):
    repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    monkeypatch.chdir(repo_root)


@pytest.fixture(autouse=True)
def _chassis_files_in_tmp(monkeypatch, tmp_path):
    """Messages moved out of a conversation are written below WORK_DIR."""
    import chassis

    monkeypatch.setattr(chassis, "WORK_DIR", str(tmp_path))
    monkeypatch.setattr(chassis, "_token_scale", 1.0)
    monkeypatch.setattr(chassis, "_refused_effort", None)
    monkeypatch.setattr(chassis, "_reply_limit", chassis.LOCAL_REPLY_TOKENS)


@pytest.fixture(autouse=True)
def _reset_stage_caches(monkeypatch):
    """The stage's snapshot and blog caches are module-level and outlive monkeypatched directories."""
    from stage import blog, server

    monkeypatch.setattr(server, "_snapshot_cache", None)
    blog._post_cache.clear()
    yield
    blog._post_cache.clear()
