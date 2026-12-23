"""Attended Hover update. Default execution is prohibited. Use self-test offline.
Only a fresh on-site instruction authorizing installation may start a trial.
"""

from __future__ import annotations

import hashlib
import json
import os
import select
import subprocess
import sys
import time
from typing import TYPE_CHECKING

from firmware.rehearsal import APP, B_END, PAGE, RECORD, build, record
from firmware.snapshot import S, baseline, bundle, candidate, check, d, private, rpc, verify_route
from firmware.verify_saved import backup

if TYPE_CHECKING:
    from typing import Any

    from hover_lime.contracts import Allow, Flash, Json, Log


os.umask(0o077)
q = d.quiet
esp = d.esp
SETTINGS = 0x9000
BOOT = 0xD000
FIRST = 0x20000


def inspect_local() -> tuple[bytes, Json, bytes]:
    folder, b = backup()
    conf = json.loads(private(S / "config.json"))
    check(d.digest(conf["device"].encode()) == baseline()["device_hash"], "pair")
    return b, conf, build(b)


def idle() -> None:
    st = rpc(S, op="status")
    check(st["mode"] in ("local", "webhook") and st["task_route"], "relay unavailable")
    check(
        not any(
            st[k]
            for k in ("connected", "pending", "attended_seconds", "hardware", "voice_task_pending")
        ),
        "relay in use",
    )


def live_guard() -> None:
    idle()
    conf = json.loads(private(S / "config.json"))
    check(
        rpc(S, op="status")["bound"] == d.digest(json.dumps(conf, sort_keys=True).encode()),
        "wrong relay configuration",
    )
    idle()


class Port:
    def __init__(self, chip: Any) -> None:
        self.chip = chip
        self.chip.WRITE_FLASH_ATTEMPTS = 1

    def get(self, a: int, n: int) -> bytes:
        check(0 < n <= PAGE, "single page reads only")
        return q(esp.read_flash, self.chip, a, n, no_progress=True)

    def same(self, a: int, data: bytes) -> bool:
        return q(self.chip.flash_md5sum, a, len(data)) == hashlib.md5(data).hexdigest()

    def store(self, a: int, data: bytes) -> None:
        q(esp.write_flash, self.chip, [(a, data)], compress=True, no_progress=True, erase_all=False)


def safe_store(io: Flash, a: int, data: bytes, expected: bytes) -> None:
    check(
        (a == APP and data == expected and len(data) % PAGE == 0 and APP + len(data) <= B_END)
        or (a == RECORD and data == record(0) and len(data) == PAGE),
        "out of scope",
    )
    check(io.same(a, b"\xff" * len(data)), "not erased")
    io.store(a, data)
    check(io.same(a, data), "device checksum mismatch")


def protect(io: Flash, b: bytes) -> None:
    for start, end in [(0, SETTINGS), (BOOT, RECORD), (FIRST, APP), (B_END, len(b))]:
        check(io.same(start, b[start:end]), "original firmware, boot, layout or resource mismatch")


def prepare(io: Flash, b: bytes, conf: Json, staged: bytes, log: Log, allow: Allow) -> None:
    protect(io, b)
    check(
        io.same(RECORD, b[RECORD : RECORD + PAGE]) and io.same(APP, b[APP:B_END]), "reserve changed"
    )
    nvs = b"".join(io.get(a, PAGE) for a in range(SETTINGS, BOOT, PAGE))
    check(io.same(SETTINGS, nvs), "current settings read unstable")
    verify_route(bytes(SETTINGS) + nvs, conf)
    guard = io.get(0xF000, PAGE)
    check(io.same(0xF000, guard), "phy data")
    log("before-settings", nvs)
    log("before-phy", guard)
    check(allow("stage"), "stage canceled before any flash writes")
    log("stage-start", d.digest(staged).encode())
    safe_store(io, APP, staged, staged)
    check(io.same(APP, candidate), "candidate integrity")
    check(io.same(APP, staged + b[APP + len(staged) : B_END]), "reserve verification")
    check(io.get(APP, 256) == candidate[:256], "new program header")
    protect(io, b)
    check(io.same(SETTINGS, nvs) and io.same(0xF000, guard), "settings changed")
    check(io.get(RECORD, PAGE) == b[RECORD : RECORD + PAGE], "unexpected choice")
    log("stage-verified", d.digest(staged).encode())
    check(allow("activate"), "not activated")
    check(
        io.same(APP, staged) and io.same(BOOT, b[BOOT : BOOT + 2 * PAGE]), "pre-activation mismatch"
    )
    log("activation-start", record(0)[:32])
    safe_store(io, RECORD, record(0), staged)
    check(io.same(BOOT, b[BOOT:RECORD] + record(0)), "selector mismatch")
    check(
        io.get(RECORD, PAGE) == record(0) and io.get(BOOT, PAGE) == b[BOOT:RECORD],
        "selector readback failed",
    )
    check(io.same(SETTINGS, nvs) and io.same(0xF000, guard), "settings changed")
    log("activation-verified", b"ok")


def operate(stamp: float) -> None:
    b, c, staged = inspect_local()
    dest = bundle / "trial-1"
    check(not dest.exists(), "existing trial or journal, inspect instead of repeating")
    live_guard()
    ports = [
        p.device
        for p in d.comports()
        if (p.vid, p.pid) == (0x1A86, 0x55D3) and p.device.startswith("/dev/cu.usbmodem")
    ]
    check(
        len(ports) == 1 and d.digest(ports[0].encode()) == baseline()["bridge"],
        "bridge absent, changed or ambiguous",
    )
    check(
        subprocess.run(["lsof", "-nP", ports[0]], capture_output=True).returncode == 1,
        "serial busy",
    )
    check(
        0 <= time.time() - stamp < 120 and sys.stdin.isatty(),
        "fresh attended install approval and interactive terminal required",
    )
    dest.mkdir(mode=0o700)

    def log(name: str, data: bytes) -> None:
        d.save(dest / name, data)
        if name not in ("before-settings", "before-phy"):
            print(name, flush=True)

    def allow(name: str) -> bool:
        idle()
        if name == "stage":
            print(
                "Matched device, original program, empty reserve and local configuration.",
                flush=True,
            )
            return True
        print(
            "Awaiting operator check before activation. No input leaves the original active.",
            flush=True,
        )
        if not select.select([sys.stdin], [], [], 90)[0]:
            return False
        if sys.stdin.readline().strip() != "select-verified-trial":
            return False
        idle()
        return True

    with q(esp.detect_chip, port=ports[0], baud=115200, connect_attempts=2) as rom:
        check(rom.CHIP_NAME == "ESP32-S3", "chip")
        sec = q(rom.get_security_info)
        check(
            not sec["flags"] & 5 and not sec["flash_crypt_cnt"].bit_count() % 2,
            "device protection active",
        )
        mac = ":".join(f"{n:02x}" for n in q(rom.read_mac, "BASE_MAC"))
        check(
            mac == c["device"] and d.digest(mac.encode()) == baseline()["device_hash"],
            "device identity",
        )
        chip = q(esp.run_stub, rom)
        q(esp.attach_flash, chip)
        check(q(esp.detect_flash_size, chip) == "16MB", "unexpected flash size")
        link = Port(chip)
        try:
            # Read small control pages and checksums at the conservative speed.
            # The official writer uses the ESP ROM stub with compression.
            q(chip.change_baud, 230400)
            prepare(link, b, c, staged, log, allow)
        except BaseException:
            if not (dest / "activation-start").exists():
                if link.same(BOOT, b[BOOT : BOOT + 2 * PAGE]) and link.same(FIRST, b[FIRST:APP]):
                    print(
                        "Confirmed unchanged boot selection, restarting original application.",
                        flush=True,
                    )
                    q(chip.hard_reset)
            raise

        q(chip.hard_reset)
        print("Verified trial selected. Restart requested.", flush=True)


def test() -> None:
    b, c, staged = inspect_local()

    class Mirror:
        def __init__(self, case: str) -> None:
            self.case = case
            self.buf = bytearray(b)
            self.changes: list[int] = []
            if case == "occupied":
                self.buf[APP] = 1
            if case == "old-changed":
                self.buf[FIRST + 128] ^= 1
            if case == "record-used":
                self.buf[RECORD] = 0

        def get(self, a: int, n: int) -> bytes:
            return bytes(self.buf[a : a + n])

        def same(self, a: int, data: bytes) -> bool:
            return self.get(a, len(data)) == data

        def store(self, a: int, data: bytes) -> None:
            self.changes.append(a)
            self.buf[a : a + len(data)] = data
            if a == APP and self.case == "interrupted":
                raise OSError("interrupted")
            if a == APP and self.case == "corrupt":
                self.buf[APP + 8192] ^= 1
            if a == RECORD and self.case == "activation-corrupt":
                self.buf[RECORD + 28] ^= 1

    def permission(case: str) -> Allow:
        return lambda name: case != "cancel" and not (case == "hold" and name == "activate")

    for case in [
        "pass",
        "occupied",
        "old-changed",
        "record-used",
        "interrupted",
        "corrupt",
        "cancel",
        "hold",
        "activation-corrupt",
    ]:
        io = Mirror(case)
        notes: dict[str, bytes] = {}
        try:
            prepare(
                io,
                b,
                c,
                staged,
                notes.__setitem__,
                permission(case),
            )
        except (ValueError, OSError):
            assert case != "pass"
            assert "activation-verified" not in notes
        else:
            assert case == "pass"
        expected = [] if case in ["occupied", "old-changed", "record-used", "cancel"] else [APP]
        if case in ("pass", "activation-corrupt"):
            expected.append(RECORD)
        assert io.changes == expected, (case, io.changes)
        if case not in ("pass", "activation-corrupt", "record-used"):
            assert io.buf[BOOT:0xF000] == b[BOOT:0xF000] and d.selected(io.buf[BOOT:0xF000]) == 0
        if case == "pass":
            assert d.selected(io.buf[BOOT:0xF000]) == 1 and "activation-verified" in notes
            assert (
                io.buf[:RECORD] == b[:RECORD]
                and io.buf[RECORD + PAGE : APP] == b[RECORD + PAGE : APP]
                and io.buf[B_END:] == b[B_END:]
            )
        print("PASS", case)


if __name__ == "__main__":
    if sys.argv[1:] == ["self-test"]:
        test()
    elif len(sys.argv) == 3 and sys.argv[1] == "attended-install":
        operate(float(sys.argv[2]))
    else:
        raise SystemExit("No action")
