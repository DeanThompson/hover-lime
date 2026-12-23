"""Turn transitions exercised entirely in memory, including a fake wheel controller."""

from __future__ import annotations

import asyncio
import unittest
from types import SimpleNamespace
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock

from hover_lime.dialog import Connection, noise
from hover_lime.hardware import STOP, cached_battery
from hover_lime.relay import Mail, Relay

if TYPE_CHECKING:
    from hover_lime.contracts import Json


MOVE = "self.robot.move"


class Turns(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.mail = Mail()
        self.mail.window.enable("motion")
        self.mail.ask = AsyncMock()
        ws = SimpleNamespace(
            closed=False,
            send_json=AsyncMock(),
            send_bytes=AsyncMock(),
            close=AsyncMock(),
        )
        voice = SimpleNamespace(transcribe=bytes.decode, speak=lambda _: bytes(3840))
        c = self.mail.conn = self.c = Connection(Relay({}, voice, self.mail), ws, "mock")
        c.start()
        self.bridge = self.mail.attended
        c.tools.ready = True
        c.tools.names = {STOP, MOVE}
        self.calls = []
        self.start_move = asyncio.Event()
        self.stopping = asyncio.Event()
        self.allow_move_reply = asyncio.Event()
        self.allow_stop_reply = asyncio.Event()
        self.allow_stop_reply.set()
        self.stop_reply = "已停止"

        async def device(name: str, args: Json, timeout: float) -> str:
            self.calls.append(name)
            if name == MOVE:
                self.start_move.set()
                await self.allow_move_reply.wait()
                return "true"
            self.assertEqual(name, STOP)
            self.stopping.set()
            await self.allow_stop_reply.wait()
            return self.stop_reply

        c.tools.call = device

    async def asyncTearDown(self) -> None:
        self.allow_move_reply.set()
        self.allow_stop_reply.set()
        await self.c.cancel()
        self.mail.ask.assert_not_called()

    async def phrase(self, text: str) -> Json:
        self.c.submit(text.encode())
        await self.c.decoder
        await asyncio.sleep(0.91)
        self.assertIsNotNone(self.bridge.active)
        return self.bridge.active.describe()

    async def test_noise_does_not_poison_choices(self) -> None:
        first = await self.phrase("请往前走。")
        self.c.submit(b"Oh.")
        self.assertIn(
            "error",
            await self.bridge.request(
                {
                    "op": "agent_call",
                    "turn": first["turn"],
                    "step": 1,
                    "action": "forward",
                }
            ),
        )
        await self.c.decoder
        ready = await self.bridge.request({"op": "agent_read", "turn": first["turn"]})
        self.assertIn("forward", ready["tools"])
        self.assertEqual(self.calls, [])

    async def test_answer_during_noise_held_until_quiet(self) -> None:
        t = await self.phrase("你能做什么？")
        self.c.submit(b"Oh.")
        receipt = await self.bridge.request(
            {"op": "agent_finish", "turn": t["turn"], "answer": "我可以查电量。"}
        )
        self.assertEqual(receipt, {"ok": True})
        self.assertFalse(self.c.ws.send_bytes.called)
        await self.c.decoder
        await self.c.active
        self.assertTrue(self.c.ws.send_bytes.called)
        self.assertEqual(self.calls, [])

    async def test_rapid_correction_then_independent(self) -> None:
        a = await self.phrase("我想试一下。")
        b = await self.phrase("先等等。")
        self.assertFalse(b["tools"])
        self.assertNotEqual(a["turn"], b["turn"])
        await asyncio.sleep(0.60)
        fresh = await self.phrase("往后挪一点。")
        self.assertEqual(fresh["untrusted_utterance"], "往后挪一点。")
        self.assertIn("back", fresh["tools"])
        self.assertEqual(self.c.revisions, 0)
        for stale in (a, b):
            self.assertIn(
                "error",
                await self.bridge.request(
                    {
                        "op": "agent_call",
                        "turn": stale["turn"],
                        "step": 1,
                        "action": "forward",
                    }
                ),
            )
        self.assertEqual(self.calls, [])

    async def interrupted(self) -> Json:
        token = (await self.phrase("往前走。"))["turn"]
        req = {"op": "agent_call", "turn": token, "step": 1, "action": "forward"}
        task = asyncio.create_task(self.bridge.request(req))
        await asyncio.wait_for(self.start_move.wait(), 0.3)
        self.c.submit(b"Oh.")
        await asyncio.wait_for(self.stopping.wait(), 0.3)
        await self.c.decoder
        self.allow_move_reply.set()
        result = await asyncio.wait_for(task, 1.8)
        self.assertIs(result.get("ok"), False)
        self.assertTrue(result["move_ack"])
        self.assertTrue(result["interrupted"])
        self.assertIn("error", await self.bridge.request(dict(req, step=2, action="back")))
        self.assertTrue((await self.bridge.request(req))["replay"])
        self.assertEqual(self.calls, [MOVE, STOP])
        return result

    async def test_stop_immediate_without_losing_late_move_ack(self) -> None:
        self.assertTrue((await self.interrupted())["stop_ack"])

    async def test_stop_failure_never_claims_success(self) -> None:
        self.stop_reply = "false"
        self.assertFalse((await self.interrupted())["stop_ack"])
        self.assertFalse(self.c.tools.choices())

    def test_noise_and_battery(self) -> None:
        for word in ("あ。", "ああ"):
            self.assertTrue(noise(word))
        self.assertFalse(noise("あ，停下来。"))
        self.assertIn("73", cached_battery("查询一下剩余电量。", 73))
        self.assertIsNone(cached_battery("查一下电量再往前走。", 73))
