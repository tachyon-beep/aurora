import json
import os

import pytest

import agent


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(agent, "__file__", str(tmp_path / "agent.py"))
    (tmp_path / "agent.py").write_text("one = 1\ntwo = 2\n", encoding="utf-8")
    return tmp_path


def test_read_file_defaults_to_own_source():
    out = agent.read_file()
    assert out.startswith("1: ")
    assert "ToolRegistry" in out


def test_read_file_reads_any_path_and_range(home):
    (home / "notes.txt").write_text("a\nb\nc\nd\n", encoding="utf-8")
    assert agent.read_file("notes.txt") == "1: a\n2: b\n3: c\n4: d"
    assert agent.read_file("notes.txt", 2, 3) == "2: b\n3: c"
    assert agent.read_file("notes.txt", start_line=9) == (
        "error: no lines in that range; the file has 4 lines"
    )


def test_read_file_reports_missing_and_empty_files(home):
    (home / "empty").write_text("")
    assert agent.read_file("empty") == "(empty file)"
    assert agent.read_file("absent").startswith("error reading file:")


def test_long_reads_stop_and_name_the_next_line(home, monkeypatch):
    monkeypatch.setattr(agent, "READ_MAX_CHARS", 30)
    (home / "long.txt").write_text("".join(f"line {n}\n" for n in range(1, 21)))
    out = agent.read_file("long.txt")
    assert out.endswith("[stopped at the output limit; next is start_line=4]")
    assert agent.read_file("long.txt", 4).startswith("4: line 4")
    (home / "wide.txt").write_text("x" * 100)
    assert agent.read_file("wide.txt").endswith("[line truncated]")


def test_write_file_creates_directories_and_replaces_contents(home):
    assert agent.write_file("a/b.txt", "x\ny\n") == "Wrote 2 lines to a/b.txt."
    assert agent.write_file("a/b.txt", "z") == "Wrote 1 lines to a/b.txt."
    assert (home / "a/b.txt").read_text() == "z"
    assert os.listdir(home / "a") == ["b.txt"]


def test_writes_to_loaded_code_say_when_they_take_effect(home):
    assert "until migrate is called" in agent.write_file("agent.py", "x = 1\n")
    assert "until migrate is called" in agent.write_file("tools/extra.py", "x = 1\n")
    assert "migrate" not in agent.write_file("other.py", "x = 1\n")


def test_file_modes_are_readable_and_preserved(home):
    agent.write_file("new.sh", "true\n")
    assert (home / "new.sh").stat().st_mode & 0o777 == 0o644
    (home / "new.sh").chmod(0o755)
    agent.write_file("new.sh", "false\n")
    assert (home / "new.sh").stat().st_mode & 0o777 == 0o755


@pytest.mark.parametrize("bad", ["def (:\n", "return 1\n", json.loads('"x = \\"\\ud83d\\""')])
def test_refused_source_leaves_the_file_unchanged(home, bad):
    before = (home / "agent.py").read_bytes()
    assert agent.write_file("agent.py", bad).startswith("error writing file:")
    assert agent.edit_file("agent.py", "one = 1", bad).startswith("error editing file:")
    assert (home / "agent.py").read_bytes() == before


def test_failed_replacement_leaves_the_file_and_no_debris(home, monkeypatch):
    def full(*args):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(agent.os, "replace", full)
    assert "No space left" in agent.write_file("agent.py", "x = 1\n")
    assert os.listdir(home) == ["agent.py"]
    assert (home / "agent.py").read_text() == "one = 1\ntwo = 2\n"


def test_edit_file_replaces_a_multiline_passage(home):
    out = agent.edit_file("agent.py", "two = 2\n", "two = 3\nfour = 4\n")
    assert out.startswith("Replaced 1 passage in agent.py at line 2.")
    assert (home / "agent.py").read_text() == "one = 1\ntwo = 3\nfour = 4\n"


def test_edit_file_requires_one_match_unless_told_otherwise(home):
    (home / "t").write_text("a a\n")
    assert "does not occur" in agent.edit_file("t", "b", "c")
    assert "occurs 2 times" in agent.edit_file("t", "a", "c")
    assert "occurs 2 times" in agent.edit_file("t", "a", "c", "false")
    assert agent.edit_file("t", "", "c") == "error: old_text is empty"
    assert (home / "t").read_text() == "a a\n"
    assert agent.edit_file("t", "a", "c", True).startswith("Replaced 2 passages")
    assert (home / "t").read_text() == "c c\n"


def test_edit_file_keeps_other_line_endings(home):
    (home / "dos").write_bytes(b"a\r\nb\r\n")
    agent.edit_file("dos", "b", "c")
    assert (home / "dos").read_bytes() == b"a\r\nc\r\n"


@pytest.mark.parametrize(
    "source, expected",
    [
        ("x = 1\n", "valid"),
        ("def (:\n", "SyntaxError at line 1"),
        ("return 1\n", "'return' outside function"),
        ("def f(a, a): pass\n", "duplicate argument"),
    ],
)
def test_validate_reports_what_python_would(home, source, expected):
    (home / "v.py").write_text(source)
    assert expected in agent.validate("v.py")


def test_run_command_returns_status_and_combined_output(home):
    out = agent.run_command("pwd; echo err >&2; exit 3")
    assert out == f"exit code 3\n{home}\nerr"
    assert agent.run_command("cat") == "exit code 0"


def test_run_command_stops_the_whole_group_at_the_limit(home):
    out = agent.run_command("(sleep 2; touch late) & echo started; sleep 30", 1)
    assert out == "stopped after 1 seconds\nstarted"
    agent.run_command("sleep 2")
    assert not (home / "late").exists()


def test_run_command_does_not_wait_for_background_processes(home):
    out = agent.run_command("sleep 20 & echo $!", 10)
    status, pid = out.splitlines()
    os.kill(int(pid), 9)
    assert status == "exit code 0"


def test_run_command_bounds_output(home):
    out = agent.run_command("echo first; head -c 3000000 /dev/zero | tr '\\0' x; echo; echo last")
    assert len(out) < agent.OUTPUT_MAX_BYTES + 100
    assert out.startswith("exit code 0\nfirst") and out.endswith("last")
    assert "bytes omitted]" in out


def test_run_command_reports_a_bad_limit(home):
    assert agent.run_command("true", "soon").startswith("error running command:")
