"""Request-local editorial references preserve canonical evidence identities."""

import json

import pytest

from aurora_public.newsroom import Newsroom
from aurora_public.writer import HttpWriter, WriterError, bounded_packet
from tests.test_public_writer import Transport, config, envelope, newsroom, publish, source


def request_packet(transport):
    request = json.loads(transport.calls[0][0].data)
    return json.loads(request["messages"][1]["content"])


def test_http_request_uses_short_references_without_changing_evidence(tmp_path):
    store = newsroom(tmp_path)
    store.apply([publish()])
    store.ingest([source("new-evidence", "A newly recorded observation.")])
    packet = store.candidate_packet()
    limits = config()
    original = bounded_packet(packet, limits)
    transport = Transport(envelope([]))

    assert HttpWriter(limits, transport).write(packet) == []
    submitted = request_packet(transport)
    assert [item["id"] for item in submitted["sources"]] == ["source/1", "source/2"]
    assert submitted["candidates"][0]["id"] == "candidate/1"
    assert submitted["candidates"][0]["source_ids"] == ["source/1"]
    assert submitted["stories"][0]["source_ids"] == ["source/2"]
    for canonical, local in zip(original["sources"], submitted["sources"], strict=True):
        assert {name: value for name, value in canonical.items() if name != "id"} == {
            name: value for name, value in local.items() if name != "id"
        }
    assert store.candidate_packet() == packet


@pytest.mark.parametrize("action", ["publish", "update", "retire", "watch"])
def test_http_decisions_restore_canonical_references_before_apply(tmp_path, action):
    store = newsroom(tmp_path)
    if action in {"update", "retire"}:
        store.apply([publish()])
        store.apply([dict(publish(slug="remaining-lead"), kind="lead")])
    store.ingest([source("new-evidence", "A newly recorded observation.")])
    packet = store.candidate_packet()
    canonical_source = packet["candidates"][0]["source_ids"][0]
    canonical_candidate = packet["candidates"][0]["id"]
    if action == "publish":
        decision = publish("source/1")
    elif action == "watch":
        decision = {"action": action, "source_ids": ["source/1"]}
    else:
        decision = {"action": action, "slug": "recorded-result", "source_ids": ["source/1"]}
    decision["candidate_ids"] = ["candidate/1"]
    transport = Transport(envelope([decision]))

    restored = HttpWriter(config(), transport).write(packet)
    assert restored == [
        dict(decision, source_ids=[canonical_source], candidate_ids=[canonical_candidate])
    ]
    store.apply(
        restored, expected_edition=packet["edition"], expected_state_version=packet["state_version"]
    )
    if action == "watch":
        assert store.candidates("watchlist")[0]["id"] == canonical_candidate
    elif action == "retire":
        assert store.story("recorded-result")["status"] == "archived"
    else:
        assert store.story("recorded-result")["source_ids"] == [canonical_source]


@pytest.mark.parametrize(
    "field,reference",
    [
        ("source_ids", "source/999"),
        ("source_ids", "candidate/1"),
        ("candidate_ids", "candidate/999"),
        ("candidate_ids", "source/1"),
    ],
)
def test_unknown_and_cross_kind_references_remain_rejected(tmp_path, field, reference):
    store = newsroom(tmp_path)
    decision = dict(publish("source/1"), candidate_ids=["candidate/1"])
    decision[field] = [reference]
    transport = Transport(envelope([decision]))
    with pytest.raises(WriterError, match="unknown decision reference"):
        HttpWriter(config(), transport).write(store.candidate_packet())
    assert store.snapshot()["edition"] == 0


def test_alias_and_canonical_duplicate_references_remain_rejected(tmp_path):
    store = newsroom(tmp_path)
    decision = publish("source/1")
    decision["source_ids"].append("evidence-1")
    transport = Transport(envelope([decision]))
    with pytest.raises(WriterError, match="duplicate decision reference"):
        HttpWriter(config(), transport).write(store.candidate_packet())


def test_request_references_distinguish_candidate_identity_from_revised_source(tmp_path):
    store = Newsroom(tmp_path / "newsroom.sqlite", "offline-test")
    evidence = dict(
        source("revision-one", "A recorded observation. " * 1000),
        kind="history",
        host=2,
        revision=1,
        key="record-key",
        reader_href="/history?host=2&entry=record-key&rev=1",
        metadata={"provenance": "recorded tool output"},
    )
    store.ingest([evidence])
    revised = dict(evidence, id="revision-two", revision=2)
    store.ingest([revised])
    packet = store.candidate_packet()
    decision = dict(publish("source/1"), candidate_ids=["candidate/1"])
    transport = Transport(envelope([decision]))

    restored = HttpWriter(config(), transport).write(packet)
    assert restored[0]["source_ids"] == ["revision-two"]
    assert restored[0]["candidate_ids"] == ["revision-one"]
    submitted = request_packet(transport)
    assert submitted["sources"][0] == dict(
        bounded_packet(packet, config())["sources"][0], id="source/1"
    )
    assert submitted["sources"][0]["text_bytes"] == len(revised["text"].encode())
    assert submitted["sources"][0]["truncated"] is True
    store.apply(restored)
    assert store.story("recorded-result")["source_ids"] == ["revision-two"]


def test_known_canonical_references_remain_valid(tmp_path):
    store = newsroom(tmp_path)
    decision = dict(publish(), candidate_ids=["evidence-1"])
    assert HttpWriter(config(), Transport(envelope([decision]))).write(
        store.candidate_packet()
    ) == [decision]
