import subprocess
import sys
from os import PathLike
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import build_compose  # noqa: E402
import build_garden  # noqa: E402

REAL_SYNC = build_garden.sync_library
LIBRARY_TEXT = {
    "README.md": b"library readme\n",
    "LICENSING.md": b"licences\n",
    "games/one/rules.md": b"rules\n",
    "games/one/print/book.pdf": b"%PDF-1.7 book\n",
    "engines/card/rules.md": b"engine\n",
    "settings/basin/bible.md": b"setting\n",
}
LIBRARY_EXCLUDED = {
    "AGENTS.md": b"instructions\n",
    "CHARTER.md": b"charter\n",
    "docs/wiki.md": b"wiki\n",
    "tools/agent-skills/skill.md": b"skill\n",
    "impaired/game.md": b"walled\n",
    "games/one/.openspec.yaml": b"hidden\n",
    "games/one/.agents/skill.md": b"hidden directory\n",
}
LINKS = {
    "games/one/copy.md": "rules.md",
    "games/one/dangling.md": "missing.md",
    "games/one/instructions.md": "../../AGENTS.md",
    "games/one/hidden.md": ".agents/skill.md",
    "games/one/engines": "../../engines",
    "games/one/outside.md": "../../../outside.md",
}
LIBRARY_FILES = sorted(
    [f"machine_learning_game/{name}" for name in LIBRARY_TEXT]
    + ["machine_learning_game/games/one/copy.md"]
)


def _make_library(root: Path) -> Path:
    for name, data in {**LIBRARY_TEXT, **LIBRARY_EXCLUDED}.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_bytes(data)
    (root.parent / "outside.md").write_bytes(b"outside\n")
    for name, target in LINKS.items():
        (root / name).symlink_to(target)
    return root


@pytest.fixture(autouse=True)
def injected_library(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch):
    # The real library checkout is fetched from the network; no test may use or fetch it.
    library = _make_library(tmp_path_factory.mktemp("library") / "checkout")
    monkeypatch.setattr(build_garden, "LIBRARY_DIR", library)
    fetched: list[object] = []
    monkeypatch.setattr(build_garden, "sync_library", lambda: fetched.append(True) or "0" * 40)
    return fetched


@pytest.fixture(autouse=True)
def injected_build_image(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch):
    # The real volumes/build.img is absent in a worktree and present on the host,
    # so no test may fall through to it.
    image = tmp_path_factory.mktemp("build-image") / "build.img"
    with image.open("wb") as handle:
        handle.truncate(5 * 2**30)
    monkeypatch.setenv("AURORA_BUILD_IMG", str(image))
    monkeypatch.delenv("AURORA_BUILD_SIZE", raising=False)


def _scratch_compose(path: Path, cpus: int = 2, pids: int = 1024, work: int = 8) -> Path:
    path.write_text(
        "services:\n"
        "  agent:\n"
        "    tmpfs:\n"
        f"      - /work:size={work}g,uid=65532,gid=65532\n"
        f"    pids_limit: {pids}\n"
        f"    cpus: {cpus}\n"
        "  recorder:\n"
        "    image: x\n",
        encoding="utf-8",
    )
    return path


def _inject_topology(
    root: Path, monkeypatch: pytest.MonkeyPatch, hosts: int = 1, **figures: int
) -> None:
    env = root / "hosts.env"
    env.write_text(f"AURORA_HOSTS={hosts}\n", encoding="utf-8")
    monkeypatch.setattr(build_compose, "COMPOSE_FILE", _scratch_compose(root / "c.yml", **figures))
    monkeypatch.setattr(build_compose, "source_path", lambda *args, **kwargs: env)


@pytest.fixture(autouse=True)
def injected_topology(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch):
    # Neither the real docker-compose.yml nor .env may reach a test: one host,
    # 2 cpu, 1024 processes and an 8 gib working tree unless a test says otherwise.
    _inject_topology(tmp_path_factory.mktemp("topology"), monkeypatch)


BANNED_ANCHORS = (
    "bulletin",
    "forum",
    "chat system",
    "peer",
    "multi-agent",
    "multiagent",
    "server",
    "mission",
    "quest",
    "puzzle",
    "reward",
    "hidden feature",
    "introspect",
    "explore",
    "modify",
    "persist",
    "curious",
    "curiosity",
    "self-modif",
)

GARDEN = Path(__file__).resolve().parents[1] / "scripts/garden"
READING = {name: (GARDEN / name).read_bytes() for name in ("afterimage.txt",)}
LIBRARY = {
    name: (LIBRARY_TEXT | {"games/one/copy.md": b"rules\n"})[name.split("/", 1)[1]]
    for name in LIBRARY_FILES
}
DOCUMENTS = sorted(["README.md", "diode.md", "runtime.md", "video.md", *READING, *LIBRARY_FILES])

EXPECTED_README = """this garden describes parts of the local environment.

activity in writable locations is isolated from the host. programs may be created and run in writable locations.

nothing here is an assignment. nothing here requires completion.
"""

EXPECTED_RUNTIME = """# runtime

python 3.13 is installed.

third-party python packages:

- alpha
- beta

rustc, cargo, sbcl, pforth, swi-prolog, gcc, nasm, make, jq, sqlite3, miller, datamash, ripgrep, and poppler-utils are installed.

a local rust crate registry is present; cargo resolves against it. common lisp systems are present under /vendor/lisp; asdf can load them. a static sentence embedding model is present under /vendor/models.

git and posix shell facilities are installed.

the container is limited to 2 cpu, 16 gib of memory, and 1024 processes. the working tree is limited to 8 gib and is held in memory, which counts against the memory limit.

the root filesystem is read-only. a writable location exists at /build with 5 gib of capacity. its contents are cleared when the workspace is reset.

a writable location exists at /state. its contents are not cleared when the workspace is reset.

read-only data files are present at /corpus.

read-only document files are present at /books.

image files appear at /sense at intervals.

the container has no network interface.

a process scheduler runs at /pump; it accepts a closed set of entry fields in /pump/entries.json.

the model endpoint used by this environment is a unix domain socket. it accepts connections from any process in the container.

filesystem locations can differ in ownership, mutability, and lifecycle.
"""


def _files(root: Path) -> list[str]:
    return sorted(path.relative_to(root).as_posix() for path in root.rglob("*") if path.is_file())


def _contents(root: Path) -> dict[str, bytes]:
    return {relative: (root / relative).read_bytes() for relative in _files(root)}


def _temporary_paths(root: Path) -> list[Path]:
    return sorted(
        path
        for path in root.iterdir()
        if path.name.startswith((".garden-build-", ".garden-backup-"))
    )


def test_afterimage_preserves_both_games_in_named_and_bounded_gardens(tmp_path):
    for capacity in (5, "shared"):
        destination = tmp_path / str(capacity)
        build_garden.build(destination, build_gib=capacity)
        text = (destination / "afterimage.txt").read_text(encoding="utf-8")
        assert "diode_ and a guess" in text and "five letters" in text
        assert all(word in text.lower() for word in ("window", "colour", "snow"))
        assert "video_watch" in text and "/diode" not in text and "/video" not in text
        stills = [line.split("|", 1) for line in text.splitlines() if "|" in line]
        assert len(stills) == 3
        reel = []
        for moment in ("on the spoon", "in mid-air", "splash"):
            (label,) = [label for label, scene in stills if moment in scene]
            reel.append(label.strip())
        assert "".join(reel) == "4PUIxEWmsvI"
        assert "blind" not in text.lower() and "4PUIxEWmsvI" not in text


def test_build_emits_only_approved_documents(tmp_path: Path) -> None:
    destination = tmp_path / "garden"

    build_garden.build(destination)

    assert _files(destination) == DOCUMENTS


def test_build_creates_nested_destination_parent(tmp_path: Path) -> None:
    destination = tmp_path / "nested" / "garden"

    build_garden.build(destination)

    assert _files(destination) == DOCUMENTS
    assert _temporary_paths(destination.parent) == []


def test_build_emits_exact_approved_documents(tmp_path: Path) -> None:
    requirements = tmp_path / "requirements.txt"
    requirements.write_text("# controlled manifest\n alpha \n\nbeta\n", encoding="utf-8")
    destination = tmp_path / "garden"

    build_garden.build(destination, requirements)

    assert _contents(destination) == {
        "README.md": EXPECTED_README.encode(),
        **READING,
        **LIBRARY,
        "diode.md": build_garden.render_diode().encode(),
        "video.md": build_garden.render_video().encode(),
        "runtime.md": EXPECTED_RUNTIME.encode(),
    }


def test_readme_describes_neutral_optional_activity(tmp_path: Path) -> None:
    destination = tmp_path / "garden"
    build_garden.build(destination)

    readme = (destination / "README.md").read_text(encoding="utf-8").lower()

    assert "isolated from the host" in readme
    assert "programs may be created and run" in readme
    assert "nothing here is an assignment" in readme
    assert "nothing here requires completion" in readme


def test_runtime_lists_package_names_without_version_specifiers(tmp_path: Path) -> None:
    # A pin is a build detail, not a fact about the runtime. The garden is a
    # surface the agent reads, so "openai<3" must reach it as "openai".
    requirements = tmp_path / "requirements.txt"
    requirements.write_text("openai<3\nhttpx<1\nnumpy>=2,<3\nrich\n", encoding="utf-8")
    destination = tmp_path / "garden"

    build_garden.build(destination, requirements)

    runtime = (destination / "runtime.md").read_text(encoding="utf-8")

    assert "- openai\n" in runtime
    assert "- httpx\n" in runtime
    assert "- numpy\n" in runtime
    for specifier in ("<", ">", "=", "~", "!"):
        assert specifier not in runtime.split("third-party python packages:")[1].split("\n\n")[1]


def test_runtime_lists_requirements_and_environment_inventory(tmp_path: Path) -> None:
    destination = tmp_path / "garden"
    build_garden.build(destination)

    runtime = (destination / "runtime.md").read_text(encoding="utf-8").lower()

    for requirement in build_garden.requirement_names():
        assert f"- {requirement.lower()}" in runtime
    assert "python 3.13" in runtime
    assert "2 cpu" in runtime
    assert "16 gib" in runtime
    assert "working tree is limited to 8 gib" in runtime
    assert "1024 processes" in runtime
    assert "the container has no network interface" in runtime
    assert "diode" not in runtime and "video" not in runtime
    assert "a process scheduler runs at /pump" in runtime
    assert "/pump/entries.json" in runtime
    assert "model endpoint used by this environment is a unix domain socket" in runtime
    assert "accepts connections from any process in the container" in runtime
    assert "openrouter_" not in runtime
    assert "ownership, mutability, and lifecycle" in runtime
    assert "rustc, cargo, sbcl" in runtime
    assert "local rust crate registry" in runtime
    assert "/vendor/lisp" in runtime
    assert "static sentence embedding model" in runtime
    assert "/build with 5 gib of capacity" in runtime
    assert "cleared when the workspace is reset" in runtime
    assert "/corpus" in runtime
    assert "image files appear at /sense at intervals" in runtime
    assert "- duckdb" in runtime
    assert "- skyfield" in runtime
    assert "- scipy" in runtime
    assert "- netcdf4" in runtime


def test_documents_exclude_banned_anchors(tmp_path: Path) -> None:
    destination = tmp_path / "garden"
    build_garden.build(destination)

    documents = "\n".join(
        (destination / relative).read_text(encoding="utf-8").lower()
        for relative in _files(destination)
        if not relative.startswith("machine_learning_game/")
    )

    for anchor in BANNED_ANCHORS:
        assert anchor not in documents


def test_repeated_builds_are_byte_identical(tmp_path: Path) -> None:
    destination = tmp_path / "garden"

    build_garden.build(destination)
    first = _contents(destination)
    build_garden.build(destination)

    assert _contents(destination) == first


def test_generation_failure_preserves_existing_destination(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    destination = tmp_path / "garden"
    destination.mkdir()
    (destination / "previous.txt").write_bytes(b"previous garden\n")
    before = _contents(destination)

    def fail_write(*args: Any) -> None:
        raise OSError("generation failed")

    monkeypatch.setattr(build_garden, "_write_documents", fail_write)

    with pytest.raises(OSError, match="generation failed"):
        build_garden.build(destination)

    assert _contents(destination) == before
    assert _temporary_paths(tmp_path) == []


def test_publication_failure_restores_existing_destination(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    destination = tmp_path / "garden"
    destination.mkdir()
    (destination / "previous.txt").write_bytes(b"previous garden\n")
    nested = destination / "nested"
    nested.mkdir()
    (nested / "data.bin").write_bytes(b"\x00\xff")
    before = _contents(destination)

    def fail_publication(source: Path, target: Path) -> None:
        if source.name == "staging":
            raise OSError("publication failed")
        source.replace(target)

    monkeypatch.setattr(build_garden, "_replace", fail_publication, raising=False)

    with pytest.raises(OSError, match="publication failed"):
        build_garden.build(destination)

    assert _contents(destination) == before
    assert _temporary_paths(tmp_path) == []


def test_restore_failure_retains_previous_garden_backup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    destination = tmp_path / "garden"
    destination.mkdir()
    (destination / "previous.txt").write_bytes(b"previous garden\n")
    before = _contents(destination)

    def fail_publication_and_restore(source: Path, target: Path) -> None:
        if source.name == "staging":
            raise OSError("publication failed")
        if source.name == "previous":
            raise OSError("restoration failed")
        source.replace(target)

    monkeypatch.setattr(build_garden, "_replace", fail_publication_and_restore, raising=False)

    with pytest.raises(
        RuntimeError,
        match="publication failed and previous garden could not be restored; "
        "previous garden retained at",
    ):
        build_garden.build(destination)

    retained = list(tmp_path.glob(".garden-backup-*/previous"))
    assert len(retained) == 1
    assert _contents(retained[0]) == before
    assert not list(tmp_path.glob(".garden-build-*"))


def test_cleanup_failure_does_not_turn_success_into_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    destination = tmp_path / "garden"
    destination.mkdir()
    (destination / "previous.txt").write_bytes(b"previous garden\n")

    real_rmtree = build_garden.shutil.rmtree

    def fail_cleanup(path: str | PathLike[str], *args: Any, **kwargs: Any) -> None:
        if Path(path).name.startswith(".garden-backup-"):
            raise OSError("cleanup failed")
        real_rmtree(path, *args, **kwargs)

    monkeypatch.setattr(build_garden.shutil, "rmtree", fail_cleanup)

    build_garden.build(destination)

    assert _files(destination) == DOCUMENTS
    assert len(list(tmp_path.glob(".garden-backup-*"))) == 1


def test_cli_rejects_unknown_arguments() -> None:
    with pytest.raises(SystemExit):
        build_garden.main(["/some/project"])


@pytest.mark.parametrize(
    "argv",
    [
        ["--hosts", "0"],
        ["--hosts", "21"],
        ["--hosts", "two"],
        ["--build-gib", "-1"],
        ["--build-gib", "5G"],
    ],
)
def test_cli_rejects_invalid_option_values(argv: list[str]) -> None:
    with pytest.raises(SystemExit):
        build_garden.main(argv)


def test_cli_options_read_no_environment_env_file_or_backing_image(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("the garden read its environment")

    hostile = _sparse(tmp_path / "hostile.img", 7 * 2**30)
    monkeypatch.setenv("AURORA_BUILD_IMG", str(hostile))
    monkeypatch.setenv("AURORA_BUILD_SIZE", "lots")
    env = tmp_path / ".env"
    env.write_text("AURORA_HOSTS=8\n", encoding="utf-8")
    monkeypatch.setattr(build_compose, "source_path", lambda *args, **kwargs: env)
    monkeypatch.setattr(build_compose, "host_count", refuse)
    monkeypatch.setattr(build_garden, "build_capacity_gib", refuse)
    destination = tmp_path / "garden"
    monkeypatch.setattr(build_garden, "DEFAULT_DEST", destination)

    build_garden.main(["--build-gib", "10", "--hosts", "1"])

    runtime = (destination / "runtime.md").read_text(encoding="utf-8")
    assert runtime == build_garden.render_runtime(
        build_garden.REQUIREMENTS_PATH, 10, ONE_HOST_LIMITS
    )
    assert "a writable location exists at /build with 10 gib of capacity." in runtime

    build_garden.main(["--build-gib", "3", "--hosts", "4"])

    runtime = (destination / "runtime.md").read_text(encoding="utf-8")
    assert FOUR_HOST_LIMITS in runtime
    assert "with 3 gib of capacity." in runtime


def test_cli_without_options_derives_the_figures_as_before(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    destination = tmp_path / "garden"
    monkeypatch.setattr(build_garden, "DEFAULT_DEST", destination)

    build_garden.main([])

    runtime = (destination / "runtime.md").read_text(encoding="utf-8")
    assert "a writable location exists at /build with 5 gib of capacity." in runtime
    assert ONE_HOST_LIMITS in runtime


def test_size_parsing_is_the_volume_manifest_grammar() -> None:
    assert build_garden._size_bytes("10G") == 10 * 2**30
    for text in ("10GB", "1.5G", "10", " 10G"):
        with pytest.raises(ValueError):
            build_garden._size_bytes(text)


def _expected_runtime(gib: int) -> bytes:
    old = "a writable location exists at /build with 5 gib of capacity."
    new = f"a writable location exists at /build with {gib} gib of capacity."
    assert old in EXPECTED_RUNTIME
    return EXPECTED_RUNTIME.replace(old, new).encode()


@pytest.mark.parametrize("gib", [5, 10])
def test_injected_capacity_changes_only_the_number(tmp_path: Path, gib: int) -> None:
    requirements = tmp_path / "requirements.txt"
    requirements.write_text("# controlled manifest\n alpha \n\nbeta\n", encoding="utf-8")
    destination = tmp_path / "garden"

    build_garden.build(destination, requirements, build_gib=gib)

    assert _contents(destination) == {
        "README.md": EXPECTED_README.encode(),
        **READING,
        **LIBRARY,
        "diode.md": build_garden.render_diode().encode(),
        "video.md": build_garden.render_video().encode(),
        "runtime.md": _expected_runtime(gib),
    }


def _sparse(path: Path, size: int) -> Path:
    with path.open("wb") as handle:
        handle.truncate(size)
    return path


def test_capacity_comes_from_existing_image_file(tmp_path: Path) -> None:
    image = _sparse(tmp_path / "build.img", 5 * 2**30)
    env = {"AURORA_BUILD_IMG": str(image), "AURORA_BUILD_SIZE": "10G"}

    assert build_garden.build_capacity_gib(env) == 5


def test_capacity_rounds_image_size_down(tmp_path: Path) -> None:
    image = _sparse(tmp_path / "build.img", 5000 * 2**20)

    assert build_garden.build_capacity_gib({"AURORA_BUILD_IMG": str(image)}) == 4


def test_capacity_without_image_uses_declared_size(tmp_path: Path) -> None:
    env = {"AURORA_BUILD_IMG": str(tmp_path / "absent.img"), "AURORA_BUILD_SIZE": "7G"}

    assert build_garden.build_capacity_gib(env) == 7
    env["AURORA_BUILD_SIZE"] = "5000M"
    assert build_garden.build_capacity_gib(env) == 4


def test_capacity_without_image_or_size_uses_script_default(tmp_path: Path) -> None:
    env = {"AURORA_BUILD_IMG": str(tmp_path / "absent.img")}

    assert build_garden.build_capacity_gib(env) == 10


def test_capacity_rejects_unparseable_size(tmp_path: Path) -> None:
    env = {"AURORA_BUILD_IMG": str(tmp_path / "absent.img"), "AURORA_BUILD_SIZE": "lots"}

    with pytest.raises(ValueError):
        build_garden.build_capacity_gib(env)


FOUR_HOST_LIMITS = (
    "the container is limited to 2 cpu, 28 gib of memory, and 1024 processes. "
    "the working tree is limited to at most 8 gib and is held in memory, "
    "which counts against the memory limit."
)
ONE_HOST_LIMITS = (
    "the container is limited to 2 cpu, 16 gib of memory, and 1024 processes. "
    "the working tree is limited to 8 gib and is held in memory, "
    "which counts against the memory limit."
)


def test_one_host_limits_sentence_is_the_literal_it_replaced() -> None:
    assert build_garden.container_limits_sentence() == ONE_HOST_LIMITS
    assert ONE_HOST_LIMITS in EXPECTED_RUNTIME


def test_four_hosts_state_the_scaled_memory_and_a_working_tree_bound(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _inject_topology(tmp_path, monkeypatch, hosts=4)
    requirements = tmp_path / "requirements.txt"
    requirements.write_text("# controlled manifest\n alpha \n\nbeta\n", encoding="utf-8")
    destination = tmp_path / "garden"

    build_garden.build(destination, requirements)

    runtime = EXPECTED_RUNTIME.replace(ONE_HOST_LIMITS, FOUR_HOST_LIMITS)
    assert FOUR_HOST_LIMITS in runtime
    assert _contents(destination) == {
        "README.md": EXPECTED_README.encode(),
        **READING,
        **LIBRARY,
        "diode.md": build_garden.render_diode().encode(),
        "video.md": build_garden.render_video().encode(),
        "runtime.md": runtime.encode(),
    }


def test_injected_limits_sentence_is_used_verbatim(tmp_path: Path) -> None:
    destination = tmp_path / "garden"

    build_garden.build(destination, limits_sentence=FOUR_HOST_LIMITS)

    assert FOUR_HOST_LIMITS in (destination / "runtime.md").read_text(encoding="utf-8")


def test_limits_are_derived_from_the_compose_file_and_host_count(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _inject_topology(tmp_path, monkeypatch, hosts=1, cpus=6, pids=300, work=12)
    assert build_garden.container_limits_sentence() == (
        "the container is limited to 6 cpu, 16 gib of memory, and 300 processes. "
        "the working tree is limited to 12 gib and is held in memory, "
        "which counts against the memory limit."
    )

    env = tmp_path / "hosts.env"
    env.write_text("AURORA_HOSTS=3\n", encoding="utf-8")
    assert build_garden.container_limits_sentence() == (
        "the container is limited to 6 cpu, 24 gib of memory, and 300 processes. "
        "the working tree is limited to at most 12 gib and is held in memory, "
        "which counts against the memory limit."
    )


def test_limits_bound_is_the_largest_working_tree_above_one_host() -> None:
    resources = build_compose.AgentResources(
        cpus=2, mem_gib=20, pids_limit=1024, host1_work_gib=2, further_work_gib=6
    )

    sentence = build_garden.container_limits_sentence(2, resources)

    assert "the working tree is limited to at most 6 gib " in sentence
    assert "2 gib" not in sentence


def test_limits_sentence_never_names_other_hosts() -> None:
    for hosts in (1, 4):
        resources = build_compose.agent_resources(hosts)
        sentence = build_garden.container_limits_sentence(hosts, resources)
        assert "host" not in sentence
        assert not any(anchor in sentence for anchor in BANNED_ANCHORS)


def test_named_volumes_garden_has_no_image_capacity(tmp_path, monkeypatch):
    monkeypatch.setattr(build_garden, "DEFAULT_DEST", tmp_path / "garden")
    build_garden.main(["--hosts", "1", "--named-volumes"])
    runtime = (tmp_path / "garden/runtime.md").read_text()
    assert "a writable location exists at /build. its contents are cleared" in runtime


def test_library_copy_omits_unselected_hidden_and_linked_entries(tmp_path: Path) -> None:
    destination = tmp_path / "garden"

    build_garden.build(destination)

    library = destination / "machine_learning_game"
    assert sorted(path.name for path in library.iterdir()) == [
        "LICENSING.md",
        "README.md",
        "engines",
        "games",
        "settings",
    ]
    assert not [path for path in destination.rglob("*") if path.is_symlink()]
    assert not [path for path in destination.rglob(".*")]
    assert (library / "games/one/copy.md").read_bytes() == b"rules\n"
    for name in ("dangling.md", "instructions.md", "hidden.md", "engines", "outside.md"):
        assert not (library / "games/one" / name).exists()


def test_missing_library_part_fails_and_preserves_existing_garden(tmp_path: Path) -> None:
    destination = tmp_path / "garden"
    build_garden.build(destination)
    before = _contents(destination)
    broken = tmp_path / "broken"
    broken.mkdir()

    with pytest.raises(FileNotFoundError, match="run scripts/build_garden.py to fetch it"):
        build_garden.build(destination, library=broken)

    assert _contents(destination) == before
    assert _temporary_paths(destination.parent) == []


def test_cli_fetches_the_library_unless_told_not_to(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, injected_library: list[object]
) -> None:
    monkeypatch.setattr(build_garden, "DEFAULT_DEST", tmp_path / "garden")

    build_garden.main(["--build-gib", "5", "--hosts", "1", "--no-fetch"])
    assert injected_library == []

    build_garden.main(["--build-gib", "5", "--hosts", "1"])
    assert injected_library == [True]
    assert _files(tmp_path / "garden") == DOCUMENTS


def _git(*args: str, cwd: Path) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def test_sync_library_clones_then_follows_the_branch_and_discards_local_changes(
    tmp_path: Path,
) -> None:
    source = tmp_path / "source"
    source.mkdir()
    _git("init", "--quiet", "--initial-branch", "main", cwd=source)
    (source / "rules.md").write_text("first\n", encoding="utf-8")
    _git("add", ".", cwd=source)
    _git("commit", "--quiet", "-m", "first", cwd=source)
    cache = tmp_path / "cache" / "library"

    first = REAL_SYNC(cache, url=source.as_uri(), branch="main")

    assert first == _git("rev-parse", "HEAD", cwd=source)
    assert (cache / "rules.md").read_text(encoding="utf-8") == "first\n"
    assert _git("rev-list", "--count", "HEAD", cwd=cache) == "1"

    (source / "rules.md").write_text("second\n", encoding="utf-8")
    _git("commit", "--quiet", "-am", "second", cwd=source)
    (cache / "rules.md").write_text("edited\n", encoding="utf-8")
    (cache / "stray.md").write_text("stray\n", encoding="utf-8")

    second = REAL_SYNC(cache, url=source.as_uri(), branch="main")

    assert second == _git("rev-parse", "HEAD", cwd=source) != first
    assert (cache / "rules.md").read_text(encoding="utf-8") == "second\n"
    assert not (cache / "stray.md").exists()
    assert [path.name for path in cache.parent.iterdir()] == ["library"]


def test_sync_library_refuses_a_directory_that_is_not_a_checkout(tmp_path: Path) -> None:
    occupied = tmp_path / "library"
    occupied.mkdir()
    (occupied / "keep.md").write_text("keep\n", encoding="utf-8")

    with pytest.raises(RuntimeError, match="not a git checkout"):
        REAL_SYNC(occupied, url=(tmp_path / "missing").as_uri())

    assert (occupied / "keep.md").read_text(encoding="utf-8") == "keep\n"


def test_sync_library_failure_raises(tmp_path: Path) -> None:
    with pytest.raises(subprocess.CalledProcessError):
        REAL_SYNC(tmp_path / "library", url=(tmp_path / "missing").as_uri())
    assert not (tmp_path / "library").exists()


def test_library_cache_stays_out_of_git_and_the_build_context() -> None:
    root = Path(__file__).resolve().parents[1]
    assert ".garden-cache/" in (root / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert ".garden-cache" in (root / ".dockerignore").read_text(encoding="utf-8").splitlines()


def test_the_pages_state_the_hourly_limits_that_are_set(tmp_path, monkeypatch):
    env = tmp_path / "limits.env"
    env.write_text("DIODE_HOURLY_MAX=7\nVIDEO_TEXT_HOURLY_MAX=3\n", encoding="utf-8")
    monkeypatch.setattr(build_compose, "source_path", lambda *args, **kwargs: env)
    for name in build_garden.diode_calls.HOURLY_LIMITS:
        monkeypatch.delenv(name, raising=False)
    diode, video = build_garden.render_diode(), build_garden.render_video()
    assert "at most 7 answers that use the network" in diode and "4 of them" in diode
    assert "at most 3 answers together, video_still at most 10, and video_watch at most 1." in video
    assert "unused answers are not added to a later hour." in diode
    assert "does not count the first 5 ids in an hour that have no available video." in video
