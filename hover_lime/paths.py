"""One predictable runtime tree for source checkouts and the local viewer."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STATE = ROOT / ".local"
RUN = STATE / "run"
SONGS = STATE / "songs"
MODELS = STATE / "models"
