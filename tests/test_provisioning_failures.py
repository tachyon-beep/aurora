import gzip
import os
import shutil
import struct
import subprocess
import zipfile
from pathlib import Path

import pytest

from scripts.corpus_formats import valid
from scripts.publish_directory import publish
from scripts.quake_catalog import append_year, covers_years

ROOT = Path(__file__).resolve().parents[1]


def test_replacing_directory_publishes_complete_contents(tmp_path):
    live = tmp_path / "registry"
    stage = tmp_path / "stage"
    live.mkdir()
    stage.mkdir()
    (live / "old").touch()
    (stage / "new").touch()
    publish(stage, live)
    assert [f.name for f in live.iterdir()] == ["new"]
    assert [f.name for f in stage.iterdir()] == ["old"]


def test_failed_vendor_subbuild_preserves_published_directory(tmp_path):
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    shutil.copy(ROOT / "scripts/build_vendor.sh", scripts)
    kitchen = tmp_path / "vendor/kitchen"
    kitchen.mkdir(parents=True)
    lock = kitchen / "Cargo.lock"
    lock.write_text("original")
    registry = tmp_path / "volumes/vendor/registry"
    registry.mkdir(parents=True)
    (registry / "original").touch()
    docker = tmp_path / "docker"
    docker.write_text(
        '#!/bin/sh\ncase "$*" in\n'
        ' *rust:1.85-slim*) for opt; do case "$opt" in *:/kitchen) '
        'echo changed > "${opt%:/kitchen}/Cargo.lock";; esac; done;;\n'
        ' *rust:latest*) for opt; do case "$opt" in *:/out) '
        'mkdir -p "${opt%:/out}/registry";; esac; done; exit 1;;\n'
        ' *debian:trixie-slim*) for opt; do case "$opt" in *:/staged) '
        'find "${opt%:/staged}" -mindepth 1 -delete;; esac; done;;\nesac\n'
    )
    docker.chmod(0o755)
    result = subprocess.run(
        ["sh", scripts / "build_vendor.sh"],
        env={**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}"},
        check=False,
        capture_output=True,
    )
    assert result.returncode
    assert [f.name for f in registry.iterdir()] == ["original"]
    assert not list(registry.parents[1].glob(".vendor-build.*"))
    assert lock.read_text() == "original"


def test_failed_download_never_becomes_a_cache_hit(tmp_path):
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    shutil.copy(ROOT / "scripts/fetch_corpus.sh", scripts)
    shutil.copy(ROOT / "scripts/corpus_formats.py", scripts)
    curl = tmp_path / "curl"
    curl.write_text(
        '#!/bin/sh\nwhile [ "$1" != "-o" ]; do shift; done\necho partial > "$2"\nexit 18\n'
    )
    curl.chmod(0o755)
    for _ in range(2):
        result = subprocess.run(
            ["sh", scripts / "fetch_corpus.sh"],
            env={**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}"},
            check=False,
            capture_output=True,
        )
        assert result.returncode
        files = (tmp_path / "volumes/corpus").rglob("*")
        assert not any(f.is_file() for f in files)


def test_quake_years_require_matching_schema_rows_and_complete_coverage(tmp_path):
    source = tmp_path / "year.csv"
    catalog = tmp_path / "catalog.csv"
    catalog.touch()
    header = "id,time,mag,latitude,longitude\n"
    source.write_text(header + "a,1971-01-01T00:00:00Z,5,3,4\n")
    append_year(1971, source, catalog)
    assert not covers_years(catalog, 1970, 1971)
    with pytest.raises(ValueError, match="outside 1970"):
        append_year(1970, source, catalog)
    source.write_text("<html>error</html>")
    with pytest.raises(ValueError, match="header"):
        append_year(1970, source, catalog)
    source.write_text(header + "b,1970-01-01T00:00:00Z,5,3,4\n")
    append_year(1970, source, catalog)
    assert covers_years(catalog, 1970, 1971)
    assert catalog.read_text().count(header) == 1


def test_rerun_repairs_cached_http_error_and_rejects_new_error_body(tmp_path):
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    shutil.copy(ROOT / "scripts/fetch_corpus.sh", scripts)
    shutil.copy(ROOT / "scripts/corpus_formats.py", scripts)
    corpus = tmp_path / "volumes/corpus"
    (corpus / "sequences").mkdir(parents=True)
    (corpus / "sequences/stripped").write_text("A000001 ,1,2,3,\n")
    sky = corpus / "sky"
    sky.mkdir()
    ephemeris = sky / "de440s.bsp"
    ephemeris.write_text("<html>previous HTTP error</html>")
    (tmp_path / "valid.bsp").write_bytes(spk_fixture())
    curl = tmp_path / "curl"
    curl.write_text(
        '#!/bin/sh\nwhile [ "$1" != "-o" ]; do shift; done\n'
        'case "$3" in *.bsp) cat "$(dirname "$0")/valid.bsp";; *) echo "<html>error</html>";; esac > "$2"\n'
    )
    curl.chmod(0o755)
    result = subprocess.run(
        ["sh", scripts / "fetch_corpus.sh"],
        env={**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}"},
        check=False,
        capture_output=True,
    )
    assert result.returncode
    assert ephemeris.read_bytes() == spk_fixture()
    assert not (sky / "hygdata.csv").exists()


def spk_fixture():
    data = bytearray(4096)
    data[:8] = b"DAF/SPK "
    data[88:96] = b"LTL-IEEE"
    struct.pack_into("<ii", data, 8, 2, 6)
    struct.pack_into("<iii", data, 76, 2, 2, 513)
    return bytes(data)


def test_truncation_with_an_intact_daf_header_is_rejected(tmp_path):
    path = tmp_path / "de440s.bsp"
    path.write_bytes(spk_fixture()[:-1])
    assert not valid(path, path.name)


@pytest.mark.parametrize(
    "name,payload",
    [
        ("NGC.csv", "not,ngc\n1,2\n"),
        ("hygdata.csv", "id,ra,dec\n1,0,not a number\n"),
        ("SN_m_tot_V2.0.csv", "2019;42;2019.0;0;0;0;1\n"),
        ("ghcnd-stations.txt", "a nonempty error message"),
        ("ne_10m_coastline.geojson", '{"type":"FeatureCollection","features":[]}'),
    ],
)
def test_nonempty_malformed_cached_formats_are_rejected(tmp_path, name, payload):
    source = tmp_path / name
    source.write_text(payload)
    try:
        result = valid(source, name)
    except ValueError:
        result = False
    assert not result


def test_zip_crc_and_gzip_trailer_are_checked(tmp_path):
    path = tmp_path / "cities500.zip"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("cities500.txt", "123456")
    path.write_bytes(path.read_bytes().replace(b"123456", b"123450"))
    assert not valid(path, path.name)
    path = tmp_path / "stripped.gz"
    path.write_bytes(gzip.compress(b"A000001 ,1,2,3,\n")[:-4])
    with pytest.raises(EOFError):
        valid(path, path.name)


def test_existing_catalog_with_all_years_still_needs_valid_events(tmp_path):
    catalog = tmp_path / "quakes.csv"
    catalog.write_text("time\n1971-01-01T00:00:00Z\n")
    assert not covers_years(catalog, 1971, 1971)
    catalog.write_text("id,time,mag,latitude,longitude\nb,1971-01-01T00:00:00Z,5,99,0\n")
    assert not covers_years(catalog, 1971, 1971)


def test_etopo_rerun_repairs_an_unverified_or_changed_cache(tmp_path):
    script = (ROOT / "scripts/fetch_corpus.sh").read_text()
    section = script[script.index('RECEIPTS="') : script.index('echo "== done"')]
    corpus = tmp_path / "volumes/corpus"
    (corpus / "place").mkdir(parents=True)
    grid = corpus / "place/etopo_5min.nc"
    grid.write_text("incomplete old output")
    work = tmp_path / "work"
    work.mkdir()
    fetches = tmp_path / "fetches"
    shell = (
        "set -eu\nREPO_DIR=$1\nWORK=$2\nOUT=$3\n"
        'fetch() { echo called >> "$REPO_DIR/fetches"; echo raw > "$1"; }\n'
        'docker() { echo checked-grid > "$WORK/etopo_5min.nc"; }\n' + section
    )

    def provision():
        subprocess.run(["sh", "-c", shell, "fixture", tmp_path, work, corpus], check=True)

    provision()
    assert grid.read_text() == "checked-grid\n"
    provision()
    assert fetches.read_text().splitlines() == ["called"]
    grid.write_text("truncated")
    provision()
    assert grid.read_text() == "checked-grid\n"
    assert fetches.read_text().splitlines() == ["called", "called"]


def test_provider_station_ids_and_reported_event_magnitudes(tmp_path):
    stations = tmp_path / "ghcnd-stations.txt"
    stations.write_text(
        "BR00A6-0010 -19.9500  -49.6700  400.0    RIOLANDIA\n"
        "BR00A6_0010 -19.9500  -49.6700  400.0    RIOLANDIA\n"
    )
    assert valid(stations, stations.name)
    catalog = tmp_path / "quakes.csv"
    catalog.write_text(
        "id,time,mag,latitude,longitude\n"
        "nc21364840,2004-05-17T21:41:12.700Z,3.38,35.5446667,-120.8448333\n"
    )
    assert covers_years(catalog, 2004, 2004)
