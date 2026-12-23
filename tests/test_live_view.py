"""Exercise the actual aiohttp and Unix socket routes with synthetic JPEGs and audio."""

from __future__ import annotations

import asyncio
import os
import subprocess
import tempfile
import time
import unittest
from types import SimpleNamespace
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock

from aiohttp import ClientSession, WSMsgType, WSServerHandshakeError
from aiohttp.test_utils import TestServer
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from hover_lime.live_view import valid_jpeg
from hover_lime.relay import Mail, Relay
from hover_lime.speech import Opus

if TYPE_CHECKING:
    from aiohttp import ClientWebSocketResponse

    from hover_lime.contracts import Json


class TestDevice:
    def __init__(self, ws: ClientWebSocketResponse, ticket: str, key: bytes) -> None:
        self.ws = ws
        self.hello = os.urandom(16)
        self.context = ticket.encode() + self.hello
        self.cipher = AESGCM(key)
        self.sequence = 0

    async def receive_str(self, timeout: float) -> str:
        payload = await self.ws.receive_bytes(timeout=timeout)
        self.credit = payload
        self.aad = self.context + self.sequence.to_bytes(4, "big")
        self.sequence += 1
        return self.cipher.decrypt(payload[:12], payload[12:], self.aad + b"C").decode()

    async def send_bytes(self, data: bytes) -> None:
        nonce = os.urandom(12)
        self.packet = nonce + self.cipher.encrypt(nonce, data, self.aad + b"V")
        await self.ws.send_bytes(self.packet)

    async def send_str(self, text: str) -> None:
        await self.send_bytes(text.encode())

    async def close(self) -> None:
        await self.ws.close()


def pattern(n: int = 3, size: int = 240) -> list[bytes]:
    raw = subprocess.check_output(
        [
            "ffmpeg",
            "-nostdin",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            f"testsrc2=size={size}x{size}:rate=10",
            "-frames:v",
            str(n),
            "-c:v",
            "mjpeg",
            "-q:v",
            "4",
            "-f",
            "image2pipe",
            "pipe:1",
        ]
    )
    return [data + b"\xff\xd9" for data in raw.split(b"\xff\xd9") if data]


class Live(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.frames = pattern(100)
        cls.bad = pattern(1, 120)[0]
        assert len(cls.frames) == 100

    async def asyncSetUp(self) -> None:
        self.tmp = self.enterContext(tempfile.TemporaryDirectory(dir="."))
        self.addr = os.path.join(os.path.relpath(self.tmp), "reply.sock")
        self.m = Mail(task_route=True)
        self.r = Relay(
            {"device": "mock", "pair": "test", "discover_tools": True},
            SimpleNamespace(transcribe=lambda _: "", speak=lambda _: bytes(3840)),
            self.m,
        )
        self.key = os.urandom(32)
        self.r.video_cipher = AESGCM(self.key)
        self.r.local_chat = SimpleNamespace(ask=AsyncMock())
        self.s = TestServer(self.r.app)
        await self.s.start_server()
        self.http = ClientSession()
        self.unix = await asyncio.start_unix_server(self.m.handle, self.addr)
        self.viewer = None
        self.audio_packets = 0

    async def asyncTearDown(self) -> None:
        if self.viewer:
            self.viewer.close()
        for sock in (getattr(self, "video", None), getattr(self, "voice", None)):
            if sock:
                await sock.close()
        await self.http.close()
        self.unix.close()
        await self.unix.wait_closed()
        await self.s.close()

    async def connect(self, feature: bool = True) -> None:
        self.voice = await self.http.ws_connect(
            self.s.make_url("/voice"),
            headers={"Device-Id": "mock", "Authorization": "Bearer test", "Protocol-Version": "1"},
        )
        await self.voice.send_json(
            dict(
                type="hello",
                version=1,
                audio_params=self.r.audio,
                features=dict(mcp=True, hover_video_v1=feature),
            )
        )
        self.hello = await self.voice.receive_json(timeout=1)
        # Simulate the operator's explicit camera grant, never an automatic grant.
        self.assertFalse(self.m.window.remaining())
        self.m.window.enable("camera", session=True)

    async def view(self) -> None:
        self.reader, self.viewer = await asyncio.open_unix_connection(self.addr)
        self.viewer.write(b'{"op":"live_view"}\n')
        await self.viewer.drain()

    async def open(self) -> None:
        await self.connect()
        await self.view()
        self.req = await self.control()
        self.assertEqual(self.req["state"], "start")
        self.assertEqual(self.req["session_id"], self.hello["session_id"])
        self.headers = {"Authorization": "Bearer " + self.req["ticket"], "Device-Id": "mock"}
        await self.attach_device()

    async def attach_device(self, device: type[TestDevice] = TestDevice) -> None:
        ws = await self.http.ws_connect(self.s.make_url("/hover-video"), headers=self.headers)
        self.video = device(ws, self.req["ticket"], self.key)
        await ws.send_bytes(self.video.hello)

    async def control(self) -> Json:
        while True:
            msg = await self.voice.receive(timeout=2)
            if msg.type == WSMsgType.BINARY:
                self.assertTrue(Opus().unpack(msg.data))
                self.audio_packets += 1
                continue
            packet = msg.json()
            if packet["type"] == "hover_video":
                return packet

    async def read(self) -> bytes:
        async with asyncio.timeout(2):
            length = int.from_bytes(await self.reader.readexactly(4), "big")
            return await self.reader.readexactly(length) if length else await self.reader.readline()

    async def test_music_and_audio_priority(self) -> None:
        await self.open()
        opus = Opus()
        audio = list(opus.frames(bytes(32000)))
        busy = True

        async def play() -> None:
            nonlocal busy
            await self.m.conn.answer("", time.monotonic(), 0, "模拟音频")
            busy = False

        task = asyncio.create_task(play())
        begin = time.monotonic()
        ticks = []
        for i, frame in enumerate(self.frames):
            self.assertEqual(await self.video.receive_str(timeout=1), "F")
            await self.voice.send_bytes(audio[i % len(audio)])
            t = time.monotonic()
            await self.video.send_bytes(frame)
            self.assertEqual(await self.read(), frame)
            ticks.append(1000 * (time.monotonic() - t))
        await task
        self.assertFalse(busy)
        self.assertEqual(self.m.conn.live_view.frames, 100)
        print(
            "VIDEO_TEST",
            round(99 / (time.monotonic() - begin), 2),
            "fps transport only, p95 ms",
            round(sorted(ticks)[94], 2),
        )
        self.viewer.close()
        self.assertEqual((await self.control())["state"], "stop")
        self.assertFalse(self.voice.closed)
        self.assertGreater(self.audio_packets, 0)
        self.assertTrue(self.m.window.open_for("camera"))

    async def test_offline(self) -> None:
        await self.view()
        self.assertEqual(await self.read(), b"offline\n")

    async def test_compatibility(self) -> None:
        await self.connect(False)
        await self.view()
        self.assertEqual(await self.read(), b"firmware\n")
        self.assertFalse(self.voice.closed)

    async def test_without_camera(self) -> None:
        await self.connect()
        self.m.window.close()
        await self.view()
        self.assertEqual(await self.read(), b"stopped\n")

    async def test_lease_ends_with_view(self) -> None:
        await self.open()
        await self.video.receive_str(timeout=1)
        self.viewer.close()
        self.assertEqual((await self.control())["state"], "stop")
        await asyncio.wait_for(self.reader.read(), 1)
        self.assertIsNone(self.m.conn.live_view)

    async def test_no_second_view(self) -> None:
        await self.open()
        r, w = await asyncio.open_unix_connection(self.addr)
        w.write(b'{"op":"live_view"}\n')
        self.assertEqual(await r.read(), bytes(4) + b"busy\n")
        w.close()

    async def test_session_binding(self) -> None:
        await self.open()
        with self.assertRaises(WSServerHandshakeError):
            await self.http.ws_connect(self.s.make_url("/hover-video"), headers=self.headers)
        await self.voice.close()
        self.assertEqual(await asyncio.wait_for(self.reader.read(), 2), b"")

    async def test_stop(self) -> None:
        await self.open()
        await self.video.receive_str(timeout=1)
        self.m.window.close()
        self.assertEqual((await self.control())["state"], "stop")
        self.assertEqual(await self.reader.read(), b"")

    async def test_bad_frame(self) -> None:
        self.assertTrue(valid_jpeg(self.frames[0]))
        self.assertFalse(valid_jpeg(self.frames[0][:-2]))
        self.assertFalse(valid_jpeg(self.bad))
        await self.open()
        await self.video.receive_str(timeout=1)
        await self.video.send_bytes(self.bad)
        self.assertEqual((await self.control())["state"], "stop")
        self.assertEqual(await self.reader.read(), b"")

    async def test_voice_stop_view(self) -> None:
        await self.open()
        await self.video.receive_str(timeout=1)
        await self.m.conn.answer("青柠，关闭实时预览。", time.monotonic(), 0)
        self.assertEqual((await self.control())["state"], "stop")
        self.assertEqual(await self.reader.read(), b"")
        self.assertFalse(self.voice.closed)

    async def test_keepalive(self) -> None:
        from unittest.mock import patch

        with patch("hover_lime.live_view.KEEPALIVE", 0.12):
            await self.open()
            self.assertEqual(await self.video.receive_str(timeout=1), "F")
            await self.video.send_bytes(self.frames[0])
            self.assertEqual(await self.read(), self.frames[0])
            self.assertEqual((await self.control())["state"], "keepalive")

    async def test_session_limit(self) -> None:
        from unittest.mock import patch

        with patch("hover_lime.live_view.MAX_SECONDS", 0.3):
            await self.open()
            self.assertEqual(await self.video.receive_str(timeout=1), "F")
            await self.video.send_bytes(self.frames[0])
            self.assertEqual(await self.read(), self.frames[0])
            self.assertEqual((await self.control())["state"], "stop")
            self.assertEqual(await self.reader.read(), b"")
            self.assertFalse(self.voice.closed)

    async def test_pause_for_single_photo(self) -> None:
        await self.open()
        for _ in range(3):
            self.assertEqual(await self.video.receive_str(timeout=1), "F")
            await self.video.send_str("busy")
        self.assertEqual(await self.video.receive_str(timeout=1), "F")
        await self.video.send_bytes(self.frames[2])
        self.assertEqual(await self.read(), self.frames[2])
        self.assertFalse(self.voice.closed)

    async def test_key_missing(self) -> None:
        await self.connect()
        self.r.video_cipher = None
        await self.view()
        self.assertEqual(await self.read(), b"key\n")
        self.assertFalse(self.voice.closed)

    async def test_plaintext_not_rendered(self) -> None:
        await self.open()
        await self.video.receive_str(timeout=1)
        await self.video.ws.send_bytes(self.frames[0])
        self.assertEqual((await self.control())["state"], "stop")
        self.assertEqual(await self.reader.read(), b"")

    async def test_out_of_order(self) -> None:
        await self.open()
        await self.video.receive_str(timeout=1)
        await self.video.send_bytes(self.frames[0])
        self.assertEqual(await self.read(), self.frames[0])
        await self.video.receive_str(timeout=1)
        await self.video.ws.send_bytes(self.video.packet)
        self.assertEqual((await self.control())["state"], "stop")
        self.assertEqual(await self.reader.read(), b"")
