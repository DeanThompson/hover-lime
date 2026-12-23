"""Create the login-session-only job in the private task folder, not ~/Library."""

import os
import plistlib
import subprocess
import sys
from pathlib import Path

d = Path(sys.argv[1]).resolve()
run = d / "run"
os.umask(0o077)
if run.stat().st_uid != os.getuid() or run.stat().st_mode & 0o077:
    raise SystemExit("private state needed")
label = "org.hoverlime.relay"
target = f"gui/{os.getuid()}"
if (
    subprocess.run(
        ["launchctl", "print", target + "/" + label], capture_output=True, check=False
    ).returncode
    == 0
):
    raise SystemExit("already running")
assert (run / "config.json").exists()
pipe = run / "start.fifo"
if pipe.exists():
    raise SystemExit("existing start in progress")
os.mkfifo(pipe, 0o600)
doc = {
    "Label": label,
    "RunAtLoad": True,
    "KeepAlive": False,
    "ProcessType": "Interactive",
    "WorkingDirectory": str(run),
    "ProgramArguments": [
        sys.executable,
        "-u",
        str(Path(__file__).resolve().with_name("supervise.py")),
        str(run),
    ],
    "StandardOutPath": str(run / "status.log"),
    "StandardErrorPath": str(run / "error.log"),
    "EnvironmentVariables": {
        "HF_HOME": str(d / "hf"),
        "HF_HUB_OFFLINE": "1",
        "TOKENIZERS_PARALLELISM": "false",
        "PYTHONPATH": str(Path(__file__).resolve().parents[1]),
        "PATH": "/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin",
    },
}
path = run / "session.plist"
path.write_bytes(plistlib.dumps(doc))
subprocess.run(["launchctl", "bootstrap", target, str(path)], check=True)
