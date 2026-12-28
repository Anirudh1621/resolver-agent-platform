"""Observability: cost, latency, quality and outcome signals computed from the LLM call log and the audit log.

Everything here is derived from recorded events; nothing is estimated or sampled. Every function takes an
optional list of case ids so callers can scope the numbers to what a user is allowed to see.
"""
import statistics
from datetime import datetime, timedelta, timezone

from resolver import db

# "Open" = not finished. Escalated cases are open: engineering still owns them. The UI uses the same grouping.
OPEN_STATUSES = ("new", "gathering_info", "investigating", "fixing", "awaiting_review", "deployed", "awaiting_approval",
                 "in_progress", "awaiting_validation", "reopened", "escalated")
# Waiting on a person rather than on the agent (a review, an approval, a requester's confirmation, engineering).
WAITING_STATUSES = ("awaiting_review", "awaiting_approval", "awaiting_validation", "escalated")
FINISHED = ("resolved", "duplicate", "closed")


def _pct(values: list[int], p: float) -> int:
    if not values:
        return 0
    values = sorted(values)
    return values[min(len(values) - 1, int(round(p * (len(values) - 1))))]


def _scope(case_ids: list[int] | None, column: str = "case_id") -> tuple[str, tuple]:
    if case_ids is None:
        return "", ()
    if not case_ids:
        return "WHERE 0", ()
    return f"WHERE {column} IN ({','.join('?' * len(case_ids))})", tuple(case_ids)


def _without_examples(case_ids: list[int] | None) -> list[int] | None:
    """Agent statistics leave out the seeded example cases: the setup script worked them, not the model."""
    if not db.q1("SELECT 1 AS x FROM cases WHERE is_example=1 LIMIT 1"):
        return case_ids
    if case_ids is None:
        return [r["id"] for r in db.q("SELECT id FROM cases WHERE COALESCE(is_example, 0)=0")]
    examples = {r["id"] for r in db.q("SELECT id FROM cases WHERE is_example=1")}
    return [i for i in case_ids if i not in examples]


def _ts(s: str | None) -> datetime | None:
    if not s:
        return None
    return datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def compute(case_id: int | None = None, case_ids: list[int] | None = None) -> dict:
    if case_id is not None:
        case_ids = [case_id]
    else:
        case_ids = _without_examples(case_ids)
    where, params = _scope(case_ids)
    calls = db.q(f"SELECT * FROM llm_calls {where}", params)
    ok_calls = [c for c in calls if c["ok"]]
    lat = [c["latency_ms"] or 0 for c in ok_calls]
    audit = db.q(f"SELECT action, ok, latency_ms, turn_id FROM audit_log {where}", params)
    tools = [a for a in audit if a["action"].startswith("tool.")]
    turns = [a for a in audit if a["action"] == "turn.end"]
    tool_counts: dict[str, int] = {}
    for t in tools:
        tool_counts[t["action"][5:]] = tool_counts.get(t["action"][5:], 0) + 1
    fb = db.q(f"SELECT verdict, target FROM feedback {where}", params)
    cwhere, cparams = _scope(case_ids, "id")
    cases = db.q(f"SELECT status, classification FROM cases {cwhere}", cparams)
    status_counts: dict[str, int] = {}
    for c in cases:
        status_counts[c["status"]] = status_counts.get(c["status"], 0) + 1
    reclassified = sum(1 for a in audit if a["action"] == "case.reclassified")
    return {
        "llm": {
            "calls": len(calls), "failed_calls": len(calls) - len(ok_calls),
            "prompt_tokens": sum(c["prompt_tokens"] or 0 for c in calls),
            "completion_tokens": sum(c["completion_tokens"] or 0 for c in calls),
            "est_cost_usd": round(sum(c["cost_usd"] or 0 for c in calls), 4),
            "latency_ms_p50": _pct(lat, 0.5), "latency_ms_p95": _pct(lat, 0.95),
        },
        "agent": {
            "turns": len(turns),
            "avg_llm_calls_per_turn": round(len(calls) / len(turns), 2) if turns else 0,
            "tool_calls": len(tools), "tool_errors": sum(1 for t in tools if not t["ok"]),
            "tool_error_rate": round(sum(1 for t in tools if not t["ok"]) / len(tools), 3) if tools else 0,
            "tool_usage": dict(sorted(tool_counts.items(), key=lambda x: -x[1])),
            "reclassifications": reclassified,
            "step_budget_exhausted": sum(1 for a in audit if a["action"] == "turn.step_budget_exhausted"),
        },
        "quality": {
            "feedback_total": len(fb),
            "feedback_incorrect": sum(1 for f in fb if f["verdict"] == "incorrect"),
            "classification_corrections": sum(1 for f in fb if f["target"] == "classification" and f["verdict"] == "incorrect"),
        },
        "cases": {"total": len(cases), "by_status": status_counts},
    }


# ------------------------------------------------------------------ analytics

def _first_status_times(case_ids: list[int] | None) -> dict[int, dict[str, str]]:
    """case_id -> {status: first time the case entered it} (escalations come from case.escalated)."""
    where, params = _scope(case_ids)
    rows = db.q(f"SELECT case_id, ts, action, details FROM audit_log {where} "
                f"{'AND' if where else 'WHERE'} action IN ('case.status', 'case.escalated', 'case.duplicate') ORDER BY id",
                params)
    out: dict[int, dict[str, str]] = {}
    for r in rows:
        status = {"case.escalated": "escalated", "case.duplicate": "duplicate"}.get(r["action"]) \
            or (r["details"] or {}).get("to")
        if status:
            out.setdefault(r["case_id"], {}).setdefault(status, r["ts"])
    return out


def _buckets(start: datetime, end: datetime) -> tuple[str, list[datetime]]:
    """Hourly buckets for short histories, daily otherwise, so a single busy day still shows a trend."""
    if end - start <= timedelta(hours=48):
        step, unit = timedelta(hours=1), "hour"
        start = start.replace(minute=0, second=0)
    else:
        step, unit = timedelta(days=1), "day"
        start = start.replace(hour=0, minute=0, second=0)
    points = []
    t = start
    while t <= end and len(points) < 400:
        points.append(t)
        t += step
    return unit, points


def _bucket_key(ts: datetime, unit: str) -> str:
    return ts.strftime("%Y-%m-%dT%H:00Z" if unit == "hour" else "%Y-%m-%d")


def analytics(case_ids: list[int] | None = None) -> dict:
    case_ids = _without_examples(case_ids)
    cwhere, cparams = _scope(case_ids, "id")
    cases = db.q(f"SELECT id, title, status, classification, created_at, updated_at FROM cases {cwhere}", cparams)
    where, params = _scope(case_ids)
    calls = db.q(f"SELECT id, ts, case_id, turn_id, model, prompt_tokens, completion_tokens, latency_ms, cost_usd, ok "
                 f"FROM llm_calls {where} ORDER BY id", params)
    audit = db.q(f"SELECT id, ts, case_id, turn_id, action, ok, latency_ms FROM audit_log {where} ORDER BY id", params)
    firsts = _first_status_times(case_ids)

    # -- outcomes and resolution time
    by_status: dict[str, int] = {}
    for c in cases:
        by_status[c["status"]] = by_status.get(c["status"], 0) + 1
    resolved_minutes = []
    for c in cases:
        t = (firsts.get(c["id"]) or {}).get("resolved")
        if t:
            resolved_minutes.append((_ts(t) - _ts(c["created_at"])).total_seconds() / 60)
    escalated = sum(1 for c in cases if "escalated" in (firsts.get(c["id"]) or {}) or c["status"] == "escalated")
    autonomous = sum(1 for c in cases if c["status"] in ("resolved", "duplicate")
                     and "escalated" not in (firsts.get(c["id"]) or {}))
    decided = autonomous + escalated

    # -- trend series
    stamps = [_ts(c["created_at"]) for c in cases] + [_ts(a["ts"]) for a in calls]
    series, unit = [], "hour"
    if stamps:
        unit, points = _buckets(min(stamps), max(stamps + [_ts(c["updated_at"]) for c in cases]))
        index = {_bucket_key(p, unit): {"t": _bucket_key(p, unit), "created": 0, "resolved": 0, "escalated": 0,
                                        "llm_calls": 0, "tokens": 0, "tool_calls": 0, "tool_errors": 0}
                 for p in points}

        def bump(ts, key, n=1):
            k = _bucket_key(_ts(ts), unit)
            if k in index:
                index[k][key] += n
        for c in cases:
            bump(c["created_at"], "created")
            for status in ("resolved", "escalated"):
                if (firsts.get(c["id"]) or {}).get(status):
                    bump(firsts[c["id"]][status], status)
        for call in calls:
            bump(call["ts"], "llm_calls")
            bump(call["ts"], "tokens", (call["prompt_tokens"] or 0) + (call["completion_tokens"] or 0))
        for a in audit:
            if a["action"].startswith("tool."):
                bump(a["ts"], "tool_calls")
                if not a["ok"]:
                    bump(a["ts"], "tool_errors")
        series = list(index.values())

    # -- classification quality
    categories: dict[str, int] = {}
    for c in cases:
        cat = (c["classification"] or {}).get("category") or "unclassified"
        categories[cat] = categories.get(cat, 0) + 1
    fb = db.q(f"SELECT verdict, target FROM feedback {where}", params)
    labelled = [f for f in fb if f["target"] == "classification"]
    correct = sum(1 for f in labelled if f["verdict"] == "correct")

    # -- tools
    tool_stats: dict[str, dict] = {}
    for a in audit:
        if a["action"].startswith("tool."):
            s = tool_stats.setdefault(a["action"][5:], {"name": a["action"][5:], "calls": 0, "errors": 0, "lat": []})
            s["calls"] += 1
            s["errors"] += 0 if a["ok"] else 1
            if a["latency_ms"] is not None:
                s["lat"].append(a["latency_ms"])
    tools = sorted(({"name": s["name"], "calls": s["calls"], "errors": s["errors"],
                     "avg_ms": round(statistics.mean(s["lat"])) if s["lat"] else 0, "p95_ms": _pct(s["lat"], 0.95)}
                    for s in tool_stats.values()), key=lambda x: -x["calls"])

    # -- LLM
    ok_lat = [c["latency_ms"] or 0 for c in calls if c["ok"]]
    models: dict[str, dict] = {}
    for c in calls:
        m = models.setdefault(c["model"] or "?", {"model": c["model"] or "?", "calls": 0, "tokens": 0, "failed": 0})
        m["calls"] += 1
        m["tokens"] += (c["prompt_tokens"] or 0) + (c["completion_tokens"] or 0)
        m["failed"] += 0 if c["ok"] else 1
    titles = {c["id"]: c["title"] for c in cases}
    per_case: dict[int, dict] = {}
    for c in calls:
        if c["case_id"] is None:
            continue
        p = per_case.setdefault(c["case_id"], {"case_id": c["case_id"], "title": titles.get(c["case_id"], ""),
                                               "calls": 0, "prompt_tokens": 0, "completion_tokens": 0, "cost_usd": 0.0})
        p["calls"] += 1
        p["prompt_tokens"] += c["prompt_tokens"] or 0
        p["completion_tokens"] += c["completion_tokens"] or 0
        p["cost_usd"] += c["cost_usd"] or 0

    # -- turns
    turn_rows = turn_summaries(case_ids=case_ids)
    durations = [t["duration_s"] for t in turn_rows if t["duration_s"] is not None]

    # -- fixes and human loop
    attempts = db.q(f"SELECT test_status FROM fix_attempts {where}", params)
    prs = db.q(f"SELECT status FROM pull_requests {where}", params)
    approvals = db.q(f"SELECT kind, status, created_at, decided_at FROM approvals {where}", params)
    waits = [(_ts(a["decided_at"]) - _ts(a["created_at"])).total_seconds() / 60 for a in approvals if a["decided_at"]]
    approval_mix: dict[str, dict] = {}
    for a in approvals:
        approval_mix.setdefault(a["kind"], {"kind": a["kind"], "pending": 0, "approved": 0, "rejected": 0, "superseded": 0})
        approval_mix[a["kind"]][a["status"]] = approval_mix[a["kind"]].get(a["status"], 0) + 1

    return {
        "bucket": unit,
        "series": series,
        "outcomes": {
            "total": len(cases), "by_status": by_status,
            "open": sum(v for k, v in by_status.items() if k in OPEN_STATUSES),
            "resolved": by_status.get("resolved", 0), "escalated": escalated,
            "duplicates": by_status.get("duplicate", 0),
            "autonomous": autonomous, "decided": decided,
            "autonomous_rate": round(autonomous / decided, 3) if decided else None,
            "escalation_rate": round(escalated / decided, 3) if decided else None,
            "resolution_minutes_avg": round(statistics.mean(resolved_minutes), 1) if resolved_minutes else None,
            "resolution_minutes_median": round(statistics.median(resolved_minutes), 1) if resolved_minutes else None,
        },
        "classification": {
            "by_category": categories,
            "reclassifications": sum(1 for a in audit if a["action"] == "case.reclassified"),
            "human_corrections": sum(1 for f in labelled if f["verdict"] == "incorrect"),
            "labelled": len(labelled), "correct": correct,
            "accuracy": round(correct / len(labelled), 3) if labelled else None,
        },
        "tools": tools,
        "llm": {
            "calls": len(calls), "failed": sum(1 for c in calls if not c["ok"]),
            "prompt_tokens": sum(c["prompt_tokens"] or 0 for c in calls),
            "completion_tokens": sum(c["completion_tokens"] or 0 for c in calls),
            "cost_usd": round(sum(c["cost_usd"] or 0 for c in calls), 4),
            "latency_ms_p50": _pct(ok_lat, 0.5), "latency_ms_p95": _pct(ok_lat, 0.95),
            "latency_ms_avg": round(statistics.mean(ok_lat)) if ok_lat else 0,
            "by_model": sorted(models.values(), key=lambda m: -m["calls"]),
            "by_case": sorted(per_case.values(), key=lambda p: -(p["prompt_tokens"] + p["completion_tokens"])),
            "recent": [{"id": c["id"], "ts": c["ts"], "case_id": c["case_id"], "latency_ms": c["latency_ms"] or 0,
                        "prompt_tokens": c["prompt_tokens"] or 0, "completion_tokens": c["completion_tokens"] or 0,
                        "ok": bool(c["ok"])} for c in calls[-300:]],
        },
        "turns": {
            "count": len(turn_rows),
            "avg_steps": round(statistics.mean(t["steps"] for t in turn_rows if t["steps"]), 1)
            if any(t["steps"] for t in turn_rows) else 0,
            "avg_duration_s": round(statistics.mean(durations), 1) if durations else None,
            "avg_llm_calls": round(len(calls) / len(turn_rows), 1) if turn_rows else 0,
            "budget_exhausted": sum(1 for t in turn_rows if t["budget_exhausted"]),
            "llm_errors": sum(t["llm_errors"] for t in turn_rows),
        },
        "fixes": {
            "attempts": len(attempts),
            "passed": sum(1 for a in attempts if a["test_status"] == "passed"),
            "failed": sum(1 for a in attempts if a["test_status"] == "failed"),
            "errored": sum(1 for a in attempts if a["test_status"] == "error"),
            "prs": len(prs), "prs_merged": sum(1 for p in prs if p["status"] in ("merged", "reverted")),  # reverted: merged, later removed by a reset
            "prs_rejected": sum(1 for p in prs if p["status"] == "rejected"),
            "prs_open": sum(1 for p in prs if p["status"] == "open"),
        },
        "approvals": {
            "by_kind": sorted(approval_mix.values(), key=lambda a: a["kind"]),
            "pending": sum(1 for a in approvals if a["status"] == "pending"),
            "avg_wait_minutes": round(statistics.mean(waits), 1) if waits else None,
        },
    }


def turn_summaries(case_id: int | None = None, case_ids: list[int] | None = None) -> list[dict]:
    """One row per agent turn: trigger, duration, steps, tool calls, LLM calls, tokens and failures. Newest first."""
    if case_id is not None:
        case_ids = [case_id]
    where, params = _scope(case_ids)
    joiner = "AND" if where else "WHERE"
    audit = db.q(f"SELECT ts, case_id, turn_id, action, ok, details FROM audit_log {where} {joiner} turn_id IS NOT NULL "
                 f"ORDER BY id", params)
    calls = db.q(f"SELECT turn_id, prompt_tokens, completion_tokens, latency_ms, cost_usd, ok FROM llm_calls {where} "
                 f"{joiner} turn_id IS NOT NULL", params)
    turns: dict[str, dict] = {}
    for a in audit:
        t = turns.setdefault(a["turn_id"], {
            "turn_id": a["turn_id"], "case_id": a["case_id"], "trigger": None, "started_at": a["ts"], "ended_at": None,
            "steps": 0, "tool_calls": 0, "tool_errors": 0, "tools": [], "llm_calls": 0, "llm_errors": 0,
            "prompt_tokens": 0, "completion_tokens": 0, "llm_ms": 0, "cost_usd": 0.0, "budget_exhausted": False,
            "status": "incomplete"})
        details = a["details"] or {}
        if a["action"] == "turn.start":
            t["trigger"] = details.get("trigger")
            t["started_at"] = a["ts"]
        elif a["action"] == "turn.end":
            t["ended_at"], t["steps"], t["status"] = a["ts"], details.get("steps", 0), "completed"
        elif a["action"] == "turn.step_budget_exhausted":
            t["budget_exhausted"] = True
        elif a["action"] == "turn.llm_error":
            t["status"] = "failed"
            t["ended_at"] = t["ended_at"] or a["ts"]
        elif a["action"].startswith("tool."):
            t["tool_calls"] += 1
            t["tool_errors"] += 0 if a["ok"] else 1
            if a["action"][5:] not in t["tools"]:
                t["tools"].append(a["action"][5:])
    for c in calls:
        t = turns.get(c["turn_id"])
        if not t:
            continue
        t["llm_calls"] += 1
        t["llm_errors"] += 0 if c["ok"] else 1
        t["prompt_tokens"] += c["prompt_tokens"] or 0
        t["completion_tokens"] += c["completion_tokens"] or 0
        t["llm_ms"] += c["latency_ms"] or 0
        t["cost_usd"] += c["cost_usd"] or 0
    out = []
    for t in turns.values():
        start, end = _ts(t["started_at"]), _ts(t["ended_at"])
        t["duration_s"] = round((end - start).total_seconds(), 1) if start and end else None
        t["cost_usd"] = round(t["cost_usd"], 6)
        out.append(t)
    return sorted(out, key=lambda t: t["started_at"], reverse=True)
