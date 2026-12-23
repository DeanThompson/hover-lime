from __future__ import annotations

import unittest

from hover_lime.natural import compact_pauses


class Pace(unittest.TestCase):
    def test_pause_crosses_chunks(self) -> None:
        speech = b"\x00\x10" * 1600
        raw = speech + bytes(32000) + speech + bytes(9600) + speech
        out = b"".join(compact_pauses(raw[i : i + 784] for i in range(0, len(raw), 784)))
        self.assertEqual(out, speech + bytes(10240) + speech + bytes(9600) + speech)
