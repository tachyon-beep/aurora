"""Check the formats the corpus provisioner caches or publishes."""

import csv
import gzip
import json
import math
import re
import struct
import sys
import zipfile
import zlib
from datetime import date
from pathlib import Path


def coordinates(lat, lon):
    return -90 <= float(lat) <= 90 and -180 <= float(lon) <= 180


def valid_spk(path):
    with path.open("rb") as stream:
        header = stream.read(1024)
    if len(header) != 1024 or header[:8] != b"DAF/SPK ":
        return False
    endian = {b"LTL-IEEE": "<", b"BIG-IEEE": ">"}.get(header[88:96])
    if not endian:
        return False
    nd, ni = struct.unpack_from(endian + "ii", header, 8)
    first, last, free = struct.unpack_from(endian + "iii", header, 76)
    size = path.stat().st_size
    return (
        (nd, ni) == (2, 6)
        and 2 <= first <= last
        and (last + 1) * 1024 <= size
        and (last + 1) * 128 < free <= size // 8 + 1
        and size % 1024 == 0
    )


def valid_coastline(source):
    data = json.load(source)
    if not isinstance(data, dict) or data.get("type") != "FeatureCollection":
        return False
    features = data.get("features")
    if not isinstance(features, list) or not features:
        return False
    for feature in features:
        if feature["type"] != "Feature":
            return False
        geometry = feature["geometry"]
        lines = geometry["coordinates"]
        if geometry["type"] == "LineString":
            lines = [lines]
        elif geometry["type"] != "MultiLineString":
            return False
        if not lines or not all(
            len(line) >= 2 and all(coordinates(lat, lon) for lon, lat in line) for line in lines
        ):
            return False
    return True


def valid_csv(source, name):
    if name.startswith("SN_"):
        daily = name.startswith("SN_d_")
        count = 0
        for row in csv.reader(source, delimiter=";", strict=True):
            if len(row) != (8 if daily else 7):
                return False
            date(int(row[0]), int(row[1]), int(row[2]) if daily else 1)
            if not all(math.isfinite(float(x)) for x in row):
                return False
            count += 1
        return count > 0
    stars = name == "hygdata.csv"
    reader = csv.DictReader(source, delimiter="," if stars else ";", strict=True)
    expected = {"id", "ra", "dec"} if stars else {"Name", "Type", "RA", "Dec"}
    if not expected.issubset(reader.fieldnames or []):
        return False
    count = 0
    for row in reader:
        if None in row or None in row.values():
            return False
        if stars:
            if not row["id"].isdigit() or not (
                0 <= float(row["ra"]) <= 24 and abs(float(row["dec"])) <= 90
            ):
                return False
        elif not row["Name"] or not row["Type"]:
            return False
        count += 1
    return count > 0


def valid_text(source, name):
    count = 0
    for line in source:
        line = line.rstrip("\r\n")
        if name == "stripped":
            if not line or line.startswith("#"):
                continue
            if not re.fullmatch(r"A\d{6,} ,(?:-?\d+,)*", line):
                return False
        elif name == "UnicodeData.txt":
            fields = line.split(";")
            if len(fields) != 15 or not 0 <= int(fields[0], 16) <= 0x10FFFF or not fields[1]:
                return False
        elif name == "ghcnd-stations.txt":
            if not re.fullmatch(r"[A-Za-z0-9_-]{11}", line[:11]) or not coordinates(
                line[12:20], line[21:30]
            ):
                return False
            float(line[31:37])
            if not line[41:71].strip():
                return False
        elif name == "cities500.txt":
            fields = line.split("\t")
            if (
                len(fields) != 19
                or not fields[0].isdigit()
                or not fields[1]
                or not coordinates(fields[4], fields[5])
            ):
                return False
        else:
            raise ValueError(f"unknown text corpus {name}")
        count += 1
    return count > 0


def valid(path, name):
    if not path.is_file() or not path.stat().st_size:
        return False
    if name.endswith(".zip"):
        with zipfile.ZipFile(path) as archive:
            expected = "UnicodeData.txt" if name == "UCD.zip" else "cities500.txt"
            return expected in archive.namelist() and archive.testzip() is None
    if name.endswith(".gz"):
        with gzip.open(path, "rb") as data:
            first = data.readline()
            if name.endswith(".csv.gz"):
                fields = first.split(b",")
                if (
                    len(fields) < 4
                    or not fields[1].startswith(name[:4].encode())
                    or not fields[3].strip().lstrip(b"-").isdigit()
                ):
                    return False
            elif name.endswith(".fa.gz") and not first.startswith(b">"):
                return False
            while data.read(1024 * 1024):
                pass
            return bool(first)
    if name.endswith(".bsp"):
        return valid_spk(path)
    if name in ("year.csv", "etopo60s.nc"):
        # The caller parses USGS rows or reads the full input grid during conversion.
        return True
    with path.open(encoding="utf-8-sig", newline="") as source:
        if name.endswith(".geojson"):
            return valid_coastline(source)
        if name.endswith(".csv"):
            return valid_csv(source, name)
        return valid_text(source, name)


if __name__ == "__main__":
    try:
        ok = valid(Path(sys.argv[1]), Path(sys.argv[2]).name)
    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
        EOFError,
        csv.Error,
        zipfile.BadZipFile,
        zlib.error,
    ):
        ok = False
    sys.exit(0 if ok else 1)
