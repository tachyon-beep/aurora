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
