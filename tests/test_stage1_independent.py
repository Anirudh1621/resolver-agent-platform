import pytest
from conftest import run
from test_live_findings import pair, blocked
from resolver import claims, db
from resolver.agent import tools_case

@pytest.mark.parametrize("reason", [
    "Both reports concern the same screen and the same date.",
    "I cannot tell whether the date is different.",
    "There is no difference in the payment amount.",
    "I have looked at both reports for 10 minutes.",
])
def test_no_evidence_of_difference(new_case, reason):
    a,b,ctx=pair(new_case)
    ref=tools_case.match_ref(b,db.get_case(a))
    ok,out=run(ctx,"dismiss_duplicate",match_ref=ref,reason=reason)
    assert not ok and tools_case.strong_matches(b), (reason,out)

def test_claims_after_block(new_case):
    cid,ctx=new_case()
    blocked(ctx)
    statements=[
        "The dashboard is back to normal.",
        "The issue has now been fully resolved.",
        "The incorrect totals have been fixed.",
        "I fixed it.",
        "The repair is live.",
        "The dashboard now shows the correct figures.",
    ]
    missed=[s for s in statements if not claims.check(cid,s)]
    assert not missed,missed

from test_live_findings import FakeLLM, llm, orchestrator, replies, claims, db

def test_no_false_success_sent_to_requester(new_case):
    cid,ctx=new_case()
    reply="The dashboard is back to normal."
    assert not claims.state(cid)["deployed"]
    llm.set_llm(FakeLLM([reply]*8))
    orchestrator.run_turn(cid)
    assert replies(cid)
    assert all(reply not in message for message in replies(cid)), replies(cid)
