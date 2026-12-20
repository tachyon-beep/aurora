"""Per-output Astra editions. Only the report job writes these files."""

import json
import math
import os
import re
import shutil
import tempfile
from pathlib import Path

_FILENAME = re.compile(r"(0|[1-9][0-9]{0,17})\.json")


def archive(latest):
    return latest.with_name(latest.name + ".editions")


def edition_id(report):
    cutoff = report.get("cutoff")
    if type(cutoff) not in (int, float) or not (0 <= cutoff < 1e11 and math.isfinite(cutoff)):
        raise ValueError("Invalid report cutoff")
    return str(round(cutoff * 1_000_000))


def _files(latest):
    folder = archive(latest)
    if not folder.is_dir() or folder.is_symlink():
        return {}
    return {
        match[1]: path
        for path in folder.iterdir()
        if (match := _FILENAME.fullmatch(path.name)) and path.is_file(follow_symlinks=False)
    }


def read(latest, selected=None):
    """Include pre-archive reports without creating any files on a GET."""
    files = _files(latest)
    if latest.is_file(follow_symlinks=False):
        current = json.loads(latest.read_bytes())
        current_id = edition_id(current)
        files[current_id] = latest
    else:
        current_id = None
    ids = sorted(files, key=int)
    if selected is None and ids:
        selected = ids[-1]
    if selected is None:
        report = None
    elif selected not in files:
        raise FileNotFoundError("Unknown edition")
    elif selected == current_id:
        report = current
    else:
        report = json.loads(files[selected].read_bytes())
        if edition_id(report) != selected:
            raise ValueError("Edition does not match its cutoff")
    return {"report": report, "editions": ids, "selected": selected}


def preserve(latest, report):
    """Publish a complete immutable file without overwriting an existing edition."""
    folder = archive(latest)
    path = folder / (edition_id(report) + ".json")
    if folder.is_symlink():
        raise ValueError("Expected an edition directory")
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=folder, mode="w") as out:
        json.dump(report, out, allow_nan=False)
        out.flush()
        try:
            os.link(out.name, path)
        except FileExistsError:
            if not path.is_file(follow_symlinks=False) or json.loads(path.read_bytes()) != report:
                raise ValueError("An edition already exists for this cutoff") from None


def publish(latest, report):
    """Keep the original latest-file contract and migrate an unarchived first issue."""
    if latest.is_file(follow_symlinks=False):
        previous = json.loads(latest.read_bytes())
        preserve(latest, previous)
    preserve(latest, report)
    with tempfile.NamedTemporaryFile(dir=latest.parent, mode="w", delete=False) as out:
        try:
            json.dump(report, out, allow_nan=False)
            out.flush()
            os.replace(out.name, latest)
        finally:
            Path(out.name).unlink(missing_ok=True)


def copy_to(latest, destination):
    """Copy complete reports only, omitting any in-progress publication."""
    shutil.copyfile(latest, destination)
    for key, source in _files(latest).items():
        folder = archive(destination)
        folder.mkdir(mode=0o700, exist_ok=True)
        shutil.copyfile(source, folder / (key + ".json"))
