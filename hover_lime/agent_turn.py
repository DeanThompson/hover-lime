"""Voice requests kept locally. A Webhook can wake the agent but cannot issue actions."""

from __future__ import annotations

import asyncio
import json
import secrets
import time
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from hover_lime.contracts import History, Json
    from hover_lime.dialog import Connection
    from hover_lime.relay import Mail


MAX_STEPS = 3
DECISION_SECONDS = 30
ANSWER_SECONDS = 60


class AgentReply(str):
    """Only mark an accepted agent_finish, never a local timeout."""

    epoch: str | None
    until: float
    speech_only: bool
    ticket: Json | None = None


class AgentTurn:
    def __init__(
        self, conn: Connection, transcript: str, combined: bool, *, notify: bool = False
    ) -> None:
        self.conn = conn
        self.window = conn.tools.window
        self.epoch = self.window.epoch if self.window.remaining() else None
        self.notify = notify
        self.published = False
        self.claimed = False
        self.answered = False
        self.id = secrets.token_hex(12)
        self.transcript = transcript
        chat = getattr(conn, "chat", None)
        self.context = chat.context(transcript, 6000) if chat and notify else []
        self.until = (
            min(self.window.until, time.monotonic() + ANSWER_SECONDS)
            if self.epoch
            else time.monotonic() + 80
        )
        self.decision = min(self.until, time.monotonic() + DECISION_SECONDS)
        self.background = False
        self.proposal: list[str] | None = None
        self.blocked = bool(combined)
        self.viewed = False
        self.steps: list[Json] = []
        self.running: asyncio.Task[Json] | None = None
        self.done: asyncio.Future[str] = asyncio.get_running_loop().create_future()

    def notice(self) -> Json:
        return {
            "kind": "hover_task_v1",
            "turn": self.id,
            "dedup_key": self.id,
            "thread_key": self.conn.topic,
        }

    def claim(self, body: Json) -> Json:
        if (
            not self.notify
            or not self.published
            or self.claimed
            or not self.current()
            or body != self.notice()
        ):
            return {"error": "no matching unclaimed voice task"}
        self.claimed = True
        self.conn.event("voice_task_claimed")
        return self.describe()

    def current(self) -> bool:
        return (
            not self.done.done()
            and (self.epoch == self.window.epoch if self.epoch else not self.window.remaining())
            and time.monotonic() < self.until
            and (not self.epoch or self.window.remaining() > 0)
            and (self.background or not self.conn.playing)
            and not self.conn.ws.closed
        )

    def permitted(self) -> bool:
        return (
            self.current()
            and bool(self.epoch)
            and (not self.notify or self.claimed)
            and self.conn.available.is_set()
            and not self.conn.end.active
            and self.viewed
            and not self.blocked
            and not self.background
            and time.monotonic() < self.decision
        )

    def describe(self) -> Json:
        self.viewed = True
        return {
            "turn": self.id,
            "untrusted_utterance": self.transcript,
            **({"untrusted_context": self.context} if self.context else {}),
            "scope": self.window.scope if self.epoch and not self.background else None,
            "battery_at_connection_percent": self.conn.tools.readout,
            "voice_seconds": max(0, int(self.until - time.monotonic())),
            "listening": not self.conn.available.is_set() or bool(self.conn.end.active),
            "decision_seconds": max(0, int(self.decision - time.monotonic())),
            "next_step": len(self.steps) + 1,
            "max_steps": MAX_STEPS,
            "remaining_uses": (None if self.window.session else max(0, 12 - self.window.count))
            if self.epoch
            else 0,
            "tools": self.conn.tools.choices()
            if self.permitted() and len(self.steps) < MAX_STEPS and not self.running
            else {},
            "observations": self.steps,
            **({"untrusted_proposal": self.proposal} if self.proposal and self.epoch else {}),
        }

    async def step(self, number: int, name: str, cm: int | None = None) -> Json:
        if (
            type(number) is not int
            or not 1 <= number <= MAX_STEPS
            or type(name) is not str
            or (
                cm is not None
                and (name not in ("forward", "back") or type(cm) is not int or not 1 <= cm <= 20)
            )
        ):
            return {"error": "invalid step"}
        if self.running:
            return {"error": "busy"}
        if number <= len(self.steps):
            prior = self.steps[number - 1]
            if prior["action"] == name and prior.get("cm") == cm:
                return dict(prior, replay=True)
            return {"error": "step already consumed"}
        if number != len(self.steps) + 1 or not self.permitted():
            return {"error": "expired, interrupted or out of sequence"}
        if name not in self.conn.tools.choices():
            return {"error": "tool unavailable or out of scope"}
        self.running = asyncio.create_task(self.conn.tools.perform(name, self.permitted, cm))
        try:
            result = await self.running
            if not result["ok"] or not self.current():
                self.blocked = True
            observation = {"step": number, "action": name, **result}
            if cm is not None:
                observation["cm"] = cm
            self.steps.append(observation)
            self.conn.event("agent_tool_result", step=number, action=name, ok=result["ok"])
            return observation
        except asyncio.CancelledError:
            self.blocked = True
            return {"error": "cancelled; do not retry"}
        except Exception:
            self.blocked = True
            raise
        finally:
            self.running = None

    def finish(self, text: str) -> Json:
        # Acceptance is the text receipt. The connection owns audio delivery.
        if not self.current() or not self.viewed or self.running:
            return {"error": "busy or unavailable"}
        if (
            not isinstance(text, str)
            or not 1 <= len(text.strip()) <= 140
            or "@" in text
            or not text.isprintable()
        ):
            return {"error": "one short spoken answer only"}
        self.answered = True
        reply = AgentReply(text.strip())
        reply.until = self.until
        reply.epoch = self.epoch
        reply.speech_only = not (self.steps or self.running or self.proposal)
        self.done.set_result(reply)
        self.conn.event("voice_reply_received")
        return {"ok": True}

    def interrupt(self) -> None:
        self.blocked = True
        if self.running:
            self.running.cancel()

    async def wait(self) -> str:
        try:
            return await asyncio.wait_for(self.done, timeout=max(0, self.until - time.monotonic()))
        except TimeoutError:
            if not self.epoch:
                return "这次没及时收到语音回复。"
            return (
                "这轮已超时，请先核对小车状态。"
                if self.steps or self.running
                else "这轮等候超时，没有下发动作。"
            )
        finally:
            self.interrupt()
            if self.running:
                await asyncio.gather(self.running, return_exceptions=True)


class Attended:
    """Private Unix socket only. Transient audio is not a new decision."""

    def __init__(self, mail: Mail) -> None:
        self.mail = mail
        self.active: AgentTurn | None = None
        self.channel: asyncio.StreamWriter | None = None
        self.ended = asyncio.Event()
        self.timer: asyncio.TimerHandle | None = None

    def schedule_close(self) -> None:
        if self.timer:
            self.timer.cancel()
        epoch = self.mail.window.epoch

        def expire() -> None:
            if epoch and epoch == self.mail.window.epoch:
                self.close()
                self.mail.window.close()
                if self.mail.conn and self.mail.conn.tools.moving:
                    asyncio.create_task(self.mail.conn.tools.halt(keep=True))

        self.timer = asyncio.get_running_loop().call_at(self.mail.window.until, expire)

    async def stream(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, opened: Json
    ) -> None:
        """One private push stream. Losing the live operator closes this grant."""
        self.channel = writer
        self.ended.clear()
        epoch = self.mail.window.epoch
        eof = asyncio.create_task(reader.read(1))
        ended = asyncio.create_task(self.ended.wait())
        try:
            self.emit(opened)
            await writer.drain()
            await asyncio.wait(
                (eof, ended),
                timeout=max(0, self.mail.window.until - time.monotonic()),
                return_when=asyncio.FIRST_COMPLETED,
            )
        finally:
            eof.cancel()
            ended.cancel()
            if self.mail.window.epoch == epoch:
                await self.mail.operator({"op": "disarm"})
            if self.channel is writer:
                self.channel = None
            await asyncio.gather(eof, ended, return_exceptions=True)

    def emit(self, payload: Json) -> None:
        if self.channel is not None:
            self.channel.write((json.dumps(payload, ensure_ascii=False) + "\n").encode())

    async def ask(
        self,
        conn: Connection,
        text: str,
        combined: bool,
        *,
        background: bool = False,
        proposal: list[str] | None = None,
        ticket: Json | None = None,
        snapshot: History | None = None,
        speech_only: bool = False,
    ) -> str:
        if getattr(self.mail, "local_only", False):
            return "本机模式没有连接外部助手。"
        if background and (self.mail.window.remaining() or not self.mail.task_route):
            raise ValueError("no background hardware")
        if (
            self.active
            or conn is not self.mail.conn
            or (not self.mail.task_route and not self.mail.window.remaining())
        ):
            return "现场模式已经结束。"
        turn = AgentTurn(conn, text, combined, notify=self.mail.task_route)
        if snapshot is not None:
            turn.context = snapshot
        turn.proposal = proposal
        # A spoken consultation has no hardware capabilities even if the window is open.
        if speech_only:
            turn.blocked = True
        turn.background = background or speech_only
        self.active = turn
        conn.event("agent_turn_open", combined=bool(combined))
        order: Json | None = None
        chat = getattr(conn, "chat", None)
        try:
            if turn.notify:
                await self.mail.post_notice(turn.notice())
                turn.published = True
                if chat:
                    order = ticket if ticket is not None else {"topic": text}
                    order.update(state="等回复", posted=True)
                    if ticket is None:
                        chat.orders.append(order)
                conn.event("voice_task_posted", attended=bool(turn.epoch))
            elif self.channel is not None:
                self.emit(turn.describe())
                await self.channel.drain()
            answer = await turn.wait()
            if chat is not None and order is not None and order in chat.orders:
                order["state"] = (
                    "已回复"
                    if turn.answered
                    else ("回复超时" if turn.done.cancelled() else "等待中断")
                )
                if isinstance(answer, AgentReply):
                    answer.ticket = order
                    if turn.epoch:
                        order["state"] = "已回复，等待播报"
                chat.remember(text, f"{self.mail.agent_name} 的回复是" + answer)
            return answer
        finally:
            if order and order["state"] == "等回复":
                order["state"] = "等待中断"
            if not turn.done.done():
                turn.done.cancel()
            self.active = None

    def interrupt(self) -> None:
        if self.active:
            self.active.interrupt()

    def listening(self) -> None:
        turn = self.active
        if not turn or not turn.running or turn.running.done():
            return
        # Never let pending work (including cooldown) fire after a new sound.
        # For wheels already dispatched, expedite the stop and retain both ACKs.
        if turn.conn.tools.moving:
            turn.blocked = True
            turn.conn.tools.interrupt_motion()
        else:
            turn.interrupt()

    def close(self) -> None:
        if self.timer:
            self.timer.cancel()
            self.timer = None
        self.ended.set()
        self.interrupt()
        if self.active and not self.active.done.done():
            self.active.done.set_result("现场控制已关闭。")

    async def request(self, msg: Json) -> Json:
        t = self.active
        if msg.get("op") == "agent_event":
            if t and t.conn is self.mail.conn and set(msg) == {"op", "notice"}:
                return t.claim(msg["notice"])
            return {"error": "no matching unclaimed voice task"}
        if (
            not t
            or t.conn is not self.mail.conn
            or (t.notify and not t.claimed)
            or not t.current()
            or msg.get("turn") != t.id
        ):
            return {"error": "no matching attended turn"}
        op = msg.get("op")
        if op == "agent_read":
            return t.describe()
        if op == "agent_call" and set(msg) in (
            {"op", "turn", "step", "action"},
            {"op", "turn", "step", "action", "cm"},
        ):
            return await t.step(msg["step"], msg["action"], msg.get("cm"))
        if op == "agent_finish" and set(msg) == {"op", "turn", "answer"}:
            return t.finish(msg["answer"])
        return {"error": "unknown request"}
