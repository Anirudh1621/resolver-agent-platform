"""Offline review of requester confirmation. Run alongside test_delivery_recovery.py."""
import pytest
from conftest import run
from test_delivery import repair
from test_delivery_recovery import ask, rejected
from resolver import db, delivery, workflow

FIRST = "Use the daily finance ledger export to see the correct total."
SECOND = "Ask the branch manager to reconcile the receipts manually."


def reply(cid, users, text):
    workflow.post_message(users["riya"], cid, text, wake=False)
    return db.q1("SELECT MAX(id) AS id FROM messages WHERE case_id=? AND author_type='user'", (cid,))["id"]


@pytest.mark.parametrize("text", [
    "No, this did not solve my problem. Please keep this case open.",
    "Which report should I download?",
    "I haven't checked yet.",
])
def test_non_confirmation_must_not_resolve(new_case, users, repair, text):
    cid, ctx = new_case()
    rejected(ctx, users, repair)
    assert ask(ctx, instead_of_repair=FIRST)[0]
    message = reply(cid, users, text)
    ok, result = run(ctx, "set_status", status="resolved", reason="Confirmed",
                     resolution=FIRST, confirmation_message_id=message)
    assert not ok, result
    assert db.get_case(cid)["status"] != "resolved"
    assert not db.get_case(cid)["confirmed_by"]


def test_cannot_replace_the_answer_after_confirmation(new_case, users, repair):
    cid, ctx = new_case()
    rejected(ctx, users, repair)
    assert ask(ctx, instead_of_repair=FIRST)[0]
    message = reply(cid, users, "Yes, the daily finance ledger export solved my problem.")
    run(ctx, "set_status", status="resolved", reason="Confirmed", resolution=SECOND,
        instead_of_repair=SECOND, confirmation_message_id=message)
    assert not (db.get_case(cid)["status"] == "resolved" and delivery.other_answer(cid) == SECOND)


def test_explicit_button_can_confirm_workaround(new_case, users, repair):
    cid, ctx = new_case()
    rejected(ctx, users, repair)
    assert ask(ctx, instead_of_repair=FIRST)[0]
    assert workflow.confirm_resolution(users["riya"], cid, wake=False)["status"] == "resolved"


def test_later_objection_invalidates_earlier_yes(new_case, users, repair):
    cid, ctx = new_case()
    rejected(ctx, users, repair)
    assert ask(ctx, instead_of_repair=FIRST)[0]
    yes = reply(cid, users, "Yes, the daily finance ledger export solved my problem.")
    reply(cid, users, "Correction, the total is still wrong. Please keep this open.")
    ok, result = run(ctx, "set_status", status="resolved", reason="Confirmed",
                     resolution=FIRST, confirmation_message_id=yes)
    assert not ok, result
    assert db.get_case(cid)["status"] != "resolved"


def test_clear_current_confirmation_can_resolve(new_case, users, repair):
    cid, ctx = new_case()
    rejected(ctx, users, repair)
    assert ask(ctx, instead_of_repair=FIRST)[0]
    yes = reply(cid, users, "Yes, the daily finance ledger export solved my problem.")
    ok, result = run(ctx, "set_status", status="resolved", reason="Confirmed",
                     resolution=FIRST, confirmation_message_id=yes)
    assert ok, result
    assert db.get_case(cid)["confirmed_by"] == "riya"
