import datetime
import gzip
import io
import json
import os

import pytest

from aurora_history.sources import DirectorySource
from review import evidence, model, report
from review.evidence import host_window

BASE = datetime.datetime(2026, 11, 1, tzinfo=datetime.UTC).timestamp()


def exchange(seconds, *, text="", tools=(), stream="core"):
    at = datetime.datetime.fromtimestamp(BASE + seconds, datetime.UTC).isoformat()
    calls = [{"function": {"name": name, "arguments": "{}"}} for name in tools]
    return (
        json.dumps(
            {
                "timestamp": at,
                "stream": stream,
                "request": {"messages": [{"role": "tool", "content": "fixture result"}]},
                "response": {
                    "choices": [
                        {
                            "message": {
                                "content": text,
                                "tool_calls": calls,
                                "reasoning_content": "private fixture reasoning",
                                "reasoning_summary": "provider summary",
                            }
                        }
                    ]
                },
            }
        ).encode()
        + b"\n"
    )


def source(root, *, notes=(), archived=b"", live=b""):
    transcripts = root / "transcripts"
    transcripts.mkdir(parents=True)
    if archived:
        (transcripts / "agent_life_transcript-segment-A.jsonl.gz").write_bytes(
            gzip.compress(archived)
        )
    (transcripts / "agent_life_transcript.jsonl").write_bytes(live)
    tombs = root / "telemetry" / "work" / "tombstones"
    tombs.mkdir(parents=True)
    for i, at in enumerate(notes):
        p = tombs / f"incarnation-{i}.txt"
        p.write_text(f"Handoff {i}")
        os.utime(p, (BASE + at, BASE + at))
    return DirectorySource(transcripts, root / "telemetry")


def test_review_includes_only_last_completed_and_current_partial_lives(tmp_path):
    repeated = exchange(4, tools=["read"] * 5 + ["write"])
    archived = exchange(1) + exchange(2, text="on first boundary") + repeated + repeated
    live = (
        exchange(4, text="different exchange at the same timestamp")
        + exchange(6, text="current begins here")
        + exchange(7, stream="vision")
        + exchange(8, text="at cutoff")
        + exchange(9, text="after cutoff")
    )
    s = source(tmp_path, notes=[2, 6, 12], archived=archived, live=live)
    r = host_window(s, 10, BASE + 8)
    assert r["agent"] == 10
    completed, current = r["lives"]
    assert (completed["number"], completed["turns"], completed["status"]) == (2, 4, "completed")
    assert completed["tool_counts"] == {"read": 10, "write": 2}
    assert completed["handoff"] == "Handoff 1"
    assert len(completed["sample"][1]["actions"]) == 4
    assert current["number"] == 3 and current["status"] == "current"
    assert [x["speech"] for x in current["sample"]] == ["current begins here", "at cutoff"]
    assert completed["sample"][0]["reasoning"] == "private fixture reasoning"


def test_review_first_life_samples_endpoints_and_only_collapses_whole_rotated_segment(tmp_path):
    live = b"".join(exchange(i, text=str(i), tools=["read"]) for i in range(25))
    s = source(tmp_path, archived=live, live=live)
    r = host_window(s, 1, BASE + 100)
    assert len(r["lives"]) == 1
    life = r["lives"][0]
    assert (life["number"], life["status"], life["turns"], life["tool_counts"]) == (
        1,
        "current",
        25,
        {"read": 25},
    )
    assert len(life["sample"]) == 24
    assert [life["sample"][i]["speech"] for i in (0, -1)] == ["0", "24"]


def test_undated_handoffs_and_exchanges_are_disclosed(tmp_path, monkeypatch):
    from aurora_history.sources import TombstoneInfo

    s = source(tmp_path, live=b'{"timestamp":null}\n' + exchange(1))
    monkeypatch.setattr(
        s, "list_tombstones", lambda: [TombstoneInfo("incarnation-undated.txt", None, 3)]
    )
    result = host_window(s, 1, BASE + 5)
    assert result["lives"][0]["turns"] == 1
    assert len(result["coverage_notes"]) == 2


def completed_response(agents):
    return {
        "agents": [
            {
                "agent": n,
                "paragraph": f"Paragraph {n}",
                "headline": "An agent at work",
                "brief": "Building a tool.",
                "evidence_at": "",
                "intent": [
                    {
                        "intended": "Build a clock.",
                        "happened": "The clock ran.",
                        "status": "achieved",
                        "evidence_at": "unobserved",
                    }
                ],
            }
            for n in agents
        ],
        "trends": ["First observation.", "Second observation."],
        "section": "In the workshop",
        "headline": "A new tool appears",
        "standfirst": "An experiment begins.",
        "lead": ["The agent read a file.", "A second agent explored."],
    }


def model_stub(monkeypatch, payload):
    calls = []

    class Opener:
        def open(self, request, timeout):
            calls.append(request)
            return io.BytesIO(json.dumps(payload).encode())

    monkeypatch.setattr(model.urllib.request, "build_opener", lambda *args: Opener())
    return calls


def envelope(value):
    return {
        "status": "completed",
        "output": [
            {"type": "reasoning", "summary": []},
            {"type": "message", "content": [{"type": "output_text", "text": json.dumps(value)}]},
        ],
    }


def test_one_medium_astra_responses_call_contains_all_agent_windows(monkeypatch):
    ids = list(range(1, 11))
    windows = [{"agent": n, "lives": [{"turns": n}]} for n in ids]
    expected = completed_response(reversed(ids))
    calls = model_stub(monkeypatch, envelope(expected))
    earlier = {"cutoff": 5, "headline": "Before", "agents": [{"agent": 1, "brief": "Old"}]}
    assert model.review(windows, "fixture-key", earlier) == expected
    (req,) = calls
    assert req.full_url == "https://api.openai.com/v1/responses"
    assert req.get_method() == "POST" and req.get_header("Authorization") == "Bearer fixture-key"
    body = json.loads(req.data)
    assert body["model"] == "gpt-6.3-astra" and body["reasoning"] == {"effort": "medium"}
    assert "previous_edition" in body["instructions"]
    assert body["store"] is False and "tools" not in body
    assert body["text"]["format"]["strict"] is True
    schema = body["text"]["format"]["schema"]
    assert set(schema["required"]) == set(schema["properties"]) == expected.keys()
    agent = schema["properties"]["agents"]["items"]
    assert set(agent["required"]) == set(agent["properties"]) == expected["agents"][0].keys()
    evidence = json.loads(body["input"])
    assert evidence["agents"] == windows
    assert evidence["previous_edition"]["headline"] == "Before"
    assert evidence["previous_edition"]["agents"][0]["brief"] == "Old"


@pytest.mark.parametrize(
    "invalid",
    [
        completed_response([1, 1]),
        completed_response([1, 2]) | {"lead": ["one"]},
        completed_response([1, 2]) | {"standfirst": " "},
        completed_response([1, 2]) | {"headline": 5},
        {
            **completed_response([1, 2]),
            "agents": [a | {"intent": []} for a in completed_response([1, 2])["agents"]],
        },
        completed_response([1, 3]),
        completed_response([1]),
        completed_response([True, 2]),
        completed_response([1, 2]) | {"trends": "ab"},
        completed_response([1, 2]) | {"trends": [" ", "x"]},
        {
            "agents": [{"agent": 1, "paragraph": ""}, {"agent": 2, "paragraph": "ok"}],
            "trends": ["A", "B"],
        },
    ],
)
def test_invalid_model_output_is_rejected(monkeypatch, invalid):
    model_stub(monkeypatch, envelope(invalid))
    with pytest.raises(ValueError):
        model.review([{"agent": 1}, {"agent": 2}], "fixture")


def test_snapshot_report_uses_manifest_cutoff_and_keeps_unavailable_agents(tmp_path, monkeypatch):
    (tmp_path / "fleet.json").write_text(
        json.dumps({"captured_at": BASE + 2, "agents": [{"agent": 10}, {"agent": 1}]})
    )
    source(tmp_path / "agent-10", live=exchange(1) + exchange(2) + exchange(3))
    key_file = tmp_path / "review_key"
    key_file.write_text("fixture")

    def respond(windows, key, previous):
        assert [w["agent"] for w in windows] == [1, 10]
        assert windows[0]["lives"] == [] and windows[0]["coverage_notes"]
        reply = completed_response([10, 1])
        reply["agents"][0]["evidence_at"] = windows[1]["lives"][0]["sample"][0]["at"]
        reply["agents"][1]["evidence_at"] = "unobserved"
        return reply

    monkeypatch.setattr(report.model, "review", respond)
    data = report.generate(tmp_path, key_file)
    assert [a["agent"] for a in data["agents"]] == [1, 10]
    assert data["agents"][0]["coverage_notes"]
    assert data["agents"][0]["evidence_at"] is None
    assert data["agents"][0]["intent"][0]["evidence_at"] is None
    assert data["agents"][1]["evidence_at"] == json.loads(exchange(1))["timestamp"]
    assert data["agents"][1]["lives"] == [
        {"number": 1, "status": "current", "turns": 2, "new_turns": 2, "sampled": 2}
    ]
    assert data["cutoff"] == BASE + 2
    assert (data["model"], data["effort"]) == ("gpt-6.3-astra", "medium")


def test_no_paid_request_when_no_evidence_is_available(tmp_path, monkeypatch):
    (tmp_path / "fleet.json").write_text(
        json.dumps({"captured_at": BASE, "agents": [{"agent": 1}]})
    )

    def unexpected_call(*args):
        pytest.fail("No model should be contacted")

    monkeypatch.setattr(report.model, "review", unexpected_call)
    with pytest.raises(ValueError, match="No recorded turns"):
        report.generate(tmp_path)


def test_response_read_is_bounded(monkeypatch):
    monkeypatch.setattr(model, "RESPONSE_LIMIT", 64)
    requests = model_stub(monkeypatch, envelope(completed_response([1])))
    with pytest.raises(ValueError, match="too large"):
        model.review([{"agent": 1}], "test")
    assert len(requests) == 1


@pytest.mark.parametrize(
    "total,new,expected",
    [
        (5, 2, [0, 1, 2, 3, 4]),
        (100, None, [0, 24, 49, 74, 99]),
        (100, 0, [0, 19, 39, 59, 79, 99]),
        (100, 3, [0, 96, 97, 98, 99]),
        (100, 97, [0, 2, 3, 51, 99]),
    ],
)
def test_sampling_favours_turns_the_last_edition_did_not_see(total, new, expected):
    picked = evidence.choose(total, new, 5)
    if new == 3:
        assert picked[-3:] == [97, 98, 99] and len(picked) == 5
    elif new == 97:
        assert len(picked) == 5 and sum(n >= 3 for n in picked) == 3 and picked[-1] == 99
    else:
        assert picked == expected


def test_a_cut_text_keeps_its_end():
    cut = evidence.excerpt("start " + "x" * 500 + " end", 60, 20)
    assert len(cut) == 60 and cut.startswith("start") and cut.endswith(" end")
