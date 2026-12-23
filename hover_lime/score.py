"""Local instrumental arrangements. Each score cell is an eighth note."""

from __future__ import annotations

import wave
from functools import lru_cache
from typing import TYPE_CHECKING

import numpy as np

from hover_lime.paths import SONGS

if TYPE_CHECKING:
    from hover_lime.contracts import Score


SR = 16000
# upper-case degrees in the next octave, zero = leading tone below tonic
notes = dict(
    zip(
        "zxyw01234567ABCDEFG",
        [-9, -7, -5, -3, -1, 0, 2, 4, 5, 7, 9, 11, 12, 14, 16, 17, 19, 21, 23],
    )
)
chords = {
    "C": (0, 4, 7, 12),
    "G": (-5, -1, 2, 7),
    "F": (-7, -3, 0, 5),
    "a": (-3, 0, 4, 9),
    "e": (-8, -5, -1, 4),
    "d": (-10, -7, -3, 2),
    "D": (-10, -6, -3, 2),
    "b": (-1, 2, 5, 9),
    "E": (-8, -4, -1, 4),
}
# chord and melody
birthday = (
    "C....yy Cx-y-1- G0---yy Gx-y-2- C1---yy C5-3-1- F0-x-44 C3-1-2- C1-----".replace("yy", "yy")
    .replace("x-y", "w-y")
    .replace("0-x", "0-w")
)
bells = "C3-3-3--- C3-3-3--- C3-5-1-2- C3------- F4-4-4-4- C4-3-3-33 G3-2-2-3- G2---5--- C3-3-3--- C3-3-3--- C3-5-1-2- C3------- F4-4-4-4- C4-3-3-33 G5-5-4-2- C1-------"
silent = "C5--65- C3----- C5--65- C3----- GB---B- G7----- FA---A- C5----- F6---6- FA--76- C5--65- C3----- F6---6- FA--76- C5--65- C3----- GB---B- GD--B7- CA----- CC----- CA-5-3- G5--42- C1----- C1-----"
ode = "C3-3-4-5- G5-4-3-2- C1-1-2-3- G3--22--- C3-3-4-5- G5-4-3-2- C1-1-2-3- C2--11--- G2-2-3-1- C2-343-1- G2-343-2- G1-2-y--- C3-3-4-5- G5-4-3-2- C1-1-2-3- C2--11---"
star = "C1-1-5-5- F6-6-5--- F4-4-3-3- C2-2-1--- C5-5-4-4- G3-3-2--- C5-5-4-4- G3-3-2--- C1-1-5-5- F6-6-5--- F4-4-3-3- C2-2-1---"
canon = "C3------- G2------- a1------- e0------- Fw------- C y------- Fw------- G0------- C1-3-5-3- G2-5-7-5- a6-3-1-3- e5-3-0-3- F4-6-A-6- C5-3-1-3- F6-4-2-4- G5-2-0-2- C345-345- G5-765432 a123-123- e3-543210 Fw12-4-6- C5-345-3- F4-321-2- G3-2-0-2- C1-------".replace(
    "C y", "Cy"
)
# Original compositions
rain = "a3--56-3- F1---.234 C5--32-1- G2------- a3--56-A- F6-5-4--3 d2-4-6-4- G5------. F6--5A-6- e5--32-3- d4-321-2- a3---.1-2 F3-456--4 C3--51--3 G2---0-2- C1-------"
train = "C.35-6-53 a.3-1.235 F6-6-5-43 G2--5.2-0 C.35-6-5A a.6-5.3-1 d2-42.4-6 G5---.2-3 F4-6-A-64 C3-5-.3-1 D2-6-.6-2 G5-7-B--5 C.35-6-53 a.3-1.235 F6-54G321 C1-------".replace(
    "G321", "5321"
)
sky = "F6---5-3- C1------- a3-5-6--- G2------- F4-6-A--- C5---3--- d2---4--- G5------- aA---C-B- e7---5--- F6---4-3- C5------- F4---6-5- a3---1--- G2---0--- C1-------"
pixel = "a636A63A6 F414A4164 C535C5353 G252B2575 a6-3-6A-C FBA65-4-1 d2-462-4A G7-5-2-35 a6A-CA-63 F46-A6-41 C35-C5-31 G25-B7-52 a6A-CA-63 F46-A6-41 G2-57B-75 C1---A---"
tracks = [
    (birthday, 98, "box", 2, 5),
    (bells, 124, "bells", 1, 2),
    (silent, 76, "soft", 1, 0),
    (ode, 112, "grand", 1, 2),
    (canon, 82, "grand", 1, 2),
    (star, 90, "box", 2, 0),
    (rain, 78, "soft", 1, 3),
    (train, 112, "swing", 2, 0),
    (sky, 65, "pad", 1, 0),
    (pixel, 138, "chip", 2, 0),
]


@lru_cache(maxsize=512)
def tone(n: int, d: float, style: str) -> np.ndarray:
    t = np.arange(int((d + 1.1) * SR)) / SR
    phase = 2 * np.pi * 440 * 2 ** ((n - 69) / 12) * t
    p = {
        "box": [1, 0.25, 0.06, 0.14],
        "bells": [1, 0.28, 0.08, 0.3],
        "soft": [1, 0.22, 0.08, 0.02],
        "grand": [1, 0.4, 0.19, 0.07],
        "swing": [1, 0.21, 0.16, 0.08],
        "pad": [1, 0.18, 0.07, 0.02],
        "chip": [1, 0.04, 0.27, 0.04, 0.12],
    }[style]
    attack = {"pad": 0.28, "soft": 0.018, "chip": 0.004}.get(style, 0.006)
    y = sum(
        v
        * np.sin(phase * i * (1 + 0.00009 * i * i))
        * np.exp(-t * i * (0.15 if style == "pad" else 0.95))
        for i, v in enumerate(p, 1)
        if 440 * 2 ** ((n - 69) / 12) * i < 7400
    )
    if style in ("pad", "grand", "soft"):
        y += 0.24 * np.sin(phase * 1.003) * np.exp(-t * 0.8)
    return (
        y
        * (1 - np.exp(-t / attack))
        * np.exp(-np.maximum(t - d, 0) * (35 if style == "chip" else 5))
    )


def render(spec: Score) -> bytes:
    score, bpm, style, reps, transpose = spec
    bars = score.split()
    beat = 30 / bpm
    size = len(bars[0]) - 1
    assert all(len(b) == size + 1 for b in bars), [b for b in bars if len(b) != size + 1]
    x = np.zeros(int((beat * size * len(bars) * reps + 2.6) * SR))
    rng = np.random.default_rng(23)

    def add(i: int, n: int, length: float, level: float, voice: str) -> None:
        start = int(
            (
                0.04
                + beat * (i + (0.24 if style == "swing" and i % 2 else 0))
                + rng.uniform(0, 0.009)
            )
            * SR
        )
        z = tone(60 + n + transpose, round(length * beat, 3), voice)
        x[start : start + len(z)] += z * level * rng.uniform(0.94, 1.04)

    for j, b in enumerate(bars * reps):
        base = j * size
        h = chords[b[0]]
        m = b[1:]
        for k, v in enumerate(m):
            if v in ".-":
                continue
            length = 1
            while k + length < size and m[k + length] == "-":
                length += 1
            add(base + k, notes[v], length * 0.94, 0.83 if k % 2 else 0.97, style)
            if j >= len(bars) and k % 2 == 0:
                add(base + k, notes[v] + 12, length * 0.75, 0.17, "box")
        if not j and m.startswith("...."):
            continue
        add(base, h[0] - 12, size * 0.72, 0.45, "soft")
        for k in range(size):
            if style == "pad":
                if k < 3:
                    add(base + k, h[k], size - k, 0.17, "pad")
            elif style in ("swing", "chip"):
                if k in (1, 4, 7):
                    for n in h[1:]:
                        add(base + k, n - 12, 1, 0.16, style)
                if k in (0, 4):
                    add(base + k, h[0] - 12, 1, 0.36, "chip")
                t = np.arange(2000) / SR
                hit = (
                    0.32 * np.sin(2 * np.pi * (110 * t - 235 * t * t)) * np.exp(-t * 30)
                    if k % 4 == 0
                    else rng.normal(size=len(t))
                    * (0.115 if k % 4 == 2 else 0.047)
                    * np.exp(-t * 55)
                )
                start = int((base + k) * beat * SR)
                x[start : start + len(hit)] += hit
            elif style in ("box", "bells") and k in (2, 4, 6):
                for n in h[1:]:
                    add(base + k, n - 12, 1.5, 0.18, "soft")
            elif style in ("soft", "grand"):
                n = h[[0, 2, 3, 1, 2, 1, 3, 2][k]]
                add(base + k, n - 12, 2, 0.25, "soft")
    for delay, g in [(0.071, 0.12), (0.139, 0.085), (0.233, 0.06)]:
        k = int(delay * SR)
        x[k:] += g * x[:-k].copy()
    x[-SR:] *= np.linspace(1, 0, SR)
    x = np.tanh(x * 0.115 / np.sqrt(np.mean(x * x))) * 0.86
    return (x * 32767).astype("<i2").tobytes()


def write_catalog() -> None:
    root = SONGS
    root.mkdir(parents=True, exist_ok=True)
    for i, spec in enumerate(tracks):
        data = render(spec)
        with wave.open(str(root / f"{i}.wav"), "wb") as w:
            w.setparams((1, 2, SR, 0, "NONE", "NONE"))
            w.writeframes(data)
        print(i, round(len(data) / 32000, 1))


if __name__ == "__main__":
    write_catalog()
