"""Closed set of voice commands for the paired Hover board."""

from __future__ import annotations

import asyncio
import json
import math
import re
import time
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from hover_lime.contracts import Command, Guard, Json
    from hover_lime.dialog import Connection


GESTURES = dict(
    打招呼="hello",
    打个招呼="hello",
    挥手="wave",
    挥挥手="wave",
    点头="yes",
    点点头="yes",
    摇头="no",
    东张西望="look",
    左顾右盼="look",
    开心="happy",
    受惊="startle",
    吓一跳="startle",
    害羞="shy",
    打瞌睡="sleepy",
    鞠躬="bow",
    鞠个躬="bow",
    转一圈="spin",
    转个圈="spin",
    转圈="spin",
)
VOLUME = "self.audio_speaker.set_volume"
STATUS = "self.get_device_status"
TIMER = "self.timer.set_reminder"
GESTURE = "self.robot.gesture"
PITCH = "self.robot.pitch"
HEAD = "self.robot.head_angle"
ROTATE = "self.robot.rotate"
NUM = r"[0-9零〇一二两三四五六七八九十百千]+"


def number(s: str) -> int:
    if s.isdecimal():
        return int(s)
    n = 0
    digit = None
    last = 10000
    for x in s.replace("两", "二").replace("〇", "零"):
        if x in "十百千":
            unit = {"十": 10, "百": 100, "千": 1000}[x]
            if unit >= last:
                raise ValueError
            n += (digit or 1) * unit
            last = unit
            digit = None
        else:
            if digit:
                raise ValueError
            digit = "零一二三四五六七八九".index(x)
    return n + (digit or 0)


def parse(text: str) -> Command | None:
    s = re.sub(r"\s+", "", text).strip("。！!，,")
    s = re.sub(r"^(?:青柠|小车|机器人)[，,]?", "", s)
    s = re.sub(r"^(?:请你|麻烦你|请|你|帮我|给我|来个|表演一个|做个|做一个)", "", s)
    if re.fullmatch(
        r"(?:现在)?(?:还有多少电|还剩多少电|电量(?:还剩多少|还有多少|是多少|多少)?)(?:呀|啊|呢)?[？?]?",
        s,
    ):
        return "self.status.battery", {}
    if re.fullmatch(
        r"(?:查一下|查询|报告|查看|现在的?|当前的?)?(?:小车|设备|车身|机器人的?)?(?:状态|姿态|音量|网络状态|充电状态|电量|在充电|还剩多少电|还有多少电)(?:怎么样|是多少|多少|吗|如何|还有多少)?[?？]?",
        s,
    ):
        return STATUS, {}
    m = re.fullmatch(
        rf"(?:把|将)?(?:声音|音量)(?:设为|设置为|调到|调成|调至|设成|开到|设置到)?(?:百分之)?({NUM})[%％]?",
        s,
    )
    if m:
        return VOLUME, dict(volume=number(m[1]))
    if s in ("静音", "关闭声音"):
        return VOLUME, dict(volume=0)
    if s in ("解除静音", "取消静音", "恢复声音"):
        return VOLUME, dict(volume=40)
    if re.fullmatch(r"(声音|音量)?(调|放|再)?[大小](一?点儿?|一些)", s) or s in (
        "调高音量",
        "调低音量",
        "增大音量",
        "减小音量",
    ):
        return VOLUME, dict(delta=10 if re.search("大|高", s) else -10)
    m = re.fullmatch(
        rf"(?:在)?({NUM}|半)(?:个)?(秒钟?|分钟?|小时)(?:以|之)?后[，,]?提醒我[，,]?(.+)", s
    )
    if m:
        unit = {"秒": 1, "分": 60, "小": 3600}[m[2][0]]
        return TIMER, dict(seconds=unit // 2 if m[1] == "半" else unit * number(m[1]), message=m[3])
    m = re.fullmatch(r"(?:表演|做|来|演示)?(?:一个|一下|个)?(.+?)(?:的动作|动作|一下)?", s)
    if m and m[1] in GESTURES:
        return GESTURE, dict(name=GESTURES[m[1]])
    m = re.fullmatch(rf"(抬头|低头|抬起头|低下头|把头抬高|把头低下)(?:一下|一点|({NUM})度)?", s)
    if m:
        return PITCH, dict(relative=1, angle=(-1 if "低" in m[1] else 1) * number(m[2] or "15"))
    m = re.fullmatch(rf"(?:云台)?俯仰(?:角)?(?:调到|设为|到)?([负-]?)({NUM})度", s)
    if m:
        return PITCH, dict(relative=0, angle=(-1 if m[1] else 1) * number(m[2]))
    if s in ("云台回正", "俯仰回正"):
        return PITCH, dict(relative=0, angle=0)
    m = re.fullmatch(rf"(?:把)?(头部?|车身|身体)?(?:往|向)?(左|右)(?:转|偏)(头|身)?({NUM})度", s)
    if m:
        return HEAD if "头" in s else ROTATE, dict(angle=(1 if m[2] == "左" else -1) * number(m[4]))
    if s in ("头回中", "摆正头", "把头摆正", "头部回中"):
        return HEAD, dict(angle=0)

    return None


def valid(name: str, a: Json) -> bool:
    def integer(k: str, lo: int, hi: int) -> bool:
        return type(a.get(k)) is int and lo <= a[k] <= hi

    if name == STATUS:
        return a == {}
    if name == VOLUME:
        return set(a) == {"volume"} and integer("volume", 0, 100)
    if name == TIMER:
        return (
            set(a) == {"seconds", "message"}
            and integer("seconds", 1, 86400)
            and isinstance(a["message"], str)
            and 0 < len(a["message"]) <= 100
            and a["message"].isprintable()
        )
    if name == GESTURE:
        return set(a) == {"name"} and a["name"] in GESTURES.values()
    if name == PITCH:
        return (
            set(a) == {"angle", "relative"}
            and integer("relative", 0, 1)
            and integer("angle", -45, 45)
        )
    if name in (HEAD, ROTATE):
        limit = 75 if name == HEAD else 180
        return set(a) == {"angle"} and integer("angle", -limit, limit)
    return False


def status(raw: str) -> tuple[int | None, str]:
    d = json.loads(raw)
    if isinstance(d, str):
        d = json.loads(d)
    if not isinstance(d, dict):
        raise ValueError

    def group(k: str) -> Json:
        return d[k] if isinstance(d.get(k), dict) else {}

    rows = []
    v = group("audio_speaker").get("volume", d.get("volume"))
    if type(v) is int and 0 <= v <= 100:
        rows.append(f"音量{v}")
    else:
        v = None
    b = group("battery")
    if type(b.get("level")) is int:
        rows.append(f"电量百分之{b['level']}")
    if type(b.get("charging")) is bool:
        rows.append("充电中" if b["charging"] else "未充电")
    imu = group("imu")
    if imu.get("initialized") is False:
        rows.append("姿态传感器未就绪")
    else:
        for k, title in [("roll", "横滚"), ("pitch", "俯仰"), ("yaw", "偏航")]:
            x = imu.get(k)
            if isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x):
                rows.append(f"{title}{round(x)}度")
    signal = group("network").get("signal")
    if signal in ("weak", "medium", "strong", "good"):
        rows.append(
            "网络信号" + {"weak": "弱", "medium": "中等", "strong": "强", "good": "良好"}[signal]
        )
    return v, "，".join(rows) or "没有读到可播报的状态"


async def execute(c: Connection, cmd: Command, live: Guard) -> str:
    t = c.tools
    name, a = cmd
    if not t.ready or name not in t.names:
        return "小车还没有提供这个功能。"
    if t.lock.locked() or t.moving:
        return "小车还在忙。"
    async with t.lock:
        try:
            if name == "self.status.battery":
                level = await t.battery()
                return f"当前电量百分之{level}。" if level is not None else "没读到实时电量。"
            if name == STATUS:
                return status(await t.call(name, {}, voice=True))[1] + "。"
            if name == VOLUME and "delta" in a:
                v, _ = status(await t.call(STATUS, {}, voice=True))
                if v is None:
                    return "没读到当前音量，请直接说音量调到多少。"
                a = {"volume": max(0, min(100, v + a["delta"]))}
            if not valid(name, a):
                return "参数超出小车范围，没有执行。"
            motion = name in (GESTURE, PITCH, HEAD, ROTATE)
            if motion:
                await asyncio.sleep(max(0, t.window.last + 2 - time.monotonic()))
            if not live() or (motion and not t.window.open_for("motion")):
                return "这条指令已中断，没有执行。"
            if motion:
                t.window.last = time.monotonic()
                t.window.count += 1
            if name == ROTATE:
                if "self.robot.stop" not in t.names:
                    return "没有停车接口，没有转动。"
                t.brake.clear()
                t.moving = True
                t.watchdog = asyncio.create_task(t.auto_stop(t.window.last))
                try:
                    reply = await t.call(name, a, 1.5, voice=True)
                    await asyncio.shield(t.watchdog)
                finally:
                    if t.moving:
                        await asyncio.shield(t.halt(keep=True))
                if t.moving:
                    t.window.close()
                    return "没有确认停车，请现场检查。"
                return (
                    "收到转向和停车确认。"
                    if reply.strip() == "true" and not t.brake.is_set()
                    else "转向未确认。"
                )
            r = (await t.call(name, a, voice=True)).strip()
            t.event("voice_device_reply", tool=name)
            if name == PITCH:
                if "小车模式" in r:
                    return "现在是小车模式，俯仰只在云台模式有效。"
                return r if re.fullmatch(r"云台俯仰已设为\s*-?\d+度", r) else "没有确认俯仰调整。"
            if name == GESTURE:
                if r == "true" or r.startswith("好的，开始做动作"):
                    return "动作开始了。"
                for k in ("电量太低", "没有站稳", "还在晃", "正在做别的动作", "冷却"):
                    if k in r:
                        return "小车" + k + "，稍后再试。"
                return "小车没有确认开始动作。"
            if r != "true":
                return "小车没有确认，请先检查。"
            if name == TIMER:
                return "车载提醒已设置。"
            if name == VOLUME:
                return f"音量已设为{a['volume']}。"
            return "收到转头确认。"
        except (ValueError, RuntimeError, TimeoutError, OSError, TypeError):
            return "没有收到有效的设备回执，请先检查。"


def reminder(p: object) -> str | None:
    if not isinstance(p, dict) or p.get("method") != "notifications/event":
        return None
    q = p.get("params")
    if (
        not isinstance(q, dict)
        or q.get("event") != "timer.reminder"
        or not isinstance(q.get("data"), dict)
    ):
        return None
    msg = q["data"].get("message")
    if isinstance(msg, str) and 0 < len(msg) <= 140 and msg.isprintable():
        return msg
    return None
