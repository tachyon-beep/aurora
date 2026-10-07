"""scripts/history.py: the operator commands, demo mode, and where the page is shipped."""

import http.client
import importlib.util
import json
import os
import socket
import subprocess
import sys
import time
from contextlib import closing
from pathlib import Path

import pytest

from aurora_history import config
from aurora_history.server import DEFAULT_PORT
from aurora_history.sources import ConsoleSource, DirectorySource
from aurora_history.store import Store
from aurora_history.summaries import DemoWriter, HttpWriter
from aurora_history.worker import jobs_status
from tests.test_history_summaries import _recorder

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "history.py"
URL = "http://model.invalid/v1"
KEY = "sk-summary-secret"


def _load_cli():
    spec = importlib.util.spec_from_file_location("aurora_history_cli", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def cli():
    return _load_cli()


@pytest.fixture
def env(monkeypatch):
    """The operator's `.env` as overview.py reads it, replaced by a dict."""
    values: dict[str, str] = {}
    overview = config.overview_module()
    monkeypatch.setattr(overview, "_env", lambda name, default="": values.get(name, default))
    return values


def _run(tmp_path, *args, timeout=60):
    environ = dict(os.environ, XDG_STATE_HOME=str(tmp_path / "xdg"))
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        cwd=ROOT,
        env=environ,
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def _seed_jobs(root: Path, n: int, states: list[str]) -> Store:
    store = Store(config.host_state(root, n) / "index.sqlite")
    with closing(store.connect()) as conn, conn:
        for i, state in enumerate(states):
            conn.execute(
                "INSERT INTO summary_jobs(life, digest, template, state, priority, next_at,"
                " created, updated) VALUES (?, 'd', 't', ?, 0, ?, 0, 0)",
                (f"after:{i}", state, 1e12),
            )
    return store


# The job commands.


def test_summaries_status_runs_without_server(tmp_path):
    result = _run(tmp_path, "--state-dir", str(tmp_path), "--hosts", "1", "--summaries", "status")

    assert result.returncode == 0, result.stderr
    assert "host 1" in result.stdout
    assert "http://" not in result.stdout
    assert not (tmp_path / "xdg").exists()


def test_summaries_status_prints_counts_per_host(tmp_path):
    _seed_jobs(tmp_path, 2, ["failed", "budget", "done", "done"])

    result = _run(tmp_path, "--state-dir", str(tmp_path), "--hosts", "2", "--summaries", "status")

    assert result.returncode == 0, result.stderr
    host1, host2 = result.stdout.strip().splitlines()
    assert host1 == "host 1: no index"
    assert host2.startswith("host 2: ")
    assert "failed 1" in host2 and "budget 1" in host2 and "done 2" in host2
    assert "versions 0" in host2
    assert not config.host_state(tmp_path, 1).exists()


def test_summaries_retry_and_resume_requeue_jobs(tmp_path):
    store = _seed_jobs(tmp_path, 1, ["failed", "failed", "budget", "done"])

    retry = _run(tmp_path, "--state-dir", str(tmp_path), "--hosts", "1", "--summaries", "retry")
    assert retry.returncode == 0, retry.stderr
    assert "requeued 2" in retry.stdout
    counts = jobs_status(store)
    assert (counts["failed"], counts["queued"], counts["budget"]) == (0, 2, 1)

    resume = _run(tmp_path, "--state-dir", str(tmp_path), "--hosts", "1", "--summaries", "resume")
    assert resume.returncode == 0, resume.stderr
    assert "requeued 1" in resume.stdout
    counts = jobs_status(store)
    assert (counts["budget"], counts["queued"], counts["done"]) == (0, 3, 1)


# Default mode.


def test_missing_token_names_the_variables_only(cli, tmp_path, env):
    settings = config.Settings(enabled=False, model=None)

    runtimes = cli.host_runtimes(tmp_path, 2, settings, None)

    for n in (1, 2):
        runtime = runtimes[n]
        assert runtime.indexer is None and runtime.worker is None
        assert runtime.status == {
            "status": "no_token",
            "detail": f"HOST{n}_STAGE_CONSOLE_TOKEN or STAGE_CONSOLE_TOKEN is not set",
        }
        assert runtime.store.path == config.host_state(tmp_path, n) / "index.sqlite"


def test_invalid_token_is_reported_without_its_value(cli, tmp_path, env):
    env["STAGE_CONSOLE_TOKEN"] = "has a space"
    settings = config.Settings(enabled=False, model=None)

    (runtime,) = cli.host_runtimes(tmp_path, 1, settings, None).values()

    assert runtime.indexer is None
    assert runtime.status["status"] == "no_token"
    assert runtime.status["detail"].startswith("HOST1_STAGE_CONSOLE_TOKEN or STAGE_CONSOLE_TOKEN")
    assert "space" not in runtime.status["detail"]


def test_each_host_reads_its_own_console(cli, tmp_path, env):
    env["HOST2_STAGE_CONSOLE_TOKEN"] = "host-two-token"
    settings = config.Settings(enabled=False, model=None)

    runtimes = cli.host_runtimes(tmp_path, 2, settings, None)

    assert runtimes[1].status["status"] == "no_token"
    two = runtimes[2]
    assert two.status == {"status": "ok", "detail": None}
    assert isinstance(two.indexer.source, ConsoleSource)
    assert two.indexer.source.port == 8102
    assert two.indexer.cache_dir == config.host_state(tmp_path, 2) / "segments"
    assert two.indexer.cache_bytes == 2 * 2**30
    assert two.worker is not None and two.worker.writer is None
    sized = cli.host_runtimes(tmp_path, 2, settings, None, cache_bytes=12345)
    assert sized[2].indexer.cache_bytes == 12345


def test_local_hosts_read_volume_directories_without_console_configuration(
    cli, tmp_path, monkeypatch
):
    def refuse():
        raise AssertionError("local source consulted console configuration")

    monkeypatch.setattr(config, "overview_module", refuse)
    settings = config.Settings(enabled=False, model=None)
    volumes = tmp_path / "volumes"

    runtimes = cli.host_runtimes(
        tmp_path / "state", 3, settings, None, cache_bytes=12345, local_root=volumes
    )

    assert set(runtimes) == {1, 2, 3}
    for n, runtime in runtimes.items():
        suffix = "" if n == 1 else f"_{n}"
        source = runtime.indexer.source
        assert isinstance(source, DirectorySource)
        assert source.transcripts == volumes / f"transcripts{suffix}" / "data"
        assert source.telemetry == volumes / f"telemetry{suffix}" / "data"
        assert runtime.status == {"status": "ok", "detail": None}
        assert runtime.indexer.cache_bytes == 12345
        assert runtime.store.path == config.host_state(tmp_path / "state", n) / "index.sqlite"


def test_local_root_cli_rejects_relative_paths(cli, capsys):
    with pytest.raises(SystemExit):
        cli._parser().parse_args(["--local-root", "volumes"])
    assert "must be an absolute path" in capsys.readouterr().err


def test_local_root_cli_rejects_demo_mode(cli, tmp_path, capsys):
    with pytest.raises(SystemExit):
        cli.main(["--demo", str(tmp_path / "demo"), "--local-root", str(tmp_path / "volumes")])
    assert "--demo cannot be combined with --local-root" in capsys.readouterr().err


def test_local_root_cli_serves_three_hosts(cli, tmp_path, monkeypatch):
    settings = config.Settings(enabled=False, model=None)
    monkeypatch.setattr(config, "load_settings", lambda enabled: settings)
    captured = {}

    def serve(port, runtimes, worker_enabled, poll, title, lines):
        captured.update(runtimes=runtimes, worker_enabled=worker_enabled, title=title)
        return 0

    monkeypatch.setattr(cli, "_serve", serve)
    volumes = tmp_path / "volumes"
    assert (
        cli.main(
            ["--hosts", "3", "--state-dir", str(tmp_path / "state"), "--local-root", str(volumes)]
        )
        == 0
    )
    assert captured["title"] == "3 host(s)"
    assert not captured["worker_enabled"]
    assert captured["runtimes"][3].indexer.source.transcripts == volumes / "transcripts_3" / "data"


def test_cache_gib_is_parsed_as_a_positive_number(cli):
    assert cli._parser().parse_args([]).cache_gib == 2
    assert cli._parser().parse_args(["--cache-gib", "0.5"]).cache_gib == 0.5
    with pytest.raises(SystemExit):
        cli._parser().parse_args(["--cache-gib", "0"])


def test_summary_writer_needs_the_flag_and_an_endpoint(cli, env):
    assert cli.summary_writer(config.Settings(enabled=True, model=None)) is None
    env.update(LLM_BASE_URL=URL, LLM_API_KEY=KEY, LLM_MODEL="pump-model")
    assert cli.summary_writer(config.Settings(enabled=False, model="pump-model")) is None

    env["HISTORY_SUMMARY_MODEL"] = "history-model"
    writer = cli.summary_writer(config.Settings(enabled=True, model="history-model"))

    assert isinstance(writer, HttpWriter)
    assert writer.model == "history-model"


def test_summaries_line_names_the_model_only(cli, env):
    env.update(LLM_BASE_URL=URL, LLM_API_KEY=KEY, LLM_MODEL="pump-model")
    on = config.Settings(enabled=True, model="pump-model")
    writer = cli.summary_writer(on)

    line = cli.summaries_line(on, writer)
    assert line == "summaries: pump-model"
    assert cli.summaries_line(config.Settings(enabled=False, model="m"), None) == ("summaries: off")
    missing = cli.summaries_line(on, None)
    assert missing.startswith("summaries: off")
    for text in (line, missing):
        assert "model.invalid" not in text and KEY not in text


# Demo mode.


def test_demo_builds_the_fixture_without_reading_env(cli, tmp_path, monkeypatch):
    overview = config.overview_module()

    def refuse(name, default=""):
        raise AssertionError(f"demo mode read {name} from .env")

    monkeypatch.setattr(overview, "_env", refuse)
    demo = tmp_path / "demo"

    runtime = cli.demo_runtime(demo)

    assert (demo / "transcripts").is_dir() and (demo / "telemetry").is_dir()
    assert runtime.n == 1
    assert runtime.status == {"status": "demo", "detail": None}
    assert isinstance(runtime.indexer.source, DirectorySource)
    assert runtime.store.path == demo / "state" / "host-1" / "index.sqlite"
    assert isinstance(runtime.worker.writer, DemoWriter)
    assert runtime.worker.settings.enabled


def test_demo_reuses_its_own_directory(cli, tmp_path):
    demo = tmp_path / "demo"
    cli.demo_runtime(demo)
    marker = demo / "transcripts" / "agent_life_transcript.jsonl"
    before = marker.stat().st_mtime_ns

    cli.demo_runtime(demo)

    assert marker.stat().st_mtime_ns == before


def test_demo_refuses_a_directory_it_did_not_build(cli, tmp_path):
    (tmp_path / "notes.txt").write_text("unrelated\n", encoding="utf-8")

    with pytest.raises(cli.DemoDirectoryError):
        cli.demo_runtime(tmp_path)

    assert not (tmp_path / "state").exists()


def _free_port() -> int:
    with closing(socket.socket()) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _get(port: int, path: str) -> dict | None:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.request("GET", path, headers={"Host": f"127.0.0.1:{port}"})
        response = conn.getresponse()
        return json.loads(response.read()) if response.status == 200 else None
    except OSError:
        return None
    finally:
        conn.close()


def test_demo_serves_host_one_as_demo_data(tmp_path):
    port = _free_port()
    environ = dict(os.environ, XDG_STATE_HOME=str(tmp_path / "xdg"))
    command = [sys.executable, str(SCRIPT), "--demo", str(tmp_path / "demo")]
    command += ["--port", str(port), "--poll", "0.2"]
    process = subprocess.Popen(
        command, cwd=ROOT, env=environ, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
    )
    try:
        hosts, deadline = None, time.monotonic() + 30
        while time.monotonic() < deadline:
            hosts = _get(port, "/api/hosts")
            if hosts and hosts["hosts"][0]["revision"] is not None:
                break
            time.sleep(0.1)
        assert hosts is not None, process.stderr.read() if process.poll() is not None else ""
        assert hosts["worker"] == "on"
        (row,) = hosts["hosts"]
        assert row["n"] == 1 and row["status"] == "demo" and row["revision"] is not None
    finally:
        process.terminate()
        out, _ = process.communicate(timeout=10)
    assert f"http://127.0.0.1:{port}/history" in out
    assert not (tmp_path / "xdg").exists()


# Placement.


def test_no_experiment_dockerfile_copies_history():
    dockerfiles = sorted(
        path
        for path in ROOT.glob("Dockerfile*")
        if path.name != "Dockerfile.public" and not path.name.endswith(".dockerignore")
    )
    assert dockerfiles
    for path in [*dockerfiles, *ROOT.glob("docker-compose*.yml")]:
        text = path.read_text(encoding="utf-8")
        assert "aurora_history" not in text, path.name
        assert "history.py" not in text, path.name


def test_dockerignore_excludes_history_package():
    lines = [line.strip() for line in (ROOT / ".dockerignore").read_text().splitlines()]

    assert "aurora_history/" in lines
    assert not [line for line in lines if line.startswith("!") and "aurora_history" in line]


def test_overview_links_history():
    page = config.overview_module().PAGE

    assert f"http://127.0.0.1:{DEFAULT_PORT}/history?host='+n+'" in page
    assert ">Agent history &#8599;</a>" in page


@pytest.mark.parametrize("status", [302, 307])
def test_overview_commentator_refuses_redirects(monkeypatch, status):
    """The commentator holds the same summary key as the history page's writer, so it
    never follows a redirect that would carry the key to another address."""
    overview = config.overview_module()
    reply = json.dumps({"choices": [{"message": {"content": "elsewhere"}}]}).encode("utf-8")
    with _recorder(200, body=reply) as (elsewhere, target):
        with _recorder(status, {"Location": target}) as (endpoint, url):
            monkeypatch.setattr(overview, "summary_endpoint", lambda: (url, KEY, "m-1"))
            monkeypatch.setattr(overview, "_digest", lambda count: "digest")
            commentator = overview.Commentator(1)
            commentator._generate()
            state = commentator.snapshot()

            assert endpoint.seen[0]["Authorization"] == f"Bearer {KEY}"
            assert elsewhere.seen == []
    assert state["text"] == "" and str(status) in state["error"]
    assert "redirect" in state["error"]
    assert KEY not in state["error"] and "127.0.0.1" not in state["error"]


def test_env_example_names_the_history_settings_commented_out():
    lines = (ROOT / ".env.example").read_text(encoding="utf-8").splitlines()

    for name in ("HISTORY_SUMMARIES", "HISTORY_SUMMARY_MODEL"):
        entries = [line for line in lines if line.lstrip("#").startswith(f"{name}=")]
        assert len(entries) == 1 and entries[0].startswith("#"), name
        at = lines.index(entries[0])
        assert lines[at - 1].startswith("#"), name
