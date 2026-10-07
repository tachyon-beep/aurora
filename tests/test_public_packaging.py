"""The public image has a closed source list separate from experiment images."""

import shlex
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_public_image_copies_only_public_runtime_sources():
    sources = []
    for line in (ROOT / "Dockerfile.public").read_text().splitlines():
        if line.lstrip().split(" ", 1)[0].upper() not in ("COPY", "ADD"):
            continue
        words = shlex.split(line)
        assert words[0].upper() != "ADD"
        if words[0].upper() == "COPY":
            sources.extend(words[1:-1])
    assert sorted(sources) == sorted(
        [
            "aurora_public",
            "aurora_history",
            "stage/__init__.py",
            "stage/blog.py",
            "stage/data.py",
            "scripts/public_site.py",
            "scripts/public_site_entrypoint.sh",
        ]
    )
    exclusions = (ROOT / "Dockerfile.public.dockerignore").read_text().splitlines()
    assert exclusions[0] == "**"
    assert not any(
        line.startswith("!") and any(part in line for part in (".env", "volumes", "books"))
        for line in exclusions
    )
