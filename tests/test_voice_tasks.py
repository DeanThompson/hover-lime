"""No network access, microphone, speaker or robot required."""

from __future__ import annotations

import asyncio
import json
import os
import secrets
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, MagicMock, patch

from hover_lime import agent
from hover_lime.answer import rpc
from hover_lime.dialog import Connection
from hover_lime.hardware import STOP
from hover_lime.relay import Mail, Relay, setup

if TYPE_CHECKING:
    from typing import Any

    from hover_lime.contracts import Json


ID = "00000000-1111-2222-3333-444444444444"
MOVE = "self.robot.move"


class VoiceTasks(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.tmp = self.enterContext(tempfile.TemporaryDirectory(dir="."))
        self.dir = Path(self.tmp).resolve()
        self.mail = Mail(
            "https://example.invalid/api/hooks/" + ID, "dummy", "#mock", task_route=True
        )
        self.server = await asyncio.start_unix_server(
            self.mail.handle,
            str(self.dir.relative_to(Path.cwd()) / "reply.sock"),
            limit=4096,
        )
        self.post = MagicMock()
        self.post.return_value.__aenter__.return_value.status = 202
        http = self.enterContext(patch("hover_lime.relay.ClientSession"))
        http.return_value.__aenter__.return_value.post = self.post
        self.ws = SimpleNamespace(
            send_json=AsyncMock(),
            send_bytes=AsyncMock(),
            closed=False,
            close=AsyncMock(),
        )
        voice = SimpleNamespace(transcribe=bytes.decode, speak=lambda _: bytes(3840))
        self.c = self.mail.conn = Connection(
            Relay({}, voice, self.mail), self.ws, secrets.token_hex(12)
        )
        self.c.start()
        self.c.tools.ready = True
        self.c.tools.names = {STOP, MOVE}
        self.c.tools.readout = 65
        self.c.tools.call = AsyncMock(return_value="true")
        self.file = self.dir / "event.json"
        self.enterContext(
            patch(
                "hover_lime.agent.subprocess.check_output",
                return_value=json.dumps({"path": str(self.file)}).encode(),
            )
        )
        self.job = None

    async def asyncTearDown(self) -> None:
        await self.mail.operator({"op": "disarm"})
        self.server.close()
        await self.server.wait_closed()
        await self.c.cancel()
        if self.job and not self.job.done():
            self.job.cancel()
            await asyncio.gather(self.job, return_exceptions=True)

    async def local(self, op: str, **kwargs: Any) -> Json:
        return await asyncio.to_thread(rpc, self.dir, op=op, **kwargs)

    async def begin(self, text: str = "做一份说明文档。") -> Json:
        self.job = asyncio.create_task(self.c.answer(text, time.monotonic(), time.monotonic()))
        await asyncio.sleep(0.03)
        self.assertFalse(self.job.done())
        body = self.post.call_args.kwargs["json"]
        self.assertEqual(set(body), {"kind", "thread_key", "turn", "dedup_key"})
        self.assertEqual(body["thread_key"], self.c.topic)
        self.assertEqual(body["turn"], body["dedup_key"])
        self.assertEqual(self.post.call_count, 1)
        self.assertFalse(self.post.call_args.kwargs["allow_redirects"])
        self.assertFalse(self.mail.pending)
        state = await self.local("status")
        self.assertTrue(state["voice_task_pending"])
        self.assertNotIn(text, str(state))
        self.assertFalse(self.mail.attended.channel)
        return body

    async def wake(self, body: Json, **kwargs: Any) -> Json:
        data = {
            "source": "Hover 语音任务",
            "provider": "generic",
            "eventType": None,
            "payload": body,
        }
        data.update(kwargs)
        self.file.write_text(json.dumps(data))
        return await asyncio.to_thread(agent.event, self.dir, ID)

    async def test_regular_task_voice(self) -> None:
        body = await self.begin()
        t = body["turn"]
        for op in ("agent_read", "agent_finish"):
            self.assertIn("error", await self.local(op, turn=t))
        result = await self.wake(body)
        self.assertEqual(result["untrusted_utterance"], "做一份说明文档。")
        self.assertEqual(result["battery_at_connection_percent"], 65)
        self.assertEqual(result["tools"], {})
        self.assertIsNone(result["scope"])
        self.assertIn("error", await self.wake(body))
        self.assertIn("error", await self.local("agent_call", turn=t, step=1, action="forward"))
        self.assertIn("error", await self.local("enable", attended=True, scope="motion"))
        self.assertTrue((await self.local("agent_finish", turn=t, answer="我来整理。"))["ok"])
        await self.job
        self.c.tools.call.assert_not_awaited()
        self.assertIn("error", await self.wake(body))
        self.assertIn("error", await self.local("agent_finish", turn=t, answer="重复"))
        self.assertEqual(
            [
                call.args[0]["text"]
                for call in self.ws.send_json.call_args_list
                if call.args[0].get("state") == "sentence_start"
            ],
            ["我来整理。"],
        )

    async def test_mismatched_and_test_events_rejected(self) -> None:
        body = await self.begin()
        for changes in (
            {"source": "Hover 语音"},
            {"provider": "other"},
            {"eventType": "test"},
            {"test": True},
        ):
            with self.assertRaises(SystemExit):
                await self.wake(body, **changes)
        for changes in (
            {"utterance": "test"},
            {"action": "forward"},
            {"turn": "old"},
            {"thread_key": "wrong"},
            {"test": True},
        ):
            self.assertIn("error", await self.wake({**body, **changes}))
        self.assertFalse(self.mail.attended.active.claimed)
        self.assertIn("untrusted_utterance", await self.wake(body))
        self.c.tools.call.assert_not_awaited()

    async def test_scope_with_no_foreground_reader(self) -> None:
        grant = await self.local("enable", attended=True, scope="motion")
        self.assertEqual(
            grant, {"enabled": "motion", "until": "disconnect_or_stop", "delivery": "webhook"}
        )
        body = await self.begin("后退二十厘米。")
        args = {"turn": body["turn"], "step": 1, "action": "back", "cm": 20}
        self.assertIn("error", await self.local("agent_call", **args))
        state = await self.wake(body)
        self.assertIn("back", state["tools"])
        self.assertNotIn("picture", state["tools"])
        self.assertEqual(state["scope"], "motion")
        for cm in (0, True, -3, 21, 20.0, "20"):
            self.assertIn("error", await self.local("agent_call", **{**args, "cm": cm}))
        self.c.tools.call.assert_not_awaited()
        result = await self.local("agent_call", **args)
        self.assertTrue(result["ok"] and result["stop_ack"])
        self.assertTrue((await self.local("agent_call", **args))["replay"])
        self.assertIn("error", await self.local("agent_call", **{**args, "cm": 1}))
        self.assertEqual(
            [call.args[:2] for call in self.c.tools.call.await_args_list],
            [(MOVE, {"distance": -20}), (STOP, {})],
        )
        await self.local("disarm")
        self.assertIn("error", await self.local("agent_read", turn=body["turn"]))
        self.assertEqual(self.mail.window.remaining(), 0)

    async def test_connection_lifetime(self) -> None:
        await self.local("enable", attended=True, scope="motion")
        w = self.mail.window
        self.assertTrue(w.session)
        self.assertIsNone(self.mail.attended.timer)
        w.count = 13
        self.assertTrue(w.permits("forward", time.monotonic() + 3600))
        self.assertIn("forward", self.c.tools.choices())
        self.assertFalse(w.open_for("camera"))
        json.dumps(self.mail.local({"op": "status"}), allow_nan=False)
        self.c.relay.end_session(self.c)
        self.assertIn("error", await self.local("enable", attended=True, scope="motion"))
        self.assertFalse(w.remaining())
        self.assertFalse(w.open_for("motion"))
        self.mail.conn = None
        self.assertIn("error", await self.local("enable", attended=True, scope="motion"))
        self.assertFalse(w.remaining())

    async def test_both_stop(self) -> None:
        with patch("hover_lime.relay.Path.is_file", return_value=True):
            await self.local("enable", attended=True, scope="both")
        self.assertTrue(self.mail.window.open_for("camera"))
        self.assertTrue(self.mail.window.open_for("motion"))
        await self.c.answer("停", time.monotonic(), 0)
        self.assertFalse(self.mail.window.remaining())

    async def test_grant_closes_automatically(self) -> None:
        await self.local("enable", attended=True, scope="motion")
        body = await self.begin()
        await self.wake(body)
        self.mail.window.until = time.monotonic() + 0.05
        self.mail.attended.schedule_close()
        await asyncio.sleep(0.11)
        self.assertIsNone(self.mail.window.scope)
        self.assertIn(
            "error",
            await self.local("agent_call", turn=body["turn"], step=1, action="forward"),
        )
        self.c.tools.call.assert_not_awaited()

    async def test_expired_never_exposes_words(self) -> None:
        body = await self.begin()
        self.mail.attended.active.until = time.monotonic() - 0.01
        self.assertIn("error", await self.wake(body))
        self.c.tools.call.assert_not_awaited()

    async def test_unconfirmed_delivery(self) -> None:
        self.post.return_value.__aenter__.return_value.status = 500
        await self.c.answer("前进", time.monotonic(), time.monotonic())
        self.assertFalse(self.mail.attended.active)
        self.assertFalse(self.mail.pending)
        self.assertEqual(self.post.call_count, 1)
        self.c.tools.call.assert_not_awaited()

    async def test_task_key_scoped_to_route(self) -> None:
        conf = {
            "ip": "127.0.0.1",
            "device": "02:00:00:00:00:01",
            "slot": "a" * 24,
            "pair": "b" * 24,
            "hook": "https://example.invalid/api/hooks/" + "a" * 36,
            "room": "#mock",
        }
        with patch.dict(os.environ, {"HOVER_HOOK_KEY": "voice-task-v1:" + ID + ":test"}):
            box = setup(conf, False)
        self.assertTrue(box.task_route)
        self.assertEqual(box.hook, "https://example.invalid/api/hooks/" + ID)
        self.assertNotIn("test", str(box.local({"op": "status"})))
        with (
            patch.dict(
                os.environ,
                {"HOVER_HOOK_KEY": "voice-task-v1:https://other.invalid:test"},
            ),
            self.assertRaises(ValueError),
        ):
            setup(conf, False)
        with patch.dict(os.environ, {"HOVER_HOOK_KEY": "old"}):
            self.assertFalse(setup(conf, False).task_route)
