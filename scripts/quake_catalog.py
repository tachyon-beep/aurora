"""Validate one yearly USGS CSV response and append it to a staged catalog."""

import csv
import math
import sys
from datetime import datetime
from pathlib import Path


def event_header(reader):
    header = reader.fieldnames
    required = {"time", "id", "latitude", "longitude", "mag"}
    if not header or not required.issubset(header) or len(set(header)) != len(header):
        raise ValueError("unexpected USGS CSV header")
    return header


def event_year(row):
    if None in row or None in row.values() or not row["id"].strip():
        raise ValueError("incomplete USGS row")
    instant = datetime.fromisoformat(row["time"])
    if (
        instant.tzinfo is None
        or not -90 <= float(row["latitude"]) <= 90
        or not -180 <= float(row["longitude"]) <= 180
        or not math.isfinite(float(row["mag"]))
    ):
        raise ValueError("invalid USGS coordinates, magnitude or timestamp")
    return instant.year


def append_year(year: int, source: Path, catalog: Path) -> None:
    with source.open(newline="", encoding="utf-8-sig") as incoming:
        reader = csv.DictReader(incoming, strict=True)
        header = event_header(reader)
        if catalog.stat().st_size:
            with catalog.open(newline="", encoding="utf-8") as existing:
                if next(csv.reader(existing)) != header:
                    raise ValueError("USGS CSV columns changed")
        with catalog.open("a", newline="", encoding="utf-8") as output:
            writer = csv.DictWriter(output, header)
            if not output.tell():
                writer.writeheader()
            count = 0
            for row in reader:
                if event_year(row) != year:
                    raise ValueError(f"event outside {year}")
                writer.writerow(row)
                count += 1
            if not count:
                raise ValueError(f"empty USGS response for {year}")


def covers_years(path: Path, first: int, last: int) -> bool:
    try:
        with path.open(newline="", encoding="utf-8") as source:
            rows = csv.DictReader(source, strict=True)
            event_header(rows)
            return {event_year(row) for row in rows} == set(range(first, last + 1))
    except (OSError, KeyError, ValueError, TypeError, csv.Error):
        return False


if __name__ == "__main__" and sys.argv[1] == "--complete":
    sys.exit(0 if covers_years(Path(sys.argv[2]), 1970, 2025) else 1)
elif __name__ == "__main__":
    append_year(int(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3]))
