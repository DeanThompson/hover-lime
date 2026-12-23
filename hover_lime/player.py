"""Per-connection music transport. Track IDs are never paths."""

from __future__ import annotations

import asyncio
import time
import wave
from typing import TYPE_CHECKING

from hover_lime.paths import SONGS
from hover_lime.speech import Opus

if TYPE_CHECKING:
    from hover_lime.dialog import Connection


TITLES = (
    "生日快乐",
    "铃儿响叮当",
    "平安夜",
    "欢乐颂",
    "卡农",
    "小星星",
    "雨落窗台",
    "周末列车",
    "云上漂流",
    "像素冒险",
)
GROUPS = {
    "christmas": (1, 2),
    "piano": (6, 4, 3),
    "classical": (4, 3, 5),
    "ambient": (8, 6, 2),
    "original": (6, 7, 8, 9),
    "any": tuple(range(10)),
}
CODES = (
    set(map(str, range(10)))
    | set(GROUPS)
    | {"list", "pause", "stop", "resume", "next", "previous", "current", "missing"}
)


class Song(str):
    intro: str = ""
    pass


class Player:
    def __init__(self) -> None:
        self.index: int | None = None
        self.pos = 0
        self.group = GROUPS["any"]
        self.active = False
        self.finished = False
        self.rotation: dict[str, int] = {}

    @property
    def resumable(self) -> bool:
        return self.index is not None and not self.active and not self.finished and self.pos > 0

    def choose(self, code: str) -> str:
        if code == "list":
            return (
                "内置十首器乐曲，有"
                + "、".join(TITLES[:6])
                + "。原创有钢琴雨落窗台、摇摆爵士周末列车、氛围音乐云上漂流、电子乐像素冒险。"
            )
        if code == "missing" or code not in CODES:
            return "曲库里还没有这首。你可以说，报一下歌单。"
        if code == "current":
            return (
                "最近一首是" + TITLES[self.index] + "。"
                if self.index is not None
                else "还没有播放记录。"
            )
        if code == "stop":
            self.pos = 0
            self.finished = True
            return "音乐已停止。"
        if code in ("pause", "resume"):
            if not self.resumable:
                return "没有暂停中的曲子。"
            if code == "pause":
                return "已暂停。"
        else:
            if code in GROUPS:
                self.group = GROUPS[code]
                k = self.rotation.get(code, 0)
                self.index = self.group[k % len(self.group)]
                self.rotation[code] = k + 1
            elif code in ("next", "previous"):
                k = self.group.index(self.index) if self.index is not None else -1
                self.index = self.group[(k + (1 if code == "next" else -1)) % len(self.group)]
            else:
                self.group = GROUPS["any"]
                self.index = int(code)
            self.pos = 0
            self.finished = False
        if self.index is None:
            raise RuntimeError("No song selected")
        return Song("正在播放《" + TITLES[self.index] + "》")

    async def stream(self, c: Connection, title: str) -> None:
        codec = Opus(2049)
        with wave.open(str(SONGS / f"{self.index}.wav"), "rb") as w:
            if (w.getframerate(), w.getnchannels(), w.getsampwidth()) != (16000, 1, 2):
                raise ValueError("music format")
            w.setpos(min(self.pos, w.getnframes()))
            c.playing = self.active = True
            try:
                await c.send("tts", state="start")
                await c.send("tts", state="sentence_start", text=str(title))
                await asyncio.sleep(0.095)
                start = time.monotonic()
                count = 0
                c.event("music_started", track=self.index, offset=self.pos)
                while True:
                    raw = w.readframes(960)
                    if not raw:
                        break
                    await asyncio.sleep(max(0, start + (count - 2) * 0.06 - time.monotonic()))
                    await c.ws.send_bytes(next(codec.frames(raw)))
                    count += 1
                    self.pos = w.tell()
                await asyncio.sleep(max(0, start + count * 0.06 - time.monotonic()))
                await c.send("tts", state="stop")
                self.finished = True
                self.pos = 0
                c.event("music_sent", track=self.index)
            finally:
                if not self.finished:
                    self.pos = max(0, self.pos - 2880)
                self.active = False
