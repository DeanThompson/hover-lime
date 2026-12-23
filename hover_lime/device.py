"""Hover commissioning. Physical presence required. Config sector backup, readback and restore."""

from __future__ import annotations

import contextlib
import hashlib
import ipaddress
import json
import os
import re
import struct
import subprocess
import sys
from typing import TYPE_CHECKING, TypeVar

import esptool as esp
from serial.tools.list_ports import comports

from hover_lime.answer import DEFAULT, rpc
from hover_lime.routing import NVS, SIZE, check, crc, partition, patch, picks, scan, sectors

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path
    from typing import Any

    from hover_lime.contracts import Json


T = TypeVar("T")


def digest(b: bytes | bytearray) -> str:
    return hashlib.sha256(b).hexdigest()


def save(path: Path, data: bytes | bytearray) -> None:
    with path.open("xb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    check(path.read_bytes() == data, "file verification")


def selected(boot: bytes | bytearray) -> int:
    # IDF stores two independent ota_select entries. Factory-erased means slot 0.
    seqs = []
    for off in (0, 4096):
        (seq,) = struct.unpack_from("<I", boot, off)
        if seq == 0xFFFFFFFF:
            continue
        state, tag = struct.unpack_from("<II", boot, off + 24)
        if state in (3, 4):
            continue
        check(tag == crc(boot[off : off + 4]) and seq != 0, "boot record")
        seqs.append(seq)
    return (max(seqs or [1]) - 1) % 2


def app_info(data: bytes | bytearray) -> tuple[str, str]:
    check(data[0] == 0xE9 and data[32:36] == bytes.fromhex("3254cdab"), "app metadata")
    version = data[48:80].split(b"\0")[0].decode("ascii")
    name = data[80:112].split(b"\0")[0].decode("ascii")
    check(
        re.fullmatch(r"[\w.-]{1,31}", name) and re.fullmatch(r"[\w.-]{1,31}", version),
        "unexpected metadata",
    )
    return name, version


def url(c: Json) -> str:
    addr = ipaddress.ip_address(c["ip"])
    check(
        addr.version == 4
        and addr.is_private
        and not addr.is_loopback
        and not addr.is_unspecified
        and not addr.is_multicast,
        "not on LAN",
    )
    check(
        re.fullmatch("[a-zA-Z0-9_-]{24,48}", c["slot"]) and 1024 <= c["port"] < 65536,
        "pairing config",
    )
    if c.get("mdns"):
        check(
            bool(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]{0,62}\.local", c["mdns"])), "invalid host"
        )
        return f"http://{c['mdns']}:8194/ota/{c['slot']}"
    return f"http://{addr}:{c['port']}/ota/{c['slot']}"


def quiet(fn: Callable[..., T], *args: Any, **kwargs: Any) -> T:
    # Neither raw contents nor device identifiers belong in terminal output.
    with (
        open(os.devnull, "w") as f,
        contextlib.redirect_stdout(f),
        contextlib.redirect_stderr(f),
    ):
        return fn(*args, **kwargs)


def run(action: str, port: str) -> None:
    os.umask(0o077)
    check(action in ("inspect", "install", "restore"), "operation")
    check(
        DEFAULT.stat().st_mode & 0o077 == 0 and DEFAULT.stat().st_uid == os.getuid(),
        "state folder permissions",
    )
    cfg = DEFAULT / "config.json"
    c = json.loads(cfg.read_text())
    expected = (DEFAULT / "expected.sha256").read_text().strip()
    candidates = [
        p.device
        for p in comports()
        if (p.vid, p.pid) == (0x1A86, 0x55D3) and p.device.startswith("/dev/cu.usbmodem")
    ]
    check(candidates == [port], "require one matching USB serial bridge")
    backup = DEFAULT / "original.nvs"
    manifest = DEFAULT / "backup.json"
    if action != "inspect":
        check(backup.exists() and manifest.exists(), "missing original backup")
        meta = json.loads(manifest.read_text())
        original = backup.read_bytes()
        check(
            digest(original) == meta["hash"] and meta["device_hash"] == expected,
            "backup mismatch",
        )
    if action == "install":
        check(
            rpc(DEFAULT, op="status")["mode"] in ("webhook", "local"), "voice service not running"
        )
        check(
            subprocess.check_output(["ipconfig", "getifaddr", "en0"], text=True).strip() == c["ip"],
            "LAN address changed",
        )
        check(
            rpc(DEFAULT, op="status").get("bound")
            == digest(json.dumps(c, sort_keys=True).encode()),
            "running service has different config",
        )
        url(c)
    with quiet(esp.detect_chip, port=port, baud=115200, connect_attempts=3) as rom:
        check(rom.CHIP_NAME == "ESP32-S3", "chip mismatch")
        security = quiet(rom.get_security_info)
        check(
            not security["flags"] & 5 and not security["flash_crypt_cnt"].bit_count() % 2,
            "protected device, stop",
        )
        mac = ":".join(f"{n:02x}" for n in quiet(rom.read_mac, "BASE_MAC"))
        check(digest(mac.encode()) == expected, "console device does not match")
        print("ESP32-S3 and console device match", flush=True)
        chip = quiet(esp.run_stub, rom)
        quiet(esp.attach_flash, chip)
        check(quiet(esp.detect_flash_size, chip) == "16MB", "flash size")

        def read(addr: int, n: int) -> bytes:
            return quiet(esp.read_flash, chip, addr, n, no_progress=True)

        tab = read(0x8000, 4096)
        parts = partition(tab)
        slot = selected(read(0xD000, 8192))
        addr, _size = parts[f"ota_{slot}"][2:4]
        name, version = app_info(read(addr, 256))
        print("Project", name, "version", version, "slot", slot, flush=True)
        check("hover" in name.lower(), "wrong app")
        current = read(NVS, SIZE)
        check(len(current) == SIZE and read(NVS, SIZE) == current, "unstable NVS read")
        if action == "inspect":
            check(
                not backup.exists() and not manifest.exists(),
                "backup exists, reuse original",
            )
            save(backup, current)
            save(
                manifest,
                json.dumps(
                    {
                        "hash": digest(current),
                        "device_hash": expected,
                        "table": digest(tab),
                        "bridge": digest(port.encode()),
                        "name": name,
                        "version": version,
                    }
                ).encode(),
            )
            print("Saved double-read verified settings backup", flush=True)
            es, ns, _ = scan(current)
            print("Routing keys present:", [k.key.decode() for k in picks(es, ns)])
            c["device"] = mac
            c["ip"] = subprocess.check_output(["ipconfig", "getifaddr", "en0"], text=True).strip()
            draft = patch(current, url(c))
            print("Candidate edit verified. Sectors:", len(sectors(current, draft)))
            newcfg = DEFAULT / "next.json"
            save(newcfg, json.dumps(c).encode())
            print("Read only. No writes or boot command.")
            return
        check(
            meta["bridge"] == digest(port.encode())
            and meta["table"] == digest(tab)
            and meta["version"] == version
            and meta["name"] == name,
            "firmware changed",
        )
        if action == "install":
            check(
                c["device"] == mac and current == original,
                "identity or NVS changed since backup",
            )
            check(version in ("3.8.8", "3.8.9"), "review firmware version first")
            wanted = patch(current, url(c))
        else:
            wanted = original
        edits = sectors(current, wanted)
        check(
            all(NVS <= offset < NVS + SIZE and len(buf) == 4096 for offset, buf in edits),
            "sector guard",
        )
        if edits:
            quiet(esp.write_flash, chip, edits, no_progress=True)
        check(read(NVS, SIZE) == wanted, "readback failed, do not reboot")
        print(action, "verified", len(edits), "settings sectors. No auto boot.")


if __name__ == "__main__":
    if len(sys.argv) != 4 or sys.argv[3] != "--attended":
        sys.exit(
            "Use only with the owner present and supporting the body. inspect|install|restore PORT --attended"
        )
    try:
        run(sys.argv[1], sys.argv[2])
    except (esp.FatalError, OSError) as e:
        print(
            "Transport failed:",
            type(e).__name__,
            str(e).splitlines()[0][:180],
            file=sys.stderr,
        )
        sys.exit(2)
