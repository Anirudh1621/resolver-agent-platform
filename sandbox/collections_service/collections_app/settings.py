import json
import os
from pathlib import Path

DEFAULT_SETTINGS = Path(__file__).resolve().parent.parent / "config" / "settings.json"


def load_settings(path: str | os.PathLike | None = None) -> dict:
    with open(path or os.environ.get("COLLECTIONS_SETTINGS", DEFAULT_SETTINGS), encoding="utf-8") as f:
        return json.load(f)
