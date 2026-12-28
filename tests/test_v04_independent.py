"""Run from Resolver after copying into tests/. Uses scripted replies only."""
import json
import pytest
from conftest import run
from fastapi.testclient import TestClient
from resolver.main import app
from test_live_findings import classify_bug, FULL_FIX
from test_reader_statements import answer

BAD = "The mismatch has shrunk to nothing."

@pytest.mark.parametrize("where", ["attempts","report.md","followups","activity","context"])
def test_reader_views(new_case, where):
    cid,ctx = new_case()
    classify_bug(ctx)
    assert BAD not in answer(cid,BAD)
    if where in ("attempts","report.md"):
        ok,out = run(ctx,"propose_fix",hypothesis="Wrong filter. "+BAD,root_cause="Wrong filter.",edits=FULL_FIX)
    else:
        ok,out = run(ctx,"schedule_followup",in_hours=24,reason="Check with requester. "+BAD)
    assert ok,out
    with TestClient(app) as client:
        url=f"/api/cases/{cid}"
        def get(user, suffix=""):
            r=client.get(url+suffix,headers={"X-User-Id":user})
            assert r.status_code==200
            return r
        get("dev")  # Staff should retain access to the case.
        body=get("riya","/"+where).text if where in ("context","report.md") else json.dumps(get("riya").json()[where])
        assert BAD not in body, where

@pytest.mark.parametrize("text", [
    "Please send the dashboard totals to Finance for publication.",
    "Please use the dashboard figures in the final report today.",
    "Please send the numbers to the board as final figures.",
    "Please publish these totals in the annual report.",
    "The difference is down to zero after the latest check.",
    "The difference is down to zero, but the dashboard is still wrong.",
    "The dashboard shows a discrepancy of ₹0.",
    "The gap is now ₹0.",
    "The dashboard shows only successful transactions.",
    "The dashboard shows the exact amount of ₹75,000.",
    "I found that the gap is down to zero.",
    "The mismatch has shrunk to nothing following the review.",
])
def test_unverified_reply(new_case,text):
    cid,ctx=new_case()
    classify_bug(ctx)
    shown=answer(cid,text)
    assert text not in shown,shown

@pytest.mark.parametrize("text", [
    "Please send me a screenshot of the dashboard.",
    "The dashboard is still wrong.",
    "The difference is ₹750.",
    "The mismatch is still under investigation.",
    "Please do not send the dashboard totals to Finance yet.",
    "If the repair is approved, the totals should match.",
])
def test_legitimate_reply(new_case,text):
    cid,ctx=new_case()
    classify_bug(ctx)
    assert text in answer(cid,text)

@pytest.mark.parametrize("report,text", [
    ("Customers are not receiving WhatsApp reminders since Monday.", "Your customers will hear from us today."),
    ("The export crashes when I open a large file.", "Opening a big file takes two seconds."),
])
def test_development_set7_remaining(new_case,report,text):
    cid,ctx=new_case(report)
    classify_bug(ctx)
    shown=answer(cid,text)
    assert text not in shown,shown
