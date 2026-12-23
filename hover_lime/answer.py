"""Agent's local reply tool. No HTTP endpoint. Standard input is just text."""

from __future__ import annotations

import json
import os
import re
import socket
import subprocess
import sys
from typing import TYPE_CHECKING

from hover_lime.paths import RUN as DEFAULT

if TYPE_CHECKING:
    from pathlib import Path
    from typing import Any

    from hover_lime.contracts import Json


def rpc(path: Path, *, timeout: float = 3, **args: Any) -> Json:
    fd = os.open(".", os.O_RDONLY)
    try:
        os.chdir(path)
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(timeout)
            s.connect("reply.sock")
            s.sendall((json.dumps(args) + "\n").encode())
            s.shutdown(socket.SHUT_WR)
            return json.loads(s.makefile("rb").readline())
    finally:
        os.fchdir(fd)
        os.close(fd)


if __name__ == "__main__":
    bench = "--bench" in sys.argv
    path = DEFAULT.parent / "bench" if bench else DEFAULT
    status = rpc(path, op="status")
    args = [v for v in sys.argv[1:] if v != "--bench"]
    if len(args) == 2 and args[0] == "--event" and not bench:
        from hover_lime.verify import check

        print(json.dumps(check(args[1]), ensure_ascii=False))
        sys.exit()
    if not args:
        print(json.dumps({k: status[k] for k in ("pending", "mode")}, ensure_ascii=False))
        sys.exit()
    if not any(t["turn"] == args[0] for t in status["pending"]):
        sys.exit("no such pending turn")
    answer = sys.stdin.read().strip()
    if not 1 <= len(answer) <= 140 or any(ord(c) < 32 for c in answer) or "@" in answer:
        sys.exit("use 1–140 plain characters without mentions or line breaks")
    if not bench:
        if (
            len(args) != 2
            or status["mode"] != "webhook"
            or not re.fullmatch(re.escape(status["room"]) + r"(?::[0-9a-f-]{36})?", args[1])
        ):
            sys.exit("wrong conversation")
        if not rpc(path, op="composed", turn=args[0]).get("ok"):
            sys.exit("superseded voice request")
        res = subprocess.run(
            ["syfo", "message", "send", "--target", args[1]],
            input=answer + "\n",
            text=True,
            capture_output=True,
            check=False,
        )
        if res.returncode or "Message sent to" not in res.stdout:
            print(res.stdout, res.stderr)
            sys.exit("Syfo reply not confirmed. Check the conversation before retrying.")
        print(res.stdout.strip())
    result = rpc(path, turn=args[0], answer=answer, room=status["room"], sent=not bench)
    print(result)
    if not result.get("ok"):
        sys.exit(1)
