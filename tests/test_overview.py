"""Operator summaries should consume local evidence without starting services."""

import json
import socket

import pytest

from aurora_history.sources import LIVE_NAME
from scripts import overview


@pytest.fixture
def env(monkeypatch):
    values = {}
    monkeypatch.setattr(overview, "_env", lambda name, default="": values.get(name, default))
    return values


def test_endpoint_stage_pair(env):
    env.update(
        STAGE_SUMMARY_BASE_URL="https://s/v1/",
        STAGE_SUMMARY_API_KEY="stage-key",
        LLM_BASE_URL="https://l/v1",
        LLM_API_KEY="llm-key",
        LLM_MODEL="m",
    )
    assert overview.summary_endpoint() == ("https://s/v1/chat/completions", "stage-key", "m")


def test_endpoint_stage_url_without_key_does_not_borrow_llm_key(env):
    env.update(
        STAGE_SUMMARY_BASE_URL="https://s/v1", LLM_BASE_URL="https://l/v1", LLM_API_KEY="llm-key"
    )
    env["STAGE_SUMMARY_MODEL"] = "sm"
    assert overview.summary_endpoint() == ("https://s/v1/chat/completions", "", "sm")


def test_endpoint_stage_key_alone_is_not_sent_to_llm_url(env):
    env.update(STAGE_SUMMARY_API_KEY="stage-key", LLM_BASE_URL="https://l/v1", LLM_MODEL="m")
    env["LLM_API_KEY"] = "llm-key"
    assert overview.summary_endpoint() == ("https://l/v1/chat/completions", "llm-key", "m")


def test_endpoint_unconfigured(env):
    assert overview.summary_endpoint() is None


def test_summary_reads_each_slot_without_network(tmp_path, env, capsys, monkeypatch):
    env.update(
        LLM_MODEL="one",
        HOST2_LLM_MODEL="two",
        REASONING_EFFORT="high",
        HOST2_REASONING_EFFORT="medium",
        LLM_API_KEY="never-print",
    )
    monkeypatch.setattr(socket, "socket", lambda *a, **kw: pytest.fail("No network needed"))
    for root, stamp in [("transcripts", "first"), ("transcripts_2", "second")]:
        folder = tmp_path / root / "data"
        folder.mkdir(parents=True)
        (folder / LIVE_NAME).write_text(
            json.dumps({"timestamp": stamp})
            + "\n"
            + json.dumps({"timestamp": "later", "stream": "extra"})
            + "\n"
        )
    overview.main(["--run-dir", str(tmp_path), "--hosts", "2"])
    output = capsys.readouterr().out
    assert "never-print" not in output
    assert [json.loads(line) for line in output.splitlines()] == [
        {
            "agent": 1,
            "model": "one",
            "effort": "high",
            "live_segment_lines": 2,
            "last_core_timestamp": "first",
        },
        {
            "agent": 2,
            "model": "two",
            "effort": "medium",
            "live_segment_lines": 2,
            "last_core_timestamp": "second",
        },
    ]


def test_saved_run_uses_captured_roster_and_reports_missing_files(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(overview, "_env", lambda *a: pytest.fail("Snapshot owns the roster"))
    (tmp_path / "fleet.json").write_text(
        json.dumps({"agents": [{"agent": 1, "model": "saved", "effort": "high", "stage": None}]})
    )
    overview.main(["--snapshot", str(tmp_path)])
    assert json.loads(capsys.readouterr().out) == {
        "agent": 1,
        "model": "saved",
        "effort": "high",
        "live_segment_lines": None,
        "last_core_timestamp": None,
    }


@pytest.mark.parametrize("count", ["0", "21"])
def test_invalid_slot_counts_are_rejected(count):
    with pytest.raises(SystemExit, match="2"):
        overview.main(["--hosts", count])
