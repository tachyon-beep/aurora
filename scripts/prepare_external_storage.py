"""Create fresh Linux bind mounts for docker-compose.external-storage.yml.

No images are allocated. The run shares capacity on its parent filesystem.
"""

import shutil
import subprocess
from pathlib import Path

if __package__:
    from . import build_compose, prepare_observer, volume_images
    from .build_console_seed import env_value, source_path
else:
    import build_compose
    import prepare_observer
    import volume_images
    from build_console_seed import env_value, source_path


def create_run(run: Path, hosts: int, *, system_disk: Path = Path("/")) -> None:
    if run.parent.stat().st_dev == system_disk.stat().st_dev:
        raise SystemExit("Choose a run directory on a separate mounted filesystem")
    if run.exists():
        raise SystemExit(f"Refusing to reuse an existing directory {run}")
    if not shutil.which("setfacl"):
        raise SystemExit("Install the Linux acl package to grant the container user access")
    paths = [run / name / "data" for name in volume_images.names(hosts)] + [
        run / "sense",
        run / "diode_call",
        run / "video_call",
        run / "diode_camera",
        run / "diode_video",
    ]
    # Never grant access to an existing tree. In particular, /build is cleared at startup.
    run.mkdir(mode=0o700)
    for path in paths:
        path.mkdir(mode=0o700, parents=True)
    subprocess.run(["setfacl", "-m", f"u:{volume_images.SERVICE_UID}:rwx", *paths], check=True)


def main() -> None:
    source = source_path()
    run = Path(env_value("AURORA_VOLUMES_DIR", source) or "")
    assets = Path(env_value("AURORA_ASSETS_DIR", source) or "")
    if not run.is_absolute() or not assets.is_absolute():
        raise SystemExit("Set absolute AURORA_VOLUMES_DIR and AURORA_ASSETS_DIR paths in .env")
    for path in (assets / "vendor", assets / "corpus", build_compose.REPO_ROOT / "books"):
        if not path.is_dir():
            raise SystemExit(f"Missing input directory {path}")
    hosts = build_compose.host_count(source)
    prepare_observer.prepare(source)
    create_run(run, hosts)
    print(f"Prepared {run} for {hosts} agents")


if __name__ == "__main__":
    main()
