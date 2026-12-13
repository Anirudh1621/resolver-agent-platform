"""Users, roles and role-based access control.

Authentication is deliberately simplified for the demo (the UI picks a user, sent as
X-User-Id). Authorisation is real: every human action is checked against ROLE_PERMISSIONS,
and the agent's own capabilities are limited separately by tool risk level (see agent/tools).
"""
from fastapi import Header, HTTPException

from resolver import db

DEMO_USERS = [
    ("riya", "Riya Sharma", "requester", "Collections Ops Executive"),
    ("arjun", "Arjun Mehta", "requester", "Head of Collections Operations"),
    ("neha", "Neha Verma", "requester", "Finance Controller"),
    ("priya", "Priya Nair", "pm", "Product Manager"),
    ("dev", "Dev Patel", "engineer", "Backend Engineer"),
    ("kavita", "Kavita Rao", "compliance", "Compliance Officer"),
    ("admin", "Platform Admin", "admin", "Platform Administrator"),
]

ROLE_PERMISSIONS: dict[str, set[str]] = {
    "requester": {"case.create", "case.message", "case.feedback"},
    "pm": {"case.create", "case.message", "case.feedback", "case.view_all", "case.close",
           "approve:prd", "approve:resolution", "conflict.resolve", "ticket.update"},
    "engineer": {"case.create", "case.message", "case.feedback", "case.view_all", "case.close",
                 "approve:pr_merge", "approve:config_change", "ticket.update"},
    "compliance": {"case.create", "case.message", "case.feedback", "case.view_all",
                   "approve:compliance_review", "approve:config_change", "conflict.resolve"},
    "admin": {"*"},
}


def seed_users() -> None:
    for uid, name, role, title in DEMO_USERS:
        db.execute("INSERT OR IGNORE INTO users (id, name, role, title) VALUES (?,?,?,?)", (uid, name, role, title))


def has_perm(user: dict, perm: str) -> bool:
    perms = ROLE_PERMISSIONS.get(user["role"], set())
    return "*" in perms or perm in perms


def require(user: dict, perm: str) -> None:
    if not has_perm(user, perm):
        db.audit("rbac.denied", {"perm": perm, "role": user["role"]}, actor_type="user", actor_id=user["id"], ok=False)
        raise HTTPException(403, f"{user['name']} ({user['role']}) lacks permission '{perm}'")


def get_user(user_id: str) -> dict | None:
    return db.q1("SELECT * FROM users WHERE id = ?", (user_id,))


def current_user(x_user_id: str = Header(default="riya")) -> dict:
    user = get_user(x_user_id)
    if not user:
        raise HTTPException(401, "unknown user")
    return user


def can_view_case(user: dict, case: dict) -> bool:
    if has_perm(user, "case.view_all"):
        return True
    return case["requester_id"] == user["id"] or user["id"] in (case.get("participants") or [])
