"""The agent loop.

One *turn* = the agent reacting to new input on a case (a user message, a human action such as an approval,
or a due follow-up). Within a turn the model decides which tools to call, in what order, and when to reply;
nothing about the path is hard-coded. The orchestrator only enforces budgets, safety and persistence:
  - per-case lock (one turn at a time; input that arrives mid-turn triggers another turn afterwards)
  - step and wall-clock budgets per turn, loop detection for repeated identical calls
  - LLM failures -> input is kept, case retried with back-off (or not at all when retrying cannot help)
  - replies that follow fix work are checked once against the recorded test / PR facts before they are sent
  - every LLM call and tool call is logged (tokens, latency, cost, result) for observability and audit
"""
import json
import re
import threading
import time
import uuid
from collections import Counter
from concurrent.futures import Future, ThreadPoolExecutor, wait
from datetime import datetime, timedelta, timezone

from resolver import config, db
from resolver.agent import registry
from resolver.agent import tools_case, tools_fix, tools_investigation, tools_product  # noqa: F401  (register tools)
from resolver.agent.context import build_messages
from resolver.llm import LLMError, LLMNotConfigured, get_llm, guard

_locks: dict[int, threading.Lock] = {}
_locks_guard = threading.Lock()
_executor = ThreadPoolExecutor(max_workers=config.settings.agent_concurrency, thread_name_prefix="agent")
_inflight: set[Future] = set()  # background turns not finished yet (see wait_for_background_turns)
_inflight_guard = threading.Lock()
# Tools whose outcome the requester most needs reported exactly (tests, PRs, escalation).
FIX_TOOLS = {"propose_fix", "run_tests", "verify_fix", "open_pull_request", "escalate_to_engineering"}
MAX_BACKOFF_S = 3600


def _lock_for(case_id: int) -> threading.Lock:
    with _locks_guard:
        return _locks.setdefault(case_id, threading.Lock())


def submit_turn(case_id: int, trigger: str = "user_message"):
    """Run a turn in the background (API requests return immediately; the UI is told about changes over SSE)."""
    if config.settings.public_mode:  # read-only demo: nothing may start the agent (the API refuses writes anyway)
        return None
    db.update_case(case_id, pending_retry=1, busy=1)
    future = _executor.submit(run_turn, case_id, trigger)
    with _inflight_guard:
        _inflight.add(future)
    future.add_done_callback(_forget)  # runs at once if the turn already finished
    return future


def _forget(future: Future) -> None:
    with _inflight_guard:
        _inflight.discard(future)


def wait_for_background_turns(timeout_s: float = 30.0) -> bool:
    """Block until every background turn has finished, including turns those turns start. True if none are left."""
    deadline = time.monotonic() + timeout_s
    while True:
        with _inflight_guard:
            pending = list(_inflight)
        remaining = deadline - time.monotonic()
        if not pending or remaining <= 0:
            return not pending
        wait(pending, timeout=remaining)


def _post_event_once(case_id: int, text: str) -> None:
    """Post a timeline event unless it is identical to the latest message (avoids spam on repeated retries)."""
    last = db.q1("SELECT content FROM messages WHERE case_id=? ORDER BY id DESC LIMIT 1", (case_id,))
    if not last or last["content"] != text:
        db.add_message(case_id, "event", text)


def run_turn(case_id: int, trigger: str = "user_message") -> None:
    if config.settings.public_mode:
        return
    lock = _lock_for(case_id)
    if not lock.acquire(blocking=False):
        db.update_case(case_id, pending_retry=1)  # the running turn will pick this up
        return
    try:
        new_input_rounds = continuations = 0
        while True:
            db.update_case(case_id, pending_retry=0)
            exhausted = _run_turn_once(case_id, trigger)
            case = db.get_case(case_id)
            if case["last_error"]:
                break
            if case["pending_retry"] and new_input_rounds < 2:  # input arrived while we were working
                new_input_rounds += 1
                trigger = "new_input"
            elif exhausted and continuations < config.settings.max_continuations:
                # The agent ran out of budget mid-task: let it carry on instead of waiting for a human nudge.
                continuations += 1
                trigger = "continue"
                db.add_message(case_id, "event", f"Continuing automatically (round {continuations + 1}): the previous "
                                                 f"round used up its step budget. Pick up where you left off; if you are "
                                                 f"waiting for an answer from a person, just say so.")
            else:
                break
    except Exception as e:  # never leave a case stuck
        db.update_case(case_id, last_error=f"{type(e).__name__}: {e}"[:500], pending_retry=1,
                       next_retry_at=_after(60))
        db.audit("turn.crash", {"error": str(e)}, case_id=case_id, ok=False)
    finally:
        db.update_case(case_id, busy=0)
        lock.release()
    # Input that arrived after the loop's last check (between "nothing pending" and releasing the lock) would
    # otherwise wait for the background worker. Pick it up now; failed turns are left to the worker's back-off.
    case = db.get_case(case_id)
    if case and case["pending_retry"] and not case["last_error"]:
        submit_turn(case_id, "new_input")


def _after(seconds: float) -> str:
    return (datetime.now(timezone.utc) + timedelta(seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _log_llm(case_id, turn_id, model, resp=None, error=None, latency_ms=0, purpose="agent"):
    """One row per model call, with the model that actually answered and every HTTP attempt it took."""
    s = config.settings
    pt = resp.prompt_tokens if resp else 0
    ct = resp.completion_tokens if resp else 0
    cost = pt / 1e6 * s.cost_per_mtok_in + ct / 1e6 * s.cost_per_mtok_out
    fallback_from = (resp.extra or {}).get("fallback_from") if resp else None
    attempts = resp.attempts if resp else getattr(error, "attempts", 1)
    db.insert("llm_calls", {"ts": db.now(), "case_id": case_id, "turn_id": turn_id, "model": model,
                            "prompt_tokens": pt, "completion_tokens": ct,
                            "latency_ms": resp.latency_ms if resp else latency_ms, "cost_usd": cost,
                            "ok": int(error is None), "error": str(error) if error is not None else None,
                            "purpose": f"{purpose}:fallback" if fallback_from else purpose, "attempts": attempts})
    if fallback_from:
        db.audit("llm.fallback_used", {"primary": fallback_from, "answered_by": model, "purpose": purpose,
                                       "primary_error": resp.extra.get("primary_error")}, case_id=case_id,
                 turn_id=turn_id)


def _canonical(call) -> str:
    """Arguments in a canonical form, so reordered keys or different whitespace count as the same call."""
    if call.arguments is None:
        return call.raw_arguments or ""
    return json.dumps(call.arguments, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


_CALL_AS_TEXT = re.compile(r"\W*(\w+)\s*\(.*\)\W*", re.S)


def _is_tool_call_text(text: str) -> bool:
    """Small models sometimes 'reply' with a tool call written as text, e.g. set_status(status="...")."""
    m = _CALL_AS_TEXT.fullmatch(text or "")
    return bool(m and m.group(1) in registry.TOOLS)


def _work_facts(case_id: int) -> str:
    """Ground truth from the database: what was actually tested, opened, merged and escalated."""
    attempts = db.q("SELECT id, attempt_no, test_status, regression FROM fix_attempts WHERE case_id=? ORDER BY attempt_no",
                    (case_id,))
    prs = db.q("SELECT id, status FROM pull_requests WHERE case_id=?", (case_id,))
    escalations = db.q("SELECT id, status FROM tickets WHERE case_id=? AND kind='bug_escalation'", (case_id,))
    lines = []
    for a in attempts:
        v = db.q1("SELECT status, summary FROM verifications WHERE attempt_id=? ORDER BY id DESC", (a["id"],))
        lines.append(f"- Fix attempt #{a['attempt_no']}: tests {a['test_status']}; regression test "
                     f"{(a['regression'] or {}).get('status', 'not_run').replace('_', ' ')}; outcome "
                     + (f"verification {v['status']} ({v['summary'][:160]})" if v else "not verified"))
    lines = lines or ["- No fix attempts."]
    lines += [f"- PR-{p['id']}: {p['status']}" + (" (deployed to production)" if p["status"] == "merged" else
                                                   " (NOT deployed)") for p in prs] \
        or ["- No pull request has been opened. Nothing was deployed."]
    lines += [f"- Escalated to engineering: TKT-{t['id']} ({t['status']})" for t in escalations]
    return "\n".join(lines)


def _record_llm_failure(case_id: int, turn_id: str, error: LLMError, step: int) -> None:
    """Keep the input, tell the participants, and schedule (or deliberately not schedule) a retry."""
    case = db.get_case(case_id)
    count = (case["retry_count"] or 0) + 1
    db.audit("turn.llm_error", {"error": str(error), "step": step, "retryable": error.retryable},
             case_id=case_id, turn_id=turn_id, ok=False)
    if error.retryable:
        delay = error.retry_after_s or min(60 * 2 ** (count - 1), MAX_BACKOFF_S)  # 1, 2, 4 ... 60 minutes
        db.update_case(case_id, last_error=str(error)[:500], pending_retry=1, retry_count=count,
                       next_retry_at=_after(delay))
        when = f"in about {round(delay / 60)} minute{'s' if round(delay / 60) != 1 else ''}" if delay >= 90 else "shortly"
        if getattr(error, "kind", None) == "budget":
            _post_event_once(case_id, f"{error} Nothing is lost: your input is saved. I'll continue automatically "
                                      f"{when}, when the budget frees up.")
        else:
            _post_event_once(case_id, "I couldn't reach the AI model just now. Nothing is lost: your input is saved and "
                                      f"any work already done is recorded. I'll retry automatically {when} (or use Retry).")
    else:
        db.update_case(case_id, last_error=str(error)[:500], pending_retry=1, retry_count=count, next_retry_at=None)
        db.notify("role:admin", f"The AI model rejected a request on case #{case_id} (not retried automatically): "
                                f"{str(error)[:200]}", case_id)
        _post_event_once(case_id, "The AI model rejected the request, so I could not work on this. This is a "
                                  "configuration problem (API key or model) that retrying will not fix; an admin has "
                                  "been notified. Your input is saved: once it is fixed, use Retry.")


def _fact_check(llm, messages: list[dict], case_id: int, turn_id: str, draft: str) -> str:
    """One extra model call, only after fix work: correct claims that contradict what the platform recorded.

    Small models sometimes report a fix as done while every attempt failed its tests. The recorded facts are
    authoritative; the model is asked to keep the reply unless it contradicts them."""
    messages.append({"role": "user", "content": (
        "[SYSTEM CHECK] Before your reply is sent, compare it with these facts recorded by the platform "
        "(authoritative):\n" + _work_facts(case_id) + "\nIf your reply claims anything these facts contradict (tests "
        "passing, a pull request existing, a merge or deployment, the problem being fixed), rewrite it so it is "
        "accurate. Otherwise return it unchanged. Output only the reply text.")})
    try:
        resp = llm.chat(messages, None)
    except LLMError as e:
        _log_llm(case_id, turn_id, getattr(llm, "model", "?"), error=e, purpose="fact_check")
        return draft
    _log_llm(case_id, turn_id, resp.model, resp, purpose="fact_check")
    checked = (resp.content or "").strip()
    if not checked or _is_tool_call_text(checked):
        return draft
    if checked != draft:
        db.audit("turn.reply_fact_checked", {"changed": True, "draft": draft[:600]}, case_id=case_id, turn_id=turn_id)
    return checked


def _run_turn_once(case_id: int, trigger: str) -> bool:
    """Run one turn. Returns True if the turn used up its step or time budget."""
    s = config.settings
    turn_id = uuid.uuid4().hex[:10]
    started = time.monotonic()
    db.update_case(case_id, busy=1, last_error=None)
    db.audit("turn.start", {"trigger": trigger}, case_id=case_id, turn_id=turn_id)
    try:
        llm = guard.guarded(get_llm(), on_failure=lambda model, err: _log_llm(case_id, turn_id, model, error=err))
    except LLMNotConfigured as e:
        _post_event_once(case_id, f"The AI agent is not configured yet, so your message was saved but not processed. {e}")
        db.update_case(case_id, last_error=str(e), pending_retry=1, next_retry_at=None)
        return False

    messages = build_messages(case_id)
    tools = registry.specs()
    ctx = registry.ToolContext(case_id=case_id, turn_id=turn_id)
    seen: Counter = Counter()
    used_tools: set[str] = set()
    final = None
    budget_hit = None
    steps = 0
    for steps in range(1, s.max_agent_steps + 1):
        if time.monotonic() - started > s.max_turn_seconds:
            budget_hit = "time"
            break
        try:
            if db.fault_enabled("llm_down"):
                raise LLMError("LLM provider unavailable (injected fault)")
            resp = llm.chat(messages, tools)
        except LLMError as e:
            _log_llm(case_id, turn_id, getattr(llm, "model", "?"), error=e)
            _record_llm_failure(case_id, turn_id, e, steps)
            return False
        _log_llm(case_id, turn_id, resp.model, resp)

        if db.fault_enabled("malformed_tool_args") and resp.tool_calls and steps == 1:
            tc = resp.tool_calls[0]  # simulate the model emitting broken JSON arguments
            tc.parse_error, tc.arguments = "invalid JSON arguments: Expecting ',' delimiter (injected fault)", None

        messages.append(resp.assistant_message)
        if not resp.tool_calls:
            final = (resp.content or "").strip()
            break
        for call in resp.tool_calls:
            key = (call.name, _canonical(call))
            seen[key] += 1
            if seen[key] > 2:
                ok, result = False, ("ERROR: you already made this exact call twice in this turn. Use the earlier "
                                     "result, change your approach, or reply to the participants.")
                db.audit(f"tool.{call.name}", {"loop_detected": True}, case_id=case_id, turn_id=turn_id,
                         actor_type="agent", actor_id="agent", ok=False)
            else:
                ok, result = registry.execute(ctx, call.name, call.arguments, call.parse_error)
                used_tools.add(call.name)
            messages.append({"role": "tool", "tool_call_id": call.id, "name": call.name, "content": result})
        if s.max_agent_steps - steps == 3:
            # Budget warning, attached to the last tool result so message roles stay valid for every provider.
            messages[-1]["content"] += ("\n\n[NOTE FROM SYSTEM: only 3 steps left in this turn. Stop broad investigation: "
                                        "record your findings with update_case_record, set the classification if the "
                                        "evidence supports one, then reply to the participants.]")
    else:
        budget_hit = "steps"

    exhausted = False
    if budget_hit:
        db.audit("turn.step_budget_exhausted", {"steps": steps, "budget": budget_hit,
                                                "seconds": round(time.monotonic() - started)},
                 case_id=case_id, turn_id=turn_id, ok=False)
        # Graceful wrap-up: one call without tools so the user gets the findings, not a dead end.
        messages.append({"role": "user", "content": (
            "[SYSTEM EVENT] The " + ("step" if budget_hit == "steps" else "time") + " budget for this round is used "
            "up; tools are no longer available. Write a short progress update to the participants: what you found so "
            "far (with the evidence) and what is still open. Facts recorded by the platform (authoritative; report "
            "them exactly):\n" + _work_facts(case_id) + "\n"
            "Never say tests passed or a PR exists unless listed above. If work remains, say you are continuing "
            "automatically; do not ask the user to approve or nudge you.")})
        try:
            resp = llm.chat(messages, None)
            _log_llm(case_id, turn_id, resp.model, resp, purpose="wrap_up")
            final = (resp.content or "").strip()
        except LLMError as e:
            _log_llm(case_id, turn_id, getattr(llm, "model", "?"), error=e, purpose="wrap_up")
        exhausted = bool(final)  # continue automatically only if the model is still responding
        if not final:
            db.update_case(case_id, needs_human=1)
            db.notify("role:pm", f"Agent reached its step budget on case #{case_id}; a human may need to take a look.", case_id)
            final = ("I've spent my step budget for this round without reaching a conclusion. Everything I found is "
                     "in the activity log, and I've flagged the case for a human to review. Reply here to let me continue.")
    elif final and used_tools & FIX_TOOLS and s.fact_check_replies:
        final = _fact_check(llm, messages, case_id, turn_id, final)

    if final and _is_tool_call_text(final):
        db.audit("turn.reply_was_tool_call", {"text": final[:300]}, case_id=case_id, turn_id=turn_id, ok=False)
        final = None
    if not final:
        # Some models end a tool loop with an empty message, or write a tool call as text: ask once for a
        # plain-language reply, without tools.
        messages.append({"role": "user", "content": "[SYSTEM EVENT] Now write your reply to the participants in plain "
                                                    "language (no code, no tool calls): what you did and what happens next."})
        try:
            resp = llm.chat(messages, None)
            _log_llm(case_id, turn_id, resp.model, resp, purpose="plain_reply")
            final = (resp.content or "").strip()
        except LLMError as e:
            _log_llm(case_id, turn_id, getattr(llm, "model", "?"), error=e, purpose="plain_reply")
        if _is_tool_call_text(final):
            final = None
        final = final or "I've updated the case (see the activity log for details)."

    db.add_message(case_id, "agent", final, author_id="agent", meta={"turn_id": turn_id, "steps": steps})
    case = db.get_case(case_id)
    changes = {"retry_count": 0, "next_retry_at": None}  # the model answered: the failure streak is over
    if case["status"] == "new":
        # A case the agent has worked on is no longer "new", even if the model forgot to call set_status.
        changes["status"] = "gathering_info" if ("?" in final or case["open_questions"]) else "investigating"
        db.audit("case.status", {"from": "new", "to": changes["status"], "reason": "the agent picked up the case",
                                 "auto": True}, case_id=case_id, turn_id=turn_id, actor_type="system", actor_id="platform")
    db.update_case(case_id, **changes)
    db.audit("turn.end", {"steps": steps, "trigger": trigger}, case_id=case_id, turn_id=turn_id)
    return exhausted
