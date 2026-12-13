"""Observability: cost, latency and quality signals computed from the LLM call log and the audit log."""
from resolver import db


def _pct(values: list[int], p: float) -> int:
    if not values:
        return 0
    values = sorted(values)
    return values[min(len(values) - 1, int(round(p * (len(values) - 1))))]


def compute(case_id: int | None = None) -> dict:
    where, params = ("WHERE case_id = ?", (case_id,)) if case_id else ("", ())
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
    cases = db.q("SELECT status, classification FROM cases" + (" WHERE id = ?" if case_id else ""), params)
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
