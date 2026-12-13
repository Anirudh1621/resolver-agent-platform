import os
import sqlite3
from pathlib import Path

SERVICE_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB = SERVICE_ROOT / "data" / "collections.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS borrowers (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    phone TEXT NOT NULL,
    state TEXT NOT NULL,
    dnd INTEGER NOT NULL DEFAULT 0,
    whatsapp_opt_in INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS loans (
    id TEXT PRIMARY KEY,
    borrower_id TEXT NOT NULL REFERENCES borrowers(id),
    portfolio TEXT NOT NULL,            -- PL | BNPL | CC
    amount_due REAL NOT NULL,
    dpd INTEGER NOT NULL                -- days past due
);
CREATE TABLE IF NOT EXISTS payments (
    id TEXT PRIMARY KEY,
    loan_id TEXT NOT NULL REFERENCES loans(id),
    amount REAL NOT NULL,
    paid_at TEXT NOT NULL,              -- ISO-8601 UTC, e.g. 2026-12-01T19:10:00Z
    status TEXT NOT NULL,               -- SUCCESS | REVERSED | BOUNCED (added in migration 0007)
    channel TEXT NOT NULL               -- UPI | NACH | CASH | PAYMENT_LINK
);
CREATE TABLE IF NOT EXISTS finance_ledger (
    business_date TEXT NOT NULL,        -- IST calendar day
    portfolio TEXT NOT NULL,
    settled_amount REAL NOT NULL,
    txn_count INTEGER NOT NULL,
    PRIMARY KEY (business_date, portfolio)
);
CREATE TABLE IF NOT EXISTS agents (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    team TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS call_attempts (
    id TEXT PRIMARY KEY,
    agent_id TEXT NOT NULL REFERENCES agents(id),
    loan_id TEXT NOT NULL REFERENCES loans(id),
    attempted_at TEXT NOT NULL,         -- ISO-8601 UTC
    outcome TEXT NOT NULL,              -- CONNECTED | NO_ANSWER | BUSY | SWITCHED_OFF | WRONG_NUMBER | PTP | BLOCKED
    talk_seconds INTEGER NOT NULL,
    wrap_up_seconds INTEGER NOT NULL,
    blocked_reason TEXT
);
CREATE TABLE IF NOT EXISTS agent_sessions (
    agent_id TEXT NOT NULL REFERENCES agents(id),
    work_date TEXT NOT NULL,
    login_minutes INTEGER NOT NULL,
    talk_minutes INTEGER NOT NULL,
    wrap_minutes INTEGER NOT NULL,
    idle_minutes INTEGER NOT NULL,
    PRIMARY KEY (agent_id, work_date)
);
CREATE TABLE IF NOT EXISTS whatsapp_messages (
    id TEXT PRIMARY KEY,
    borrower_id TEXT NOT NULL REFERENCES borrowers(id),
    template TEXT NOT NULL,
    status TEXT NOT NULL,               -- DELIVERED | READ | FAILED
    error_code TEXT,
    error_message TEXT,
    sent_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS schema_migrations (
    version TEXT PRIMARY KEY,
    description TEXT NOT NULL,
    applied_at TEXT NOT NULL
);
"""


def connect(path: str | os.PathLike | None = None, readonly: bool = False) -> sqlite3.Connection:
    db_path = Path(path or os.environ.get("COLLECTIONS_DB", DEFAULT_DB))
    if readonly:
        conn = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True)
    else:
        conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    return conn


def init_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
