"""Session-scoped supervisor. One-time private FIFO, no credential on disk."""

from __future__ import annotations

import os
import signal
import stat
import subprocess
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from types import FrameType


state = Path(sys.argv[1]).resolve(strict=True)
os.umask(0o077)
if state.stat().st_uid != os.getuid() or state.stat().st_mode & 0o077:
    raise SystemExit(2)
pipe = state / "start.fifo"
if not stat.S_ISFIFO(pipe.lstat().st_mode) or pipe.stat().st_uid != os.getuid():
    raise SystemExit(3)
with pipe.open("rb") as f:
    key = f.readline(256)
pipe.unlink()
if not key.strip():
    raise SystemExit(4)
stopping = False
child = None


def stop(_signo: int, _frame: FrameType | None) -> None:
    global stopping
    stopping = True
    if child and child.poll() is None:
        child.terminate()


def restart(_signo: int, _frame: FrameType | None) -> None:
    if child and child.poll() is None:
        child.terminate()


signal.signal(signal.SIGTERM, stop)
signal.signal(signal.SIGINT, stop)
signal.signal(signal.SIGHUP, restart)
while not stopping:
    t = time.monotonic()
    child = subprocess.Popen(
        [sys.executable, "-u", "-m", "hover_lime.relay", str(state)],
        stdin=subprocess.PIPE,
    )
    assert child.stdin is not None
    child.stdin.write(key)
    child.stdin.close()
    child.wait()
    if not stopping:
        time.sleep(1 if time.monotonic() - t > 10 else 12)
