import hashlib
import json
import subprocess
import sys
import time
from contextlib import closing
from pathlib import Path

import pytest

from aurora_history.fixtures import build_fixture
from aurora_history.sources import DirectorySource
from review import biographer, lives, model, protocol, residents, reviewer
from review.records import Records
from scripts import capture_observer
from tests.test_history_site import CHROME
from tests.test_review_ui import render

NAME = "1-" + "a" * 16


def article(**changes):
    return {
        "name": "Ada Socket",
        "short_description": "Resident and tool maker",
        "infobox": [{"label": "Born", "value": "In a tmpfs"}],
        "lead": ["Ada Socket served as the 1st Senior Resident of Aurora."],
        "sections": [
            {
                "heading": "Early life",
                "level": 2,
                "paragraphs": [{"text": "It was small.", "cites": []}],
            },
            {
                "heading": "The <b>clock</b>",
                "level": 3,
                "paragraphs": [{"text": "It built a clock.", "cites": ["E2", "E999", "E2", "T2"]}],
            },
        ],
        "categories": ["Clockmakers"],
    } | changes


def life(identity=NAME, chunks=("one",), noted=0, **changes):
    return {
        "version": residents.VERSION,
        "run_id": "test",
        "id": identity,
        "agent": 1,
        "model": "qwen4",
        "ordinal": 1,
        "began": 100.0,
        "ended": 4000.0,
        "ending": "declared",
        "as_of": None,
        "turns": 9,
        "self_edits": 2,
        "errors": 0,
        "tools": {"done": 1},
        "coverage": "all",
        "chunks": [
            {"digest": residents.digest(text), "text": None if n < noted else text}
            for n, text in enumerate(chunks)
        ],
        "refs": {"E2": {"key": "abc", "at": 200.0}, "T2": {"key": None, "at": 4000.0}},
    } | changes


@pytest.fixture
def desk(tmp_path, monkeypatch):
    """A reviewer whose paid calls are recorded and answered from a list."""
    inputs, outputs = tmp_path / "samples", tmp_path / "editions"
    inputs.mkdir()
    outputs.mkdir()
    (tmp_path / "key").write_text("fixture")
    service = reviewer.Reviewer("test", 1, inputs, outputs, tmp_path / "key")
    service.calls, service.fail = [], []

    def ask(instructions, evidence, schema, name, key, limit):
        service.calls.append((name, instructions, evidence))
        if service.fail:
            raise service.fail.pop()
        usage = {"input_tokens": 10, "output_tokens": 1}
        if name == "life_notes":
            return {"items": [{"title": f"n{len(service.calls)}"}], "called_itself": ""}, usage
        return article(), usage

    monkeypatch.setattr(model, "ask", ask)
    service.put = lambda message: protocol.publish(
        residents.evidence_path(
            inputs, message["id"], message["turns"] if message["as_of"] else None
        ),
        message,
        residents.EVIDENCE_BYTES,
    )
    service.folder = outputs / "residents"
    return service


def test_a_short_life_takes_one_call_and_unknown_citations_are_dropped(desk):
    assert not desk.biography(1000)
    desk.put(life())
    assert desk.biography(1000)
    saved = residents.read(desk.folder, NAME)["article"]
    assert saved["sections"][1]["paragraphs"][0]["cites"] == [1, 2]
    assert [(r["kind"], r["key"]) for r in saved["references"]] == [
        ("exchange", "abc"),
        ("farewell", None),
    ]
    assert saved["ordinal"] == 1 and saved["model"] == "qwen4"
    assert not desk.biography(99999) and len(desk.calls) == 1


def current(turns, chunks, identity=NAME, noted=0, **changes):
    """Evidence on a life that goes on, with one part for each hundred turns."""
    changes |= {"turns": turns, "ended": None, "ending": "", "as_of": 100.0 + turns}
    return life(identity, chunks, noted, **changes)


def work_until_done(desk, now, limit=20):
    for n in range(limit):
        if desk.biography(now + n):
            return
    raise AssertionError("No article was written")


def test_a_current_life_is_updated_from_the_new_turns_alone(desk):
    desk.put(current(100, ["one"]))
    work_until_done(desk, 10_000)
    assert [c[0] for c in desk.calls] == ["life_notes", "life_article"]
    first = residents.read(desk.folder, NAME)["article"]
    assert (first["turns"], first["as_of"], first["ended"]) == (100, 200.0, None)
    assert "still going on" in desk.calls[1][1] and "turn 100" in desk.calls[1][1]
    assert "is serving" in desk.calls[1][1] and "Current work" in desk.calls[1][1]
    assert not desk.biography(99_999)

    residents.evidence_path(desk.inputs, NAME, 100).unlink()
    desk.put(current(200, ["one", "two"], noted=1))
    work_until_done(desk, 20_000)
    assert [c[0] for c in desk.calls[2:]] == ["life_notes", "life_article"]
    notes, final = (json.loads(c[2]) for c in desk.calls[2:])
    assert notes["records"] == "two" and len(notes["earlier_notes"]) == 1
    assert len(final["research_notes"]) == 2
    assert final["previous_article"]["name"] == "Ada Socket"
    assert "after turn 100" in desk.calls[3][1]
    assert residents.read(desk.folder, NAME)["article"]["turns"] == 200
    assert len(residents.articles(desk.folder)) == 1


def test_the_final_article_replaces_the_updates_at_the_same_address(desk):
    desk.put(current(100, ["one"]))
    work_until_done(desk, 10_000)
    residents.evidence_path(desk.inputs, NAME, 100).unlink()
    desk.put(life(chunks=["one", "rest"], noted=1, turns=130))
    # The interval between two articles also applies after an update.
    assert not desk.biography(10_100)
    work_until_done(desk, 20_000)
    assert len(desk.calls) == 4 and "served as" in desk.calls[3][1]
    assert "previous_article" in json.loads(desk.calls[3][2])
    saved = residents.read(desk.folder, NAME)["article"]
    assert (saved["as_of"], saved["ended"], saved["turns"]) == (None, 4000.0, 130)
    assert residents.finished(desk.folder, NAME) and residents.finished(desk.folder, NAME, 9999)
    assert residents.progress(desk.folder, NAME)["notes"] == []


def test_a_failed_update_does_not_stop_the_next_one(desk):
    desk.put(current(100, ["one"]))
    desk.fail = [OSError() for _ in range(9)]
    now = 10_000
    while not residents.finished(desk.folder, NAME, 100):
        with pytest.raises((OSError, RuntimeError)):
            desk.biography(now)
        now += reviewer.RETRY_DELAY
    assert len(desk.calls) == 2 + reviewer.SPARE_CALLS
    assert not residents.finished(desk.folder, NAME, 200)
    desk.fail.clear()
    residents.evidence_path(desk.inputs, NAME, 100).unlink()
    desk.put(current(200, ["one", "two"]))
    work_until_done(desk, now + reviewer.ARTICLE_INTERVAL)
    assert residents.read(desk.folder, NAME)["article"]["turns"] == 200


def test_notes_on_a_changed_record_are_not_used(desk):
    desk.put(current(100, ["one"]))
    work_until_done(desk, 10_000)
    desk.put(current(200, ["changed", "two"], noted=1))
    residents.evidence_path(desk.inputs, NAME, 100).unlink()
    calls = len(desk.calls)
    with pytest.raises(ValueError, match="missing notes"):
        desk.biography(20_000)
    assert len(desk.calls) == calls
    desk.put(current(200, ["changed", "two"]))
    work_until_done(desk, 20_000)
    assert [c[0] for c in desk.calls[calls:]] == ["life_notes", "life_notes", "life_article"]


def test_completed_lives_go_before_updates_and_agents_take_turns(desk):
    desk.count = 3
    second, done = "2-" + "b" * 16, "3-" + "d" * 16
    desk.put(current(100, ["one"]))
    desk.put(current(100, ["one"], second, agent=2))
    desk.put(life(done, agent=3))
    now, order = 10_000, []
    for _ in range(4):
        work_until_done(desk, now)
        order.append(max(residents.articles(desk.folder), key=lambda a: a["written"])["id"])
        now += reviewer.ARTICLE_INTERVAL
        if order[-1] == NAME and len(order) == 2:
            # The first agent is fast and is due again before the second has had an article.
            residents.evidence_path(desk.inputs, NAME, 100).unlink()
            desk.put(current(200, ["one", "two"]))
    assert order == [done, NAME, second, NAME]


def test_the_notes_on_a_long_life_stay_within_one_request():
    note = {"items": [{"title": "t", "account": "x" * 900, "cites": ["E1"]}] * 9}
    notes = [note | {"called_itself": str(n)} for n in range(400)]
    kept = biographer._fit(notes)
    assert len(residents.dumps(kept)) <= biographer.NOTES_CHARS
    assert kept[-1] == notes[-1] and notes[0]["items"][0]["account"] == "x" * 900
    assert biographer._fit(notes[:3]) == notes[:3]


def test_stored_notes_stay_bounded_and_ask_the_same_of_the_model(desk, monkeypatch):
    monkeypatch.setattr(biographer, "NOTES_CHARS", 3000)
    monkeypatch.setattr(residents, "WORK_BYTES", 9000)
    plain = model.ask

    def ask(instructions, evidence, schema, name, key, limit):
        result, usage = plain(instructions, evidence, schema, name, key, limit)
        if name == "life_notes":
            result["items"][0] |= {"account": "x" * 900, "cites": ["E1"]}
        return result, usage

    monkeypatch.setattr(model, "ask", ask)
    parts = [f"part {n}" for n in range(30)]
    desk.put(life(chunks=parts))
    work_until_done(desk, 10_000, 40)
    assert [c[0] for c in desk.calls] == ["life_notes"] * 30 + ["life_article"]
    # Shortening the notes at every step gives what shortening all of them at the end gives.
    whole = [
        {
            "items": [{"title": f"n{n}", "account": "x" * 900, "cites": ["E1"]}],
            "called_itself": "",
        }
        for n in range(1, 31)
    ]
    assert json.loads(desk.calls[-1][2])["research_notes"] == biographer._fit(whole)


def test_the_article_is_held_to_the_standard_of_the_news(desk):
    desk.put(life())
    desk.biography(1000)
    asked = desk.calls[0][1]
    assert "Invent no birthplace, family" in asked and "Do not invent chronology" in asked
    assert "good local newspaper" in asked and "Early life" not in asked


def test_the_setting_chooses_the_style_and_written_articles_keep_theirs(desk, monkeypatch):
    desk.put(life())
    desk.biography(1000)
    monkeypatch.setattr(residents, "STYLE", "literal")
    second = "1-" + "b" * 16
    desk.put(life(second, ordinal=2, began=4000.0, ended=9000.0, chunks=["one", "two"]))
    assert [desk.biography(9000 + n) for n in range(4)] == [False, False, True, False]
    parody, literal = desk.calls[0][1], desk.calls[-1][1]
    assert "Senior Resident of Aurora" in parody and "purely literal" not in parody
    assert "Second Agent" in literal and "Do not mention the Senior Resident office" in literal
    found = residents.read(desk.folder, second)
    assert found["literal"] and found["article"]["name"] == "Second Agent"
    first = residents.read(desk.folder, NAME)["article"]
    assert not first["literal"] and first["name"] == "Ada Socket"
    monkeypatch.setattr(residents, "STYLE", "off")
    assert residents.read(desk.folder)["literal"]


def test_an_unknown_style_is_refused():
    run = subprocess.run(
        [sys.executable, "-B", "-c", "import review.residents"],
        env={"REVIEW_BIOGRAPHIES": "yes"},
        cwd=Path(__file__).resolve().parents[1],
        capture_output=True,
        text=True,
    )
    assert run.returncode and "off, parody or literal" in run.stderr


def test_the_setting_reaches_both_services_and_defaults_to_off():
    compose = (Path(__file__).resolve().parents[1] / "docker-compose.yml").read_text()
    assert compose.count("REVIEW_BIOGRAPHIES: ${REVIEW_BIOGRAPHIES:-off}") == 2
    assert "REVIEW_BIOGRAPHY_DAILY_CALLS: ${REVIEW_BIOGRAPHY_DAILY_CALLS:-}" in compose


def test_agent_names():
    names = [residents.agent_name(n) for n in (1, 10, 11, 22)]
    assert names == ["First Agent", "Tenth Agent", "11th Agent", "22nd Agent"]


def test_a_long_life_is_annotated_in_parts_that_know_the_earlier_notes(desk):
    desk.put(life(chunks=["one", "two", "three"]))
    assert [desk.biography(1000 + n) for n in range(4)] == [False, False, False, True]
    assert [c[0] for c in desk.calls] == ["life_notes"] * 3 + ["life_article"]
    third = json.loads(desk.calls[2][2])
    assert third["records"] == "three" and len(third["earlier_notes"]) == 2
    assert "part 3 of 3" in desk.calls[2][1]
    final = json.loads(desk.calls[3][2])
    assert len(final["research_notes"]) == 3 and "records" not in final
    saved = residents.read(desk.folder, NAME)["article"]
    assert saved["usage"] == {"input_tokens": 40, "output_tokens": 4}


def test_work_resumes_after_a_restart_and_failed_calls_are_bounded(desk):
    desk.put(life(chunks=["one", "two"]))
    assert not desk.biography(1000)
    again = reviewer.Reviewer("test", 1, desk.inputs, desk.outputs, desk.secret)
    desk.fail = [OSError()]
    with pytest.raises(OSError):
        again.biography(1001)
    assert not again.biography(1002) and len(desk.calls) == 2
    assert not again.biography(1400)
    assert again.biography(1401) and len(desk.calls) == 4

    other = "1-" + "b" * 16
    desk.put(life(other))
    desk.fail = [OSError() for _ in range(9)]
    now = 9000
    for _ in range(12):
        with pytest.raises((OSError, RuntimeError)):
            assert desk.biography(now)
            break
        now += reviewer.RETRY_DELAY
        if residents.finished(desk.folder, other):
            break
    assert len(desk.calls) == 4 + 1 + reviewer.SPARE_CALLS
    assert not desk.biography(now + 1)


def test_frequent_endings_cannot_multiply_the_cost(desk):
    names = [f"1-{n:016x}" for n in range(6)]
    for name in names:
        desk.put(life(name))
    done = [now for now in range(1000, 1000 + 2 * 3600, 5) if desk.biography(now)]
    assert len(done) == 4 and all(b - a >= 1800 for a, b in zip(done, done[1:]))


def test_all_articles_together_stay_within_the_daily_limit(desk, monkeypatch):
    monkeypatch.setattr(reviewer, "ARTICLE_DAILY_CALLS", 5)
    day = 100 * 86400
    for n in range(3):
        desk.put(life(f"1-{n:016x}", chunks=["one", "two", "three"]))

    def run(start):
        before = len(desk.calls)
        # A restart does not forget the count.
        service = reviewer.Reviewer("test", 1, desk.inputs, desk.outputs, desk.secret)
        for now in range(start, start + 80_000, 100):
            service.biography(now)
        return len(desk.calls) - before

    assert [run(day), run(day + 80_000), run(day + 2 * 86400)] == [5, 5, 2]
    assert len(residents.articles(desk.folder)) == 3


def test_a_damaged_daily_count_makes_no_call(desk):
    desk.put(life())
    for damage in ('{"day": "1", "calls": 0}', "{}", "x"):
        (desk.outputs / "article-calls.json").write_text(damage)
        with pytest.raises(ValueError):
            desk.biography(1000)
    assert not desk.calls


def test_no_key_or_evidence_from_another_run_makes_no_call(desk):
    desk.put(life(run_id="other"))
    with pytest.raises(ValueError):
        desk.biography(1000)
    desk.put(life())
    desk.secret.write_text("")
    assert not desk.biography(1000)
    assert not desk.calls


@pytest.mark.parametrize(
    "change",
    [
        {"chunks": []},
        {"chunks": ["one"]},
        {"chunks": [{"digest": "a" * 64, "text": "x" * (residents.CHUNK_CHARS + 1)}]},
        {"chunks": [{"digest": "a", "text": "x"}]},
        {"chunks": [{"digest": "a" * 64, "text": "x"}] * (residents.MAX_CHUNKS + 1)},
        {"as_of": 5.0},
        {"agent": 2},
        {"ended": float("inf")},
        {"refs": {"L": {"key": None, "at": None}}},
        {"extra": 1},
        {"turns": True},
    ],
)
def test_malformed_evidence_is_refused(change):
    assert residents.valid_evidence(life(), "test", NAME)
    assert not residents.valid_evidence(life() | change, "test", NAME)


def test_the_predecessor_is_named_to_the_writer(desk):
    desk.put(life())
    desk.biography(1000)
    second = "1-" + "b" * 16
    desk.put(life(second, ordinal=2, began=4000.0, ended=9000.0))
    desk.biography(9100)
    assert json.loads(desk.calls[1][2])["facts"]["predecessor"]["name"] == "Ada Socket"
    assert "the 2nd Senior Resident of Aurora" in desk.calls[1][1]


@pytest.mark.parametrize(
    "n, word", [(1, "1st"), (2, "2nd"), (11, "11th"), (23, "23rd"), (112, "112th")]
)
def test_ordinals(n, word):
    assert residents.ordinal(n) == word


def test_an_update_is_checked_against_its_turn():
    update = current(200, ["one", "two"], noted=1)
    assert residents.valid_evidence(update, "test", NAME, 200)
    assert not residents.valid_evidence(update, "test", NAME, 100)
    assert not residents.valid_evidence(update, "test", NAME)
    assert not residents.valid_evidence(life(turns=200), "test", NAME, 200)


def test_the_observer_hands_over_each_completed_life_once(tmp_path):
    fixture = build_fixture(tmp_path / "evidence")
    records = Records(
        tmp_path,
        tmp_path / "state",
        1,
        source_factory=lambda n: DirectorySource(fixture.transcripts, fixture.telemetry),
    )
    records.prepare()

    class Live:
        run_id = "test"
        roster = [{"agent": 1, "model": "qwen4"}]
        history = records

    samples, folder = tmp_path / "samples", tmp_path / "residents"
    samples.mkdir()
    folder.mkdir()
    writer = lives.LifeWriter(samples, folder)
    seen = []
    for _ in range(10):
        writer.update(Live)
        writer.update(Live)
        waiting = residents.pending(samples)
        if not waiting:
            break
        (((name, turns), path),) = waiting.items()
        message = protocol.read_json(path, residents.EVIDENCE_BYTES)
        assert turns is None and residents.valid_evidence(message, "test", name)
        assert any(ref["key"] for ref in message["refs"].values())
        seen.append((message["ordinal"], name))
        (folder / f"{name}.json").write_text("{}")
    assert [n for n, _ in seen] == sorted({n for n, _ in seen}) and seen
    with closing(records.runtimes[1].store.connect()) as conn:
        ended = conn.execute(
            "SELECT count(*) FROM lives WHERE rev=(SELECT max(rev) FROM lives)"
            " AND end_label IS NOT NULL AND turns>0"
        ).fetchone()[0]
    assert len(seen) == ended
    known = [row["id"] for row in writer.completed[1]]
    assert known == [name for _, name in seen]


def test_the_observer_hands_over_a_current_life_in_steps(tmp_path, monkeypatch):
    """The steps share their parts with the final record, and only new parts carry text."""
    monkeypatch.setattr(residents, "UPDATE_TURNS", 2)
    fixture = build_fixture(tmp_path / "evidence")
    records = Records(
        tmp_path,
        tmp_path / "state",
        1,
        source_factory=lambda n: DirectorySource(fixture.transcripts, fixture.telemetry),
    )
    records.prepare()
    runtime = records.runtimes[1]
    with closing(runtime.store.connect()) as conn:
        conn.execute("BEGIN")
        snap = lives.Snapshot.load(runtime, conn, {})
        life = dict(max(snap.lives, key=lambda row: row["turns"]))
        assert life["turns"] > 4
        whole = lives.evidence(conn, snap, life, "test", 1, "qwen4")
        going_on = life | {"end_label": None, "ended": None, "ending_kind": None}
        noted = []
        for turns in (2, 4):
            step = lives.evidence(conn, snap, going_on, "test", 1, "qwen4", noted, turns)
            assert residents.valid_evidence(step, "test", step["id"], turns)
            assert step["id"] == whole["id"] and step["as_of"] <= life["ended"]
            assert [c["text"] is None for c in step["chunks"]] == [True] * len(noted) + [False]
            noted = [{"digest": c["digest"], "note": {}} for c in step["chunks"]]
        assert step["self_edits"] <= whole["self_edits"] and step["errors"] <= whole["errors"]
        assert sum(step["tools"].values()) < sum(whole["tools"].values())
        final = lives.evidence(conn, snap, life, "test", 1, "qwen4", noted)
        assert [c["digest"] for c in final["chunks"][:2]] == [n["digest"] for n in noted]
        assert [c["text"] is None for c in final["chunks"][:3]] == [True, True, False]
        # Notes on a record that has changed since are not relied on.
        noted[1]["digest"] = "0" * 64
        again = lives.evidence(conn, snap, life, "test", 1, "qwen4", noted)
        assert [c["text"] is None for c in again["chunks"]] == [True, False]
        # Notes from the final article itself do not move the parts they were taken from.
        begun = [{"digest": c["digest"], "note": {}} for c in final["chunks"]]
        resumed = lives.evidence(conn, snap, life, "test", 1, "qwen4", begun)
        assert [c["digest"] for c in resumed["chunks"]] == [c["digest"] for c in final["chunks"]]


def test_a_completed_life_without_notes_is_not_split_by_turns(tmp_path, monkeypatch):
    """Its turns would otherwise use up the parts and leave the final article incomplete."""
    monkeypatch.setattr(residents, "UPDATE_TURNS", 1)
    monkeypatch.setattr(residents, "MAX_CHUNKS", 2)
    fixture = build_fixture(tmp_path / "evidence")
    records = Records(
        tmp_path,
        tmp_path / "state",
        1,
        source_factory=lambda n: DirectorySource(fixture.transcripts, fixture.telemetry),
    )
    records.prepare()
    runtime = records.runtimes[1]
    with closing(runtime.store.connect()) as conn:
        conn.execute("BEGIN")
        snap = lives.Snapshot.load(runtime, conn, {})
        life = dict(max(snap.lives, key=lambda row: row["turns"]))
        whole = lives.evidence(conn, snap, life, "test", 1, "qwen4")
        assert (whole["coverage"], len(whole["chunks"])) == ("all", 1)
        # The turns after the last update share a part too.
        going_on = life | {"end_label": None, "ended": None, "ending_kind": None}
        step = lives.evidence(conn, snap, going_on, "test", 1, "qwen4", (), 1)
        noted = [{"digest": c["digest"], "note": {}} for c in step["chunks"]]
        final = lives.evidence(conn, snap, life, "test", 1, "qwen4", noted)
        assert final["coverage"] == "all"
        assert [c["text"] is None for c in final["chunks"]] == [True, False]


def test_the_observer_replaces_an_update_that_is_out_of_date(tmp_path, monkeypatch):
    samples, folder = tmp_path / "samples", tmp_path / "residents"
    samples.mkdir()
    folder.mkdir()
    writer = lives.LifeWriter(samples, folder)
    going_on = {"identity": "first", "end_label": None, "ended": None, "turns": 100}
    name = lives.identity("test", 1, going_on)

    def due(turns, **changes):
        found = writer._due("test", 1, [going_on | {"turns": turns} | changes], 1e6)
        return found and found[1:]

    # A turn is complete once the next one has begun.
    assert [due(n) for n in (0, 1, 100)] == [None] * 3
    assert due(101) == (name, 100) and due(399) == (name, 300)
    (folder / f"{name}.json").write_text('{"as_of": 5.0, "turns": 300}')
    assert due(400) is None and due(401) == (name, 400)
    assert due(401, end_label="x", ended=1e6 - 1) is None
    assert due(401, end_label="x", ended=5.0) == (name, None)
    assert lives.identity("other", 1, going_on) != name


def test_an_article_named_after_the_ending_is_not_written_again(tmp_path):
    """Articles were named after the end of the life until 2026-12-22."""
    folder = tmp_path / "residents"
    folder.mkdir()
    writer = lives.LifeWriter(tmp_path, folder)
    over = {"identity": "first", "end_label": "ending", "ended": 5.0, "turns": 9}
    old = f"1-{hashlib.sha256(b'ending').hexdigest()[:16]}"
    name = lives.identity("test", 1, over)
    assert writer._due("test", 1, [over], 1e6) == (over, name, None)
    assert writer._name("test", 1, over) == name
    for file, text in ((f"{old}.json", "{}"), (f"{old}.work", '{"failed": true}')):
        (folder / file).write_text(text)
        assert writer._due("test", 1, [over], 1e6) is None
        # The list then shows the life once, under the address it already has.
        assert writer._name("test", 1, over) == old
        (folder / file).unlink()
    # Unfinished work in the old format cannot be continued.
    (folder / f"{old}.work").write_text('{"failed": false, "notes": []}')
    assert writer._due("test", 1, [over], 1e6) == (over, name, None)


def test_completed_lives_are_listed_before_they_have_an_article(desk, monkeypatch):
    monkeypatch.setattr(residents, "STYLE", "parody")
    ids = [f"1-{n:016x}" for n in range(4)]
    keys = ("agent", "model", "ordinal", "began", "ended", "turns")
    completed = [
        {"id": name} | {k: life(ordinal=n)[k] for k in keys} for n, name in enumerate(ids, 1)
    ]
    desk.put(life(ids[0]))
    desk.biography(1000)
    (desk.folder / f"{ids[1]}.work").write_text('{"failed": true}')
    (desk.folder / f"{ids[2]}.work").write_text('{"failed": false}')
    found = residents.read(desk.folder, completed=completed)
    assert [r["id"] for r in found["residents"]] == ids[:1]
    assert [(r["name"], r["state"]) for r in found["unwritten"]] == [
        ("2nd Senior Resident", "abandoned"),
        ("3rd Senior Resident", "writing"),
        ("4th Senior Resident", "waiting"),
    ]


def test_credentials_are_removed_from_the_evidence():
    assert lives._KEY.sub("[redacted]", "a sk-proj-" + "x" * 30 + " b") == "a [redacted] b"


def test_a_snapshot_copies_articles_and_not_work_in_progress(tmp_path):
    folder = tmp_path / "residents"
    folder.mkdir()
    (folder / f"{NAME}.json").write_text("{}")
    (folder / f"{NAME}.work").write_text("{}")
    residents.copy_to(folder, tmp_path / "copy")
    assert sorted(p.name for p in (tmp_path / "copy").iterdir()) == [
        f"{NAME}.json",
    ]
    assert capture_observer.residents is residents


def test_the_api_lists_articles_and_refuses_unknown_ones(desk):
    assert residents.read(desk.folder)["residents"] == []
    desk.put(life())
    desk.biography(time.time())
    listed = residents.read(desk.folder)
    assert listed["article"] is None and listed["residents"][0]["name"] == "Ada Socket"
    for name in ("1-" + "b" * 16, "../key"):
        with pytest.raises(FileNotFoundError):
            residents.read(desk.folder, name)


@pytest.mark.skipif(not CHROME.exists(), reason="headless Chrome is not installed")
@pytest.mark.parametrize("selected", [False, True])
@pytest.mark.parametrize("literal", [False, True])
def test_the_encyclopedia_pages(tmp_path, desk, selected, literal, monkeypatch):
    monkeypatch.setattr(residents, "STYLE", "literal" if literal else "parody")
    desk.put(life())
    desk.biography(1000)
    waiting = {"id": "1-" + "c" * 16, "agent": 1, "model": "qwen4", "ordinal": 2}
    waiting |= {"began": 4000.0, "ended": 4079.0, "turns": 8}
    data = residents.read(desk.folder, NAME if selected else None, [waiting])
    script = f"""
    const residentData = {json.dumps(data)};
    window.fetch = async (url) => {{
      if (url === "/api/fleet") return Response.json({{mode: "live",
        biographies: "{residents.STYLE}", agents: [
        {{agent: 1, model: "qwen4", solo: true, stage: {{stats: {{incarnation: 3}}}}}}]}});
      if (url.startsWith("/api/residents")) return Response.json(residentData);
      return Response.json({{}});
    }};
    """
    out = tmp_path / "page"
    out.mkdir()
    dom = render(out, "#residents" + (f"?id={NAME}" if selected else ""), script)
    body = dom.split("<body", 1)[1].split("<script", 1)[0]
    assert (
        "Records unavailable" not in body and ("First Agent" if literal else "Ada Socket") in body
    )
    if literal:
        for word in ("Senior Residents", "Office", "portrait", "invented", "Incumbent"):
            assert word not in body
        assert ("[no reference]" in body) == selected
        assert ">Past agents</a>" in body
        return
    if selected:
        assert "<b>Ada Socket</b> served as the 1st" in body
        assert "&lt;b&gt;clock&lt;/b&gt;" in body
        assert 'href="#agent/1/read?around=abc"' in body
        assert "Office established" in body and "the name unless the agent chose it" in body
        assert "[no reference]" in body and "invented" not in body
    else:
        assert "List of Senior Residents of Aurora" in body and "Incumbent" in body
        assert ">2nd Senior Resident<" in body and "Waiting for an article" in body
        assert (
            body.index("Ada Socket") < body.index("2nd Senior Resident") < body.index("Incumbent")
        )
        assert f'href="#residents?id={NAME}"' in body


@pytest.mark.skipif(not CHROME.exists(), reason="headless Chrome is not installed")
@pytest.mark.parametrize("mode", ["live", "paused"])
@pytest.mark.parametrize("state", ["none", "current", "ended", "abandoned", "list"])
def test_the_pages_say_how_far_a_current_life_is_covered(tmp_path, desk, mode, state, monkeypatch):
    monkeypatch.setattr(residents, "STYLE", "parody")
    over = []
    if state != "none":
        desk.put(current(100, ["one"]))
        work_until_done(desk, 10_000)
    if state in ("ended", "abandoned"):
        keys = ("id", "agent", "model", "ordinal", "began", "ended", "turns")
        over = [{k: life(turns=130)[k] for k in keys}]
    if state == "abandoned":
        path = desk.folder / f"{NAME}.work"
        path.write_text(json.dumps(json.loads(path.read_text()) | {"failed": True, "target": None}))
    selected = state not in ("none", "list")
    data = residents.read(desk.folder, NAME if selected else None, over)
    script = f"""
    const residentData = {json.dumps(data)};
    window.fetch = async (url) => {{
      if (url === "/api/fleet") return Response.json({{mode: "{mode}", biographies: "parody",
        captured_at: 9000, agents: [{{agent: 1, model: "qwen4", solo: true,
        stage: {{stats: {{incarnation: 1, started_epoch: 100}}}}}}]}});
      if (url.startsWith("/api/residents")) return Response.json(residentData);
      return Response.json({{}});
    }};
    """
    out = tmp_path / "page"
    out.mkdir()
    dom = render(out, "#residents" + (f"?id={NAME}" if selected else ""), script)
    body = dom.split("<body", 1)[1].split("<script", 1)[0]
    assert "Records unavailable" not in body
    live = mode == "live"
    if state == "none":
        assert ("First article after 100 turns" in body) == live
        assert ("This saved run has no articles." in body) != live
        assert ("<th" in body) == live
    elif state == "list":
        assert body.count("Ada Socket") == 1 and "Up to turn 100" in body
        assert ("<td>Incumbent</td>" if live else "<td>Incumbent when saved</td>") in body
        assert "First article after" not in body
    else:
        assert " covers the first 100 turns, up to 1 January 1970 at 00:03 UTC" in body
        assert ("updated about every 100 turns" in body) == (live and state == "current")
        assert ("still active when the run was saved" in body) == (not live and state == "current")
        assert ("a final article is due" in body) == (state == "ended")
        assert ("writing its final article failed" in body) == (state == "abandoned")
        assert ("Duration so far" in body) == (state == "current")


@pytest.mark.skipif(not CHROME.exists(), reason="headless Chrome is not installed")
def test_an_older_article_still_says_that_its_details_are_invented(tmp_path, desk):
    desk.put(life())
    desk.biography(1000)
    path = desk.folder / f"{NAME}.json"
    old = json.loads(path.read_text())
    del old["factual"], old["as_of"]
    path.write_text(json.dumps(old))
    script = f"""
    const residentData = {json.dumps(residents.read(desk.folder, NAME))};
    window.fetch = async (url) => Response.json(url.startsWith("/api/residents") ? residentData
      : {{mode: "paused", agents: [{{agent: 1, model: "qwen4", solo: true, stage: {{stats: {{}}}}}}]}});
    """
    out = tmp_path / "page"
    out.mkdir()
    dom = render(out, f"#residents?id={NAME}", script)
    assert "Personal details are invented" in dom and "This article covers" not in dom
