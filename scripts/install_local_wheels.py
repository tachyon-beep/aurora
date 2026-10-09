"""Install optional, reviewed local wheel overrides before the registry lock."""

import hashlib
from pathlib import Path
import subprocess
import sys
import tempfile


def install(wheel_dir, manifest):
    approved = {}
    for line in Path(manifest).read_text().splitlines():
        name, digest = line.split()
        approved[name] = digest
    selected = []
    for wheel in sorted(Path(wheel_dir).glob("*.whl")):
        digest = approved.get(wheel.name)
        if digest is None:
            raise ValueError(f"local wheel has no reviewed hash: {wheel.name}")
        with wheel.open("rb") as source:
            actual = hashlib.file_digest(source, "sha256").hexdigest()
        if actual != digest:
            raise ValueError(f"local wheel hash does not match: {wheel.name}")
        selected.append(f"{wheel.resolve().as_uri()} --hash=sha256:{digest}\n")
    if not selected:
        return
    with tempfile.NamedTemporaryFile(mode="w", suffix=".lock") as lock:
        lock.writelines(selected)
        lock.flush()
        subprocess.run(
            [
                sys.executable,
                "-m",
                "pip",
                "install",
                "--no-cache-dir",
                "--no-deps",
                "--require-hashes",
                "-r",
                lock.name,
            ],
            check=True,
        )


def main():
    try:
        install(*sys.argv[1:])
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        print(f"local wheel install failed: {error}", file=sys.stderr)
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
