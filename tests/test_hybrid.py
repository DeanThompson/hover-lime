from __future__ import annotations

import asyncio
import time
import unittest
from types import SimpleNamespace
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock

from hover_lime.dialog import Connection
from hover_lime.relay import Mail, Relay

if TYPE_CHECKING:
    from typing import Any

    from hover_lime.contracts import Json, Query


class LocalTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.m = Mail(task_route=True)
        self.m.post_notice = AsyncMock()
        r = Relay({}, SimpleNamespace(speak=lambda s: bytes(3840)), self.m)
        r.local_chat = SimpleNamespace(ask=AsyncMock(return_value=["chat", "早上好。"]))
        self.ws = SimpleNamespace(send_json=AsyncMock(), send_bytes=AsyncMock(), closed=False)
        self.c = self.m.conn = Connection(r, self.ws, "a" * 24)
        self.c.start()
        self.chat = self.c.chat

    async def asyncTearDown(self) -> None:
        await self.c.cancel()

    async def test_background(self) -> None:
        self.chat.worker.ask.side_effect = [["task"], ["chat", "早上好。"]]
        await self.c.answer("查一下明天天气", time.monotonic(), 0)
        body = self.m.post_notice.call_args.args[0]
        self.assertEqual(set(body), {"turn", "dedup_key", "kind", "thread_key"})
        self.assertNotIn("天气", str(body))
        self.c.playing = True
        req = {"op": "agent_event", "notice": body}
        turn = await self.m.attended.request(req)
        self.assertEqual(turn["untrusted_utterance"], "查一下明天天气")
        self.assertFalse(turn["tools"])
        self.assertIn("error", await self.m.attended.request(req))
        self.assertIn(
            "error",
            await self.m.attended.request(
                {
                    "op": "agent_call",
                    "turn": turn["turn"],
                    "step": 1,
                    "action": "picture",
                }
            ),
        )
        self.c.playing = False
        await self.c.answer("聊个笑话", time.monotonic(), 0)
        self.assertEqual(self.m.post_notice.await_count, 1)
        self.assertTrue(
            (
                await self.m.attended.request(
                    {"op": "agent_finish", "turn": turn["turn"], "answer": "测试结果。"}
                )
            )["ok"]
        )
        await self.chat.job
        self.c.idle -= 1
        self.c.listening()
        self.assertIsNone(self.chat.ready())
        self.c.available.set()
        self.assertEqual(self.chat.ready(), "测试结果。")
        self.assertIsNone(self.chat.ready())

    async def test_three_interruptions(self) -> None:
        gate = asyncio.Event()

        async def delayed(msg: Json) -> str:
            await gate.wait()
            return "旧答案。"

        self.chat.worker.ask.side_effect = delayed
        for _ in range(3):
            gate.clear()
            self.c.active = asyncio.create_task(self.c.answer("讲个故事", time.monotonic(), 0))
            await asyncio.sleep(0.02)
            await self.c.stop_answer()
            gate.set()
            await asyncio.gather(*self.chat.tasks)
            await asyncio.sleep(0)
        self.assertFalse(self.chat.history)
        self.ws.send_bytes.assert_not_called()
        self.m.post_notice.assert_not_called()

    async def test_close(self) -> None:
        self.chat.worker.ask.return_value = ["task"]
        await self.chat.respond("发给 Syfo")
        await asyncio.sleep(0)
        await self.chat.close()
        self.assertFalse(self.chat.pending())
        self.assertIsNone(self.m.attended.active)

    async def test_scope(self) -> None:
        self.chat.worker.ask.return_value = ["plan", "preview"]
        self.m.window.enable("camera")
        self.prepare()
        await self.c.answer("拍照", time.monotonic(), 0)
        self.c.tools.call.assert_awaited_once()
        self.assertEqual(self.c.tools.call.await_args.args[0], "self.camera.preview")
        self.m.post_notice.assert_not_called()

    def prepare(self) -> None:
        from hover_lime.hardware import HEAD, PHOTO, PREVIEW, STOP

        self.c.tools.ready = True
        self.c.tools.names = {
            STOP,
            HEAD,
            PREVIEW,
            PHOTO,
            "self.robot.move",
            "self.robot.rotate",
        }
        self.c.tools.call = AsyncMock(return_value="true")

    async def test_task_original_only(self) -> None:
        self.chat.worker.ask.return_value = None
        await self.chat.respond("复杂的问题")
        await asyncio.sleep(0)
        self.assertEqual(self.m.attended.active.transcript, "复杂的问题")
        self.assertIsNone(self.m.attended.active.epoch)
        await self.c.answer("停", time.monotonic(), 0)
        self.assertIsNone(self.m.attended.active)
        self.assertFalse(self.chat.pending())

    async def test_no_invented_name(self) -> None:
        self.chat.remember("给猫起个名字", "我叫它海苔。")
        self.chat.worker.ask.return_value = ["chat", "叫海苔。"]
        answer = await self.chat.respond("刚才那只叫什么名字？")
        self.assertIn("海苔", answer)
        self.chat.worker.ask.assert_awaited_once()
        self.m.post_notice.assert_not_called()

    async def test_protocol(self) -> None:
        from hover_lime.hybrid import validate

        for bad in (
            None,
            {},
            [],
            ["plan", "forward:21"],
            ["plan", "back:-2"],
            ["chat", 1],
            ["plan", "anything"],
            ["task", "x"],
            ["battery", "x"],
            ["plan", "left", "right", "left", "right"],
        ):
            self.assertIsNone(validate(bad))

    async def test_model_not_keywords(self) -> None:
        self.chat.worker.ask.return_value = ["chat", "这个词表示向前移动。"]
        self.assertIn("向前", await self.chat.respond("Syfo，文件里的前进是什么意思？"))
        self.m.post_notice.assert_not_called()
        self.c.tools.readout = 65
        self.chat.worker.ask.return_value = ["battery"]
        self.assertIn("65", await self.chat.respond("还能撑多久？"))
        self.chat.worker.ask.return_value = ["plan", "back:5"]
        self.assertIn("没有执行", await self.chat.respond("退一点"))
        self.m.post_notice.assert_not_called()
        self.ws.send_json.assert_not_called()

    async def test_expiry_during_inference(self) -> None:
        self.m.window.enable("motion")

        async def expire(messages: Query) -> list[str]:
            self.m.window.close()
            return ["plan", "forward:5"]

        self.chat.worker.ask.side_effect = expire
        self.assertIn("没有执行", await self.chat.respond("挪一下"))
        self.m.post_notice.assert_not_called()

    async def test_complex_proposal_is_not_execution(self) -> None:
        self.m.window.enable("motion")
        self.chat.worker.ask.return_value = ["plan", "back:5", "right"]
        work = asyncio.create_task(self.chat.respond("向后一点"))
        await asyncio.sleep(0.03)
        body = self.m.post_notice.call_args.args[0]
        self.assertNotIn("back", str(body))
        data = await self.m.attended.request({"op": "agent_event", "notice": body})
        self.assertEqual(data["untrusted_proposal"], ["back:5", "right"])
        self.assertEqual(data["untrusted_utterance"], "向后一点")
        self.assertFalse(data["observations"])
        self.ws.send_json.assert_not_called()
        self.m.attended.close()
        await work

    async def test_move_local_and_brake(self) -> None:
        self.prepare()
        self.m.window.enable("motion")
        self.chat.worker.ask.return_value = ["plan", "back:5"]
        result = await self.chat.respond("倒车五厘米")
        self.assertIn("停车确认", result)
        self.assertEqual(
            [x.args[0] for x in self.c.tools.call.await_args_list],
            ["self.robot.move", "self.robot.stop"],
        )
        self.assertEqual(self.c.tools.call.await_args_list[0].args[1], {"distance": -5})
        self.m.post_notice.assert_not_called()

    async def test_new_voice_stops_local(self) -> None:
        self.prepare()
        self.m.window.enable("motion")
        self.chat.worker.ask.return_value = ["plan", "forward:5"]

        async def speak(*args: Any) -> str:
            if args[0] == "self.robot.move":
                self.c.listening()
            return "true"

        self.c.tools.call.side_effect = speak
        result = await self.chat.respond("向前走")
        self.assertNotIn("收到动作", result)
        self.assertEqual(self.c.tools.call.await_args_list[-1].args[0], "self.robot.stop")
        self.assertFalse(self.c.tools.moving)
        self.m.post_notice.assert_not_called()

    async def test_brake_missing_closes_scope(self) -> None:
        self.prepare()
        self.m.window.enable("motion")
        self.chat.worker.ask.return_value = ["plan", "right"]
        self.c.tools.call.side_effect = ["true", "false"]
        self.assertIn("没有确认停车", await self.chat.respond("向右转"))
        self.assertFalse(self.m.window.remaining())
        self.assertEqual(self.c.tools.call.await_count, 2)
        self.c.tools.call.side_effect = None
        self.m.post_notice.assert_not_called()

    async def test_wrong_scope(self) -> None:
        self.prepare()
        self.m.window.enable("camera")
        self.chat.worker.ask.return_value = ["plan", "forward:5"]
        self.assertIn("没有执行", await self.chat.respond("向前"))
        self.c.tools.call.assert_not_awaited()
        self.m.post_notice.assert_not_called()

    async def test_shake_stops_on_bad_ack(self) -> None:
        self.prepare()
        self.m.window.enable("motion")
        self.chat.worker.ask.return_value = [
            "plan",
            "head_left",
            "head_right",
            "head_center",
        ]
        self.c.tools.call.return_value = "false"
        await self.chat.respond("摇头")
        self.assertEqual(self.c.tools.call.await_count, 1)
        self.m.post_notice.assert_not_called()

    async def test_no_replay_after_speech(self) -> None:
        self.prepare()
        self.m.window.enable("motion")

        async def newer(messages: Query) -> list[str]:
            self.c.listening()
            self.c.available.set()
            return ["plan", "left"]

        self.chat.worker.ask.side_effect = newer
        await self.chat.respond("转身")
        self.c.tools.call.assert_not_awaited()
        self.m.post_notice.assert_not_called()

    async def test_context_transfer(self) -> None:
        self.chat.remember("咖啡店叫蓝鲸，周二开业", "记好了")
        for i in range(40):
            self.chat.remember(f"菜单第{i}款", "好")
        self.chat.remember("开业改到周五", "好的")
        self.chat.worker.ask.return_value = ["task"]
        await self.c.answer("请Syfo写邀请函", time.monotonic(), 0)
        body = self.m.post_notice.call_args.args[0]
        self.assertNotIn("蓝鲸", str(body))
        turn = await self.m.attended.request({"op": "agent_event", "notice": body})
        self.assertIn("蓝鲸", str(turn["untrusted_context"]))
        self.assertIn("改到周五", str(turn["untrusted_context"]))
        self.assertIn("1件在等回复", await self.chat.report())
        await self.m.attended.request(
            {"op": "agent_finish", "turn": turn["turn"], "answer": "周五来蓝鲸喝一杯。"}
        )
        await self.chat.job
        self.assertIn("已回复", await self.chat.report())
        self.assertIn("来蓝鲸", str(self.chat.context("邀请函怎么写的")))
        self.assertIn("周五", str(self.m.local({"op": "conversation"})))
        await self.chat.close()
        self.assertFalse(self.chat.orders)
        self.assertFalse(self.chat.history)

    async def test_long_topic(self) -> None:
        for i in range(120):
            self.chat.remember("插话" + str(i) if i != 21 else "海报主色改为雾紫", "好的")
        self.assertIn("雾紫", str(self.chat.context("海报主色是什么")))
        self.chat.worker.ask.return_value = ["ledger"]
        self.assertIn("还没有", await self.chat.respond("请Syfo处理了哪几件事"))
        self.m.post_notice.assert_not_called()

    async def test_busy_queue(self) -> None:
        self.chat.worker.ask.return_value = ["task"]
        await self.chat.respond("第一件")
        await asyncio.sleep(0)
        self.chat.remember("用蓝色", "好")
        self.assertIn("排", await self.chat.respond("第二件"))
        self.chat.remember("后来聊的", "好")
        self.assertIn("排", await self.chat.respond("第三件"))
        self.assertIn("2件排队", await self.chat.report())
        for i, q in enumerate(["第一件", "第二件", "第三件"]):
            await asyncio.sleep(0)
            self.assertEqual(self.m.post_notice.await_count, i + 1)
            body = self.m.post_notice.call_args.args[0]
            turn = await self.m.attended.request({"op": "agent_event", "notice": body})
            self.assertEqual(turn["untrusted_utterance"], q)
            self.assertFalse(turn["tools"])
            if i == 1:
                self.assertIn("蓝色", str(turn))
                self.assertNotIn("后来聊的", str(turn))
            await self.m.attended.request(
                {"op": "agent_finish", "turn": turn["turn"], "answer": q + "的回复"}
            )
            await self.chat.job
            self.c.idle -= 1
            self.assertEqual(self.chat.ready(), q + "的回复")
            self.assertIsNone(self.chat.ready())
        self.assertFalse(self.chat.pending())
        self.assertEqual([o["state"] for o in self.chat.orders], ["已回复"] * 3)

    async def test_no_fabricated_receipt(self) -> None:
        self.chat.worker.ask.return_value = ["chat", "已更正并补发。"]
        self.assertIn("还没有", await self.chat.respond("真的吗"))
        self.m.post_notice.assert_not_called()

    async def test_stop_drops_queue(self) -> None:
        self.chat.worker.ask.return_value = ["task"]
        await self.chat.respond("甲")
        await asyncio.sleep(0)
        await self.chat.respond("乙")
        await self.chat.close()
        self.assertIsNone(self.chat.ready())
        self.assertFalse(self.chat.pending())
        self.assertFalse(self.chat.orders)
        self.assertEqual(self.m.post_notice.await_count, 1)

    async def test_delivery_failure(self) -> None:
        self.m.post_notice.side_effect = OSError()
        self.chat.worker.ask.return_value = ["task"]
        await self.chat.respond("甲")
        await self.chat.job
        self.assertIn("转交0件", await self.chat.report())
        self.assertIn("未确认送达", await self.chat.report())

    async def test_balance_not_motion(self) -> None:
        self.prepare()
        self.m.window.enable("motion")
        self.chat.worker.ask.return_value = ["balance"]
        self.assertIn("自平衡", await self.chat.respond("保持站稳"))
        self.c.tools.call.assert_not_called()
        self.m.post_notice.assert_not_called()
