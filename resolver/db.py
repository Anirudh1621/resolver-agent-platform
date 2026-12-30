"""SQLite persistence: cases, conversation, workflow state, audit log, knowledge."""
import json
import sqlite3
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable

from resolver import config, events

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, role TEXT NOT NULL, title TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS cases (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    description TEXT NOT NULL,
    requester_id TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'new',
    classification TEXT NOT NULL DEFAULT '{}',   -- {category, confidence, rationale, evidence, history:[...]}
    facts TEXT NOT NULL DEFAULT '{}',            -- key -> {value, source, at, previous:[...]}
    open_questions TEXT NOT NULL DEFAULT '[]',
    summary TEXT NOT NULL DEFAULT '',
    resolution TEXT NOT NULL DEFAULT '',
    priority TEXT NOT NULL DEFAULT 'unknown',
    duplicate_of INTEGER,
    participants TEXT NOT NULL DEFAULT '[]',
    busy INTEGER NOT NULL DEFAULT 0,
    pending_retry INTEGER NOT NULL DEFAULT 0,
    needs_human INTEGER NOT NULL DEFAULT 0,
    last_error TEXT,
    retry_count INTEGER NOT NULL DEFAULT 0,      -- consecutive failed turns (drives retry back-off)
    next_retry_at TEXT,                          -- when the worker may retry; NULL after a non-retryable error
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    case_id INTEGER NOT NULL,
    author_type TEXT NOT NULL,        -- user | agent | event
    author_id TEXT,
    content TEXT NOT NULL,
    meta TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    case_id INTEGER,
    turn_id TEXT,
    actor_type TEXT NOT NULL,         -- agent | user | system
    actor_id TEXT,
    action TEXT NOT NULL,
    details TEXT NOT NULL DEFAULT '{}',
    ok INTEGER NOT NULL DEFAULT 1,
    latency_ms INTEGER
);
CREATE TABLE IF NOT EXISTS llm_calls (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL, case_id INTEGER, turn_id TEXT, model TEXT,
    prompt_tokens INTEGER, completion_tokens INTEGER, latency_ms INTEGER,
    cost_usd REAL, ok INTEGER NOT NULL, error TEXT
);
CREATE TABLE IF NOT EXISTS fix_attempts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    case_id INTEGER NOT NULL, attempt_no INTEGER NOT NULL,
    hypothesis TEXT NOT NULL, root_cause TEXT NOT NULL,
    edits TEXT NOT NULL, changed_files TEXT NOT NULL, diff TEXT NOT NULL,
    workspace TEXT NOT NULL, base_attempt_id INTEGER,
    test_status TEXT NOT NULL DEFAULT 'not_run', test_output TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS pull_requests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    case_id INTEGER NOT NULL, attempt_id INTEGER NOT NULL,
    title TEXT NOT NULL, description TEXT NOT NULL, diff TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open', reviewer_id TEXT, review_comment TEXT,
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS deployments (       -- saved together with the approval, before the first file is replaced
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    case_id INTEGER NOT NULL, pr_id INTEGER NOT NULL, approval_id INTEGER NOT NULL,
    state TEXT NOT NULL,                       -- copying | recovery_required | deployed | undone
    files TEXT NOT NULL,                       -- the plan: [{path, before, after}] (sandbox.plan_deployment); only the paths once it ended
    error TEXT NOT NULL DEFAULT '',            -- why it did not end normally
    detail TEXT NOT NULL DEFAULT '',           -- for the engineer: what production has now
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS tickets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    case_id INTEGER NOT NULL, kind TEXT NOT NULL,
    title TEXT NOT NULL, description TEXT NOT NULL,
    acceptance_criteria TEXT NOT NULL DEFAULT '[]',
    assignee_role TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'todo',
    blocked_reason TEXT, depends_on TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS prds (
    case_id INTEGER PRIMARY KEY, version INTEGER NOT NULL, sections TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'draft', updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS prd_versions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    case_id INTEGER NOT NULL, version INTEGER NOT NULL, sections TEXT NOT NULL,
    decisions TEXT NOT NULL, change_note TEXT NOT NULL, author TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS decisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    case_id INTEGER NOT NULL, topic TEXT NOT NULL, statement TEXT NOT NULL,
    status TEXT NOT NULL,             -- proposed | agreed | superseded | rejected
    source_user TEXT, agreed_by TEXT, superseded_by INTEGER,
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS conflicts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    case_id INTEGER NOT NULL, decision_id INTEGER NOT NULL,
    existing_statement TEXT NOT NULL, proposed_statement TEXT NOT NULL,
    raised_by TEXT, rationale TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open', resolution TEXT, resolved_by TEXT, resolved_at TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS approvals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    case_id INTEGER NOT NULL, kind TEXT NOT NULL, subject_ref TEXT,
    requested_role TEXT NOT NULL, summary TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending', decided_by TEXT, comment TEXT,
    last_reminded_at TEXT, created_at TEXT NOT NULL, decided_at TEXT
);
CREATE TABLE IF NOT EXISTS notifications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    recipient TEXT NOT NULL,          -- user id, or role:<role>
    case_id INTEGER, message TEXT NOT NULL, read INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS followups (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    case_id INTEGER NOT NULL, due_at TEXT NOT NULL, reason TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending', created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS knowledge (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,               -- policy | doc | past_bug | prd | case_resolution | lesson
    title TEXT NOT NULL, content TEXT NOT NULL, source TEXT NOT NULL,
    authority INTEGER NOT NULL DEFAULT 2,  -- 4 policy, 3 lesson/human, 2 doc, 1 case
    status TEXT NOT NULL DEFAULT 'active', superseded_by TEXT,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS feedback (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    case_id INTEGER NOT NULL, user_id TEXT NOT NULL, target TEXT NOT NULL,
    verdict TEXT NOT NULL, correction TEXT, comment TEXT, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS faults (
    name TEXT PRIMARY KEY, enabled INTEGER NOT NULL DEFAULT 0,
    enabled_at TEXT                   -- faults switch themselves off after FAULT_TTL_MINUTES
);
CREATE TABLE IF NOT EXISTS verifications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    case_id INTEGER NOT NULL, attempt_id INTEGER NOT NULL,
    verifier TEXT NOT NULL,               -- which contract check ran (e.g. dashboard_vs_ledger) or 'none'
    complaint TEXT NOT NULL DEFAULT '{}', -- {path, params}: the production request that showed the problem
    candidate_hash TEXT NOT NULL,         -- fingerprint of the attempt's files when it was verified
    snapshot_hash TEXT NOT NULL,          -- fingerprint of the production data + code it was compared on
    status TEXT NOT NULL,                 -- passed | failed | unsupported | error
    coverage TEXT NOT NULL DEFAULT '{}',  -- what was compared (days, portfolios, checks)
    mismatches TEXT NOT NULL DEFAULT '[]',-- a few expected-vs-actual examples
    summary TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS test_corrections (  -- the agent repaired its own test that could not run (bounded, audited)
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    case_id INTEGER NOT NULL, attempt_id INTEGER NOT NULL,
    path TEXT NOT NULL, reason TEXT NOT NULL,   -- the error that stopped the original version from running
    before TEXT NOT NULL, after TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS duplicate_checks (  -- why a similar open case was not linked (staff only)
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    case_id INTEGER NOT NULL, other_case_id INTEGER NOT NULL, score REAL,
    reason TEXT NOT NULL, decided_by TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS findings (          -- short digests of what tools returned, kept between rounds
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    case_id INTEGER NOT NULL, kind TEXT NOT NULL, key TEXT NOT NULL, text TEXT NOT NULL,
    snapshot_hash TEXT NOT NULL,               -- production data + code it was true for; anything else is outdated
    created_at TEXT NOT NULL, UNIQUE(case_id, kind, key)
);
CREATE TABLE IF NOT EXISTS setup_claims (      -- one process at a time does a setup job; the claim expires if it dies
    name TEXT PRIMARY KEY, owner TEXT NOT NULL, renewed_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS embeddings (
    key TEXT PRIMARY KEY,             -- knowledge id or 'case:<id>'
    model TEXT NOT NULL, content_hash TEXT NOT NULL,
    vector TEXT NOT NULL,             -- JSON array of floats
    created_at TEXT NOT NULL
);
-- Sign-in for registered people. Kept apart from `users`, which many reads select in full: no secret travels with a user row.
CREATE TABLE IF NOT EXISTS accounts (
    user_id TEXT PRIMARY KEY REFERENCES users(id),
    email TEXT NOT NULL UNIQUE,         -- lower-cased
    password_hash TEXT NOT NULL,        -- scrypt, with its own salt and parameters
    disabled INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions (   -- only a hash of the cookie is stored
    token_hash TEXT PRIMARY KEY, user_id TEXT NOT NULL, created_at TEXT NOT NULL, expires_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS password_resets (
    token_hash TEXT PRIMARY KEY, user_id TEXT NOT NULL, expires_at TEXT NOT NULL, used_at TEXT
);

-- Nearly every read is "everything for one case" or "pending work": index those paths.
CREATE INDEX IF NOT EXISTS idx_messages_case ON messages(case_id, id);
CREATE INDEX IF NOT EXISTS idx_audit_case ON audit_log(case_id, id);
CREATE INDEX IF NOT EXISTS idx_audit_action ON audit_log(action);
CREATE INDEX IF NOT EXISTS idx_audit_turn ON audit_log(turn_id);
CREATE INDEX IF NOT EXISTS idx_llm_calls_case ON llm_calls(case_id);
CREATE INDEX IF NOT EXISTS idx_llm_calls_turn ON llm_calls(turn_id);
CREATE INDEX IF NOT EXISTS idx_fix_attempts_case ON fix_attempts(case_id);
CREATE INDEX IF NOT EXISTS idx_pull_requests_case ON pull_requests(case_id);
CREATE INDEX IF NOT EXISTS idx_deployments_case ON deployments(case_id);
CREATE INDEX IF NOT EXISTS idx_deployments_state ON deployments(state);
CREATE INDEX IF NOT EXISTS idx_tickets_case ON tickets(case_id);
CREATE INDEX IF NOT EXISTS idx_approvals_case ON approvals(case_id);
CREATE INDEX IF NOT EXISTS idx_approvals_status ON approvals(status);
CREATE INDEX IF NOT EXISTS idx_notifications_recipient ON notifications(recipient, id);
CREATE INDEX IF NOT EXISTS idx_followups_due ON followups(status, due_at);
CREATE INDEX IF NOT EXISTS idx_decisions_case ON decisions(case_id);
CREATE INDEX IF NOT EXISTS idx_conflicts_case ON conflicts(case_id);
CREATE INDEX IF NOT EXISTS idx_feedback_case ON feedback(case_id);
CREATE INDEX IF NOT EXISTS idx_prd_versions_case ON prd_versions(case_id, version);
CREATE INDEX IF NOT EXISTS idx_test_corrections_case ON test_corrections(case_id);
CREATE INDEX IF NOT EXISTS idx_duplicate_checks_case ON duplicate_checks(case_id);
CREATE INDEX IF NOT EXISTS idx_findings_case ON findings(case_id, id);
CREATE INDEX IF NOT EXISTS idx_verifications_attempt ON verifications(attempt_id, id);
"""

JSON_COLUMNS = {
    "classification", "facts", "open_questions", "participants", "meta", "details", "edits",
    "changed_files", "acceptance_criteria", "depends_on", "sections", "decisions",
    "complaint", "coverage", "mismatches", "policy_refs", "regression", "failure", "diagnostic", "live_check", "files",
}

_local = threading.local()
_lock = threading.RLock()


def now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _connect() -> sqlite3.Connection:
    path = config.settings.db_path
    path.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(path, timeout=30, check_same_thread=False, isolation_level=None)
    c.row_factory = sqlite3.Row
    for wait in (0.05, 0.1, 0.2, 0.4, 0.8, 1.5, 3, 5, None):  # SQLite does not wait by itself while another process switches a new file
        try:
            c.execute("PRAGMA journal_mode=WAL")
            break
        except sqlite3.OperationalError as e:
            if wait is None or "locked" not in str(e):
                raise
            time.sleep(wait)
    c.execute("PRAGMA foreign_keys=OFF")
    return c


def conn() -> sqlite3.Connection:
    """One connection per thread, re-created if the configured DB path changes (tests)."""
    c = getattr(_local, "conn", None)
    path = str(config.settings.db_path)
    if c is None or getattr(_local, "path", None) != path:
        c = _connect()
        _local.conn, _local.path = c, path
    return c


@contextmanager
def tx():
    with _lock:
        c = conn()
        c.execute("BEGIN IMMEDIATE")
        try:
            yield c
            c.execute("COMMIT")
        except BaseException:
            c.execute("ROLLBACK")
            raise


def _decode(row: sqlite3.Row | None) -> dict | None:
    if row is None:
        return None
    d = dict(row)
    for k, v in d.items():
        if k in JSON_COLUMNS and isinstance(v, str):
            try:
                d[k] = json.loads(v)
            except json.JSONDecodeError:
                pass
    return d


def _encode(v: Any) -> Any:
    if isinstance(v, (dict, list)):
        return json.dumps(v, ensure_ascii=False)
    return v


def q(sql: str, params: Iterable = ()) -> list[dict]:
    with _lock:
        return [_decode(r) for r in conn().execute(sql, tuple(params)).fetchall()]


def q1(sql: str, params: Iterable = ()) -> dict | None:
    with _lock:
        return _decode(conn().execute(sql, tuple(params)).fetchone())


def execute(sql: str, params: Iterable = ()) -> int:
    with _lock:
        cur = conn().execute(sql, tuple(_encode(p) for p in params))
        return cur.lastrowid


def execute_count(sql: str, params: Iterable = ()) -> int:
    """Run an UPDATE/DELETE and return how many rows it changed (used for compare-and-set updates)."""
    with _lock:
        return conn().execute(sql, tuple(_encode(p) for p in params)).rowcount


def insert(table: str, row: dict) -> int:
    cols = ", ".join(row)
    marks = ", ".join("?" for _ in row)
    return execute(f"INSERT INTO {table} ({cols}) VALUES ({marks})", list(row.values()))


def update(table: str, key: str, key_value: Any, changes: dict) -> None:
    if not changes:
        return
    sets = ", ".join(f"{k} = ?" for k in changes)
    execute(f"UPDATE {table} SET {sets} WHERE {key} = ?", [*changes.values(), key_value])


# Columns added after the first release. CREATE TABLE IF NOT EXISTS never alters an existing table, so databases
# created by an older version get these with ALTER TABLE on startup (additive only: no data is rewritten).
MIGRATIONS = {
    "cases": {"retry_count": "INTEGER NOT NULL DEFAULT 0", "next_retry_at": "TEXT",
              # requester confirmation (a requester's case stays awaiting_validation until they confirm)
              "confirmed_at": "TEXT", "confirmed_by": "TEXT",
              "is_example": "INTEGER NOT NULL DEFAULT 0"},      # labelled demo fixture, not real work
    "faults": {"enabled_at": "TEXT"},
    # approvals are bound to the exact content that was reviewed; material changes invalidate them
    "approvals": {"subject_hash": "TEXT", "subject_version": "INTEGER",
                  "invalidated_at": "TEXT", "invalidated_reason": "TEXT",
                  # exactly what is approved: setting changes, scope, impact, open questions, missing targets
                  "details": "TEXT NOT NULL DEFAULT '{}'"},
    "decisions": {"evidence_message_id": "INTEGER", "domain": "TEXT NOT NULL DEFAULT 'product'",
                  "policy_refs": "TEXT NOT NULL DEFAULT '[]'",
                  # the words that support the decision, and how it was confirmed: 'app' (the person pressed Confirm),
                  # 'message' (their own message says so) or 'arbitration'; NULL on rows from older versions
                  "quote": "TEXT", "confirmed_via": "TEXT", "confirmation_asked_at": "TEXT"},
    "conflicts": {"domain": "TEXT NOT NULL DEFAULT 'product'", "policy_refs": "TEXT NOT NULL DEFAULT '[]'"},
    "knowledge": {"meta": "TEXT NOT NULL DEFAULT '{}'"},  # front matter (owner, final_authority, controls)
    "llm_calls": {"purpose": "TEXT", "attempts": "INTEGER NOT NULL DEFAULT 1"},                     # 'agent', 'fallback', 'fact_check', ...
    # does the attempt's new test fail on the original code and pass on the candidate? (see tools_fix.run_tests)
    "fix_attempts": {"regression": "TEXT NOT NULL DEFAULT '{}'",
                     "failure": "TEXT NOT NULL DEFAULT '{}'",      # why the last test run failed (integrity.py)
                     "diagnostic": "TEXT NOT NULL DEFAULT '{}'"},  # outcome check for information only, never evidence
    # is the merged repair right on the live service? {status, summary, tries, at, by} (delivery.py); {} = merged by an older version
    "pull_requests": {"live_check": "TEXT NOT NULL DEFAULT '{}'"},
    # is a named difference confirmed? decision: different | not_different | NULL (duplicates.py judges it); confirmed_via: report | staff
    "duplicate_checks": {"needs_confirmation": "INTEGER", "decision": "TEXT", "confirmed_via": "TEXT", "confirmed_by": "TEXT", "confirmed_at": "TEXT",
                         "comment": "TEXT NOT NULL DEFAULT ''"},
    "followups": {"auto": "INTEGER NOT NULL DEFAULT 0"},            # scheduled by the platform, not by the agent
    # 'demo': a seeded persona anyone may pick; 'account': a registered person who signs in (accounts table)
    "users": {"kind": "TEXT NOT NULL DEFAULT 'demo'", "department": "TEXT NOT NULL DEFAULT ''"},
}


def init_db() -> None:
    with _lock:
        c = conn()
        c.executescript(SCHEMA)
        for table, columns in MIGRATIONS.items():
            have = {row[1] for row in c.execute(f"PRAGMA table_info({table})")}
            for column, ddl in columns.items():
                if column not in have:
                    try:
                        c.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")
                    except sqlite3.OperationalError as e:  # another process that started at the same time added it
                        if "duplicate column" not in str(e):
                            raise


# ---------------------------------------------------------------- helpers

def audit(action: str, details: dict | None = None, *, case_id=None, turn_id=None,
          actor_type="system", actor_id=None, ok=True, latency_ms=None) -> None:
    insert("audit_log", {
        "ts": now(), "case_id": case_id, "turn_id": turn_id, "actor_type": actor_type,
        "actor_id": actor_id, "action": action, "details": details or {}, "ok": int(ok),
        "latency_ms": latency_ms,
    })
    events.publish("activity", case_id)


def notify(recipient: str, message: str, case_id=None) -> None:
    insert("notifications", {"recipient": recipient, "case_id": case_id, "message": message, "created_at": now()})
    events.publish("notification", case_id, recipient)


def get_case(case_id: int) -> dict | None:
    return q1("SELECT * FROM cases WHERE id = ?", (case_id,))


def update_case(case_id: int, **changes) -> None:
    status = changes.get("status")
    if status and status not in ("resolved", "closed"):
        # Work on the case goes on, whoever started it: an earlier confirmation no longer stands, and the solution that was
        # published from it is history. The next confirmation is about the next answer, not about this one.
        changes = {"confirmed_at": None, "confirmed_by": None, **({} if status == "awaiting_validation" else {"resolution": ""}), **changes}
        execute("UPDATE knowledge SET status='superseded' WHERE id=? AND kind='case_resolution' AND status='active'", (f"CASE-{case_id}",))
    changes["updated_at"] = now()
    update("cases", "id", case_id, changes)
    events.publish("case", case_id)


def add_message(case_id: int, author_type: str, content: str, author_id=None, meta=None) -> int:
    mid = insert("messages", {"case_id": case_id, "author_type": author_type, "author_id": author_id,
                              "content": content, "meta": meta or {}, "created_at": now()})
    update_case(case_id)
    events.publish("message", case_id)
    return mid


def fault_expires_at(row: dict) -> str | None:
    """When an enabled fault switches itself off (None: no expiry configured or fault is off)."""
    ttl = config.settings.fault_ttl_minutes
    if not row.get("enabled") or not row.get("enabled_at") or ttl <= 0:
        return None
    start = datetime.strptime(row["enabled_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    return (start + timedelta(minutes=ttl)).strftime("%Y-%m-%dT%H:%M:%SZ")


def fault_enabled(name: str) -> bool:
    """Injected faults are for demos: they expire, so one visitor's experiment cannot break a shared deployment."""
    row = q1("SELECT * FROM faults WHERE name = ?", (name,))
    if not row or not row["enabled"]:
        return False
    expires = fault_expires_at(row)
    if expires and now() >= expires:
        if execute_count("UPDATE faults SET enabled=0 WHERE name=? AND enabled=1", (name,)):
            audit("fault.expired", {"name": name, "enabled_at": row["enabled_at"]})
        return False
    return True
