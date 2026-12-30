"""Who may see what. One set of visibility rules, applied everywhere a case's content can travel.

A case is visible to staff (anyone with `case.view_all`), its requester and its participants. Content derived from
a case (its resolution summary, lessons from feedback on it, its title in a similar-case list) follows that case.

The agent is a special reader: everything it reads ends up, potentially, in a reply that every viewer of the case it
is working on can read. So material from another case may enter that case's context only if *every* non-staff viewer
of the current case may already see the other case (`audience_may_see_case`). Organisation-wide knowledge (policies,
product docs, past bugs, historical PRDs) is shared with everyone.

Filtering happens before ranking and before display: hidden items never reach the model, the API or the UI. The one
exception is duplicate detection, where the agent may learn that a confidential similar case exists (id, status and
similarity only, never its title or text) so it can link a duplicate without revealing anything.
"""
from resolver import auth, db

CASE_DERIVED_KINDS = ("case_resolution", "lesson")


def _users() -> dict[str, dict]:
    return {u["id"]: u for u in db.q("SELECT * FROM users")}


def viewers(case: dict, users: dict | None = None) -> list[dict]:
    """The non-staff people who can read this case (requester and participants). Staff see everything anyway."""
    users = users or _users()
    ids = {case["requester_id"], *(case.get("participants") or [])}
    return [users[i] for i in sorted(ids) if i in users and not auth.staff(users[i])]


def audience_may_see_case(current: dict, other: dict, users: dict | None = None) -> bool:
    """May material from `other` appear where every viewer of `current` can read it?"""
    if other["id"] == current["id"]:
        return True
    if auth.private_case(other) and not auth.private_case(current):
        return False   # every demo persona may read a demo case, and none of them may read a registered person's case
    return all(auth.can_view_case(u, other) for u in viewers(current, users))


def knowledge_case_id(row: dict) -> int | None:
    """The case a knowledge item was derived from (None for organisation-wide knowledge)."""
    source = row.get("source") or ""
    if source.startswith("case:") and source[5:].isdigit():
        return int(source[5:])
    if source.startswith("feedback:"):
        fb = db.q1("SELECT case_id FROM feedback WHERE id=?", (source[9:],))
        return fb["case_id"] if fb else -1
    return -1 if row.get("kind") in CASE_DERIVED_KINDS else None  # derived, origin unknown: treat as private


def user_may_see_knowledge(user: dict, row: dict) -> bool:
    cid = knowledge_case_id(row)
    if cid is None:
        return True
    if auth.staff(user) and (not auth.is_persona(user) or cid < 0):
        return True   # a persona on the staff still may not read what a registered person's case taught
    case = db.get_case(cid) if cid > 0 else None
    return bool(case and auth.can_view_case(user, case))


def knowledge_filter_for_case(case_id: int):
    """A row filter for knowledge that may enter the agent's context while it works on `case_id`."""
    current = db.get_case(case_id)
    users = _users()
    cache: dict[int, bool] = {}

    def allow(row: dict) -> bool:
        cid = knowledge_case_id(row)
        if cid is None:
            return True
        if cid not in cache:
            other = db.get_case(cid) if cid > 0 else None
            cache[cid] = bool(other and current and audience_may_see_case(current, other, users))
        return cache[cid]
    return allow


def case_filter_for_case(case_id: int):
    """Which other cases may be quoted (title, text, resolution) in the agent's context for `case_id`."""
    current = db.get_case(case_id)
    users = _users()
    return lambda other: bool(current and audience_may_see_case(current, other, users))


def case_filter_for_user(user: dict):
    return lambda other: auth.can_view_case(user, other)
