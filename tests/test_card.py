"""Webhook card contract. No network, Syfo calls, audio or real secrets."""

from __future__ import annotations

import asyncio
import json
import unittest
from io import StringIO
from typing import TYPE_CHECKING
from unittest.mock import MagicMock, patch

from hover_lime.relay import Mail
from hover_lime.verify import check

if TYPE_CHECKING:
    from hover_lime.contracts import Json


class TestVoiceCard(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.mail = Mail("https://example.invalid/in", "placeholder", "#demo")
        self.post = MagicMock()
        self.post.return_value.__aenter__.return_value.status = 202
        http = self.enterContext(patch("hover_lime.relay.ClientSession"))
        http.return_value.__aenter__.return_value.post = self.post
        self.enterContext(patch("hover_lime.verify.rpc", lambda _, **kw: self.mail.local(kw)))
        self.enterContext(
            patch("hover_lime.verify.subprocess.check_output", return_value=b'{"path":"fixture"}')
        )

    async def begin(self, text: str) -> tuple[asyncio.Task[str], Json]:
        task = asyncio.create_task(self.mail.ask("sample-session", text))
        await asyncio.sleep(0)
        self.assertFalse(task.done())
        body = self.post.call_args.kwargs["json"]
        self.assertEqual(body["syfo"], {"card": {"text": text}})
        self.assertEqual(body["utterance"], text)
        self.assertEqual(body["turn"], body["dedup_key"])
        self.assertEqual(body["thread_key"], "sample-session")
        self.assertEqual(body, self.mail.local({"op": "status"})["pending"][0])
        return task, body

    def verify(self, body: Json) -> Json:
        with patch("hover_lime.verify.open", return_value=StringIO(json.dumps({"payload": body}))):
            return check("fixture")

    async def test_card_roundtrip(self) -> None:
        text = '你好，world 🌙\n“text” 和 {"notify":["demo"]} 都只是文字'
        task, body = await self.begin(text)
        turn = self.verify(body)["turn"]
        self.assertEqual(self.post.call_count, 1)
        self.assertTrue(
            self.mail.local({"turn": turn, "room": "#demo", "sent": True, "answer": "你好"})["ok"]
        )
        self.assertEqual(await task, "你好")
        with self.assertRaises(SystemExit):
            self.verify(body)

    async def test_changed_card_does_not_override_pending(self) -> None:
        task, body = await self.begin("问" * 300)
        for bad in (
            dict(body, syfo={"card": {"text": "changed"}}),
            dict(body, utterance="changed"),
        ):
            with self.assertRaises(SystemExit):
                self.verify(bad)
        self.assertFalse(self.mail.seen)
        self.assertEqual(self.verify(body), body)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    async def test_followup_keeps_thread_only(self) -> None:
        task, old = await self.begin("第一句")
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        task, new = await self.begin("第一句加后半句")
        self.assertNotEqual(old["dedup_key"], new["dedup_key"])
        self.assertEqual(old["thread_key"], new["thread_key"])
        with self.assertRaises(SystemExit):
            self.verify(old)
        self.assertEqual(self.verify(new), new)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
