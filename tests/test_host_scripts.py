import os
import re
import shutil
import stat
import subprocess
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]


def _read(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


def _stub_bin(tmp_path: Path, owner: int, caller: int) -> tuple[Path, Path]:
    """PATH stubs for stat, id and chown, so no test changes real ownership."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "calls.log"
    stubs = {
        "stat": f"echo {owner}",
        "id": f"echo {caller}",
        "chown": f'echo "chown $*" >> "{log}"',
    }
    for name, body in stubs.items():
        path = bin_dir / name
        path.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
        path.chmod(0o755)
    return bin_dir, log


def _run_sense(directory: Path, bin_dir: Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["sh", str(ROOT / "scripts" / "create_sense_volume.sh")],
        env={
            **os.environ,
            "AURORA_SENSE_DIR": str(directory),
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
        },
        capture_output=True,
        text=True,
    )


def test_sense_script_prints_the_remediation_and_exits_2(tmp_path) -> None:
    directory = tmp_path / "sense"
    directory.mkdir()
    (directory / "frame.jpg").write_text("x", encoding="utf-8")
    bin_dir, log = _stub_bin(tmp_path, owner=1234, caller=1000)

    result = _run_sense(directory, bin_dir)

    assert result.returncode == 2
    output = result.stdout + result.stderr
    assert f"sudo find '{directory}' -mindepth 1 -delete" in output
    assert f"sudo chown -h 65532:65532 '{directory}'" in output
    assert (directory / "frame.jpg").exists()
    assert not log.exists()


def test_sense_script_as_root_empties_then_chowns_the_directory_only(tmp_path) -> None:
    directory = tmp_path / "sense"
    directory.mkdir()
    (directory / "frame.jpg").write_text("x", encoding="utf-8")
    bin_dir, log = _stub_bin(tmp_path, owner=1234, caller=0)

    result = _run_sense(directory, bin_dir)

    assert result.returncode == 0, result.stderr
    assert list(directory.iterdir()) == []
    assert log.read_text(encoding="utf-8").splitlines() == [f"chown -h 65532:65532 {directory}"]


def test_sense_script_refuses_a_symlinked_directory(tmp_path) -> None:
    target = tmp_path / "elsewhere"
    target.mkdir()
    link = tmp_path / "sense"
    link.symlink_to(target)
    bin_dir, log = _stub_bin(tmp_path, owner=1234, caller=0)

    result = _run_sense(link, bin_dir)

    assert result.returncode == 1
    assert "symlink" in result.stderr
    assert not log.exists()


def test_sense_script_accepts_a_directory_the_service_can_write(tmp_path) -> None:
    directory = tmp_path / "sense"
    bin_dir, log = _stub_bin(tmp_path, owner=65532, caller=1000)

    result = _run_sense(directory, bin_dir)

    assert result.returncode == 0, result.stderr
    assert directory.is_dir()
    assert not log.exists()


def test_no_service_file_names_uid_1000() -> None:
    files = [
        *ROOT.glob("Dockerfile*"),
        ROOT / "docker-compose.yml",
        *(ROOT / "scripts").glob("*.sh"),
        ROOT / "scripts" / "build_compose.py",
    ]
    pattern = re.compile(r"--uid 1000|uid=1000|1000:1000|-ne 1000")
    offenders = [
        f"{path.relative_to(ROOT)}: {match.group(0)}"
        for path in files
        for match in pattern.finditer(path.read_text(encoding="utf-8"))
    ]

    assert offenders == []


def test_every_service_user_has_gid_65532() -> None:
    # useradd without --gid creates the group at the next free gid, which
    # collides with the operator's host gid.
    for path in ROOT.glob("Dockerfile*"):
        text = path.read_text(encoding="utf-8").replace("\\\n", " ")
        users = re.findall(r"useradd\b([^&\n]*)", text)
        groups = re.findall(r"groupadd\b([^&\n]*)", text)
        for args in users:
            assert "--uid 65532" in args and "--gid 65532" in args, path.name
            name = args.split()[-1]
            assert any("--gid 65532" in g and g.split()[-1] == name for g in groups), path.name
        assert not re.search(r"--gid 1000|groupadd[^&\n]*\b1000\b", text), path.name


def test_build_wipe_restores_permissions_before_removing() -> None:
    # The agent owns /build and can leave a directory with no traversal bits;
    # rm cannot descend into one, so the modes are restored first.
    script = _read("entrypoint.sh")
    chmod = script.index("chmod -R u+rwX /build")

    assert chmod < script.index("find /build")


def test_fetch_corpus_adds_history_without_provider_prose() -> None:
    script = _read("scripts/fetch_corpus.sh")

    # Each historical series terminates in a live diode instrument; all three
    # must be present for the verification loop the corpus is being grown for.
    assert "SN_d_tot_V2.0.csv" in script
    assert "ghcnd-stations.txt" in script
    assert "earthquake.usgs.gov/fdsnws/event" in script

    # Bare data only: no provider documentation may land under /corpus.
    for artefact in ("readme", "README", "LICENSE", "index.html"):
        assert f'{artefact}"' not in script.replace("$OUT", "")


def test_fetch_corpus_adds_place_sky_and_life_in_readable_formats() -> None:
    script = _read("scripts/fetch_corpus.sh")

    assert "cities500.zip" in script
    assert "ne_10m_coastline.geojson" in script
    assert "NGC.csv" in script
    assert "dna.toplevel.fa.gz" in script
    assert "bach-370-chorales" in script
    assert "ETOPO_2022_v1_60s" in script
    assert "etopo_5min.nc" in script

    # The 457 MB original must never reach /corpus: only the subsample is kept.
    assert 'rm -rf "$tmp"' in script

    # Every added set must be readable with the standard library, numpy, or
    # one of the four approved packages.
    # GeoTIFF and shapefile still have no reader on the agent image; shipping
    # one would create a surface the agent cannot open. netCDF has left this
    # list: netCDF4 was admitted for exactly that purpose (spec 4.7).
    for unreadable in (".tif", ".tiff", ".shp"):
        assert unreadable not in script


def test_fetch_corpus_keeps_notation_without_audio_or_renderings() -> None:
    script = _read("scripts/fetch_corpus.sh")

    # Music ships as notation only. MIDI would smuggle a sound representation
    # into a wave that deliberately excludes one, and the rendered PDFs are
    # redundant with the notation they were rendered from.
    kern_section = script.split("== notation")[1]
    assert "-name '*.krn'" in kern_section
    assert "*.mid" not in kern_section.replace("! -name '*.krn'", "")
    assert "-delete" in kern_section


def test_fetch_corpus_bounds_the_tablebase_download() -> None:
    script = _read("scripts/fetch_corpus.sh")

    # The tablebases dominated corpus bytes; the mirror must be pruned rather
    # than kept whole. 5-piece is 935 of the 939 MB, so the prune has to reach
    # into 5-piece selectively instead of cutting at the piece count.
    assert "SYZYGY_KEEP_PAWNLESS_5" in script
    assert "rm -f" in script


# create_volume_image.sh

CREATOR = ROOT / "scripts" / "create_volume_image.sh"
MIB = 2**20
DATA_LINE = (
    "mountpoint -q '{mnt}' && [ \"$(stat -c %u:%g:%a '{mnt}')\" = 0:0:755 ] "
    "&& sudo mkdir -m 0755 '{mnt}/data' && sudo chown -h 65532:65532 '{mnt}/data'"
)


def _real(name: str) -> str:
    path = shutil.which(name)
    assert path is not None, name
    return path


class Stubs:
    """PATH stubs that log every call. Real tools a test needs are logged, then run."""

    def __init__(self, tmp_path: Path) -> None:
        self.bin = tmp_path / "bin"
        self.bin.mkdir(parents=True)
        self.log = tmp_path / "calls.log"
        self.set("sudo", "exit 1")
        self.set("mount", "exit 1")
        self.set("mountpoint", "exit 1")
        self.set("mkfs.ext4", "exit 0")
        self.set("blkid", "echo ext4")
        self.set("losetup", "exit 0")
        self.set(
            "python3",
            f'case "$1" in */volume_capacity.py) size=$(stat -c %s "$2"); '
            f'echo "$size $size 1024";; *) exec "{_real("python3")}" "$@";; esac',
        )
        for name in ("fallocate", "mv", "mkdir", "chmod", "install", "rm"):
            self.passthrough(name)
        self.image_root("0 0 755")

    def set(self, name: str, body: str) -> None:
        path = self.bin / name
        path.write_text(f'#!/bin/sh\necho "{name} $*" >> "{self.log}"\n{body}\n', encoding="utf-8")
        path.chmod(0o755)

    def passthrough(self, name: str) -> None:
        self.set(name, f'exec "{_real(name)}" "$@"')

    def image_root(self, text: str) -> None:
        """Report a mounted image's root as text; every other stat call is the real one.

        A temporary directory stands in for the mounted image, so its real owner is
        the test user rather than the root a real image has.
        """
        self.set(
            "stat",
            f'if [ "$1" = -c ] && [ "$2" = "%u %g %a" ]; then echo "{text}"; exit 0; fi\n'
            f'exec "{_real("stat")}" "$@"',
        )

    def mounted(self, *paths: Path) -> None:
        cases = "".join(f'    "{path}") exit 0 ;;\n' for path in paths)
        self.set("mountpoint", f'for last; do :; done\ncase "$last" in\n{cases}esac\nexit 1')

    def calls(self) -> list[str]:
        if not self.log.exists():
            return []
        return self.log.read_text(encoding="utf-8").splitlines()

    def named(self, name: str) -> list[str]:
        return [call for call in self.calls() if call.split(" ", 1)[0] == name]

    def env(self) -> dict[str, str]:
        return {**os.environ, "PATH": f"{self.bin}:{os.environ['PATH']}"}


@pytest.fixture
def allocating(tmp_path: Path) -> None:
    probe = tmp_path / "fallocate-probe"
    result = subprocess.run(
        [_real("fallocate"), "-l", "1M", str(probe)], capture_output=True, check=False
    )
    if result.returncode != 0:
        pytest.skip("the temporary filesystem does not support fallocate")
    probe.unlink()


def _paths(tmp_path: Path, name: str = "state") -> tuple[Path, Path]:
    return tmp_path / "volumes" / f"{name}.img", tmp_path / "volumes" / name


def _create(stubs: Stubs, img: Path, mnt: Path, size: str = "1M", name: str = "state"):
    return subprocess.run(
        ["sh", str(CREATOR), name, size, str(img), str(mnt)],
        env=stubs.env(),
        capture_output=True,
        text=True,
    )


def _allocated_image(img: Path, size: str = "1M") -> Path:
    img.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run([_real("fallocate"), "-l", size, str(img)], check=True)
    return img


def _sparse_file(path: Path, length: int) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as handle:
        handle.truncate(length)
    return path


def _fully_allocated(path: Path) -> bool:
    st = os.stat(path)
    return st.st_blocks * 512 >= st.st_size


def _ready_mount(stubs: Stubs, mnt: Path) -> None:
    """A mount point the stubs report as mounted, holding the bound data/ directory."""
    (mnt / "data").mkdir(parents=True)
    stubs.mounted(mnt)


def _mode(path: Path) -> int:
    return stat.S_IMODE(os.lstat(path).st_mode)


def test_creator_builds_a_new_image_on_a_temporary_file_then_renames_it(
    tmp_path, allocating
) -> None:
    stubs = Stubs(tmp_path)
    img, mnt = _paths(tmp_path)
    tmp = f"{img}.tmp"

    result = _create(stubs, img, mnt)

    assert result.returncode == 2, result.stderr
    calls = stubs.calls()
    mkfs = next(call for call in calls if call.startswith("mkfs.ext4 "))
    assert mkfs == (
        "mkfs.ext4 -q -F -m 0 "
        f"-E root_owner=0:0,nodiscard,lazy_itable_init=0,lazy_journal_init=0 {tmp}"
    )
    assert (
        calls.index(f"fallocate -l 1M {tmp}")
        < calls.index(mkfs)
        < calls.index(f"mv -T -- {tmp} {img}")
    )
    assert os.stat(img).st_size == MIB
    assert _fully_allocated(img)
    assert not Path(tmp).exists()


@pytest.mark.parametrize(
    "fallocate, reason",
    [
        ('"{truncate}" -s 2M "$3"', "not the requested"),
        ('"{truncate}" -s 1M "$3"', "allocated"),
    ],
)
def test_creator_refuses_a_temporary_file_of_the_wrong_length_or_allocation(
    tmp_path, fallocate, reason
) -> None:
    stubs = Stubs(tmp_path)
    stubs.set("fallocate", fallocate.format(truncate=_real("truncate")))
    img, mnt = _paths(tmp_path)

    result = _create(stubs, img, mnt)

    assert result.returncode == 1
    assert reason in result.stderr
    assert not img.exists()
    assert Path(f"{img}.tmp").exists()
    assert stubs.named("mv") == []


def test_creator_does_not_reformat_an_existing_ext4_image(tmp_path, allocating) -> None:
    stubs = Stubs(tmp_path)
    img, mnt = _paths(tmp_path)
    _allocated_image(img)
    with img.open("r+b") as handle:
        handle.write(b"existing contents")
    _ready_mount(stubs, mnt)

    result = _create(stubs, img, mnt)

    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout == ""
    for tool in ("fallocate", "mkfs.ext4", "mv", "sudo", "chmod", "rm"):
        assert stubs.named(tool) == [], tool
    assert img.read_bytes().startswith(b"existing contents")
    assert os.stat(img).st_size == MIB


@pytest.mark.parametrize("blkid", ["echo xfs", "exit 2"])
def test_creator_leaves_an_existing_image_that_is_not_ext4_alone(tmp_path, blkid) -> None:
    stubs = Stubs(tmp_path)
    stubs.set("blkid", blkid)
    img, mnt = _paths(tmp_path)
    _sparse_file(img, MIB).write_bytes(b"someone else's data")

    result = _create(stubs, img, mnt)

    assert result.returncode == 2
    assert "not reformatted" in result.stdout
    assert "remove it by hand" in result.stdout
    for tool in ("fallocate", "mkfs.ext4", "mv", "sudo", "chmod", "mkdir", "rm"):
        assert stubs.named(tool) == [], tool
    assert img.read_bytes() == b"someone else's data"
    assert not mnt.exists()


@pytest.mark.parametrize("size", ["1M", "4M"])
def test_creator_repairs_a_sparse_image_at_its_own_length(tmp_path, size) -> None:
    stubs = Stubs(tmp_path)
    img, mnt = _paths(tmp_path)
    _sparse_file(img, 2 * MIB)
    _ready_mount(stubs, mnt)

    result = _create(stubs, img, mnt, size=size)

    assert result.returncode == 2
    assert f"  fallocate -l {2 * MIB} '{img}'" in result.stdout.splitlines()
    assert stubs.named("fallocate") == []
    assert os.stat(img).st_size == 2 * MIB
    assert not _fully_allocated(img)
    if size == "4M":
        assert f"  fallocate -l 4M '{img}'" in result.stdout.splitlines()
    else:
        assert f"fallocate -l {size}" not in result.stdout
        assert "never shrunk" in result.stderr


def test_creator_prints_the_grow_commands_and_grows_nothing(tmp_path, allocating) -> None:
    stubs = Stubs(tmp_path)
    img, mnt = _paths(tmp_path)
    _allocated_image(img)
    _ready_mount(stubs, mnt)

    result = _create(stubs, img, mnt, size="2M")

    assert result.returncode == 2
    lines = result.stdout.splitlines()
    assert f"  fallocate -l 2M '{img}'" in lines
    assert any(line.startswith("  sudo losetup -c ") for line in lines)
    assert any(line.startswith("  sudo resize2fs ") for line in lines)
    assert stubs.named("fallocate") == []
    assert os.stat(img).st_size == MIB


def test_creator_never_shrinks_an_image(tmp_path, allocating) -> None:
    stubs = Stubs(tmp_path)
    img, mnt = _paths(tmp_path)
    _allocated_image(img, "2M")
    _ready_mount(stubs, mnt)

    result = _create(stubs, img, mnt, size="1M")

    assert result.returncode == 0, result.stdout + result.stderr
    assert "never shrunk" in result.stderr
    assert result.stdout == ""
    assert os.stat(img).st_size == 2 * MIB
    assert stubs.named("fallocate") == []


def test_a_new_mount_point_gets_mode_0555(tmp_path, allocating) -> None:
    stubs = Stubs(tmp_path)
    img, mnt = _paths(tmp_path)

    _create(stubs, img, mnt)

    assert mnt.is_dir()
    assert _mode(mnt) == 0o555
    assert f"mkdir -m 0555 -- {mnt}" in stubs.calls()


def test_an_empty_unmounted_mount_point_of_the_caller_is_set_to_0555(tmp_path, allocating) -> None:
    stubs = Stubs(tmp_path)
    img, mnt = _paths(tmp_path)
    _allocated_image(img)
    mnt.mkdir(mode=0o755)

    result = _create(stubs, img, mnt)

    assert result.returncode == 2
    assert stubs.named("chmod") == [f"chmod 0555 -- {mnt}"]
    assert _mode(mnt) == 0o555


def test_the_printed_chmod_does_nothing_once_the_image_is_mounted(tmp_path, allocating) -> None:
    stubs = Stubs(tmp_path)
    stubs.set("id", "echo 4321")
    img, mnt = _paths(tmp_path)
    _allocated_image(img)
    mnt.mkdir(mode=0o755)

    result = _create(stubs, img, mnt)
    (line,) = [line.strip() for line in result.stdout.splitlines() if "chmod 0555" in line]
    sudo_log = tmp_path / "sudo-ran"
    bin_dir = tmp_path / "printed-bin"
    bin_dir.mkdir()
    for name, body in (("mountpoint", "exit 0"), ("sudo", f'echo "$*" >> "{sudo_log}"')):
        (bin_dir / name).write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
        (bin_dir / name).chmod(0o755)
    ran = subprocess.run(
        ["sh", "-c", line],
        env={"PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}"},
        capture_output=True,
        text=True,
    )

    assert ran.returncode == 0
    assert not sudo_log.exists()
    assert _mode(mnt) == 0o755


def test_printed_commands_quote_a_path_with_an_apostrophe(tmp_path, allocating) -> None:
    stubs = Stubs(tmp_path)
    img = tmp_path / "it's" / "state.img"
    mnt = tmp_path / "it's" / "state"
    _allocated_image(img)

    result = _create(stubs, img, mnt)

    def shell_quote(path: Path) -> str:
        return "'" + str(path).replace("'", "'\\''") + "'"

    assert f"  sudo mount -o loop,nosuid,nodev {shell_quote(img)} {shell_quote(mnt)}" in (
        result.stdout.splitlines()
    )


def test_an_empty_mount_point_of_another_owner_prints_the_chmod(tmp_path, allocating) -> None:
    stubs = Stubs(tmp_path)
    stubs.set("id", "echo 4321")
    img, mnt = _paths(tmp_path)
    _allocated_image(img)
    mnt.mkdir(mode=0o755)

    result = _create(stubs, img, mnt)

    assert result.returncode == 2
    assert f"  mountpoint -q '{mnt}' || sudo chmod 0555 '{mnt}'" in result.stdout.splitlines()
    assert stubs.named("chmod") == []
    assert _mode(mnt) == 0o755


def test_a_non_empty_unmounted_mount_point_is_not_mounted_over(tmp_path, allocating) -> None:
    stubs = Stubs(tmp_path)
    img, mnt = _paths(tmp_path)
    _allocated_image(img)
    mnt.mkdir()
    (mnt / "left-behind").write_text("x", encoding="utf-8")

    result = _create(stubs, img, mnt)

    assert result.returncode == 2
    assert "not mounted and not empty" in result.stdout
    assert stubs.named("sudo") == []
    assert stubs.named("chmod") == []
    assert (mnt / "left-behind").read_text(encoding="utf-8") == "x"


def test_no_chmod_reaches_a_mounted_mount_point(tmp_path, allocating) -> None:
    stubs = Stubs(tmp_path)
    img, mnt = _paths(tmp_path)
    _allocated_image(img)
    mnt.mkdir(mode=0o755)
    stubs.mounted(mnt)

    result = _create(stubs, img, mnt)

    assert result.returncode == 2
    assert stubs.named("chmod") == []
    assert stubs.named("sudo") == []
    assert _mode(mnt) == 0o755


def test_a_failed_sudo_prints_the_mount_command(tmp_path, allocating) -> None:
    stubs = Stubs(tmp_path)
    img, mnt = _paths(tmp_path)
    _allocated_image(img)

    result = _create(stubs, img, mnt)

    assert result.returncode == 2
    assert stubs.named("sudo") == [f"sudo -n mount -o loop,nosuid,nodev {img} {mnt}"]
    assert f"  sudo mount -o loop,nosuid,nodev '{img}' '{mnt}'" in result.stdout.splitlines()


def test_a_successful_sudo_mount_prints_no_mount_command(tmp_path, allocating) -> None:
    stubs = Stubs(tmp_path)
    stubs.set("sudo", "exit 0")
    img, mnt = _paths(tmp_path)
    _allocated_image(img)

    result = _create(stubs, img, mnt)

    assert result.returncode == 2
    assert "sudo mount" not in result.stdout
    assert f"  {DATA_LINE.format(mnt=mnt)}" in result.stdout.splitlines()


@pytest.mark.parametrize(
    "name, size",
    [
        ("", "1M"),
        ("1state", "1M"),
        ("State", "1M"),
        ("st-ate", "1M"),
        ("st ate", "1M"),
        ("st/ate", "1M"),
        ("_state", "1M"),
        ("state", "10"),
        ("state", "10GB"),
        ("state", "1.5G"),
        ("state", "G"),
        ("state", "10g"),
        ("state", "-1G"),
        ("state", ""),
    ],
)
def test_creator_rejects_bad_names_and_sizes(tmp_path, name, size) -> None:
    stubs = Stubs(tmp_path)
    img, mnt = _paths(tmp_path)

    result = _create(stubs, img, mnt, size=size, name=name)

    assert result.returncode == 1
    assert stubs.calls() == []
    assert not img.parent.exists()


def test_creator_rejects_relative_paths(tmp_path) -> None:
    stubs = Stubs(tmp_path)

    for img, mnt in (("state.img", str(tmp_path / "m")), (str(tmp_path / "s.img"), "m")):
        result = subprocess.run(
            ["sh", str(CREATOR), "state", "1M", img, mnt],
            env=stubs.env(),
            capture_output=True,
            text=True,
            cwd=tmp_path,
        )
        assert result.returncode == 1
    assert stubs.calls() == []


def test_an_interrupted_creation_ends_in_an_image_of_the_requested_length(
    tmp_path, allocating
) -> None:
    stubs = Stubs(tmp_path)
    stubs.set("mkfs.ext4", "exit 1")
    img, mnt = _paths(tmp_path)
    tmp = Path(f"{img}.tmp")

    first = _create(stubs, img, mnt)

    assert first.returncode == 1
    assert tmp.exists()
    assert not img.exists()

    stubs.set("mkfs.ext4", "exit 0")
    second = _create(stubs, img, mnt)

    assert second.returncode == 2, second.stderr
    assert f"losetup -j {tmp}" in stubs.calls()
    assert f"rm -f -- {tmp}" in stubs.calls()
    assert os.stat(img).st_size == MIB
    assert _fully_allocated(img)
    assert not tmp.exists()


def test_an_oversized_temporary_ends_in_an_image_of_the_requested_length(
    tmp_path, allocating
) -> None:
    stubs = Stubs(tmp_path)
    img, mnt = _paths(tmp_path)
    tmp = _sparse_file(Path(f"{img}.tmp"), 4 * MIB)

    result = _create(stubs, img, mnt)

    assert result.returncode == 2, result.stderr
    assert os.stat(img).st_size == MIB
    assert _fully_allocated(img)
    assert not tmp.exists()


@pytest.mark.parametrize(
    "losetup, remediation",
    [
        ('echo "/dev/loop7: [2049]:12 ({tmp})"', "  sudo losetup -d /dev/loop7"),
        ("exit 1", "  sudo losetup -j '{tmp}'"),
    ],
)
def test_a_temporary_that_may_be_attached_is_left_untouched(tmp_path, losetup, remediation) -> None:
    stubs = Stubs(tmp_path)
    img, mnt = _paths(tmp_path)
    tmp = Path(f"{img}.tmp")
    tmp.parent.mkdir(parents=True)
    tmp.write_bytes(b"unfinished")
    before = os.stat(tmp)
    stubs.set("losetup", losetup.format(tmp=tmp))

    result = _create(stubs, img, mnt)

    assert result.returncode == 2
    lines = result.stdout.splitlines()
    assert remediation.format(tmp=tmp) in lines
    assert f"  rm -f '{tmp}'" in lines
    assert tmp.read_bytes() == b"unfinished"
    after = os.stat(tmp)
    assert (after.st_size, after.st_mtime_ns, after.st_ino) == (
        before.st_size,
        before.st_mtime_ns,
        before.st_ino,
    )
    for tool in ("rm", "fallocate", "mkfs.ext4", "mv", "sudo"):
        assert stubs.named(tool) == [], tool
    assert not img.exists()


@pytest.mark.parametrize("which", ["img", "tmp", "mnt", "data"])
def test_creator_refuses_a_symlink_and_touches_nothing(tmp_path, which) -> None:
    stubs = Stubs(tmp_path)
    img, mnt = _paths(tmp_path)
    img.parent.mkdir()
    sentinel = tmp_path / "sentinel"
    sentinel.write_bytes(b"precious")
    sentinel.chmod(0o640)
    before = os.lstat(sentinel)
    if which == "data":
        mnt.mkdir()
    link = {"img": img, "tmp": Path(f"{img}.tmp"), "mnt": mnt, "data": mnt / "data"}[which]
    link.symlink_to(sentinel)

    result = _create(stubs, img, mnt)

    assert result.returncode == 1
    assert "symlink" in result.stderr
    assert stubs.calls() == []
    after = os.lstat(sentinel)
    assert sentinel.read_bytes() == b"precious"
    assert (after.st_size, after.st_mode, after.st_uid, after.st_gid, after.st_mtime_ns) == (
        before.st_size,
        before.st_mode,
        before.st_uid,
        before.st_gid,
        before.st_mtime_ns,
    )


def _no_data_creation(stubs: Stubs, mnt: Path) -> None:
    for call in stubs.named("mkdir") + stubs.named("install"):
        assert not any(arg.endswith("/data") for arg in call.split()), call
    assert not os.path.lexists(mnt / "data")


@pytest.mark.parametrize("scenario", ["new, sudo fails", "new, sudo mounts", "existing, mounted"])
def test_the_creator_never_creates_data(tmp_path, allocating, scenario) -> None:
    stubs = Stubs(tmp_path)
    img, mnt = _paths(tmp_path)
    if scenario == "new, sudo mounts":
        stubs.set("sudo", "exit 0")
    if scenario == "existing, mounted":
        _allocated_image(img)
        mnt.mkdir()
        stubs.mounted(mnt)

    result = _create(stubs, img, mnt)

    assert result.returncode == 2
    assert f"  {DATA_LINE.format(mnt=mnt)}" in result.stdout.splitlines()
    _no_data_creation(stubs, mnt)


def test_the_data_line_follows_the_mount_line(tmp_path, allocating) -> None:
    stubs = Stubs(tmp_path)
    img, mnt = _paths(tmp_path)

    result = _create(stubs, img, mnt)

    lines = result.stdout.splitlines()
    mount = lines.index(f"  sudo mount -o loop,nosuid,nodev '{img}' '{mnt}'")
    assert mount < lines.index(f"  {DATA_LINE.format(mnt=mnt)}")


@pytest.mark.parametrize(
    "scenario", ["unmounted", "root-owned root", "service-owned root", "data symlink"]
)
def test_the_printed_data_line_acts_only_on_a_mounted_root_owned_image(
    tmp_path, allocating, scenario
) -> None:
    creator_stubs = Stubs(tmp_path)
    img, mnt = _paths(tmp_path)
    printed = _create(creator_stubs, img, mnt).stdout.splitlines()
    line = next(text.strip() for text in printed if "sudo mkdir" in text)
    assert line == DATA_LINE.format(mnt=mnt)
    stubs = Stubs(tmp_path / "run")
    if scenario != "unmounted":
        stubs.mounted(mnt)
    stubs.set(
        "stat", "echo 65532:65532:755" if scenario == "service-owned root" else "echo 0:0:755"
    )
    stubs.set("sudo", 'exec "$@"' if scenario == "data symlink" else "exit 0")
    sentinel = tmp_path / "sentinel"
    sentinel.write_bytes(b"precious")
    before = os.lstat(sentinel)
    if scenario == "data symlink":
        mnt.chmod(0o755)
        (mnt / "data").symlink_to(sentinel)

    result = subprocess.run(["sh", "-c", line], env=stubs.env(), capture_output=True, text=True)

    mkdir = f"sudo mkdir -m 0755 {mnt}/data"
    chown = f"sudo chown -h 65532:65532 {mnt}/data"
    expected = {
        "unmounted": [],
        "root-owned root": [mkdir, chown],
        "service-owned root": [],
        "data symlink": [mkdir],
    }[scenario]
    assert stubs.named("sudo") == expected
    expected_stat = [] if scenario == "unmounted" else [f"stat -c %u:%g:%a {mnt}"]
    assert stubs.named("stat") == expected_stat
    assert stubs.named("install") == []
    assert stubs.named("chown") == []
    if scenario == "data symlink":
        assert result.returncode != 0
        assert (mnt / "data").is_symlink()
        assert sentinel.read_bytes() == b"precious"
        assert os.lstat(sentinel).st_mode == before.st_mode


@pytest.mark.parametrize(
    "root", ["65532 65532 755", "0 0 775", "0 0 757", "0 65532 755", "1000 0 755"]
)
@pytest.mark.parametrize("how", ["already mounted", "mounted by sudo"])
def test_a_mounted_image_whose_root_is_not_root_only_is_not_adopted(
    tmp_path, allocating, root, how
) -> None:
    stubs = Stubs(tmp_path)
    stubs.image_root(root)
    img, mnt = _paths(tmp_path)
    _allocated_image(img)
    if how == "already mounted":
        mnt.mkdir()
        stubs.mounted(mnt)
    else:
        stubs.set("sudo", "exit 0")

    result = _create(stubs, img, mnt)

    assert result.returncode == 2
    uid, gid, mode = root.split()
    assert f"image root is {uid}:{gid} {mode}; remove the image by hand" in result.stdout
    assert "sudo mkdir" not in result.stdout
    assert "chown" not in result.stdout
    _no_data_creation(stubs, mnt)
    assert os.stat(img).st_size == MIB


@pytest.mark.parametrize("root", ["0 0 755", "0 0 700"])
def test_a_mounted_image_with_a_root_only_image_root_is_adopted(tmp_path, allocating, root) -> None:
    stubs = Stubs(tmp_path)
    stubs.image_root(root)
    img, mnt = _paths(tmp_path)
    _allocated_image(img)
    mnt.mkdir()
    stubs.mounted(mnt)

    result = _create(stubs, img, mnt)

    assert result.returncode == 2
    assert "image root is" not in result.stdout
    assert f"  {DATA_LINE.format(mnt=mnt)}" in result.stdout.splitlines()
    assert f"stat -c %u %g %a -- {mnt}" in stubs.named("stat")


def test_an_unmounted_image_root_is_left_to_the_printed_guard(tmp_path, allocating) -> None:
    stubs = Stubs(tmp_path)
    stubs.image_root("65532 65532 755")
    img, mnt = _paths(tmp_path)
    _allocated_image(img)

    result = _create(stubs, img, mnt)

    assert result.returncode == 2
    assert "image root is" not in result.stdout
    assert f"  {DATA_LINE.format(mnt=mnt)}" in result.stdout.splitlines()
    assert not any("%u %g %a" in call for call in stubs.named("stat"))


# prepare_host.sh

FSTAB_TAIL = "loop,nofail,nosuid,nodev,X-fstrim.notrim 0 2"

PYTHON_STUB = """#!/bin/sh
script=$(basename "$1")
shift
echo "$script $* | AURORA_BUILD_IMG=${{AURORA_BUILD_IMG-unset}} AURORA_BUILD_SIZE=${{AURORA_BUILD_SIZE-unset}}" >> "{log}"
case $script in
volume_images.py)
    case $1 in
    plan) echo "plan report"; exit ${{STUB_PLAN:-0}} ;;
    list) printf '%s\\n' "build 10G {root}/build.img {root}/build" "state 4G {root}/state.img {root}/state" ;;
    root) echo "{root}" ;;
    fstab) printf '%s\\n' "{root}/build.img {root}/build ext4 loop,nofail,nosuid,nodev,X-fstrim.notrim 0 2" \\
        "{root}/state.img {root}/state ext4 loop,nofail,nosuid,nodev,X-fstrim.notrim 0 2" ;;
    check) echo "check report"; exit ${{STUB_CHECK:-0}} ;;
    esac ;;
build_garden.py) exit ${{STUB_GARDEN:-0}} ;;
build_console_seed.py) exit ${{STUB_SEED:-0}} ;;
build_compose.py) exit ${{STUB_OVERRIDE:-0}} ;;
esac
"""

VOLUME_STUB = """#!/bin/sh
echo "create_volume_image.sh $*" >> "{log}"
name=$(printf %s "$1" | tr '[:lower:]' '[:upper:]')
status=$(eval "echo \\${{STUB_VOLUME_$name:-${{STUB_VOLUME:-0}}}}")
if [ "$status" = 2 ]; then
    echo "$3 is not mounted. run:"
    printf '  sudo mount -o loop,nosuid,nodev %s %s\\n' "'$3'" "'$4'"
    echo "$4/data does not exist. once the image is mounted, run:"
    printf "  mountpoint -q '%s' && [ \\"\\$(stat -c %%u:%%g:%%a '%s')\\" = 0:0:755 ] && sudo mkdir -m 0755 '%s/data' && sudo chown -h 65532:65532 '%s/data'\\n" "$4" "$4" "$4" "$4"
fi
exit "$status"
"""

SENSE_STUB = """#!/bin/sh
echo "create_sense_volume.sh AURORA_SENSE_DIR=$AURORA_SENSE_DIR" >> "{log}"
if [ "${{STUB_SENSE:-0}}" = 2 ]; then
    echo "  sudo chown -h 65532:65532 '$AURORA_SENSE_DIR'" >&2
fi
exit "${{STUB_SENSE:-0}}"
"""

VENDOR_STUB = """#!/bin/sh
echo "build_vendor.sh $*" >> "{log}"
exit "${{STUB_VENDOR:-0}}"
"""


class PreparedTree:
    """prepare_host.sh copied into a temporary tree whose helpers are logging stubs."""

    def __init__(self, tmp_path: Path) -> None:
        self.repo = tmp_path / "repo"
        self.root = tmp_path / "volumes-root"
        self.log = tmp_path / "prepare.log"
        scripts = self.repo / "scripts"
        scripts.mkdir(parents=True)
        shutil.copy(ROOT / "scripts" / "prepare_host.sh", scripts / "prepare_host.sh")
        fields = {"log": self.log, "root": self.root}
        python = self.repo / ".venv" / "bin" / "python"
        python.parent.mkdir(parents=True)
        for path, text in (
            (python, PYTHON_STUB),
            (scripts / "create_volume_image.sh", VOLUME_STUB),
            (scripts / "create_sense_volume.sh", SENSE_STUB),
            (scripts / "build_vendor.sh", VENDOR_STUB),
        ):
            path.write_text(text.format(**fields), encoding="utf-8")
            path.chmod(0o755)

    def run(self, **stubs: int) -> subprocess.CompletedProcess:
        env = {key: value for key, value in os.environ.items() if not key.startswith("AURORA_")}
        env.update({f"STUB_{key.upper()}": str(value) for key, value in stubs.items()})
        return subprocess.run(
            ["sh", str(self.repo / "scripts" / "prepare_host.sh")],
            env=env,
            capture_output=True,
            text=True,
        )

    def calls(self) -> list[str]:
        if not self.log.exists():
            return []
        lines = self.log.read_text(encoding="utf-8").splitlines()
        return [line.split(" | ")[0].strip() for line in lines]

    def raw_calls(self) -> list[str]:
        return self.log.read_text(encoding="utf-8").splitlines()


def test_external_storage_skips_all_preallocation(tmp_path) -> None:
    tree = PreparedTree(tmp_path)
    (tree.repo / ".env").write_text(
        "COMPOSE_FILE=docker-compose.yml:docker-compose.override.yml:"
        "docker-compose.external-storage.yml\n"
    )

    result = tree.run()

    assert result.returncode == 1
    assert "prepare_external_storage.py" in result.stderr
    assert tree.calls() == []


def test_prepare_host_creates_every_image_before_the_garden(tmp_path) -> None:
    tree = PreparedTree(tmp_path)

    result = tree.run()

    assert result.returncode == 0, result.stdout + result.stderr
    root = tree.root
    assert tree.calls() == [
        "volume_images.py plan",
        "volume_images.py list",
        f"create_volume_image.sh build 10G {root}/build.img {root}/build",
        f"create_volume_image.sh state 4G {root}/state.img {root}/state",
        "volume_images.py root",
        f"create_sense_volume.sh AURORA_SENSE_DIR={root}/sense",
        f"create_sense_volume.sh AURORA_SENSE_DIR={root}/diode_camera",
        f"create_sense_volume.sh AURORA_SENSE_DIR={root}/diode_video",
        f"create_sense_volume.sh AURORA_SENSE_DIR={root}/diode_call",
        f"create_sense_volume.sh AURORA_SENSE_DIR={root}/video_call",
        "build_vendor.sh",
        "build_garden.py",
        "build_console_seed.py",
        "build_compose.py",
        "prepare_observer.py",
        "volume_images.py fstab",
        "volume_images.py check",
    ]
    garden = next(line for line in tree.raw_calls() if line.startswith("build_garden.py"))
    assert garden.endswith(f"AURORA_BUILD_IMG={root}/build.img AURORA_BUILD_SIZE=10G")
    assert "steps for the operator" not in result.stdout


def test_prepare_host_collects_remediable_steps_into_one_block_and_exits_2(tmp_path) -> None:
    tree = PreparedTree(tmp_path)

    result = tree.run(volume=2, sense=2)

    assert result.returncode == 2, result.stdout + result.stderr
    out = result.stdout
    assert out.count("steps for the operator") == 1
    lines = out.splitlines()
    block = next(i for i, line in enumerate(lines) if line.startswith("steps for the operator"))
    fstab = lines.index("/etc/fstab lines that mount the images at boot:")
    assert block < fstab
    assert lines.index(f"{tree.root}/state.img {tree.root}/state ext4 {FSTAB_TAIL}") > fstab
    position = {}
    for name in ("build", "state"):
        img, mnt = f"{tree.root}/{name}.img", f"{tree.root}/{name}"
        position[name] = (
            lines.index(f"  sudo mount -o loop,nosuid,nodev '{img}' '{mnt}'"),
            lines.index(f"  {DATA_LINE.format(mnt=mnt)}"),
        )
        assert block < position[name][0] < position[name][1] < fstab
    assert position["build"][1] < position["state"][0]
    assert f"  sudo chown -h 65532:65532 '{tree.root}/sense'" in lines
    assert lines.index(f"  sudo chown -h 65532:65532 '{tree.root}/sense'") > block
    for step in ("build_garden.py", "build_console_seed.py", "build_compose.py"):
        assert step in tree.calls()
    assert "volume_images.py check" not in tree.calls()


def test_a_failed_plan_creates_nothing_and_exits_1(tmp_path) -> None:
    tree = PreparedTree(tmp_path)

    result = tree.run(plan=1)

    assert result.returncode == 1
    assert tree.calls() == ["volume_images.py plan"]


@pytest.mark.parametrize("step", ["vendor", "garden", "seed", "override"])
def test_a_fatal_step_exits_1_even_when_every_volume_is_ready(tmp_path, step) -> None:
    tree = PreparedTree(tmp_path)

    result = tree.run(**{step: 1})

    assert result.returncode == 1
    assert "volume_images.py check" not in tree.calls()
    assert "volume_images.py fstab" not in tree.calls()


@pytest.mark.parametrize("stub", ["volume_build", "sense"])
def test_a_volume_helper_exiting_1_is_fatal(tmp_path, stub) -> None:
    tree = PreparedTree(tmp_path)

    result = tree.run(**{stub: 1})

    assert result.returncode == 1
    calls = tree.calls()
    assert "build_garden.py" not in calls
    assert "volume_images.py check" not in calls
    if stub == "volume_build":
        assert not any(call.startswith("create_volume_image.sh state") for call in calls)


def test_a_fatal_step_after_remediable_ones_prints_the_block_and_exits_1(tmp_path) -> None:
    tree = PreparedTree(tmp_path)

    result = tree.run(volume=2, seed=1)

    assert result.returncode == 1
    assert "steps for the operator" in result.stdout
    assert f"  sudo mount -o loop,nosuid,nodev '{tree.root}/state.img' '{tree.root}/state'" in (
        result.stdout.splitlines()
    )
    assert "build_compose.py" not in tree.calls()


def test_a_failing_check_exits_1(tmp_path) -> None:
    tree = PreparedTree(tmp_path)

    result = tree.run(check=1)

    assert result.returncode == 1
    assert tree.calls()[-1] == "volume_images.py check"


@pytest.mark.parametrize("loop_mib,needs_refresh", [(1, True), (2, False)])
def test_creator_resumes_interrupted_growth(tmp_path, allocating, loop_mib, needs_refresh):
    stubs = Stubs(tmp_path)
    img, mnt = _paths(tmp_path)
    _allocated_image(img, "2M")
    _ready_mount(stubs, mnt)
    stubs.set("python3", f'echo "{loop_mib * MIB} {MIB} 1024"')

    result = _create(stubs, img, mnt, size="2M")

    assert result.returncode == 2
    assert "resize2fs" in result.stdout
    assert ("losetup -c" in result.stdout) == needs_refresh
    assert "fallocate" not in result.stdout
