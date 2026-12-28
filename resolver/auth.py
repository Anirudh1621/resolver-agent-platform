"""Users, roles and role-based access control.

Authentication is deliberately simplified (the UI signs in as one of the seeded personas, sent as
X-User-Id; a request without a known user is rejected). Authorisation is real: every human action is
checked against ROLE_PERMISSIONS, and the agent's own capabilities are limited separately by tool
risk level (see agent/registry.py). Swapping in SSO/JWT only means replacing `current_user`.
"""
from fastapi import Header, HTTPException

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


def has_perm(user: dict, perm: str) -> bool:
    perms = ROLE_PERMISSIONS.get(user["role"], set())
    return "*" in perms or perm in perms


def require(user: dict, perm: str) -> None:
    if not has_perm(user, perm):
        db.audit("rbac.denied", {"perm": perm, "role": user["role"]}, actor_type="user", actor_id=user["id"], ok=False)
        raise HTTPException(403, f"{user['name']} ({user['role']}) lacks permission '{perm}'")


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


def current_user(x_user_id: str | None = Header(default=None)) -> dict:
    if not x_user_id:
        raise HTTPException(401, "sign in first: missing X-User-Id header")
    user = get_user(x_user_id)
    if not user:
        raise HTTPException(401, "unknown user")
    return user


def user_from_id(user_id: str | None) -> dict:
    """Same check as `current_user`, for transports that cannot send headers (EventSource)."""
    return current_user(user_id)


def staff(user: dict) -> bool:
    return has_perm(user, "case.view_all")


def visible_case_ids(user: dict) -> list[int] | None:
    """None means 'all cases' (staff); otherwise the ids this user may see."""
    if config.settings.public_mode:  # the public demo shows the synthetic examples only, to everyone
        return [r["id"] for r in db.q("SELECT id FROM cases WHERE is_example=1")]
    if staff(user):
        return None
    rows = db.q("SELECT id, requester_id, participants FROM cases")
    return [r["id"] for r in rows if can_view_case(user, r)]


def can_view_case(user: dict, case: dict) -> bool:
    if config.settings.public_mode and not case.get("is_example"):
        return False
    if has_perm(user, "case.view_all"):
        return True
    return case["requester_id"] == user["id"] or user["id"] in (case.get("participants") or [])
