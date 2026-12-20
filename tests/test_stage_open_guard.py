"""Guard against name-based reads in stage/, and the swapped-tombstone cases.

The agent writes the telemetry mirror of its working tree and the diode volume.
A read that validates a name and then opens it can be raced into following a
symbolic link out of the mount, so reads of those volumes go through
data.open_contained / data._read_capped. This module fails on any file-opening
call in stage/ that is not on the allow-list below.
"""

import ast
import glob
import json
import os

import pytest

from stage import data, diag

STAGE_DIR = os.path.join(os.path.dirname(__file__), "..", "stage")

_ATTRIBUTE_CALLS = {"open", "read_text", "read_bytes"}

# (module, function) -> reason. A "*" function admits every function in the module.
ALLOWED = {
    ("data", "open_contained"): "implements the descriptor-pinned open",
    (
        "data",
        "_count_lines_locked",
    ): "reads the recorder-written transcripts volume, mounted read-only",
    ("data", "load_tail_turns"): "reads the recorder-written transcripts volume, mounted read-only",
    (
        "data",
        "first_transcript_epoch",
    ): "reads the recorder-written transcripts volume, mounted read-only",
    ("data", "_event_lines"): "reads the recorder-written events file, mounted read-only",
    ("browse", "list_directory"): "checks the directory descriptor before listing or stat",
    ("diag", "_index"): "reads the recorder-written transcripts volume, mounted read-only",
    ("diag", "_read_line"): "reads the recorder-written transcripts volume, mounted read-only",
    ("llm", "_send"): "urllib OpenerDirector.open on a request, not a file",
    ("store", "*"): "reads and writes the stage-only stage_state volume",
}


def _open_calls(path):
    """(function name, line, call text) for every file-opening call in a module."""
    tree = ast.parse(open(path, encoding="utf-8").read(), filename=path)
    found = []

    def visit(node, function):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            function = node.name
        if isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Name) and func.id == "open":
                found.append((function, node.lineno, "open("))
            elif isinstance(func, ast.Attribute) and func.attr in _ATTRIBUTE_CALLS:
                found.append((function, node.lineno, f".{func.attr}("))
        for child in ast.iter_child_nodes(node):
            visit(child, function)

    visit(tree, "<module>")
    return found


def _violations():
    out = []
    for path in sorted(glob.glob(os.path.join(STAGE_DIR, "*.py"))):
        module = os.path.splitext(os.path.basename(path))[0]
        for function, line, text in _open_calls(path):
            if (module, function) in ALLOWED or (module, "*") in ALLOWED:
                continue
            out.append(f"stage/{module}.py:{line} in {function}: {text}")
    return out


def test_stage_has_no_unlisted_file_open():
    assert _violations() == []


def test_every_allow_list_entry_names_an_existing_function():
    defined = set()
    for path in glob.glob(os.path.join(STAGE_DIR, "*.py")):
        module = os.path.splitext(os.path.basename(path))[0]
        tree = ast.parse(open(path, encoding="utf-8").read())
        defined.add((module, "*"))
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                defined.add((module, node.name))
    assert [key for key in ALLOWED if key not in defined] == []


def test_guard_flags_each_call_shape(tmp_path):
    source = tmp_path / "sample.py"
    source.write_text(
        "import io\n"
        "def a(p):\n    return open(p)\n"
        "def b(p):\n    return io.open(p)\n"
        "def c(p):\n    return p.read_text()\n"
        "def d(p):\n    return p.read_bytes()\n"
        "def e(p):\n    return p.open()\n",
        encoding="utf-8",
    )
    assert [f for f, _l, _t in _open_calls(str(source))] == ["a", "b", "c", "d", "e"]


def _mirror(tmp_path):
    work = tmp_path / "telemetry" / "work"
    (work / "tombstones").mkdir(parents=True)
    secret = tmp_path / "outside" / "secret.txt"
    secret.parent.mkdir(parents=True)
    secret.write_text("OUTSIDE_THE_MOUNT_c0ffee", encoding="utf-8")
    return work, secret


@pytest.fixture
def swapped(tmp_path, monkeypatch):
    """A tombstone path that tombstone_paths validated, then became a link out."""
    work, secret = _mirror(tmp_path)
    note = work / "tombstones" / "incarnation-1.txt"
    note.write_text("validated", encoding="utf-8")
    listed = data.tombstone_paths(str(work))
    assert listed == [str(note)]
    note.unlink()
    note.symlink_to(secret)
    monkeypatch.setattr(data, "tombstone_paths", lambda _work: listed)
    return work


def test_lineage_does_not_read_a_tombstone_swapped_to_a_link(swapped):
    assert "OUTSIDE_THE_MOUNT" not in json.dumps(data.lineage(str(swapped), []))


def test_incarnations_do_not_read_a_tombstone_swapped_to_a_link(swapped, tmp_path):
    transcript = tmp_path / "t.jsonl"
    transcript.write_text("", encoding="utf-8")
    lives = diag.incarnations(str(transcript), str(swapped), now=1_800_000_000)
    assert "OUTSIDE_THE_MOUNT" not in json.dumps(lives)
