"""Private single-device voice relay. Local audio and explicitly attended tools."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import ipaddress
import json
import logging
import os
import re
import secrets
import subprocess
import sys
import time
from collections import deque
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from aiohttp import ClientSession, ClientTimeout, web

from hover_lime.agent_turn import Attended
from hover_lime.dialog import Connection, noise
from hover_lime.hardware import Window
from hover_lime.live_view import load_video_key, subscribe
from hover_lime.speech import Speech

if TYPE_CHECKING:
    from typing import Any

    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    from hover_lime.contracts import Json
    from hover_lime.hybrid import Local
    from hover_lime.natural import StreamingVoice


__all__ = ["AUDIO", "Connection", "Mail", "Relay", "noise", "setup"]

AUDIO = {"format": "opus", "sample_rate": 16000, "channels": 1, "frame_duration": 60}


def event(name: str, **data: Any) -> None:
    print(
        json.dumps(dict(at=round(time.time(), 2), event=name, **data), ensure_ascii=False),
        flush=True,
    )


class Mail:
    def __init__(
        self,
        hook: str | None = None,
        key: str | None = None,
        room: str | None = None,
        timeout: float = 80,
        *,
        task_route: bool = False,
    ) -> None:
        self.hook, self.key, self.room, self.timeout = hook, key, room, timeout
        self.bound: str | None = None
        self.lan_ip: str | None = None
        self.name_port: int | None = None
        self.agent_name = "Syfo"
        self.local_only = False
        self.task_route = task_route
        self.pending: dict[str, tuple[Json, asyncio.Future[str]]] = {}
        self.conn: Connection | None = None
        self.seen: dict[str, float] = {}
        self.composed: dict[str, float] = {}
        self.sent_at: dict[str, float] = {}
        self.connected = False
        self.window = Window()
        self.attended = Attended(self)
        self.recent: deque[float] = deque()
        if hook:
            url = urlsplit(hook)
            if (
                url.scheme != "https"
                or not url.hostname
                or not key
                or not room
                or url.username
                or url.password
                or url.fragment
                or url.query
            ):
                raise ValueError("check dedicated webhook config")

    async def post_notice(self, body: Json) -> None:
        if not self.hook or not self.key:
            raise RuntimeError("missing Webhook")
        async with (
            ClientSession(timeout=ClientTimeout(total=8), trust_env=False) as http,
            http.post(
                self.hook,
                json=body,
                allow_redirects=False,
                headers={"Authorization": "Bearer " + self.key},
            ) as res,
        ):
            if res.status != 202:
                event("delivery_failed", status=res.status)
                raise RuntimeError("delivery")

    async def ask(self, session: str, text: str) -> str:
        if self.task_route:
            raise RuntimeError("ordinary chat disabled on task route")
        now = time.monotonic()
        while self.recent and self.recent[0] < now - 60:
            self.recent.popleft()
        if self.pending or len(self.recent) >= 10:
            raise RuntimeError("busy")
        self.recent.append(now)
        turn = secrets.token_hex(12)
        future = asyncio.get_running_loop().create_future()
        body = {
            "turn": turn,
            "utterance": text,
            "thread_key": session,
            "dedup_key": turn,
            # Core keeps the card in the attachment. Verify the same payload
            # we send, and never interpret spoken text as card options.
            "syfo": {"card": {"text": text}},
        }
        self.pending[turn] = body, future
        try:
            if self.hook:
                await self.post_notice(body)
            self.sent_at[turn] = time.monotonic()
            event(
                "sent" if self.hook else "bench_pending",
                turn=turn,
                post_ms=round((time.monotonic() - now) * 1000),
            )
            result = await asyncio.wait_for(future, self.timeout)
            event("answered", turn=turn, seconds=round(time.monotonic() - now, 2))
            return result
        finally:
            self.pending.pop(turn, None)
            self.sent_at.pop(turn, None)
            self.seen.pop(turn, None)
            self.composed.pop(turn, None)
            if not future.done():
                future.cancel()

    def local(self, m: Json) -> Json:
        if m == {"op": "conversation"}:
            chat = getattr(self.conn, "chat", None)
            if not chat:
                return {"error": "no live conversation"}
            return {"untrusted_context": chat.history, "untrusted_orders": chat.orders}
        if m.get("op") == "status":
            items = [v[0] for v in self.pending.values() if not v[1].done()]
            return {
                "mode": "local" if self.local_only else ("webhook" if self.hook else "bench"),
                "task_route": self.task_route,
                "voice_task_pending": bool(self.task_route and self.attended.active),
                "pending": items,
                "room": self.room,
                "bound": getattr(self, "bound", None),
                "connected": self.connected,
                "lan_ip": getattr(self, "lan_ip", None),
                "name_port": getattr(self, "name_port", None),
                "hardware": self.conn.tools.local_state() if self.conn else None,
                "attended_seconds": -1 if self.window.session else self.window.remaining(),
                "connection_scoped": self.window.session,
            }
        turn = m.get("turn", "")
        entry = self.pending.get(turn)
        if not entry or entry[1].done():
            return {"error": "expired or unknown turn"}
        if m.get("op") == "verified":
            if turn not in self.seen:
                self.seen[turn] = time.monotonic()
                event(
                    "verified",
                    turn=turn,
                    delivery_to_check_ms=round(
                        (self.seen[turn] - self.sent_at.get(turn, self.seen[turn])) * 1000
                    ),
                )
            return {"ok": True}
        if m.get("op") == "composed":
            self.composed[turn] = time.monotonic()
            event(
                "composed",
                turn=turn,
                check_to_compose_ms=round(
                    (time.monotonic() - self.seen.get(turn, time.monotonic())) * 1000
                ),
            )
            return {"ok": True}
        answer = m.get("answer", "").strip()
        if not 1 <= len(answer) <= 140 or any(ord(c) < 32 for c in answer):
            return {"error": "one line, 1 to 140 characters"}
        if self.hook and (m.get("room") != self.room or not m.get("sent")):
            return {"error": "missing Syfo receipt"}
        if turn in self.composed:
            event(
                "confirmed",
                turn=turn,
                receipt_ms=round((time.monotonic() - self.composed[turn]) * 1000),
            )
        entry[1].set_result(answer)
        return {"ok": True}

    async def operator(self, m: Json) -> Json:
        conn = self.conn
        if m["op"] == "disarm":
            self.attended.close()
            self.window.close()
            if conn:
                await conn.tools.halt()
            return {"disarmed": True}
        if m["op"] == "enable":
            if m.get("attended") is not True or m.get("scope") not in (
                "motion",
                "camera",
                "both",
            ):
                return {"error": "on-site confirmation required"}
            if (
                self.window.remaining()
                or self.attended.active
                or (conn is not None and conn.chat is not None and conn.chat.pending())
                or self.attended.channel is not None
                or self.pending
            ):
                return {"error": "active session"}
            if conn and (
                conn.active
                or conn.end.active
                or not conn.available.is_set()
                or conn.tools.moving
                or conn.tools.lock.locked()
            ):
                return {"error": "busy"}
            if m["scope"] != "motion" and not (
                getattr(conn, "chat", None) or Path("classify").is_file()
            ):
                return {"error": "classifier offline"}
            if self.task_route:
                if (
                    not conn
                    or getattr(conn, "closing", False)
                    or conn.ws.closed
                    or not conn.tools.ready
                ):
                    return {"error": "wake Hover before enabling this connection"}
                self.window.enable(m["scope"], session=True)
                return {"enabled": m["scope"], "until": "disconnect_or_stop", "delivery": "webhook"}
            self.window.enable(m["scope"])
            return {"enabled": m["scope"], "seconds": 180}
        if m["op"] == "stop":
            self.attended.close()
            self.window.close()
        if not conn or not conn.tools.ready:
            return {"error": "device tools offline"}
        try:
            if m["op"] == "battery":
                return {"battery": await conn.tools.battery()}
            if m["op"] == "stop":
                return {"stop_confirmed": await conn.tools.halt(True)}
            return {"error": "unknown operation"}
        except (TimeoutError, OSError, ValueError, RuntimeError):
            return {"error": "tool unavailable or permission missing"}

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            line = await asyncio.wait_for(reader.readline(), 2)
            msg = json.loads(line)
            if msg == {"op": "live_view"}:
                await subscribe(self.conn, reader, writer)
                return
            if msg.get("op") in ("enable", "stop", "battery", "disarm"):
                result = await self.operator(msg)
                if result.get("enabled") and not self.task_route:
                    await self.attended.stream(reader, writer, result)
                    return
            elif msg.get("op") in (
                "agent_event",
                "agent_read",
                "agent_call",
                "agent_finish",
            ):
                result = await self.attended.request(msg)
            else:
                result = self.local(msg)
            writer.write((json.dumps(result, ensure_ascii=False) + "\n").encode())
            await writer.drain()
        except (TimeoutError, OSError, ValueError, TypeError, AttributeError):
            event("invalid_local_request")
        finally:
            writer.close()


def digest_config(c: Json) -> str:
    return hashlib.sha256(json.dumps(c, sort_keys=True).encode()).hexdigest()


class Relay:
    def __init__(self, conf: Json, voice: Speech | None, mail: Mail) -> None:
        self.video_cipher: AESGCM | None = None
        self.local_chat: Local | None = None
        self.c = conf
        self.event = event
        self.audio = AUDIO

        self.voice = voice
        self.mail = mail
        agent_name = conf.get("agent_name", mail.agent_name)
        if not isinstance(agent_name, str) or not re.fullmatch(
            r"[a-zA-Z0-9一-鿿_-]{1,32}", agent_name
        ):
            raise ValueError("Invalid agent display name")
        self.mail.agent_name = agent_name
        self.streamer: StreamingVoice | None = None
        self.agent_voice: StreamingVoice | None = None
        self.connected = False
        self.mail.bound = digest_config(conf)
        self.app = web.Application(client_max_size=32768)
        self.app.router.add_post("/ota/{slot}", self.ota)
        self.app.router.add_get("/voice", self.voice_socket)
        self.app.router.add_post("/vision", self.vision)
        self.app.router.add_get("/hover-video", self.video)
        self.last_session: str | None = None
        self.session_time: float = 0

    async def video(self, r: web.Request) -> web.WebSocketResponse:
        view = getattr(self.mail.conn, "live_view", None)
        if not view or not self.identity(r):
            raise web.HTTPForbidden()
        return await view.receive(r)

    async def vision(self, r: web.Request) -> web.Response:
        if not self.mail.conn or not self.identity(r):
            raise web.HTTPForbidden()
        return await self.mail.conn.tools.accept_jpeg(r)

    def identity(self, r: web.Request) -> bool:
        return (
            not r.headers.get("Origin")
            and r.headers.get("Device-Id", "").lower() == self.c["device"].lower()
        )

    async def ota(self, r: web.Request) -> web.Response:
        if not self.identity(r) or not hmac.compare_digest(
            r.match_info["slot"].encode(), self.c["slot"].encode()
        ):
            raise web.HTTPNotFound()
        await r.read()
        event("device_config_requested")
        return web.json_response(
            {
                "server_time": {
                    "timestamp": int(time.time() * 1000),
                    "timezone_offset": 480,
                },
                "websocket": {
                    "version": 1,
                    "url": f"ws://{self.c['ip']}:{self.c['port']}/voice",
                    "token": self.c["pair"],
                },
            },
            headers={"Cache-Control": "no-store"},
        )

    def end_session(self, conn: Connection) -> None:
        conn.closing = True
        if self.mail.conn is conn and self.mail.window.session:
            self.mail.window.close()
            self.mail.attended.close()
            conn.tools.camera_key = None

    async def voice_socket(self, r: web.Request) -> web.WebSocketResponse:
        if (
            not self.identity(r)
            or r.headers.get("Protocol-Version") != "1"
            or not hmac.compare_digest(
                r.headers.get("Authorization", "").encode(),
                ("Bearer " + self.c["pair"]).encode(),
            )
        ):
            raise web.HTTPForbidden()
        if self.connected:
            raise web.HTTPConflict()
        self.connected = self.mail.connected = True
        try:
            ws = web.WebSocketResponse(max_msg_size=32768, compress=False)
            await ws.prepare(r)
            if not self.last_session or time.monotonic() - self.session_time > 180:
                self.last_session = secrets.token_hex(12)
            conn = Connection(self, ws, self.last_session)
            self.mail.conn = conn
            try:
                await conn.run()
            except (TimeoutError, ValueError, ConnectionError, TypeError):
                pass
            finally:
                self.end_session(conn)
                await conn.cancel()
                await ws.close()
                event("disconnected")
            return ws
        finally:
            self.session_time = time.monotonic()
            self.connected = self.mail.connected = False
            self.mail.conn = None


def setup(config: Json, bench: bool) -> Mail:
    addr = ipaddress.ip_address(config["ip"])
    if addr.version != 4 or addr.is_unspecified or addr.is_multicast or not addr.is_private:
        raise ValueError("private LAN only")
    if bench and not addr.is_loopback:
        raise ValueError("bench must be local")
    if not re.fullmatch(r"(?:[a-f0-9]{2}:){5}[a-f0-9]{2}", config["device"]):
        raise ValueError("device ID")
    if min(len(config["slot"]), len(config["pair"])) < 24:
        raise ValueError("pairing setup")
    if bench:
        return Mail()
    if config.get("mode") == "local":
        if config.get("local_chat") is not True or "hook" in config or "room" in config:
            raise ValueError("local mode requires local_chat and no webhook configuration")
        mail = Mail(task_route=True)
        mail.local_only = True
        return mail
    if "HOVER_HOOK_KEY" in os.environ:
        key = os.environ.pop("HOVER_HOOK_KEY")
    else:
        key = sys.stdin.buffer.readline(256).decode().strip()
    if not key:
        raise ValueError("missing dedicated credential")
    if key.startswith("voice-task-v1:"):
        _, hook_id, token = key.split(":", 2)
        origin = urlsplit(config["hook"])
        if (
            not re.fullmatch(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", hook_id)
            or not re.fullmatch(r"/api/hooks/[a-f0-9-]{36}", origin.path)
            or origin.path == "/api/hooks/" + hook_id
        ):
            raise ValueError("invalid voice task route")
        url = origin._replace(path="/api/hooks/" + hook_id).geturl()
        return Mail(url, token, config["room"], task_route=True)
    return Mail(config["hook"], key, config["room"])


def wifi_address() -> str | None:
    try:
        value = subprocess.check_output(
            ["/usr/sbin/ipconfig", "getifaddr", "en0"],
            text=True,
            timeout=2,
            stderr=subprocess.DEVNULL,
        ).strip()
        addr = ipaddress.IPv4Address(value)
        if any(
            addr in ipaddress.ip_network(n)
            for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
        ):
            return str(addr)
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return None


class WifiSites:
    def __init__(self, relay: Relay, runner: web.AppRunner, discovery: web.AppRunner) -> None:
        self.relay = relay
        self.runner = runner
        self.discovery = discovery
        self.primary: web.TCPSite | None = None
        self.entry: web.TCPSite | None = None
        relay.mail.lan_ip = relay.mail.name_port = None

    async def sync(self, address: str | None) -> None:
        r = self.relay
        m = r.mail
        if address != m.lan_ip:
            m.lan_ip = m.name_port = None
            m.window.close()
            m.attended.close()
            for site in (self.entry, self.primary):
                if site is not None:
                    await site.stop()
            self.primary = self.entry = None
            if m.conn:
                await m.conn.ws.close()
            r.last_session = None
            if not address:
                event("wifi_offline")
                return
            r.c["ip"] = address
            site = web.TCPSite(self.runner, address, r.c["port"])
            try:
                await site.start()
            except OSError:
                event("wifi_bind_failed")
                return
            self.primary = site
            m.lan_ip = address
            event("wifi_bound")
        if address and not self.entry:
            site = web.TCPSite(self.discovery, address, 8194)
            try:
                await site.start()
            except OSError:
                event("name_bind_failed")
                return
            self.entry = site
            m.name_port = 8194
            event("name_ready")

    async def follow(self) -> None:
        while True:
            await asyncio.sleep(2)
            await self.sync(await asyncio.to_thread(wifi_address))


def syfo_mail(url: str, token: str, agent_name: str) -> Mail:
    """Use only a dedicated, single incoming webhook, supplied interactively."""
    target = urlsplit(url)
    if not re.fullmatch(r"/api/hooks/[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", target.path):
        raise ValueError("Expected an HTTPS Syfo incoming webhook URL")
    if not re.fullmatch(r"[A-Za-z0-9一-鿿_-]{1,32}", agent_name):
        raise ValueError("Choose a short Agent name using letters, digits, Han characters, _ or -")
    if not token or any(c.isspace() for c in token):
        raise ValueError("Use only the Bearer token value")
    route = Mail(url, token, "syfo", task_route=True)
    route.agent_name = agent_name
    return route


async def main(*, agent: Mail | None = None) -> None:
    os.umask(0o077)
    run = Path(sys.argv[1]).resolve(strict=True)
    if run.stat().st_uid != os.getuid() or run.stat().st_mode & 0o077:
        raise PermissionError("private run directory required")
    os.chdir(run)
    bench = sys.argv[2:] == ["--bench"]
    conf = json.loads(Path("config.json").read_text())
    mail = setup(conf, bench)
    if agent is not None:
        if not mail.local_only or bench or "agent_name" in conf:
            raise ValueError("Use a local pairing and a single explicit Agent name")
        mail = agent
    voice = Speech(run.parent / "models", conf.get("sid", 3))
    relay = Relay(conf, voice, mail)
    relay.video_cipher = load_video_key(run / "preview.key") if not bench else None
    if relay.video_cipher is not None:
        event("preview_ready")
    if conf.get("voice"):
        from hover_lime.natural import StreamingVoice

        relay.streamer = StreamingVoice(run.parent / "models/qwen", conf["voice"])
        async for _ in relay.streamer.chunks("你好。"):
            pass
        event("voice_ready", preset=conf["voice"])
    if relay.streamer and mail.hook and mail.task_route and conf.get("voice") == "lime":
        relay.agent_voice = StreamingVoice(run.parent / "models/qwen", "aiden")
        async for _ in relay.agent_voice.chunks(f"我是{mail.agent_name}。"):
            pass
        event("agent_voice_ready")
    if conf.get("local_chat") is True and mail.task_route:
        from hover_lime.hybrid import Local

        worker = Local(run.parent / "chat", mail.agent_name if mail.hook else None)
        try:
            await worker.start()
            relay.local_chat = worker
            event("local_chat_ready", model="Qwen3.5-9B-4bit", multimodal=True)
        except (RuntimeError, OSError, TimeoutError):
            await worker.close()
            if mail.local_only:
                raise RuntimeError(
                    "Local model unavailable. Run ./lime doctor and verify the model files."
                ) from None
            event("local_chat_unavailable")
    runner = web.AppRunner(relay.app, access_log=None, shutdown_timeout=3)
    await runner.setup()
    watcher = discovery = None
    if bench or sys.platform != "darwin" or not mail.task_route or not conf.get("mdns"):
        await web.TCPSite(runner, conf["ip"], conf["port"]).start()
    else:
        entry = web.Application(client_max_size=32768)
        entry.router.add_post("/ota/{slot}", relay.ota)
        discovery = web.AppRunner(entry, access_log=None, shutdown_timeout=3)
        await discovery.setup()
        sites = WifiSites(relay, runner, discovery)
        await sites.sync(await asyncio.to_thread(wifi_address))
        watcher = asyncio.create_task(sites.follow())
    async with await asyncio.start_unix_server(mail.handle, "reply.sock", limit=4096) as ctl:
        event("ready", mode="bench" if bench else ("local" if mail.local_only else "syfo"))
        try:
            if watcher:
                await asyncio.gather(ctl.serve_forever(), watcher)
            else:
                await ctl.serve_forever()
        finally:
            if watcher:
                watcher.cancel()
                await asyncio.gather(watcher, return_exceptions=True)
                if discovery is not None:
                    await discovery.cleanup()
            await runner.cleanup()
            if relay.local_chat is not None:
                await relay.local_chat.close()


if __name__ == "__main__":
    logging.disable(logging.WARNING)
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
