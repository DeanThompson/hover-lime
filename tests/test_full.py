from __future__ import annotations

import asyncio
import time
import unittest
from types import SimpleNamespace
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock

from hover_lime import voice_tools as v
from hover_lime.agent_turn import AgentReply
from hover_lime.dialog import Connection
from hover_lime.relay import Mail, Relay

if TYPE_CHECKING:
    from collections.abc import AsyncIterator
    from typing import Any

    from hover_lime.contracts import Json


class Full(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.m = m = Mail(task_route=True)
        self.r = r = Relay({}, None, m)
        r.local_chat = SimpleNamespace(ask=AsyncMock(return_value=["battery"]))
        ws = SimpleNamespace(closed=False, send_json=AsyncMock(), send_bytes=AsyncMock())
        self.c = c = m.conn = Connection(r, ws, "1" * 24)
        c.start()
        m.window.enable("both", session=True)
        self.t = t = c.tools
        t.ready = True
        t.names = {
            v.HEAD,
            v.GESTURE,
            v.TIMER,
            v.STATUS,
            v.PITCH,
            v.ROTATE,
            v.VOLUME,
            "self.status.battery",
            "self.robot.stop",
        }
        self.calls = []

        async def rpc(method: str, params: Json, *rest: Any) -> Json:
            name = params["name"]
            a = params["arguments"]
            self.calls.append((name, a))
            msg = {
                v.STATUS: '{"audio_speaker":{"volume":45},"imu":{"pitch":-4},"battery":{"level":79,"charging":true}}',
                v.PITCH: "当前是小车模式，俯仰调整仅云台模式有效",
                v.GESTURE: "好的，开始做动作 yes",
                "self.status.battery": "79%",
            }.get(name, "true")
            return {"content": [{"text": msg}]}

        t.rpc = rpc

    async def test_actions(self) -> None:
        for text, key, args, ack in [
            ("帮我把音量调到五十", v.VOLUME, {"volume": 50}, "50"),
            ("声音大一点", v.VOLUME, {"volume": 55}, "55"),
            ("报告设备状态", v.STATUS, {}, "俯仰-4"),
            ("三分钟后提醒我喝水", v.TIMER, {"seconds": 180, "message": "喝水"}, "已设置"),
            ("头向右转四十度", v.HEAD, {"angle": -40}, "确认"),
            ("抬头十五度", v.PITCH, {"angle": 15, "relative": 1}, "小车模式"),
            ("左转三十度", v.ROTATE, {"angle": 30}, "停车确认"),
            ("还剩多少电呀", "self.status.battery", {}, "79"),
        ]:
            self.t.window.last = 0
            self.calls.clear()
            self.assertIn(ack, await self.c.chat.respond(text), text)
            self.assertIn((key, args), self.calls)
        for text, name in v.GESTURES.items():
            self.t.window.last = 0
            self.assertIn("开始", await self.c.chat.respond(text), text)
            self.assertEqual(self.calls[-1], (v.GESTURE, {"name": name}))

    async def test_invalid(self) -> None:
        for s in (
            "抬头46度",
            "音量调到101",
            "左转181度",
            "头向左转76度",
            "零秒后提醒我关灯",
            "25小时后提醒我关灯",
        ):
            self.assertIn("范围", await self.c.chat.respond(s), s)
        self.assertFalse(self.calls)
        for s in (
            "别挥手",
            "如果我说抬头",
            "不要转一圈",
            "你会鞠躬吗",
            "你为什么低头",
            "不要设置音量",
            "桌边转一圈",
        ):
            self.assertIsNone(v.parse(s), s)

    async def test_event(self) -> None:
        p = {
            "method": "notifications/event",
            "params": {"event": "timer.reminder", "data": {"message": "提醒你喝水"}},
        }
        self.assertEqual(v.reminder(p), "提醒你喝水")
        p["params"]["event"] = "other"
        self.assertIsNone(v.reminder(p))

    async def test_reply_source(self) -> None:
        heard = []

        def speaker(who: str) -> SimpleNamespace:
            async def chunks(text: str) -> AsyncIterator[bytes]:
                heard.append((who, text))
                yield bytes(3840)

            return SimpleNamespace(chunks=chunks)

        self.r.streamer = speaker("lime")
        self.r.agent_voice = speaker("ryan")
        self.m.post_notice = AsyncMock()
        job = asyncio.create_task(self.m.attended.ask(self.c, "Syfo在吗", False))
        await asyncio.sleep(0)
        notice = self.m.post_notice.call_args.args[0]
        turn = await self.m.attended.request({"op": "agent_event", "notice": notice})
        await self.m.attended.request(
            {"op": "agent_finish", "turn": turn["turn"], "answer": "我在。"}
        )
        result = await job
        self.assertIsInstance(result, AgentReply)
        for answer in ["问问Syfo。", result, "我在。"]:
            await self.c.answer("", time.monotonic(), 0, answer)
        self.assertEqual(heard, [("lime", "问问Syfo。"), ("ryan", "我在。"), ("lime", "我在。")])
