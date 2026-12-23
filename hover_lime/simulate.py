"""Hardware-independent validation, using actual Opus, ASR, VAD, and TTS."""

from __future__ import annotations

import asyncio
import hashlib
import json
import secrets
import sys
import time
import wave
from pathlib import Path

from aiohttp import ClientSession, WSMsgType

from hover_lime.relay import AUDIO
from hover_lime.speech import Opus, Speech


def say(msg: object) -> None:
    print(msg, flush=True)


def init(d: Path) -> None:
    root = d / "bench"
    root.mkdir(mode=0o700, exist_ok=True)
    (root / "config.json").write_text(
        json.dumps(
            {
                "ip": "127.0.0.1",
                "port": 18193,
                "slot": secrets.token_urlsafe(24),
                "device": "02:00:00:00:00:01",
                "pair": secrets.token_urlsafe(32),
            }
        )
    )
    s = Speech(d / "models")
    for n, question in enumerate(
        ["请你选一种水果，给它起个有趣的名字。", "刚才那种水果叫什么名字？"]
    ):
        (root / f"test{n}.pcm").write_bytes(s.speak(question, sid=8))


async def main(d: Path, live: bool) -> None:
    bench = d / "bench"
    conf = json.loads(((d / "run" if live else bench) / "config.json").read_text())
    root = f"http://{conf['ip']}:{conf['port']}"
    async with ClientSession() as http:
        h = {"Device-Id": conf["device"], "Protocol-Version": "1"}
        url = root + "/ota/" + conf["slot"]
        async with http.post(url, json={}) as resp:
            assert resp.status == 404
        async with http.post(url, json={}, headers=h) as resp:
            assert resp.status == 200
            obj = await resp.json()
            assert "firmware" not in obj and "mqtt" not in obj
            ws = obj["websocket"]
            assert ws["version"] == 1
        async with http.get(root + "/voice", headers=h) as resp:
            assert resp.status == 403
        h["Authorization"] = "Bearer " + ws["token"]
        async with http.ws_connect(ws["url"], headers=h) as link:
            await link.send_json(
                {
                    "type": "hello",
                    "version": 1,
                    "audio_params": AUDIO,
                    "transport": "websocket",
                    "features": {"mcp": True},
                }
            )
            ack = await link.receive_json(timeout=3)
            assert ack["type"] == "hello" and ack["audio_params"] == AUDIO
            sid = ack["session_id"]
            say("PASS device pairing, wrong client rejected, no firmware or MQTT, Opus 16k/60ms")
            codec = Opus()
            await link.send_json(
                {
                    "session_id": sid,
                    "type": "listen",
                    "state": "detect",
                    "text": "唤醒词",
                }
            )
            for n in range(2):
                await link.send_json(
                    {
                        "session_id": sid,
                        "type": "listen",
                        "state": "start",
                        "mode": "auto",
                    }
                )
                pcm = (bench / f"test{n}.pcm").read_bytes() + bytes(32000)
                for chunk in codec.frames(pcm):
                    await link.send_bytes(chunk)
                t0 = time.monotonic()
                msg = await link.receive_json(timeout=10)
                assert msg == {"type": "llm", "session_id": sid, "emotion": "thinking"}
                say("PASS quiet thinking indicator")
                data = bytearray()
                start = answer = None
                while True:
                    item = await link.receive(timeout=105)
                    if item.type == WSMsgType.BINARY:
                        if not data:
                            say(("first_audio_seconds", round(time.monotonic() - t0, 2)))
                        assert start and answer
                        data += codec.unpack(item.data)
                        continue
                    assert item.type == WSMsgType.TEXT
                    packet = item.json()
                    assert packet["type"] == "tts" and packet["session_id"] == sid
                    if packet["state"] == "start":
                        start = True
                    if packet["state"] == "sentence_start":
                        answer = packet["text"]
                        say(("Agent", answer))
                    if packet["state"] == "stop":
                        break
                assert isinstance(answer, str)
                assert len(data) > 4000 and any(data)
                with wave.open(str(bench / f"reply{n}.wav"), "wb") as w:
                    w.setparams((1, 2, 16000, 0, "NONE", "none"))
                    w.writeframes(data)
                say(
                    (
                        "audio_duration",
                        len(data) / 32000,
                        "text_hash",
                        hashlib.sha256(answer.encode()).hexdigest()[:12],
                    )
                )
                if "没接通" in answer or "没有听清" in answer:
                    raise RuntimeError("not answered")
            say("PASS two voice turns, same connection")


if __name__ == "__main__":
    d = Path(sys.argv[1])
    if sys.argv[2] == "init":
        init(d)
    else:
        assert sys.argv[2] in ["bench", "live"]
        asyncio.run(main(d, sys.argv[2] == "live"))
