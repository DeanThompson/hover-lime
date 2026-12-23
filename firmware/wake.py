"""Create and verify a separate offline Hover resource image. Never touches a device."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

Assets = dict[str, tuple[int, int, bytes]]
STATE = Path(__file__).resolve().parents[1] / ".local"
HEADER = struct.Struct("<III")
ENTRY = struct.Struct("<32sIIHH")
CAPACITY = 8 * 1024**2
COMMAND = {"command": "ni hao qing ning", "text": "你好青柠", "action": "wake"}
MODELS = ("mn6_cn", "fst")


def ensure(ok: bool, reason: str) -> None:
    if not ok:
        raise ValueError(reason)


def inspect_image(image: bytes) -> dict[str, tuple[int, int, bytes]]:
    """Read the board's mmap index, checking bounds and the upstream checksum."""
    count, checksum, length = HEADER.unpack_from(image)
    ensure(0 < count <= 512 and len(image) == length + HEADER.size <= CAPACITY, "asset length")
    ensure(sum(image[HEADER.size :]) & 0xFFFF == checksum, "asset checksum")
    base = HEADER.size + count * ENTRY.size
    rows = {}
    cursor = 0
    for i in range(count):
        key, size, offset, w, h = ENTRY.unpack_from(image, HEADER.size + i * ENTRY.size)
        name = key.rstrip(b"\0").decode("utf8")
        ensure(name and name not in rows and offset == cursor, "asset index")
        start = base + offset
        ensure(image[start : start + 2] == b"ZZ" and start + 2 + size <= len(image), "asset bounds")
        rows[name] = (w, h, image[start + 2 : start + 2 + size])
        cursor += 2 + size
    ensure(base + cursor == len(image), "unexpected trailing bytes")
    return rows


def assemble(rows: Assets) -> bytes:
    table = bytearray()
    payload = bytearray()
    for name, (w, h, data) in rows.items():
        table.extend(ENTRY.pack(name.encode(), len(data), len(payload), w, h))
        payload.extend(b"ZZ" + data)
    block = table + payload
    ensure(HEADER.size + len(block) <= CAPACITY, "resources too large for this board")
    return HEADER.pack(len(rows), sum(block) & 0xFFFF, len(block)) + block


def pack_speech(board: Path) -> bytes:
    root = board / "managed_components/espressif__esp-sr/model/multinet_model"
    vocab = {
        line.split()[0].removeprefix("▁")
        for line in (root / "mn6_cn/vocab").read_text().splitlines()
        if line.strip()
    }
    ensure(set(COMMAND["command"].split()) <= vocab, "syllable missing in MultiNet vocabulary")
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder)
        for name in MODELS:
            shutil.copytree(root / name, path / name)
        subprocess.run(
            [
                sys.executable,
                str(board / "tools/spiffs_assets/pack_model.py"),
                "-m",
                folder,
                "-o",
                "srmodels.bin",
            ],
            check=True,
        )
        data = (path / "srmodels.bin").read_bytes()
    # Independently verify every packed file against the ESP-SR model directory.
    ensure(struct.unpack_from("<I", data)[0] == len(MODELS), "number of speech models")
    pos = 4
    expected = {
        (n, f.name): f.read_bytes() for n in MODELS for f in (root / n).iterdir() if f.is_file()
    }
    for _ in MODELS:
        raw, count = struct.unpack_from("<32sI", data, pos)
        pos += 36
        model = raw.rstrip(b"\0").decode()
        ensure(model in MODELS, "unexpected speech model")
        for _ in range(count):
            key, start, length = struct.unpack_from("<32sII", data, pos)
            pos += 40
            ensure(
                expected.pop((model, key.rstrip(b"\0").decode())) == data[start : start + length],
                "packed model data",
            )
    ensure(not expected, "model files missing")
    return data


def generate(board: Path) -> tuple[bytes, bytes]:
    build = board / "build-cn"
    original = (build / "board_assets.bin").read_bytes()
    rows = inspect_image(original)
    ensure(assemble(rows) == original, "baseline round trip")
    layout = json.loads(rows["index.json"][2])
    ensure(
        layout["srmodels"] == "srmodels.bin" and "multinet_model" not in layout,
        "unexpected base layout",
    )
    ensure(b"wn9_xiaolutongxue" in rows["srmodels.bin"][2], "expected CN baseline")
    symbols = (build / "rig-hover.map").read_text()
    for sym in ("CustomWakeWord10Initialize", "esp_mn_handle_from_name", "multinet6_get_results"):
        ensure(sym in symbols, "firmware lacks " + sym)
    layout["multinet_model"] = {
        "language": "cn",
        "duration": 3000,
        "threshold": 0.2,
        "commands": [COMMAND],
    }
    changed = rows.copy()
    changed["srmodels.bin"] = (0, 0, pack_speech(board))
    changed["index.json"] = (0, 0, json.dumps(layout, ensure_ascii=False, indent=4).encode())
    candidate = assemble(changed)
    decoded = inspect_image(candidate)
    ensure(
        decoded == changed and json.loads(decoded["index.json"][2]) == layout, "readback mismatch"
    )
    ensure(
        {k for k in decoded if rows[k] != decoded[k]} == {"index.json", "srmodels.bin"},
        "unexpected asset change",
    )
    ensure(len(original) < len(candidate) and assemble(rows) == original, "rollback rehearsal")
    print(
        f"{COMMAND['text']} · {len(decoded) - 2} assets unchanged · {len(candidate)} / {CAPACITY} bytes"
    )
    return original, candidate


def main() -> None:
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--board", type=Path, default=STATE / "board")
    parser.add_argument("--out", type=Path, default=STATE / "wake")
    args = parser.parse_args()
    before, after = generate(args.board.resolve())
    args.out.mkdir(parents=True, exist_ok=False)
    for name, data in [("stock-assets.bin", before), ("lime-assets.bin", after)]:
        target = args.out / name
        target.write_bytes(data)
        ensure(target.read_bytes() == data, "output verification")
        print(name, hashlib.sha256(data).hexdigest())
    print("Offline only. The stock image is a build reference, not a device backup.")


if __name__ == "__main__":
    main()
