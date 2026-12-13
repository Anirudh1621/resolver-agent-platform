import json
import sqlite3
import sys
from pathlib import Path

import pytest

SERVICE_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SERVICE_ROOT))

from collections_app.db import init_schema  # noqa: E402


@pytest.fixture
def conn():
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    init_schema(c)
    c.executemany("INSERT INTO borrowers VALUES (?,?,?,?,?,?)", [
        ("B-1", "Asha", "+91-900", "MH", 0, 1),
        ("B-2", "Ravi", "+91-901", "KA", 1, 1),
    ])
    c.executemany("INSERT INTO loans VALUES (?,?,?,?,?)", [
        ("L-1", "B-1", "PL", 10000, 15),
        ("L-2", "B-2", "BNPL", 5000, 40),
    ])
    yield c
    c.close()


@pytest.fixture
def settings():
    with open(SERVICE_ROOT / "config" / "settings.json", encoding="utf-8") as f:
        return json.load(f)
