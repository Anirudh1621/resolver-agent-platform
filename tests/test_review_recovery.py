"""Offline checks for the Resolver follow-up. Run in tests/ alongside test_delivery.py."""
import pytest
from fastapi import HTTPException
from test_delivery import real_repair
from resolver import db, delivery, sandbox, workflow
from resolver.agent.registry import ToolContext
from conftest import run


def test_interrupted_approved_repair(new_case, users, monkeypatch):
    cid, ap = real_repair(new_case)
    prod = sandbox.ensure_prod()
    files = db.q1("SELECT changed_files FROM fix_attempts")["changed_files"]
    assert len(files) >= 2

    def snapshot(root):
        return [(root/f).read_bytes() if (root/f).exists() else None for f in files]

    original = snapshot(prod)
    expected = snapshot(sandbox.Path(db.q1("SELECT workspace FROM fix_attempts")["workspace"]))
    real_merge = sandbox.merge_to_prod

    class SimulatedStop(BaseException):
        pass

    def interrupted(ws, changed):
        real_merge(ws, changed[:1])
        raise SimulatedStop()

    with monkeypatch.context() as patch:
        patch.setattr(sandbox, "merge_to_prod", interrupted)
        with pytest.raises(SimulatedStop):
            workflow.decide_approval(users["dev"], ap, "approved", wake=False)
    delivery.resume(advance_s=3600)
    current = snapshot(prod)
    print(files, "changed", [a != b for a,b in zip(original,current)])
    print(db.q1("SELECT content FROM messages ORDER BY id DESC"))
    try:
        workflow.decide_approval(users["dev"], ap, "approved", wake=False)
    except HTTPException as exc:
        print("Retry", exc.status_code, exc.detail)
    assert current in (original, expected), "Only part of a verified repair was installed after recovery"


def test_rejected_repair_cannot_prompt_for_confirmation(new_case, users):
    cid, ap = real_repair(new_case)
    workflow.decide_approval(users["dev"], ap, "rejected", "Needs another review", wake=False)
    ctx = ToolContext(case_id=cid, turn_id="after-decision")
    ok, out = run(ctx, "set_status", status="awaiting_validation",
                  reason="Please confirm the dashboard repair.")
    assert not ok, out
    with pytest.raises(HTTPException) as err:
        workflow.confirm_resolution(users["riya"], cid, wake=False)
    assert err.value.status_code == 409
