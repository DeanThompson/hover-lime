"""Local operator only. No control commands accepted from voice event payloads."""

from __future__ import annotations

import argparse
import json
import os
import socket
from typing import TYPE_CHECKING

from hover_lime.answer import DEFAULT, rpc

if TYPE_CHECKING:
    from pathlib import Path


def attend(path: Path, scope: str) -> None:
    # Do not use rpc(): its half-close would end the operator session.
    here = os.open(".", os.O_RDONLY)
    try:
        os.chdir(path)
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as stream:
            stream.settimeout(190)
            stream.connect("reply.sock")
            stream.sendall(
                (json.dumps({"op": "enable", "attended": True, "scope": scope}) + "\n").encode()
            )
            with stream.makefile("rb") as incoming:
                for line in incoming:
                    obj = json.loads(line)
                    print(json.dumps(obj, ensure_ascii=False), flush=True)
                    if obj.get("error"):
                        raise SystemExit(1)
            print("Attended channel closed.", flush=True)
    finally:
        os.fchdir(here)
        os.close(here)


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("command", choices=("status", "battery", "stop", "enable", "disarm"))
    p.add_argument("--attended", action="store_true")
    p.add_argument("--scope", choices=("motion", "camera", "both"))
    args = p.parse_args()
    if args.command == "enable" and not (args.attended and args.scope):
        p.error("Only the present operator may open the current connection. Choose its scope.")
    req = {"op": args.command}
    if args.command == "enable":
        if not rpc(DEFAULT, op="status").get("task_route"):
            return attend(DEFAULT, args.scope)
        req.update(attended=True, scope=args.scope)
    data = rpc(DEFAULT, **req)
    if args.command == "status":
        data = {
            k: data.get(k)
            for k in (
                "connected",
                "attended_seconds",
                "connection_scoped",
                "hardware",
                "task_route",
                "voice_task_pending",
            )
        }
    print(json.dumps(data, ensure_ascii=False))
    if data.get("error"):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
