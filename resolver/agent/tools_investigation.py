"""Read-only investigation tools over the 'production' sample service:
database, logs, source code, configuration and HTTP API."""
import json
import re
import sqlite3
import time
from pathlib import Path

from resolver import config, db, findings, sandbox, verification
from resolver.agent.registry import MAX_NOTE_CHARS, ToolError, tool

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


def _schema_hint(c: sqlite3.Connection, stmt: str) -> str:
    """The real names, for the tables the query mentions (or all tables when none matches)."""
    tables = {n: [r[1] for r in c.execute(f"PRAGMA table_info({n})")]
              for (n,) in c.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name").fetchall()}
    used = {n: cols for n, cols in tables.items() if re.search(rf"\b{re.escape(n)}\b", stmt, re.I)}
    shown = "; ".join(f"{n}({', '.join(cols)})" for n, cols in (used or tables).items())
    return f"Real columns: {shown}." + (f" Other tables: {', '.join(sorted(set(tables) - set(used)))}." if used else "")


@tool("query_database", f"""
Run ONE read-only SQL SELECT (SQLite dialect) on the production database (authorised read replica).
Returns at most {MAX_ROWS} rows: aggregate (SUM/COUNT/GROUP BY) instead of pulling raw rows.
Timestamps are ISO-8601 UTC strings; use date(ts, '+5 hours', '+30 minutes') for IST dates.""",
      {"sql": {"type": "string"}}, ["sql"])
def query_database(ctx, sql):
    if db.fault_enabled("tool_timeout"):
        time.sleep(1)
        raise TimeoutError("database did not respond within the timeout")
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
            raise ToolError(f"SQL error: {e}. {_schema_hint(c, stmt)}")
        cols = [d[0] for d in cur.description or []]
        rows = cur.fetchmany(MAX_ROWS + 1)
    more = len(rows) > MAX_ROWS
    lines = [" | ".join(cols)] + [" | ".join("" if v is None else str(v) for v in r) for r in rows[:MAX_ROWS]]
    if more:
        lines.append(f"... more rows omitted (limit {MAX_ROWS}); aggregate or add LIMIT/WHERE")
    if not rows:
        return " | ".join(cols) + "\n(0 rows)\n" + _NOTHING_MATCHED
    if len(rows) == 1 and _AGGREGATE.search(stmt) and all(v is None or v == 0 for v in rows[0]):
        lines.append("(every value is 0 or empty: COUNT gives 0 and SUM gives empty when no record matches. "
                     + _NOTHING_MATCHED + ")")
    return "\n".join(lines)


# An empty answer is a fact about the question as much as about the data: a live run read zeros for a day after the data
# ended as a dashboard fault. These notes say what an empty answer does and does not show; a real zero is still reported.
_AGGREGATE = re.compile(r"\b(?:count|sum|total|avg|min|max)\s*\(", re.I)
_NOTHING_MATCHED = ("No record matched these conditions. That alone does not show a fault: check that the dates and filters "
                    "are inside the data (for example MIN and MAX of the date column).")


@tool("read_logs", """
Search the production application log. Filters: regex 'pattern' (case-insensitive), 'level'
(INFO/WARN/ERROR), and ISO time bounds 'since'/'until' (UTC, prefix match ok e.g. '2026-12-05').
Returns the total match count and the most recent 'limit' matching lines.""",
      {"pattern": {"type": "string"}, "level": {"type": "string", "enum": ["INFO", "WARN", "ERROR"]},
       "since": {"type": "string"}, "until": {"type": "string"}, "limit": {"type": "integer"}})
def read_logs(ctx, pattern=None, level=None, since=None, until=None, limit=40):
    path = sandbox.ensure_prod() / "logs" / "app.log"
    lines = sandbox.text_lines(path.read_text(encoding="utf-8"))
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
    asked = min(max(1, min(int(limit or 40), 120)), len(out))
    shown = out[len(out) - asked:]
    room = config.settings.tool_result_max_chars - MAX_NOTE_CHARS - 200  # for the line above them
    while len(shown) > 1 and len("\n".join(shown)) > room:
        del shown[0]  # the newest lines are the ones that were asked for
    head = f"{len(out)} matching lines (of {len(lines)} total); showing last {len(shown)}:"
    if len(shown) < asked:
        head += f" ({asked - len(shown)} older ones left out for length: use since/until or a pattern to see them)"
    if not out and lines:
        head += (f"\nNothing matched. The log covers {lines[0][:20].strip()} to {lines[-1][:20].strip()} (UTC)"
                 + ("; your dates are outside it" if (since and since > lines[-1][:20]) or (until and until < lines[0][:len(until)])
                    else "") + ". An empty result is not evidence that nothing happened.")
    return head + "\n" + "\n".join(shown)


def _root(ctx, attempt_id) -> Path:
    """Production code, or a fix attempt's workspace when attempt_id is given (read-only either way)."""
    if attempt_id is None:
        return sandbox.ensure_prod()
    a = db.q1("SELECT workspace FROM fix_attempts WHERE id=? AND case_id=?", (attempt_id, ctx.case_id))
    if not a or not Path(a["workspace"]).is_dir():
        raise ToolError(f"fix attempt {attempt_id} not found for this case")
    return Path(a["workspace"])


def _own_attempts(case_id: int) -> list[dict]:
    """This case's own attempts whose files still exist, the newest first."""
    return [a for a in db.q("SELECT id, attempt_no, workspace FROM fix_attempts WHERE case_id=? ORDER BY id DESC", (case_id,))
            if Path(a["workspace"]).is_dir()]


@tool("list_source_files", "List the sample service's source, test and configuration files (or a fix attempt's, with attempt_id).",
      {"attempt_id": {"type": "integer"}})
def list_source_files(ctx, attempt_id=None):
    return sandbox.source_files(_root(ctx, attempt_id))


@tool("read_source_file", """Read a source/config/test file of the service with line numbers (paths from list_source_files).
For a partial line, keep start_line and pass the suggested start_column (1-based) until complete.
Then continue with the suggested start_line. Keep path, attempt_id and end_line unchanged.
Pass attempt_id to read the file as it is in that fix attempt's workspace (e.g. to debug your own test).""",
      {"path": {"type": "string"}, "start_line": {"type": "integer"}, "end_line": {"type": "integer"},
       "attempt_id": {"type": "integer"}, "start_column": {"type": "integer"}}, ["path"])
def read_source_file(ctx, path, start_line=1, end_line=None, attempt_id=None, start_column=None):
    try:
        p = sandbox.safe_path(_root(ctx, attempt_id), path)
    except ValueError as e:
        raise ToolError(str(e))
    if not p.is_file():
        found = [a for a in _own_attempts(ctx.case_id) if attempt_id is None and sandbox.safe_path(Path(a["workspace"]), path).is_file()]
        raise ToolError(f"file not found: {path}" + (f" in production. It exists in your attempt #{found[0]['attempt_no']}: pass "
                                                     f"attempt_id={found[0]['id']}" if found else ""))
    lines = sandbox.text_lines(p.read_text(encoding="utf-8"))
    if not lines:
        return "(empty file)"
    start = max(1, int(start_line or 1))
    end = min(len(lines), int(end_line or len(lines)))
    if start > end:
        raise ToolError(f"nothing to show from line {start} to {end_line or 'the end'}: {path} has {len(lines)} lines")
    room = config.settings.tool_result_max_chars - MAX_NOTE_CHARS
    if start_column is not None:
        line = lines[start - 1]
        if not 1 <= start_column <= max(1, len(line)):
            raise ToolError(f"start_column outside line {start} ({len(line)} characters)")
        header = f"[line {start} from column {start_column}"
        done = header + (f", next start_line={start + 1}" if start < end else "") + "]\n"
        offset = start_column - 1
        if len(done) + len(line) - offset <= room:
            return done + line[offset:]
        # Reserve enough digits even if the next column crosses a power of ten.
        prefix = header + f", continue start_line={start}, start_column="
        size = room - len(prefix) - len(str(len(line))) - 2
        if size < 1:
            raise ToolError("response limit too small for a source column")
        return f"{prefix}{start_column + size}]\n" + line[offset:offset + size]

    # Keep a bounded page of numbered lines, even when the file has thousands.
    shown, used = [], 0
    for i in range(start, end + 1):
        line = f"{i:4d}  {lines[i - 1]}"
        if used + len(line) > room:
            break
        shown.append(line)
        used += len(line) + 1
    else:
        return "\n".join(shown)

    def footer(last):
        return f"\n[lines {start}-{last} of {len(lines)} shown" + (
            f": go on with start_line={last + 1}]" if last < end else "]")

    while shown:
        note = footer(start + len(shown) - 1)
        if used - 1 + len(note) <= room:
            return "\n".join(shown) + note
        used -= len(shown.pop()) + 1

    text = lines[start - 1]
    label = f"{start:4d}  "
    suffix = f"\n[resume start_line={start}, start_column={len(text)}]" + footer(start)
    size = room - len(label) - len(f" [... {len(text)} characters left out ...]") - len(suffix)
    if size < 1:
        raise ToolError("response limit too small for a source preview, request start_column=1")
    return (f"{label}{text[:size]} [... {len(text) - size} characters left out ...]"
            f"\n[resume start_line={start}, start_column={size + 1}]" + footer(start))


@tool("search_code", """Regex search across the service's source, tests and config. Returns file:line matches. It searches production; pass
attempt_id to search one of this case's fix attempts, for example for a test that failed there.""",
      {"pattern": {"type": "string"}, "attempt_id": {"type": "integer"}}, ["pattern"])
def search_code(ctx, pattern, attempt_id=None):
    root = _root(ctx, attempt_id)
    try:
        rx = re.compile(pattern, re.I)
    except re.error:
        rx = re.compile(re.escape(pattern), re.I)
    room = config.settings.tool_result_max_chars - MAX_NOTE_CHARS
    hits, total, used = [], 0, 0
    for rel in sandbox.source_files(root):
        for i, ln in enumerate(sandbox.text_lines((root / rel).read_text(encoding="utf-8")), 1):
            match = rx.search(ln)
            if not match:
                continue
            total += 1
            if total > 80 or total != len(hits) + 1:
                continue  # count remaining matches without storing their text
            label = f"{rel}:{i}: "
            hit = label + ln.strip()
            if len(hit) > min(500, room - 60):
                # Keep the first match in view even on a long generated line.
                label += f"column {match.start() + 1} "
                width = min(420, room - len(label) - 66)
                if width < 1:
                    continue
                left = max(0, match.start() - min(50, width // 4))
                right = left + width
                hit = label + ("..." if left else "") + ln[left:right] + ("..." if right < len(ln) else "")
            if used + len(hit) <= room:
                hits.append(hit)
                used += len(hit) + 1
    if not total:
        for a in _own_attempts(ctx.case_id) if attempt_id is None else ():  # say where it is instead of "nowhere"
            own = Path(a["workspace"])
            if n := sum(bool(rx.search(ln)) for rel in sandbox.source_files(own) for ln in sandbox.text_lines((own / rel).read_text(encoding="utf-8"))):
                return f"no matches in production. Your attempt #{a['attempt_no']} has {n}: search again with attempt_id={a['id']}"
        return "no matches"
    while hits and total > len(hits):
        note = f"{total - len(hits)} more matches left out: use a narrower pattern"
        if used + len(note) <= room:
            return "\n".join(hits + [note])
        used -= len(hits.pop()) + 1
    return "\n".join(hits) or f"{total} matches found, response limit too small for a preview"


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
            raise ToolError(f"fix attempt #{a['attempt_no']}: {e}")
        out = {**out, "ran_against": f"fix attempt #{a['attempt_no']} (not deployed; private copy of production data)"}
        if note := _coverage_note(parts.path, merged):
            out["data_coverage"] = note
        return out
    try:
        out = sandbox.service_get(parts.path, merged)
    except sandbox.PreviewTimeout as e:
        raise ToolError(f"the production service: {e}")
    except sandbox.PreviewError as e:
        raise ToolError(f"the production service failed on this request: {e}")
    key = parts.path.rstrip("/") or "/"
    if out.get("status_code") == 200 and verification.PROFILES.get(key) and not findings.has(ctx.case_id, "comparison", key):
        # Once per case: how the unchanged service compares with the independent record on ALL the data, not only here.
        note = verification.profile(key)
        if note:
            findings.store(ctx.case_id, "comparison", key, note[:findings.MAX_COMPARISON_CHARS])
            out["whole_period_comparison"] = note
    if note := _coverage_note(parts.path, merged):
        out["data_coverage"] = note
        findings.store(ctx.case_id, "no_data", json.dumps(merged, sort_keys=True), note)   # read by the reply check too
    return out


def _coverage_note(path: str, params: dict) -> str | None:
    """For an endpoint the platform has a reference for: say when the request asks about days or a portfolio that the data
    has no records for. Then a zero answer means "no data", not "wrong figure". None when the request is inside the data."""
    if not verification.PROFILES.get(path.rstrip("/") or "/"):
        return None
    try:
        days, portfolios = verification.data_coverage()
    except (sqlite3.Error, OSError):
        return None
    if not days:
        return None
    missing = [v for v in params.values() if re.fullmatch(r"\d{4}-\d\d-\d\d", v) and v not in days]
    asked = params.get("portfolio")
    gaps = ([f"no payment or ledger records exist for {', '.join(missing)} (the data covers {days[0]} to {days[-1]})"] if missing else []) \
        + ([f"no loans are in portfolio '{asked}' (portfolios: {', '.join(portfolios)})"]
           if asked and asked.upper() not in {p.upper() for p in portfolios} else [])
    if not gaps:
        return None
    return ("Data coverage: " + "; ".join(gaps) + ". A zero or empty answer here shows that there is no data, not that the "
            "service is wrong. Check which day the requester meant (ask them if they did not say) and use days inside the data.")


# Where evidence for a bug can come from. A run that never opened the logs missed the nightly reconciliation lines
# that listed every mismatching day, so the case file shows which sources are still unchecked.
EVIDENCE_SOURCES = {
    "production API (call_service_api)": lambda a: a["action"] == "tool.call_service_api" and a["args"].get("attempt_id") is None,
    "database (query_database)": lambda a: a["action"] in ("tool.query_database", "tool.describe_database"),
    "logs (read_logs)": lambda a: a["action"] == "tool.read_logs",
    "source code (read_source_file, search_code)": lambda a: a["action"] == "tool.search_code" or (
        a["action"] == "tool.read_source_file" and not str(a["args"].get("path", "")).startswith("config")),
    "configuration (config/settings.json)": lambda a: a["action"] == "tool.read_source_file" and str(
        a["args"].get("path", "")).startswith("config"),
    "knowledge (search_knowledge)": lambda a: a["action"] == "tool.search_knowledge",
}


def evidence_coverage(case_id: int) -> dict[str, bool]:
    rows = [{"action": r["action"], "args": (r["details"] or {}).get("args") or {}}
            for r in db.q("SELECT action, details FROM audit_log WHERE case_id=? AND ok=1 AND action LIKE 'tool.%'",
                          (case_id,))]
    return {name: any(test(r) for r in rows) for name, test in EVIDENCE_SOURCES.items()}
