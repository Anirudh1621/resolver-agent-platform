"""The agent loop.

One *turn* = the agent reacting to new input on a case (a user message, a human action such as an approval,
or a due follow-up). Within a turn the model decides which tools to call, in what order, and when to reply;
nothing about the path is hard-coded. The orchestrator only enforces budgets, safety and persistence:
  - per-case lock (one turn at a time; input that arrives mid-turn triggers another turn afterwards)
  - step budget per turn, loop detection for repeated identical calls
  - LLM failures -> input is kept, case marked for automatic retry, user informed
  - every LLM call and tool call is logged (tokens, latency, cost, result) for observability and audit
"""
import json
import re
import threading
import uuid
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

from resolver import config, db
from resolver.agent import registry
from resolver.agent import tools_case, tools_fix, tools_investigation, tools_product  # noqa: F401  (register tools)
from resolver.agent.context import build_messages
from resolver.llm import LLMError, LLMNotConfigured, get_llm

_locks: dict[int, threading.Lock] = {}
_locks_guard = threading.Lock()
_executor = ThreadPoolExecutor(max_workers=3, thread_name_prefix="agent")


def _lock_for(case_id: int) -> threading.Lock:
    with _locks_guard:
        return _locks.setdefault(case_id, threading.Lock())


def submit_turn(case_id: int, trigger: str = "user_message"):
    """Run a turn in the background (API requests return immediately; the UI polls)."""
    db.update_case(case_id, pending_retry=1, busy=1)
    return _executor.submit(run_turn, case_id, trigger)


def _post_event_once(case_id: int, text: str) -> None:
    """Post a timeline event unless it is identical to the latest message (avoids spam on repeated retries)."""
    last = db.q1("SELECT content FROM messages WHERE case_id=? ORDER BY id DESC LIMIT 1", (case_id,))
    if not last or last["content"] != text:
        db.add_message(case_id, "event", text)


def run_turn(case_id: int, trigger: str = "user_message") -> None:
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
                # The agent ran out of steps mid-task: let it carry on instead of waiting for a human nudge.
                continuations += 1
                trigger = "continue"
                db.add_message(case_id, "event", f"Continuing automatically (round {continuations + 1}): the previous "
                                                 f"round used up its step budget. Pick up where you left off; if you are "
                                                 f"waiting for an answer from a person, just say so.")
            else:
                break
    except Exception as e:  # never leave a case stuck
        db.update_case(case_id, last_error=f"{type(e).__name__}: {e}", pending_retry=1)
        db.audit("turn.crash", {"error": str(e)}, case_id=case_id, ok=False)
    finally:
        db.update_case(case_id, busy=0)
        lock.release()


def _log_llm(case_id, turn_id, model, resp=None, error=None, latency_ms=0):
    s = config.settings
    pt = resp.prompt_tokens if resp else 0
    ct = resp.completion_tokens if resp else 0
    cost = pt / 1e6 * s.cost_per_mtok_in + ct / 1e6 * s.cost_per_mtok_out
    db.insert("llm_calls", {"ts": db.now(), "case_id": case_id, "turn_id": turn_id, "model": model,
                            "prompt_tokens": pt, "completion_tokens": ct,
                            "latency_ms": resp.latency_ms if resp else latency_ms, "cost_usd": cost,
                            "ok": int(error is None), "error": error})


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
    """Ground truth from the database, given to the model when it must summarise without tools."""
    attempts = db.q("SELECT attempt_no, test_status FROM fix_attempts WHERE case_id=? ORDER BY attempt_no", (case_id,))
    prs = db.q("SELECT id, status FROM pull_requests WHERE case_id=?", (case_id,))
    lines = [f"- Fix attempt #{a['attempt_no']}: tests {a['test_status']}" for a in attempts] or ["- No fix attempts."]
    lines += [f"- PR-{p['id']}: {p['status']}" for p in prs] or ["- No pull request has been opened."]
    return "\n".join(lines)


def _run_turn_once(case_id: int, trigger: str) -> bool:
    """Run one turn. Returns True if the turn used up its step budget."""
    s = config.settings
    turn_id = uuid.uuid4().hex[:10]
    db.update_case(case_id, busy=1, last_error=None)
    db.audit("turn.start", {"trigger": trigger}, case_id=case_id, turn_id=turn_id)
    try:
        llm = get_llm()
    except LLMNotConfigured as e:
        _post_event_once(case_id, f"The AI agent is not configured yet, so your message was saved but not processed. {e}")
        db.update_case(case_id, last_error=str(e), pending_retry=1)
        return

    messages = build_messages(case_id)
    tools = registry.specs()
    ctx = registry.ToolContext(case_id=case_id, turn_id=turn_id)
    seen: Counter = Counter()
    final = None
    exhausted = False
    steps = 0
    for steps in range(1, s.max_agent_steps + 1):
        try:
            if db.fault_enabled("llm_down"):
                raise LLMError("LLM provider unavailable (injected fault)")
            resp = llm.chat(messages, tools)
        except LLMError as e:
            _log_llm(case_id, turn_id, getattr(llm, "model", "?"), error=str(e))
            db.audit("turn.llm_error", {"error": str(e), "step": steps}, case_id=case_id, turn_id=turn_id, ok=False)
            db.update_case(case_id, last_error=str(e)[:500], pending_retry=1)
            _post_event_once(case_id,
                             "I couldn't reach the AI model just now. Nothing is lost: your input is saved and any work "
                           "already done is recorded. I'll retry automatically (or use 'Retry agent').")
            return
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
            messages.append({"role": "tool", "tool_call_id": call.id, "name": call.name, "content": result})
        if s.max_agent_steps - steps == 3:
            # Budget warning, attached to the last tool result so message roles stay valid for every provider.
            messages[-1]["content"] += ("\n\n[NOTE FROM SYSTEM: only 3 steps left in this turn. Stop broad investigation: "
                                        "record your findings with update_case_record, set the classification if the "
                                        "evidence supports one, then reply to the participants.]")
    else:
        db.audit("turn.step_budget_exhausted", {"steps": steps}, case_id=case_id, turn_id=turn_id, ok=False)
        # Graceful wrap-up: one call without tools so the user gets the findings, not a dead end.
        messages.append({"role": "user", "content": (
            "[SYSTEM EVENT] The step budget for this round is used up; tools are no longer available. Write a short "
            "progress update to the participants: what you found so far (with the evidence) and what is still open. "
            "Facts recorded by the platform (authoritative; report them exactly):\n" + _work_facts(case_id) + "\n"
            "Never say tests passed or a PR exists unless listed above. If work remains, say you are continuing "
            "automatically; do not ask the user to approve or nudge you.")})
        try:
            resp = llm.chat(messages, None)
            _log_llm(case_id, turn_id, resp.model, resp)
            final = (resp.content or "").strip()
        except LLMError as e:
            _log_llm(case_id, turn_id, getattr(llm, "model", "?"), error=str(e))
        exhausted = bool(final)  # continue automatically only if the model is still responding
        if not final:
            db.update_case(case_id, needs_human=1)
            db.notify("role:pm", f"Agent reached its step budget on case #{case_id}; a human may need to take a look.", case_id)
            final = ("I've spent my step budget for this round without reaching a conclusion. Everything I found is "
                     "in the activity log, and I've flagged the case for a human to review. Reply here to let me continue.")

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
            _log_llm(case_id, turn_id, resp.model, resp)
            final = (resp.content or "").strip()
        except LLMError as e:
            _log_llm(case_id, turn_id, getattr(llm, "model", "?"), error=str(e))
        if _is_tool_call_text(final):
            final = None
        final = final or "I've updated the case (see the activity log for details)."

    db.add_message(case_id, "agent", final, author_id="agent", meta={"turn_id": turn_id, "steps": steps})
    db.audit("turn.end", {"steps": steps, "trigger": trigger}, case_id=case_id, turn_id=turn_id)
    return exhausted
