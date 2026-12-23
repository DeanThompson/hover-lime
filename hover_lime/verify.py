"""Compare a materialized event with the local outstanding request."""

from __future__ import annotations

import json
import subprocess
import sys
from typing import TYPE_CHECKING

from hover_lime.answer import DEFAULT, rpc

if TYPE_CHECKING:
    from hover_lime.contracts import Json


def check(aid: str) -> Json:
    raw = subprocess.check_output(["syfo", "attachment", "materialize", "--id", aid, "--json"])
    with open(json.loads(raw)["path"]) as f:
        event = json.load(f)
    pending = rpc(DEFAULT, op="status")
    if pending["mode"] != "webhook" or event["payload"] not in pending["pending"]:
        sys.exit("No matching pending event")
    if not rpc(DEFAULT, op="verified", turn=event["payload"]["turn"]).get("ok"):
        sys.exit("expired voice request")
    return event["payload"]


if __name__ == "__main__":
    print(json.dumps(check(sys.argv[1]), ensure_ascii=False))
