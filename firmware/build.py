"""Prepare a private, version-pinned preview build. Never enumerate or flash hardware."""

from __future__ import annotations

import argparse
import hashlib
import os
import secrets
import subprocess
import tarfile
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
STATE = HERE.parent / ".local"
REV = "b0ab4af264e6ee42238613d38e497e97fa819c05"
ARCHIVE = "1fbf78dead82e61b2b3dcc70bd6c331f6289435dc3ce88fd7052fae666a83129"
URL = f"https://codeload.github.com/LuwuDynamics/rig_hover_rl/tar.gz/{REV}"


def prepare(dest: Path, archive: Path | None) -> None:
    if dest.exists():
        raise SystemExit("Build tree exists. Preserve any paired image before moving it aside.")
    with tempfile.TemporaryDirectory(dir=dest.parent) as work:
        if archive is None:
            archive = Path(work) / "source.tar.gz"
            subprocess.run(
                ["curl", "-fsSL", "--retry", "2", "--output", str(archive), URL], check=True
            )
        with archive.open("rb") as src:
            if hashlib.file_digest(src, "sha256").hexdigest() != ARCHIVE:
                raise SystemExit(
                    "Unexpected upstream archive. Verify the release before continuing."
                )
        with tarfile.open(archive, "r:gz") as src:
            src.extractall(work, filter="data")
        tree = Path(work) / f"rig_hover_rl-{REV}"
        git_env = {**os.environ, "GIT_CEILING_DIRECTORIES": str(Path(work).resolve())}
        subprocess.run(
            ["git", "apply", "--check", str(HERE / "preview.patch")],
            cwd=tree,
            check=True,
            env=git_env,
        )
        subprocess.run(
            ["git", "apply", str(HERE / "preview.patch")], cwd=tree, check=True, env=git_env
        )
        if (tree / "main/boards/hover/version.txt").read_text().strip() != "3.8.9-lab1":
            raise RuntimeError("Patch was not applied to the board source")
        tree.rename(dest)


def build(tree: Path) -> None:
    run = STATE / "run"
    run.mkdir(mode=0o700, exist_ok=True)
    if run.is_symlink() or run.stat().st_uid != os.getuid() or run.stat().st_mode & 0o077:
        raise SystemExit("Private run directory required")
    key = run / "preview.key"
    if not key.exists():
        with key.open("xb") as f:
            f.write(secrets.token_bytes(32))
    if key.is_symlink() or key.stat().st_uid != os.getuid() or key.stat().st_mode & 0o077:
        raise SystemExit("Unsafe pairing file")
    data = key.read_bytes()
    if len(data) != 32:
        raise SystemExit("Invalid pairing file")
    include = tree / "main/video_local.inc"
    with include.open("x") as out:
        out.write(",".join(map(str, data)) + "\n")
    try:
        subprocess.run(["./tools/firmware.sh", "cn", "build"], cwd=tree, check=True)
        image = (tree / "build-cn/rig-hover.bin").read_bytes()
        if len(image) >= 0x3F0000 or image.count(data) != 1:
            raise RuntimeError("Check firmware size and pairing")
    finally:
        include.unlink(missing_ok=True)
    print("Private firmware built. Keep the image and build tree off Git.")


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, help="local copy of the pinned codeload archive")
    parser.add_argument(
        "--prepare-only", action="store_true", help="stop after applying the source patch"
    )
    args = parser.parse_args()
    STATE.mkdir(mode=0o700, exist_ok=True)
    tree = STATE / "board"
    prepare(tree, args.archive)
    print("Prepared RIG Hover 3.8.9-lab1 sources", flush=True)
    if not args.prepare_only:
        build(tree)
