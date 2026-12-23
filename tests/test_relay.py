from __future__ import annotations

import asyncio
import hashlib
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from hover_lime import routing
from hover_lime.device import app_info, selected
from hover_lime.relay import Mail, setup
from hover_lime.speech import Endpoint, Opus


class Checks(unittest.IsolatedAsyncioTestCase):
    async def test_exactly_once(self) -> None:
        box = Mail()
        wait = asyncio.create_task(box.ask("demo", "foo"))
        await asyncio.sleep(0)
        turn = next(iter(box.pending))
        self.assertIn("error", box.local({"turn": "wrong", "answer": "no"}))
        self.assertIn("error", box.local({"turn": turn, "answer": "A" * 141}))
        self.assertTrue(box.local({"turn": turn, "answer": "OK"})["ok"])
        self.assertIn("error", box.local({"turn": turn, "answer": "duplicate"}))
        self.assertEqual(await wait, "OK")
        self.assertFalse(box.pending)

    async def test_timeout(self) -> None:
        box = Mail(timeout=0.02)
        wait = asyncio.create_task(box.ask("demo", "foo"))
        await asyncio.sleep(0)
        turn = next(iter(box.pending))
        with self.assertRaises(asyncio.TimeoutError):
            await wait
        self.assertIn("error", box.local({"turn": turn, "answer": "late"}))
        self.assertFalse(box.pending)

    async def test_cancel(self) -> None:
        box = Mail()
        wait = asyncio.create_task(box.ask("demo", "foo"))
        await asyncio.sleep(0)
        with self.assertRaises(RuntimeError):
            await box.ask("demo", "second")
        wait.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await wait
        self.assertFalse(box.pending)

    async def test_webhook_receipt(self) -> None:
        box = Mail("https://example.invalid/test", "test", "#example")
        box.pending["unit"] = ({}, asyncio.get_running_loop().create_future())
        for bad in [
            {"room": "#other", "sent": True},
            {"room": "#example", "sent": False},
        ]:
            self.assertIn("error", box.local(dict(turn="unit", answer="no", **bad)))
        self.assertFalse(box.pending["unit"][1].done())

    def test_bench_binding(self) -> None:
        for addr in ("0.0.0.0", "8.8.8.8", "192.168.3.2"):
            with self.assertRaises(ValueError):
                setup({"ip": addr}, True)

    def test_wake_noise(self) -> None:
        from hover_lime.relay import noise

        for word in ["The.", "Yeah.", "...", "嗯。"]:
            self.assertTrue(noise(word))
        for word in ["你是谁？", "西瓜", "不", "Hello"]:
            self.assertFalse(noise(word))

    def test_silence(self) -> None:
        op = Opus()
        vad = Endpoint()
        for f in op.frames(bytes(64000)):
            self.assertIsNone(vad.feed(op.unpack(f)))
        self.assertIsNone(vad.finish())

    def test_routes(self) -> None:
        with tempfile.TemporaryDirectory(dir=".") as tmp:
            p = Path(tmp)
            (p / "settings.csv").write_text(
                "key,type,encoding,value\nwifi,namespace,,\nssid,data,string,test\nmqtt,namespace,,\nendpoint,data,string,example.invalid\nother,namespace,,\nx,data,i32,42\n"
            )
            subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "esp_idf_nvs_partition_gen",
                    "generate",
                    "settings.csv",
                    "before.bin",
                    "0x4000",
                ],
                cwd=tmp,
                check=True,
                stdout=subprocess.DEVNULL,
            )
            original = (p / "before.bin").read_bytes()
            url = "http://127.0.0.1:18194/ota/only-a-test-0123456"
            after = routing.patch(original, url)
            entries, _ns, _active = routing.scan(after)
            self.assertEqual(
                [e.key for e in entries],
                [b"wifi", b"ssid", b"mqtt", b"other", b"x", b"ota_url"],
            )
            self.assertTrue(after[entries[-1].pos + 32 :].startswith(url.encode() + b"\0"))
            self.assertEqual(len(routing.sectors(original, after)), 1)
            restored = bytearray(after)
            for offset, data in routing.sectors(after, original):
                pos = offset - routing.NVS
                restored[pos : pos + 4096] = data
            self.assertEqual(bytes(restored), original)
            with self.assertRaises(ValueError):
                routing.patch(after, url)
            for i in (8, 29, 68, 110):
                corrupt = bytearray(original)
                corrupt[i] ^= 2
                with self.assertRaises(ValueError):
                    routing.patch(bytes(corrupt), url)

    def test_partitions(self) -> None:
        rows = [
            ("nvs", 1, 2, 0x9000, 0x4000),
            ("otadata", 1, 0, 0xD000, 0x2000),
            ("ota_0", 0, 16, 0x20000, 0x3F0000),
            ("ota_1", 0, 17, 0x410000, 0x3F0000),
        ]
        head = b"".join(
            struct.pack("<HBBII16sI", 0x50AA, t, s, a, n, k.encode(), 0) for k, t, s, a, n in rows
        )
        tab = (head + b"\xeb\xeb" + b"\xff" * 14 + hashlib.md5(head).digest()).ljust(4096, b"\xff")
        self.assertEqual(len(routing.partition(tab)), 4)
        with self.assertRaises(ValueError):
            routing.partition(tab[:5] + b"\x00" + tab[6:])
        rec = bytearray(b"\xff" * 8192)
        self.assertEqual(selected(rec), 0)
        struct.pack_into("<I", rec, 4096, 2)
        struct.pack_into("<II", rec, 4096 + 24, 2, routing.crc(rec[4096:4100]))
        self.assertEqual(selected(rec), 1)
        fake = bytearray(256)
        fake[0] = 0xE9
        fake[32:36] = bytes.fromhex("3254cdab")
        fake[48:53] = b"3.8.9"
        fake[80:89] = b"rig-hover"
        self.assertEqual(app_info(fake), ("rig-hover", "3.8.9"))


if __name__ == "__main__":
    unittest.main()


class WifiTests(unittest.IsolatedAsyncioTestCase):
    def test_private_wifi(self) -> None:
        from unittest.mock import patch

        from hover_lime import relay

        for addr in (
            "192.168.0.4",
            "10.1.2.3",
            "172.20.10.2",
            "127.0.0.1",
            "169.254.1.2",
            "8.8.8.8",
            "",
        ):
            with patch.object(relay.subprocess, "check_output", return_value=addr):
                self.assertEqual(
                    relay.wifi_address(), addr if addr.startswith(("192.", "10.", "172.")) else None
                )

    async def test_rebind(self) -> None:
        from unittest.mock import AsyncMock, patch

        from hover_lime import relay

        mail = relay.Mail()
        r = relay.Relay(dict(ip="192.168.1.1", port=18194), None, mail)
        sites = relay.WifiSites(r, None, None)
        with patch.object(relay.web, "TCPSite", side_effect=lambda *a: AsyncMock()) as bind:
            await sites.sync("192.168.1.1")
            first = sites.primary
            await sites.sync("192.168.1.1")
            self.assertEqual(bind.call_count, 2)
            mail.window.enable("both")
            await sites.sync(None)
            first.stop.assert_awaited_once()
            self.assertFalse(mail.window.remaining())
            self.assertIsNone(mail.lan_ip)
            await sites.sync("10.1.2.3")
            self.assertEqual(r.c["ip"], "10.1.2.3")
            self.assertEqual(mail.name_port, 8194)
            self.assertEqual(bind.call_count, 4)
