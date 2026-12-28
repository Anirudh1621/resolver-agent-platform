"""Offline regression for confirmation page consistency. Run next to test_confirmation.py."""
import pytest
from fastapi import HTTPException
from test_confirmation import ask, ANSWER, OTHER
from resolver import confirmation, db, workflow
from resolver.api import cases


def test_display_and_confirmation_use_the_same_proposal(new_case, users, monkeypatch):
    cid, ctx = new_case()
    ask(ctx, resolution=ANSWER)
    original = confirmation.asked

    def read_then_change(case_id, *args, **kwargs):
        snapshot = original(case_id, *args, **kwargs)
        monkeypatch.setattr(confirmation, "asked", original)
        ask(ctx, resolution=OTHER)
        return snapshot

    monkeypatch.setattr(confirmation, "asked", read_then_change)
    shown = cases.get_case(cid, users["riya"])["to_confirm"]
    assert original(cid)["text"] == OTHER
    try:
        workflow.confirm_resolution(users["riya"], cid, version=shown["version"], wake=False)
    except HTTPException as exc:
        assert exc.status_code == 409
        assert db.get_case(cid)["status"] != "resolved"
    else:
        assert db.get_case(cid)["resolution"] == shown["text"]


@pytest.mark.parametrize("in_chat", [False, True])
def test_unversioned_click_cannot_accept_replacement(new_case, users, in_chat):
    from resolver.api.deps import ConfirmIn
    cid, ctx = new_case()
    if in_chat:
        ask(ctx)
        db.add_message(cid, "agent", ANSWER, author_id="agent")
    else:
        ask(ctx, resolution=ANSWER)
    page = cases.get_case(cid, users["riya"])["to_confirm"]
    assert page["text"] == ANSWER
    if in_chat:
        db.add_message(cid, "agent", OTHER, author_id="agent")
    else:
        ask(ctx, resolution=OTHER)
    with pytest.raises(HTTPException) as exc:
        cases.confirm(cid, ConfirmIn(text="works"), users["riya"])
    assert exc.value.status_code == 409
    assert db.get_case(cid)["status"] == "awaiting_validation"
    latest = cases.get_case(cid, users["riya"])["to_confirm"]
    cases.confirm(cid, ConfirmIn(version=latest["version"]), users["riya"])
    assert db.get_case(cid)["resolution"] == OTHER
