"""Process and I/O boundaries. Narrow untrusted wire data before use."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any, Protocol, TypedDict

from aiohttp import WSMessage

Json = dict[str, Any]
Message = dict[str, str]
History = list[Message]
Query = Json | History
Score = tuple[str, int, str, int, int]
Command = tuple[str, Json]
Parts = dict[str, tuple[int, int, int, int, int]]
Guard = Callable[[], bool]
Send = Callable[..., Awaitable[None]]
Event = Callable[..., None]
ReadBlock = Callable[[int, int], bytes]
Digest = Callable[[int, int], str]
Log = Callable[[str, bytes], None]
Allow = Callable[[str], bool]


class FileSpec(TypedDict):
    bytes: int
    sha256: str


class VoiceSocket(Protocol):
    @property
    def closed(self) -> bool: ...
    async def send_json(self, data: Json) -> None: ...
    async def send_bytes(self, data: bytes) -> None: ...
    async def receive_json(self, *, timeout: float | None = None) -> Json: ...
    async def receive(self, timeout: float | None = None) -> WSMessage: ...
    async def close(self) -> bool: ...


class Flash(Protocol):
    def get(self, a: int, n: int) -> bytes: ...
    def store(self, a: int, data: bytes) -> None: ...
    def same(self, a: int, data: bytes) -> bool: ...
