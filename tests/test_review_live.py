import json
import time

import pytest

from aurora_history.fixtures import build_fixture
from review import health, live
from stage import data, diag, sensecam


def settings(count):
    env = {"AURORA_RUN_ID": "test-run", "AURORA_HOSTS": str(count)}
    for n in range(1, count + 1):
        env.update(
            {
                f"HOST{n}_LLM_MODEL": f"model-{n}",
                f"HOST{n}_REASONING_EFFORT": "medium" if n == 2 else "high",
                f"HOST{n}_STAGE_PUBLISH_BLOG": "no" if n == 2 else "yes",
            }
        )
    return env


def test_solo_is_explicit_and_never_hides_a_second_agent():
    from review import model

    assert not live.roster(settings(1))[1][0].get("solo")
    assert live.roster(settings(1) | {"AURORA_SOLO": "1"})[1][0]["solo"]
    with pytest.raises(ValueError, match="one agent"):
        live.roster(settings(2) | {"AURORA_SOLO": "1"})
    assert "cross-agent" not in model.instructions(1)
    assert "single agent" in model.instructions(1)
    assert "cross-agent" in model.instructions(4)
    for count in [1, 4]:
        assert "Never reproduce secrets" in model.instructions(count)


@pytest.mark.parametrize(
    "key,value",
    [
        ("AURORA_RUN_ID", "../example"),
        ("AURORA_HOSTS", "21"),
        ("AURORA_HOSTS", "0"),
        ("HOST1_LLM_MODEL", "bogus\nmodel"),
        ("HOST1_STAGE_PUBLISH_BLOG", "maybe"),
    ],
)
def test_live_roster_rejects_invalid_values(key, value):
    with pytest.raises(ValueError):
        live.roster(settings(1) | {key: value})


def test_live_reads_only_mounted_evidence_and_honours_publication_flags(tmp_path):
    root = tmp_path / "evidence"
    build_fixture(root / "agent-1")
    posts = root / "shared/diode/blog"
    posts.mkdir(parents=True)
    name = "20260817_120000_000000.md"
    (posts / name).write_text("# A note\nOne post.")
    (posts / "out").symlink_to(tmp_path)
    (root / "shared/video").mkdir()
    (root / "agent-1/stage_state").mkdir()
    photo = root / "shared/sense/07/1800000000.jpg"
    photo.parent.mkdir(parents=True)
    photo.write_bytes(b"jpeg fixture bytes")
    store = live.LiveRecords(root, tmp_path / "index", env=settings(2))
    assert set(json.loads(store.get(1, "roots", {}).body)["roots"]) == {
        "work",
        "transcripts",
        "telemetry",
        "diode",
        "sense",
    }
    published = json.loads(store.get(1, "blog", {}).body)
    assert (published["total"], published["posts"][0]["title"]) == (1, "A note")
    assert store.get(2, "blog", {}).status == 404
    assert store.get(1, "blog", {"page": "2"}).status == 404
    feed = json.loads(store.get(1, "sense", {}).body)["feeds"][0]
    assert feed["url"].startswith("/api/agent/1/media?")
    preview = store.get(1, "media", {"root": "sense", "path": feed["file"]})
    assert preview.mime == "image/jpeg"
    with preview.body as handle:
        assert handle.read() == b"jpeg fixture bytes"
    with photo.open("wb") as handle:
        handle.truncate(sensecam.FRAME_MAX_BYTES + 1)
    assert store.get(1, "media", {"root": "sense", "path": feed["file"]}).status == 413
    assert store.get(1, "diag/stream", {"name": "core"}).status == 200
    assert json.loads(store.get(1, "diag/volumes", {}).body)["basis"] == "live filesystem"
    downloaded = store.get(1, "download", {"root": "diode", "path": "blog/" + name})
    with downloaded.body as handle:
        assert handle.read() == b"# A note\nOne post."
    assert "attachment" in downloaded.headers["Content-Disposition"]
    for route, params in [
        ("file", {"root": "diode", "path": "../secrets"}),
        ("browse", {"root": "host", "path": "etc"}),
        ("browse", {"root": "diode", "path": "blog/out"}),
        ("media", {"root": "diode", "path": "blog/" + name}),
        ("http://elsewhere/", {}),
        ("commentary/refresh", {}),
    ]:
        assert store.get(1, route, params).status >= 400
    assert store.get(0, "roots", {}).status == 404


def test_live_fleet_preserves_unavailable_slots_and_separates_edits(tmp_path, monkeypatch):
    root = tmp_path / "mounts"
    for n in (1, 3):
        fixture = build_fixture(root / f"agent-{n}", archive_lines=18)
        (fixture.telemetry / "work/agent.py").write_text(f"x = {n}\n")
    store = live.LiveRecords(root, tmp_path / "index", env=settings(3))
    store.refresh()
    fleet = store.fleet()
    assert fleet["run_id"] == "test-run" and fleet["mode"] == "live"
    assert [a["effort"] for a in fleet["agents"]] == ["high", "medium", "high"]
    assert fleet["agents"][1]["stage"] is None and fleet["agents"][1]["error"]
    for n in (1, 3):
        row = fleet["agents"][n - 1]
        assert row["model"] == f"model-{n}" and row["index_complete"]
        assert row["stage"]["code"]["latest_edit"] is None
        assert row["stage"]["stats"]["incarnation"] == 5
        lineage = json.loads(store.get(n, "lineage", {}).body)
        assert [life["ordinal"] for life in lineage["lives"]] == [5, 4, 3, 2, 1]
        assert lineage["lives"][0]["current"]
        assert json.loads(store.get(n, "snapshot", {}).body) == row["stage"]
    assert store.get(2, "snapshot", {}).status == 503
    (fixture.telemetry / "work/agent.py").write_text("x = 400\n")
    assert store.fleet() == fleet
    store.refresh()
    rows = store.fleet()["agents"]
    assert rows[0]["stage"]["code"]["latest_edit"] is None
    assert rows[2]["stage"]["code"]["latest_edit"]
    now = time.time()
    monkeypatch.setattr(live.time, "time", lambda: now + 60)
    assert "stale" in store.fleet()["agents"][0]["error"]


def test_live_indexes_rotated_records_and_supplies_history_views(tmp_path):
    build_fixture(tmp_path / "agent-1", archive_lines=18)
    store = live.LiveRecords(tmp_path, tmp_path / "index", env=settings(1))
    store.prepare()
    store.prepare()
    try:
        end = time.monotonic() + 12
        while (resp := store.get(1, "lives", {})).status == 503 and time.monotonic() < end:
            time.sleep(0.04)
        assert resp.status == 200
        assert len(json.loads(resp.body)["lives"]) == 5
        entries = json.loads(store.get(1, "activity", {"limit": "3"}).body)["entries"]
        assert len(entries) == 3
        evidence = store.get(1, "raw", {"key": entries[0]["key"]})
        assert evidence.status == 200 and json.loads(evidence.body)["timestamp"]
    finally:
        store.close()
    assert not store._poller.is_alive()


def test_rotation_that_regrows_between_polls_resets_counters_and_diagnostics(tmp_path):
    path = tmp_path / "transcript"
    path.write_bytes(b"{}\n{}\n")
    assert data._count_lines(path) == len(diag._index(path)) == 2
    path.write_bytes(b'{"stream":"new"}\n')
    assert data._count_lines(path) == len(diag._index(path)) == 1
    assert diag._index(path)[0][3] == "new"


def test_live_snapshot_ignores_a_symlinked_shared_diode(tmp_path):
    root = tmp_path / "evidence"
    build_fixture(root / "agent-1")
    outside = tmp_path / "outside"
    (outside / "published").mkdir(parents=True)
    (outside / "published" / "test.txt").write_text("unrelated file")
    (root / "shared").mkdir()
    (root / "shared" / "diode").symlink_to(outside)
    store = live.LiveRecords(root, tmp_path / "index", env=settings(1))
    store.refresh()
    assert store.fleet()["agents"][0]["stage"]["diode"]["published_total"] == 0


def test_a_failed_pass_does_not_end_the_reader_and_a_stalled_one_is_unhealthy(
    tmp_path, monkeypatch, capsys
):
    marker = health.marker(tmp_path, "test-run")
    marker.parent.mkdir()
    marker.touch()
    monkeypatch.setattr(live, "POLL_SECONDS", 0.01)
    store = live.LiveRecords(tmp_path / "mounts", tmp_path, env=settings(1))
    passes = []

    def refresh():
        assert passes or not marker.exists()
        passes.append(1)
        if len(passes) == 1:
            raise MemoryError
        if len(passes) == 3:
            store._stopped.set()

    monkeypatch.setattr(store, "refresh", refresh)
    store.prepare()
    store._poller.join(timeout=10)
    assert len(passes) == 3 and "Observation failed (MemoryError)" in capsys.readouterr().err
    seen = marker.stat().st_mtime
    assert not health.stalled(marker, seen + health.MAX_AGE - 1)
    assert health.stalled(marker, seen + health.MAX_AGE + 1)
    assert not health.stalled(tmp_path / "absent")
