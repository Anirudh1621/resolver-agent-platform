"""Users, roles and role-based access control.

Authentication: a registered account signs in with email and password and gets a session cookie (accounts.py). The demo
personas need no password: the UI sends the persona id as X-User-Id, which is accepted for demo personas only, never
for an account (DEMO_PERSONAS=false turns guest access off). A request without a known user is rejected.
Authorisation is the same for both: every human action is checked against ROLE_PERMISSIONS, and the agent's own
capabilities are limited separately by tool risk level (see agent/registry.py).
"""
from fastapi import Header, HTTPException, Request

from resolver import config, db

DEMO_USERS = [
    ("riya", "Riya Sharma", "requester", "Collections Ops Executive"),
    ("arjun", "Arjun Mehta", "requester", "Head of Collections Operations"),
    ("neha", "Neha Verma", "finance", "Finance Controller"),
    ("priya", "Priya Nair", "pm", "Product Manager"),
    ("dev", "Dev Patel", "engineer", "Backend Engineer"),
    ("kavita", "Kavita Rao", "compliance", "Compliance Officer"),
    ("admin", "Platform Admin", "admin", "Platform Administrator"),
]

ROLE_PERMISSIONS: dict[str, set[str]] = {
    "requester": {"case.create", "case.message", "case.feedback"},
    # Finance raises requests like everyone else AND decides who may see payment data. It is not staff: approving a
    # request does not open the case behind it.
    "finance": {"case.create", "case.message", "case.feedback", "approve:data_access"},
    "pm": {"case.create", "case.message", "case.feedback", "case.view_all", "case.close",
           "approve:prd", "approve:resolution", "conflict.resolve", "ticket.update", "duplicate.decide"},
    "engineer": {"case.create", "case.message", "case.feedback", "case.view_all", "case.close",
                 "approve:pr_merge", "approve:config_change", "ticket.update", "duplicate.decide"},
    "compliance": {"case.create", "case.message", "case.feedback", "case.view_all",
                   "approve:compliance_review", "approve:config_change", "conflict.resolve"},
    "admin": {"*"},
}


def seed_users() -> None:
    for uid, name, role, title in DEMO_USERS:
        db.execute("INSERT OR IGNORE INTO users (id, name, role, title) VALUES (?,?,?,?)", (uid, name, role, title))
    # Databases created before the finance role existed: the demo Finance Controller could not approve anything.
    db.execute("UPDATE users SET role='finance' WHERE id='neha' AND role='requester' AND title='Finance Controller'")


# Installation-wide controls: each changes what every user of this installation gets (the model the agent uses, injected
# faults, follow-ups and retries on every case, the shared sample service).
PLATFORM_PERMS = frozenset({"settings.manage", "faults.manage", "followups.run", "sandbox.reset"})


def accounts_exist() -> bool:
    return db.q1("SELECT 1 AS x FROM accounts LIMIT 1") is not None


def platform_locked(user: dict, perm: str) -> bool:
    """A demo persona is picked without a password, so once registered people use this installation it may no longer
    change what they get. Without accounts, the demo administrator keeps every control for a self-contained demo."""
    return perm in PLATFORM_PERMS and is_persona(user) and accounts_exist()


def locked_permissions(user: dict) -> list[str]:
    """The installation-wide permissions this user's role has but may not use now (shown so the UI can explain why)."""
    perms = ROLE_PERMISSIONS.get(user["role"], set())
    return sorted(p for p in PLATFORM_PERMS if ("*" in perms or p in perms) and platform_locked(user, p))


def has_perm(user: dict, perm: str) -> bool:
    perms = ROLE_PERMISSIONS.get(user["role"], set())
    return ("*" in perms or perm in perms) and not platform_locked(user, perm)


PLATFORM_LOCKED = ("Registered accounts use this installation, so a demo persona cannot change installation-wide "
                   "settings. Sign in as a registered administrator.")


def require(user: dict, perm: str) -> None:
    if not has_perm(user, perm):
        locked = perm in locked_permissions(user)        # the role has it, but a persona may not use it right now
        db.audit("rbac.denied", {"perm": perm, "role": user["role"], **({"persona_locked": True} if locked else {})},
                 actor_type="user", actor_id=user["id"], ok=False)
        raise HTTPException(403, PLATFORM_LOCKED if locked else f"{user['name']} ({user['role']}) lacks permission '{perm}'")


def get_user(user_id: str) -> dict | None:
    return db.q1("SELECT * FROM users WHERE id = ?", (user_id,))


ROLE_DESCRIPTIONS = {
    "requester": "Business user who raises requests, answers the agent's questions and confirms fixes.",
    "finance": "Finance: raises requests, and approves who may access payment data.",
    "pm": "Product manager: approves PRDs, arbitrates requirement conflicts, owns delivery tickets.",
    "engineer": "Reviews and merges the agent's pull requests, approves configuration changes.",
    "compliance": "Reviews anything that touches regulatory controls; can arbitrate compliance conflicts.",
    "admin": "Operates the platform: all permissions, fault injection and demo controls.",
}


SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


def demo_persona(user_id: str | None) -> dict:
    """A demo persona picked without a password. An account's id is refused here: it signs in with its password."""
    if not user_id:
        raise HTTPException(401, "sign in first: no session and no demo persona")
    user = get_user(user_id)
    if not user or user.get("kind", "demo") != "demo":
        raise HTTPException(401, "unknown user")
    if not config.settings.demo_personas:
        raise HTTPException(401, "demo personas are switched off on this installation: sign in with your account")
    return user


def session_from(request: Request) -> dict | None:
    from resolver import accounts
    return accounts.session_user(request.cookies.get(accounts.COOKIE))


def current_user(request: Request, x_user_id: str | None = Header(default=None)) -> dict:
    """A demo persona when the header names one; otherwise the account of the session cookie. A change made with the
    cookie must carry the web app's own header, which another site cannot add (cross-site request forgery)."""
    if x_user_id:
        return demo_persona(x_user_id)
    from resolver import accounts
    user = session_from(request)
    if not user:
        raise HTTPException(401, "sign in first")
    if request.method not in SAFE_METHODS and not request.headers.get(accounts.CLIENT_HEADER):
        raise HTTPException(403, "this change must come from the Resolver app")
    return user


def user_for_stream(request: Request, user_id: str | None) -> dict:
    """For EventSource, which cannot send headers: like `current_user`, a demo persona named in the query, otherwise the
    account of the session cookie."""
    if user_id:
        return demo_persona(user_id)
    user = session_from(request)
    if not user:
        raise HTTPException(401, "sign in first")
    return user


def public_user(u: dict) -> dict:
    return {k: u.get(k) for k in ("id", "name", "role", "title", "kind", "department")}


def staff(user: dict) -> bool:
    return has_perm(user, "case.view_all")


def is_persona(user: dict) -> bool:
    """A demo persona: anyone may pick it, without a password, so it is never trusted with what registered people own."""
    return user.get("kind", "demo") != "account"


def private_case(case: dict) -> bool:
    """A case raised by a registered account. No demo persona may see it, act on it or have it quoted to them, whatever
    the persona's role: the passwordless demo administrator included."""
    rid = case.get("requester_id")
    return bool(rid) and bool(db.q1("SELECT 1 FROM accounts WHERE user_id=?", (rid,)))


def same_side(case: dict, user: dict) -> bool:
    """Is this person on the same side as the case: registered people for a registered person's case, demo personas for
    the rest? The agent names and addresses only those, so a demo case never reveals who has registered."""
    return (user.get("kind", "demo") == "account") == private_case(case)


def private_case_ids() -> list[int]:
    return [r["id"] for r in db.q("SELECT c.id FROM cases c JOIN accounts a ON a.user_id = c.requester_id")]


def persona_case_filter(user: dict, column: str = "case_id") -> str:
    """SQL condition on a case id column: for a persona, no row of a private case (rows without a case stay)."""
    if not is_persona(user):
        return "1=1"
    return f"({column} IS NULL OR {column} NOT IN (SELECT c.id FROM cases c JOIN accounts a ON a.user_id = c.requester_id))"


def may_act_on_case(user: dict, case_id: int | None) -> bool:
    """For records that belong to a case (approvals, conflicts, decisions, tickets, notifications): a persona may not
    touch those of a private case. Other rules (role, approver) still apply on top."""
    if case_id is None or not is_persona(user):
        return True
    case = db.get_case(case_id)
    return not (case and private_case(case))


def visible_case_ids(user: dict) -> list[int] | None:
    """None means 'all cases' (staff); otherwise the ids this user may see."""
    if config.settings.public_mode:  # the public demo: the synthetic examples for everyone, and an account's own requests
        rows = db.q("SELECT id, is_example, requester_id, participants FROM cases")
        return [r["id"] for r in rows if can_view_case(user, r)]
    if staff(user):
        if is_persona(user):   # every case except the private ones of registered accounts
            hidden = set(private_case_ids())
            return [r["id"] for r in db.q("SELECT id FROM cases") if r["id"] not in hidden]
        return None
    rows = db.q("SELECT id, requester_id, participants FROM cases")
    return [r["id"] for r in rows if can_view_case(user, r)]


def can_view_case(user: dict, case: dict) -> bool:
    if is_persona(user) and private_case(case):
        return False
    if config.settings.public_mode:
        # Anyone may pick a demo persona there, even the admin one, so no role opens other people's requests:
        # a registered person sees the examples and the requests they are part of, and nothing else.
        if case.get("is_example"):
            return True
        return user.get("kind") == "account" and (case["requester_id"] == user["id"] or user["id"] in (case.get("participants") or []))
    if has_perm(user, "case.view_all"):
        return True
    return case["requester_id"] == user["id"] or user["id"] in (case.get("participants") or [])
