"""Real local models and Opus transport, synthetic input and an in-memory Hover."""

from __future__ import annotations

import asyncio
import time
import wave
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, patch

from hover_lime.dialog import Connection
from hover_lime.hybrid import Local
from hover_lime.natural import StreamingVoice
from hover_lime.paths import MODELS, SONGS, STATE
from hover_lime.relay import Mail, Relay
from hover_lime.speech import FRAME, Opus, Speech

if TYPE_CHECKING:
    from typing import Never

    from hover_lime.contracts import Json


class Receiver:
    closed = False

    def __init__(self) -> None:
        self.decoder = Opus()
        self.music = False
        self.frames = 0

    async def send_json(self, data: Json) -> None:
        if data.get("state") == "sentence_start":
            self.music = "正在播放《铃儿响叮当》" in data.get("text", "")

    async def close(self) -> bool:
        return True

    async def receive(self, timeout: float | None = None) -> Never:
        raise RuntimeError("No device")

    async def receive_json(self, *, timeout: float | None = None) -> Never:
        raise RuntimeError("No device")

    async def send_bytes(self, packet: bytes) -> None:
        if len(self.decoder.unpack(packet)) != FRAME * 2:
            raise ValueError("Truncated Opus packet")
        if self.music:
            self.frames += 1


async def perform() -> None:
    engine = Speech(MODELS)
    text = engine.transcribe(engine.speak("播放铃儿响叮当。", sid=8))
    print("Synthetic ASR input decoded as", text, flush=True)
    mail = Mail(task_route=True)
    mail.local_only = True
    notice = AsyncMock(side_effect=RuntimeError("No external requests during rehearsal"))
    relay = Relay({}, engine, mail)
    relay.streamer = StreamingVoice(MODELS / "qwen", "lime")
    # Warm up like the live service.
    async for _ in relay.streamer.chunks("你好。"):
        pass
    worker = relay.local_chat = Local(STATE / "chat")
    try:
        await worker.start()
        receiver = Receiver()
        conn = mail.conn = Connection(relay, receiver, "a" * 24)
        conn.start()
        hardware = AsyncMock(side_effect=RuntimeError("No hardware during rehearsal"))
        try:
            assert conn.chat is not None
            conn.chat.remember("今天是交换礼物的日子。", "其实是我抽中了你，圣诞快乐！")
            with (
                patch.object(mail, "post_notice", notice),
                patch.object(conn.tools, "call", hardware),
            ):
                await asyncio.wait_for(conn.answer(text, time.monotonic(), 0), timeout=90)
            with wave.open(str(SONGS / "1.wav"), "rb") as wav:
                count = (wav.getnframes() + FRAME - 1) // FRAME
            if conn.player.index != 1 or not conn.player.finished or receiver.frames != count:
                raise RuntimeError(f"Song incomplete, got {receiver.frames}/{count} frames")
            notice.assert_not_called()
            hardware.assert_not_called()
            print(f"PASS · 铃儿响叮当 · {count} Opus frames, synthetic input, no hardware")
        finally:
            await conn.cancel()
    finally:
        await worker.close()
