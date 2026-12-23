"""A narrow, per-connection interface for the Hover firmware, not a general RPC proxy."""

from __future__ import annotations

import asyncio
import hmac
import json
import re
import secrets
import time
from typing import TYPE_CHECKING

from aiohttp import BodyPartReader, web

from hover_lime import voice_tools

if TYPE_CHECKING:
    from hover_lime.contracts import Event, Guard, Json, Send


VERSION = "2024-11-05"
BATTERY = "self.status.battery"
PHOTO = "self.camera.take_photo"
PREVIEW = "self.camera.preview"
HEAD = "self.robot.head_angle"
STOP = "self.robot.stop"
CAMERA_ACTIONS = frozenset(("picture", "preview"))
STEPS: dict[str, tuple[str, Json, str]] = {
    "forward": ("self.robot.move", {"distance": 5}, "前进，默认5厘米，可选 --cm 1至20"),
    "back": ("self.robot.move", {"distance": -5}, "后退，默认5厘米，可选 --cm 1至20"),
    "left": ("self.robot.rotate", {"angle": 10}, "左转十度"),
    "right": ("self.robot.rotate", {"angle": -10}, "右转十度"),
    "head_left": (HEAD, {"angle": 10}, "头部目标左偏10度"),
    "head_right": (HEAD, {"angle": -10}, "头部目标右偏10度"),
    "head_center": (HEAD, {"angle": 0}, "头部回中"),
    "preview": (PREVIEW, {}, "拍一张仅车屏预览"),
    "picture": (
        PHOTO,
        {"question": "画面里主要是什么？"},
        "单张照片经局域网传到Mac识别物体",
    ),
}
ALLOWED = {
    BATTERY,
    STOP,
    PHOTO,
    "self.robot.move",
    "self.robot.rotate",
    HEAD,
    "self.robot.gesture",
    "self.get_device_status",
    "self.audio_speaker.set_volume",
    "self.timer.set_reminder",
    PREVIEW,
    "self.robot.pitch",
}


# Emergency stop runs before the local model and the optional agent route.
def emergency(text: str) -> str | None:
    plain = re.sub(r"\s+", "", text).casefold().rstrip("。.!！?？")
    plain = re.sub(r"^(?:小车|青柠|机器人)[,，]?", "", plain)
    plain = re.sub(r"^(?:请你|请|麻烦你|给我|帮我|你帮我|你)", "", plain)
    if plain in {
        "停",
        "停止",
        "停下",
        "马上停",
        "赶紧停",
        "停下来",
        "别动",
        "不要动",
        "停一下",
        "快停",
        "停车",
        "stop",
        "停停停",
        "紧急停车",
        "立刻停下",
        "立即停下",
    }:
        return "stop"
    if plain in {"退出控制模式", "结束控制", "关闭控制模式", "退出现场模式"}:
        return "off"
    return None


def cached_battery(text: str, value: int | None) -> str | None:
    # Outside an attended session, preserve the read-only battery shortcut.
    # Never issue a tool call based on its wording.
    plain = re.sub(r"\s+", "", text).rstrip("。.!！?？")
    if re.fullmatch(
        r"(?:请|帮我)?(?:查询一下|查询|查一下|看看)?(?:小车的?)?(?:剩余电量|电量|电池电量|还有多少电|还剩多少电|电量还剩多少|电量还有多少|现在还有多少电)",
        plain,
    ):
        return f"连接时读到的电量是百分之{value}。" if value is not None else "这次没读到电量。"
    return None


LABELS = {
    "dog": "狗",
    "cat": "猫",
    "ballpoint": "圆珠笔",
    "banana": "香蕉",
    "orange": "橙子",
    "lemon": "柠檬",
    "coffee mug": "咖啡杯",
    "cup": "杯子",
    "laptop": "笔记本电脑",
    "notebook": "笔记本电脑",
    "keyboard": "键盘",
    "computer keyboard": "电脑键盘",
    "water bottle": "水瓶",
    "cellular telephone": "手机",
    "remote control": "遥控器",
    "bookcase": "书架",
    "desk": "桌子",
    "mouse": "鼠标",
    "tabby": "猫",
    "teddy": "玩具熊",
    "wall clock": "挂钟",
    "monitor": "显示器",
    "screen": "屏幕",
    "backpack": "背包",
    "sunglasses": "太阳镜",
    "running shoe": "运动鞋",
}


class Window:
    def __init__(self) -> None:
        self.close()

    def close(self) -> None:
        self.scope: str | None = None
        self.epoch: str | None = None
        self.until: float = 0
        self.last = float("-inf")
        self.count = 0

    def enable(self, scope: str, *, session: bool = False) -> None:
        self.close()
        self.scope = scope
        self.epoch = secrets.token_hex(12)
        self.until = float("inf") if session else time.monotonic() + 180

    @property
    def session(self) -> bool:
        return self.until == float("inf")

    def remaining(self) -> float:
        return self.until if self.session else max(0, int(self.until - time.monotonic()))

    def open_for(self, scope: str) -> bool:
        return self.remaining() > 0 and self.scope in ("both", scope)

    def permits(self, action: str, now: float) -> bool:
        if (
            not self.scope
            or self.until <= now
            or (not self.session and self.count >= 12)
            or now - self.last < 2
        ):
            return False
        return action in STEPS and self.open_for("camera" if action in CAMERA_ACTIONS else "motion")


class Tools:
    def __init__(self, send: Send, event: Event, conf: Json, window: Window | None = None) -> None:
        self.send, self.event, self.conf = send, event, conf
        self.serial = 0
        self.pending: dict[int, asyncio.Future[Json]] = {}
        self.names: set[str] = set()
        self.scan: asyncio.Task[None] | None = None
        self.window = window or Window()
        self.moving = False
        self.watchdog: asyncio.Task[None] | None = None
        self.brake = asyncio.Event()
        self.stopping: asyncio.Task[bool] | None = None
        self.camera_key: str | None = None
        self.capture: list[str] | None = None
        self.readout: int | None = None
        self.last_result: Json | None = None
        self.for_model = False
        self.one_frame: bytes | None = None
        self.ready = False
        self.lock = asyncio.Lock()

    def start(self) -> None:
        self.scan = asyncio.create_task(self.discover())

    async def rpc(self, method: str, params: Json, deadline: float = 3) -> Json:
        self.serial += 1
        n = self.serial
        f = asyncio.get_running_loop().create_future()
        self.pending[n] = f
        try:
            async with asyncio.timeout(deadline):
                await self.send(
                    "mcp",
                    payload={
                        "jsonrpc": "2.0",
                        "id": n,
                        "method": method,
                        "params": params,
                    },
                )
                return await f
        finally:
            self.pending.pop(n, None)

    def receive(self, data: Json) -> None:
        if (
            not isinstance(data, dict)
            or data.get("jsonrpc") != "2.0"
            or type(data.get("id")) is not int
        ):
            return
        f = self.pending.get(data["id"])
        if not f or f.done():
            return
        r = data.get("result")
        if "error" in data or not isinstance(r, dict) or r.get("isError"):
            f.set_exception(ValueError("device rejected request"))
        else:
            f.set_result(r)

    async def initialize(self, capabilities: Json) -> None:
        res = await self.rpc(
            "initialize",
            {
                "protocolVersion": VERSION,
                "capabilities": capabilities,
                "clientInfo": {"name": "Hover-Lime", "version": "3"},
            },
        )
        if res.get("protocolVersion") != VERSION or "tools" not in res.get("capabilities", {}):
            raise ValueError("device MCP version")
        await self.send("mcp", payload={"jsonrpc": "2.0", "method": "notifications/initialized"})

    async def discover(self) -> None:
        try:
            await self.initialize({})
            names = set()
            seen = set()
            args: Json = {}
            for _ in range(12):
                result = await self.rpc("tools/list", args)
                for tool in result["tools"]:
                    name = tool.get("name")
                    if name in ALLOWED:
                        names.add(name)
                cursor = result.get("nextCursor")
                if not cursor:
                    break
                if not isinstance(cursor, str) or len(cursor) > 128 or cursor in seen:
                    raise ValueError("pagination")
                seen.add(cursor)
                args = {"cursor": cursor}
            else:
                raise ValueError("too many tool pages")
            self.names = names
            self.ready = True
            self.event("device_capabilities", tools=sorted(names))
            if BATTERY in names:
                await self.battery()
        except (
            TimeoutError,
            RuntimeError,
            OSError,
            TypeError,
            ValueError,
            AttributeError,
            KeyError,
        ) as e:
            self.event("tools_unavailable", reason=type(e).__name__)

    async def call(self, name: str, args: Json, timeout: float = 3, *, voice: bool = False) -> str:
        if name not in self.names:
            raise ValueError("tool unavailable")
        if voice:
            if not voice_tools.valid(name, args):
                raise ValueError("invalid voice command")
        elif name == "self.robot.move":
            if (
                not isinstance(args, dict)
                or set(args) != {"distance"}
                or type(args["distance"]) is not int
                or not 1 <= abs(args["distance"]) <= 20
            ):
                raise ValueError("unsupported distance")
        elif name not in {STOP, BATTERY} and not any(
            name == s and args == a for s, a, _ in STEPS.values()
        ):
            raise ValueError("unsupported")
        r = await self.rpc("tools/call", {"name": name, "arguments": args}, timeout)
        text = " ".join(
            str(it.get("text", "")) for it in r.get("content", []) if isinstance(it, dict)
        )
        return text[:4096] if name == voice_tools.STATUS else text[:300]

    async def battery(self) -> int | None:
        value = await self.call(BATTERY, {})
        m = re.search(r"(?<!\d)(100|[0-9]{1,2})\s*%", value)
        self.readout = int(m[1]) if m else None
        self.event("battery_read", valid=self.readout is not None)
        return self.readout

    def local_state(self) -> Json:
        return {
            "ready": self.ready,
            "tools": sorted(self.names),
            "battery": self.readout,
            "seconds": None if self.window.session else self.window.remaining(),
            "connection_scoped": self.window.session,
            "scope": self.window.scope if self.window.remaining() else None,
            "result": self.last_result,
        }

    async def halt(self, force: bool = False, keep: bool = False) -> bool:
        if not keep:
            self.window.close()
        self.camera_key = None
        if (self.moving or force) and STOP in self.names:
            if self.stopping is None or self.stopping.done():
                self.stopping = asyncio.create_task(self._stop())
            return await asyncio.shield(self.stopping)
        return False

    async def _stop(self) -> bool:
        try:
            ack = await self.call(STOP, {}, 1)
            if ack.strip() not in ("已停止", "true"):
                raise ValueError("unconfirmed stop")
            self.event("motion_stop_ack")
            self.moving = False
            return True
        except (ValueError, OSError, TimeoutError, RuntimeError):
            self.event("motion_stop_unconfirmed")
            return False

    def interrupt_motion(self) -> None:
        if self.moving:
            self.brake.set()

    async def auto_stop(self, started: float) -> None:
        try:
            async with asyncio.timeout_at(started + 0.75):
                await self.brake.wait()
        except TimeoutError:
            pass
        if self.moving:
            self.event(
                "motion_stop_requested",
                interrupted=self.brake.is_set(),
                elapsed_ms=round((time.monotonic() - started) * 1000),
            )
            await self.halt(keep=True)

    async def safety_stop(self, kind: str) -> str:
        wheel_stop = self.moving or self.window.open_for("motion")
        ok = await self.halt(force=kind == "stop" and wheel_stop)
        if not wheel_stop or kind == "off" and not self.moving:
            return "现场控制已关闭。"
        return "已收到停止确认，现场控制已关闭。" if ok else "没收到停止确认，请现场检查。"

    def choices(self) -> dict[str, str]:
        if not self.ready or not self.window.remaining() or self.moving:
            return {}
        choices = {"battery": "读取电量"} if BATTERY in self.names else {}
        if self.window.session or self.window.count < 12:
            for key, (name, _, description) in STEPS.items():
                scope = "camera" if key in CAMERA_ACTIONS else "motion"
                if (
                    self.window.open_for(scope)
                    and name in self.names
                    and (scope == "camera" or STOP in self.names)
                ):
                    choices[key] = description
        return choices

    async def perform(self, action: str, valid: Guard, cm: int | None = None) -> Json:
        """Only the local Agent turn controller calls this. No transcript here."""
        if cm is not None and (
            action not in ("forward", "back") or type(cm) is not int or not 1 <= cm <= 20
        ):
            return {"ok": False, "reason": "unsupported distance"}
        if self.lock.locked() or not valid() or action not in self.choices():
            return {"ok": False, "reason": "unavailable"}
        async with self.lock:
            self.last_result = None
            try:
                if action == "battery":
                    level = await self.battery()
                    return {"ok": level is not None, "battery": level}
                await asyncio.sleep(max(0, self.window.last + 2 - time.monotonic()))
                now = time.monotonic()
                if (
                    not valid()
                    or action not in self.choices()
                    or not self.window.permits(action, now)
                ):
                    return {"ok": False, "reason": "interrupted or expired"}
                self.window.last = now
                self.window.count += 1
                name, args, _ = STEPS[action]
                if cm is not None:
                    args = {"distance": cm if action == "forward" else -cm}
                if name == PREVIEW:
                    if (await self.call(name, args, 5)).strip() != "true":
                        return {"ok": False, "reason": "capture unconfirmed"}
                    self.event("photo_preview_ack")
                    self.last_result = {"preview_ack": True}
                elif name == PHOTO:
                    labels = await self.picture(valid)
                    self.event("photo_classified", count=len(labels))
                    self.last_result = {"labels": [LABELS.get(w, w) for w in labels]}
                elif name == HEAD:
                    if (await self.call(name, args, 2)).strip() != "true":
                        return {"ok": False, "reason": "head unconfirmed"}
                    self.last_result = {"head_target": args["angle"]}
                    self.event("head_target_ack", angle=args["angle"])
                else:
                    self.brake.clear()
                    self.moving = True
                    self.watchdog = asyncio.create_task(self.auto_stop(now))
                    self.event("motion_requested", action=action)
                    reply = await self.call(name, args, 1.5)
                    accepted = reply.strip() == "true"
                    self.event(
                        "motion_response",
                        accepted=accepted,
                        elapsed_ms=round((time.monotonic() - now) * 1000),
                    )
                    await asyncio.shield(self.watchdog)
                    self.last_result = {
                        "stop_ack": not self.moving,
                        "move_ack": accepted,
                        "interrupted": self.brake.is_set(),
                    }
                    if self.moving or not accepted or self.brake.is_set():
                        return {
                            "ok": False,
                            "reason": "movement or stop unconfirmed"
                            if self.moving or not accepted
                            else "interrupted; do not retry",
                            **self.last_result,
                        }
                return {"ok": True, **self.last_result}
            except asyncio.CancelledError:
                if self.moving:
                    await asyncio.shield(self.halt(keep=True))
                raise
            except (ValueError, OSError, TimeoutError, RuntimeError):
                if self.moving:
                    await self.halt(keep=True)
                return {"ok": False, "reason": "device response unconfirmed"}

    async def picture(self, valid: Guard) -> list[str]:
        self.camera_key = secrets.token_urlsafe(32)
        self.capture = None
        try:
            await self.initialize(
                {
                    "vision": {
                        "url": f"http://{self.conf['ip']}:{self.conf['port']}/vision",
                        "token": self.camera_key,
                    }
                }
            )
            if not valid() or not self.camera_key or not self.window.open_for("camera"):
                raise ValueError("cancelled")
            await self.call(PHOTO, STEPS["picture"][1], 10)
            if self.capture is None:
                raise ValueError("no local result")
            return self.capture
        finally:
            self.camera_key = None

    async def accept_jpeg(self, r: web.Request) -> web.Response:
        if (
            not self.window.open_for("camera")
            or not self.camera_key
            or not hmac.compare_digest(
                r.headers.get("Authorization", "").encode(),
                ("Bearer " + self.camera_key).encode(),
            )
        ):
            raise web.HTTPForbidden()
        self.camera_key = None
        async with asyncio.timeout(6):
            parts = await r.multipart()
            question = await parts.next()
            if (
                not isinstance(question, BodyPartReader)
                or question.name != "question"
                or len(await question.read_chunk(1024)) > 384
            ):
                raise web.HTTPBadRequest()
            file = await parts.next()
            if (
                not isinstance(file, BodyPartReader)
                or file.name != "file"
                or file.headers.get("Content-Type") != "image/jpeg"
            ):
                raise web.HTTPBadRequest()
            buf = bytearray()
            while block := await file.read_chunk(16384):
                buf.extend(block)
                if len(buf) > 800000:
                    raise web.HTTPRequestEntityTooLarge(max_size=800000, actual_size=len(buf))
            if not buf.startswith(b"\xff\xd8") or not buf.endswith(b"\xff\xd9"):
                raise web.HTTPBadRequest()
            if self.for_model and self.window.open_for("camera"):
                from hover_lime.live_view import valid_jpeg

                if not valid_jpeg(buf):
                    raise web.HTTPBadRequest()
                self.one_frame = bytes(buf)
                self.capture = []
                return web.Response(text="ok")
            proc = await asyncio.create_subprocess_exec(
                "./classify",
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
            try:
                out, _ = await proc.communicate(bytes(buf))
            finally:
                if proc.returncode is None:
                    proc.kill()
                    await proc.wait()
            if proc.returncode:
                raise web.HTTPUnprocessableEntity()
            self.capture = [
                s.replace("_", " ") for s in json.loads(out) if re.fullmatch("[a-zA-Z _-]{1,42}", s)
            ][:3]
            return web.Response(text="ok")

    async def close(self) -> None:
        if self.scan:
            self.scan.cancel()
            await asyncio.gather(self.scan, return_exceptions=True)
        if self.watchdog:
            self.watchdog.cancel()
            await asyncio.gather(self.watchdog, return_exceptions=True)
        if self.moving:
            await self.halt()
        for f in list(self.pending.values()):
            f.cancel()
