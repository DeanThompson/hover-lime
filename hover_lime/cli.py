"""Project commands that never open a serial device or grant actuator permissions."""

from __future__ import annotations

import argparse
import asyncio
import getpass
import hashlib
import ipaddress
import json
import os
import platform
import re
import secrets
import sys
import wave
from pathlib import Path

from hover_lime.paths import MODELS, RUN, SONGS, STATE


def pairing(device: str, ip: str, host: str | None = None) -> dict:
    """Generate fresh host-side identifiers. One directory serves one device."""
    addr = ipaddress.IPv4Address(ip)
    if not any(
        addr in ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
    ):
        raise ValueError("Choose the private IPv4 address on the Mac's trusted Wi-Fi")
    if not re.fullmatch(r"(?:[0-9a-f]{2}:){5}[0-9a-f]{2}", device):
        raise ValueError("Expected the board's six colon-separated hex bytes")
    config = dict(
        mode="local",
        local_chat=True,
        discover_tools=True,
        voice="lime",
        sid=3,
        ip=str(addr),
        port=18194,
        device=device,
        slot=secrets.token_hex(16),
        pair=secrets.token_hex(24),
    )
    if host:
        if not re.fullmatch(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?\.local", host):
            raise ValueError("Use the Mac's actual LocalHostName followed by .local")
        config["mdns"] = host
    return config


def write_pairing(folder: Path, config: dict) -> None:
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    if folder.is_symlink() or folder.stat().st_uid != os.getuid() or folder.stat().st_mode & 0o077:
        raise PermissionError("Unsafe runtime directory")
    files = {
        "config.json": json.dumps(config, indent=2) + "\n",
        "expected.sha256": hashlib.sha256(config["device"].encode()).hexdigest() + "\n",
    }
    if any(
        (folder / name).exists() for name in (*files, "original.nvs", "backup.json", "next.json")
    ):
        raise FileExistsError(
            "Existing pairing or backup. Use a separate checkout for another device."
        )
    for name, data in files.items():
        with open(folder / name, "x", opener=lambda p, f: os.open(p, f, 0o600)) as dest:
            dest.write(data)


def doctor() -> None:
    from hover_lime.speech import Opus

    opus = Opus()
    if len(opus.unpack(next(opus.frames(bytes(1920))))) != 1920:
        raise RuntimeError("Opus self-test failed")
    print(
        f"{platform.system()} {platform.machine()} · Python {platform.python_version()} · Opus OK"
    )
    print(f"Catalog: {len(list(SONGS.glob('*.wav')))}/10")
    for label, p in [
        ("MLX worker", STATE / "chat/env/bin/python"),
        ("Model", STATE / "chat/model/config.json"),
        ("Lime voice", MODELS / "voices/lime.wav"),
        ("Pairing", RUN / "config.json"),
        ("Preview", RUN / "preview.key"),
    ]:
        print(label, "present" if p.is_file() else "optional, absent")
    print("Run ./lime demo for a local playback check. No device contacted.")


def demo() -> None:
    """Round-trip the generated song through the actual transport codec."""
    from hover_lime.player import TITLES, Player
    from hover_lime.speech import FRAME, RATE, Opus

    player = Player()
    player.choose("1")
    assert player.index is not None
    f = SONGS / f"{player.index}.wav"
    with wave.open(str(f), "rb") as w:
        raw = w.readframes(w.getnframes())
    codec = Opus(2049)
    decoded = b"".join(codec.unpack(packet) for packet in codec.frames(raw))
    if not any(decoded) or not len(raw) <= len(decoded) < len(raw) + 2 * FRAME:
        raise RuntimeError("Incorrect music transport")
    print(
        f"{TITLES[player.index]} · {len(raw) / (2 * RATE):.2f}s · {len(decoded) // (2 * FRAME)} Opus frames · OK"
    )
    print(f"Backup for a speaker or phone: {f.relative_to(STATE.parent)}")


def main() -> None:
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)
    for name in ("demo", "doctor", "rehearsal", "serve"):
        sub.add_parser(name)
    bridge = sub.add_parser("syfo", help="connect this process to a dedicated Syfo agent")
    bridge.add_argument("--agent-name", default="Syfo", help="spoken name of the selected agent")
    init = sub.add_parser("init", help="create files for one device, without connecting to it")
    init.add_argument("--ip", required=True)
    init.add_argument("--mdns")
    args = parser.parse_args()
    if args.cmd == "init":
        device = getpass.getpass("Hover base MAC (not echoed): ").strip().lower()
        write_pairing(RUN, pairing(device, args.ip, args.mdns))
        print("Saved private local configuration. The board has not been changed.")
    elif args.cmd == "doctor":
        doctor()
    elif args.cmd == "demo":
        demo()
    elif args.cmd == "rehearsal":
        from hover_lime.rehearsal import perform

        asyncio.run(perform())
    else:
        if not (RUN / "config.json").exists():
            parser.error("Run ./lime init first.")
        if json.loads((RUN / "config.json").read_text()).get("mode") != "local":
            parser.error("The public launcher only accepts local mode.")
        from hover_lime import relay

        agent = None
        if args.cmd == "syfo":
            if not sys.stdin.isatty():
                parser.error(
                    "Use an interactive terminal. Never paste credentials into shell commands."
                )
            if not (MODELS / "qwen/config.json").is_file():
                parser.error("Run ./lime models --agent first")
            agent = relay.syfo_mail(
                getpass.getpass("Webhook URL (hidden): ").strip(),
                getpass.getpass("Bearer token (hidden): ").strip(),
                args.agent_name,
            )
        sys.argv = [sys.argv[0], str(RUN)]
        asyncio.run(relay.main(agent=agent))


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
    except (ValueError, OSError) as exc:
        raise SystemExit(str(exc)) from None
