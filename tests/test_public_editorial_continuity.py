"""Editorial throughput, rotation guidance and safe operational diagnostics."""

import json

import pytest

from aurora_public.newsroom import Newsroom
from aurora_public.writer import (
    EditorialWorker,
    FakeWriter,
    ProviderConfig,
    WriterError,
    build_messages,
)


def evidence(identifier, observed_at):
    return {
        "id": identifier,
        "kind": "output",
        "world": "continuity-test",
        "title": "Recorded observation",
        "text": "A substantive recorded development.",
        "observed_at": observed_at,
        "attribution": "Unverified author",
        "truncated": False,
        "metadata": {},
    }


def test_worker_reaches_recent_evidence_while_retaining_backlog_capacity(tmp_path):
    room = Newsroom(tmp_path / "newsroom.sqlite", "continuity-test")
    room.ingest(
        [evidence(f"old-{n}", "2026-10-05T12:00:00Z") for n in range(40)]
        + [evidence(f"recent-{n}", "2026-10-05T14:00:00Z") for n in range(16)]
    )
    fake = FakeWriter([], config=ProviderConfig(maximum_daily_requests=3, max_candidates=4))
    assert EditorialWorker(room, fake, clock=lambda: 100).cycle()["status"] == "quiet"
    ids = [candidate["id"] for candidate in fake.calls[0]["candidates"]]
    assert sum(identifier.startswith("recent-") for identifier in ids) == 2
    assert sum(identifier.startswith("old-") for identifier in ids) == 2


@pytest.mark.parametrize(
    ("exception", "category"),
    [
        (WriterError("invalid active story or lead count"), "active_story_limit"),
        (WriterError("unknown decision field"), "decision_fields"),
        (WriterError("provider returned invalid JSON"), "provider_json"),
        (WriterError("private-key https://private.example hostile response"), "writer_rejection"),
        (OSError("private-key https://private.example hostile response"), "unexpected_failure"),
    ],
)
def test_failed_cycle_reports_fixed_category_without_exception_text(tmp_path, exception, category):
    room = Newsroom(tmp_path / "newsroom.sqlite", "continuity-test")
    room.ingest([evidence("pending", "2026-10-05T14:00:00Z")])

    def failing(packet):
        raise exception

    result = EditorialWorker(room, FakeWriter(callback=failing), clock=lambda: 100).cycle()
    assert result["status"] == "failed"
    assert result["failure_kind"] == category
    assert result["error"] == "editorial cycle failed"
    assert "private" not in str(result) + str(room.attempts())


def test_editorial_contract_explains_full_page_rotation_and_retained_evidence(tmp_path):
    room = Newsroom(tmp_path / "newsroom.sqlite", "continuity-test")
    room.ingest([evidence("pending", "2026-10-05T14:00:00Z")])
    messages = build_messages(room.candidate_packet(), ProviderConfig())
    instructions = messages[0]["content"]
    assert "Retirement is editorial rotation" in instructions
    assert "retire" in instructions and "same batch" in instructions
    assert "does not mean its reporting was false" in instructions


def test_editorial_contract_distinguishes_transport_settings_and_pending_candidates(tmp_path):
    room = Newsroom(tmp_path / "newsroom.sqlite", "continuity-test")
    room.ingest([evidence("pending", "2026-10-05T14:00:00Z")])
    instructions = build_messages(room.candidate_packet(), ProviderConfig())[0]["content"]
    assert 'The exact top-level shape is {"decisions": [...]}' in instructions
    assert 'Do not include "type" or "json_object"' in instructions
    assert "candidate_ids must come only from candidates[].id" in instructions
    assert "Historical story citations are not pending candidates" in instructions


def test_retirement_schema_uses_concrete_slug_field_and_closed_decision_fields(tmp_path):
    room = Newsroom(tmp_path / "newsroom.sqlite", "continuity-test")
    room.ingest([evidence("pending", "2026-10-05T14:00:00Z")])
    packet = json.loads(build_messages(room.candidate_packet(), ProviderConfig())[1]["content"])
    schema = packet["decision_schema"]
    assert "story_identity" not in schema
    example = next(x for x in schema["examples"] if x["action"] == "retire")
    assert set(example) == {"action", "slug", "source_ids", "reason"}
    assert "slug" in schema["allowed_decision_fields"]
    assert "story_identity" not in schema["allowed_decision_fields"]


def test_reasoning_cycle_has_bounded_time_to_use_large_completion_allowance():
    config = ProviderConfig(timeout_seconds=600, max_output_tokens=65536, thinking="enabled")
    assert config.timeout_seconds == 600
    with pytest.raises(WriterError, match="timeout"):
        ProviderConfig(timeout_seconds=601)


def test_grouped_candidate_source_decisions_honor_advertised_fifty_reference_limit(tmp_path):
    room = Newsroom(tmp_path / "newsroom.sqlite", "continuity-test")
    sources = [evidence(f"pending-{n}", "2026-10-05T14:00:00Z") for n in range(48)]
    room.ingest(sources)
    decisions = [{"action": "dismiss", "source_ids": [s["id"] for s in sources]}]
    fake = FakeWriter(decisions, config=ProviderConfig(maximum_daily_requests=5, max_candidates=48))
    result = EditorialWorker(room, fake, clock=lambda: 100).cycle()
    assert result["status"] == "reviewed"
    assert len(room.candidates("dismissed")) == 48
    assert room.snapshot()["edition"] == 0
