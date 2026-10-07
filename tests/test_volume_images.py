import ast
import builtins
import functools
import io
import os
import pathlib
import stat
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import volume_images  # noqa: E402
from volume_images import PER_HOST, Image, Kind, Probes  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
GIB = 2**30
PLACEHOLDER = "${AURORA_VOLUMES_DIR:-./volumes}"

REG = stat.S_IFREG | 0o644
DIR = stat.S_IFDIR | 0o755
LNK = stat.S_IFLNK | 0o777

LITERAL_VARIABLES = (
    "AURORA_VOLUMES_DIR",
    "AURORA_VOLUME_IMG_DIR",
    "AURORA_BUILD_IMG",
    "AURORA_STATE_SIZE",
    "AURORA_DIODE_SIZE",
    "AURORA_PUMP_SIZE",
    "AURORA_VIDEO_SIZE",
    "AURORA_BUILD_SIZE",
    "AURORA_TELEMETRY_SIZE",
    "AURORA_TRANSCRIPTS_SIZE",
    "AURORA_LLM_CONSOLE_SIZE",
    "AURORA_LLM_SOCK_SIZE",
    "AURORA_STAGE_STATE_SIZE",
    "AURORA_VOLUME_WARN_PERCENT",
)

SYNTHETIC = Kind(
    "poll", "16M", "AURORA_POLL_SIZE", PER_HOST, True, False, (("agent", "/poll{n}", False),)
)


def _env_file(tmp_path: Path, text: str = "") -> Path:
    path = tmp_path / "volumes.env"
    path.write_text(text, encoding="utf-8")
    return path


def _plan(tmp_path: Path, count: int = 1, text: str = "", environ: dict | None = None):
    return volume_images.plan(count, _env_file(tmp_path, text), {} if environ is None else environ)


def _by_name(images):
    return {image.name: image for image in images}


def _st(mode: int, *, size: int = 0, blocks: int | None = None, uid=0, gid=0, dev=1):
    return SimpleNamespace(
        st_mode=mode,
        st_size=size,
        st_blocks=-(-size // 512) if blocks is None else blocks,
        st_uid=uid,
        st_gid=gid,
        st_dev=dev,
    )


def _vfs(*, fsid=1, frsize=4096, blocks=0, bfree=None, bavail=None, files=1000, ffree=1000):
    bfree = blocks if bfree is None else bfree
    return SimpleNamespace(
        f_fsid=fsid,
        f_frsize=frsize,
        f_blocks=blocks,
        f_bfree=bfree,
        f_bavail=bfree if bavail is None else bavail,
        f_files=files,
        f_ffree=ffree,
    )


def _canonical(path: Path) -> str:
    return os.path.join(os.path.realpath(path.parent), path.name)


class World:
    """An injected host: lstat entries, mountinfo, loop backing files and statvfs."""

    def __init__(self, repo: Path) -> None:
        self.repo = repo
        self.entries: dict[Path, SimpleNamespace] = {repo: _st(DIR, dev=1)}
        self.mounts: list[str] = []
        self.backing: dict[str, str] = {}
        self.vfs: dict[Path, SimpleNamespace] = {}
        self.lstat_calls: list[Path] = []
        self.statvfs_calls: list[Path] = []

    def _lstat(self, path):
        self.lstat_calls.append(Path(path))
        return self.entries.get(Path(path))

    def _statvfs(self, path):
        self.statvfs_calls.append(Path(path))
        return self.vfs[Path(path)]

    def probes(self) -> Probes:
        return Probes(
            lstat=self._lstat,
            statvfs=self._statvfs,
            mountinfo=lambda: "".join(self.mounts),
            backing_file=self.backing.get,
        )

    def healthy(self, image: Image, loop: int, used: int = 10, inodes: int = 1) -> None:
        self.entries[image.img] = _st(REG, size=image.size_bytes)
        self.entries[image.mnt] = _st(DIR, dev=100 + loop)
        self.entries[image.data] = _st(DIR, uid=65532, gid=65532, dev=100 + loop)
        self.mounts.append(
            f"{40 + loop} 1 7:{loop} / {_canonical(image.mnt)} rw,nosuid,nodev shared:1 "
            f"- ext4 /dev/loop{loop} rw\n"
        )
        self.backing[f"loop{loop}"] = _canonical(image.img)
        self.vfs[image.mnt] = _vfs(blocks=100, bfree=100 - used, files=100, ffree=100 - inodes)


def _image(tmp_path: Path, name: str = "state") -> Image:
    volumes = tmp_path / "volumes"
    return Image(
        name, name, "1G", GIB, volumes / f"{name}.img", volumes / name, volumes / name / "data"
    )


def _check_one(tmp_path: Path, mutate=None, warn: int = 80):
    world = World(tmp_path / "repo")
    image = _image(tmp_path)
    world.healthy(image, 3)
    if mutate is not None:
        mutate(world, image)
    return world, volume_images.check_image(image, world.probes(), warn, world.repo)


def _failures(result) -> list[str]:
    return [verdict.text for verdict in result.verdicts if not verdict.ok]


# names and the table


def test_eleven_images_at_one_host_and_twenty_six_at_four() -> None:
    assert len(volume_images.names(1)) == 11
    assert len(volume_images.names(4)) == 26


def test_names_are_listed_kind_by_kind_with_host_suffixes() -> None:
    assert volume_images.names(2) == [
        "state",
        "diode",
        "pump",
        "video",
        "build",
        "sense_console",
        "telemetry",
        "telemetry_2",
        "transcripts",
        "transcripts_2",
        "llm_console",
        "llm_console_2",
        "llm_sock",
        "llm_sock_2",
        "stage_state",
        "stage_state_2",
    ]


def test_the_table_holds_the_bounded_volume_figures() -> None:
    table = {
        kind.name: (kind.default_size, kind.size_variable, kind.scope, kind.agent_writable)
        for kind in volume_images.KINDS
    }

    assert table == {
        "state": ("4G", "AURORA_STATE_SIZE", "shared", True),
        "diode": ("4G", "AURORA_DIODE_SIZE", "shared", True),
        "pump": ("1G", "AURORA_PUMP_SIZE", "shared", True),
        "video": ("4G", "AURORA_VIDEO_SIZE", "shared", True),
        "build": ("10G", "AURORA_BUILD_SIZE", "shared", True),
        "sense_console": ("64M", "AURORA_SENSE_CONSOLE_SIZE", "shared", True),
        "telemetry": ("12G", "AURORA_TELEMETRY_SIZE", "per_host", True),
        "transcripts": ("32G", "AURORA_TRANSCRIPTS_SIZE", "per_host", False),
        "llm_console": ("64M", "AURORA_LLM_CONSOLE_SIZE", "per_host", True),
        "llm_sock": ("64M", "AURORA_LLM_SOCK_SIZE", "per_host", False),
        "stage_state": ("256M", "AURORA_STAGE_STATE_SIZE", "per_host", False),
    }
    assert all(kind.in_base for kind in volume_images.KINDS)
    assert volume_images.kind("build").default_size == "10G"


def _gib(size_bytes: int) -> str:
    """A GiB figure as the docs write it, with no trailing zeros."""
    return f"{size_bytes / GIB:.4f}".rstrip("0").rstrip(".")


def test_the_documented_image_totals_match_the_manifest() -> None:
    def total(scope: str) -> int:
        return sum(
            volume_images.parse_size(kind.default_size)
            for kind in volume_images.KINDS
            if kind.scope == scope
        )

    shared, per_host = total("shared"), total(PER_HOST)
    one, four = _gib(shared + per_host), _gib(shared + 4 * per_host)
    env = (ROOT / ".env.example").read_text(encoding="utf-8")
    comments = " ".join(line[1:].strip() for line in env.splitlines() if line.startswith("#"))
    readme = " ".join((ROOT / "README.md").read_text(encoding="utf-8").split())

    assert (
        f"images are {_gib(shared)}G in all; each host adds {_gib(per_host)}G, so the total is"
        f" {one}G at one host and {four}G at four."
    ) in comments
    assert f"the defaults total {one} GiB at one host and {four} GiB at four" in readme


def test_names_reads_no_file(monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    def refuse(*args, **kwargs):
        raise AssertionError("names read a file")

    monkeypatch.setattr(volume_images, "env_value", refuse)
    monkeypatch.setattr(volume_images, "source_path", refuse)
    monkeypatch.setattr(builtins, "open", refuse)
    monkeypatch.setattr(io, "open", refuse)
    monkeypatch.setattr(pathlib.Path, "read_text", refuse)
    monkeypatch.setattr(pathlib.Path, "is_file", refuse)

    assert len(volume_images.names(3)) == 21
    assert volume_images.main(["names", "--hosts", "4"]) == 0
    assert capsys.readouterr().out.split() == volume_images.names(4)


def test_names_requires_a_host_count() -> None:
    with pytest.raises(SystemExit):
        volume_images.main(["names"])
    with pytest.raises(ValueError):
        volume_images.names(0)


def test_the_manifest_does_not_import_the_compose_generator_at_module_level() -> None:
    tree = ast.parse((ROOT / "scripts" / "volume_images.py").read_text(encoding="utf-8"))
    imported = set()
    for node in tree.body:
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            imported.add(node.module)

    assert "build_compose" not in imported


# mounts_for


def test_host_one_mounts_match_the_base_services() -> None:
    def source(name: str) -> str:
        return f"{PLACEHOLDER}/{name}/data"

    assert volume_images.mounts_for("agent", 1, 1) == [
        (source("state"), "/state", False),
        (source("diode"), "/diode", False),
        (source("pump"), "/pump", False),
        (source("video"), "/video", False),
        (source("build"), "/build", False),
        (source("sense_console"), "/sense-console", False),
        (source("telemetry"), "/telemetry", False),
        (source("llm_console"), "/llm/console", False),
        (source("llm_sock"), "/llm/sock", True),
    ]
    assert volume_images.mounts_for("recorder", 1, 1) == [
        (source("transcripts"), "/transcripts", False),
        (source("llm_console"), "/llm/console", True),
        (source("llm_sock"), "/llm/sock", False),
    ]
    assert volume_images.mounts_for("diode", 1, 1) == [(source("diode"), "/diode", False)]
    assert volume_images.mounts_for("video", 1, 1) == [(source("video"), "/video", False)]
    assert volume_images.mounts_for("sense", 1, 1) == [
        (source("sense_console"), "/sense-console", True)
    ]
    assert volume_images.mounts_for("viewer", 1, 1) == [
        (source("transcripts"), "/transcripts", True)
    ]
    assert volume_images.mounts_for("stage", 1, 1) == [
        (source("diode"), "/diode", True),
        (source("telemetry"), "/telemetry", True),
        (source("transcripts"), "/transcripts", True),
        (source("stage_state"), "/stage-state", False),
    ]
    assert volume_images.mounts_for("stage_console", 1, 1) == [
        (source("diode"), "/diode", True),
        (source("telemetry"), "/telemetry", True),
        (source("transcripts"), "/transcripts", True),
    ]
    assert volume_images.mounts_for("agent", 1) == volume_images.mounts_for("agent", 1, 1)


def test_further_hosts_mount_their_own_images_and_the_shared_ones() -> None:
    def source(name: str) -> str:
        return f"{PLACEHOLDER}/{name}/data"

    assert volume_images.mounts_for("agent", 2, 4) == [
        (source("telemetry_2"), "/telemetry2", False),
        (source("llm_console_2"), "/llm/console2", False),
        (source("llm_sock_2"), "/llm/sock2", True),
    ]
    assert volume_images.mounts_for("stage", 3, 4) == [
        (source("diode"), "/diode", True),
        (source("telemetry_3"), "/telemetry", True),
        (source("transcripts_3"), "/transcripts", True),
        (source("stage_state_3"), "/stage-state", False),
    ]
    assert volume_images.mounts_for("recorder", 4, 4) == [
        (source("transcripts_4"), "/transcripts", False),
        (source("llm_console_4"), "/llm/console", True),
        (source("llm_sock_4"), "/llm/sock", False),
    ]


def test_mounts_for_emits_placeholders_not_resolved_paths(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AURORA_VOLUMES_DIR", "/elsewhere/volumes")
    roles = ("agent", "recorder", "diode", "video", "viewer", "stage", "stage_console")
    entries = [
        entry for role in roles for n in (1, 2, 4) for entry in volume_images.mounts_for(role, n, 4)
    ]

    assert entries
    for source, _target, _read_only in entries:
        assert source.startswith(PLACEHOLDER + "/")
        assert source.endswith("/data")
        assert str(ROOT) not in source
        assert "/elsewhere" not in source


def test_mounts_for_refuses_a_host_outside_the_count() -> None:
    for n, count in ((0, 1), (3, 2)):
        with pytest.raises(ValueError):
            volume_images.mounts_for("agent", n, count)


# settings


def test_the_env_file_applies_when_the_environment_lacks_the_variable(tmp_path: Path) -> None:
    images = _by_name(_plan(tmp_path, text="AURORA_STATE_SIZE=2G\n"))

    assert images["state"].size == "2G"
    assert images["state"].size_bytes == 2 * GIB


def test_the_environment_wins_over_the_env_file(tmp_path: Path) -> None:
    images = _by_name(
        _plan(tmp_path, text="AURORA_STATE_SIZE=2G\n", environ={"AURORA_STATE_SIZE": "3G"})
    )

    assert images["state"].size == "3G"


def test_an_empty_environment_value_wins_and_means_the_default(tmp_path: Path) -> None:
    images = _by_name(
        _plan(
            tmp_path,
            text="AURORA_STATE_SIZE=2G\nAURORA_VOLUMES_DIR=/srv/other\n",
            environ={"AURORA_STATE_SIZE": "", "AURORA_VOLUMES_DIR": ""},
        )
    )

    assert images["state"].size == "4G"
    assert images["state"].mnt == ROOT / "volumes" / "state"


def test_an_empty_file_value_means_the_default(tmp_path: Path) -> None:
    images = _by_name(_plan(tmp_path, text="AURORA_STATE_SIZE=\nAURORA_VOLUMES_DIR=''\n"))

    assert images["state"].size == "4G"
    assert images["state"].mnt == ROOT / "volumes" / "state"


@pytest.mark.parametrize("variable", LITERAL_VARIABLES)
@pytest.mark.parametrize("origin", ["environment", "file"])
def test_a_value_containing_a_dollar_is_refused(tmp_path: Path, variable: str, origin: str) -> None:
    value = "${BASE}/x"
    environ = {variable: value} if origin == "environment" else {}
    source = _env_file(tmp_path, f"{variable}={value}\n" if origin == "file" else "")

    if variable == "AURORA_VOLUME_WARN_PERCENT":
        resolve = volume_images.warn_percent
    else:
        resolve = functools.partial(volume_images.plan, 1)

    with pytest.raises(SystemExit, match=variable):
        resolve(source, environ)


def test_relative_directories_resolve_against_the_repository_root(tmp_path: Path) -> None:
    images = _by_name(
        _plan(
            tmp_path,
            environ={
                "AURORA_VOLUMES_DIR": "mounts/here",
                "AURORA_VOLUME_IMG_DIR": "./images/../imgs",
                "AURORA_BUILD_IMG": "elsewhere/b.img",
            },
        )
    )

    assert images["state"].mnt == ROOT / "mounts" / "here" / "state"
    assert images["state"].data == ROOT / "mounts" / "here" / "state" / "data"
    assert images["state"].img == ROOT / "imgs" / "state.img"
    assert images["build"].img == ROOT / "elsewhere" / "b.img"
    assert images["build"].mnt == ROOT / "mounts" / "here" / "build"


def test_the_defaults_place_images_and_mount_points_under_volumes(tmp_path: Path) -> None:
    images = _by_name(_plan(tmp_path, count=2))

    assert images["transcripts_2"].img == ROOT / "volumes" / "transcripts_2.img"
    assert images["transcripts_2"].mnt == ROOT / "volumes" / "transcripts_2"
    assert images["build"].img == ROOT / "volumes" / "build.img"
    assert volume_images.volumes_root(_env_file(tmp_path), {}) == ROOT / "volumes"


def test_absolute_directories_are_kept(tmp_path: Path) -> None:
    images = _by_name(
        _plan(tmp_path, environ={"AURORA_VOLUMES_DIR": "/srv/v", "AURORA_VOLUME_IMG_DIR": "/srv/i"})
    )

    assert images["pump"].mnt == Path("/srv/v/pump")
    assert images["pump"].img == Path("/srv/i/pump.img")
    assert images["build"].img == Path("/srv/i/build.img")


@pytest.mark.parametrize(
    "variable", ["AURORA_VOLUMES_DIR", "AURORA_VOLUME_IMG_DIR", "AURORA_BUILD_IMG"]
)
@pytest.mark.parametrize("value", ["/srv/my volumes", "/srv/tab\there", "with space"])
def test_a_path_containing_whitespace_is_refused(tmp_path: Path, variable: str, value: str) -> None:
    with pytest.raises(SystemExit, match=variable):
        _plan(tmp_path, environ={variable: value})


@pytest.mark.parametrize(
    "variable", ["AURORA_VOLUMES_DIR", "AURORA_VOLUME_IMG_DIR", "AURORA_BUILD_IMG"]
)
@pytest.mark.parametrize(
    "value", ["/srv/it's", "/srv/a;b", "/srv/a&b", "/srv/a`b", "/srv/a\\b", "/srv/\u00e9"]
)
def test_a_path_with_a_shell_significant_character_is_refused(
    tmp_path: Path, variable: str, value: str
) -> None:
    with pytest.raises(SystemExit, match=variable):
        _plan(tmp_path, environ={variable: value})


def test_a_path_of_allowed_characters_is_kept(tmp_path: Path) -> None:
    images = _by_name(_plan(tmp_path, environ={"AURORA_VOLUMES_DIR": "/srv/v+1_2.x-y"}))

    assert images["pump"].mnt == Path("/srv/v+1_2.x-y/pump")


def test_a_build_image_aliasing_the_state_image_is_refused(tmp_path: Path) -> None:
    environ = {"AURORA_VOLUME_IMG_DIR": "/srv/i", "AURORA_BUILD_IMG": "/srv/i/state.img"}

    with pytest.raises(SystemExit, match="state and build resolve to the same image path"):
        _plan(tmp_path, environ=environ)


def test_an_image_alias_through_a_symlinked_directory_is_refused(tmp_path: Path) -> None:
    real = tmp_path / "real"
    real.mkdir()
    (tmp_path / "link").symlink_to(real)
    environ = {
        "AURORA_VOLUME_IMG_DIR": str(real),
        "AURORA_BUILD_IMG": str(tmp_path / "link" / "state.img"),
    }

    with pytest.raises(SystemExit, match="same image path"):
        _plan(tmp_path, environ=environ)


def test_fstab_refuses_an_image_alias_through_a_symlinked_leaf(tmp_path: Path) -> None:
    images = tmp_path / "images"
    images.mkdir()
    (images / "state.img").touch()
    (images / "build.img").symlink_to("state.img")
    environ = {
        "AURORA_VOLUME_IMG_DIR": str(images),
        "AURORA_BUILD_IMG": str(images / "build.img"),
    }

    with pytest.raises(SystemExit, match="state and build resolve to the same image path"):
        volume_images.main(["fstab", "--hosts", "1"], source=_env_file(tmp_path), environ=environ)


def test_fstab_refuses_a_mount_alias_through_a_symlinked_leaf(tmp_path: Path) -> None:
    volumes = tmp_path / "volumes"
    volumes.mkdir()
    (volumes / "state").mkdir()
    (volumes / "build").symlink_to("state", target_is_directory=True)

    with pytest.raises(SystemExit, match="state and build resolve to the same mount point"):
        volume_images.main(
            ["fstab", "--hosts", "1"],
            source=_env_file(tmp_path),
            environ={"AURORA_VOLUMES_DIR": str(volumes)},
        )


def test_two_images_on_one_mount_point_are_refused(tmp_path: Path) -> None:
    first, second = _image(tmp_path, "state"), _image(tmp_path, "pump")
    second = second._replace(mnt=first.mnt, data=first.data)

    with pytest.raises(SystemExit, match="state and pump resolve to the same mount point"):
        volume_images._refuse_aliases([first, second])


def test_every_subcommand_built_on_plan_refuses_an_alias(tmp_path: Path, capsys) -> None:
    environ = {
        "AURORA_BUILD_IMG": str(tmp_path / "i" / "state.img"),
        "AURORA_VOLUME_IMG_DIR": str(tmp_path / "i"),
    }
    for command in ("list", "fstab", "plan", "check"):
        with pytest.raises(SystemExit, match="same image path"):
            volume_images.main(
                [command, "--hosts", "1"], source=_env_file(tmp_path), environ=environ
            )


def test_check_fails_two_mounted_images_sharing_one_backing_file(tmp_path: Path) -> None:
    world = World(tmp_path / "repo")
    first, second = _image(tmp_path, "state"), _image(tmp_path, "pump")
    world.healthy(first, 3)
    world.healthy(second, 4)
    world.backing["loop4"] = world.backing["loop3"]

    results = volume_images.check([first, second], world.probes(), 80, world.repo)

    assert [result.ready for result in results] == [False, False]
    assert any("backing file" in failure and "pump" in failure for failure in _failures(results[0]))
    assert any(
        "backing file" in failure and "state" in failure for failure in _failures(results[1])
    )


@pytest.mark.parametrize(
    "text, expected",
    [
        ("1K", 2**10),
        ("5000M", 5000 * 2**20),
        ("10G", 10 * GIB),
        ("2T", 2 * 2**40),
        ("08M", 8 * 2**20),
    ],
)
def test_parse_size_reads_iec_units(text: str, expected: int) -> None:
    assert volume_images.parse_size(text) == expected


@pytest.mark.parametrize(
    "text", ["10GB", "1.5G", "10", "10g", "G", "", " 10G", "10G ", "10GiB", "0G", "-1G", "1e3M"]
)
def test_parse_size_refuses_anything_else(text: str) -> None:
    with pytest.raises(ValueError):
        volume_images.parse_size(text)


def test_an_unparseable_size_is_refused_naming_its_variable(tmp_path: Path) -> None:
    with pytest.raises(SystemExit, match="AURORA_TRANSCRIPTS_SIZE"):
        _plan(tmp_path, environ={"AURORA_TRANSCRIPTS_SIZE": "32GB"})


def test_the_warn_percentage_defaults_to_80_and_is_validated(tmp_path: Path) -> None:
    source = _env_file(tmp_path)

    assert volume_images.warn_percent(source, {}) == 80
    assert volume_images.warn_percent(source, {"AURORA_VOLUME_WARN_PERCENT": "70"}) == 70
    for bad in ("abc", "0", "101", "7.5"):
        with pytest.raises(SystemExit, match="AURORA_VOLUME_WARN_PERCENT"):
            volume_images.warn_percent(source, {"AURORA_VOLUME_WARN_PERCENT": bad})


# subcommands


def test_list_prints_name_size_image_and_mount_point(tmp_path: Path, capsys) -> None:
    source = _env_file(tmp_path, "AURORA_VOLUMES_DIR=/srv/v\nAURORA_VOLUME_IMG_DIR=/srv/i\n")

    assert volume_images.main(["list", "--hosts", "1"], source=source, environ={}) == 0

    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 11
    assert lines[0] == "state 4G /srv/i/state.img /srv/v/state"
    assert "build 10G /srv/i/build.img /srv/v/build" in lines


def test_list_reads_the_host_count_from_the_env_file_by_default(tmp_path: Path, capsys) -> None:
    source = _env_file(tmp_path, "AURORA_HOSTS=2\n")

    assert volume_images.main(["list"], source=source, environ={}) == 0

    assert len(capsys.readouterr().out.splitlines()) == 16


def test_root_prints_the_resolved_volumes_directory(tmp_path: Path, capsys) -> None:
    source = _env_file(tmp_path, "AURORA_VOLUMES_DIR=relative/v\n")

    assert volume_images.main(["root"], source=source, environ={}) == 0

    assert capsys.readouterr().out.strip() == str(ROOT / "relative" / "v")


def test_fstab_lines_carry_absolute_paths_and_the_mount_options(tmp_path: Path, capsys) -> None:
    source = _env_file(tmp_path, "AURORA_VOLUMES_DIR=v\nAURORA_VOLUME_IMG_DIR=/srv/i\n")

    assert volume_images.main(["fstab", "--hosts", "2"], source=source, environ={}) == 0

    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 16
    assert (
        lines[0]
        == f"/srv/i/state.img {ROOT}/v/state ext4 loop,nofail,nosuid,nodev,X-fstrim.notrim 0 2"
    )
    for line in lines:
        img, mnt, fstype, options, dump, passno = line.split(" ")
        assert img.startswith("/") and mnt.startswith("/")
        assert (fstype, options, dump, passno) == (
            "ext4",
            "loop,nofail,nosuid,nodev,X-fstrim.notrim",
            "0",
            "2",
        )


@pytest.mark.parametrize("origin", ["environment", "file"])
def test_a_set_build_dir_prints_a_warning(tmp_path: Path, capsys, origin: str) -> None:
    text = "AURORA_VOLUMES_DIR=/srv/v\n"
    environ = {}
    if origin == "file":
        text += "AURORA_BUILD_DIR=./volumes/build\n"
    else:
        environ["AURORA_BUILD_DIR"] = "/old/build"
    world = World(tmp_path / "repo")
    world.vfs[Path("/")] = _vfs(blocks=10**9)

    volume_images.main(
        ["plan", "--hosts", "1"],
        source=_env_file(tmp_path, text),
        environ=environ,
        probes=world.probes(),
    )

    err = capsys.readouterr().err
    assert "AURORA_BUILD_DIR is set and no longer read" in err
    assert "/build binds /srv/v/build/data" in err


def test_no_warning_without_a_build_dir(tmp_path: Path, capsys) -> None:
    world = World(tmp_path / "repo")
    world.vfs[Path("/")] = _vfs(blocks=10**9)

    volume_images.main(
        ["plan", "--hosts", "1"],
        source=_env_file(tmp_path, "AURORA_VOLUMES_DIR=/srv/v\n"),
        environ={},
        probes=world.probes(),
    )

    assert "AURORA_BUILD_DIR" not in capsys.readouterr().err


# plan


def _single_kind(monkeypatch: pytest.MonkeyPatch, size: str = "8G") -> None:
    monkeypatch.setattr(
        volume_images,
        "KINDS",
        (
            Kind(
                "solo", size, "AURORA_SOLO_SIZE", "shared", True, True, (("agent", "/solo", False),)
            ),
        ),
    )


def _plan_world(tmp_path: Path, total_gib: int, free_gib: float):
    world = World(tmp_path / "repo")
    world.entries[tmp_path] = _st(DIR)
    world.vfs[tmp_path] = _vfs(blocks=total_gib * GIB // 4096, bavail=int(free_gib * GIB) // 4096)
    return world


def _solo_plan(tmp_path: Path):
    return volume_images.plan(
        1,
        _env_file(tmp_path),
        {"AURORA_VOLUMES_DIR": str(tmp_path / "v"), "AURORA_VOLUME_IMG_DIR": str(tmp_path / "v")},
    )


def test_plan_admits_new_images_that_leave_a_tenth_free(tmp_path, monkeypatch) -> None:
    _single_kind(monkeypatch)
    world = _plan_world(tmp_path, total_gib=100, free_gib=18)

    lines, ok = volume_images.plan_report(_solo_plan(tmp_path), world.probes())

    assert ok, lines
    assert any("solo 8G new, 8.0 GiB to allocate" in line for line in lines)
    assert world.statvfs_calls == [tmp_path]


def test_plan_refuses_new_images_that_would_leave_under_a_tenth_free(tmp_path, monkeypatch) -> None:
    _single_kind(monkeypatch)
    world = _plan_world(tmp_path, total_gib=100, free_gib=17.9)

    lines, ok = volume_images.plan_report(_solo_plan(tmp_path), world.probes())

    assert not ok
    assert any(line.startswith("refused:") for line in lines)


def test_plan_counts_the_unallocated_part_of_a_sparse_image(tmp_path, monkeypatch) -> None:
    _single_kind(monkeypatch)
    image = _solo_plan(tmp_path)[0]
    world = _plan_world(tmp_path, total_gib=100, free_gib=15)
    world.entries[image.img.parent] = _st(DIR)
    world.vfs[image.img.parent] = world.vfs[tmp_path]
    world.entries[image.img] = _st(REG, size=8 * GIB, blocks=2 * GIB // 512)

    lines, ok = volume_images.plan_report([image], world.probes())

    assert not ok
    assert any("solo 8G exists, 6.0 GiB to allocate" in line for line in lines)

    world.entries[image.img] = _st(REG, size=8 * GIB)
    lines, ok = volume_images.plan_report([image], world.probes())
    assert ok, lines
    assert any("solo 8G exists, 0.0 B to allocate" in line for line in lines)


def test_plan_counts_the_growth_a_larger_configured_size_asks_for(tmp_path, monkeypatch) -> None:
    _single_kind(monkeypatch)
    image = _solo_plan(tmp_path)[0]
    world = _plan_world(tmp_path, total_gib=100, free_gib=13)
    world.entries[image.img.parent] = _st(DIR)
    world.vfs[image.img.parent] = world.vfs[tmp_path]
    world.entries[image.img] = _st(REG, size=4 * GIB)

    lines, ok = volume_images.plan_report([image], world.probes())

    assert not ok
    assert any("solo 8G exists, 4.0 GiB to allocate" in line for line in lines)


def test_plan_refuses_an_image_path_that_is_not_a_regular_file(tmp_path, monkeypatch) -> None:
    _single_kind(monkeypatch)
    image = _solo_plan(tmp_path)[0]
    world = _plan_world(tmp_path, total_gib=100, free_gib=90)
    world.entries[image.img] = _st(LNK)

    lines, ok = volume_images.plan_report([image], world.probes())

    assert not ok
    assert any("is not a regular file" in line for line in lines)


def test_plan_checks_each_filesystem_against_its_own_images(tmp_path, monkeypatch) -> None:
    _single_kind(monkeypatch)
    images = volume_images.plan(
        1,
        _env_file(tmp_path),
        {
            "AURORA_VOLUMES_DIR": str(tmp_path / "v"),
            "AURORA_VOLUME_IMG_DIR": str(tmp_path / "a"),
        },
    )
    other = images[0]._replace(name="other", img=tmp_path / "b" / "other.img")
    world = World(tmp_path / "repo")
    for directory, fsid, free in (("a", 1, 50), ("b", 2, 5)):
        world.entries[tmp_path / directory] = _st(DIR)
        world.vfs[tmp_path / directory] = _vfs(
            fsid=fsid, blocks=100 * GIB // 4096, bavail=free * GIB // 4096
        )

    lines, ok = volume_images.plan_report([images[0], other], world.probes())

    assert not ok
    refusals = [line for line in lines if line.startswith("refused:")]
    assert len(refusals) == 1
    assert str(tmp_path / "b") in refusals[0]


def test_plan_subcommand_exits_1_when_refused(tmp_path, monkeypatch, capsys) -> None:
    _single_kind(monkeypatch)
    world = _plan_world(tmp_path, total_gib=100, free_gib=10)
    environ = {
        "AURORA_VOLUMES_DIR": str(tmp_path / "v"),
        "AURORA_VOLUME_IMG_DIR": str(tmp_path / "v"),
    }

    status = volume_images.main(
        ["plan", "--hosts", "1"], source=_env_file(tmp_path), environ=environ, probes=world.probes()
    )

    assert status == 1
    assert "refused:" in capsys.readouterr().out


# check


def test_a_healthy_image_is_ready(tmp_path: Path) -> None:
    _world, result = _check_one(tmp_path)

    assert result.ready, _failures(result)
    assert result.fill == [("used", 10, ""), ("inodes", 1, "")]


def _unmounted(world, image):
    world.mounts.clear()


def _wrong_backing(world, image):
    world.backing["loop3"] = "/somewhere/else.img"


def _shared_device(world, image):
    world.entries[image.mnt].st_dev = world.entries[world.repo].st_dev


def _not_loop(world, image):
    world.mounts[0] = world.mounts[0].replace("/dev/loop3", "/dev/nvme0n1p3")


def _not_ext4(world, image):
    world.mounts[0] = world.mounts[0].replace(" - ext4 ", " - xfs ")


def _sparse(world, image):
    world.entries[image.img].st_blocks = 8


def _root_owner(world, image):
    world.entries[image.mnt].st_uid = 65532


def _root_group(world, image):
    world.entries[image.mnt].st_gid = 65532


def _root_group_writable(world, image):
    world.entries[image.mnt].st_mode = stat.S_IFDIR | 0o775


def _root_other_writable(world, image):
    world.entries[image.mnt].st_mode = stat.S_IFDIR | 0o757


def _data_missing(world, image):
    del world.entries[image.data]


def _data_misowned(world, image):
    world.entries[image.data].st_uid = 1234


def _data_wrong_group(world, image):
    world.entries[image.data].st_gid = 0


def _data_wrong_mode(world, image):
    world.entries[image.data].st_mode = stat.S_IFDIR | 0o700


def _data_a_file(world, image):
    world.entries[image.data] = _st(REG, uid=65532, gid=65532)


def _image_missing(world, image):
    del world.entries[image.img]


def _image_symlink(world, image):
    world.entries[image.img] = _st(LNK)


@pytest.mark.parametrize(
    "mutate, expected",
    [
        (_unmounted, "image is not mounted"),
        (_wrong_backing, "is backed by /somewhere/else.img"),
        (_shared_device, "shares the repository's device"),
        (_not_loop, "mounted filesystem is ext4 on /dev/nvme0n1p3"),
        (_not_ext4, "mounted filesystem is xfs"),
        (_sparse, "image is sparse"),
        (_root_owner, "image root is 65532:0"),
        (_root_group, "image root is 0:65532"),
        (_root_group_writable, "mode 0775"),
        (_root_other_writable, "mode 0757"),
        (_data_missing, "data/ is missing"),
        (_data_misowned, "data/ is a directory 1234:65532"),
        (_data_wrong_group, "data/ is a directory 65532:0"),
        (_data_wrong_mode, "mode 0700"),
        (_data_a_file, "data/ is a regular file"),
        (_image_missing, "is missing"),
        (_image_symlink, "is a symlink"),
    ],
)
def test_check_fails_an_image_that_is_not_ready(tmp_path, mutate, expected) -> None:
    _world, result = _check_one(tmp_path, mutate)

    assert not result.ready
    assert any(expected in failure for failure in _failures(result)), _failures(result)


def test_check_reports_a_symlinked_mount_point_without_following_it(tmp_path: Path) -> None:
    def symlinked(world, image):
        world.entries[image.mnt] = _st(LNK)

    world, result = _check_one(tmp_path, symlinked)
    image = result.image

    assert not result.ready
    assert any("is a symlink" in failure for failure in _failures(result))
    assert world.statvfs_calls == []
    assert image.data not in world.lstat_calls


def test_check_reports_a_symlinked_data_directory_without_following_it(tmp_path: Path) -> None:
    def symlinked(world, image):
        world.entries[image.data] = _st(LNK)

    _world, result = _check_one(tmp_path, symlinked)

    assert not result.ready
    assert "data/ is a symlink" in _failures(result)


def test_check_with_the_host_probes_refuses_real_symlinks(tmp_path: Path) -> None:
    target = tmp_path / "target"
    (target / "data").mkdir(parents=True)
    volumes = tmp_path / "volumes"
    volumes.mkdir()
    image = _image(tmp_path)
    image.img.write_bytes(b"")
    image.mnt.symlink_to(target)

    result = volume_images.check_image(image, Probes(), 80)

    assert not result.ready
    assert any("is a symlink" in failure for failure in _failures(result))

    image.mnt.unlink()
    image.mnt.mkdir()
    image.data.symlink_to(target / "data")
    result = volume_images.check_image(image, Probes(), 80)
    assert not result.ready
    assert "image is not mounted" in _failures(result)
    assert image.data.is_symlink()


@pytest.mark.parametrize(
    "used, level", [(79, ""), (80, "WARN"), (94, "WARN"), (95, "CRITICAL"), (100, "CRITICAL")]
)
def test_fill_levels_warn_at_80_and_turn_critical_at_95(tmp_path, used, level) -> None:
    def fill(world, image):
        world.vfs[image.mnt] = _vfs(blocks=100, bfree=100 - used, files=100, ffree=100 - used)

    _world, result = _check_one(tmp_path, fill)

    assert result.ready
    assert result.fill == [("used", used, level), ("inodes", used, level)]


def test_the_warn_percentage_moves_the_warning_but_not_critical(tmp_path) -> None:
    def fill(world, image):
        world.vfs[image.mnt] = _vfs(blocks=100, bfree=25, files=100, ffree=100)

    _world, result = _check_one(tmp_path, fill, warn=70)
    assert result.fill[0] == ("used", 75, "WARN")

    _world, result = _check_one(tmp_path, fill, warn=99)
    assert result.fill[0] == ("used", 75, "")
    assert volume_images.fill_level(96, 99) == "CRITICAL"


def test_check_subcommand_reads_the_warn_percentage_and_exits_on_readiness(
    tmp_path, monkeypatch, capsys
) -> None:
    _single_kind(monkeypatch)
    environ = {
        "AURORA_VOLUMES_DIR": str(tmp_path / "v"),
        "AURORA_VOLUME_IMG_DIR": str(tmp_path / "v"),
        "AURORA_VOLUME_WARN_PERCENT": "60",
    }
    source = _env_file(tmp_path)
    image = volume_images.plan(1, source, environ)[0]
    world = World(volume_images.REPO_ROOT)
    world.healthy(image, 5, used=65)

    status = volume_images.main(
        ["check", "--hosts", "1"], source=source, environ=environ, probes=world.probes()
    )

    out = capsys.readouterr().out
    assert status == 0, out
    assert "used 65% WARN" in out
    assert "check: 1 image(s) ready" in out

    del world.entries[image.data]
    status = volume_images.main(
        ["check", "--hosts", "1"], source=source, environ=environ, probes=world.probes()
    )
    out = capsys.readouterr().out
    assert status == 1
    assert "FAIL  data/ is missing" in out
    assert "check: 1 of 1 image(s) not ready" in out


def test_mountinfo_parsing_unescapes_and_keeps_the_topmost_mount() -> None:
    text = (
        "36 1 8:3 / /srv/a\\040b rw - ext4 /dev/sda3 rw\n"
        "37 36 7:1 / /srv/a\\040b rw shared:2 master:1 - ext4 /dev/loop1 rw\n"
        "malformed line\n"
    )

    assert volume_images.mounts_by_point(text) == {"/srv/a b": ("ext4", "/dev/loop1")}


# data-driven


def test_a_kind_added_to_the_table_reaches_every_subcommand(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.setattr(volume_images, "KINDS", volume_images.KINDS + (SYNTHETIC,))
    environ = {
        "AURORA_VOLUMES_DIR": str(tmp_path / "v"),
        "AURORA_VOLUME_IMG_DIR": str(tmp_path / "v"),
    }
    source = _env_file(tmp_path)
    world = World(volume_images.REPO_ROOT)
    world.entries[tmp_path] = _st(DIR)
    world.vfs[tmp_path] = _vfs(blocks=10**9)

    assert volume_images.names(2)[-2:] == ["poll", "poll_2"]
    assert (f"{PLACEHOLDER}/poll_2/data", "/poll2", False) in volume_images.mounts_for(
        "agent", 2, 2
    )

    outputs = {}
    for command in ("list", "names", "fstab", "plan", "check"):
        volume_images.main(
            [command, "--hosts", "2"], source=source, environ=environ, probes=world.probes()
        )
        outputs[command] = capsys.readouterr().out

    poll_2 = tmp_path / "v" / "poll_2"
    assert f"poll_2 16M {poll_2}.img {poll_2}" in outputs["list"]
    assert "poll_2" in outputs["names"].split()
    assert (
        f"{poll_2}.img {poll_2} ext4 loop,nofail,nosuid,nodev,X-fstrim.notrim 0 2"
        in outputs["fstab"]
    )
    assert f"poll_2 16M new, 16.0 MiB to allocate: {poll_2}.img" in outputs["plan"]
    assert "poll_2: not ready" in outputs["check"]
    assert len(volume_images.plan(2, source, environ)) == 18


# ignore files and image allow-list


def test_volumes_stays_out_of_git_and_the_image_build_context() -> None:
    gitignore = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    dockerignore = (ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()

    assert "volumes/" in gitignore
    assert "volumes" in dockerignore


def test_no_image_copies_the_host_volume_tooling() -> None:
    for dockerfile in ROOT.glob("Dockerfile*"):
        if dockerfile.name.endswith(".dockerignore"):
            continue
        text = dockerfile.read_text(encoding="utf-8")
        for name in ("volume_images.py", "create_volume_image.sh"):
            assert name not in text, f"{dockerfile.name} names {name}"
        if dockerfile.name != "Dockerfile.public":
            assert "scripts/" not in text, dockerfile.name


def test_sense_console_kind() -> None:
    kind = volume_images.kind("sense_console")

    assert kind == volume_images.Kind(
        "sense_console",
        "64M",
        "AURORA_SENSE_CONSOLE_SIZE",
        "shared",
        True,
        True,
        (("agent", "/sense-console", False), ("sense", "/sense-console", True)),
    )
