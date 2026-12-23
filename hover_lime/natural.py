"""Local Qwen custom voices. Only synthesizes the exact reply text."""

from __future__ import annotations

import asyncio
import hashlib
import io
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import TYPE_CHECKING

import numpy as np
import soxr

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Iterable, Iterator
    from typing import Any

    from hover_lime.contracts import Json


STYLES = {
    "aiden": "自然流畅的普通话，语速稍快，连贯地说完，语气平实。",
    "serena": "用温柔自然的普通话，像在旁边跟熟悉的朋友聊天。轻松，带一点笑意，停顿自然，语速正常。不要播音腔，不撒娇。",
    "vivian": "用清亮、松弛的普通话，像跟朋友说一个刚想到的有趣点子。语气轻快，带一点笑意，别像客服，不要朗诵。",
    "uncle_fu": "用自然的普通话，像坐在旁边和老朋友说话。声音温暖、略低，轻松，有一点幽默感。语速正常，不要播音腔。",
    "ryan": "用普通话，年轻放松，像在跟朋友聊天。说话干净利落，嘴角有一点笑意，别用播音腔。",
}


# Only the approved synthetic VoiceDesign sample, never a live recording.
LIME_SHA256 = "f3c32f16ad4f505b3e025f47ddc0b09a8fd38edd2139a047b56be59aecf04d79"
LIME_TRANSCRIPT = (
    "诶，我想到个好玩的，Let's play a little game！用三个emoji猜电影，你先来还是我先来？"
)


def lime_language(text: str) -> str:
    if re.search(r"[一-鿿]", text):
        return "auto" if re.search("[A-Za-z]", text) else "chinese"
    return "english" if re.search("[A-Za-z]", text) else "auto"


def lime_reference(models: Path) -> Any:
    data = (models / "voices/lime.wav").read_bytes()
    if hashlib.sha256(data).hexdigest() != LIME_SHA256:
        raise ValueError("invalid lime reference")
    import mlx.core as mx
    import soundfile as sf

    pcm, rate = sf.read(io.BytesIO(data), dtype="float32")
    if rate != 24000 or pcm.ndim != 1 or not np.isfinite(pcm).all():
        raise ValueError("invalid lime audio")
    return mx.array(pcm)


class Natural:
    def __init__(self, path: Path, voice: str | None = None) -> None:
        os.environ["HF_HUB_OFFLINE"] = "1"
        os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
        os.environ["TOKENIZERS_PARALLELISM"] = "false"
        from mlx_audio.tts.utils import load_model

        path = Path(path).resolve()
        self.ref = None
        if voice == "lime":
            self.ref = lime_reference(path.parent)
            path = path.parent / "qwen-base"
        self.model = load_model(str(path))
        if voice == "lime" and (
            self.model.config.tts_model_type != "base"
            or self.model.speaker_encoder is None
            or not self.model.speech_tokenizer.has_encoder
        ):
            raise ValueError("lime needs the Base voice encoder")

    def options(self, text: str, voice: str) -> Json:
        if voice == "lime":
            if self.ref is None:
                raise ValueError("lime not initialized")
            import mlx.core as mx

            mx.random.seed(265)
            return {
                "ref_audio": self.ref,
                "ref_text": LIME_TRANSCRIPT,
                "lang_code": lime_language(text),
            }
        if voice == "aiden":
            import mlx.core as mx

            mx.random.seed(42)
        return {"voice": voice, "instruct": STYLES[voice], "lang_code": "chinese"}

    def generate(self, text: str, voice: str) -> Iterator[bytes]:
        gain = 29500 if voice == "lime" else 37000
        resampler = soxr.ResampleStream(24000, 16000, 1, dtype="float32")
        for item in self.model.generate(
            text=text,
            **self.options(text, voice),
            stream=True,
            streaming_interval=0.48,
            temperature=0.68,
            top_p=0.9,
            top_k=40,
            max_tokens=min(550, max(80, len(text) * 7 + 36)),
        ):
            if item.sample_rate != 24000:
                raise ValueError("unexpected TTS rate")
            a = np.asarray(item.audio, dtype="float32").reshape(-1)
            if a.size:
                b = resampler.resample_chunk(a)
                if b.size:
                    yield np.clip(b * gain, -32500, 32500).astype("<i2").tobytes()
        tail = resampler.resample_chunk(np.zeros(0, dtype="float32"), last=True)
        yield np.clip(tail * gain, -32500, 32500).astype("<i2").tobytes() + bytes(3840)


def compact_pauses(stream: Iterable[bytes]) -> Iterator[bytes]:
    """Bound near-silence across streaming chunks without resampling speech."""
    tail = b""
    quiet = 0
    for chunk in stream:
        data = tail + chunk
        end = len(data) // 320 * 320
        tail = data[end:]
        if not end:
            continue
        frames = np.frombuffer(data[:end], dtype="<i2").reshape(-1, 160)
        keep = []
        for peak in np.max(np.abs(frames.astype(np.int32)), axis=1):
            quiet = quiet + 1 if peak < 200 else 0
            keep.append(quiet <= 32)
        if any(keep):
            yield frames[keep].tobytes()
    if tail:
        yield tail


class StreamingVoice:
    def __init__(self, path: Path, name: str) -> None:
        if name != "lime" and name not in STYLES:
            raise ValueError("unknown speaker")
        self.name = name
        self.pool = ThreadPoolExecutor(1, thread_name_prefix="tts")
        self.engine = self.pool.submit(Natural, path, name).result()

    async def chunks(self, text: str) -> AsyncIterator[bytes]:
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[bytes | None] = asyncio.Queue()
        cancel = threading.Event()

        def feed() -> None:
            try:
                stream = self.engine.generate(text, self.name)
                if self.name == "aiden":
                    stream = compact_pauses(stream)
                for data in stream:
                    if cancel.is_set():
                        break
                    loop.call_soon_threadsafe(queue.put_nowait, data)
            finally:
                loop.call_soon_threadsafe(queue.put_nowait, None)

        job = loop.run_in_executor(self.pool, feed)
        try:
            while True:
                data = await asyncio.wait_for(queue.get(), timeout=18)
                if data is None:
                    break
                yield data
            await job
        finally:
            cancel.set()


if __name__ == "__main__":
    import sys
    import wave

    d = Path(sys.argv[1])
    p = d / "auditions"
    p.mkdir(exist_ok=True)
    voice = None
    for name in sys.argv[2:] or ["serena", "vivian", "uncle_fu", "ryan"]:
        if voice is None or (name == "lime") != (voice.ref is not None):
            voice = Natural(d / "models/qwen", name)
        started = time.monotonic()
        chunks: list[bytes] = []
        for chunk in voice.generate(
            "我在呢。你猜我刚才想到什么了？要是给月亮装上两个轮子，它今晚能跑多远？",
            name,
        ):
            if not chunks:
                print(
                    name,
                    "first chunk",
                    round(time.monotonic() - started, 2),
                    flush=True,
                )
            chunks.append(chunk)
        pcm = b"".join(chunks)
        with wave.open(str(p / (name + ".wav")), "wb") as f:
            f.setparams((1, 2, 16000, 0, "NONE", "none"))
            f.writeframes(pcm)
        print(
            name,
            "total",
            round(time.monotonic() - started, 2),
            "duration",
            len(pcm) / 32000,
            flush=True,
        )
