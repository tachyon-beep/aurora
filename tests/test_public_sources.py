import hashlib
import json
import os
import sqlite3
from contextlib import closing

import pytest

from aurora_history.store import Store
from aurora_public import sources


def test_history_reads_an_actual_indexer_generated_fixture(tmp_path):
    from aurora_history.fixtures import build_fixture
    from aurora_history.indexer import Indexer
    from aurora_history.records import split_key
    from aurora_history.sources import DirectorySource

    fixture = build_fixture(tmp_path / "fixture")
    store = Store(tmp_path / "state" / "index.sqlite")
    indexer = Indexer(
        store, DirectorySource(fixture.transcripts, fixture.telemetry), tmp_path / "segments"
    )
    indexed = indexer.cycle()
    assert indexed["error"] is None
    result = sources.collect_history(store.path, "fixture-world", 1)
    assert result["status"] == "ok"
    assert result["revision"] == indexed["revision"]
    assert result["anchor"] == result["sources"][0]["key"]
    assert any(source["metadata"]["tools"] for source in result["sources"])
    assert any(source["metadata"]["lifenumber"] for source in result["sources"])
    for source in result["sources"]:
        split_key(source["key"])
    two_call = next(
        source
        for source in result["sources"]
        if source["metadata"]["tools"] == ["write_file", "validate"]
    )
    assert "return str(len(text.split()))" in two_call["text"]
    assert "Changed line 427:" in two_call["text"]
    assert "agent.py: no syntax errors" in two_call["text"]
    assert {call["result_state"] for call in two_call["metadata"]["call_evidence"]} == {"observed"}
    assert "not independent verification" in two_call["text"]


def history(tmp_path, count=3, bound=None):
    store = Store(tmp_path / "index.sqlite")
    with closing(store.connect()) as conn, conn:
        for seq in range(1, count + 1):
            conn.execute(
                "INSERT INTO entries(seq,sha,occ,key,segment,line,offset,length,timestamp,"
                "stream,kind,has_reply,reasoning,output,prompt,input)"
                " VALUES(?,?,1,?,'live',1,0,100,?,'core','loop',1,?,?,?,?)",
                (
                    seq,
                    str(seq),
                    f"{seq:064x}",
                    f"2026-10-05T12:00:0{seq}Z",
                    "Considering the next step.",
                    f"Output {seq}",
                    "PRIVATE SYSTEM PROMPT",
                    "PRIVATE INPUT",
                ),
            )
            conn.execute("INSERT INTO placement(rev,seq,life_ix,turn) VALUES(1,?,1,?)", (seq, seq))
        conn.execute("INSERT INTO revisions(id,max_seq) VALUES(1,?)", (bound or count,))
        conn.execute("INSERT INTO lives(rev,ix,ordinal) VALUES(1,1,2)")
        conn.execute(
            "INSERT INTO calls(seq,pos,name,arguments,self_edit)"
            " VALUES(1,0,'read_file','{\"path\":\"agent.py\"}',0)"
        )
    return store


def test_history_real_schema_is_bounded_and_has_exact_source_contract(tmp_path):
    store = history(tmp_path, bound=2)
    result = sources.collect_history(store.path, "world-a", 3)
    assert result["status"] == "ok"
    assert result["revision"] == 1
    assert result["cursor"] == 2
    assert result["anchor"] == f"{1:064x}"
    assert len(result["sources"]) == 2
    source = result["sources"][0]
    assert set(source) == {
        "id",
        "kind",
        "world",
        "host",
        "revision",
        "key",
        "title",
        "text",
        "observed_at",
        "attribution",
        "truncated",
        "reader_href",
        "metadata",
    }
    assert len(source["id"]) == 64
    assert source["title"] == "Host 3, life 2, turn 1"
    assert source["observed_at"] == "2026-10-05T12:00:01Z"
    assert source["reader_href"] == f"/history?host=3&entry={1:064x}&rev=1"
    assert source["metadata"]["tools"] == ["read_file"]
    assert source["metadata"]["untrusted_evidence"] is True
    assert "PRIVATE" not in json.dumps(result)
    assert '"path":"agent.py"' in source["text"]
    assert "Output 1" in source["text"]


def test_history_paging_anchor_world_host_and_revision_identities(tmp_path):
    store = history(tmp_path)
    first = sources.collect_history(store.path, "a", 1, limit=1)
    second = sources.collect_history(store.path, "a", 1, after=first["cursor"], limit=1)
    assert second["cursor"] == 2
    assert first["anchor"] == second["anchor"]
    original = first["sources"][0]
    for world, host in (("b", 1), ("a", 2)):
        assert (
            sources.collect_history(store.path, world, host)["sources"][0]["id"] != original["id"]
        )
    with closing(store.connect()) as conn, conn:
        conn.execute("INSERT INTO revisions(id,max_seq) VALUES(2,3)")
    newer = sources.collect_history(store.path, "a", 1)["sources"][0]
    assert newer["id"] != original["id"]
    assert original["revision"] == 1
    assert "rev=1" in original["reader_href"]


def test_history_read_transaction_keeps_revision_entries_and_metadata_consistent(
    tmp_path, monkeypatch
):
    store = history(tmp_path, bound=2)
    real_connect = sqlite3.connect
    changed = []

    def connect(*args, **kwargs):
        reader = real_connect(*args, **kwargs)

        def trace(statement):
            if "SELECT e.seq" in statement and not changed:
                changed.append(True)
                with closing(real_connect(store.path)) as writer, writer:
                    writer.execute("UPDATE entries SET output='changed' WHERE seq=1")
                    writer.execute("INSERT INTO revisions(id,max_seq) VALUES(2,3)")
                    writer.execute(
                        "INSERT INTO meta(k,v) VALUES('world_changed','\"world reset\"')"
                    )

        reader.set_trace_callback(trace)
        return reader

    monkeypatch.setattr(sources.sqlite3, "connect", connect)
    result = sources.collect_history(store.path, "a", 1)
    assert changed
    assert result["revision"] == 1
    assert result["cursor"] == 2
    assert "Output 1" in result["sources"][0]["text"]
    assert "changed" not in result["sources"][0]["text"]


def test_history_never_creates_missing_database_or_parent(tmp_path):
    path = tmp_path / "missing" / "index.sqlite"
    result = sources.collect_history(path, "a", 1, after=7)
    assert result["status"] == "unavailable"
    assert result["cursor"] == 7
    assert not path.parent.exists()
    assert str(tmp_path) not in result["detail"]


def test_history_connection_cannot_write_even_with_query_only_disabled(tmp_path, monkeypatch):
    store = history(tmp_path)
    original = sources._history_snapshot
    checked = []

    def snapshot(conn, *args):
        assert conn.execute("PRAGMA query_only").fetchone()[0] == 1
        conn.execute("PRAGMA query_only=OFF")
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            conn.execute("UPDATE entries SET output='mutated'")
        conn.rollback()
        checked.append(True)
        conn.execute("PRAGMA query_only=ON")
        return original(conn, *args)

    monkeypatch.setattr(sources, "_history_snapshot", snapshot)
    assert sources.collect_history(store.path, "a", 1)["status"] == "ok"
    assert checked


@pytest.mark.parametrize("broken", ["schema", "table", "json", "world"])
def test_history_schema_mismatch_and_world_marker_stop_collection(tmp_path, broken):
    store = history(tmp_path)
    with closing(store.connect()) as conn, conn:
        if broken == "schema":
            conn.execute("UPDATE meta SET v='999' WHERE k='schema'")
        elif broken == "table":
            conn.execute("DROP TABLE placement")
        elif broken == "json":
            conn.execute("UPDATE meta SET v='not-json' WHERE k='schema'")
        else:
            conn.execute("INSERT INTO meta(k,v) VALUES('world_changed',?)", (json.dumps("secret"),))
    result = sources.collect_history(store.path, "a", 1, after=1)
    assert result["status"] == ("world_changed" if broken == "world" else "unavailable")
    assert result["sources"] == []
    assert result["cursor"] == 1
    assert "secret" not in result["detail"]


def test_history_empty_and_regressed_cursor_preserve_checkpoint(tmp_path):
    store = history(tmp_path)
    result = sources.collect_history(store.path, "a", 1, after=3)
    assert result["status"] == "empty"
    assert result["cursor"] == 3
    assert result["anchor"] is not None
    result = sources.collect_history(store.path, "a", 1, after=9)
    assert result["status"] == "world_changed"
    assert result["cursor"] == 9


def test_history_excerpts_are_bounded_and_truncation_is_explicit(tmp_path):
    store = history(tmp_path)
    with closing(store.connect()) as conn, conn:
        conn.execute("UPDATE entries SET reasoning=?,output=?", ("💙" * 100_000, "x" * 100_000))
    source = sources.collect_history(store.path, "a", 1)["sources"][0]
    assert source["truncated"] is True
    assert len(source["text"].encode()) <= sources.SOURCE_TEXT_BYTES
    assert source["metadata"]["reasoning_chars"] == 100_000


def paired_history(tmp_path, bound=3, role="tool", same_life=True):
    store = history(tmp_path, bound=bound)
    messages = [
        {"pos": 0, "role": "system", "status": "new", "text": "PRIVATE SYSTEM CONTENT"},
        {"pos": 1, "role": "user", "status": "new", "text": "PRIVATE USER CONTENT"},
        {
            "pos": 7,
            "role": role,
            "status": "new",
            "tool_call_id": "call-one",
            "name": "read_file",
            "text": "RETURNED TOOL RESULT: 17",
        },
    ]
    with closing(store.connect()) as conn, conn:
        conn.execute("UPDATE entries SET input=? WHERE seq=2", (json.dumps(messages),))
        conn.execute(
            "UPDATE calls SET call_id='call-one',result_seq=2,result_msg=7,result_state='paired'"
        )
        if not same_life:
            conn.execute("INSERT INTO lives(rev,ix,ordinal) VALUES(1,2,3)")
            conn.execute("UPDATE placement SET life_ix=2 WHERE seq=2")
    return store


def test_call_arguments_and_observed_results_exclude_all_non_tool_prompts(tmp_path):
    store = paired_history(tmp_path)
    result = sources.collect_history(store.path, "a", 1)
    call_source, result_source = result["sources"][:2]
    assert '"path":"agent.py"' in call_source["text"]
    assert "agent's request, not proof of execution" in call_source["text"]
    assert "RETURNED TOOL RESULT: 17" in call_source["text"]
    assert "Newly observed tool message" in result_source["text"]
    assert "RETURNED TOOL RESULT: 17" in result_source["text"]
    assert "PRIVATE" not in json.dumps(result)
    detail = call_source["metadata"]["call_evidence"][0]
    assert detail["result_state"] == "observed"
    assert detail["result_seq"] == 2
    assert detail["result_key"] == f"{2:064x}"
    assert detail["result_timestamp"] == "2026-10-05T12:00:02Z"
    assert result_source["metadata"]["observed_tool_messages"][0]["pos"] == 7


@pytest.mark.parametrize("case", ["future", "other-life", "user", "missing", "wrong-id"])
def test_call_result_requires_exact_tool_pair_within_revision_and_life(tmp_path, case):
    store = paired_history(
        tmp_path,
        bound=1 if case == "future" else 3,
        role="user" if case == "user" else "tool",
        same_life=case != "other-life",
    )
    with closing(store.connect()) as conn, conn:
        if case == "missing":
            conn.execute("UPDATE calls SET result_msg=99")
        elif case == "wrong-id":
            conn.execute("UPDATE calls SET call_id='different-call'")
    source = sources.collect_history(store.path, "a", 1)["sources"][0]
    assert "RETURNED TOOL RESULT" not in source["text"]
    assert "Tool result: not recorded within this revision and life." in source["text"]
    assert source["metadata"]["call_evidence"][0]["result_state"] == "not_recorded"
    assert source["metadata"]["call_evidence"][0]["result_key"] is None


def test_incremental_sources_capture_prior_call_results_in_new_entries(tmp_path):
    store = paired_history(tmp_path, bound=1)
    first = sources.collect_history(store.path, "a", 1)
    with closing(store.connect()) as conn, conn:
        conn.execute("UPDATE revisions SET max_seq=3 WHERE id=1")
    next_batch = sources.collect_history(store.path, "a", 1, after=first["cursor"])
    assert next_batch["sources"][0]["metadata"]["seq"] == 2
    assert "RETURNED TOOL RESULT: 17" in next_batch["sources"][0]["text"]
    assert "PRIVATE" not in json.dumps(next_batch)


def test_call_evidence_limits_all_details_and_marks_partial_capture(tmp_path):
    store = paired_history(tmp_path)
    long_args = "ARGS_PREFIX " + "💙" * 100_000 + " OMITTED_ARGS_TAIL"
    long_result = "RESULT_PREFIX " + "💙" * 100_000 + " OMITTED_RESULT_TAIL"
    with closing(store.connect()) as conn, conn:
        conn.execute("UPDATE calls SET arguments=?", (long_args,))
        conn.execute(
            "UPDATE entries SET input=? WHERE seq=2",
            (
                json.dumps(
                    [
                        {
                            "pos": 7,
                            "role": "tool",
                            "status": "new",
                            "tool_call_id": "call-one",
                            "name": "read_file",
                            "text": long_result,
                        }
                    ]
                ),
            ),
        )
        for pos in range(1, 12):
            conn.execute(
                "INSERT INTO calls(seq,pos,name,arguments,self_edit) VALUES(1,?,'tool',?,0)",
                (pos, long_args),
            )
    source = sources.collect_history(store.path, "a", 1)["sources"][0]
    assert source["truncated"] is True
    assert "ARGS_PREFIX" in source["text"]
    assert "RESULT_PREFIX" in source["text"]
    assert "OMITTED_ARGS_TAIL" not in source["text"]
    assert "OMITTED_RESULT_TAIL" not in source["text"]
    details = source["metadata"]["call_evidence"]
    assert len(details) <= sources.MAX_CALL_DETAILS
    assert details[0]["arguments_chars"] == len(long_args)
    assert details[0]["result_chars"] == len(long_result)
    assert details[0]["truncated"] is True
    evidence = source["text"].split("Recorded call ", 1)[1]
    assert len(("Recorded call " + evidence).encode()) <= sources.CALL_EVIDENCE_BYTES


def test_nul_publications_keep_visible_evidence_and_original_digest_without_blocking_ingest(
    tmp_path,
):
    from aurora_public.newsroom import Newsroom

    blog = tmp_path / "blog"
    blog.mkdir()
    raw = b"# A\x00 heading\nSome \x00 content AFTER_NULL"
    (blog / "hostile.md").write_bytes(raw)
    (blog / "later.md").write_text("# Later normal publication\nReadable")
    result = sources.collect_outputs(blog, "a")
    assert result["status"] == "ok"
    room = Newsroom(tmp_path / "newsroom.sqlite", "a")
    assert len(room.ingest(result["sources"])["added"]) == 2
    hostile = next(source for source in room.outputs() if "AFTER_NULL" in source["text"])
    assert "\\u0000" in hostile["text"]
    assert "\\u0000" in hostile["title"]
    assert "\x00" not in hostile["text"] + hostile["title"]
    assert hostile["metadata"]["control_chars_escaped"] is True
    assert hostile["metadata"]["content_sha256"] == hashlib.sha256(raw).hexdigest()
    assert any(source["title"] == "Later normal publication" for source in room.outputs())
    assert (blog / "hostile.md").read_bytes() == raw


def test_nul_history_fields_and_tool_messages_ingest_and_cursor_reaches_normal_entries(tmp_path):
    from aurora_public.newsroom import Newsroom

    store = paired_history(tmp_path)
    messages = [
        {
            "pos": 7,
            "role": "tool",
            "status": "new",
            "tool_call_id": "call-one",
            "name": "read_file",
            "text": "RESULT_BEFORE\x00RESULT_AFTER",
        }
    ]
    with closing(store.connect()) as conn, conn:
        conn.execute(
            "UPDATE entries SET reasoning=?,output=?,timestamp=? WHERE seq=1",
            (
                "REASON_BEFORE\x00REASON_AFTER",
                "OUTPUT_BEFORE\x00OUTPUT_AFTER",
                "timestamp\x00" + "x" * 200,
            ),
        )
        conn.execute("UPDATE calls SET arguments=?", ("ARGS_BEFORE\x00ARGS_AFTER",))
        conn.execute("UPDATE entries SET input=? WHERE seq=2", (json.dumps(messages),))
    result = sources.collect_history(store.path, "a", 1)
    assert result["status"] == "ok"
    assert result["cursor"] == 3
    first = result["sources"][0]
    assert first["metadata"]["control_chars_escaped"] is True
    assert "\x00" not in first["text"]
    for after in ("REASON_AFTER", "OUTPUT_AFTER", "ARGS_AFTER", "RESULT_AFTER"):
        assert after in first["text"]
    assert "\\u0000" in first["text"]
    assert len(first["observed_at"].encode()) <= 100
    assert "\x00" not in first["observed_at"]
    assert result["sources"][1]["metadata"]["control_chars_escaped"] is True
    room = Newsroom(tmp_path / "newsroom.sqlite", "a")
    assert len(room.ingest(result["sources"])["added"]) == 3
    assert any("Output 3" in source["text"] for source in room.sources())
    assert sources.collect_history(store.path, "a", 1, after=result["cursor"])["status"] == "empty"


def test_outputs_use_shared_unverified_attribution_and_filename_time(tmp_path):
    raw = "# Host 99 claims authorship\n<script>alert(1)</script>\n[click](javascript:1)"
    (tmp_path / "20261005_120000_123456.md").write_text(raw)
    (tmp_path / "arbitrary.md").write_text("# Timeless\nBy host 42")
    result = sources.collect_outputs(tmp_path, "a")
    assert result["status"] == "ok"
    assert len(result["sources"]) == 2
    documents = {source["metadata"]["filename"]: source for source in result["sources"]}
    source = documents["20261005_120000_123456.md"]
    assert source["text"] == raw
    assert source["observed_at"] == "2026-10-05T12:00:00.123456+00:00"
    assert source["host"] is None
    assert source["revision"] is None
    assert source["reader_href"] is None
    assert source["attribution"] == "Shared agent publication; author unverified"
    assert source["metadata"]["author_verified"] is False
    assert documents["arbitrary.md"]["observed_at"] is None
    assert source["metadata"]["content_sha256"] == hashlib.sha256(raw.encode()).hexdigest()


def test_output_updates_have_new_ids_and_old_snapshots_survive_deletion(tmp_path):
    post = tmp_path / "one.md"
    post.write_text("# Original")
    old = sources.collect_outputs(tmp_path, "a")["sources"][0]
    assert sources.collect_outputs(tmp_path, "a")["sources"][0] == old
    post.write_text("# Updated")
    new = sources.collect_outputs(tmp_path, "a")["sources"][0]
    assert new["id"] != old["id"]
    assert sources.collect_outputs(tmp_path, "b")["sources"][0]["id"] != new["id"]
    post.unlink()
    assert sources.collect_outputs(tmp_path, "a")["status"] == "empty"
    assert old["text"] == "# Original"


def test_outputs_reject_links_nested_files_fifos_and_malformed_names(tmp_path):
    root = tmp_path / "blog"
    root.mkdir()
    outside = tmp_path / "outside.md"
    outside.write_text("SECRET")
    (root / "linked.md").symlink_to(outside)
    (root / "internal.md").symlink_to(root / "ok.md")
    (root / "subdir.md").mkdir()
    (root / "subdir.md" / "nested.md").write_text("nested")
    os.mkfifo(root / "fifo.md")
    (root / ".md").write_text("empty name")
    (root / "..\\outside.md").write_text("traversal")
    (root / "ignored.txt").write_text("ignored")
    (root / "ok.md").write_text("safe")
    result = sources.collect_outputs(root, "a")
    assert [s["text"] for s in result["sources"]] == ["safe"]
    assert "Skipped" in result["detail"]
    linked_root = tmp_path / "linked"
    linked_root.symlink_to(root)
    assert sources.collect_outputs(linked_root, "a")["status"] == "unavailable"


def test_outputs_detect_file_changes_during_read(tmp_path, monkeypatch):
    path = tmp_path / "post.md"
    path.write_text("original")
    real_stat = os.stat

    def changed_stat(name, *args, **kwargs):
        if kwargs.get("dir_fd") is not None and path.read_text() == "original":
            before = real_stat(name, *args, **kwargs)
            path.write_text("changed to a longer text")
            return before
        return real_stat(name, *args, **kwargs)

    monkeypatch.setattr(sources.os, "stat", changed_stat)
    result = sources.collect_outputs(tmp_path, "a")
    assert result["sources"] == []
    assert "changed" in result["detail"]


def test_output_digest_covers_tail_beyond_text_limit_and_oversize_is_clear(tmp_path, monkeypatch):
    path = tmp_path / "large.md"
    prefix = "x" * sources.SOURCE_TEXT_BYTES
    path.write_text(prefix + "a")
    old = sources.collect_outputs(tmp_path, "a")["sources"][0]
    path.write_text(prefix + "b")
    new = sources.collect_outputs(tmp_path, "a")["sources"][0]
    assert old["text"] == new["text"] == prefix
    assert old["id"] != new["id"]
    assert old["truncated"] and new["truncated"]
    monkeypatch.setattr(sources, "MAX_OUTPUT_FILE_BYTES", 16)
    result = sources.collect_outputs(tmp_path, "a")
    assert result["sources"] == []
    assert "oversized" in result["detail"]


def test_output_unreadable_errors_do_not_expose_paths(tmp_path, monkeypatch):
    (tmp_path / "post.md").write_text("text")

    def denied(*args):
        raise PermissionError("SECRET DIRECTORY AND CREDENTIAL")

    monkeypatch.setattr(sources, "_read_output", denied)
    result = sources.collect_outputs(tmp_path, "a")
    assert result["sources"] == []
    assert "SECRET" not in result["detail"]
    assert sources.collect_outputs(tmp_path / "missing", "a")["status"] == "unavailable"


def test_output_limit_is_bounded(tmp_path):
    for n in range(4):
        (tmp_path / f"{n}.md").write_text(str(n))
    result = sources.collect_outputs(tmp_path, "a", limit=2)
    assert [s["text"] for s in result["sources"]] == ["3", "2"]
    assert "bounded" in result["detail"]
    assert result["status"] == "partial"
    assert result["capped"] is True
