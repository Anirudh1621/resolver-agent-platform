"""Human-in-the-loop endpoints: approvals, conflicts, tickets and notifications."""
from fastapi import APIRouter, HTTPException

from resolver import auth, db, presentation, workflow
from resolver.api.deps import ConflictIn, DecisionConfirmIn, DecisionIn, TicketIn, User

router = APIRouter(prefix="/api", tags=["human-in-the-loop"])


def _case_of(user: dict, table: str, row_id: int) -> None:
    """404 for a record of a registered person's case asked for by a demo persona (as if it did not exist)."""
    row = db.q1(f"SELECT case_id FROM {table} WHERE id=?", (row_id,))
    if row and not auth.may_act_on_case(user, row["case_id"]):
        raise HTTPException(404, "not found")


def _private_hidden(user: dict) -> str:
    """SQL condition on a case_id column: nothing of a private case for a demo persona."""
    return auth.persona_case_filter(user)


@router.get("/approvals")
def my_approvals(user=User):
    """Pending approvals assigned to the signed-in user's role (admins see all)."""
    rows = db.q("SELECT a.*, c.title AS case_title FROM approvals a JOIN cases c ON c.id=a.case_id "
                "WHERE a.status='pending' ORDER BY a.id")
    return [{**_for_reader(r, user), "blockers": workflow.approval_blockers(r)} for r in rows
            if user["role"] in (r["requested_role"], "admin") and auth.may_act_on_case(user, r["case_id"])]


def _for_reader(row: dict, user: dict) -> dict:
    """An approver who may not open the case (Finance is not staff) sees the request, not the case behind it."""
    can_open = auth.can_view_case(user, db.get_case(row["case_id"]))
    return {**row, "can_open_case": can_open, **({} if can_open else {"case_title": None})}


@router.get("/approvals/history")
def approval_history(user=User):
    """The ten most recent decisions on approvals assigned to the user's role (admins see all)."""
    rows = db.q("SELECT a.*, c.title AS case_title FROM approvals a JOIN cases c ON c.id=a.case_id "
                "WHERE a.status IN ('approved', 'rejected') ORDER BY a.decided_at DESC, a.id DESC")
    return [_for_reader(r, user) for r in rows
            if user["role"] in (r["requested_role"], "admin") and auth.may_act_on_case(user, r["case_id"])][:10]


@router.post("/approvals/{approval_id}/decide")
def decide(approval_id: int, body: DecisionIn, user=User):
    _case_of(user, "approvals", approval_id)
    return workflow.decide_approval(user, approval_id, body.decision, body.comment)


@router.get("/conflicts")
def open_conflicts(user=User):
    if not auth.has_perm(user, "conflict.resolve"):
        return []
    rows = db.q("SELECT f.*, c.title AS case_title FROM conflicts f JOIN cases c ON c.id=f.case_id "
                "WHERE f.status='open' ORDER BY f.id")
    # Compliance has the final say on compliance conflicts: others see them, but cannot decide them.
    return [{**r, "arbiter": "compliance" if r["domain"] == "compliance" else "pm",
             "can_resolve": r["domain"] != "compliance" or user["role"] in ("compliance", "admin")} for r in rows
            if auth.may_act_on_case(user, r["case_id"])]


@router.post("/conflicts/{conflict_id}/resolve")
def resolve_conflict(conflict_id: int, body: ConflictIn, user=User):
    _case_of(user, "conflicts", conflict_id)
    return workflow.resolve_conflict(user, conflict_id, body.outcome, body.statement, body.comment)


@router.post("/decisions/{decision_id}/confirm")
def confirm_decision(decision_id: int, body: DecisionConfirmIn, user=User):
    """The person a proposed decision is attributed to confirms or rejects it."""
    _case_of(user, "decisions", decision_id)
    return workflow.confirm_decision(user, decision_id, body.accept, body.comment, statement=body.statement)


@router.get("/tickets")
def all_tickets(user=User):
    """Tickets across every case the user can see (the board view)."""
    rows = db.q("SELECT t.*, c.title AS case_title, c.requester_id, c.participants FROM tickets t "
                "JOIN cases c ON c.id=t.case_id ORDER BY t.id DESC")
    out = []
    for r in rows:
        if auth.can_view_case(user, {"requester_id": r.pop("requester_id"), "participants": r.pop("participants")}):
            out.append(r if auth.staff(user) else presentation.for_user(r["case_id"], user).ticket(r))
    return out


@router.patch("/tickets/{ticket_id}")
def update_ticket(ticket_id: int, body: TicketIn, user=User):
    _case_of(user, "tickets", ticket_id)
    return workflow.update_ticket(user, ticket_id, body.status, body.blocked_reason, body.comment)


def _mine(user: dict) -> tuple[str, str]:
    return user["id"], f"role:{user['role']}"


@router.get("/notifications")
def notifications(user=User):
    return db.q(f"SELECT * FROM notifications WHERE recipient IN (?, ?) AND {_private_hidden(user)} ORDER BY id DESC LIMIT 100", _mine(user))


@router.post("/notifications/read")
def notifications_read(user=User):
    db.execute(f"UPDATE notifications SET read=1 WHERE recipient IN (?, ?) AND {_private_hidden(user)}", _mine(user))
    return {"ok": True}


@router.post("/notifications/{notification_id}/read")
def notification_read(notification_id: int, user=User):
    db.execute(f"UPDATE notifications SET read=1 WHERE id=? AND recipient IN (?, ?) AND {_private_hidden(user)}", (notification_id, *_mine(user)))
    return {"ok": True}
