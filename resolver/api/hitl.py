"""Human-in-the-loop endpoints: approvals, conflicts, tickets and notifications."""
from fastapi import APIRouter

from resolver import auth, db, workflow
from resolver.api.deps import ConflictIn, DecisionIn, TicketIn, User

router = APIRouter(prefix="/api", tags=["human-in-the-loop"])


@router.get("/approvals")
def my_approvals(user=User):
    """Pending approvals assigned to the signed-in user's role (admins see all)."""
    rows = db.q("SELECT a.*, c.title AS case_title FROM approvals a JOIN cases c ON c.id=a.case_id "
                "WHERE a.status='pending' ORDER BY a.id")
    return [{**r, "blockers": workflow.approval_blockers(r)} for r in rows
            if user["role"] in (r["requested_role"], "admin")]


@router.get("/approvals/history")
def approval_history(user=User):
    """The ten most recent decisions on approvals assigned to the user's role (admins see all)."""
    rows = db.q("SELECT a.*, c.title AS case_title FROM approvals a JOIN cases c ON c.id=a.case_id "
                "WHERE a.status IN ('approved', 'rejected') ORDER BY a.decided_at DESC, a.id DESC")
    return [r for r in rows if user["role"] in (r["requested_role"], "admin")][:10]


@router.post("/approvals/{approval_id}/decide")
def decide(approval_id: int, body: DecisionIn, user=User):
    return workflow.decide_approval(user, approval_id, body.decision, body.comment)


@router.get("/conflicts")
def open_conflicts(user=User):
    if not auth.has_perm(user, "conflict.resolve"):
        return []
    rows = db.q("SELECT f.*, c.title AS case_title FROM conflicts f JOIN cases c ON c.id=f.case_id "
                "WHERE f.status='open' ORDER BY f.id")
    # Compliance has the final say on compliance conflicts: others see them, but cannot decide them.
    return [{**r, "arbiter": "compliance" if r["domain"] == "compliance" else "pm",
             "can_resolve": r["domain"] != "compliance" or user["role"] in ("compliance", "admin")} for r in rows]


@router.post("/conflicts/{conflict_id}/resolve")
def resolve_conflict(conflict_id: int, body: ConflictIn, user=User):
    return workflow.resolve_conflict(user, conflict_id, body.outcome, body.statement, body.comment)


@router.get("/tickets")
def all_tickets(user=User):
    """Tickets across every case the user can see (the board view)."""
    rows = db.q("SELECT t.*, c.title AS case_title, c.requester_id, c.participants FROM tickets t "
                "JOIN cases c ON c.id=t.case_id ORDER BY t.id DESC")
    out = []
    for r in rows:
        if auth.can_view_case(user, {"requester_id": r.pop("requester_id"), "participants": r.pop("participants")}):
            out.append(r)
    return out


@router.patch("/tickets/{ticket_id}")
def update_ticket(ticket_id: int, body: TicketIn, user=User):
    return workflow.update_ticket(user, ticket_id, body.status, body.blocked_reason, body.comment)


def _mine(user: dict) -> tuple[str, str]:
    return user["id"], f"role:{user['role']}"


@router.get("/notifications")
def notifications(user=User):
    return db.q("SELECT * FROM notifications WHERE recipient IN (?, ?) ORDER BY id DESC LIMIT 100", _mine(user))


@router.post("/notifications/read")
def notifications_read(user=User):
    db.execute("UPDATE notifications SET read=1 WHERE recipient IN (?, ?)", _mine(user))
    return {"ok": True}


@router.post("/notifications/{notification_id}/read")
def notification_read(notification_id: int, user=User):
    db.execute("UPDATE notifications SET read=1 WHERE id=? AND recipient IN (?, ?)", (notification_id, *_mine(user)))
    return {"ok": True}
