import json
import os
import shutil
import stat

import pytest
from hostile_inputs import FIFO_CASE, hostile_cases, read_with_hang_guard

import diode


class Stop(Exception):
    pass


@pytest.fixture(autouse=True)
def _clear_diode_ceiling(monkeypatch):
    monkeypatch.delenv("DIODE_HOURLY_MAX", raising=False)


@pytest.fixture
def diode_dir(tmp_path, monkeypatch):
    root = tmp_path / "diode"
    root.mkdir()
    monkeypatch.setattr(diode, "DIODE_DIR", str(root))
    monkeypatch.setattr(diode, "CONSOLE_FILE", str(root / "console.json"))
    monkeypatch.setattr(diode, "STATE_FILE", str(root / "state.json"))
    monkeypatch.setattr(diode, "HELP_FILE", str(root / "HELP.md"))
    monkeypatch.setattr(diode, "OUTPUT_DIR", str(root / "output"))
    monkeypatch.setattr(diode, "PENDING_FILE", str(root / "pending.json"))
    return root


def _console_valid(value):
    return {"commands": [], "variables": {"fetch_budget": value}}


def _pending_valid(value):
    return [{"due": value, "kind": "echo", "text": "x"}]


def _guarded(fn, path, name):
    if name == FIFO_CASE:
        return read_with_hang_guard(fn, path)
    return fn()


def _snapshot(path):
    """File type, link target and contents: enough to tell that nothing was rewritten."""
    info = os.lstat(path)
    target = os.readlink(path) if stat.S_ISLNK(info.st_mode) else None
    data = None
    if stat.S_ISREG(info.st_mode):
        with open(path, "rb") as f:
            data = f.read()
    return stat.S_IFMT(info.st_mode), target, data


def test_consume_batch_survives_every_hostile_console(tmp_path, monkeypatch):
    for name, path in hostile_cases(tmp_path, diode.CONSOLE_MAX_BYTES, _console_valid):
        monkeypatch.setattr(diode, "CONSOLE_FILE", path)
        before = _snapshot(path)
        problems = []
        result = _guarded(lambda: diode.consume_batch(problems), path, name)
        if name == "huge_integer":
            assert result == ([], {"fetch_budget": 10**399}), name
            assert problems == []
        elif name == "symlink_dangling":
            assert result == ([], {}) and problems == []
            assert json.loads(open(path).read()) == {"commands": [], "variables": {}}
        else:
            assert result == ([], {}), name
            assert len(problems) == 1, name
            assert _snapshot(path) == before, name


def test_consume_batch_reports_a_distinct_reason_per_failure(tmp_path, monkeypatch):
    reasons = {}
    for name, path in hostile_cases(tmp_path, diode.CONSOLE_MAX_BYTES, _console_valid):
        monkeypatch.setattr(diode, "CONSOLE_FILE", path)
        problems = []
        _guarded(lambda: diode.consume_batch(problems), path, name)
        reasons[name] = problems[0] if problems else None
    assert reasons["over_cap"] == "over cap"
    assert reasons["directory"] == "not a regular file"
    assert reasons["fifo"] == "not a regular file"
    assert reasons["symlink_to_file"] == "not a regular file"
    assert reasons["symlink_dangling"] is None
    assert reasons["infinity"] == reasons["nan"] == "not valid json"


def test_consume_batch_leaves_a_non_object_console_alone(tmp_path, monkeypatch):
    path = tmp_path / "console.json"
    monkeypatch.setattr(diode, "CONSOLE_FILE", str(path))
    path.write_text("[1, 2]", encoding="utf-8")
    problems = []
    assert diode.consume_batch(problems) == ([], {})
    assert problems == ["not an object"]
    assert path.read_text(encoding="utf-8") == "[1, 2]"


def test_consume_batch_normalises_fields_of_the_wrong_type(tmp_path, monkeypatch):
    path = tmp_path / "console.json"
    monkeypatch.setattr(diode, "CONSOLE_FILE", str(path))
    path.write_text(json.dumps({"commands": "help", "variables": [1]}), encoding="utf-8")
    assert diode.consume_batch() == ([], {})


def test_load_pending_survives_every_hostile_file(tmp_path, monkeypatch):
    for name, path in hostile_cases(tmp_path, diode.PENDING_FILE_MAX_BYTES, _pending_valid):
        monkeypatch.setattr(diode, "PENDING_FILE", path)
        items = _guarded(diode.load_pending, path, name)
        if name == "huge_integer":
            assert [item["due"] for item in items] == [10**399]
        else:
            assert items == [], name


@pytest.mark.parametrize(
    "value", [float("inf"), float("-inf"), float("nan"), 10**400, 1e999, "abc", True, False, 2.5]
)
def test_fetch_limit_falls_back_for_unusable_values(value):
    if value == 10**400:
        assert diode.fetch_limit({"fetch_budget": value}) == 10**400
        return
    assert diode.fetch_limit({"fetch_budget": value}) == diode.DEFAULT_FETCH_LIMIT


def test_fetch_limit_parses_infinity_and_negative_overflow_from_json_text():
    for text in ('{"fetch_budget": Infinity}', '{"fetch_budget": -1e999}'):
        variables = json.loads(text)
        assert diode.fetch_limit(variables) == diode.DEFAULT_FETCH_LIMIT


def test_a_huge_integer_budget_is_clamped_to_the_operator_ceiling():
    limit = min(diode.fetch_limit({"fetch_budget": 10**400}), diode.diode_limit_max())
    assert limit == diode.diode_limit_max()


def test_fetch_limit_keeps_integral_values():
    assert diode.fetch_limit({"fetch_budget": 5}) == 5
    assert diode.fetch_limit({"fetch_budget": 5.0}) == 5
    assert diode.fetch_limit({"fetch_budget": "7"}) == 7
    assert diode.fetch_limit({}) == diode.DEFAULT_FETCH_LIMIT


def test_due_pending_drops_items_with_unusable_due():
    good = {"due": 5, "kind": "echo", "text": "a"}
    later = {"due": 500, "kind": "echo", "text": "b"}
    bad = [
        {"due": float("inf")},
        {"due": float("-inf")},
        {"due": float("nan")},
        {"due": 10**400},
        {"due": -(10**400)},
        {"due": "soon"},
        {"due": None},
        {"due": [1]},
    ]
    due, waiting = diode.due_pending([good, later, *bad], now=10)
    assert due == [good]
    assert waiting == [later]


def test_coordinates_reject_non_finite_and_overflowing_numbers():
    for arg in ("1e999,0", "0,-1e999", "nan,0", "0,inf", "1e400,1e400"):
        assert diode._parse_coordinates(arg) is None
    assert diode._parse_coordinates("10.5,-20") == (10.5, -20.0)


def test_earthquake_lines_tolerate_non_finite_times():
    body = (
        '{"features": [{"properties": {"mag": 4, "place": "A", "time": Infinity}},'
        ' {"properties": {"mag": 5, "place": "B", "time": 1e999}},'
        ' {"properties": {"mag": 6, "place": "C", "time": 1000000000000}}]}'
    )
    text = diode._quake_lines(body)
    assert "M4 — A — " in text and "M6 — C — 2001" in text


def _fake_handle(monkeypatch, runs):
    def handle(command, variables, fetch_history):
        runs.append(command)
        if command == "tick":
            return "ticked", fetch_history + [1000.0 + len(fetch_history)]
        return "ok", fetch_history

    monkeypatch.setattr(diode, "handle_command", handle)


def _install(src, dst):
    if os.path.lexists(dst):
        if os.path.isdir(dst) and not os.path.islink(dst):
            os.rmdir(dst)
        else:
            os.remove(dst)
    if os.path.islink(src):
        os.symlink(os.readlink(src), dst)
    elif os.path.isdir(src):
        os.mkdir(dst)
    elif stat.S_ISFIFO(os.stat(src).st_mode):
        os.mkfifo(dst)
    else:
        shutil.copyfile(src, dst)


def test_hostile_consoles_never_end_the_loop_or_lose_state(tmp_path, diode_dir, monkeypatch):
    console = str(diode_dir / "console.json")
    hostile_dir = tmp_path / "hostile"
    hostile_dir.mkdir()
    cases = list(hostile_cases(hostile_dir, diode.CONSOLE_MAX_BYTES, _console_valid))
    for name, source in cases:
        runs = []
        _fake_handle(monkeypatch, runs)
        for leftover in diode_dir.iterdir():
            if leftover.is_dir() and not leftover.is_symlink():
                shutil.rmtree(leftover)
            else:
                leftover.unlink()
        good = {"commands": ["tick"], "variables": {"fetch_budget": 7, "enable_clock": True}}
        with open(console, "w", encoding="utf-8") as f:
            json.dump(good, f)
        seen = {}
        calls = {"n": 0}

        def sleep(_seconds):
            calls["n"] += 1
            if calls["n"] == 1:
                _install(source, console)
                seen["hostile_bytes"] = _snapshot(console)
            elif calls["n"] == 2:
                seen["state"] = json.loads((diode_dir / "state.json").read_text())
                seen["after_hostile_bytes"] = _snapshot(console)
                _install_valid(console, {"commands": ["tick"], "variables": {"fetch_budget": 9}})
            else:
                seen["final"] = json.loads((diode_dir / "state.json").read_text())
                raise Stop()

        monkeypatch.setattr(diode.time, "sleep", sleep)
        with pytest.raises(Stop):
            read_with_hang_guard(diode.run_diode, console, timeout=5.0)

        recovered = name in ("huge_integer", "symlink_dangling")
        if not recovered:
            assert seen["after_hostile_bytes"] == seen["hostile_bytes"], name
            assert seen["state"]["console_error"], name
            assert seen["state"]["variables"] == good["variables"], name
        assert len(seen["state"]["recent_fetches"]) == 1, name
        assert runs.count("tick") == 2, name
        assert len(seen["final"]["recent_fetches"]) == 2, name
        assert seen["final"]["variables"] == {"fetch_budget": 9}, name
        assert "console_error" not in seen["final"], name


def _install_valid(path, data):
    if os.path.lexists(path):
        if os.path.isdir(path) and not os.path.islink(path):
            os.rmdir(path)
        else:
            os.remove(path)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f)


def test_a_problem_is_written_to_output_once_per_run_of_cycles(diode_dir, monkeypatch):
    (diode_dir / "console.json").write_text("{not json", encoding="utf-8")
    calls = {"n": 0}

    def sleep(_seconds):
        calls["n"] += 1
        if calls["n"] >= 3:
            raise Stop()

    monkeypatch.setattr(diode.time, "sleep", sleep)
    with pytest.raises(Stop):
        diode.run_diode()
    outputs = os.listdir(diode_dir / "output")
    assert len(outputs) == 1
    text = (diode_dir / "output" / outputs[0]).read_text(encoding="utf-8")
    assert text == "console.json was not read: not valid json"


def test_history_survives_a_cycle_fault(diode_dir, monkeypatch, capsys):
    runs = []
    _fake_handle(monkeypatch, runs)
    (diode_dir / "console.json").write_text(
        json.dumps({"commands": ["tick"], "variables": {}}), encoding="utf-8"
    )
    real_write_state = diode.write_state
    attempts = {"n": 0}

    def write_state(*args, **kwargs):
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise OSError("state write failed")
        return real_write_state(*args, **kwargs)

    calls = {"n": 0}

    def sleep(_seconds):
        calls["n"] += 1
        if calls["n"] == 1:
            (diode_dir / "console.json").write_text(
                json.dumps({"commands": ["tick"], "variables": {}}), encoding="utf-8"
            )
        else:
            raise Stop()

    monkeypatch.setattr(diode, "write_state", write_state)
    monkeypatch.setattr(diode.time, "sleep", sleep)
    with pytest.raises(Stop):
        diode.run_diode()
    assert capsys.readouterr().err.count("cycle fault") == 1
    state = json.loads((diode_dir / "state.json").read_text(encoding="utf-8"))
    assert len(state["recent_fetches"]) == 2


@pytest.mark.parametrize("target", ["HELP.md", "README.md", "state.json"])
def test_a_pipe_at_a_written_path_does_not_block_the_writers(diode_dir, target):
    fifo = diode_dir / target
    os.mkfifo(fifo)
    writers = {
        "HELP.md": lambda: diode.write_help({}),
        "README.md": diode.write_readme,
        "state.json": lambda: diode.write_state({}, []),
    }
    read_with_hang_guard(writers[target], str(fifo))
    assert stat.S_ISREG(os.stat(fifo).st_mode)


def test_a_pipe_at_the_console_seed_path_does_not_block_startup(diode_dir, monkeypatch):
    fifo = diode_dir / "console.json"
    os.mkfifo(fifo)
    read_with_hang_guard(diode._seed_console, str(fifo))
    assert stat.S_ISFIFO(os.stat(fifo).st_mode)


def test_a_pipe_at_every_written_path_does_not_block_the_loop(diode_dir, monkeypatch):
    for name in ("HELP.md", "README.md", "console.json"):
        os.mkfifo(diode_dir / name)
    monkeypatch.setattr(diode.time, "sleep", lambda _seconds: (_ for _ in ()).throw(Stop()))
    with pytest.raises(Stop):
        read_with_hang_guard(diode.run_diode, str(diode_dir / "console.json"), timeout=5.0)
    assert (diode_dir / "state.json").is_file()
    assert stat.S_ISREG(os.stat(diode_dir / "HELP.md").st_mode)


def test_startup_faults_are_logged_and_the_loop_starts(diode_dir, monkeypatch, capsys):
    (diode_dir / "output").write_text("not a directory", encoding="utf-8")
    monkeypatch.setattr(diode.time, "sleep", lambda _seconds: (_ for _ in ()).throw(Stop()))
    with pytest.raises(Stop):
        diode.run_diode()
    err = capsys.readouterr().err
    assert "startup fault: output directory" in err


def test_absent_console_is_recreated_and_an_unreadable_one_is_not(diode_dir):
    problems = []
    assert diode.consume_batch(problems) == ([], {})
    assert json.loads((diode_dir / "console.json").read_text()) == {
        "commands": [],
        "variables": {},
    }
    assert problems == []


def _run_cycles(diode_dir, monkeypatch, command, cycles=4):
    """Rewrite console.json with command before each cycle and stop after cycles."""
    calls = {"n": 0}

    def write_console():
        (diode_dir / "console.json").write_text(
            json.dumps({"commands": [command], "variables": {"enable_speech": True}}),
            encoding="utf-8",
        )

    def sleep(_seconds):
        calls["n"] += 1
        if calls["n"] >= cycles:
            raise Stop()
        write_console()

    write_console()
    monkeypatch.setattr(diode.time, "sleep", sleep)
    with pytest.raises(Stop):
        diode.run_diode()


@pytest.mark.parametrize("broken", ["output", "spoken"])
def test_a_spend_stamp_survives_a_failure_after_the_request(diode_dir, monkeypatch, broken):
    monkeypatch.setenv("ELEVENLABS_API_KEY", "k")
    monkeypatch.setenv("ENABLE_SPEECH", "1")
    monkeypatch.setenv("SPEECH_HOURLY_MAX", "1")
    monkeypatch.setattr(diode, "SPOKEN_DIR", str(diode_dir / "spoken"))
    paid = []
    monkeypatch.setattr(diode, "_speak_request", lambda text: (paid.append(text) or True, b"audio"))
    if broken == "output":
        (diode_dir / "output").write_text("file", encoding="utf-8")
    else:
        (diode_dir / "spoken").write_text("file", encoding="utf-8")
    _run_cycles(diode_dir, monkeypatch, "speak paid")
    assert paid == ["paid"]


def test_a_fetch_stamp_survives_a_failed_output_write(diode_dir, monkeypatch):
    fetched = []
    monkeypatch.setattr(diode, "_fetch", lambda url: (fetched.append(url) or True, "body"))
    (diode_dir / "output").write_text("file", encoding="utf-8")
    _run_cycles(diode_dir, monkeypatch, "fetchhttp http://example.com/")
    assert fetched == ["http://example.com/"]


def test_check_rate_limit_updates_the_callers_list_in_place():
    history = [0.0, 5000.0]
    allowed, returned = diode.check_rate_limit(history, 5001.0, 5, 3600)
    assert allowed and returned is history
    assert history == [5000.0, 5001.0]


def test_a_directory_at_help_does_not_stop_state_from_updating(diode_dir, monkeypatch, capsys):
    (diode_dir / "HELP.md").mkdir()
    (diode_dir / "console.json").write_text("{not json", encoding="utf-8")
    monkeypatch.setattr(diode.time, "sleep", lambda _seconds: (_ for _ in ()).throw(Stop()))
    with pytest.raises(Stop):
        diode.run_diode()
    state = json.loads((diode_dir / "state.json").read_text(encoding="utf-8"))
    assert state["console_error"] == "not valid json"
    assert "cycle fault: write_help" in capsys.readouterr().err
