"""Session tests for overlap between voice detection and asynchronous answers."""

from __future__ import annotations

import asyncio
import time
import unittest
from types import SimpleNamespace
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, Mock

from hover_lime.agent_turn import AgentReply
from hover_lime.dialog import Connection
from hover_lime.relay import Mail, Relay

if TYPE_CHECKING:
    from hover_lime.agent_turn import AgentTurn


class Overlap(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        m = self.m = Mail(task_route=True)
        m.post_notice = AsyncMock()
        voice = SimpleNamespace(transcribe=bytes.decode, speak=lambda _: bytes(3840))
        r = Relay({}, voice, m)
        r.local_chat = SimpleNamespace(ask=AsyncMock(return_value=["task"]))
        r.event = Mock()
        ws = self.ws = SimpleNamespace(closed=False, send_json=AsyncMock(), send_bytes=AsyncMock())
        c = self.c = m.conn = Connection(r, ws, "mock")
        c.start()
        c.tools.ready = True
        c.tools.names = {"self.robot.move", "self.robot.stop"}
        c.tools.call = AsyncMock(return_value="true")
        m.window.enable("both", session=True)
        self.chat = c.chat

    async def asyncTearDown(self) -> None:
        await self.c.cancel()

    async def ask(self, kind: str = "task") -> AgentTurn:
        self.chat.worker.ask.return_value = [kind]
        self.c.submit("问Syfo一个问题？".encode())
        await self.c.decoder
        async with asyncio.timeout(2):
            while not self.m.attended.active or not self.m.attended.active.published:
                await asyncio.sleep(0.005)
        t = self.m.attended.active
        self.claim = t.claim(t.notice())
        return t

    async def followup(
        self, text: str = "还在吗？", outcome: tuple[str, ...] = ("chat", "我在。")
    ) -> None:
        self.c.last_words_end = time.monotonic() - 5
        self.chat.worker.ask.return_value = list(outcome)
        self.c.submit(text.encode())
        await self.c.decoder
        await self.c.active
        self.c.idle -= 2

    def sentences(self) -> list[str]:
        return [
            x.args[0]["text"]
            for x in self.ws.send_json.await_args_list
            if x.args[0].get("state") == "sentence_start"
        ]

    async def deliver(self) -> None:
        self.c.idle -= 2
        reply = self.chat.ready()
        self.assertIsInstance(reply, AgentReply)
        await self.c.answer("", time.monotonic(), 0, reply)
        self.assertIsNone(self.chat.ready())
        self.assertEqual(self.sentences().count("回话。"), 1)
        self.assertIn("语音已发往小车", self.chat.orders[0]["state"])

    async def test_reply_accepted_during_speech(self) -> None:
        t = await self.ask()
        self.c.listening()
        self.assertTrue(t.finish("回话。")["ok"])
        await asyncio.sleep(0.01)
        await self.followup()
        self.assertEqual(self.sentences(), ["我在。"])
        await self.deliver()
        self.assertIn("error", t.finish("再播。"))

    async def test_reply_after_independent_question(self) -> None:
        t = await self.ask()
        self.assertIn("forward", self.claim["tools"])
        await self.followup()
        self.assertFalse(t.describe()["tools"])
        self.assertIsNone(t.describe()["scope"])
        self.assertIn("error", await t.step(1, "forward", 1))
        self.c.tools.call.assert_not_awaited()
        self.assertTrue(t.finish("回话。")["ok"])
        await self.chat.live_job
        await self.deliver()
        self.m.post_notice.assert_awaited_once()

    async def test_consult_ack_and_talk(self) -> None:
        t = await self.ask("consult")
        self.assertFalse(self.claim["tools"])
        self.assertIsNone(self.claim["scope"])
        await self.c.active
        self.assertIn("Syfo", self.sentences()[0])
        self.c.playing = True
        self.assertTrue(t.finish("回话。")["ok"])
        await self.chat.live_job
        self.assertIsNone(self.chat.ready())
        self.c.playing = False
        await self.deliver()

    async def test_stop_before_finish(self) -> None:
        t = await self.ask()
        await self.followup()
        await self.followup("停。")
        self.assertFalse(self.chat.pending())
        self.assertIn("error", t.finish("回话。"))
        self.assertFalse(self.m.window.session)
        self.assertNotIn("回话。", self.sentences())

    async def test_cancel_before_finish(self) -> None:
        t = await self.ask()
        await self.followup("不用等了。", ("cancel_voice",))
        self.assertIn("error", t.finish("回话。"))
        self.assertFalse(self.chat.pending())

    async def test_expired_never_plays(self) -> None:
        t = await self.ask()
        await self.followup()
        self.assertTrue(t.finish("回话。")["ok"])
        await self.chat.live_job
        self.chat.live_reply.until = time.monotonic() - 1
        self.assertIsNone(self.chat.ready())
        self.assertFalse(self.chat.pending())
        self.assertNotIn("回话。", self.sentences())

    async def test_disconnect_discards(self) -> None:
        t = await self.ask()
        await self.followup()
        self.assertTrue(t.finish("回话。")["ok"])
        await self.chat.live_job
        await self.c.cancel()
        self.assertIsNone(self.chat.ready())
        self.assertFalse(self.chat.orders)
        self.assertNotIn("回话。", self.sentences())

    async def test_accepted_then_abort(self) -> None:
        t = await self.ask()
        await self.followup()
        self.assertTrue(t.finish("回话。")["ok"])
        await self.chat.live_job
        await self.c.reset()
        self.assertIsNone(self.chat.ready())
        self.assertNotIn("回话。", self.sentences())

    async def test_tool_order_not_retained(self) -> None:
        t = await self.ask()
        t.steps.append({"action": "forward", "ok": True})
        await self.followup()
        self.assertIn("error", t.finish("回话。"))
        self.assertFalse(self.chat.pending())
        self.c.tools.call.assert_not_awaited()

    async def test_spoken_reply_cancelled_while_playing(self) -> None:
        t = await self.ask()
        await self.followup()
        self.assertTrue(t.finish("回话。")["ok"])
        await self.chat.live_job
        self.ws.send_bytes.side_effect = asyncio.CancelledError
        with self.assertRaises(asyncio.CancelledError):
            await self.c.answer("", time.monotonic(), 0, self.chat.ready())
        self.assertIsNone(self.chat.ready())
        self.assertNotIn("已发往", self.chat.orders[0]["state"])
