"""Checkout portability and safety checks. No board, model download or webhook."""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from firmware.wake import CAPACITY, COMMAND, assemble, inspect_image
from hover_lime.cli import pairing, write_pairing
from hover_lime.device import url
from hover_lime.dialog import Connection
from hover_lime.hybrid import Local
from hover_lime.models import ensure_file, sha256
from hover_lime.natural import LIME_SHA256
from hover_lime.paths import ROOT
from hover_lime.rehearsal import Receiver
from hover_lime.relay import Relay, setup, syfo_mail

DEVICE = "02:00:00:00:00:01"
ADDRESS = "192.168.10.20"
HOOK = "https://example.invalid/api/hooks/00000000-0000-4000-8000-000000000001"


class Installation(unittest.TestCase):
    def test_unique_and_private(self) -> None:
        config = pairing(DEVICE, ADDRESS)
        fresh = pairing(DEVICE, ADDRESS)
        self.assertNotEqual(config["slot"], fresh["slot"])
        self.assertNotEqual(config["pair"], fresh["pair"])
        with tempfile.TemporaryDirectory() as root:
            run = Path(root) / "run"
            write_pairing(run, config)
            with self.assertRaises(FileExistsError):
                write_pairing(run, fresh)
            self.assertEqual((run / "config.json").stat().st_mode & 0o777, 0o600)
            self.assertEqual(json.loads((run / "config.json").read_text()), config)
            self.assertNotIn("hook", config)

    def test_lan_and_mdns(self) -> None:
        config = pairing(DEVICE, ADDRESS, "robot.local")
        self.assertEqual(url(config), "http://robot.local:8194/ota/" + config["slot"])
        self.assertTrue(url(pairing(DEVICE, ADDRESS)).startswith(f"http://{ADDRESS}:18194/ota/"))
        for ip in ("0.0.0.0", "127.0.0.1", "8.8.8.8", "169.254.1.1"):
            with self.assertRaises(ValueError):
                pairing(DEVICE, ip)
        with self.assertRaises(ValueError):
            pairing(DEVICE, ADDRESS, "not-a-host/path.local")

    def test_public_config_ignores_existing_credentials(self) -> None:
        with patch.dict(os.environ, {"HOVER_HOOK_KEY": "test-only"}):
            mail = setup(pairing(DEVICE, ADDRESS), False)
            self.assertTrue(mail.local_only)
            self.assertIsNone(mail.hook)
            self.assertFalse(mail.window.remaining())
            self.assertEqual(mail.local({"op": "status"})["mode"], "local")
        with self.assertRaises(ValueError):
            setup(dict(pairing(DEVICE, ADDRESS), hook=HOOK), False)

    def test_webhook_requires_valid_route(self) -> None:
        for uri in (
            HOOK.replace("https", "http"),
            HOOK + "?key=invalid",
            HOOK + "#x",
            HOOK + "/more",
        ):
            with self.assertRaises(ValueError):
                syfo_mail(uri, "fixture", "Echo")
        with self.assertRaises(ValueError):
            syfo_mail(HOOK, "fixture", "bad\nname")
        self.assertTrue(syfo_mail(HOOK, "fixture", "Echo").task_route)

    def test_reference_digest(self) -> None:
        self.assertEqual(sha256(ROOT / "assets/lime.wav"), LIME_SHA256)

    def test_cached_model_requires_correct_digest(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "model"
            path.write_bytes(b"abcd")
            with self.assertRaises(ValueError):
                ensure_file(path, {"sha256": "0" * 64, "bytes": 4}, "unused", True)

    def test_resources(self) -> None:
        self.assertEqual(COMMAND["text"], "你好青柠")
        self.assertEqual(COMMAND["command"], "ni hao qing ning")
        sample = {"index.json": (0, 0, b"{}"), "sample.eaf": (1, 2, b"pixel")}
        data = assemble(sample)
        self.assertEqual(inspect_image(data), sample)
        for bad in (data[:-1], data[:-1] + b"x", data + bytes(4)):
            with self.assertRaises(ValueError):
                inspect_image(bad)
        with self.assertRaises(ValueError):
            assemble({"too-large": (0, 0, bytes(CAPACITY))})


class LocalConversation(unittest.IsolatedAsyncioTestCase):
    async def test_no_delegation_locally(self) -> None:
        mail = setup(pairing(DEVICE, ADDRESS), False)
        relay = Relay({}, None, mail)
        relay.local_chat = Local(Path("unused"))
        conn = mail.conn = Connection(relay, Receiver(), "a" * 24)
        try:
            self.assertIsNotNone(conn.chat)
            assert conn.chat is not None
            with (
                patch.object(mail, "post_notice", new_callable=AsyncMock) as post,
                patch.object(relay.local_chat, "ask", return_value=["consult"]),
            ):
                self.assertIn("没有连接", await conn.chat.respond("请帮我查最新消息"))
                post.assert_not_called()
        finally:
            await conn.cancel()

    async def test_agent_name_is_consistent(self) -> None:
        mail = syfo_mail(HOOK, "test-only", "云杉")
        relay = Relay({}, None, mail)
        relay.local_chat = Local(Path("unused"), mail.agent_name)
        conn = mail.conn = Connection(relay, Receiver(), "a" * 24)
        try:
            assert conn.chat is not None
            with patch.object(relay.local_chat, "ask", return_value=["skills"]):
                self.assertIn("云杉", await conn.chat.respond("你能做什么"))
            self.assertIn("云杉", await conn.chat.report())
            self.assertEqual(conn.chat.agent_name, relay.local_chat.agent_name)
        finally:
            await conn.cancel()
