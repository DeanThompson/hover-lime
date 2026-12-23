from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import numpy as np

from hover_lime.dialog import Connection
from hover_lime.relay import Mail, Relay
from hover_lime.speech import Endpoint


class Live(unittest.IsolatedAsyncioTestCase):
    async def test_connect_does_not_grant_permissions(self) -> None:
        m = Mail(task_route=True)
        r = Relay({"discover_tools": True}, None, m)
        r.local_chat = Mock()
        ws = SimpleNamespace(
            closed=True,
            send_json=AsyncMock(),
            receive_json=AsyncMock(
                return_value=dict(
                    type="hello", version=1, audio_params=r.audio, features={"mcp": True}
                )
            ),
        )
        c = m.conn = Connection(r, ws, "1" * 24)
        c.tools.start = Mock()
        await c.run()
        self.assertFalse(m.window.session)
        self.assertIsNone(m.window.scope)
        r.end_session(c)
        self.assertFalse(m.window.remaining())

    def test_noise(self) -> None:
        e = Endpoint()
        e.vad = Mock(is_speech=lambda *a: True)
        for i in range(200):
            frame = np.full(160, 1500 if i < 65 else 150, dtype=np.int16)
            if e.feed(frame.tobytes()):
                break
        self.assertLess(i, 130)
