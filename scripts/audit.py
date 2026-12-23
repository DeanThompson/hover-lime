"""Check the staged tree, not ignored local models. Never print matched values."""

from __future__ import annotations

import hashlib
import re
import subprocess
from pathlib import Path

BLOCKED = re.compile(
    r"(^|/)(?:\.local|\.env[^/]*|private|backup[^/]*|run|build|models|config\.json|next\.json)(?:/|$)"
    r"|\.(?:pem|key|bin|inc|nvs|safetensors|onnx|log|zip|pcm|wav|m4a|mp4)$",
    re.I,
)
PERSONAL = re.compile(
    rb"/[U]sers/[^/\s]+/|/[h]ome/[^/\s]+/|/dev/cu\.usbmodem[0-9A-Za-z]+|"
    rb"(?:whsec_|gh[pousr]_)[a-zA-Z0-9_-]{16,}|-----BEGIN [A-Z ]*PRIVATE KEY-----|"
    rb"https?://(?!example\.invalid)[^\s/]+/api/hooks/[a-f0-9-]{36}"
)
APPROVED = "f3c32f16ad4f505b3e025f47ddc0b09a8fd38edd2139a047b56be59aecf04d79"


def git(*args: str) -> bytes:
    return subprocess.check_output(["git", *args])


def audit() -> None:
    files = git("ls-files", "-z", "--stage").decode().strip("\0").split("\0")
    failures = []
    for line in files:
        metadata, name = line.split("\t", 1)
        mode, oid, stage = metadata.split()
        if mode not in ("100644", "100755") or stage != "0":
            failures.append(name)
            continue
        raw = git("cat-file", "blob", oid)
        if name == "assets/lime.wav" and hashlib.sha256(raw).hexdigest() == APPROVED:
            continue
        if BLOCKED.search(name) or len(raw) > 1024**2 or b"\0" in raw or PERSONAL.search(raw):
            failures.append(name)
        if name.endswith(".md"):
            for link in re.findall(r"\]\(([^)\s]+)\)", raw.decode()):
                if not link.startswith(("https://", "#")):
                    dst = Path(name).parent / link.split("#", 1)[0]
                    if not dst.exists():
                        failures.append(f"{name} (broken link)")
    if failures:
        raise SystemExit("Review staged paths: " + ", ".join(failures))
    print(f"Checked {len(files)} tracked files, including documentation links.")


if __name__ == "__main__":
    audit()
