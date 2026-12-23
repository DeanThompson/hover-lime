"""Verified, pinned model downloads for the offline runtime."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import tarfile
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING

from hover_lime.paths import MODELS, ROOT, STATE

if TYPE_CHECKING:
    from hover_lime.contracts import FileSpec


specs = [
    (
        "asr",
        "sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2024-07-17",
        "7d1efa2138a65b0b488df37f8b89e3d91a60676e416f515b952358d83dfd347e",
    ),
    (
        "tts",
        "kokoro-int8-multi-lang-v1_1",
        "259c9c8bc906d6078e4e0570421885dabb68b539c2f970fcbb890a58eeaf3e9c",
    ),
]


def speech_files(offline: bool) -> None:
    root = MODELS
    root.mkdir(parents=True, exist_ok=True)
    for kind, name, sha in specs:
        if (root / kind).is_dir():
            continue
        if offline:
            raise FileNotFoundError(kind)
        with tempfile.TemporaryDirectory(dir=root) as temp:
            file = Path(temp) / "model.tar.bz2"
            subprocess.run(
                [
                    "curl",
                    "-fsSL",
                    "--retry",
                    "2",
                    "-o",
                    str(file),
                    f"https://github.com/k2-fsa/sherpa-onnx/releases/download/{kind}-models/{name}.tar.bz2",
                ],
                check=True,
            )
            with open(file, "rb") as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() != sha:
                    raise ValueError("model digest mismatch")
            with tarfile.open(file, "r:bz2") as archive:
                archive.extractall(temp, filter="data")
            (Path(temp) / name).rename(root / kind)


def sha256(file: Path) -> str:
    with file.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def ensure_file(path: Path, spec: FileSpec, url: str, offline: bool) -> None:
    """Support interrupted downloads without trusting file size alone."""

    def valid(candidate: Path) -> bool:
        return (
            candidate.is_file()
            and candidate.stat().st_size == spec["bytes"]
            and sha256(candidate) == spec["sha256"]
        )

    if valid(path):
        return
    if offline or path.exists():
        raise ValueError(
            f"Missing or invalid model file {path.name}. Move invalid files aside and rerun ./lime models."
        )
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(path.name + ".part")
    if part.exists() and part.stat().st_size >= spec["bytes"]:
        if valid(part):
            part.replace(path)
            return
        part.unlink()
    subprocess.run(
        [
            "curl",
            "-fsSL",
            "--retry",
            "3",
            "--connect-timeout",
            "20",
            "-C",
            "-",
            "-o",
            str(part),
            url,
        ],
        check=True,
    )
    if not valid(part):
        raise ValueError(f"Invalid download for {path.name}")
    part.replace(path)


def install(offline: bool, agent: bool) -> None:
    os.umask(0o077)
    speech_files(offline)
    for path, digest in json.loads((ROOT / "requirements/speech-files.json").read_text()).items():
        if sha256(MODELS / path) != digest:
            raise ValueError(f"Speech model mismatch in {path}")
    print("SenseVoice and Kokoro verified", flush=True)
    for folder, item in json.loads((ROOT / "requirements/models.json").read_text()).items():
        if folder == "models/qwen" and not agent:
            continue
        for name, spec in item["files"].items():
            url = f"https://huggingface.co/{item['repo']}/resolve/{item['revision']}/{name}"
            ensure_file(STATE / folder / name, spec, url, offline)
        print(item["repo"], "verified", flush=True)
    from hover_lime.natural import LIME_SHA256

    source = ROOT / "assets/lime.wav"
    dest = MODELS / "voices/lime.wav"
    if not offline and not dest.exists() and sha256(source) == LIME_SHA256:
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, dest)
    if sha256(dest) != LIME_SHA256:
        raise ValueError("Synthetic prompt mismatch")
    print("Lime synthetic prompt verified")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["models", "verify"])
    parser.add_argument(
        "--agent", action="store_true", help="include optional CustomVoice for agent responses"
    )
    args = parser.parse_args()
    install(args.command == "verify", args.agent)
