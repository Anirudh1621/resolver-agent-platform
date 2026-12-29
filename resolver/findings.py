"""Case memory: short digests of what the tools returned, kept between rounds.

Within a round the model sees every tool result. Between rounds it used to lose them, so it measured the same things
again (or forgot it had measured them). Now each useful result leaves one short line, shown in the next case file.

  * Bounded: at most MAX_PER_CASE lines of at most MAX_CHARS characters; the oldest go first.
  * Never raw output: single values, small aggregates and counts. Results with borrower names or phone numbers, and
    lists of records, are reduced to their size.
  * Outdated findings disappear: each one carries a fingerprint of the production data and code it was true for.
"""
import json
import re

from resolver import db, verification

MAX_PER_CASE = 16
MAX_CHARS = 320
MAX_COMPARISON_CHARS = 1800
_PHONE = re.compile(r"(?<![\d:.\-])\+?\d[\d\s-]{8,14}\d(?![\d:.\-])")
_PERSONAL = re.compile(r"\b(name|phone|mobile|email|address|borrower_name)\b", re.I)


def _mask(text: str) -> str:
    return _PHONE.sub(lambda m: "[number hidden]" if len(re.sub(r"\D", "", m.group())) >= 10 else m.group(), text)


def _query(args: dict, result: str) -> tuple[str, str] | None:
    sql = " ".join(str(args.get("sql", "")).split())
    lines = re.findall(r"[^\n]+", result)  # the tools end lines with "\n" only; a value may hold U+2028 or a form feed
    rows = [ln for ln in lines[1:] if ln.strip() and not ln.startswith("...")]
    if not lines or _PERSONAL.search(lines[0]) or "*" in lines[0]:
        return sql, f"{sql[:180]} -> {len(rows)} row(s) (personal data not kept)"
    if len(rows) > 4:
        return sql, f"{sql[:200]} -> {len(rows)} rows, first: {rows[0][:80]}"
    return sql, f"{sql[:200]} -> {lines[0][:80]}: {' ; '.join(rows)[:120]}"


def _api(args: dict, result: str) -> tuple[str, str] | None:
    if args.get("attempt_id") is not None:
        return None  # a candidate's answer: the attempt's own record covers it
    try:
        data = json.loads(result)
    except ValueError:
        return None
    request = str(args.get("path", "")) + (f" {json.dumps(args['params'], sort_keys=True)}" if args.get("params") else "")
    body = data.get("body")
    shown = json.dumps(body)[:180] if isinstance(body, dict) and not _PERSONAL.search(json.dumps(body)) else \
        f"{len(body) if isinstance(body, (list, str)) else 'some'} items or characters (content not kept)"
    return request, f"GET {request} -> HTTP {data.get('status_code')}: {shown}"


def _logs(args: dict, result: str) -> tuple[str, str] | None:
    key = json.dumps({k: v for k, v in args.items() if k != "limit"}, sort_keys=True)
    lines = re.findall(r"[^\n]+", result)  # the tools end lines with "\n" only; a value may hold U+2028 or a form feed
    return key, f"logs {key} -> {lines[0][:90]}" + (f" last: {lines[-1][:140]}" if len(lines) > 1 else "")


_DIGESTS = {"query_database": _query, "call_service_api": _api, "read_logs": _logs}


def remember(case_id: int, tool: str, args: dict, result: str) -> None:
    digest = _DIGESTS.get(tool)
    made = digest(args or {}, result) if digest else None
    if made:
        store(case_id, tool, made[0], _mask(made[1])[:MAX_CHARS])


def store(case_id: int, kind: str, key: str, text: str) -> None:
    db.execute("INSERT INTO findings (case_id, kind, key, text, snapshot_hash, created_at) VALUES (?,?,?,?,?,?) "
               "ON CONFLICT(case_id, kind, key) DO UPDATE SET text=excluded.text, snapshot_hash=excluded.snapshot_hash, "
               "created_at=excluded.created_at", (case_id, kind, key[:400], text, verification.snapshot_hash(), db.now()))
    # The whole-period comparison and the "no data for this day" notes are kept: the reply check relies on them.
    db.execute("DELETE FROM findings WHERE case_id=? AND kind NOT IN ('comparison', 'no_data') AND id NOT IN (SELECT id FROM "
               "findings WHERE case_id=? AND kind NOT IN ('comparison', 'no_data') ORDER BY id DESC LIMIT ?)",
               (case_id, case_id, MAX_PER_CASE))


def has(case_id: int, kind: str, key: str) -> bool:
    return bool(db.q1("SELECT 1 FROM findings WHERE case_id=? AND kind=? AND key=? AND snapshot_hash=?",
                      (case_id, kind, key[:400], verification.snapshot_hash())))


def current(case_id: int) -> list[dict]:
    """Findings that are still true: production data and code have not changed since."""
    rows = db.q("SELECT * FROM findings WHERE case_id=? ORDER BY id", (case_id,))
    if not rows:
        return []
    now = verification.snapshot_hash()
    return [r for r in rows if r["snapshot_hash"] == now]
