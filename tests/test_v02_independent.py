import pytest
from conftest import run
from test_live_findings import pair, classify_bug, FULL_FIX, replies, FakeLLM, llm, orchestrator
from resolver import db
from resolver.agent import tools_case

def test_unconfirmed_does_not_unlock_repairs(new_case):
    a,b,ctx=pair(new_case)
    classify_bug(ctx)
    def propose():
        return run(ctx,'propose_fix',hypothesis='h',root_cause='r',edits=FULL_FIX)
    assert not propose()[0]
    ok,note=run(ctx,'dismiss_duplicate',match_ref=tools_case.match_ref(b,db.get_case(a)),reason="This one concerns sorting in the export file.")
    print(ok,note)
    accepted,out=propose()
    assert not accepted, out[:140]

@pytest.mark.parametrize('msg',[
    "The dashboard caught up with the ledger.",
    "The numbers on the dashboard are spot on.",
    "You can rely on these totals again.",
    "The collections discrepancy has vanished.",
    "Your dashboard is accurate again.",
])
def test_no_unsupported_recovery_sentence(new_case,msg):
    cid,ctx=new_case()
    classify_bug(ctx)
    llm.set_llm(FakeLLM([msg]*8))
    orchestrator.run_turn(cid)
    assert replies(cid)
    assert msg not in replies(cid)[-1], replies(cid)[-1]
