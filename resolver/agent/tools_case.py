"""Tools that maintain the case's structured memory: facts, classification, status, knowledge."""
import hashlib

from resolver import access, auth, claims, config, confirmation, db, delivery, duplicates, knowledge, statements
from resolver.agent.registry import MAX_NOTE_CHARS, ToolContext, ToolError, as_json, tool

CATEGORIES = ["bug", "new_feature", "enhancement", "config_or_operational", "duplicate", "unclear"]
AGENT_STATUSES = ["gathering_info", "investigating", "fixing", "awaiting_review", "awaiting_approval",
                  "in_progress", "awaiting_validation", "resolved", "escalated", "reopened"]


def _case(ctx: ToolContext) -> dict:
    case = db.get_case(ctx.case_id)
    if not case:
        raise ToolError(f"case {ctx.case_id} not found")
    return case


def take_up(ctx: ToolContext, status: str) -> None:
    """The status for work the agent starts. Called before anything about that work is recorded."""
    with db.tx():
        if why := confirmation.settled(case := _case(ctx)) or linked(case):
            raise ToolError(why)
        db.update_case(ctx.case_id, status=status)


def linked(case: dict) -> str | None:
    """A case that is linked to another one carries no work of its own, until it is reopened on purpose."""
    return ("this case is linked as a duplicate, so the work belongs to the other case. Only if that link is wrong: set 'reopened' first, "
            "with the difference as the reason") if case["status"] == "duplicate" else None


def event(ctx: ToolContext, text: str) -> None:
    """Visible timeline note in the conversation (not addressed to anyone)."""
    db.add_message(ctx.case_id, "event", text, author_id="agent")


@tool("update_case_record", """
Persist what you have learned so it is remembered across turns and conversations (your only durable memory
besides the visible conversation). Record each confirmed fact with its source (user id, 'logs', 'database',
'code', 'knowledge:<id>'). Facts with an existing key are updated and the previous value is kept in history.
open_questions replaces the full list of still-unanswered questions. Never record guesses as facts.""",
      {
          "title": {"type": "string", "description": "Short, specific case title"},
          "summary": {"type": "string", "description": "Current understanding of the problem in 2-4 sentences"},
          "facts": {"type": "array", "items": {"type": "object", "properties": {
              "key": {"type": "string"}, "value": {"type": "string"}, "source": {"type": "string"}},
              "required": ["key", "value", "source"]}},
          "open_questions": {"type": "array", "items": {"type": "string"}},
          "priority": {"type": "string", "enum": ["low", "medium", "high", "critical", "unknown"]},
      }, risk="case_write")
def update_case_record(ctx, title=None, summary=None, facts=None, open_questions=None, priority=None):
    case = _case(ctx)
    changes = {}
    if title:
        # everyone on the case reads it, on every page; a title without a verb ("Dashboard total too low") only names the topic
        if wrong := claims.check(ctx.case_id, title, for_reader=statements.has_verb(title)):
            raise ToolError(f"nothing was saved: the title says something the records do not show ({wrong[0].reason})")
        changes["title"] = title[:120]
    if summary is not None:  # read again in every later round, and shown to staff: a false claim must not live on here
        changes["summary"] = claims.clean(ctx.case_id, summary, "case summary", turn_id=ctx.turn_id, for_reader=True)
    if priority:
        changes["priority"] = priority
    if open_questions is not None:
        changes["open_questions"] = [claims.clean_note(ctx.case_id, str(q), "open question", turn_id=ctx.turn_id) for q in open_questions]
    unchecked = []
    if facts:
        stored = case["facts"] or {}
        for f in facts:
            f = {**f, "value": claims.clean_note(ctx.case_id, str(f["value"]), "case fact", turn_id=ctx.turn_id)}
            if (missing := _source_not_used(ctx.case_id, f["source"])):
                f = {**f, "source": f"{f['source']} (not checked in this case)"}
                unchecked.append(f"{f['key']}: {missing}")
            key = f["key"].strip().lower().replace(" ", "_")
            prev = stored.get(key)
            entry = {"value": f["value"], "source": f["source"], "at": db.now()}
            if prev and prev["value"] != f["value"]:
                entry["previous"] = (prev.get("previous") or []) + [{k: prev[k] for k in ("value", "source", "at")}]
            elif prev:
                entry["previous"] = prev.get("previous") or []
            stored[key] = entry
        changes["facts"] = stored
    db.update_case(ctx.case_id, **changes)
    case = _case(ctx)
    out = {"saved": True, "facts_known": sorted(case["facts"].keys()), "open_questions": case["open_questions"]}
    if unchecked:
        out["warning"] = ("saved, but marked as not checked, because the named source was not used in this case: "
                          + "; ".join(unchecked) + ". Check it, or say that it comes from documentation.")
    if summary is not None and case["summary"] != summary:
        out["warning"] = " ".join(filter(None, [out.get("warning"), "part of the summary contradicts the records and was taken out: "
                                                + case["summary"]]))
    return out


# A fact may name a source the agent never opened ("logs"). It is kept, but labelled, so nobody reads it as evidence.
_SOURCE_TOOLS = {"log": ("read_logs",), "database": ("query_database", "describe_database"), "code": ("read_source_file", "search_code"),
                 "config": ("read_source_file", "search_code"), "api": ("call_service_api",)}


def _source_not_used(case_id: int, source: str) -> str:
    low = source.lower()
    for word, tools in _SOURCE_TOOLS.items():
        if low.startswith(word) or low == word + "s":
            marks = ",".join("?" for _ in tools)
            if not db.q1(f"SELECT 1 FROM audit_log WHERE case_id=? AND ok=1 AND action IN ({marks})",
                         (case_id, *[f"tool.{t}" for t in tools])):
                return f"no successful call to {' or '.join(tools)}"
    return ""


@tool("set_classification", """
Set or revise the case classification. Always give a rationale grounded in evidence. Call again whenever new
information changes your view (the full history is kept and shown to humans). Use 'unclear' until you have
enough information. category 'duplicate' must be set via mark_duplicate instead.""",
      {
          "category": {"type": "string", "enum": CATEGORIES},
          "confidence": {"type": "number", "description": "0.0 - 1.0"},
          "rationale": {"type": "string"},
          "evidence": {"type": "array", "items": {"type": "string"}},
      }, ["category", "confidence", "rationale"], risk="case_write")
def set_classification(ctx, category, confidence, rationale, evidence=None):
    case = _case(ctx)
    rationale = claims.clean(ctx.case_id, rationale, "classification", turn_id=ctx.turn_id, for_reader=True)
    cls = case["classification"] or {}
    prev = cls.get("category")
    history = cls.get("history", [])
    last_human = next((h for h in reversed(history) if h.get("by", "agent") != "agent"), None)
    entry = {"category": category, "confidence": max(0.0, min(1.0, float(confidence))), "rationale": rationale,
             "evidence": [claims.clean_note(ctx.case_id, str(e), "evidence", turn_id=ctx.turn_id) for e in evidence or []], "at": db.now(), "by": "agent"}
    history.append(entry)
    db.update_case(ctx.case_id, classification={**entry, "history": history})
    note = ""
    if prev and prev != category:
        db.audit("case.reclassified", {"from": prev, "to": category, "rationale": rationale},
                 case_id=ctx.case_id, turn_id=ctx.turn_id, actor_type="agent", actor_id="agent")
        event(ctx, f"Classification revised: {prev} -> {category}. Reason: {rationale}")
        if last_human and last_human["category"] != category:
            db.notify(last_human["by"], f"Agent re-classified case #{ctx.case_id} to {category} after you set "
                                        f"{last_human['category']}. Reason: {rationale}", ctx.case_id)
            note = f" A human ({last_human['by']}) had set '{last_human['category']}'; they were notified of your change."
    elif not prev:
        event(ctx, f"Classified as {category} (confidence {entry['confidence']:.0%}). {rationale}")
    if category not in ("unclear", "duplicate") and entry["confidence"] < 0.5:
        note += (" Confidence is low: keep gathering evidence and confirm with the requester before acting on it "
                 "(code changes need a bug classification with confidence >= "
                 f"{config.settings.min_fix_confidence:.0%}).")
    return f"classification set to {category}.{note}"


@tool("set_status", """
Move the case through its workflow. Guards are enforced: 'resolved' requires no open pull requests, pending
approvals or unfinished tickets. Use 'awaiting_validation' when a fix/answer has been delivered and you have asked the
requester to confirm it solved their problem; put the answer in resolution. A business requester's case can only become
'resolved' after they confirm: either they press "Yes, it's solved" (which resolves it), or you pass
confirmation_message_id = the id of their later message that plainly says it is solved. A question, thanks, doubt or a
condition is no confirmation: the case stays open. They confirm exactly the answer they were asked about; for another
answer, set awaiting_validation again. Use 'reopened' when the requester reports the delivered solution did not work. A
repair that was rejected or never deployed cannot be confirmed: prepare a corrected one. Only if the problem is answered in
another way, say how in instead_of_repair.""",
      {
          "status": {"type": "string", "enum": AGENT_STATUSES},
          "reason": {"type": "string"},
          "resolution": {"type": "string", "description": "For 'awaiting_validation' (the requester sees and confirms it) and 'resolved': "
                         "what was done and why it solves the problem"},
          "confirmation_message_id": {"type": "integer",
                                      "description": "for 'resolved' on a requester's case: their confirming message"},
          "instead_of_repair": {"type": "string", "description": "only when this case has a repair that was not deployed and the "
                                "problem is answered without it: what the requester gets instead (an explanation, a workaround, a setting "
                                "change), in plain words. The platform shows it to them and says that the repair is not installed"},
      }, ["status", "reason"], risk="case_write")
def set_status(ctx, status, reason, resolution=None, confirmation_message_id=None, instead_of_repair=None):
    case = _case(ctx)
    instead = _checked_other_answer(ctx, instead_of_repair) if instead_of_repair and status in ("awaiting_validation", "resolved") else None
    if case["status"] in ("closed", "duplicate") and status != "reopened":
        raise ToolError(f"case is {case['status']}; only 'reopened' is allowed")
    if status == "awaiting_review" and delivery.merged_repair(ctx.case_id) and not db.q1(
            "SELECT 1 FROM pull_requests WHERE case_id=? AND status='open'", (ctx.case_id,)):
        raise ToolError("the repair request is already merged, so nothing is waiting for a review. The platform sets the status after "
                        "a merge itself")
    if status == "awaiting_validation":
        if why := delivery.not_ready(ctx.case_id, answered=bool(instead)):
            raise ToolError(f"the requester cannot be asked to confirm yet: {why}{_other_way(ctx.case_id)}")
        case = _case(ctx)  # the check may just have moved it
    owned = confirmation.requester_owned(case)
    if status == "resolved":
        if not owned and not resolution:
            raise ToolError("'resolution' is required when resolving")
        # a requester has to be asked about another answer first, so only staff's own cases can be answered and resolved in one step
        if blockers := delivery.blockers(ctx.case_id, answered=bool(instead) and not owned):
            raise ToolError("cannot resolve yet: " + "; ".join(blockers) + _other_way(ctx.case_id))
    # Both texts are shown to the requester, and a resolution becomes knowledge for later cases.
    facts = {**claims.state(ctx.case_id), "case_status": status}
    reason = claims.clean(ctx.case_id, reason, "status reason", turn_id=ctx.turn_id, st=facts, for_reader=True)
    if status == "resolved" and owned:
        return _resolve_confirmed(ctx, case, reason, resolution, confirmation_message_id, instead)
    wrong = claims.check(ctx.case_id, resolution, facts, for_reader=True) if resolution else []
    unsupported = bool(wrong) and not claims.says_something(claims.without(resolution, wrong))
    resolution = resolution and claims.clean(ctx.case_id, resolution, "resolution", turn_id=ctx.turn_id, st=facts, for_reader=True)
    if unsupported:                                       # it stands above the button "Yes, it's solved": no note about a removal, but the truth
        resolution = claims.NO_ANSWER
    with db.tx():
        now = _case(ctx)
        if status != "reopened" and (why := confirmation.settled(now)):
            raise ToolError(why)
        if now["status"] != case["status"]:
            raise ToolError(f"the case changed in the meantime: it is {now['status']} now. Read the case file before you decide again")
        out = _change_status(ctx, case, status, reason, resolution, instead)
    if status == "resolved":
        db.notify(case["requester_id"], f"Case #{ctx.case_id} resolved: {knowledge.excerpt(resolution, 200)}", ctx.case_id)
        notify_linked_duplicates(ctx.case_id, "resolved")
    if unsupported:
        out += (f". WARNING: your resolution was not used, because the records do not show it ({wrong[0].reason}). The requester reads that no solution is recorded. "
                "Send a better one: what they can do, or what was found. If somebody else did the work, it needs a finished ticket")
    return out


def _change_status(ctx, case: dict, status: str, reason: str, resolution: str | None, instead: str | None) -> str:
    """The status, its audit entry and its timeline lines, together. Runs in the caller's transaction."""
    asked, answer = {}, resolution
    if status == "awaiting_validation":
        if why := delivery.not_ready(ctx.case_id, answered=bool(instead), check=False):  # again: something may have come up since
            raise ToolError(f"the requester cannot be asked to confirm yet: {why}{_other_way(ctx.case_id)}")
        # A confirmation must come after this point in the conversation, and it counts for this proposal only.
        what = delivery.proposal(ctx.case_id, resolution or "", instead)
        if case["status"] == status and what == confirmation.asked(ctx.case_id)["proposal"]:
            return "status is still awaiting_validation: the requester was already asked about exactly this answer"
        asked = {"last_message_id": db.q1("SELECT MAX(id) AS id FROM messages WHERE case_id=?", (ctx.case_id,))["id"], "proposal": what}
        answer = what["text"]
    if instead and (missing := delivery.undelivered(ctx.case_id)):  # the requester reads what they are asked to confirm, and what not
        delivery.record_other_answer(ctx.case_id, instead, ctx.turn_id)
        event(ctx, f"{missing[0].upper()}{missing[1:]}. Offered instead: {instead}")
        shown = ""
    else:
        shown = f" Answer to confirm: {resolution}" if asked and resolution and answer == resolution else ""
    db.update_case(ctx.case_id, status=status, **({"resolution": answer} if asked or status == "resolved" else {}),
                   **({"needs_human": 0} if status == "reopened" else {}))
    if status == "reopened" and case["duplicate_of"]:
        _unlink(ctx, case, reason)
    if status == "reopened":
        db.audit("case.reopened", {"text": reason[:500]}, case_id=ctx.case_id, turn_id=ctx.turn_id, actor_type="agent", actor_id="agent")
    db.audit("case.status", {"from": case["status"], "to": status, "reason": reason, **asked}, case_id=ctx.case_id, turn_id=ctx.turn_id,
             actor_type="agent", actor_id="agent")
    if status != case["status"]:
        event(ctx, f"Status: {case['status']} -> {status}. {reason}{shown}")
    elif shown:
        event(ctx, f"The answer has changed, so an earlier confirmation does not count for it.{shown}")
    if status == "resolved":
        confirmation.publish(case, resolution)
    return f"status is now {status}"


def _unlink(ctx, case: dict, reason: str) -> None:
    """The link to another report was wrong, says the agent. That is a dismissal as well, so the same rule applies: without a confirmed
    difference the match is open again, and linking and unlinking is no way around it."""
    original = db.get_case(case["duplicate_of"])
    db.update_case(ctx.case_id, duplicate_of=None)
    if original:
        duplicates.record(ctx.case_id, original, reason[:MAX_REASON], _score(case, original), True, ctx.turn_id)


def _resolve_confirmed(ctx, case: dict, reason: str, resolution: str | None, message_id: int | None, instead: str | None) -> str:
    """A requester's case is resolved by the requester's confirmation, not by the agent's own judgement (confirmation.py)."""
    try:
        text = confirmation.complete(ctx.case_id, auth.get_user(case["requester_id"]), by_agent=True, message_id=message_id,
                                     new_answer=instead, reason=reason, turn_id=ctx.turn_id)
    except confirmation.NotConfirmed as e:
        raise ToolError(str(e))
    db.notify(case["requester_id"], f"Case #{ctx.case_id} resolved: {knowledge.excerpt(text, 200)}", ctx.case_id)
    notify_linked_duplicates(ctx.case_id, "resolved")
    return "status is now resolved" + ("" if not resolution or confirmation.same(resolution, text) else
                                       f". The resolution is the answer they confirmed, not your new text: {knowledge.excerpt(text, 300)}")


def _item_part(item: dict, part: int, limit: int) -> str:
    """One page of an item. The pages join up exactly: their size depends only on the item and the limit, and the longest
    possible line above the text and note below it always have room, so the general limit never cuts into a page."""
    body, title = item["content"], item["title"]
    digits = len(str(len(body)))  # there are at most as many parts as characters
    room = limit - MAX_NOTE_CHARS - len(" [part  of , go on with part ]\n") - 3 * digits
    state = item["status"] + (f" by {item['superseded_by']}" if item["superseded_by"] else "")
    head = f"{item['id']} ({item['kind']}, {state}, updated {item['updated_at']})"
    if room - len(head) < 40:
        raise ToolError(f"the limit of {limit} characters for an answer is too small to read {item['id']}")
    space = min(200, (room - len(head) - 2) // 2)  # at least half of the rest is for the text
    head += f": {title}" if len(title) <= space else f": {knowledge.excerpt(title, space)}" if space >= 60 else " (title left out)"
    size = room - len(head)
    parts = max(1, -(-len(body) // size))
    if not 1 <= part <= parts:
        raise ToolError(f"{item['id']} has {parts} part(s)")
    more = f", go on with part {part + 1}" if part < parts else ""
    return f"{head} [part {part} of {parts}{more}]\n{body[(part - 1) * size:part * size]}"


@tool("search_knowledge", """
Search organisational knowledge: policies (authoritative business/compliance rules), product docs, past bugs,
historical PRDs, resolved cases and lessons learned from human corrections. Results include status/authority/
updated date: prefer active, higher-authority, newer items and say so explicitly when sources conflict.
Long items are shortened ("characters left out"): read one completely with item_id before you rely on it.""",
      {"query": {"type": "string"},
       "kinds": {"type": "array", "items": {"type": "string", "enum": ["policy", "doc", "past_bug", "prd", "case_resolution", "lesson"]}},
       "item_id": {"type": "string", "description": "instead of query: the id of one item, e.g. CASE-12"},
       "part": {"type": "integer", "description": "of a very long item, from 1"}}, [])
def search_knowledge(ctx, query="", kinds=None, item_id=None, part=1):
    allow, limit = access.knowledge_filter_for_case(ctx.case_id), config.settings.tool_result_max_chars
    if item_id:
        item = knowledge.item(item_id.strip(), allow)
        if not item:
            raise ToolError(f"there is no item '{item_id}'. Take the id from a search result")
        return _item_part(item, part, limit)
    if not query.strip():
        raise ToolError("pass a query, or the item_id of one item")
    found = knowledge.search(query, kinds, k=5, allow=allow, chars=None)
    shown = [{**r, "content": knowledge.preview(r)} for r in found]
    if _shrink(shown, found, limit) > limit:  # long reference numbers can outweigh the solutions: then the ranking details give way
        shown = [{k: v for k, v in r.items() if k != "signals"} | {"content": knowledge.preview(r)} for r in found]
        _shrink(shown, found, limit)
        best, left = shown, []
        while len(best) > 1 and len(as_json(shown)) > limit:  # only with a small limit: whole results, and it says which ones
            left.insert(0, best.pop()["id"])
            shown = best + [{"left_out_for_length": left, "note": "read one with item_id, or narrow the query"}]
    return shown or "no matching knowledge"


def _shrink(shown: list[dict], found: list[dict], limit: int) -> int:
    """Shorten the contents until the results fit: the lower ranks give way first. Returns the size."""
    for chars in (700, 260):
        for i in range(len(found) - 1, -1, -1):
            if len(as_json(shown)) > limit:
                shown[i]["content"] = knowledge.preview(found[i], chars)
    return len(as_json(shown))


# ------------------------------------------------------------------ duplicates

DONE_STATUSES = ("closed", "resolved", "duplicate")
MAX_REASON = 600


def match_ref(case_id: int, other: dict) -> str:
    """A stand-in for a confidential case's number: usable by the tools on this case, meaningless to everyone else."""
    return "match-" + hashlib.sha256(f"{case_id}:{other['id']}:{other['created_at']}".encode()).hexdigest()[:8]


def redact_matches(case_id: int, rows: list[dict]) -> list[dict]:
    """Confidential cases lose their number before anything reaches the model, whose words the requester reads."""
    out = []
    for row in rows:
        if row.get("confidential"):
            other = db.get_case(row["case_id"])
            row = {"ref": match_ref(case_id, other), **{k: v for k, v in row.items() if k != "case_id"}}
        out.append(row)
    return out


def _names(case_id: int, rows: list[dict]) -> str:
    return "; ".join((f"case #{r['case_id']} \"{r['title']}\"" if "case_id" in r else f"match_ref '{r['ref']}' (confidential)")
                     + f", similarity {r['score']}" for r in redact_matches(case_id, rows))


def _resolve_match(case_id: int, original_case_id, ref: str | None) -> dict:
    """The case the agent means. A reference counts more than the number of its own case, which small models like to add.
    Between a reference and the number of another case nothing is guessed: linking has consequences for other people."""
    case, ref = db.get_case(case_id), (ref or "").strip()
    by_ref = next((c for c in db.q("SELECT * FROM cases WHERE id != ?", (case_id,)) if match_ref(case_id, c) == ref), None) if ref else None
    number = original_case_id if original_case_id != case_id else None
    if by_ref and number and not (number == by_ref["id"] and access.audience_may_see_case(case, by_ref)):
        # always the same answer, right number or not: it must not reveal which case a reference stands for
        raise ToolError(f"nothing was recorded: pass only match_ref '{ref}', without original_case_id")
    other = by_ref or (db.get_case(number) if number and not ref else None)
    if not other:
        why = (f"there is no case with match_ref '{ref}'" if ref else f"there is no case #{number}" if number else
               f"#{case_id} is this case's own number" if original_case_id else "original case not found")
        open_matches = _names(case_id, strong_matches(case_id))
        raise ToolError(f"nothing was recorded: {why}. Pass original_case_id with the number of the OTHER case, or only match_ref for a "
                        f"confidential case" + (f". Open here: {open_matches}" if open_matches else ""))
    if other["is_example"] != case["is_example"]:
        raise ToolError("that is a labelled example case, not real work: the two are never linked")
    return other


def strong_matches(case_id: int) -> list[dict]:
    """Older, still open cases that very likely describe the same problem, as long as no difference is confirmed."""
    case = db.get_case(case_id)
    if not case or case["status"] == "duplicate":
        return []
    answers, found = duplicates.answers(case_id), {}
    # Compared twice: as the cases are described now, and as they were reported. A new title or a long summary must not hide a match, and
    # neither must a number of older, solved reports that are even more similar (so all of them are looked at).
    for text, original in ((f"{case['title']} {case['description']}", False), (knowledge.as_reported(case), True)):
        for r in knowledge.similar_cases(text, exclude_case_id=case_id, k=None, allow=access.case_filter_for_case(case_id), hidden="redact", original=original):
            if r["case_id"] not in found or r["score"] > found[r["case_id"]]["score"]:
                found[r["case_id"]] = r
    held = {r["other_case_id"] for r in duplicates.unconfirmed(case_id)}         # stays open, however similar the texts are now
    return [r for r in sorted(found.values(), key=lambda r: -r["score"]) if r["status"] not in DONE_STATUSES and (
        r["case_id"] in held or r["likely_duplicate"] and r["case_id"] < case_id and r["case_id"] not in answers)] + [
        _bare_match(case_id, o) for o in sorted(held - set(found))]


def _bare_match(case_id: int, other_id: int) -> dict:
    """A match that no longer has any words in common, but was never settled."""
    other = db.get_case(other_id)
    hidden = {} if access.case_filter_for_case(case_id)(other) else {"confidential": True}
    return {"case_id": other_id, "status": other["status"], "score": 0.0, "likely_duplicate": True, "title": other["title"], **hidden}


def require_duplicate_answer(ctx, doing: str) -> None:
    """Before work that would be wasted on a duplicate: the agent must link the case or say why it is different."""
    if undecided := undecided_match(ctx.case_id):
        raise ToolError(f"before {doing}: {undecided}")


def undecided_match(case_id: int) -> str:
    """What still has to be decided about a likely duplicate, or an empty text."""
    waiting, held = strong_matches(case_id), {r["other_case_id"]: r for r in duplicates.unconfirmed(case_id)}
    new = [m for m in waiting if m["case_id"] not in held]
    out = [f"an open case very likely reports the same problem ({_names(case_id, new)}). Decide first. Same problem: "
           f"mark_duplicate. Different problem: dismiss_duplicate with the concrete difference. Not sure: ask the requester what differs, and wait."] if new else []
    for m in waiting:
        if m["case_id"] in held:
            out.append(f"the difference you named for {_names(case_id, [m])} is not confirmed: " + (
                "a colleague looked at it and did not accept it. Only a colleague can change that. Use mark_duplicate if it is the same problem."
                if held[m["case_id"]]["standing"] == "not_different" else
                "nobody on this case has described it. Decide first means here: ask the requester in ONE open question what exactly their report is about (do not suggest the answer) and "
                "end your turn, or wait for a colleague, who was asked to compare the two. Use mark_duplicate if it is the same problem.") + " No repair until then; looking into the problem is fine.")
    return " Also: ".join(out)


def _score(case: dict, other: dict) -> float | None:
    return next((s["score"] for s in knowledge.similar_cases(f"{case['title']} {case['description']}", case["id"], k=None) if s["case_id"] == other["id"]), None)


def _undecided(ctx, case: dict, other: dict) -> None:
    """The agent could not name a difference again and again: a person has to look. Told once per pair of cases."""
    refused = db.q("SELECT id FROM audit_log WHERE case_id=? AND action='case.dismissal_refused' AND json_extract(details, '$.other')=?",
                   (case["id"], other["id"]))
    db.audit("case.dismissal_refused", {"other": other["id"]}, case_id=case["id"], turn_id=ctx.turn_id, actor_type="system", actor_id="platform", ok=False)
    if len(refused) == 1:
        db.update_case(case["id"], needs_human=1)
        db.notify("role:pm", f"Case #{case['id']} looks like a duplicate of another open report, and the agent could not say what differs. No repair "
                             f"starts until this is decided. Please compare the two (see \"Duplicate check\" on the case) and write there what you decide.", case["id"])


def duplicate_notes(case_id: int) -> list[str]:
    """For tickets, which everyone on the case can read: no numbers of cases they may not open."""
    case, out = db.get_case(case_id), []
    for d in db.q("SELECT * FROM duplicate_checks WHERE case_id=? ORDER BY id", (case_id,)):
        other = db.get_case(d["other_case_id"])
        if other:
            name = f"Case #{other['id']}" if access.audience_may_see_case(case, other) else "Another open report (staff can open it from this case)"
            out.append(f"{name} looks similar. The agent's reason for treating it as a different problem{'' if duplicates.standing(d) == 'different' else ' (NOT confirmed)'}: {d['reason']}")
    return out


@tool("find_similar_cases", """Find other cases (open or resolved) similar to a description: use it to detect duplicates and
recurring issues. Cases the people on this case may not see are confidential: you get a match_ref, status and similarity only.
A shortened resolution can be read completely: search_knowledge with item_id CASE-<case_id>.""",
      {"query": {"type": "string"}}, ["query"])
def find_similar_cases(ctx, query):
    return redact_matches(ctx.case_id, knowledge.similar_cases(
        query, exclude_case_id=ctx.case_id, allow=access.case_filter_for_case(ctx.case_id), hidden="redact")) or "no similar cases"


@tool("dismiss_duplicate", """
Record why a similar open case is NOT the same problem. Say what THIS case is about and the other is not (other screen, other
data, other symptom), not only that it differs, and not who works on it. Use only what the people on this case wrote: a difference that
nobody described is kept as proposed, staff are asked, and no repair can start until it is confirmed. The same screen being wrong on
another day is usually the same problem. If you do not know, ask the requester.""",
      {"original_case_id": {"type": "integer"}, "match_ref": {"type": "string", "description": "for a confidential match"},
       "reason": {"type": "string"}}, ["reason"], risk="case_write")
def dismiss_duplicate(ctx, reason, original_case_id=None, match_ref=None):
    other = _resolve_match(ctx.case_id, original_case_id, match_ref)
    case = _case(ctx)
    if len(reason) > MAX_REASON:
        raise ToolError(f"nothing was recorded: the reason has {len(reason)} characters, at most {MAX_REASON} are kept. Say only what differs")
    # judged as it will be stored: a sentence that is taken out cannot carry the difference
    reason = claims.clean(ctx.case_id, reason, "duplicate reason", turn_id=ctx.turn_id)
    verdict = duplicates.judge(case, other, reason)
    if len(reason.split()) < 5 or not verdict.differs:
        _undecided(ctx, case, other)
        # the same words for every refusal: they must not tell what stands in a confidential report
        raise ToolError("nothing was recorded, the match stays open: the reason does not say how the two problems differ. Say what THIS case is about and "
                        "the other is not: another screen or file, another period, other customers, another symptom. That something is the same, "
                        "unknown or already being worked on is no difference, and neither is a report that leaves something out. If you do not know, ask the requester "
                        "and wait. Use mark_duplicate only if the evidence shows the same problem, not because the texts are similar")
    suspicious = other["id"] in {m["case_id"] for m in strong_matches(ctx.case_id)}
    if duplicates.record(ctx.case_id, other, reason, _score(case, other), suspicious, ctx.turn_id) == "different":
        return "recorded: treated as a different problem, as the people on this case described it"
    return ("recorded as a PROPOSED difference, not confirmed: nobody on this case has described it. No repair can be proposed or submitted until the requester describes the difference in "
            "their own words or a colleague confirms it (they were notified). Ask the requester in ONE open question what exactly their report is about, without suggesting the answer, "
            "and end your turn. Do not say that it is a different problem")


@tool("mark_duplicate", """
Link this case as a duplicate of an existing case. The requester is told when the original is resolved. Linking does
NOT give them access to the original case: if they may not see it, staff are asked to decide whether to share it.
Only use when the underlying problem is the same, not merely similar.""",
      {"original_case_id": {"type": "integer"}, "match_ref": {"type": "string", "description": "for a confidential match"},
       "rationale": {"type": "string"}}, ["rationale"], risk="case_write")
def mark_duplicate(ctx, rationale, original_case_id=None, match_ref=None):
    case = _case(ctx)
    original = _resolve_match(ctx.case_id, original_case_id, match_ref)
    rationale = claims.clean(ctx.case_id, rationale, "duplicate reason", turn_id=ctx.turn_id)
    original_case_id = original["id"]
    if original["duplicate_of"] == ctx.case_id:
        raise ToolError("that case is already linked to this one: keep working on this case")
    if why := confirmation.settled(case):
        raise ToolError(why)
    requester = auth.get_user(case["requester_id"])
    shared = bool(requester and auth.can_view_case(requester, original)) and access.audience_may_see_case(case, original)
    if not shared:  # sharing another requester's case is a human decision, never a side effect of linking
        db.notify("role:pm", f"Case #{ctx.case_id} ({case['requester_id']}) was linked as a duplicate of case "
                             f"#{original_case_id}. Share #{original_case_id} with {case['requester_id']} only if "
                             f"appropriate (Add participant on that case).", original_case_id)
    cls = case["classification"] or {}
    history = cls.get("history", []) + [{"category": "duplicate", "confidence": 0.9, "rationale": rationale,
                                         "at": db.now(), "by": "agent", "duplicate_of": original_case_id}]
    db.update_case(ctx.case_id, duplicate_of=original_case_id, status="duplicate",
                   classification={**history[-1], "history": history})
    # the original case now carries the work: this one must not wake the agent again
    db.execute("UPDATE followups SET status='cancelled' WHERE case_id=? AND status='pending'", (ctx.case_id,))
    # The original's timeline is read by the original's viewers: name and quote this report only if they may see it.
    quote = (f": case #{ctx.case_id} from {case['requester_id']}: \"{case['description'][:200]}\""
             if access.audience_may_see_case(original, case) else " (another requester; details are confidential)")
    db.add_message(original_case_id, "event", f"Duplicate report linked{quote}", author_id="agent")
    event(ctx, f"Marked as duplicate of case #{original_case_id}. {rationale}" if shared else
          "Linked to an existing report of the same problem. You will be notified when it is resolved.")
    db.audit("case.duplicate", {"original": original_case_id, "rationale": rationale, "shared": shared},
             case_id=ctx.case_id, turn_id=ctx.turn_id, actor_type="agent", actor_id="agent")
    out = {"linked_to": original_case_id if shared else "an existing report", "original_status": original["status"],
           "requester_can_view_original": shared}
    if shared:
        out["original_title"] = original["title"]
    else:
        out["note"] = ("The requester may not see the original case: tell them it is linked to an existing report "
                       "that is being handled and that they will be notified when it is resolved. Do not describe it.")
    return out


def _checked_other_answer(ctx, text: str) -> str:
    if len(text.split()) < 5:
        raise ToolError("say concretely in instead_of_repair what the requester gets instead of the repair")
    if problems := claims.check(ctx.case_id, text, for_reader=True):
        raise ToolError(f"instead_of_repair says something the records contradict: {problems[0].reason}")
    return text.strip()


def _other_way(case_id: int) -> str:
    return (". Prepare a corrected repair. Only if their problem is answered without it (an explanation, a workaround, a setting change), "
            "ask the requester with status 'awaiting_validation' and say how in instead_of_repair" if delivery.undelivered(case_id) else "")


def notify_linked_duplicates(case_id: int, outcome: str) -> None:
    """Tell requesters whose cases were linked to `case_id` what happened to it, without revealing its content. A case may be
    linked to one that is a duplicate itself: everyone along the chain is told, once."""
    for dup in db.q("WITH RECURSIVE linked(id) AS (SELECT id FROM cases WHERE duplicate_of=? UNION SELECT c.id FROM cases c JOIN linked l "
                    "ON c.duplicate_of=l.id) SELECT id, requester_id FROM cases WHERE id IN (SELECT id FROM linked) AND id != ? ORDER BY id",
                    (case_id, case_id)):
        db.notify(dup["requester_id"], f"The issue your case #{dup['id']} was linked to has been {outcome}.", dup["id"])
        db.add_message(dup["id"], "event", f"The original case this report was linked to has been {outcome}.",
                       author_id="system")
