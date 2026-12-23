"""Local verification of already saved data. Does not open the serial port."""

from __future__ import annotations

import io
import json
import re
import struct
from typing import TYPE_CHECKING

from esptool.bin_image import ESP32S3FirmwareImage

from firmware.snapshot import (
    S,
    baseline,
    bundle,
    candidate,
    check,
    curr,
    d,
    fw,
    private,
    rehearse,
    total,
    verify_route,
)

if TYPE_CHECKING:
    from pathlib import Path


def backup() -> tuple[Path, bytes]:
    name = private(bundle / "verified-backup").decode()
    check(re.fullmatch(r"backup-[a-zA-Z0-9_-]+", name), "folder")
    folder = bundle / name
    record = json.loads(private(folder / "record.json"))
    raw = private(folder / "flash.bin")
    check(len(raw) == total and d.digest(raw) == record["flash_sha256"], "full hash")
    baseline()
    parts = curr(raw)
    for n, (_, _, a, k, _) in parts.items():
        check(d.digest(raw[a : a + k]) == record["parts"][n], "partition checksum")
    check(record["candidate_sha256"] == d.digest(candidate), "candidate mismatch")
    verify_route(raw, json.loads(private(S / "config.json")))
    rehearse(raw)
    return folder, raw


def report(folder: Path, raw: bytes) -> None:
    print("PASS private, validated backup and per-partition hashes. Paired configuration retained.")
    for addr, img in [
        (0, "bootloader"),
        (0x20000, "original"),
        (0x410000, "reserve"),
        (-1, "candidate"),
    ]:
        data = candidate if addr < 0 else raw[addr : addr + (0x8000 if addr == 0 else 0x3F0000)]
        if data == b"\xff" * len(data):
            print(img, "erased")
            continue
        if data[0] != 0xE9:
            print(img, "not an app")
            continue
        image = d.quiet(ESP32S3FirmwareImage, io.BytesIO(data))
        check(image.calculate_checksum() == image.checksum, "image checksum " + img)
        check(
            not image.append_digest or image.stored_digest == image.calc_digest,
            "image digest " + img,
        )
        print(
            img,
            "image valid, bytes",
            image.data_length + 32 if image.append_digest else "unknown",
            "chip",
            image.chip_id,
        )
        if addr != 0:
            print(
                img,
                "app",
                d.app_info(data),
                "IDF",
                data[144:176].split(b"\0", 1)[0].decode("ascii", "replace")[:23],
            )
    for off in [0xD000, 0xE000]:
        seq, state, tag = struct.unpack_from("<I20xII", raw, off)
        print(
            "boot record",
            hex(off),
            "blank"
            if raw[off : off + 4096] == b"\xff" * 4096
            else (seq, state, tag == d.crc(raw[off : off + 4])),
        )
    for file, a in [("board_assets.bin", 0x800000), ("bootloader/bootloader.bin", 0)]:
        data = (fw / file).read_bytes()
        print(file, "identical to local build:", data == raw[a : a + len(data)])
    print("PASS local verification")


if __name__ == "__main__":
    report(*backup())
