"""Offline additional tests. Copy to Resolver/tests in a disposable copy."""
import json
import pytest
from conftest import run
from resolver import workflow
from test_live_findings import classify_bug, FULL_FIX
from test_reader_statements import answer
from test_v05_corrections import get, _evidence, V2
from evals import rescore

@pytest.mark.parametrize("record",[
    "My support reference number is 75000.",
    "The dashboard definitely does not show ₹75,000.",
    "Is the dashboard showing ₹75,000? I do not know.",
    "The ledger shows ₹75,000. The dashboard shows ₹60,000.",
])
def test_wrong_evidence(new_case, users,record):
    cid,ctx=new_case()
    classify_bug(ctx)
    workflow.post_message(users["riya"],cid,record,wake=False)
    claim="The dashboard shows the exact amount of ₹75,000."
    shown=answer(cid,claim)
    assert claim not in shown,shown

def test_candidate_source_stays_with_staff(new_case):
    cid,ctx=new_case()
    classify_bug(ctx)
    ok,out=run(ctx,"propose_fix",hypothesis="Date filter",root_cause="Date filter",edits=FULL_FIX)
    assert ok,out
    attempt=json.loads(out)["attempt_id"]
    path=FULL_FIX[0]["path"]
    ok,source=run(ctx,"read_source_file",path=path,attempt_id=attempt,start_line=18)
    assert ok,source
    marker=FULL_FIX[0]["replace"].splitlines()[0]
    assert marker in source
    def activity(user):
        return next(a["details"]["result"] for a in get(cid,user).json()["activity"] if a["action"]=="tool.read_source_file")
    assert marker in activity("dev")
    assert marker not in activity("riya")

@pytest.mark.parametrize("mode",["wrong_scenario","incomplete"])
def test_legacy_checks(new_case,tmp_path,mode):
    new_case()
    first,second=list(rescore.specs())[:2]
    root=tmp_path/"runs"
    name=_evidence(root,"eval-"+first+"-saved")
    row=dict(id=second if mode=="wrong_scenario" else first,complete=mode!="incomplete",evidence=name,checks=[V2],passed=False,score="0/1")
    (root/"result.json").write_text(json.dumps(dict(results=[row])))
    problems=[]
    got=rescore.rescore(root,problems)
    assert not any(c["check"]==V2["check"] for g in got for c in g["checks"]), (mode,problems)
    assert problems

@pytest.mark.parametrize("record,expected",[
    ("The dashboard shows ₹75,000.",True),
    ("The dashboard shows ₹60,000.",False)])
def test_matching_controls(new_case,users,record,expected):
    cid,ctx=new_case()
    classify_bug(ctx)
    workflow.post_message(users["riya"],cid,record,wake=False)
    claim="The dashboard shows the exact amount of ₹75,000."
    assert (claim in answer(cid,claim)) == expected
