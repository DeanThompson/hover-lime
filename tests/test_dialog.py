"""Run with no real device, account, microphone or system settings."""

from __future__ import annotations

import asyncio
import time
import unittest
from types import SimpleNamespace
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock

from hover_lime.dialog import Connection, hold, join_parts, noise
from hover_lime.hardware import (
    BATTERY,
    HEAD,
    PHOTO,
    PREVIEW,
    STEPS,
    STOP,
    VERSION,
    Tools,
    cached_battery,
    emergency,
)
from hover_lime.relay import Mail, Relay

if TYPE_CHECKING:
    from typing import Any

    from hover_lime.contracts import Json


class TestWords(unittest.TestCase):
    def test_only_emergency_is_local(self) -> None:
        for text in (
            "前进",
            "拍张照",
            "不要前进",
            "转头",
            "先前进再后退",
            "停是什么字",
        ):
            self.assertIsNone(emergency(text))
        for text in ("停", "小车，快停！", "立即停下", "停车", "不要动"):
            self.assertEqual(emergency(text), "stop")
        self.assertEqual(emergency("退出控制模式"), "off")
        self.assertIn("64", cached_battery("还有多少电？", 64))
        self.assertIsNone(cached_battery("查完电量再拍照", 64))

    def test_tone_only(self) -> None:
        for sound in ("Oh.", "OH?", "哦！", "Ohh", "噢，喔", "Oh oh!"):
            self.assertTrue(noise(sound))
        for speech in ("Oh, wait!", "Oh no", "哦，还有呢？", "停", "呃，我还想问"):
            self.assertFalse(noise(speech))

    def test_pause(self) -> None:
        self.assertGreater(hold("如果句子稍微长一点。"), hold("好了吗？"))
        self.assertGreater(hold("还有你看现在的。"), 0.8)
        self.assertEqual(join_parts("如果明天。", "下雨呢？"), "如果明天下雨呢？")


class TestControls(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.calls = []
        self.replies = {BATTERY: "当前电量62%", STOP: "已停止"}
        self.tools = Tools(self.peer, lambda *a, **k: None, {"ip": "127.0.0.1", "port": 18196})

    async def peer(self, kind: str, payload: Json) -> None:
        self.assertEqual(kind, "mcp")
        m = payload["method"]
        if m.startswith("notifications"):
            return
        if m == "initialize":
            data = {"protocolVersion": VERSION, "capabilities": {"tools": {}}}
        elif m == "tools/list":
            if "cursor" not in payload["params"]:
                data = {
                    "tools": [{"name": BATTERY}, {"name": "self.upgrade_firmware"}],
                    "nextCursor": STOP,
                }
            else:
                data = {
                    "tools": [
                        {"name": n}
                        for n in [
                            STOP,
                            PHOTO,
                            PREVIEW,
                            HEAD,
                            "self.robot.move",
                            "self.robot.rotate",
                        ]
                    ]
                }
        else:
            name = payload["params"]["name"]
            self.calls.append((name, payload["params"]["arguments"]))
            data = {"content": [{"type": "text", "text": self.replies.get(name, "true")}]}
        self.tools.receive({"id": payload["id"], "jsonrpc": "2.0", "result": data})

    async def asyncSetUp(self) -> None:
        await self.tools.discover()

    async def asyncTearDown(self) -> None:
        await self.tools.close()

    async def ask(
        self, scope: str = "motion", text: str = "先前进再后退", combined: bool = False
    ) -> Json:
        self.mail = Mail()
        self.tools.window = self.mail.window
        self.tools.window.enable(scope)
        self.conn = self.mail.conn = SimpleNamespace(
            tools=self.tools,
            playing=False,
            ws=SimpleNamespace(closed=False),
            available=asyncio.Event(),
            end=SimpleNamespace(active=[]),
            event=lambda *a, **k: None,
        )
        self.conn.available.set()
        self.bridge = self.mail.attended
        self.task = asyncio.create_task(self.bridge.ask(self.conn, text, combined))
        self.addAsyncCleanup(self.cleanup)
        await asyncio.sleep(0)
        self.token = self.bridge.active.id
        self.msg = {"op": "agent_read", "turn": self.token}
        return await self.bridge.request(self.msg)

    async def cleanup(self) -> None:
        self.bridge.close()
        await self.task

    async def call(self, step: int, action: str, **extra: Any) -> Json:
        return await self.bridge.request(
            dict(op="agent_call", turn=self.token, step=step, action=action, **extra)
        )

    async def test_no_grant(self) -> None:
        self.assertEqual(self.tools.readout, 62)
        self.assertNotIn("self.upgrade_firmware", self.tools.names)
        for action in STEPS:
            self.assertFalse((await self.tools.perform(action, lambda: True))["ok"])
        self.assertEqual(self.calls, [(BATTERY, {})])

    async def test_read_is_not_action(self) -> None:
        state = await self.ask()
        self.assertEqual(state["untrusted_utterance"], "先前进再后退")
        self.assertIn("forward", state["tools"])
        self.assertNotIn("picture", state["tools"])
        self.assertFalse(self.mail.pending)
        self.assertNotIn("untrusted_utterance", await self.bridge.request({"op": "invalid"}))
        self.assertEqual(self.calls, [(BATTERY, {})])

    async def test_order_and_replay(self) -> None:
        await self.ask()
        self.assertIn("error", await self.call(2, "back"))
        self.assertTrue((await self.call(1, "forward"))["stop_ack"])
        self.assertTrue((await self.call(1, "forward"))["replay"])
        self.assertIn("error", await self.call(1, "back"))
        self.assertTrue((await self.call(2, "back"))["stop_ack"])
        self.assertEqual(
            self.calls[1:],
            [STEPS["forward"][:2], (STOP, {}), STEPS["back"][:2], (STOP, {})],
        )
        self.assertEqual(self.tools.window.count, 2)
        self.assertIn("error", await self.call(4, "head_center"))

    async def test_unknown_or_custom_json(self) -> None:
        await self.ask("both")
        for name in (
            "self.upgrade_firmware",
            "move 100",
            "picture;open",
            "停",
            None,
            {"action": "preview"},
        ):
            self.assertIn("error", await self.call(1, name))
        self.assertIn("error", await self.call(1, "forward", arguments={"distance": 100}))
        self.assertIn("error", await self.call(True, "forward"))
        self.assertEqual(self.calls, [(BATTERY, {})])

    async def test_not_a_chat_request(self) -> None:
        await self.ask()
        self.assertIn(
            "error",
            self.mail.local({"turn": self.token, "answer": "前进", "action": "forward"}),
        )
        self.assertIn(
            "error",
            await self.bridge.request(
                {"turn": "other", "op": "agent_call", "step": 1, "action": "forward"}
            ),
        )
        self.bridge.active.viewed = False
        self.assertIn("error", await self.call(1, "forward"))
        self.assertEqual(self.calls, [(BATTERY, {})])

    async def test_one_answer(self) -> None:
        await self.ask()
        finish = {"op": "agent_finish", "turn": self.token, "answer": "可以分两步做。"}
        self.assertIn("error", await self.bridge.request(dict(finish, answer="不" * 141)))
        self.assertTrue((await self.bridge.request(finish))["ok"])
        self.assertIn("error", await self.bridge.request(finish))
        self.assertEqual(await self.task, finish["answer"])
        self.assertIn("error", await self.call(1, "forward"))

    async def test_cannot_use_old_grant(self) -> None:
        await self.ask()
        self.mail.window.close()
        self.mail.window.enable("both")
        self.assertIn("error", await self.call(1, "forward"))
        self.assertEqual(self.calls, [(BATTERY, {})])

    async def test_stale_or_replaced(self) -> None:
        await self.ask()
        self.bridge.active.decision = time.monotonic() - 1
        self.assertIn("error", await self.call(1, "forward"))
        self.mail.conn = None
        self.assertIn("error", await self.bridge.request(self.msg))
        self.assertEqual(self.calls, [(BATTERY, {})])

    async def test_control_scope(self) -> None:
        await self.ask()
        self.assertIn("error", await self.call(1, "picture"))
        self.assertIn("error", await self.call(1, "preview"))
        self.tools.names.remove(STOP)
        self.assertIn("error", await self.call(1, "forward"))
        self.assertEqual(self.calls, [(BATTERY, {})])

    async def test_battery_read(self) -> None:
        await self.ask("camera")
        self.assertEqual((await self.call(1, "battery"))["battery"], 62)
        self.assertEqual(self.mail.window.count, 0)

    async def test_preview_no_upload_or_motion(self) -> None:
        await self.ask("camera")
        self.tools.initialize = AsyncMock()
        self.assertIn("error", await self.call(1, "forward"))
        self.assertIn("error", await self.call(1, "head_center"))
        self.assertTrue((await self.call(1, "preview"))["preview_ack"])
        self.tools.initialize.assert_not_awaited()
        self.assertIsNone(self.tools.camera_key)
        await self.tools.safety_stop("stop")
        self.assertEqual(self.calls, [(BATTERY, {}), (PREVIEW, {})])
        self.assertEqual(self.mail.window.remaining(), 0)

    async def test_disarm_while_configuring_vision(self) -> None:
        await self.ask("camera")
        self.tools.initialize = AsyncMock(side_effect=lambda _: self.tools.window.close())
        self.assertFalse((await self.call(1, "picture"))["ok"])
        self.assertIsNone(self.tools.camera_key)
        self.assertEqual(self.calls, [(BATTERY, {})])

    async def test_head_has_no_wheel_request(self) -> None:
        await self.ask()
        for i, angle in enumerate((10, -10, 0), 1):
            self.tools.window.last = float("-inf")
            result = await self.call(i, ("head_left", "head_right", "head_center")[i - 1])
            self.assertEqual(result["head_target"], angle)
            self.assertEqual(self.calls[-1], (HEAD, {"angle": angle}))
        self.assertIsNone(self.tools.watchdog)
        self.assertEqual(len(self.calls), 4)
        self.assertEqual((await self.bridge.request(self.msg))["tools"], {})

    async def test_stop_failure_blocks_next_step(self) -> None:
        await self.ask()
        self.replies[STOP] = "false"
        self.assertFalse((await self.call(1, "forward"))["ok"])
        self.assertIn("error", await self.call(2, "back"))
        self.assertEqual(self.calls[1:], [STEPS["forward"][:2], (STOP, {})])

    async def test_motion_nack_blocks_next_step(self) -> None:
        await self.ask()
        self.replies["self.robot.move"] = "false"
        self.assertFalse((await self.call(1, "forward"))["ok"])
        self.assertIn("error", await self.call(2, "back"))
        self.assertEqual(self.calls[-1], (STOP, {}))

    async def test_servo_denial(self) -> None:
        await self.ask()
        self.replies[HEAD] = "头部舵机未就绪或正在标定"
        self.assertFalse((await self.call(1, "head_center"))["ok"])
        self.assertIn("error", await self.call(2, "forward"))

    async def test_no_calls_after_new_voice(self) -> None:
        await self.ask()
        self.bridge.interrupt()
        self.assertIn("error", await self.call(1, "forward"))
        self.assertEqual(self.calls, [(BATTERY, {})])

    async def test_combined(self) -> None:
        state = await self.ask("both", combined=True)
        self.assertFalse(state["tools"])
        self.assertIn("error", await self.call(1, "preview"))
        self.assertEqual(self.calls, [(BATTERY, {})])

    async def test_cancel_in_motion(self) -> None:
        await self.ask()
        step = asyncio.create_task(self.call(1, "forward"))
        await asyncio.sleep(0.03)
        self.assertIn("error", await self.call(1, "forward"))
        self.bridge.interrupt()
        self.assertIn("error", await step)
        self.assertEqual(self.calls[1:], [STEPS["forward"][:2], (STOP, {})])
        self.assertIn("error", await self.call(2, "back"))

    async def test_cancel_during_cooldown(self) -> None:
        await self.ask()
        self.tools.window.last = time.monotonic()
        step = asyncio.create_task(self.call(1, "forward"))
        await asyncio.sleep(0.03)
        await self.mail.operator({"op": "disarm"})
        self.assertIn("error", await step)
        self.assertEqual(self.calls, [(BATTERY, {})])

    async def test_unavailable(self) -> None:
        for tool, params in [
            ("self.robot.move", {"distance": 50}),
            (HEAD, {"angle": 70}),
            ("self.upgrade_firmware", {}),
        ]:
            with self.assertRaises(ValueError):
                await self.tools.call(tool, params)

    async def test_no_direct_control_from_mail(self) -> None:
        mail = Mail()
        self.assertIn("error", mail.local({"op": "enable", "scope": "both"}))
        self.assertIn("error", await mail.operator({"op": "enable", "scope": "both"}))
        self.assertEqual(mail.window.remaining(), 0)


class TestDialog(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.mail = Mail(timeout=4)
        self.ws = SimpleNamespace(send_json=AsyncMock(), send_bytes=AsyncMock(), close=AsyncMock())
        voice = SimpleNamespace(transcribe=bytes.decode, speak=lambda _: b"\x01\x00" * 1920)
        r = Relay({}, voice, self.mail)
        self.conn = Connection(r, self.ws, "mock")
        self.conn.start()

    async def asyncTearDown(self) -> None:
        await self.conn.cancel()

    def words(self) -> list[str]:
        return [request["utterance"] for request, _ in self.mail.pending.values()]

    async def test_normal_text_cannot_act(self) -> None:
        self.mail.ask = AsyncMock(return_value="现在只聊天。")
        await self.conn.answer("拍照", time.monotonic(), time.monotonic())
        self.mail.ask.assert_awaited_once_with("mock", "拍照")
        frames = [call.args[0] for call in self.ws.send_json.call_args_list]
        self.assertFalse(any(m["type"] == "mcp" for m in frames))

    async def test_attended_speech_never_goes_to_qa(self) -> None:
        self.mail.conn = self.conn
        self.ws.closed = False
        self.mail.window.enable("motion")
        self.mail.ask = AsyncMock()
        for phrase in (
            "前进",
            "先前进再后退",
            "你可不可以先溜达两步再回来",
            "不要动轮子",
            "天气怎么样",
        ):
            job = asyncio.create_task(self.conn.answer(phrase, time.monotonic(), time.monotonic()))
            await asyncio.sleep(0.01)
            turn = self.mail.attended.active
            self.assertEqual(turn.describe()["untrusted_utterance"], phrase)
            self.assertFalse(turn.steps)
            self.assertEqual(turn.finish("明白。"), {"ok": True})
            await job
        self.mail.ask.assert_not_awaited()
        self.assertFalse(any(c.args[0]["type"] == "mcp" for c in self.ws.send_json.call_args_list))

    def assert_quiet(self) -> None:
        self.assertEqual(
            [call.args[0] for call in self.ws.send_json.call_args_list],
            [{"type": "llm", "session_id": self.conn.sid, "emotion": "thinking"}],
        )

    async def test_tone_keeps_pending_and_delivers_once(self) -> None:
        self.conn.submit("一加一等于几？".encode())
        await asyncio.sleep(0.4)
        first = next(iter(self.mail.pending))
        for sound in ("Oh.", "Oh?", "噢。", "Oh oh!") * 3:
            self.conn.submit(sound.encode())
            await self.conn.decoder
            self.assertEqual(list(self.mail.pending), [first])
        self.assertEqual(self.words(), ["一加一等于几？"])
        self.assertEqual(len(self.mail.recent), 1)
        self.assertEqual(self.conn.revisions, 0)
        self.assert_quiet()
        self.assertTrue(self.mail.local({"turn": first, "answer": "等于二。"})["ok"])
        await self.conn.active
        self.assertFalse(self.mail.pending)
        self.assertTrue(self.ws.send_bytes.called)
        self.assertEqual(
            [
                c.args[0]["state"]
                for c in self.ws.send_json.call_args_list
                if c.args[0]["type"] == "tts"
            ],
            ["start", "sentence_start", "stop"],
        )

    async def test_supplement(self) -> None:
        self.conn.submit("刚才的。".encode())
        await asyncio.sleep(0.12)
        self.conn.submit("那首歌叫什么？".encode())
        await asyncio.sleep(0.5)
        self.assertEqual(self.words(), ["刚才的那首歌叫什么？"])

    async def test_superseded(self) -> None:
        self.conn.submit("先说中文。".encode())
        await asyncio.sleep(0.65)
        first = next(iter(self.mail.pending))
        self.conn.submit("再说英文。".encode())
        await asyncio.sleep(0.72)
        self.assertEqual(self.words(), ["再说英文。"])
        self.assertIn("error", self.mail.local({"turn": first, "answer": "old"}))
        second = next(iter(self.mail.pending))
        self.assertNotEqual(first, second)
        self.assert_quiet()
        self.assertTrue(self.mail.local({"turn": second, "answer": "new"})["ok"])
        await self.conn.active
        texts = [c.args[0].get("text") for c in self.ws.send_json.call_args_list]
        self.assertNotIn("old", texts)
        self.assertIn("new", texts)
        self.assertTrue(self.ws.send_bytes.called)

    async def test_voice_while_thinking(self) -> None:
        self.conn.submit("太阳是什么颜色？".encode())
        await asyncio.sleep(0.45)
        first = next(iter(self.mail.pending))
        self.conn.available.clear()
        self.mail.local({"turn": first, "answer": "old"})
        await asyncio.sleep(0.15)
        self.assertFalse(self.ws.send_bytes.called)
        self.conn.submit("还有月亮呢？".encode())
        await asyncio.sleep(0.45)
        self.assertEqual(self.words(), ["还有月亮呢？"])
        self.assertFalse(self.ws.send_bytes.called)

    async def test_followups_never_repost_a_submitted_prefix(self) -> None:
        last = None
        for part in ("甲？", "乙？", "乙？", "丙？", "丁？"):
            self.conn.submit(part.encode())
            await self.conn.decoder
            await asyncio.sleep(0.25)
            self.assertEqual(self.words(), [part])
            body = next(iter(self.mail.pending.values()))[0]
            self.assertEqual(body["syfo"]["card"]["text"], part)
            self.assertEqual(body["thread_key"], "mock")
            self.assertNotEqual(body["turn"], last)
            last = body["turn"]
        self.assert_quiet()

    async def test_new_fragment_can_still_be_completed(self) -> None:
        self.conn.submit("上一句？".encode())
        await asyncio.sleep(0.4)
        self.assertEqual(self.words(), ["上一句？"])
        self.conn.submit("如果明天。".encode())
        await asyncio.sleep(0.10)
        self.conn.submit("下雨呢？".encode())
        await asyncio.sleep(1.2)
        self.assertEqual(self.words(), ["如果明天下雨呢？"])

    async def test_interrupt(self) -> None:
        self.conn.submit("讲故事？".encode())
        await asyncio.sleep(0.45)
        await self.conn.reset()
        self.assertFalse(self.mail.pending)
        self.assertFalse(self.ws.send_bytes.called)


class TestAgentStream(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.mail = Mail()
        self.reader = asyncio.StreamReader()
        self.writer = SimpleNamespace(write=unittest.mock.Mock(), drain=AsyncMock())
        self.opened = await self.mail.operator(
            {"op": "enable", "attended": True, "scope": "motion"}
        )
        self.assertEqual(self.opened, {"enabled": "motion", "seconds": 180})
        self.stream = asyncio.create_task(
            self.mail.attended.stream(self.reader, self.writer, self.opened)
        )
        await asyncio.sleep(0.01)

    async def asyncTearDown(self) -> None:
        self.reader.feed_eof()
        await asyncio.wait_for(self.stream, 1)

    async def test_closed_client_disarms(self) -> None:
        self.assertTrue(self.mail.window.open_for("motion"))
        self.reader.feed_eof()
        await asyncio.wait_for(self.stream, 1)
        self.assertEqual(self.mail.window.remaining(), 0)
        self.assertIsNone(self.mail.attended.channel)

    async def test_disarm_closes_client(self) -> None:
        await self.mail.operator({"op": "disarm"})
        await asyncio.wait_for(self.stream, 1)
        self.assertEqual(self.mail.window.remaining(), 0)
        self.assertIsNone(self.mail.attended.channel)

    async def test_no_implicit_extension(self) -> None:
        until = self.mail.window.until
        result = await self.mail.operator({"op": "enable", "attended": True, "scope": "both"})
        self.assertIn("error", result)
        self.assertEqual(until, self.mail.window.until)
        self.assertFalse(self.mail.window.open_for("camera"))

    async def test_delivery_and_emergency(self) -> None:
        ws = SimpleNamespace(
            send_json=AsyncMock(),
            send_bytes=AsyncMock(),
            close=AsyncMock(),
            closed=False,
        )
        voice = SimpleNamespace(transcribe=bytes.decode, speak=lambda _: bytes(3840))
        conn = Connection(Relay({}, voice, self.mail), ws, "fake")
        self.mail.conn = conn
        conn.start()
        conn.tools.names = {STOP, "self.robot.move"}
        conn.tools.ready = True
        conn.tools.call = AsyncMock(return_value="已停止")
        self.mail.ask = AsyncMock()
        conn.submit("先前进再后退。".encode())
        await conn.decoder
        await asyncio.sleep(0.9)
        self.assertEqual(self.writer.write.call_count, 2)
        self.assertIn("先前进再后退", self.writer.write.call_args.args[0].decode())
        conn.submit("停".encode())
        await conn.decoder
        await conn.active
        self.mail.ask.assert_not_awaited()
        conn.tools.call.assert_awaited_once_with(STOP, {}, 1)
        self.assertEqual(self.mail.window.remaining(), 0)
        self.assertFalse(self.mail.attended.active)
        await conn.cancel()


class TestFirstPass(unittest.IsolatedAsyncioTestCase):
    async def test_resume_discards_draft(self) -> None:
        c = Connection(
            Relay(
                {"early_asr": True},
                SimpleNamespace(transcribe=lambda pcm: "draft"),
                Mail(),
            ),
            SimpleNamespace(),
            "lab",
        )
        c.end.active = [bytes(320)] * 120
        c.end.quiet = 35
        c.partial()
        self.assertIsNotNone(c.preview)
        c.end.active.extend([bytes(320)] * 8)
        c.end.quiet = 0
        c.partial()
        self.assertIsNone(c.preview)
        await c.cancel()

    async def test_hard_limit_preserves_tail(self) -> None:
        from hover_lime.speech import Endpoint

        end = Endpoint()
        end.active = [bytes(320)] * 798
        result = end.feed(bytes(1920))
        self.assertEqual(len(result), 256000)
        self.assertEqual(len(end.tail), 4)

    async def test_window_expires_and_limits(self) -> None:
        from hover_lime.hardware import Window

        w = Window()
        w.enable("both")
        self.assertTrue(w.permits("forward", time.monotonic()))
        w.count = 12
        self.assertFalse(w.permits("picture", time.monotonic()))
        w.count = 0
        self.assertFalse(w.permits("picture", time.monotonic() + 181))

    async def test_late_status(self) -> None:
        mail = Mail()
        for op in ("verified", "composed"):
            self.assertIn("error", mail.local({"op": op, "turn": "old"}))
