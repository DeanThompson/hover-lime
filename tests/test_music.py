from __future__ import annotations

import asyncio
import unittest
import wave
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import numpy as np

from hover_lime.hybrid import validate
from hover_lime.paths import SONGS
from hover_lime.player import TITLES, Player, Song
from hover_lime.speech import Opus


class Playback(unittest.IsolatedAsyncioTestCase):
    def test_catalog(self) -> None:
        p = Player()
        self.assertNotIsInstance(p.choose("resume"), Song)
        for i, title in enumerate(TITLES):
            self.assertIn(title, p.choose(str(i)))
        self.assertIn(TITLES[0], p.choose("next"))
        self.assertIn(TITLES[9], p.choose("previous"))
        self.assertEqual(len({p.choose("original") for _ in range(4)}), 4)
        self.assertIsNone(validate(["music", "../config.json"]))
        self.assertIsNone(validate(["music", "10"]))

    def test_codec(self) -> None:
        for i in range(len(TITLES)):
            with wave.open(str(SONGS / f"{i}.wav")) as w:
                raw = w.readframes(w.getnframes())
            codec = Opus(2049)
            sound = (
                np.frombuffer(
                    b"".join(codec.unpack(f) for f in codec.frames(raw)), dtype="<i2"
                ).astype(float)
                / 32768
            )
            self.assertGreater(len(sound), 16000 * 30)
            self.assertLess(abs(sound).max(), 0.99)
            self.assertTrue(0.05 < np.sqrt(np.mean(sound**2)) < 0.16)

    async def test_interrupt_resume(self) -> None:
        p = Player()
        c = SimpleNamespace(
            send=AsyncMock(), ws=SimpleNamespace(send_bytes=AsyncMock()), event=Mock()
        )
        c.ws.send_bytes.side_effect = [None] * 10 + [asyncio.CancelledError()]
        with patch("hover_lime.player.asyncio.sleep", new=AsyncMock()):
            with self.assertRaises(asyncio.CancelledError):
                await p.stream(c, p.choose("3"))
            self.assertEqual(p.pos, 7 * 960)
            self.assertFalse(p.active)
            self.assertIn("暂停", p.choose("pause"))
            c.ws.send_bytes = AsyncMock()
            await p.stream(c, p.choose("resume"))
            self.assertTrue(p.finished)
            self.assertEqual(c.send.await_args.kwargs["state"], "stop")
            self.assertEqual(p.pos, 0)
