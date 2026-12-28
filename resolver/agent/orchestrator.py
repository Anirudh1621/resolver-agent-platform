"""The agent loop.

One *turn* = the agent reacting to new input on a case (a user message, a human action such as an approval,
or a due follow-up). Within a turn the model decides which tools to call, in what order, and when to reply;
nothing about the path is hard-coded. The orchestrator only enforces budgets, safety and persistence:
  - per-case lock (one turn at a time; input that arrives mid-turn triggers another turn afterwards)
  - step and wall-clock budgets per turn, loop detection for repeated identical calls
  - LLM failures -> input is kept, case retried with back-off (or not at all when retrying cannot help)
  - every reply is checked against the recorded state before it is sent (resolver/claims.py): contradictions are
    rewritten once by the model and, if they remain, replaced by a reply made of recorded facts only. On an unsolved
    problem a sentence that could be taken for a result is rewritten in the same step, or taken out
  - an answer without text does not end the work: the model is asked once more, or the next round goes on
  - when a round ends: an exhausted repair is handed to engineering, and a waiting case gets a scheduled check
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

from resolver import claims, config, db, delivery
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
FIX_TOOLS = {"propose_fix", "run_tests", "verify_fix", "open_pull_request", "escalate_to_engineering", "correct_test"}
MAX_BACKOFF_S = 3600
DECIDE_BY_STEP = 4      # a likely duplicate nobody has judged is brought up once more after this many steps
REMIND_AFTER = 3        # and a refused action after this many further steps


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
            exhausted = _run_turn_once(case_id, trigger, continuations < config.settings.max_continuations)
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
                if exhausted:  # out of rounds too: do what a normal end of a round does
                    tools_fix.settle(case_id, None)
                    last = db.q1("SELECT content FROM messages WHERE case_id=? AND author_type='agent' ORDER BY id DESC", (case_id,))
                    tools_product.ensure_followup(case_id, last["content"] if last else "", None)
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
    prs = db.q("SELECT id, status, live_check FROM pull_requests WHERE case_id=?", (case_id,))
    escalations = db.q("SELECT id, status FROM tickets WHERE case_id=? AND kind='bug_escalation'", (case_id,))
    lines = []
    for a in attempts:
        v = db.q1("SELECT status, summary FROM verifications WHERE attempt_id=? ORDER BY id DESC", (a["id"],))
        lines.append(f"- Fix attempt #{a['attempt_no']}: tests {a['test_status']}; regression test "
                     f"{(a['regression'] or {}).get('status', 'not_run').replace('_', ' ')}; outcome "
                     + (f"verification {v['status']} ({v['summary'][:160]})" if v else "not verified"))
    lines = lines or ["- No fix attempts."]
    lines += [f"- PR-{p['id']}: {p['status']}" + (" (deployed to production)" if p["status"] == "merged" else
                                                   " (was deployed, then removed from production by a reset: NOT installed now)"
                                                   if p["status"] == "reverted" else " (NOT deployed)")
              + (f"; live check after the deployment: {p['live_check']['status']} ({p['live_check'].get('summary', '')[:200]})"
                 if p["live_check"].get("status") else "") for p in prs] \
        or ["- No pull request has been opened. Nothing was deployed."]
    lines += [f"- Escalated to engineering: TKT-{t['id']} ({t['status']})" for t in escalations]
    return "\n".join(lines)


def _reminders(case_id: int, step: int, refused: dict, said: set[str]) -> str:
    """Notes about something the agent left open, each at most once per round. They are added to a tool result, so they cost no extra call."""
    notes = []
    if step >= DECIDE_BY_STEP and "duplicate" not in said:
        said.add("duplicate")
        if undecided := tools_case.undecided_match(case_id):
            notes.append(f"not decided yet: {undecided}")
    for name, (at, why) in list(refused.items()):
        if step - at >= REMIND_AFTER and name not in said:
            said.add(name)
            notes.append(f"{name} was refused {step - at} steps ago, so nothing was recorded: {why[:400]} Do it correctly now if it is still "
                         f"needed, and never report it as done.")
    return "".join(f"\n\n[NOTE FROM SYSTEM: {n}]" for n in notes)


def _compare_with_records(case_id: int, problems: list) -> str:
    """The recorded facts a reply is compared with before anyone reads it, and the sentences that contradict them."""
    ask = ("compare it with these facts recorded by the platform (authoritative):\n" + _work_facts(case_id)
           + "".join(f"\n- {i['text']}." for i in claims.status_items(case_id))
           + "\nIf your reply claims anything these facts contradict (tests passing, a pull request existing, a merge or "
             "deployment, the problem being fixed, an approval requested or given, somebody contacted), rewrite it so it "
             "is accurate.")
    if problems:
        ask += "\nThese sentences are wrong and must be corrected or left out:" + "".join(
            f"\n- \"{p.sentence[:240]}\" (" + ("a reader can take this for a result, and it is not recorded: " if p.unclear else "") + f"{p.reason})" for p in problems)
    if any(p.unclear for p in problems):
        ask += ("\nThe problem is not solved. Say only what you found (with figures, dates or the cause), what you did, what is still open and what "
                "happens next. Say nothing about the service being right, and nothing for other people that they did not write here.")
    return ask


def _not_finished(case_id: int, resp, text: str, asked: set[str]) -> str:
    """Why an answer without a tool call does not end the round yet, or an empty text. Each reason is given at most once per round, and
    the extra call counts as a step, so this can never loop. A reply that is held back is compared with the records in the same call."""
    empty = not text or _is_tool_call_text(text)
    if empty and "empty" not in asked:
        asked.add("empty")
        db.audit("turn.empty_answer", {"text": text[:300], "finish_reason": resp.finish_reason}, case_id=case_id, ok=False)
        return ("[SYSTEM EVENT] Your last answer had no text and no valid tool call. If work is left, do the next step now with a tool. Otherwise "
                "write your reply to the participants in plain language (no code, no tool calls): what you did and what happens next.")
    why = ""
    if not empty and "unsubmitted" not in asked and (a := tools_fix.unsubmitted(case_id)):
        asked.add("unsubmitted")
        why = (f"[SYSTEM CHECK] Your reply was not sent yet. Repair attempt #{a['attempt_no']} has passed every check, but it is not submitted for "
                f"review, so nobody can approve it. Call open_pull_request(attempt_id={a['id']}, ...) now. If there is a reason not to, "
                f"write your reply again and give that reason.")
    elif not empty and "blocked" not in asked and (a := tools_fix.dead_end(case_id)):
        asked.add("blocked")
        why = (f"[SYSTEM CHECK] Your reply was not sent yet. Repair attempt #{a['attempt_no']} is blocked: {a['failure']['detail']}. Another attempt "
                f"cannot change that, and engineering has not been told. Call escalate_to_engineering now with your findings. If there is a "
                f"reason not to, write your reply again and give that reason.")
    return f"{why}\nBefore you write it, {_compare_with_records(case_id, claims.check(case_id, claims.strip_labels(text), for_reader=True))}" if why else ""


def _facts_reply(case_id: int, continuing: bool, answered: bool) -> str:
    """Closes a round for a model that wrote nothing: recorded facts only, so a verified repair is never called 'no conclusion'."""
    lead = ("I used up the step budget for this round" + (" before I could write a summary." if answered else
            ", and the AI model did not answer when I asked it for a summary."))
    return (f"{lead} {claims.safe_reply(case_id)}\n\n"
            + ("I am continuing automatically." if continuing else
               "A person has been asked to take a look. Everything I found is on the case. Reply here to let me continue."))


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


def _review_reply(llm, messages: list[dict], case_id: int, turn_id: str, draft: str, after_fix: bool) -> str:
    """Compare the draft with the recorded state before anyone reads it.

    At most one extra model call, and none for an ordinary reply without a finding. It happens after fix work (small
    models sometimes report a fix as done while every attempt failed), when a sentence contradicts the records, or when
    a business user would get code and file names. The model keeps what is right and corrects the rest. A contradiction
    that survives the rewrite never reaches the reader: they get the recorded facts instead. A sentence that only could be
    taken for a result is taken out, and the recorded step stands in its place."""
    if config.settings.record_only_bugs and claims.business_audience(case_id):
        from resolver.repair_status import project
        snapshot = claims.state(case_id)
        if claims.open_problem(snapshot):
            # The progress card where one exists; otherwise (a complaint nobody classified yet, no attempt) the recorded
            # step that claims.progress() names. Neither invents a classification or a repair, and neither asks the model.
            if status := project(snapshot):
                stage, reply = status.stage, status.reply()
            else:
                stage, sentence = claims.progress(snapshot)
                reply = f"Not solved yet: {sentence}."
            db.audit("turn.record_only", {"stage": stage}, case_id=case_id, turn_id=turn_id)
            return reply
    draft = claims.strip_labels(draft)
    problems = claims.check(case_id, draft, for_reader=True)
    jargon = claims.technical_terms(draft) if claims.business_audience(case_id) else []
    if not (problems or jargon or (after_fix and config.settings.fact_check_replies)):
        return _complete(case_id, draft)
    ask = "[SYSTEM CHECK] Before your reply is sent, " + _compare_with_records(case_id, problems)
    if jargon:
        ask += ("\nThe reader is a business user. Say it in plain words, without " + "; ".join(jargon[:4])
                + ". Keep the figures, dates and references such as TKT-5.")
    if missing := claims.left_out(case_id, draft):
        ask += "\nThe reader has to learn this, so say it in your own words: " + " ".join(missing)
    messages.append({"role": "user", "content": ask + "\nOtherwise return it unchanged. Output only the reply text."})
    checked = ""
    try:
        resp = llm.chat(messages, None)
        _log_llm(case_id, turn_id, resp.model, resp, purpose="fact_check")
        checked = claims.strip_labels(resp.content or "")
    except LLMError as e:
        _log_llm(case_id, turn_id, getattr(llm, "model", "?"), error=e, purpose="fact_check")
    if not checked or _is_tool_call_text(checked):
        checked = draft
    if checked != draft:
        db.audit("turn.reply_fact_checked", {"changed": True, "draft": draft[:600]}, case_id=case_id, turn_id=turn_id)
    left = claims.check(case_id, checked, for_reader=True)
    if left:
        kept = "" if any(not p.unclear for p in left) else claims.without(checked, left)
        replaced = not claims.says_something(kept)
        db.audit("claims.contradiction", {"where": "reply", "replaced": replaced, "draft": checked[:1500], "removed": [
            {"said": p.sentence[:300], "because": p.reason} for p in left]},
            case_id=case_id, turn_id=turn_id, actor_type="system", actor_id="platform", ok=False)
        return claims.safe_reply(case_id) if replaced else _complete(case_id, kept, taken_out=True)
    return _complete(case_id, checked)


def _complete(case_id: int, reply: str, taken_out: bool = False) -> str:
    """Add what the reader has to know and the reply leaves out. The sentences come from the records, not from the model."""
    return "\n\n".join([reply, *claims.left_out(case_id, reply, taken_out)])


def _run_turn_once(case_id: int, trigger: str, may_continue: bool = False) -> bool:
    """Run one turn. Returns True if the turn used up its step or time budget. `may_continue`: another round follows in that case."""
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
    ctx = registry.ToolContext(case_id=case_id, turn_id=turn_id)
    seen: Counter = Counter()
    used_tools: set[str] = set()
    refused: dict[str, tuple[int, str]] = {}  # actions that were refused and not done since
    said, asked = set(), set()                # reminders given and questions put to the model in this round
    held = None                               # a draft that was held back and compared with the records, with no repair work since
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
            resp = llm.chat(messages, registry.specs(registry.offered_for_case(case_id)))  # follows the case's stage
        except LLMError as e:
            _log_llm(case_id, turn_id, getattr(llm, "model", "?"), error=e)
            _record_llm_failure(case_id, turn_id, e, steps)
            return False
        _log_llm(case_id, turn_id, resp.model, resp)

        if db.fault_enabled("malformed_tool_args") and resp.tool_calls and steps == 1:
            tc = resp.tool_calls[0]  # simulate the model emitting broken JSON arguments
            tc.parse_error, tc.arguments = "invalid JSON arguments: Expecting ',' delimiter", None

        if resp.tool_calls or (resp.content or "").strip():  # an empty message must not be sent back: some providers refuse it
            messages.append(resp.assistant_message)
        if not resp.tool_calls:
            final = (resp.content or "").strip()
            if steps < s.max_agent_steps and (why := _not_finished(case_id, resp, final, asked)):
                held = final if why.startswith("[SYSTEM CHECK]") else held
                messages.append({"role": "user", "content": why})
                continue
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
                held = None if call.name in FIX_TOOLS else held
                if ok:
                    refused.pop(call.name, None)
                elif call.name in registry.TOOLS and registry.TOOLS[call.name].risk != "read":
                    refused[call.name] = (steps, result)
            messages.append({"role": "tool", "tool_call_id": call.id, "name": call.name, "content": result})
        messages[-1]["content"] += _reminders(case_id, steps, refused, said)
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
        final, over = None, db.get_case(case_id)["status"] in delivery.TERMINAL
        try:
            resp = llm.chat(messages, None)
            _log_llm(case_id, turn_id, resp.model, resp, purpose="wrap_up")
            exhausted = not over  # continue only if work is left and the model still responds, with or without a text
            final = (resp.content or "").strip()
            if not final or _is_tool_call_text(final):  # it wanted to go on working: that is what the next round is for
                db.audit("turn.empty_answer", {"text": final[:300], "finish_reason": resp.finish_reason, "wanted": [
                    c.name for c in resp.tool_calls]}, case_id=case_id, turn_id=turn_id, ok=False)
                final = None
        except LLMError as e:
            _log_llm(case_id, turn_id, getattr(llm, "model", "?"), error=e, purpose="wrap_up")
        if not final and over:
            final = claims.safe_reply(case_id)
        elif not final:
            continuing = exhausted and may_continue
            if not continuing:
                db.update_case(case_id, needs_human=1)
                db.notify("role:pm", f"Agent reached its step budget on case #{case_id}; a human may need to take a look.", case_id)
            final = _facts_reply(case_id, continuing, answered=exhausted)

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
        if not final or _is_tool_call_text(final):
            final = claims.safe_reply(case_id)

    if not exhausted:  # the round is really over: make the records final before the reply is compared with them
        tools_fix.settle(case_id, turn_id)
        tools_product.ensure_followup(case_id, final, turn_id)
    if held and final != held:
        db.audit("turn.reply_fact_checked", {"changed": True, "draft": held[:600]}, case_id=case_id, turn_id=turn_id)
    final = _review_reply(llm, messages, case_id, turn_id, final, bool(used_tools & FIX_TOOLS) and not budget_hit and not held)
    if not exhausted:
        tools_product.ensure_followup(case_id, final, turn_id)
    # The recorded state is stored with the reply, so the reader sees facts next to the AI's words.
    last = db.q1("SELECT content FROM messages WHERE case_id=? AND author_type='agent' ORDER BY id DESC", (case_id,))
    if not (budget_hit and last and last["content"] == final):  # two silent rounds must not post the same facts twice
        db.add_message(case_id, "agent", final, author_id="agent",
                       meta={"turn_id": turn_id, "steps": steps, "status": claims.status_items(case_id)})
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
