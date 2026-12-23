"""In-memory rehearsal on the saved snapshot. No serial or firmware write path."""

from __future__ import annotations

import io
import struct

from esptool.bin_image import ESP32S3FirmwareImage

from firmware.snapshot import candidate, check, d, fw
from firmware.verify_saved import backup

PAGE = 4096
APP = 0x410000
B_END = 0x800000
RECORD = 0xE000


def record(state: int) -> bytes:
    seq = struct.pack("<I", 2)
    return (seq + b"\xff" * 20 + struct.pack("<II", state, d.crc(seq))).ljust(PAGE, b"\xff")


def build(b: bytes) -> bytes:
    check(d.selected(b[0xD000:0xF000]) == 0, "current slot")
    check(struct.unpack_from("<I20xI", b, 0xD000) == (1, 2), "original boot selection")
    check(
        b[RECORD : RECORD + PAGE] == b"\xff" * PAGE and b[APP:B_END] == b"\xff" * (B_END - APP),
        "reserve occupied",
    )
    check(d.app_info(b[0x20000:0x20100]) == ("rig-hover", "3.8.9"), "wrong source")
    check(
        b[0x20090:0x200B0].split(b"\0")[0] == candidate[144:176].split(b"\0")[0] == b"v5.5.3",
        "IDF mismatch",
    )
    original = ESP32S3FirmwareImage(io.BytesIO(b[:0x8000]))
    check(
        original.checksum == original.calculate_checksum()
        and original.stored_digest == original.calc_digest,
        "loader validation",
    )
    local = (fw / "bootloader/bootloader.bin").read_bytes()
    # Only the date/time field of the boot descriptor, checksum and appended digest differ.
    check(
        original.data_length == len(local) - 32
        and b[:72] == local[:72]
        and b[92 : len(local) - 33] == local[92:-33],
        "loader executable mismatch",
    )
    check(
        b[0x800000:] == (fw / "board_assets.bin").read_bytes().ljust(0x800000, b"\xff"),
        "resource mismatch",
    )
    for source in [b[0x20000:0x410000], candidate]:
        obj = ESP32S3FirmwareImage(io.BytesIO(source))
        check(
            obj.chip_id == 9
            and obj.calculate_checksum() == obj.checksum
            and obj.stored_digest == obj.calc_digest,
            "image check",
        )
    staged = candidate.ljust((len(candidate) + PAGE - 1) // PAGE * PAGE, b"\xff")
    check(APP + len(staged) <= B_END, "size mismatch")
    return staged


def test(b: bytes) -> None:
    staged = build(b)
    mirror = bytearray(b)

    def selected() -> int:
        return d.selected(mirror[0xD000:0xF000])

    def put(state: int) -> None:
        mirror[RECORD : RECORD + PAGE] = record(state)

    for n in [1, PAGE, len(staged) // 2, len(staged)]:
        mirror[APP : APP + n] = staged[:n]
        check(selected() == 0, "early selection")
    check(mirror[APP : APP + len(candidate)] == candidate, "stage check")
    put(0)
    check(selected() == 1, "trial")
    check(
        mirror[:RECORD] == b[:RECORD]
        and mirror[RECORD + PAGE : APP] == b[RECORD + PAGE : APP]
        and mirror[APP + len(staged) :] == b[APP + len(staged) :],
        "unrelated changes",
    )
    put(1)
    check(selected() == 1, "pending")
    put(4)
    check(selected() == 0, "aborted")
    put(2)
    check(selected() == 1, "valid")
    mirror[RECORD : RECORD + PAGE] = b[RECORD : RECORD + PAGE]
    check(selected() == 0, "original selector")
    mirror[APP:B_END] = b[APP:B_END]
    check(mirror == b, "exact restore")
    print(
        "PASS host simulation of staged application, delayed selection, abort, valid, selector restore and exact full restore"
    )
    print("PASS matching flash layout, loader executable, IDF version and full assets")


if __name__ == "__main__":
    folder, b = backup()
    test(b)
