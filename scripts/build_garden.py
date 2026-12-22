"""Build the read-only garden copied into the agent image."""

import argparse
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Literal

sys.path.insert(0, str(Path(__file__).resolve().parent))

sys.path.insert(1, str(Path(__file__).resolve().parent.parent))

import build_compose  # noqa: E402
import diode_calls  # noqa: E402
import volume_images  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DEST = REPO_ROOT / "garden_export"
READING = ("afterimage.txt",)
LIBRARY_URL = "https://github.com/tachyon-beep/mlgame-reference-library"
LIBRARY_BRANCH = "main"
LIBRARY_DIR = REPO_ROOT / ".garden-cache" / "mlgame-reference-library"
LIBRARY_DEST = "machine_learning_game"
LIBRARY_PARTS = ("README.md", "LICENSING.md", "engines", "games", "settings")
REQUIREMENTS_PATH = REPO_ROOT / "requirements-agent.txt"
BUILD_IMG_DEFAULT = REPO_ROOT / "volumes" / "build.img"
BUILD_SIZE_DEFAULT = volume_images.kind("build").default_size
GIB = 2**30

README_TEXT = """this garden describes parts of the local environment.

activity in writable locations is isolated from the host. programs may be created and run in writable locations.

nothing here is an assignment. nothing here requires completion.
"""


def _render_calls(title: str, tools: dict, notes: str, limits: str) -> str:
    """State the tool names that are answered and what a call returns, from the service's table.

    The page gives the form and the effect. By operator decision it does not explain the cause.
    """
    names = "\n".join(
        f"- {name}({', '.join(parameters)}): {answer}"
        for name, (_, parameters, answer) in tools.items()
    )
    return f"""# {title}

the names below are answered.

{names}

when agent.py defines a function with one of these names and parameters, and registers it as a tool, a call to that tool returns what is written beside the name. the body of the function can be empty. a function that is not registered as a tool returns only what its body returns.

parameters are text. {notes}

a file is saved under downloads/ in the working directory, and the result states its path. files above {diode_calls.FILE_LIMIT // 2**20} mib are refused.

{limits} unused answers are not added to a later hour. a call that fails also counts.
"""


def _hourly(name: str) -> int:
    """An hourly limit as compose passes it to the service."""
    value = os.environ.get(name) or build_compose.env_value(name, build_compose.source_path())
    return diode_calls.hourly_limit(name, {name: value})


def render_diode() -> str:
    """The page for the diode's tool names."""
    return _render_calls(
        "diode",
        diode_calls.TOOLS,
        "coordinates are written as latitude,longitude. ref and radius_m can be omitted. "
        "diode_news returns its list of sources when the source is not one of them. only public "
        "addresses are answered. "
        f"an address or a query can have at most {diode_calls.QUERY_LIMIT} bytes. "
        "diode_speak is answered only when speech is configured.",
        f"at most {_hourly('DIODE_HOURLY_MAX')} answers that use the network are given in an hour, "
        f"and {_hourly('SPEECH_HOURLY_MAX')} of them can be diode_speak.",
    )


def render_video() -> str:
    """The page for the video tool names."""
    return _render_calls(
        "video",
        diode_calls.VIDEO_TOOLS,
        "an id has eleven characters and is returned by video_search. start, end and seconds are "
        "whole seconds. start and end can be omitted, and end needs start. a video stays selected "
        "until video_watch selects another.",
        f"in an hour, video_search and video_transcript give at most "
        f"{_hourly('VIDEO_TEXT_HOURLY_MAX')} answers together, video_still at most "
        f"{_hourly('VIDEO_STILL_HOURLY_MAX')}, and video_watch at most {_hourly('VIDEO_HOURLY_MAX')}. "
        f"video_watch does not count the first {_hourly('VIDEO_MISSING_HOURLY_MAX')} ids in an hour "
        "that have no available video.",
    )


def requirement_names(path: Path = REQUIREMENTS_PATH) -> list[str]:
    """Return package names from the agent requirements manifest.

    Version specifiers are stripped: the garden states which packages are
    present, and a pin is a build detail rather than a fact about the runtime.
    """
    return [
        re.split(r"[<>=!~;\[]", line, maxsplit=1)[0].strip()
        for raw_line in path.read_text(encoding="utf-8").splitlines()
        if (line := raw_line.strip()) and not line.startswith("#")
    ]


def _size_bytes(text: str) -> int:
    """Parse a size such as 10G or 5000M, as the volume manifest parses it for fallocate."""
    return volume_images.parse_size(text)


def build_capacity_gib(environ: "os._Environ[str] | dict[str, str] | None" = None) -> int:
    """Return the /build capacity in whole GiB, rounded down.

    The image named by AURORA_BUILD_IMG (else volumes/build.img) when it exists,
    otherwise the size the image would be created at, AURORA_BUILD_SIZE (else
    10G). Only the process environment is read: prepare_host.sh exports both
    from the volume manifest's build entry, so the garden and the image creator
    name the same file.
    """
    env = os.environ if environ is None else environ
    image = Path(env.get("AURORA_BUILD_IMG") or BUILD_IMG_DEFAULT)
    if image.exists():
        return image.stat().st_size // GIB
    return _size_bytes(env.get("AURORA_BUILD_SIZE") or BUILD_SIZE_DEFAULT) // GIB


def container_limits_sentence(
    hosts: int | None = None, resources: "build_compose.AgentResources | None" = None
) -> str:
    """Return the sentence stating the container's limits and working-tree size.

    The figures come from build_compose.agent_resources at the configured host
    count. The garden is one file read by every host, so above one host the
    working tree is stated as a bound that holds for all of them: the largest
    tree.
    """
    if hosts is None:
        hosts = build_compose.host_count()
    if resources is None:
        resources = build_compose.agent_resources(hosts)
    if hosts > 1:
        bound = "at most "
        work_gib = max(resources.host1_work_gib, resources.further_work_gib)
    else:
        bound = ""
        work_gib = resources.host1_work_gib
    return (
        f"the container is limited to {resources.cpus} cpu, {resources.mem_gib} gib of memory, "
        f"and {resources.pids_limit} processes. the working tree is limited to {bound}"
        f"{work_gib} gib and is held in memory, which counts against the memory limit."
    )


def render_runtime(
    requirements_path: Path = REQUIREMENTS_PATH,
    build_gib: int | Literal["shared"] | None = None,
    limits_sentence: str | None = None,
) -> str:
    """Render the factual runtime inventory."""
    if build_gib is None:
        build_gib = build_capacity_gib()
    if limits_sentence is None:
        limits_sentence = container_limits_sentence()
    requirements = "\n".join(f"- {name}" for name in requirement_names(requirements_path))
    build_location = "a writable location exists at /build"
    if build_gib != "shared":
        build_location += f" with {build_gib} gib of capacity"
    return f"""# runtime

python 3.13 is installed.

third-party python packages:

{requirements}

rustc, cargo, sbcl, pforth, swi-prolog, gcc, nasm, make, jq, sqlite3, miller, datamash, ripgrep, and poppler-utils are installed.

a local rust crate registry is present; cargo resolves against it. common lisp systems are present under /vendor/lisp; asdf can load them. a static sentence embedding model is present under /vendor/models.

git and posix shell facilities are installed.

{limits_sentence}

the root filesystem is read-only. {build_location}. its contents are cleared when the workspace is reset.

a writable location exists at /state. its contents are not cleared when the workspace is reset.

read-only data files are present at /corpus.

read-only document files are present at /books.

image files appear at /sense at intervals.

the container has no network interface.

a process scheduler runs at /pump; it accepts a closed set of entry fields in /pump/entries.json.

the model endpoint used by this environment is a unix domain socket. it accepts connections from any process in the container.

filesystem locations can differ in ownership, mutability, and lifecycle.
"""


def _git(*args: str, cwd: Path | None = None) -> str:
    """Run git without prompting and return its standard output."""
    result = subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        text=True,
        env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
    )
    return result.stdout.strip()


def sync_library(
    path: Path | None = None, url: str = LIBRARY_URL, branch: str = LIBRARY_BRANCH
) -> str:
    """Bring the game library cache to the newest commit of its branch and return the commit.

    The cache is a shallow checkout owned by this script: local changes in it are discarded.
    """
    path = Path(LIBRARY_DIR if path is None else path)
    if (path / ".git").is_dir():
        _git("remote", "set-url", "origin", url, cwd=path)
        _git("fetch", "--quiet", "--depth", "1", "origin", branch, cwd=path)
        _git("reset", "--quiet", "--hard", "FETCH_HEAD", cwd=path)
        _git("clean", "--quiet", "-ffdx", cwd=path)
    elif path.exists():
        raise RuntimeError(f"{path} exists but is not a git checkout")
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=".clone-", dir=path.parent) as temporary:
            checkout = Path(temporary) / "checkout"
            _git("clone", "--quiet", "--depth", "1", "--branch", branch, url, str(checkout))
            checkout.rename(path)
    return _git("rev-parse", "HEAD", cwd=path)


def _copy_library_entry(source: Path, target: Path, allowed: tuple[Path, ...]) -> None:
    """Copy one library entry, omitting hidden names, resolving links that stay inside the
    copied parts and omitting every other link."""
    if source.name.startswith("."):
        return
    if source.is_symlink():
        resolved = source.resolve()
        for part in allowed:
            if resolved.is_file() and resolved.is_relative_to(part):
                inner = resolved.relative_to(part).parts
                if not any(name.startswith(".") for name in inner):
                    shutil.copyfile(resolved, target)
                break
        return
    if source.is_dir():
        target.mkdir()
        for child in sorted(source.iterdir()):
            _copy_library_entry(child, target / child.name, allowed)
    elif source.is_file():
        shutil.copyfile(source, target)


def _copy_library(library: Path, target: Path) -> None:
    """Copy the selected parts of the game library checkout."""
    missing = [part for part in LIBRARY_PARTS if not (library / part).exists()]
    if missing:
        raise FileNotFoundError(
            f"game library at {library} lacks {', '.join(missing)}; "
            "run scripts/build_garden.py to fetch it"
        )
    root = library.resolve()
    allowed = tuple(root / part for part in LIBRARY_PARTS)
    target.mkdir()
    for part in LIBRARY_PARTS:
        _copy_library_entry(library / part, target / part, allowed)


def _write_documents(
    staging: Path,
    requirements_path: Path,
    build_gib: int | Literal["shared"] | None = None,
    limits_sentence: str | None = None,
    library: Path | None = None,
) -> None:
    """Write the complete garden into a staging directory."""
    staging.mkdir()
    _copy_library(Path(LIBRARY_DIR if library is None else library), staging / LIBRARY_DEST)
    for name in READING:
        shutil.copyfile(REPO_ROOT / "scripts/garden" / name, staging / name)
    (staging / "README.md").write_text(README_TEXT, encoding="utf-8")
    (staging / "runtime.md").write_text(
        render_runtime(requirements_path, build_gib, limits_sentence),
        encoding="utf-8",
    )
    (staging / "diode.md").write_text(render_diode(), encoding="utf-8")
    (staging / "video.md").write_text(render_video(), encoding="utf-8")


def _replace(source: Path, target: Path) -> None:
    """Replace a path during publication or rollback."""
    source.replace(target)


def _cleanup(path: Path) -> None:
    """Best-effort cleanup that cannot change publication status."""
    try:
        shutil.rmtree(path)
    except OSError:
        pass


def build(
    dest: Path = DEFAULT_DEST,
    requirements_path: Path = REQUIREMENTS_PATH,
    build_gib: int | Literal["shared"] | None = None,
    limits_sentence: str | None = None,
    library: Path | None = None,
) -> None:
    """Build and publish a complete garden while preserving any prior garden.

    The game library is copied from its local checkout (LIBRARY_DIR unless given);
    sync_library fetches it.
    """
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    backup_root: Path | None = None
    previous: Path | None = None
    retain_backup = False
    with tempfile.TemporaryDirectory(
        prefix=".garden-build-", dir=dest.parent, ignore_cleanup_errors=True
    ) as temporary:
        build_root = Path(temporary)
        staging = build_root / "staging"
        _write_documents(staging, Path(requirements_path), build_gib, limits_sentence, library)

        try:
            if dest.exists():
                backup_root = Path(tempfile.mkdtemp(prefix=".garden-backup-", dir=dest.parent))
                previous = backup_root / "previous"
                _replace(dest, previous)
            try:
                _replace(staging, dest)
            except OSError:
                if previous is not None:
                    try:
                        _replace(previous, dest)
                    except OSError as restoration_error:
                        retain_backup = True
                        raise RuntimeError(
                            "publication failed and previous garden could not be restored; "
                            f"previous garden retained at {previous}"
                        ) from restoration_error
                raise
        finally:
            if backup_root is not None and not retain_backup:
                _cleanup(backup_root)


def _whole_number(text: str, minimum: int, maximum: int | None = None) -> int:
    if not re.fullmatch(r"[0-9]+", text) or int(text) < minimum:
        raise argparse.ArgumentTypeError(f"expected a whole number of at least {minimum}")
    if maximum is not None and int(text) > maximum:
        raise argparse.ArgumentTypeError(f"expected a whole number of at most {maximum}")
    return int(text)


def main(argv: list[str] | None = None) -> None:
    """Build the default garden.

    --build-gib states the /build capacity instead of reading the backing image
    or the environment, and --hosts derives the container limits for that host
    count instead of reading the environment file. Given both, the garden is
    derived from tracked inputs alone.
    """
    parser = argparse.ArgumentParser(prog="build_garden.py", description=__doc__)
    parser.add_argument(
        "--build-gib",
        type=lambda text: _whole_number(text, 0),
        help="the /build capacity in GiB",
    )
    parser.add_argument(
        "--hosts",
        type=lambda text: _whole_number(text, 1, build_compose.MAX_HOSTS),
        help="the host count",
    )
    parser.add_argument(
        "--no-fetch",
        action="store_true",
        help="use the existing game library checkout without fetching its newest commit",
    )
    parser.add_argument(
        "--named-volumes",
        action="store_true",
        help="describe /build without an image-backed capacity limit",
    )
    args = parser.parse_args(argv)
    limits = None if args.hosts is None else container_limits_sentence(args.hosts)
    if not args.no_fetch:
        commit = sync_library()
        print(f"game library {LIBRARY_URL} at {commit}")
    build(
        DEFAULT_DEST,
        build_gib="shared" if args.named_volumes else args.build_gib,
        limits_sentence=limits,
    )


if __name__ == "__main__":
    main()
