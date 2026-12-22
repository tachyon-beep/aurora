"""Provision private Compose secret files and TLS state without printing their contents."""

import argparse
import os
import secrets
import stat
import subprocess
import tempfile
from pathlib import Path

if __package__:
    from . import volume_images
    from .build_console_seed import env_value, source_path
else:
    import volume_images
    from build_console_seed import env_value, source_path

ROOT = Path(__file__).resolve().parents[1]
SERVICE_UID = 65532


def _setting(source, name, default):
    return os.environ.get(name) or env_value(name, source) or default


def secret_directory(source):
    return ROOT / _setting(source, "AURORA_SECRET_DIR", "./volumes/private")


def _paths(source):
    private = secret_directory(source)
    edge = ROOT / _setting(source, "AURORA_EDGE_DATA", "./volumes/edge")
    volumes = ROOT / _setting(source, "AURORA_VOLUMES_DIR", "./volumes")
    assets = ROOT / _setting(source, "AURORA_ASSETS_DIR", "./volumes")
    mounted = [ROOT / "books", assets / "vendor", assets / "corpus"]
    mounted.extend(
        volumes / name
        for name in (
            *volume_images.names(20),
            "sense",
            "diode_call",
            "video_call",
            "diode_camera",
            "diode_video",
        )
    )
    for path in (private, edge):
        resolved = path.resolve()
        if resolved != path.absolute() or ROOT.is_relative_to(resolved):
            raise SystemExit("Use dedicated directories without symlinks for observer files")
        if resolved.is_relative_to(ROOT) and not resolved.is_relative_to(ROOT / "volumes"):
            raise SystemExit("Keep observer files outside the build context or under volumes/")
        if any(
            resolved.is_relative_to(m.resolve()) or m.resolve().is_relative_to(resolved)
            for m in mounted
        ):
            raise SystemExit("Keep observer files separate from experiment mounts")
    if private.resolve().is_relative_to(edge.resolve()) or edge.resolve().is_relative_to(
        private.resolve()
    ):
        raise SystemExit("TLS and secret directories must be separate")
    return private, edge


def _directory(path, *, service_access=False):
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.lstat()
    if (
        not stat.S_ISDIR(info.st_mode)
        or info.st_uid != os.getuid()
        or info.st_mode & (0o007 if service_access else 0o077)
    ):
        raise SystemExit(f"Expected a private directory owned by this user at {path}")
    if service_access and info.st_mode & 0o070:
        # A POSIX ACL places its effective mask in the group mode bits.
        acl = subprocess.check_output(["getfacl", "-cpn", str(path)], text=True)
        allowed = {"user::rwx", f"user:{SERVICE_UID}:rwx", "group::---", "mask::rwx", "other::---"}
        if set(acl.split()) != allowed:
            raise SystemExit(f"Unexpected gateway access permissions at {path}")


def _grant(path, permissions):
    if os.getuid() != SERVICE_UID:
        subprocess.run(["setfacl", "-m", f"u:{SERVICE_UID}:{permissions}", str(path)], check=True)


def _install(path, value):
    """The parent stays owner-only. Docker bind-mounts just this inode into its consumer."""
    if path.exists() or path.is_symlink():
        info = path.lstat()
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or info.st_uid != os.getuid()
            or info.st_mode & 0o037
        ):
            raise SystemExit("Expected a private, ordinary secret file owned by this user")
        if value is None:
            _grant(path, "r")
            return
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False, mode="w") as f:
        temp = Path(f.name)
        try:
            if value:
                f.write(value + "\n")
            f.flush()
            _grant(temp, "r")
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)


def _read(path):
    if not path.is_file() or path.is_symlink():
        raise SystemExit(f"Expected a regular input file at {path}")
    if path.stat().st_size > 16384:
        raise SystemExit("Secret input too large")
    value = path.read_text().strip()
    if not value or "\n" in value or "\r" in value:
        raise SystemExit("Expected a single nonempty secret")
    return value


def prepare(source, *, password_file=None, review_file=None, use_model_key=False, disable=False):
    private, edge = _paths(source)
    uid = int(_setting(source, "AURORA_EDGE_UID", str(SERVICE_UID)))
    if uid not in {os.getuid(), SERVICE_UID} or uid == 0:
        raise SystemExit("Use the unprivileged operator or service UID for the gateway")
    password = _read(password_file) if password_file else None
    key = _read(review_file) if review_file else None
    if use_model_key:
        url = (env_value("LLM_BASE_URL", source) or "").rstrip("/")
        if url not in {"https://api.openai.com", "https://api.openai.com/v1"}:
            raise SystemExit("Only reuse an OpenAI key with the fixed review provider")
        key = (env_value("LLM_API_KEY", source) or "").strip()
        if not key or "$" in key:
            raise SystemExit("Expected an explicit model credential in the environment file")
    if disable:
        key = ""
    _directory(private)
    _directory(edge, service_access=uid == SERVICE_UID)
    if uid == SERVICE_UID:
        _grant(edge, "rwx")
    login = private / "observer_password"
    if password is None and not login.exists():
        password = secrets.token_urlsafe(24)
    _install(login, password)
    _install(private / "review_key", key)
    return private


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--password-file", type=Path, help="Reuse an existing observer login")
    keys = parser.add_mutually_exclusive_group()
    keys.add_argument("--review-file", type=Path, help="Copy a dedicated reviewer credential")
    keys.add_argument("--use-model-key", action="store_true", help="Explicitly copy LLM_API_KEY")
    keys.add_argument("--disable", action="store_true", help="Empty the reviewer credential")
    args = parser.parse_args()
    folder = prepare(source_path(), **vars(args))
    print(f"Observer login at {folder / 'observer_password'}")
    print(
        "Reviewer credential configured"
        if (folder / "review_key").stat().st_size
        else "Reviewer disabled"
    )


if __name__ == "__main__":
    main()
