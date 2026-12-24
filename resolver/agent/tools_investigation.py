"""Read-only investigation tools over the 'production' sample service:
database, logs, source code, configuration and HTTP API."""
import re
import sqlite3
import time
from pathlib import Path

from resolver import db, sandbox
from resolver.agent.registry import ToolError, tool

MAX_ROWS = 60


def _prod_db() -> sqlite3.Connection:
    path = sandbox.ensure_prod() / "data" / "collections.db"
    c = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True, timeout=5)
    c.row_factory = sqlite3.Row
    return c


@tool("describe_database", "List the production database tables with their columns and row counts.", {})
def describe_database(ctx):
    with _prod_db() as c:
        out = []
        for (name, sql) in c.execute("SELECT name, sql FROM sqlite_master WHERE type='table' ORDER BY name"):
            n = c.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0]
            out.append(f"-- {name}: {n} rows\n{sql}")
    return "\n\n".join(out)


@tool("query_database", f"""
Run ONE read-only SQL SELECT (SQLite dialect) on the production database (authorised read replica).
Returns at most {MAX_ROWS} rows: aggregate (SUM/COUNT/GROUP BY) instead of pulling raw rows.
Timestamps are ISO-8601 UTC strings; use date(ts, '+5 hours', '+30 minutes') for IST dates.""",
      {"sql": {"type": "string"}}, ["sql"])
def query_database(ctx, sql):
    if db.fault_enabled("tool_timeout"):
        time.sleep(1)
        raise TimeoutError("database did not respond within the timeout (injected fault)")
    stmt = sql.strip().rstrip(";")
    if ";" in stmt:
        raise ToolError("only a single statement is allowed")
    if not re.match(r"(?is)^\s*(select|with)\b", stmt):
        raise ToolError("only SELECT / WITH queries are allowed (read-only access)")
    started = time.monotonic()
    with _prod_db() as c:
        c.set_progress_handler(lambda: 1 if time.monotonic() - started > 3 else 0, 10000)
        try:
            cur = c.execute(stmt)
        except sqlite3.Error as e:
            raise ToolError(f"SQL error: {e}")
        cols = [d[0] for d in cur.description or []]
        rows = cur.fetchmany(MAX_ROWS + 1)
    more = len(rows) > MAX_ROWS
    lines = [" | ".join(cols)] + [" | ".join("" if v is None else str(v) for v in r) for r in rows[:MAX_ROWS]]
    if more:
        lines.append(f"... more rows omitted (limit {MAX_ROWS}); aggregate or add LIMIT/WHERE")
    return "\n".join(lines) if rows else " | ".join(cols) + "\n(0 rows)"


@tool("read_logs", """
Search the production application log. Filters: regex 'pattern' (case-insensitive), 'level'
(INFO/WARN/ERROR), and ISO time bounds 'since'/'until' (UTC, prefix match ok e.g. '2026-12-05').
Returns the total match count and the most recent 'limit' matching lines.""",
      {"pattern": {"type": "string"}, "level": {"type": "string", "enum": ["INFO", "WARN", "ERROR"]},
       "since": {"type": "string"}, "until": {"type": "string"}, "limit": {"type": "integer"}})
def read_logs(ctx, pattern=None, level=None, since=None, until=None, limit=40):
    path = sandbox.ensure_prod() / "logs" / "app.log"
    lines = path.read_text(encoding="utf-8").splitlines()
    try:
        rx = re.compile(pattern, re.I) if pattern else None
    except re.error:
        rx = re.compile(re.escape(pattern), re.I)
    out = []
    for ln in lines:
        ts = ln[:20]
        if since and ts < since:
            continue
        if until and ts[: len(until)] > until:
            continue
        if level and f" {level}" not in ln[20:27]:
            continue
        if rx and not rx.search(ln):
            continue
        out.append(ln)
    limit = max(1, min(int(limit or 40), 120))
    head = f"{len(out)} matching lines (of {len(lines)} total); showing last {min(limit, len(out))}:"
    return head + "\n" + "\n".join(out[-limit:])


@tool("list_source_files", "List the sample service's source, test and configuration files.", {})
def list_source_files(ctx):
    return sandbox.source_files()


@tool("read_source_file", "Read a source/config/test file of the service with line numbers (paths from list_source_files).",
      {"path": {"type": "string"}, "start_line": {"type": "integer"}, "end_line": {"type": "integer"}}, ["path"])
def read_source_file(ctx, path, start_line=1, end_line=400):
    try:
        p = sandbox.safe_path(sandbox.ensure_prod(), path)
    except ValueError as e:
        raise ToolError(str(e))
    if not p.is_file():
        raise ToolError(f"file not found: {path}")
    lines = p.read_text(encoding="utf-8").splitlines()
    start = max(1, int(start_line or 1))
    end = min(len(lines), int(end_line or 400))
    return "\n".join(f"{i:4d}  {lines[i - 1]}" for i in range(start, end + 1)) or "(empty file)"


@tool("search_code", "Regex search across the service's source, tests and config. Returns file:line matches.",
      {"pattern": {"type": "string"}}, ["pattern"])
def search_code(ctx, pattern):
    root = sandbox.ensure_prod()
    try:
        rx = re.compile(pattern, re.I)
    except re.error:
        rx = re.compile(re.escape(pattern), re.I)
    hits = []
    for rel in sandbox.source_files(root):
        for i, ln in enumerate((root / rel).read_text(encoding="utf-8").splitlines(), 1):
            if rx.search(ln):
                hits.append(f"{rel}:{i}: {ln.strip()}")
    return "\n".join(hits[:80]) or "no matches"


@tool("call_service_api", """
Call the production service HTTP API (GET only; authorised, read-only) to reproduce behaviour as users see it.
Endpoints: /dashboard/summary?date=YYYY-MM-DD[&portfolio=PL|BNPL|CC], /dialer/can_call?loan_id=L-1001[&at=ISO-UTC],
/reports/export?start=YYYY-MM-DD&end=YYYY-MM-DD&role=<role>, /health
Pass attempt_id to send the same request to a fix attempt's code instead (on a private copy of the production
data; nothing is deployed): use it to check that your fix produces the source-of-truth result, not just green tests.""",
      {"path": {"type": "string"}, "params": {"type": "object"},
       "attempt_id": {"type": "integer", "description": "optional: run against this fix attempt's code"}}, ["path"])
def call_service_api(ctx, path, params=None, attempt_id=None):
    from urllib.parse import parse_qsl, urlsplit

    # Accept both styles: path="/x?date=..." and path="/x" + params={...}
    parts = urlsplit(path)
    merged = dict(parse_qsl(parts.query))
    merged.update({k: str(v) for k, v in (params or {}).items()})
    if attempt_id is not None:
        a = db.q1("SELECT * FROM fix_attempts WHERE id=? AND case_id=?", (attempt_id, ctx.case_id))
        if not a:
            raise ToolError(f"fix attempt {attempt_id} not found for this case")
        try:
            out = sandbox.preview_api(Path(a["workspace"]), parts.path, merged)
        except sandbox.PreviewError as e:
            raise ToolError(str(e))
        return {**out, "ran_against": f"fix attempt #{a['attempt_no']} (not deployed; private copy of production data)"}
    client = sandbox.service_client()
    r = client.get(parts.path, params=merged)
    try:
        body = r.json()
    except ValueError:
        body = r.text[:2000]
    return {"status_code": r.status_code, "body": body}
