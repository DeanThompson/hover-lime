"""Local semantic controller. Act only in a live attended scope."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import os
import re
import time
from pathlib import Path
from typing import TYPE_CHECKING

from aiohttp import ClientError

from hover_lime import voice_tools
from hover_lime.agent_turn import AgentReply
from hover_lime.player import CODES, TITLES, Song

if TYPE_CHECKING:
    from collections.abc import Sequence

    from hover_lime.contracts import Guard, History, Json, Message, Query
    from hover_lime.dialog import Connection


FACTS = {
    "host": "我连着这台 Mac，日常聊天就用电脑本地的模型。小车负责收音和播放。",
    "skills": "我能聊天、放歌、设提醒，也能控制小车、拍照识物。复杂的事还可以请{agent}帮忙。",
    "clarify": "刚才没听清，我没有动。你能把想做的动作再说一遍吗？",
    "identity": "我是青柠，我在这台 Mac 上用千问三点五，九十亿参数的视觉语言模型。",
    "now": "我在这儿，正跟你聊天呢。",
    "mic": "听得到。小车的麦克风收音，再通过无线网络传给 Mac 识别。",
    "sight": "在 Mac 打开青柠视窗，开始预览后就能问我看到了什么。我只在你提问时读画面。",
    "library": "我能播 Mac 上存好的十首曲子，还不能在线搜歌。",
}


# Validate only the generated protocol. No matching on the user's utterance.
def validate(value: object) -> list[str] | None:
    if not isinstance(value, list) or not value or not all(isinstance(x, str) for x in value):
        return None
    kind, *args = value
    if (
        kind == "music"
        and len(args) == 2
        and args[0] in {str(i) for i in range(10)}
        and len(args[1]) <= 75
        and args[1].isprintable()
        and "@" not in args[1]
    ):
        return value
    if (
        kind == "visual"
        and len(args) == 1
        and 0 < len(args[0]) <= 165
        and args[0].isprintable()
        and "@" not in args[0]
    ):
        return value
    if kind == "music" and len(args) == 1 and args[0] in CODES:
        return value
    if (
        kind
        in (
            *FACTS,
            "see",
            "consult",
            "cancel_voice",
            "balance",
            "ability",
            "ledger",
            "battery",
            "task",
            "skip",
            "uncertain",
        )
        and not args
    ):
        return value
    if (
        kind in ("chat", "explain")
        and len(args) == 1
        and 1 <= len(args[0].strip()) <= (220 if kind == "explain" else 100)
        and args[0].isprintable()
        and "@" not in args[0]
    ):
        return value
    if (
        kind == "plan"
        and 1 <= len(args) <= 3
        and all(
            action
            in (
                "head_left",
                "head_right",
                "head_center",
                "left",
                "right",
                "picture",
                "preview",
            )
            or re.fullmatch(r"(?:forward|back):(?:[1-9]|1[0-9]|20)", action)
            for action in args
        )
    ):
        return value
    return None


class Local:
    def __init__(self, root: Path, agent_name: str | None = None) -> None:
        self.root = Path(root)
        self.agent_name = agent_name
        self.proc: asyncio.subprocess.Process | None = None
        self.lock = asyncio.Lock()

    async def start(self) -> None:
        self.proc = await asyncio.create_subprocess_exec(
            str(self.root / "env/bin/python"),
            "-IB",
            str(Path(__file__).with_name("qwen_worker.py")),
            str(self.root / "model"),
            self.agent_name or "",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            env={k: os.environ[k] for k in ("HOME", "TMPDIR", "PATH", "LANG") if k in os.environ},
        )
        if self.proc.stdout is None:
            raise RuntimeError("missing worker stdout")
        if await asyncio.wait_for(self.proc.stdout.readline(), 45) != b"ready\n":
            raise RuntimeError("local worker unavailable")

    async def close(self) -> None:
        if self.proc and self.proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                self.proc.kill()
            await self.proc.wait()

    async def labels(self, topics: list[str]) -> list[str]:
        result = await self.ask({"topics": topics[-12:]})
        if result and result[0] == "labels" and len(result) - 1 == min(12, len(topics)):
            return [f"第{i + 1}件" for i in range(len(topics) - 12)] + result[1:]
        return []

    async def ask(self, messages: Query) -> list[str] | None:
        # Drain even a cancelled turn, never bind an old answer to a later prompt.
        async with self.lock:
            p = self.proc
            if not p or p.returncode is not None:
                try:
                    await self.start()
                except (OSError, RuntimeError, TimeoutError):
                    return None
                p = self.proc
            if p is None or p.stdin is None or p.stdout is None:
                return None
            try:
                p.stdin.write((json.dumps(messages) + "\n").encode())
                await p.stdin.drain()
                s = json.loads(await asyncio.wait_for(p.stdout.readline(), 9))
                if isinstance(s, list) and s[:1] == ["plan"] and not validate(s):
                    return ["skip"]
                if isinstance(messages, dict) and "frames" in messages:
                    return s if validate(s) and s[0] == "visual" else None
                if isinstance(messages, dict) and "topics" in messages:
                    allowed = {
                        "天气",
                        "出行",
                        "查询",
                        "写作",
                        "提醒",
                        "文件",
                        "设计",
                        "编程",
                        "设备",
                        "消息",
                        "日程",
                        "翻译",
                        "工作",
                        "其他",
                    }
                    if isinstance(s, list) and all(isinstance(x, str) and x in allowed for x in s):
                        return ["labels", *s]
                    return None
                return validate(s) if not (isinstance(s, list) and s[:1] == ["visual"]) else None
            except asyncio.CancelledError:
                await self.close()
                raise
            except (OSError, ValueError, TimeoutError):
                await self.close()
            return None


class Conversation:
    def __init__(self, conn: Connection, worker: Local) -> None:
        self.c = conn
        self.agent_name = conn.relay.mail.agent_name
        self.worker = worker
        self.history: History = []
        self.last_song: str | None = None
        self.orders: list[Json] = []
        self.waiting: list[tuple[Json, History]] = []
        self.job: asyncio.Task[None] | None = None
        self.result: str | None = None
        self.tasks: set[asyncio.Task[list[str] | None]] = set()
        self.serial = 0
        self.executing = False
        self.store = False
        self.live_reply: AgentReply | None = None
        self.live_job: asyncio.Task[str] | None = None
        self.detached = False

    def has_live(self) -> bool:
        return self.live_reply is not None or bool(self.live_job and not self.live_job.done())

    def interrupted(self, independent: bool) -> None:
        """Retain only an independent spoken answer, never delayed device work."""
        if not independent or not self.live_job:
            return
        if self.live_job.done():
            if self.live_reply is not None:
                self.detached = True
            return
        turn = self.c.relay.mail.attended.active
        if (
            turn
            and turn.conn is self.c
            and turn.published
            and not turn.proposal
            and not turn.steps
            and not turn.running
            and not self.c.tools.moving
        ):
            turn.interrupt()
            turn.background = True
            self.detached = True
            self.c.event("voice_wait_preserved")

    def discard(self, reason: str) -> None:
        reply, self.live_reply = self.live_reply, None
        if reply is not None:
            self.delivery(reply, "已回复，未播报")
            self.c.event("voice_reply_dropped", reason=reason)

    async def cancel_live(self, reason: str) -> None:
        job, self.live_job = self.live_job, None
        self.detached = False
        if job:
            if not job.done():
                job.cancel()
            await asyncio.gather(job, return_exceptions=True)
        self.discard(reason)

    @staticmethod
    def delivery(reply: AgentReply, state: str) -> None:
        ticket = getattr(reply, "ticket", None)
        if ticket is not None:
            ticket["state"] = state

    def valid_reply(self, reply: AgentReply) -> bool:
        c = self.c
        return (
            not c.ws.closed
            and c.relay.mail.conn is c
            and c.tools.window.epoch == reply.epoch
            and time.monotonic() < reply.until
        )

    def begin_audio(self, reply: AgentReply) -> bool:
        if self.live_reply is reply:
            if not self.valid_reply(reply):
                self.discard("expired")
                return False
            self.live_reply = None
        self.delivery(reply, "已回复，正在发送语音")
        return True

    async def live_request(self, text: str, speech_only: bool) -> str:
        """Keep one connected-session request. Never enqueue an action."""
        if self.has_live() or self.c.relay.mail.attended.active:
            if self.live_reply is not None:
                return f"{self.agent_name}回话了，我先播给你听。这一条还没转交。"
            return f"上一条还在等{self.agent_name}的回复，这条没有再转交。"
        self.detached = False
        c = self.c

        async def receive() -> str:
            try:
                answer = await c.relay.mail.attended.ask(c, text, False, speech_only=speech_only)
            except (OSError, TimeoutError, RuntimeError, ValueError, ClientError):
                answer = f"这次没接通{self.agent_name}。"
            if (
                isinstance(answer, AgentReply)
                and answer.speech_only
                and self.live_job is asyncio.current_task()
            ):
                self.live_reply = answer
                if not self.valid_reply(answer):
                    self.discard("expired")
                    return "这条语音已过期。"
            return answer

        job = self.live_job = asyncio.create_task(receive())
        try:
            if speech_only:
                # Announce the handoff only after the notification has succeeded.
                await asyncio.wait({job}, timeout=1.0)
                turn = c.relay.mail.attended.active
                if not job.done() and turn and turn.published and turn.conn is c:
                    self.detached = True
                    return f"我问了{self.agent_name}，有回音就告诉你。"
            return await asyncio.shield(job)
        except asyncio.CancelledError:
            if not self.detached:
                await self.cancel_live("cancelled")
            raise

    def pending(self) -> bool:
        return (
            self.has_live()
            or bool(self.waiting)
            or bool(self.job and not self.job.done())
            or self.result is not None
        )

    async def close(self) -> None:
        await self.cancel_live("close")
        if self.job and not self.job.done():
            self.job.cancel()
        if self.job:
            await asyncio.gather(self.job, return_exceptions=True)
        self.result = None
        self.history.clear()
        self.orders.clear()
        self.waiting.clear()

    def context(self, text: str, budget: int = 1350) -> History:
        # Keep the full session. Select pairs, then restore chronological order.
        pairs = list(zip(self.history[::2], self.history[1::2]))

        def grams(v: str) -> set[str]:
            v = "".join(c for c in v.lower() if c.isalnum())
            return {v[i : i + 2] for i in range(len(v) - 1)}

        keys = grams(text)
        rank = {}
        for i, (q, a) in enumerate(pairs):
            overlap = len(keys & grams(q["content"] + a["content"]))
            rank[i] = (100 if i >= len(pairs) - 3 else 0) + 5 * overlap + (4 if i == 0 else 0)
        selected = []
        for i in sorted(rank, key=lambda i: (rank[i], i), reverse=True):
            cost = sum(len(m["content"]) + 12 for m in pairs[i])
            if cost <= budget:
                selected.append(i)
                budget -= cost
        return [m for i in sorted(selected) for m in pairs[i]]

    async def report(self) -> str:
        if self.live_reply is not None and self.valid_reply(self.live_reply):
            return f"{self.agent_name}回话了，我这就播给你听。"
        if not self.orders:
            return f"这次连接还没有交给 {self.agent_name} 的事。"
        count = sum(bool(o.get("posted")) for o in self.orders)
        topics = [o["topic"] for o in self.orders]
        labels = []
        if hasattr(self.worker, "labels"):
            labels = await self.worker.labels(topics)
        rows = []
        for i, order in enumerate(self.orders):
            label = labels[i] if i < len(labels) else f"第{i + 1}件"
            rows.append(f"{label}，{order['state']}")
        waiting = sum(o["state"] == "等回复" for o in self.orders)
        prefix = f"这次共转交{count}件，{waiting}件在等回复。"
        if self.waiting:
            prefix += f"另有{len(self.waiting)}件排队。"

        items: list[str] = []
        for row in reversed(rows):
            if len("。".join(items)) + len(row) > 108:
                break
            items.insert(0, row)
        if len(items) < len(rows):
            prefix += f"最近{len(items)}件是，"
        return prefix + "。".join(items) + "。"

    def dispatch(self) -> None:
        order, context = self.waiting.pop(0)
        order["state"] = "正在提交"
        self.job = asyncio.create_task(self.delegate(order, context))
        self.c.event("delegating")

    async def delegate(self, order: Json, context: History) -> None:
        try:
            result = await self.c.relay.mail.attended.ask(
                self.c, order["topic"], False, background=True, ticket=order, snapshot=context
            )
        except (RuntimeError, ValueError, OSError, TimeoutError, ClientError):
            result = f"这次没接通 {self.agent_name}，请稍后再试。"
        if not order["posted"]:
            order["state"] = "未确认送达"
            self.c.event("handoff_unconfirmed")
        if not self.c.ws.closed:
            self.result = result

    async def observe(
        self, text: str, frames: list[bytes], still_valid: Guard, previous: Sequence[Message] = ()
    ) -> str:
        c = self.c
        if not frames or not still_valid():
            return "现在没有清晰的新画面，请先在青柠视窗里开始预览。"
        message = {"role": "user", "content": text}
        before = time.monotonic()
        job = asyncio.create_task(
            self.worker.ask(
                {
                    "messages": self.context(text, 450) + list(previous) + [message],
                    "frames": [base64.b64encode(frame).decode("ascii") for frame in frames],
                }
            )
        )
        self.tasks.add(job)
        job.add_done_callback(self.tasks.discard)
        result = validate(await asyncio.shield(job))
        if not still_valid():
            return "预览或提问已中断，我没用之前的画面。"
        c.event(
            "visual_inference",
            frames=len(frames),
            ok=bool(result and result[0] == "visual"),
            elapsed_ms=round(1000 * (time.monotonic() - before)),
        )
        if result and result[0] == "visual":
            return result[1]
        return "这次没看清，请把物品靠近镜头再问一次。"

    async def perform_local(
        self, plan: list[str], epoch: str | None, serial: int, started: float, text: str = ""
    ) -> str:

        c = self.c
        tools = c.tools
        win = tools.window

        def valid() -> bool:
            return (
                epoch is not None
                and win.epoch == epoch
                and win.remaining() > 0
                and self.serial == serial
                and c.available.is_set()
                and not c.end.active
                and not c.ws.closed
                and not c.playing
                and not c.revisions
                and time.monotonic() - started < 15
                and c.relay.mail.conn is c
                and not c.relay.mail.attended.active
            )

        if (
            not valid()
            or (not win.session and win.count + len(plan) > 12)
            or win.remaining() < len(plan) * 2 + 1
        ):
            return "现场时间或次数不足，或者语音被打断，没有执行。"
        if any(item.partition(":")[0] not in tools.choices() for item in plan):
            return "小车还没准备好这个动作，没有执行。"
        self.executing = True
        try:
            for item in plan:
                if not valid():
                    return "动作已中断。"
                name, _, arg = item.partition(":")
                if name == "picture" and isinstance(self.worker, Local):
                    tools.for_model = True
                result = await tools.perform(name, valid, int(arg) if arg else None)
                wheel = name in ("forward", "back", "left", "right")
                ok = bool(
                    result.get("ok")
                    and (
                        not wheel
                        or (
                            result.get("move_ack")
                            and result.get("stop_ack")
                            and not result.get("interrupted")
                        )
                    )
                )
                c.event("local_tool_result", action=name, ok=ok)
                if not ok:
                    if wheel and not result.get("stop_ack"):
                        win.close()
                        return "没有确认停车，请现场检查。"
                    return "没能确认完成，已停止后续动作。"
                if not valid():
                    return "动作已中断。"
            if wheel:
                return "收到动作和停车确认。"
            if name == "preview":
                return "车上已确认预览。"
            if name == "picture":
                if tools.one_frame is not None and valid():
                    return await self.observe(text, [tools.one_frame], valid)
                labels = result.get("labels", [])
                return "看起来像" + labels[0] + "。" if labels else "没看清是什么。"
            return "收到摇头和回中确认。" if len(plan) > 1 else "已收到头部指令回执。"
        finally:
            tools.for_model = False
            tools.one_frame = None
            self.executing = False

    async def respond(self, text: str) -> str:
        started = time.monotonic()
        serial = self.serial
        c = self.c
        self.store = False
        epoch = c.tools.window.epoch if c.tools.window.remaining() else None
        user = {"role": "user", "content": text}
        command = re.sub(r"^(?:青柠|小车|机器人)[，, ]*", "", text.strip()).rstrip("。！! ")
        if epoch is not None and not c.revisions and c.tools.window.scope == "both":
            if re.fullmatch(
                r"(?:请|帮我|给我)?(?:打开|开启|启用)(?:运动|拍照|摄像头)(?:权限|模式|功能)?",
                command,
            ):
                return "运动和拍照都开着，直接说就行。"
            if re.fullmatch(r"(?:请|你|给我)?(?:运动|动一动|活动活动|运动一下|动一下)", command):
                return await self.perform_local(
                    ["head_left", "head_right", "head_center"], epoch, serial, started
                )
        try:
            cmd = voice_tools.parse(text)
        except ValueError:
            return "数字没听清，请再说一遍。"
        if cmd and c.tools.window.session:
            if c.revisions and cmd[0] != voice_tools.STATUS:
                return "请把这条指令完整地再说一次。"

            def live() -> bool:
                return (
                    epoch is not None
                    and c.tools.window.epoch == epoch
                    and self.serial == serial
                    and c.available.is_set()
                    and not c.end.active
                    and not c.ws.closed
                    and c.relay.mail.conn is c
                    and not c.playing
                    and not c.relay.mail.attended.active
                    and time.monotonic() - started < 15
                )

            self.executing = True
            try:
                if not live():
                    return "这条指令被打断了。"
                return await voice_tools.execute(c, cmd, live)
            finally:
                self.executing = False
        current = c.live_view
        on = bool(current and current.valid() and current.first.is_set())
        previous = []
        if on and current is not None:
            recent = getattr(current, "prior_question", None)
            if recent and time.monotonic() - recent[0] < 60:
                previous = [
                    {"role": "user", "content": recent[1]},
                    {"role": "assistant", "content": "刚才已根据现场画面回答过这次提问。"},
                ]
            current.prior_question = None
        turns = self.context(text) + previous + [user]
        query: Query = turns
        if isinstance(self.worker, Local):
            features = (
                "已有用户打开的实时预览，需要视觉时直接选see。"
                if on
                else "实时预览未开。明确想读取视频仍选see，明确要求拍照识物可选picture。"
            )
            if self.last_song is not None:
                status = (
                    "已中断，可从原处继续"
                    if c.player.resumable
                    else "已结束，没有暂停中的歌。要求放音乐时请选曲目编号"
                )
                features += (
                    "上次选曲" + self.last_song + "，" + status + "。除非明确要求，不重复播放。"
                )
            query = {
                "messages": turns,
                "state": features,
                "stream": on,
                "last_index": c.player.index,
                "resumable": c.player.resumable,
            }
        work = asyncio.create_task(self.worker.ask(query))
        self.tasks.add(work)
        work.add_done_callback(self.tasks.discard)
        try:
            outcome = validate(await asyncio.wait_for(asyncio.shield(work), 8))
        except TimeoutError:
            outcome = None
        if not c.available.is_set() or c.end.active:
            await c.available.wait()
        if outcome == ["see"] or (on and outcome in (["sight"], ["plan", "picture"])):
            if not on or current is None:
                return "我现在没收到视频。先在 Mac 的青柠视窗点开始预览，再问我就行。"

            def same_view() -> bool:
                return (
                    current is not None
                    and c.live_view is not None
                    and c.live_view is current
                    and current.valid()
                    and self.serial == serial
                    and not c.end.active
                    and c.available.is_set()
                    and not c.ws.closed
                    and c.relay.mail.conn is c
                    and bool(current.recent())
                )

            reply = await self.observe(text, current.recent(), same_view, previous)
            if same_view():
                current.prior_question = (time.monotonic(), text)
            return reply
        if outcome and outcome[0] == "music":
            self.store = True
            song = c.player.choose(outcome[1])
            if isinstance(song, Song):
                assert c.player.index is not None
                self.last_song = TITLES[c.player.index]
                if len(outcome) == 3:
                    song.intro = outcome[2]
            return song
        offline = getattr(c.relay.mail, "local_only", False)
        if offline and outcome == ["skills"]:
            return "我能本地聊天、放歌。在电脑上授权后，也能控制小车或看画面。"
        if offline and outcome in (["consult"], ["task"], ["ledger"], ["cancel_voice"]):
            return "我现在只在本机工作，没有连接外部助手。"
        if outcome and outcome[0] in FACTS:
            self.store = True
            c.event("local_device_answer", topic=outcome[0])
            return FACTS[outcome[0]].format(agent=self.agent_name)
        if outcome == ["cancel_voice"]:
            if self.has_live():
                await self.cancel_live("withdrawn")
                return "好，不再等这条语音。"
            return f"好，我不再问{self.agent_name}。"
        if outcome == ["balance"]:
            self.store = True
            return "我没有单独控制车身自平衡的指令，也不能确认车已经站稳。请先扶稳小车，放在平坦的地面上。"
        if outcome == ["ability"]:
            self.store = True
            if c.tools.window.remaining() and c.tools.window.scope in ("motion", "both"):
                return "现在有运动权限，可以前进、后退、转弯和转头。"
            return "运动控制已停止，没有执行。请在电脑上重新授权。"
        if (
            outcome
            and outcome[0] in ("chat", "explain")
            and re.search(
                r"补发|重发|已.{0,9}(转交|发送|提交|交给|通知|修正|修复|更正|提醒|安排|处理完|纠正)|未提交|未转交|我确认.{0,12}任务|已办妥",
                outcome[1],
            )
        ):
            outcome = ["ledger"]
        if outcome and outcome[0] == "ledger":
            if offline:
                return "本机没有连接外部助手，没有提交任务。"
            c.event("local_ledger", count=len(self.orders))
            return await self.report()
        if outcome and outcome[0] in ("chat", "explain"):
            self.store = True
            c.event("local_chat")
            return outcome[1]
        if outcome is None and isinstance(self.worker, Local):
            return "这句话我没听明白，能换个说法吗？"
        if outcome and outcome[0] == "battery":
            if (
                c.tools.ready
                and "self.status.battery" in c.tools.names
                and not c.tools.lock.locked()
            ):
                try:
                    async with c.tools.lock:
                        value = await c.tools.battery()
                    if value is not None:
                        return f"当前电量百分之{value}。"
                except (OSError, TimeoutError, RuntimeError, ValueError):
                    pass
            level = c.tools.readout
            return "本次连接没读到电量。" if level is None else f"连接时读到的电量是百分之{level}。"
        if epoch != (c.tools.window.epoch if c.tools.window.remaining() else None):
            return "现场权限发生变化，没有执行。"
        if outcome == ["skip"]:
            return "这句不适合直接操作，我没有动。"
        if outcome and outcome[0] == "plan":
            if not c.tools.window.remaining():
                return "控制已停止，没有执行。请在电脑上重新授权。"
            if c.revisions:
                return "请把要做的动作完整地再说一次。"
            plan = outcome[1:]
            if len(plan) == 1 or plan == ["head_left", "head_right", "head_center"]:
                return await self.perform_local(plan, epoch, serial, started, text)
            if offline:
                return "请一次只说一个动作。"
            return await c.relay.mail.attended.ask(c, text, False, proposal=plan)
        if offline:
            return "我现在只在本机工作，没有连接外部助手。"
        if c.tools.window.remaining():
            if c.tools.window.session and not c.revisions and c.relay.mail.task_route:
                return await self.live_request(text, outcome == ["consult"])
            return await c.relay.mail.attended.ask(c, text, c.revisions > 0)
        if c.tools.window.remaining() or c.revisions or not c.available.is_set() or c.end.active:
            return "请完整地再说一次。"
        busy = self.pending()
        order = {"topic": text, "state": "排队中", "posted": False}
        self.orders.append(order)
        self.waiting.append((order, self.context(text, 6000)))
        if busy:
            c.event("task_queued", depth=len(self.waiting))
            return f"这件排在等候队列第{len(self.waiting)}位，轮到就自动转给 {self.agent_name}。"
        self.dispatch()
        return f"我请 {self.agent_name} 处理，你可以接着聊。"

    def remember(self, text: str, reply: str) -> None:
        self.history.extend(
            [
                {"role": "user", "content": text},
                {"role": "assistant", "content": reply},
            ]
        )

    def ready(self) -> str | None:
        c = self.c
        if self.live_reply is not None:
            if not self.valid_reply(self.live_reply):
                self.discard("expired")
            elif (
                not c.active
                and not c.playing
                and not c.end.active
                and not c.parts
                and c.available.is_set()
                and c.queue.empty()
                and time.monotonic() - c.idle > 0.6
            ):
                # Retain until first audio, so a new question during synthesis cannot lose it.
                return self.live_reply
        if (
            self.waiting
            and self.result is None
            and (not self.job or self.job.done())
            and not c.tools.window.remaining()
            and not c.ws.closed
            and not c.relay.mail.attended.active
        ):
            self.dispatch()
        if (
            self.result
            and not c.active
            and not c.playing
            and not c.end.active
            and c.available.is_set()
            and c.queue.empty()
            and not c.tools.window.remaining()
            and time.monotonic() - c.idle > 0.6
        ):
            s, self.result = self.result, None
            return s
        return None
