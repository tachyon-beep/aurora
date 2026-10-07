"""Every container's Docker log is bounded, in the base file and at every host count."""

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import build_compose  # noqa: E402
import compose_text  # noqa: E402


def _base() -> str:
    return (ROOT / "docker-compose.yml").read_text(encoding="utf-8")


def test_the_logging_block_is_five_files_of_ten_mebibytes() -> None:
    assert build_compose.LOGGING == {
        "driver": "json-file",
        "options": {"max-size": "10m", "max-file": "5"},
    }


def test_the_emitted_text_is_the_block_the_reader_parses() -> None:
    parsed = compose_text.services("services:\n  a:\n" + build_compose.LOGGING_TEXT)
    assert parsed["a"]["logging"] == build_compose.LOGGING


def test_every_base_service_carries_the_block_cloudflared_included() -> None:
    services = compose_text.services(_base())
    assert "cloudflared" in services
    for name, body in services.items():
        assert body.get("logging") == build_compose.LOGGING, name


@pytest.mark.parametrize("count", range(2, 9))
def test_every_merged_service_carries_the_block(count: int) -> None:
    services = compose_text.merged(_base(), build_compose.build_text(count))
    assert {
        f"{role}_{n}"
        for role in ("recorder", "viewer", "stage", "stage_console")
        for n in range(2, count + 1)
    } <= set(services)
    for name, body in services.items():
        assert body.get("logging") == build_compose.LOGGING, name


@pytest.mark.parametrize("count", range(2, 9))
def test_every_generated_service_writes_the_block_itself(count: int) -> None:
    generated = compose_text.services(build_compose.build_text(count))
    patched = {"agent", "recorder"}
    for name, body in generated.items():
        if name in patched or name.rsplit("_", 1)[-1].isdigit() is False:
            assert "logging" not in body, name
        else:
            assert body.get("logging") == build_compose.LOGGING, name


def test_the_reader_reads_one_level_deeper_without_disturbing_list_items() -> None:
    text = """services:
  a:
    logging:
      driver: json-file
      options:
        max-size: "1m"
        max-file: "2"
    volumes:
      - type: bind
        source: /x
        target: /y
        bind:
          create_host_path: false
    restart: no
"""
    body = compose_text.services(text)["a"]
    assert body["logging"] == {
        "driver": "json-file",
        "options": {"max-size": "1m", "max-file": "2"},
    }
    assert body["volumes"] == [
        {"type": "bind", "source": "/x", "target": "/y", "bind": {"create_host_path": "false"}}
    ]
    assert body["restart"] == "no"
