from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from hover_lime.natural import Natural, StreamingVoice, lime_language, lime_reference


class TestLime(unittest.TestCase):
    def test_language(self) -> None:
        for text, expected in [
            ("嗯，你说。", "chinese"),
            ("Let's play!", "english"),
            ("来首 jazz 吧", "auto"),
            ("123", "auto"),
        ]:
            with self.subTest(text=text):
                self.assertEqual(lime_language(text), expected)

    def test_reject_unknown(self) -> None:
        with self.assertRaises(ValueError):
            StreamingVoice("unused", "voice_from_input")

    def test_reference_required(self) -> None:
        with tempfile.TemporaryDirectory(dir=".") as temp:
            root = Path(temp)
            (root / "voices").mkdir()
            (root / "voices/lime.wav").write_bytes(b"unapproved")
            with self.assertRaises(ValueError):
                lime_reference(root)

    def test_retains_presets(self) -> None:
        stub = Natural.__new__(Natural)
        stub.ref = None
        with self.assertRaises(ValueError):
            stub.options("你好", "lime")
        for name in ("vivian", "serena", "uncle_fu", "ryan"):
            args = stub.options("test", name)
            self.assertEqual(args["voice"], name)
            self.assertNotIn("ref_audio", args)
