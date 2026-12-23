"""Local audio only. No microphone access, cloud ASR or fallback dialogue model."""

from __future__ import annotations

import ctypes as ct
import threading
from collections import Counter, deque
from ctypes.util import find_library
from pathlib import Path
from typing import TYPE_CHECKING

import numpy as np
import sherpa_onnx as so
import soxr
import webrtcvad

if TYPE_CHECKING:
    from collections.abc import Iterator
    from typing import Any


RATE = 16000
FRAME = 960
N = ct.c_int
P = ct.c_void_p
lib = ct.CDLL(find_library("opus") or "/opt/homebrew/lib/libopus.dylib")


def native(name: str, ret: Any, *args: Any) -> Any:
    func = getattr(lib, "opus_" + name)
    func.argtypes, func.restype = args, ret
    return func


make_enc = native("encoder_create", P, N, N, N, ct.POINTER(N))
make_dec = native("decoder_create", P, N, N, ct.POINTER(N))
free_enc = native("encoder_destroy", None, P)
free_dec = native("decoder_destroy", None, P)
encode = native("encode", N, P, P, N, P, N)
decode = native("decode", N, P, P, N, P, N, N)


class Opus:
    def __init__(self, application: int = 2048) -> None:
        self.enc = self.dec = None
        err = N()
        self.enc = make_enc(RATE, 1, application, ct.byref(err))
        if not self.enc or err.value:
            raise ValueError("opus encoder")
        self.dec = make_dec(RATE, 1, ct.byref(err))
        if not self.dec or err.value:
            raise ValueError("opus decoder")

    def frames(self, pcm: bytes) -> Iterator[bytes]:
        out = ct.create_string_buffer(1500)
        for pos in range(0, len(pcm), FRAME * 2):
            part = pcm[pos : pos + FRAME * 2].ljust(FRAME * 2, b"\0")
            n = encode(self.enc, part, FRAME, out, len(out))
            if n < 1:
                raise ValueError("opus encode")
            yield out.raw[:n]

    def unpack(self, data: bytes) -> bytes:
        if not 1 <= len(data) <= 1500:
            raise ValueError("packet size")
        out = ct.create_string_buffer(FRAME * 2)
        n = decode(self.dec, data, len(data), out, FRAME, 0)
        if n not in (160, 320, 640, 960):
            raise ValueError("unsupported opus frame")
        return out.raw[: 2 * n]

    def __del__(self) -> None:
        if self.enc:
            free_enc(self.enc)
        if self.dec:
            free_dec(self.dec)


class Speech:
    def __init__(self, path: Path, sid: int = 3) -> None:
        a = Path(path) / "asr"
        t = Path(path) / "tts"
        self.lock = threading.Lock()
        self.asr = so.OfflineRecognizer.from_sense_voice(
            model=str(a / "model.int8.onnx"),
            tokens=str(a / "tokens.txt"),
            num_threads=4,
            language="auto",
            use_itn=True,
        )
        voice = so.OfflineTtsKokoroModelConfig(
            model=str(t / "model.int8.onnx"),
            voices=str(t / "voices.bin"),
            tokens=str(t / "tokens.txt"),
            data_dir=str(t / "espeak-ng-data"),
            lexicon=",".join(str(t / v) for v in ["lexicon-zh.txt", "lexicon-us-en.txt"]),
        )
        cfg = so.OfflineTtsConfig(
            model=so.OfflineTtsModelConfig(kokoro=voice, num_threads=4),
            rule_fsts=",".join(
                str(t / v) for v in ["date-zh.fst", "number-zh.fst", "phone-zh.fst"]
            ),
        )
        self.tts = so.OfflineTts(cfg)
        self.sid = sid

    def transcribe(self, pcm: bytes) -> str:
        with self.lock:
            # Short phrases can drift on a single frame boundary. Recheck
            # against two alternative leading silences, never with another LLM.
            variants = []
            for pad in (0, 6400, 1600):
                s = self.asr.create_stream()
                s.accept_waveform(
                    RATE,
                    np.frombuffer(bytes(pad) + pcm, dtype="<i2").astype("float32") / 32768,
                )
                self.asr.decode_stream(s)
                variants.append(s.result.text.strip())
                if len(pcm) > 320000 or (len(variants) == 2 and variants[0] == variants[1]):
                    break
            return Counter(variants).most_common(1)[0][0]

    def speak(self, text: str, sid: int | None = None) -> bytes:
        with self.lock:
            sound = self.tts.generate(text, sid=self.sid if sid is None else sid, speed=1.05)
            samples = soxr.resample(
                np.asarray(sound.samples, dtype="float32"), sound.sample_rate, RATE
            )
            if len(samples) < 320 or np.max(np.abs(samples)) < 0.001:
                raise ValueError("empty voice")
            gain = min(3.0, 0.88 / np.max(np.abs(samples)))
            return np.clip(samples * gain * 32767, -32768, 32767).astype("<i2").tobytes() + bytes(
                3840
            )


class Endpoint:
    """10ms frames, 300ms pre-roll, 480ms final silence, max 8s per utterance."""

    def __init__(self) -> None:
        self._reset()

    def _reset(self) -> None:
        self.vad = webrtcvad.Vad(3)
        self.levels: deque[float] = deque(maxlen=150)
        self.tail: deque[bytes] = deque(maxlen=30)
        self.votes: deque[bool] = deque(maxlen=12)
        self.active: list[bytes] = []
        self.quiet = 0
        self.last_endpoint: int | None = None

    def feed(self, pcm: bytes) -> bytes | None:
        for p in range(0, len(pcm), 320):
            frame = pcm[p : p + 320]
            if len(frame) != 320:
                break
            level = float(np.abs(np.frombuffer(frame, np.int16).astype(np.float32)).mean())
            self.levels.append(level)
            gate = 12.0
            if len(self.levels) >= 45:
                levels = sorted(self.levels)
                floor = levels[len(levels) // 5]
                gate = max(gate, min(1.55 * floor, 0.35 * levels[-5]))
                if len(levels) >= 100 and levels[-5] < 1.55 * floor:
                    gate = max(gate, 1.55 * floor)
            speech = self.vad.is_speech(frame, RATE) and level >= gate
            if self.active:
                self.active.append(frame)
                self.quiet = 0 if speech else self.quiet + 1
                if self.quiet >= 48 or len(self.active) >= 800:
                    at = len(self.active) - self.quiet if self.quiet >= 48 else None
                    result = self.finish()
                    self.last_endpoint = at
                    # A size cap can land inside a 60 ms packet. Keep the remaining
                    # frames for the next segment instead of losing up to 50 ms.
                    if p + 320 < len(pcm):
                        self.feed(pcm[p + 320 :])
                    return result
            else:
                self.tail.append(frame)
                self.votes.append(speech)
                if sum(self.votes) >= 8:
                    self.active = list(self.tail)

        return None

    def finish(self) -> bytes | None:
        result = b"".join(self.active)
        self._reset()
        return result or None
