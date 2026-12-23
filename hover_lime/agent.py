"""Agent's voice client. Do not pass spoken text as a command or argument."""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from hover_lime.answer import DEFAULT, rpc

if TYPE_CHECKING:
    from hover_lime.contracts import Json


def identifier(value: str) -> str:
    if not re.fullmatch(r"[a-f0-9]{24}", value):
        raise ValueError("bad session or turn")
    return value


def event(path: Path, aid: str) -> Json:
    if not re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", aid):
        raise SystemExit("invalid attachment id")
    raw = subprocess.check_output(["syfo", "attachment", "materialize", "--id", aid, "--json"])
    file = Path(json.loads(raw)["path"])
    if file.stat().st_size > 2048:
        raise SystemExit("unexpected notice size")
    body = json.loads(file.read_bytes())
    if (
        not isinstance(body, dict)
        or body.get("source") != "Hover 语音任务"
        or body.get("provider") != "generic"
        or body.get("eventType") is not None
        or set(body) != {"source", "provider", "eventType", "payload"}
    ):
        raise SystemExit("not a voice task")
    notice = body.get("payload")
    if not isinstance(notice, dict) or notice.get("kind") != "hover_task_v1":
        raise SystemExit("not a live voice task")
    return rpc(path, op="agent_event", notice=notice)


def main(path: Path = DEFAULT) -> None:
    parser = argparse.ArgumentParser()
    subs = parser.add_subparsers(dest="op", required=True)
    wake = subs.add_parser("event")
    wake.add_argument("attachment")
    read = subs.add_parser("read")
    read.add_argument("turn", type=identifier)
    call = subs.add_parser("call")
    call.add_argument("turn", type=identifier)
    call.add_argument("step", type=int, choices=(1, 2, 3))
    call.add_argument("action")
    call.add_argument("--cm", type=int, choices=range(1, 21))
    finish = subs.add_parser("finish")
    finish.add_argument("turn", type=identifier)
    args = parser.parse_args()
    if args.op == "event":
        result = event(path, args.attachment)
    elif args.op == "read":
        result = rpc(path, op="agent_read", turn=args.turn)
    elif args.op == "call":
        result = rpc(
            path,
            op="agent_call",
            turn=args.turn,
            step=args.step,
            action=args.action,
            cm=args.cm,
            timeout=19,
        )
    else:
        result = rpc(path, op="agent_finish", turn=args.turn, answer=sys.stdin.read(512).strip())
    print(json.dumps(result, ensure_ascii=False))
    if "error" in result:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
