"""Is this report really a different problem from an open one that looks the same?

The agent may name a difference, but its word alone is not enough: in a review it invented "sorting in the export file" for two
reports about the same total, and a second repair of the same fault could start. So a named difference is one of three things:

  different      the people on this case described it themselves, or an authorised person confirmed it. The work may go on.
  pending        only the agent says so. Nothing is lost: the reason is kept, staff and requester see that it is not confirmed, the
                 agent may ask and investigate, but no repair is proposed or submitted.
  not_different  an authorised person did not accept it. Only a person can change that again.

The answer comes from the database every time it is needed, so it survives a restart, and rows from older versions are judged by the same
rule. Nothing here links two cases: that stays a decision of its own (mark_duplicate)."""
from resolver import access, auth, db, decisions, difference, knowledge

DONE = ("closed", "resolved", "duplicate")


def words_of_people(case: dict) -> str:
    """What people wrote on a case. What the agent found out about one case says nothing about the other. A plain "yes" to the agent's
    one question before it counts as if they had written that themselves."""
    said, asked = [case["description"]], ""
    for m in db.q("SELECT author_type, content FROM messages WHERE case_id=? AND author_type IN ('user', 'agent') ORDER BY id", (case["id"],)):
        if m["author_type"] == "agent":
            asked = m["content"]
            continue
        said.append(m["content"])
        if asked and decisions._LEAD.match(m["content"]) and decisions._BARE.match(m["content"]) and "?" not in m["content"]:
            question, why_not = decisions._question(asked)
            if question and not why_not:
                said.append(question)
        asked = ""
    return "\n".join(said)


def judge(case: dict, other: dict, reason: str) -> difference.Verdict:
    return difference.assess(reason, words_of_people(case), words_of_people(other))


def standing(row: dict) -> str:
    """different | pending | not_different, for one recorded reason."""
    if row["decision"]:
        return row["decision"]
    if row["decided_by"] != "agent" or not _needs_confirmation(row):
        return "different"
    case, other = db.get_case(row["case_id"]), db.get_case(row["other_case_id"])
    return "different" if not case or not other or judge(case, other, row["reason"]).supported else "pending"


def _needs_confirmation(row: dict) -> bool:
    """Only for a pair that looks like the same problem. Older versions did not note that, but mostly they kept the similarity."""
    if row["needs_confirmation"] is not None:
        return bool(row["needs_confirmation"])
    return row["score"] is None or row["score"] >= knowledge.DUPLICATE_THRESHOLD


def answers(case_id: int) -> dict[int, dict]:
    """The newest recorded reason for every other case: {other case: row with its standing}."""
    return {r["other_case_id"]: {**r, "standing": standing(r)} for r in db.q("SELECT * FROM duplicate_checks WHERE case_id=? ORDER BY id", (case_id,))}


def unconfirmed(case_id: int) -> list[dict]:
    """Reasons that hold a repair back at this moment: not confirmed, and the other report is still open."""
    case = db.get_case(case_id)
    if not case or case["status"] == "duplicate":
        return []
    return [r for other, r in answers(case_id).items() if r["standing"] != "different" and _needs_confirmation(r)
            and (o := db.get_case(other)) and o["status"] not in DONE]


def record(case_id: int, other: dict, reason: str, score: float | None, suspicious: bool, turn_id=None) -> str:
    """Keep the agent's reason and return its standing. A person's "no" is not overruled by another reason of the agent."""
    case, before = db.get_case(case_id), answers(case_id).get(other["id"])
    refused = bool(before and before["standing"] == "not_different")
    now = "pending" if refused else "different" if not suspicious or judge(case, other, reason).supported else "pending"
    row = {"score": score, "reason": reason, "decided_by": "agent", "needs_confirmation": int(suspicious or refused), "created_at": db.now(),
           "decision": "different" if now == "different" else "not_different" if refused else None,
           "confirmed_via": "report" if now == "different" and suspicious else before["confirmed_via"] if refused else None,
           "confirmed_by": before["confirmed_by"] if refused else None, "confirmed_at": db.now() if now == "different" and suspicious else before["confirmed_at"] if refused else None}
    if before and before["standing"] != "different":
        db.update("duplicate_checks", "id", before["id"], row)
    else:
        db.insert("duplicate_checks", {"case_id": case_id, "other_case_id": other["id"], **row})
    db.audit("case.duplicate_dismissed", {"other": other["id"], "score": score, "reason": reason, "supported": now == "different", "standing": now},
             case_id=case_id, turn_id=turn_id, actor_type="agent", actor_id="agent")
    if now == "pending" and (not before or before["reason"] != reason):
        hidden = not access.audience_may_see_case(case, other)
        which, unread = (f"case #{other['id']}", "The agent could not read that one because it is confidential. ") if hidden else ("a similar open report", "")
        db.notify("role:pm", f"Case #{case_id} looks like the same problem as {which}. The agent names a difference that nobody on the case has "
                             f"described: \"{knowledge.excerpt(reason, 300)}\" {unread}No repair starts until this is confirmed. Please compare the two and decide "
                             f"on the case, under \"Duplicate check\".", case_id)
    elif now == "different" and suspicious and not access.audience_may_see_case(case, other):
        db.notify("role:pm", f"Case #{case_id} is treated as a different problem from case #{other['id']}, but the agent could not read that one because it is "
                             f"confidential. Please check its reason: {knowledge.excerpt(reason, 300)}", case_id)
    return now


def settle(case_id: int, message_id: int | None = None) -> None:
    """After somebody wrote on the case: a waiting difference that they described themselves is confirmed, and stays confirmed."""
    for other, r in answers(case_id).items():
        if r["standing"] == "different" and not r["decision"] and r["decided_by"] == "agent" and _needs_confirmation(r) and db.execute_count(
                "UPDATE duplicate_checks SET decision='different', confirmed_via='report', confirmed_at=? WHERE id=? AND decision IS NULL", (db.now(), r["id"])):
            db.audit("case.duplicate_confirmed", {"other": other, "via": "report", "message": message_id}, case_id=case_id)


def decide(user: dict, case_id: int, other_id: int, different: bool, comment: str, known: set[int]) -> str:
    """An authorised person decides. `known`: the open matches of the case, so that only a real question can be answered. Returns the sentence for
    the timeline, which everyone on the case reads: it names neither the other case nor the comment."""
    row = answers(case_id).get(other_id)
    if not row and other_id not in known:
        raise LookupError("this case has no open question about that report")
    now = "different" if different else "not_different"
    if row and row["standing"] == now and (row["confirmed_via"] == "staff" or row["decided_by"] != "agent"):
        raise ValueError("this has already been decided")
    if not row and different and len(comment.split()) < 3:
        raise ValueError("say in a few words what is different: the agent has not named a difference yet")
    fields = {"decision": now, "confirmed_via": "staff", "confirmed_by": user["id"], "confirmed_at": db.now(), "comment": comment, "needs_confirmation": 1}
    if row:
        if not db.execute_count("UPDATE duplicate_checks SET decision=?, confirmed_via=?, confirmed_by=?, confirmed_at=?, comment=?, needs_confirmation=? "
                                "WHERE id=? AND decision IS ?", (*fields.values(), row["id"], row["decision"])):
            raise ValueError("somebody else has just decided this")
    else:
        db.insert("duplicate_checks", {"case_id": case_id, "other_case_id": other_id, "score": None, "reason": comment or "It looks like the same problem.",
                                       "decided_by": user["id"], "created_at": db.now(), **fields})
    db.audit("case.duplicate_decided", {"other": other_id, "different": different, "comment": comment}, case_id=case_id, actor_type="user", actor_id=user["id"])
    return (f"{user['name']} confirmed that this is a different problem from another open report that looks similar. Work on a repair can go on." if different else
            f"{user['name']} did not confirm that this is a different problem from another open report that looks similar. No repair starts here until that is settled.")


def may_decide(user: dict) -> bool:
    return auth.has_perm(user, "duplicate.decide")
