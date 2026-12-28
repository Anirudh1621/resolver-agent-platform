"""Regression for chat-only answers with a decisive final instruction."""
import pytest
from test_confirmation import ask, click, lesson, page, resolve, web, write, YES
from resolver import db


@pytest.mark.parametrize("mode", ["click", "message"])
def test_full_chat_answer_survives_confirmation(new_case, web, mode):
    cid, ctx = new_case()
    ask(ctx)
    prefix = "Review the transaction history. " * 55
    first = prefix + "Use the old branch report."
    second = prefix + "Use the corrected ledger export instead."
    db.add_message(cid, "agent", first, author_id="agent")
    stale = page(web, cid)
    db.add_message(cid, "agent", second, author_id="agent")
    latest = page(web, cid)
    assert click(web, cid, version=stale["version"]).status_code == 409
    if mode == "click":
        assert click(web, cid, version=latest["version"]).status_code == 200
    else:
        msg = write(web, cid, YES, version=latest["version"])
        ok, result = resolve(ctx, msg, resolution=None)
        assert ok, result
    audit = db.q1("SELECT details FROM audit_log WHERE case_id=? AND action='case.confirmed'", (cid,))
    recorded = {
        "case": db.get_case(cid)["resolution"] == second,
        "audit": audit["details"]["answer"] == second,
        "knowledge": second in lesson(cid)["content"],
        "confirmation": latest.get("full_text", latest["text"]) == second,
    }
    assert all(recorded.values()), recorded
