"""Read-only backup for the supported Hover revision. No command that writes flash.
Requires a fresh, explicit confirmation of presence and support for resets.
The self-test never enumerates ports or uses the actual device.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import TYPE_CHECKING

from hover_lime import device as d
from hover_lime.answer import DEFAULT as S
from hover_lime.answer import rpc
from hover_lime.routing import check, partition, picks, scan

if TYPE_CHECKING:
    from hover_lime.contracts import Digest, Json, Parts, ReadBlock


here = S.parent
fw = here / "board/build-cn"
table = (fw / "partition_table/partition-table.bin").read_bytes().ljust(4096, b"\xff")
candidate = (fw / "rig-hover.bin").read_bytes()
bundle = here / "private"
MiB = 1048576
total = 16 * MiB
os.umask(0o077)


def private(p: Path) -> bytes:
    check(
        p.is_file()
        and not p.is_symlink()
        and p.stat().st_uid == os.getuid()
        and p.stat().st_mode & 0o077 == 0,
        "expected private file",
    )
    return p.read_bytes()


def baseline() -> Json:
    metadata = json.loads(private(S / "backup.json"))
    check(metadata["name"] == "rig-hover" and metadata["version"] == "3.8.9", "unknown baseline")
    check(metadata["hash"] == d.digest(private(S / "original.nvs")), "old backup invalid")
    check(
        metadata["device_hash"] == private(S / "expected.sha256").decode().strip(),
        "identity record",
    )
    check(metadata["table"] == d.digest(table), "unexpected partition table")
    check(
        d.app_info(candidate) == ("rig-hover", "3.8.9-lab1") and len(candidate) < 0x3F0000,
        "candidate",
    )
    check(candidate[-32:] == hashlib.sha256(candidate[:-32]).digest(), "image validation")
    check(
        len(private(S / "preview.key")) == 32 and candidate.count(private(S / "preview.key")) == 1,
        "pair mismatch",
    )
    return metadata


def curr(data: bytes | bytearray) -> Parts:
    check(data[0x8000:0x9000] == table, "partition table differs")
    parts = partition(data[0x8000:0x9000])
    check(parts["assets"][2:] == (0x800000, 8 * MiB, 0), "asset layout")
    check(d.selected(data[0xD000:0xF000]) == 0, "active app changed")
    check(
        d.app_info(data[0x20000:0x20100]) == ("rig-hover", "3.8.9"), "active application mismatch"
    )
    return parts


def verify_route(data: bytes | bytearray, conf: Json) -> None:
    raw = data[0x9000:0xD000]
    entries, names, _ = scan(raw)
    selected = picks(entries, names)
    check(len(selected) == 1 and selected[0].key == b"ota_url", "unexpected route")
    pos = selected[0].pos + 32
    wanted = d.url(conf).encode() + b"\x00"
    check(raw[pos : pos + len(wanted)] == wanted, "name route differs")


def archive(
    dest: Path, read: ReadBlock, device_checksum: Digest, conf: Json | None, report: bool
) -> bytearray:
    head = read(0, 0x21000)
    curr(head)
    if conf is not None:
        verify_route(head, conf)
    check(head == read(0, 0x21000), "unstable header or settings")
    raw = bytearray()
    for i in range(16):
        chunk = read(i * MiB, MiB)
        check(len(chunk) == MiB, "incomplete data")
        # Compare with esptool's independent device-side transfer checksum.
        check(hashlib.md5(chunk).hexdigest() == device_checksum(i * MiB, MiB), "transfer mismatch")
        raw.extend(chunk)
        if report:
            print("Read and verified", i + 1, "MiB of 16", flush=True)
    check(raw[: len(head)] == head and head == read(0, len(head)), "changed during backup")
    parts = curr(raw)
    d.save(dest / "flash.bin", raw)
    check(private(dest / "flash.bin") == raw, "disk verification")
    manifest = {
        "flash_sha256": d.digest(raw),
        "candidate_sha256": d.digest(candidate),
        "active": "ota_0",
        "parts": {k: d.digest(raw[v[2] : v[2] + v[3]]) for k, v in parts.items()},
    }
    d.save(dest / "record.json", json.dumps(manifest, sort_keys=True).encode())
    check(json.loads(private(dest / "record.json")) == manifest, "record readback")
    return raw


def rehearse(raw: bytes | bytearray) -> None:
    # Model writes only on an in-memory copy. Never stage boot-selection data here.
    parts = curr(raw)
    _, _, base, n, _ = parts["ota_1"]
    copy = bytearray(raw)
    length = (len(candidate) + 4095) & ~4095
    check(length <= n and base == 0x410000, "overflow")
    copy[base : base + length] = candidate.ljust(length, b"\xff")
    check(
        copy[:base] == raw[:base] and copy[base + length :] == raw[base + length :], "write range"
    )
    check(
        d.app_info(copy[base : base + 256]) == ("rig-hover", "3.8.9-lab1"), "application slot check"
    )
    check(curr(copy) == parts, "running app unchanged")
    copy[base : base + n] = raw[base : base + n]
    check(copy == raw, "simulated restore failed")


def test() -> None:
    bundle.mkdir(mode=0o700, exist_ok=True)
    # Synthetic flash with a marker in the inactive slot, no actual device content.
    fake = bytearray(b"\xff" * total)
    fake[0x8000:0x9000] = table
    fake[0x20000:0x20100] = candidate[:256]
    fake[0x20030:0x20050] = b"3.8.9".ljust(32, b"\x00")
    fake[0x412378:0x41237C] = b"test"
    with tempfile.TemporaryDirectory(dir=bundle) as tmp:

        def reader(a: int, n: int) -> bytes:
            return bytes(fake[a : a + n])

        def digest(a: int, n: int) -> str:
            return hashlib.md5(reader(a, n)).hexdigest()

        raw = archive(Path(tmp), reader, digest, None, False)
        rehearse(raw)
        for index in (0x8001, 0x20030, 0x20050):
            delta = bytearray(raw)
            delta[index] ^= 1
            try:
                curr(delta)
            except ValueError:
                pass
            else:
                raise AssertionError("mismatch accepted")
    print(
        "PASS local baseline and image, mock full backup, inactive slot overlay, byte-exact restore and mismatch stops"
    )


def onsite(receipt_time: float) -> None:
    meta = baseline()
    bundle.mkdir(mode=0o700, exist_ok=True)
    check(0 <= time.time() - receipt_time <= 120, "fresh onsite confirmation required")
    check(not (bundle / "verified-backup").exists(), "backup already completed")
    check(shutil.disk_usage(bundle).free > 100 * MiB, "disk")
    st = rpc(S, op="status")
    c = json.loads(private(S / "config.json"))
    check(
        st["mode"] in ("local", "webhook")
        and st["task_route"]
        and st["bound"] == d.digest(json.dumps(c, sort_keys=True).encode()),
        "local config changed",
    )
    check(
        not any(
            st[k]
            for k in ("connected", "pending", "attended_seconds", "hardware", "voice_task_pending")
        ),
        "voice busy",
    )
    check(d.digest(c["device"].encode()) == meta["device_hash"], "pairing mismatch")
    ports = [
        p.device
        for p in d.comports()
        if (p.vid, p.pid) == (0x1A86, 0x55D3) and p.device.startswith("/dev/cu.usbmodem")
    ]
    check(len(ports) == 1 and d.digest(ports[0].encode()) == meta["bridge"], "bridge differs")
    check(
        subprocess.run(["lsof", "-nP", ports[0]], capture_output=True).returncode == 1,
        "serial busy",
    )
    dest = Path(tempfile.mkdtemp(dir=bundle, prefix="backup-"))
    print("Starting attended backup. May reset. No flash writes.", flush=True)
    q = d.quiet
    esp = d.esp
    with q(esp.detect_chip, port=ports[0], baud=115200, connect_attempts=3) as rom:
        check(rom.CHIP_NAME == "ESP32-S3", "unexpected chip")
        sec = q(rom.get_security_info)
        check(
            not sec["flags"] & 5 and not sec["flash_crypt_cnt"].bit_count() % 2, "protected device"
        )
        mac = ":".join(f"{n:02x}" for n in q(rom.read_mac, "BASE_MAC"))
        check(
            mac == c["device"] and d.digest(mac.encode()) == meta["device_hash"], "different device"
        )
        chip = q(esp.run_stub, rom)
        q(esp.attach_flash, chip)
        check(q(esp.detect_flash_size, chip) == "16MB", "unexpected size")

        def read(a: int, n: int) -> bytes:
            return q(esp.read_flash, chip, a, n, no_progress=True)

        # Check the known partition table at the original serial speed first.
        check(read(0x8000, 4096) == table, "partition changed")
        print("Verified original partition table at 115200.", flush=True)
        q(chip.change_baud, 460800)
        check(read(0x8000, 4096) == table, "unstable serial link")
        print("Verified serial link.", flush=True)
        blank = b"\xff" * (128 * 1024)
        empty_md5 = hashlib.md5(blank).hexdigest()

        def fetch(a: int, n: int) -> bytes:
            if n != MiB:
                return read(a, n)
            blocks = []
            for offset in range(a, a + n, len(blank)):
                # Do not transfer unprogrammed space over the serial link.
                if q(chip.flash_md5sum, offset, len(blank)) == empty_md5:
                    blocks.append(blank)
                else:
                    blocks.append(read(offset, len(blank)))
            return b"".join(blocks)

        raw = archive(dest, fetch, lambda a, n: q(chip.flash_md5sum, a, n), c, True)
        rehearse(raw)
        d.save(bundle / "verified-backup", dest.name.encode())
        # Keep the backup independent of a launch service or event log.
        print(
            "Verified full private backup. Requesting normal boot of original firmware.", flush=True
        )
        q(chip.hard_reset)
        print("Original restart requested.", flush=True)


if __name__ == "__main__":
    if sys.argv[1:] == ["self-test"]:
        test()
    elif len(sys.argv) == 3 and sys.argv[1] == "attended-backup":
        onsite(float(sys.argv[2]))
    else:
        raise SystemExit("Use self-test or provide the fresh attended backup receipt time")
