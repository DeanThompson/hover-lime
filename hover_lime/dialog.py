"""One conversational turn at a time. Audio never crosses the Syfo boundary."""

from __future__ import annotations

import asyncio
import contextlib
import re
import secrets
import time
from collections import deque
from typing import TYPE_CHECKING

from aiohttp import ClientError, WSMsgType

from hover_lime.agent_turn import AgentReply
from hover_lime.hardware import Tools, cached_battery, emergency
from hover_lime.player import TITLES, Player, Song
from hover_lime.speech import Endpoint, Opus
from hover_lime.voice_tools import reminder

if TYPE_CHECKING:
    from collections.abc import AsyncIterator
    from typing import Any

    from hover_lime.contracts import VoiceSocket
    from hover_lime.hybrid import Conversation
    from hover_lime.live_view import LiveView
    from hover_lime.relay import Relay


# Beyond the previous endpoint, excluding the new clip including its pre-roll.
INDEPENDENT_GAP = 1.25


def millis(start: float) -> int:
    return round((time.monotonic() - start) * 1000)


def noise(text: str) -> bool:
    plain = re.sub(r"[^\w]+", "", text).casefold()
    # The microphone can hear a tone as "Oh.", including multiple syllables.
    # Only filter whole interjections, never a command or a real follow-up.
    if re.fullmatch(r"(?:oh+|[噢哦喔呃])+", plain):
        return True
    return not plain or plain in {
        "the",
        "yeah",
        "uh",
        "ah",
        "um",
        "a",
        "you",
        "嗯",
        "啊",
        "あ",
        "ああ",
    }


def hold(text: str, capped: bool = False) -> float:
    """Seconds after the endpoint. Include decoding time in this interval."""
    if capped:
        return 1.20
    s = text.strip()
    stem = s.rstrip("，。？！、；：,.;!?… ")
    if (
        s.endswith(("，", "、", ",", "…", ":", "："))
        or re.search(r"(如果|假如|要是|因为|当)[^，。？！,!?]{0,18}$", stem)
        or stem.endswith(
            (
                "然后",
                "但是",
                "而且",
                "以及",
                "还有",
                "那个",
                "现在的",
                "刚才的",
                "就是说",
                "比方说",
                "我想",
                "我说的是",
                "帮我",
                "关于",
                "的话",
                "的时候",
                "比如",
                "稍微",
                "的时候呢",
            )
        )
        or re.search(r"\b(if|and|because|but|when|with|the|or|for|to)$", stem, re.IGNORECASE)
    ):
        return 1.05
    return 0.16 if s.endswith(("？", "?")) else 0.23


def join_parts(a: str, b: str) -> str:
    if not a:
        return b
    joiner = " " if a[-1:].isascii() and b[:1].isascii() else ""
    return a.rstrip("。.") + joiner + b


class Connection:
    def __init__(self, relay: Relay, ws: VoiceSocket, topic: str) -> None:
        self.relay = relay
        self.ws = ws
        self.sid = secrets.token_hex(12)
        self.topic = topic
        self.event = relay.event
        self.codec = Opus()
        self.player = Player()
        self.supports_view = False
        self.live_view: LiveView | None = None
        self.due: deque[str] = deque(maxlen=32)
        self.tools = Tools(self.send, self.event, relay.c, relay.mail.window)
        self.active: asyncio.Task[None] | None = None
        self.halting: asyncio.Task[bool] | None = None
        self.decoder: asyncio.Task[None] | None = None
        self.preview: tuple[int, asyncio.Task[tuple[str, int]]] | None = None
        self.closing = False
        self.playing = False
        self.queue: asyncio.Queue[tuple[bytes, float, asyncio.Task[tuple[str, int]] | None]] = (
            asyncio.Queue(maxsize=5)
        )
        self.available = asyncio.Event()
        self.start(False)
        self.chat: Conversation | None = None
        if relay.local_chat is not None and relay.mail.task_route:
            from hover_lime.hybrid import Conversation

            self.chat = Conversation(self, relay.local_chat)

    def start(self, listen: bool = True) -> None:
        self.listen = listen
        self.end = Endpoint()
        self.drop_preview()
        self.idle = time.monotonic()
        self.last_audio = self.idle
        self.parts = ""
        self.revisions = 0
        self.last_words_end: float | None = None
        self.thinking = False
        self.available.set()

    async def send(self, kind: str, **values: Any) -> None:
        await self.ws.send_json(dict(type=kind, session_id=self.sid, **values))

    async def stop_answer(self) -> None:
        task = self.active
        if task and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        self.active = None

    async def reset(self) -> None:
        if self.chat:
            await self.chat.cancel_live("reset")
        if self.decoder:
            self.decoder.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self.decoder
            self.decoder = None
        while not self.queue.empty():
            _, _, job = self.queue.get_nowait()
            if job:
                job.cancel()
        await self.stop_answer()
        self.playing = False
        self.start(False)

    async def cancel(self) -> None:
        if self.live_view:
            self.live_view.close()
        await self.reset()
        if self.halting:
            await asyncio.gather(self.halting, return_exceptions=True)
        if self.chat:
            await self.chat.close()
        await self.tools.close()

    def drop_preview(self) -> None:
        if self.preview:
            job = self.preview[1]
            if job.done() and not job.cancelled():
                job.exception()
            else:
                job.cancel()
        self.preview = None

    async def decode(self, clip: bytes) -> tuple[str, int]:
        start = time.monotonic()
        if self.relay.voice is None:
            raise RuntimeError("No speech engine")
        result = await asyncio.to_thread(self.relay.voice.transcribe, clip)
        return result, millis(start)

    def partial(self) -> None:
        end = self.end
        pos = len(end.active) - end.quiet
        if self.preview and self.preview[0] != pos:
            self.drop_preview()
        if self.preview or not 32 <= end.quiet < 39 or not self.queue.empty():
            return
        if not self.relay.c.get("early_asr", False):
            return
        # Only commit this hypothesis if VAD detects no more speech before the cut.
        audio = b"".join(end.active) + bytes(320 * (48 - end.quiet))
        self.preview = (pos, asyncio.create_task(self.decode(audio)))

    def listening(self) -> None:
        if not self.available.is_set():
            return
        self.available.clear()
        if self.chat:
            self.chat.serial += 1
            if self.chat.executing and self.tools.moving:
                self.tools.interrupt_motion()
        self.relay.mail.attended.listening()

    def submit(self, clip: bytes, automatic: bool = False) -> None:
        self.listening()
        if self.queue.full():
            raise ValueError("voice input overload")
        job = None
        if automatic and self.preview and self.preview[0] == self.end.last_endpoint:
            job = self.preview[1]
            self.preview = None
        self.drop_preview()
        self.queue.put_nowait((clip, time.monotonic(), job))
        if self.decoder is None or self.decoder.done():
            self.decoder = asyncio.create_task(self.recognize())

    async def recognize(self) -> None:
        try:
            while not self.queue.empty():
                clip, ended, job = self.queue.get_nowait()
                before = time.monotonic()
                text, cost = await (job if job is not None else self.decode(clip))
                self.event(
                    "recognized",
                    clip_ms=len(clip) // 32,
                    decode_ms=cost,
                    early=job is not None,
                    remaining_ms=millis(before),
                    queued_ms=round((before - ended) * 1000),
                    capped=len(clip) >= 256000,
                )
                if noise(text):
                    self.event("ignored_short_sound")
                else:
                    started = ended - len(clip) / 32000
                    independent = (
                        not self.parts
                        and self.last_words_end is not None
                        and started - self.last_words_end >= INDEPENDENT_GAP
                    )
                    self.last_words_end = ended
                    if self.chat:
                        self.chat.interrupted(independent and not emergency(text))
                    if self.active:
                        await self.stop_answer()
                        if independent:
                            self.revisions = 0
                            self.event("new_utterance")
                        else:
                            self.revisions += 1
                            self.event("continued", revision=self.revisions)
                    order = emergency(text)
                    urgent = order in ("stop", "off") and (
                        self.tools.moving or self.tools.window.remaining()
                    )
                    self.parts = text if urgent else join_parts(self.parts, text)
                    deadline = ended + hold(self.parts, len(clip) >= 256000)
                    if urgent:
                        deadline = ended
                    elif self.tools.window.remaining() and not self.chat:
                        deadline = max(deadline, ended + 0.85)
                    self.active = asyncio.create_task(self.answer(self.parts, ended, deadline))
                if self.queue.empty() and not self.end.active:
                    self.available.set()
        except (ValueError, RuntimeError, OSError, TypeError) as exc:
            self.event("asr_failed", reason=type(exc).__name__)
            await self.ws.close()

    async def run(self) -> None:
        hello = await self.ws.receive_json(timeout=8)
        if (
            not isinstance(hello, dict)
            or hello.get("type") != "hello"
            or hello.get("version") != 1
            or hello.get("audio_params") != self.relay.audio
        ):
            return
        await self.send("hello", version=1, transport="websocket", audio_params=self.relay.audio)
        self.supports_view = (hello.get("features") or {}).get("hover_video_v1") is True
        self.event("voice_open", session=self.topic, video=self.supports_view)
        if (hello.get("features") or {}).get("mcp") is True and self.relay.c.get(
            "discover_tools", False
        ):
            self.tools.start()
        while not self.ws.closed:
            now = time.monotonic()
            if self.end.active and now - self.last_audio > 1.0:
                tail = self.end.finish()
                if tail:
                    self.submit(tail)
            if (
                self.due
                and not self.active
                and not self.playing
                and not self.end.active
                and self.available.is_set()
                and self.queue.empty()
                and not self.parts
            ):
                self.active = asyncio.create_task(self.answer("", now, now, self.due.popleft()))
                self.idle = now
            if self.chat:
                ready = self.chat.ready()
                if ready:
                    self.active = asyncio.create_task(self.answer("", now, now, ready))
            if (
                not (self.chat and self.chat.pending())
                and not (self.live_view and self.live_view.valid())
                and not self.active
                and not self.end.active
                and self.available.is_set()
                and now - self.idle > 18
            ):
                break
            try:
                m = await self.ws.receive(timeout=0.5)
            except TimeoutError:
                continue
            if m.type == WSMsgType.BINARY:
                if not self.listen or self.playing:
                    continue
                self.last_audio = time.monotonic()
                clip = self.end.feed(self.codec.unpack(m.data))
                if self.end.active:
                    self.listening()
                    self.idle = self.last_audio
                if clip:
                    self.submit(clip, automatic=True)
                elif self.end.active:
                    self.partial()
            elif m.type == WSMsgType.TEXT:
                j = m.json()
                if not isinstance(j, dict):
                    break
                if j.get("session_id") and j["session_id"] != self.sid:
                    continue
                if j.get("type") == "mcp":
                    payload = j.get("payload")
                    if not isinstance(payload, dict):
                        continue
                    due = reminder(payload)
                    if due and self.relay.mail.task_route:
                        self.due.append(due)
                        self.event("reminder_due")
                    else:
                        self.tools.receive(payload)
                elif j.get("type") == "abort":
                    if self.tools.moving and (not self.halting or self.halting.done()):
                        self.relay.mail.attended.close()
                        self.halting = asyncio.create_task(self.tools.halt())
                    had_audio = self.playing
                    await self.reset()
                    if had_audio:
                        await self.send("tts", state="stop")
                    self.start()
                    self.event("interrupted")
                elif j.get("type") == "listen" and not self.playing:
                    if j.get("state") == "start":
                        self.listen = True
                        self.idle = now
                    elif j.get("state") == "stop":
                        clip = self.end.finish()
                        if clip:
                            self.submit(clip)
            else:
                break

    async def answer(
        self, text: str, ended: float, deadline: float, completed: str | None = None
    ) -> None:
        remember = False
        try:
            await asyncio.sleep(max(0, deadline - time.monotonic()))
            await self.available.wait()
            if completed:
                answer = completed
            elif (len(text) > 300 or self.revisions > 8) and emergency(text) not in (
                "stop",
                "off",
            ):
                answer = "这段有点长，咱们分两句说吧。"
            else:
                # Hover plays MESSAGE_SEND on stt while its mic is still open.
                # Update only the expression, once, and keep the transcript local
                # to the relay and the existing private question channel.
                if not self.thinking:
                    await self.send("llm", emotion="thinking")
                    self.thinking = True
                self.event("submitted", post_endpoint_ms=millis(ended))
                # Only unsent audio fragments belong to this buffer. A new
                # utterance can supersede a pending answer, but must not resend
                # what we already submitted. Keep the interruption guard for tools.
                self.parts = ""
                try:
                    mail = self.relay.mail
                    stop = emergency(text)
                    if self.live_view and re.fullmatch(
                        r"(?:青柠|小车)?(?:请|帮我|请帮我)?(?:(?:停止|结束|关掉|关闭)(?:实时|视频|相机|摄像头)?(?:预览|视频|画面|相机|摄像头)|别拍了|不要拍了)",
                        re.sub(r"[^\w]+", "", text),
                    ):
                        self.live_view.close()
                        answer = "预览已关闭。"
                        self.event("local_response")
                    elif stop and (self.tools.moving or self.tools.window.remaining()):
                        if self.live_view:
                            self.live_view.close()
                        mail.attended.close()
                        if self.chat:
                            await self.chat.cancel_live("stop")
                        answer = await self.tools.safety_stop(stop)
                        self.event("local_response")
                    elif self.chat and stop:
                        await self.chat.close()
                        answer = "好，先停下。"
                    elif self.chat:
                        answer = await self.chat.respond(text)
                        remember = self.chat.store
                    elif self.tools.window.remaining() or mail.task_route:
                        answer = await mail.attended.ask(self, text, self.revisions > 0)
                    else:
                        battery = cached_battery(text, self.tools.readout)
                        if battery is None:
                            answer = await mail.ask(self.topic, text)
                        else:
                            answer = battery
                            self.event("local_response")
                except (
                    RuntimeError,
                    OSError,
                    TimeoutError,
                    ValueError,
                    ClientError,
                ) as e:
                    self.event("no_reply", reason=type(e).__name__)
                    answer = (
                        "这次本机没处理好，请再试一次。"
                        if mail.local_only
                        else f"暂时没接通{mail.agent_name}，请稍后再试。"
                    )
            at = time.monotonic()
            await self.available.wait()
            if isinstance(answer, Song):
                if getattr(answer, "intro", ""):
                    await self.play(answer.intro, at, ended)
                    await asyncio.sleep(0.28)
                    if self.ws.closed or self.relay.mail.conn is not self:
                        return
                await self.player.stream(self, answer)
            else:
                try:
                    await self.play(answer, at, ended)
                except asyncio.CancelledError:
                    if isinstance(answer, AgentReply) and self.chat and self.playing:
                        self.chat.delivery(answer, "已回复，语音发送中断")
                        self.event("voice_reply_interrupted")
                    raise
            if remember and self.chat:
                history_answer = answer
                if (
                    isinstance(answer, Song)
                    and self.player.finished
                    and self.player.index is not None
                ):
                    history_answer = "已播完《" + TITLES[self.player.index] + "》。"
                self.chat.remember(text, history_answer)
        except (RuntimeError, OSError, TimeoutError, ValueError, ClientError) as e:
            self.event("voice_failed", reason=type(e).__name__)
            await self.ws.close()
        finally:
            if self.playing:
                self.playing = False
                self.start()
            if self.active is asyncio.current_task():
                self.active = None

    async def play(self, answer: str, at: float, ended: float) -> None:
        async def pieces() -> AsyncIterator[bytes]:
            speaker = (
                getattr(self.relay, "agent_voice", None) if isinstance(answer, AgentReply) else None
            ) or self.relay.streamer
            if speaker is not None:
                async for block in speaker.chunks(str(answer)):
                    yield block
            else:
                if self.relay.voice is None:
                    raise RuntimeError("No speech engine")
                yield await asyncio.to_thread(self.relay.voice.speak, answer)

        clock = None
        buffer = bytearray()
        count = 0

        async def push(raw: bytes) -> None:
            nonlocal count
            if clock is None:
                raise RuntimeError("Playback clock missing")
            for frame in self.codec.frames(raw):
                await asyncio.sleep(max(0, clock + (count - 4) * 0.06 - time.monotonic()))
                await self.ws.send_bytes(frame)
                count += 1

        async for block in pieces():
            buffer.extend(block)
            if len(buffer) < 1920:
                continue
            if clock is None:
                await self.available.wait()
                if isinstance(answer, AgentReply) and self.chat:
                    if not self.chat.begin_audio(answer):
                        return
                self.playing = True
                await self.send("tts", state="start")
                await self.send("tts", state="sentence_start", text=answer)
                await asyncio.sleep(0.095)
                clock = time.monotonic()
                self.event(
                    "playback_started",
                    speaker="agent" if isinstance(answer, AgentReply) else "local",
                    synthesis_ms=millis(at),
                    from_endpoint_ms=millis(ended),
                )
            length = len(buffer) // 1920 * 1920
            await push(bytes(buffer[:length]))
            del buffer[:length]
        if clock is None:
            raise ValueError("no audio")
        if buffer:
            await push(bytes(buffer))
        await self.send("tts", state="stop")
        if isinstance(answer, AgentReply) and self.chat:
            self.chat.delivery(answer, "已回复，语音已发往小车")
        self.event(
            "playback_sent",
            speaker="agent" if isinstance(answer, AgentReply) else "local",
            seconds=round(count * 0.06, 2),
        )
