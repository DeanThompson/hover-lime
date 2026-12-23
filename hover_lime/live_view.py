"""Paired, opt-in video. Short-lived in-memory samples only while a local viewer is active."""

from __future__ import annotations

import asyncio
import contextlib
import hmac
import os
import secrets
import stat
import time
from collections import deque
from typing import TYPE_CHECKING

from aiohttp import WSMsgType, web
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

if TYPE_CHECKING:
    from pathlib import Path

    from hover_lime.dialog import Connection


LIMIT = 65535
MAX_SECONDS = 295
KEEPALIVE = 40


def valid_jpeg(data: bytes | bytearray) -> bool:
    # Bound decoding dimensions before passing compressed data to the local renderer.
    if (
        not 10 <= len(data) <= LIMIT
        or not data.startswith(b"\xff\xd8")
        or not data.endswith(b"\xff\xd9")
    ):
        return False
    pos = 2
    found = False
    while pos + 4 <= len(data):
        if data[pos] != 255:
            return False
        code = data[pos + 1]
        size = int.from_bytes(data[pos + 2 : pos + 4], "big")
        if size < 2 or pos + 2 + size > len(data):
            return False
        if code == 0xDA:
            return found
        if code in (0xC0, 0xC1, 0xC2):
            if found or size < 11 or data[pos + 4 : pos + 9] != b"\x08\x00\xf0\x00\xf0":
                return False
            found = True
        elif code not in (0xC4, 0xDB, 0xDD, 0xFE) and not 0xE0 <= code <= 0xEF:
            return False
        pos += size + 2
    return False


def load_video_key(path: Path) -> AESGCM | None:
    try:
        with open(path, "rb", opener=lambda p, flags: os.open(p, flags | os.O_NOFOLLOW)) as f:
            metadata = os.fstat(f.fileno())
            if (
                path.is_symlink()
                or metadata.st_uid != os.getuid()
                or not stat.S_ISREG(metadata.st_mode)
                or metadata.st_mode & 0o077
            ):
                return None
            key = f.read(33)
            return AESGCM(key) if len(key) == 32 else None
    except OSError:
        return None


class LiveView:
    def __init__(self, conn: Connection) -> None:
        self.c = conn
        self.window = conn.tools.window
        self.epoch = self.window.epoch
        self.ticket: str | None = secrets.token_hex(24)
        self.stop = asyncio.Event()
        self.end = time.monotonic() + MAX_SECONDS
        self.ws: web.WebSocketResponse | None = None
        self.out: asyncio.StreamWriter | None = None
        self.prior_question: tuple[float, str] | None = None
        self.frames = 0
        self.first = asyncio.Event()
        self.samples: deque[tuple[float, bytes]] = deque(maxlen=4)
        self.latest: tuple[float, bytes] | None = None

    def sample(self, data: bytes) -> None:
        stamp = time.monotonic()
        self.latest = (stamp, data)
        if not self.samples or stamp - self.samples[-1][0] >= 0.38:
            self.samples.append(self.latest)

    def recent(self) -> list[bytes]:
        now = time.monotonic()
        if not self.valid() or not self.latest or now - self.latest[0] > 0.85:
            return []
        newest = self.latest[0]
        older = [img for at, img in self.samples if now - at <= 1.4 and newest - at >= 0.25]
        return older[-2:] + [self.latest[1]]

    def valid(self) -> bool:
        return (
            self.c.relay.mail.conn is self.c
            and not self.c.ws.closed
            and not self.stop.is_set()
            and self.window.epoch == self.epoch
            and self.window.open_for("camera")
            and time.monotonic() < self.end
        )

    def close(self) -> None:
        self.prior_question = None
        self.samples.clear()
        self.latest = None
        self.stop.set()
        self.ticket = None

    async def watch(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.out = writer
        waiting = asyncio.create_task(reader.read(1))
        stopped = asyncio.create_task(self.stop.wait())
        try:
            await self.c.send("hover_video", state="start", ticket=self.ticket)
            self.c.event("view_requested")
            start = time.monotonic()
            last_ping = start
            while self.valid() and not waiting.done():
                # Reset the board's 120s voice timeout while a real preview is active.
                if self.first.is_set() and time.monotonic() - last_ping >= KEEPALIVE:
                    await asyncio.wait_for(self.c.send("hover_video", state="keepalive"), 1)
                    last_ping = time.monotonic()
                if not self.first.is_set() and time.monotonic() - start > 8:
                    await error(writer, "no_video")
                    break
                done, _ = await asyncio.wait(
                    (waiting, stopped), timeout=0.2, return_when=asyncio.FIRST_COMPLETED
                )
                if done:
                    break
        finally:
            self.close()
            waiting.cancel()
            stopped.cancel()
            await asyncio.gather(waiting, stopped, return_exceptions=True)
            if self.c.relay.mail.conn is self.c and not self.c.ws.closed:
                with contextlib.suppress(OSError, RuntimeError, TimeoutError):
                    await asyncio.wait_for(self.c.send("hover_video", state="stop"), 1)
                self.c.idle = time.monotonic()
            if self.ws:
                with contextlib.suppress(OSError, RuntimeError, TimeoutError):
                    await asyncio.wait_for(self.ws.close(), 1)
            self.c.event("view_closed", frames=self.frames)

    async def receive(self, req: web.Request) -> web.WebSocketResponse:
        if (
            not self.valid()
            or not self.ticket
            or self.ws is not None
            or not hmac.compare_digest(
                req.headers.get("Authorization", "").encode(), ("Bearer " + self.ticket).encode()
            )
        ):
            raise web.HTTPForbidden()
        ticket = self.ticket.encode("ascii")
        self.ticket = None
        cipher = self.c.relay.video_cipher
        if cipher is None:
            raise web.HTTPForbidden()
        ws = self.ws = web.WebSocketResponse(compress=False, max_msg_size=LIMIT, timeout=1)
        misses = 0
        try:
            await ws.prepare(req)
            hello = await ws.receive(timeout=2)
            if hello.type != WSMsgType.BINARY or len(hello.data) != 16:
                return ws
            session = ticket + hello.data
            seq = 0
            while self.valid() and not ws.closed:
                start = time.monotonic()
                aad = session + seq.to_bytes(4, "big")
                seq += 1
                nonce = secrets.token_bytes(12)
                await ws.send_bytes(nonce + cipher.encrypt(nonce, b"F", aad + b"C"))
                msg = await ws.receive(timeout=2.0)
                if not self.valid():
                    break
                if msg.type != WSMsgType.BINARY or len(msg.data) <= 28:
                    break
                data = cipher.decrypt(msg.data[:12], msg.data[12:], aad + b"V")
                if data == b"busy":
                    misses += 1
                    if misses >= 8:
                        break
                    await asyncio.sleep(0.2)
                    continue
                if not valid_jpeg(data):
                    break
                misses = 0
                if self.out is None:
                    break
                self.out.write(len(data).to_bytes(4, "big") + data)
                await asyncio.wait_for(self.out.drain(), 0.5)
                if not self.valid():
                    break
                self.sample(data)
                self.frames += 1
                if not self.first.is_set():
                    self.first.set()
                    self.c.event("view_open")
                # Leave radio and CPU time for the voice path. Never accrue credits.
                period = 0.165 if (self.c.playing or self.c.end.active) else 0.10
                await asyncio.sleep(max(0, start + period - time.monotonic()))
        except (TimeoutError, ConnectionError, RuntimeError, OSError, InvalidTag):
            pass
        finally:
            self.close()
            await ws.close()
        return ws


async def error(writer: asyncio.StreamWriter, code: str) -> None:
    writer.write(bytes(4) + code.encode("ascii") + b"\n")
    await writer.drain()


async def subscribe(
    conn: Connection | None, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
) -> None:
    if not conn or conn.ws.closed:
        return await error(writer, "offline")
    if not getattr(conn, "supports_view", False):
        return await error(writer, "firmware")
    if getattr(conn.relay, "video_cipher", None) is None:
        return await error(writer, "key")
    if not conn.tools.window.open_for("camera"):
        return await error(writer, "stopped")
    if getattr(conn, "live_view", None):
        return await error(writer, "busy")
    view = conn.live_view = LiveView(conn)
    try:
        await view.watch(reader, writer)
    finally:
        conn.live_view = None
