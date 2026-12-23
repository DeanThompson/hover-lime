"""In-memory integration tests. Never connect to a board or to a real inbox."""

from __future__ import annotations

import asyncio
import base64
import time
import unittest
from types import SimpleNamespace
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock

from hover_lime.dialog import Connection
from hover_lime.hybrid import Local, validate
from hover_lime.live_view import LiveView
from hover_lime.relay import Mail, Relay

if TYPE_CHECKING:
    from typing import Any

    from hover_lime.contracts import Json


class VisualDialog(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.m = Mail(task_route=True)
        self.m.post_notice = AsyncMock(side_effect=AssertionError("no external calls"))
        r = Relay({}, SimpleNamespace(speak=lambda s: bytes(3840)), self.m)
        r.local_chat = Local(".")
        self.model = r.local_chat.ask = AsyncMock()
        self.c = self.m.conn = Connection(
            r,
            SimpleNamespace(closed=False, send_json=AsyncMock(), send_bytes=AsyncMock()),
            "a" * 24,
        )
        self.c.start()
        self.m.window.enable("both", session=True)
        self.c.tools.call = AsyncMock(side_effect=AssertionError("no device calls"))
        self.chat = self.c.chat

    async def asyncTearDown(self) -> None:
        self.c.tools.call.assert_not_called()
        self.m.post_notice.assert_not_called()
        await self.c.cancel()

    def view(self) -> LiveView:
        v = self.c.live_view = LiveView(self.c)
        v.first.set()
        v.sample(b"fresh")
        return v

    async def test_fresh_order(self) -> None:
        v = self.view()
        now = time.monotonic()
        v.samples.clear()
        for n in range(4):
            v.samples.append((now - 1.6 + n * 0.45, bytes([n])))
        self.assertEqual(v.recent(), [bytes([1]), bytes([2]), b"fresh"])
        v.latest = (now - 1, b"old")
        self.assertFalse(v.recent())
        v.close()
        self.assertIsNone(v.latest)
        self.assertFalse(v.samples)

    async def test_see(self) -> None:
        self.view()
        self.model.side_effect = [["see"], ["visual", "看见一只白狗。"]]
        answer = await self.chat.respond("你看到什么？")
        self.assertIn("白狗", answer)
        self.assertTrue(self.model.await_args_list[0].args[0]["stream"])
        self.assertEqual(
            [base64.b64encode(b"fresh").decode()], self.model.await_args.args[0]["frames"]
        )
        self.assertFalse(self.chat.store)
        self.assertFalse(self.chat.history)

    async def test_no_stream(self) -> None:
        self.model.return_value = ["see"]
        self.assertIn("开始预览", await self.chat.respond("读视频流"))
        self.assertEqual(self.model.await_count, 1)

    async def test_old(self) -> None:
        v = self.view()
        v.latest = (0, b"old")
        self.model.return_value = ["see"]
        self.assertIn("新画面", await self.chat.respond("这里呢"))
        self.assertEqual(self.model.await_count, 1)

    async def test_cancel(self) -> None:
        v = self.view()

        async def model(job: Json) -> list[str]:
            if "frames" not in job:
                return ["see"]
            v.close()
            return ["visual", "机密结果"]

        self.model.side_effect = model
        self.assertIn("已中断", await self.chat.respond("画面是什么"))

    async def test_no_visual_invocation(self) -> None:
        self.view()
        self.model.side_effect = [["see"], ["plan", "forward:5"]]
        self.assertIn("没看清", await self.chat.respond("描述一下画面"))
        self.assertFalse(validate(["visual", "@anyone"]))
        self.assertFalse(validate(["music", "99", "x"]))

    async def test_music_order(self) -> None:
        self.chat.remember("我们在庆祝", "祝贺你。")
        self.model.return_value = ["music", "3", "为你演奏一首。"]
        log = []

        async def play(text: str, *args: Any) -> None:
            log.append(str(text))

        async def song(conn: Connection, title: str) -> None:
            log.append(str(title))

        self.c.play = play
        self.c.player.stream = song
        await self.c.answer("选一首吧", time.monotonic(), 0)
        self.assertEqual(log, ["为你演奏一首。", "正在播放《欢乐颂》"])
        self.assertEqual(len(self.model.await_args.args[0]["messages"]), 3)
        self.assertNotIn("frames", self.model.await_args.args[0])

    async def test_no_song_after_interrupt(self) -> None:
        self.model.return_value = ["music", "3", "祝贺你。"]
        self.c.player.stream = AsyncMock()
        gate = asyncio.Event()

        async def play(*a: Any) -> None:
            gate.set()
            await asyncio.Event().wait()

        self.c.play = play
        self.c.active = asyncio.create_task(self.c.answer("来一首", time.monotonic(), 0))
        await asyncio.wait_for(gate.wait(), 1)
        await self.c.stop_answer()
        self.c.player.stream.assert_not_called()

    async def test_completed_song_new_play(self) -> None:
        c = self.c
        c.player.choose("6")
        c.player.finished = True
        self.chat.last_song = "雨落窗台"
        self.model.return_value = ["music", "9"]
        result = await self.chat.respond("来一首")
        query = self.model.await_args.args[0]
        self.assertFalse(query["resumable"])
        self.assertEqual(6, query["last_index"])
        self.assertIn("已结束", query["state"])
        self.assertIn("像素冒险", result)
        self.assertFalse(c.player.finished)
        self.assertEqual(c.player.pos, 0)

    async def test_resumable_offset(self) -> None:
        c = self.c
        c.player.choose("5")
        c.player.pos = 9600
        self.chat.last_song = "小星星"
        self.model.return_value = ["music", "resume"]
        self.assertIn("小星星", await self.chat.respond("接着放"))
        self.assertTrue(self.model.await_args.args[0]["resumable"])
        self.assertEqual(c.player.pos, 9600)
        self.model.return_value = ["music", "4"]
        self.assertIn("卡农", await self.chat.respond("换一首"))
        self.assertEqual(c.player.pos, 0)

    async def test_completed_history(self) -> None:
        self.model.return_value = ["music", "3"]

        async def song(conn: Connection, title: str) -> None:
            conn.player.finished = True

        self.c.player.stream = song
        await self.c.answer("来一首音乐", time.monotonic(), 0)
        self.assertEqual(self.chat.history[-1]["content"], "已播完《欢乐颂》。")

    async def test_invalid_resume_guard(self) -> None:
        p = self.c.player
        self.assertFalse(p.resumable)
        p.choose("7")
        self.assertFalse(p.resumable)
        p.pos = 14400
        self.assertTrue(p.resumable)
        p.active = True
        self.assertFalse(p.resumable)
        p.active = False
        p.choose("stop")
        self.assertFalse(p.resumable)
        self.assertIn("没有暂停", p.choose("resume"))
