"""Additional offline V04 probes. Run in an isolated Resolver copy."""
from conftest import run
from test_delivery import real_repair, SCREEN
from resolver import confirmation, workflow, delivery, sandbox, db
from fastapi import HTTPException
import json
import pytest

def test_reset_revokes_confirmation(new_case, users):
    cid, ap = real_repair(new_case)
    before = (sandbox.ensure_prod()/SCREEN).read_bytes()
    assert workflow.decide_approval(users["dev"], ap, "approved", "ok", wake=False)["case_status"] == "awaiting_validation"
    assert delivery.merged_repair(cid)["live_check"]["status"] == "passed"
    assert (sandbox.ensure_prod()/SCREEN).read_bytes()!=before
    version = confirmation.asked(cid)["version"]
    delivery.reset_production(users["admin"])
    assert (sandbox.ensure_prod()/SCREEN).read_bytes()==before
    try:
        result = workflow.confirm_resolution(users["riya"], cid, wake=False, version=version)
    except HTTPException as e:
        assert e.status_code == 409
    else:
        pytest.fail(f"Pre-reset confirmation accepted: {result}")
    assert db.get_case(cid)["status"] != "resolved"

@pytest.mark.parametrize("mode",["read","search"])
def test_source_boundaries(new_case, mode):
    _, ctx = new_case()
    path = "collections_app/columns.py"
    line = 'a = "hello\u2028world\f!"'
    (sandbox.ensure_prod()/path).write_text(line+'\nTARGET_LINE = 1\n',encoding='utf-8')
    if mode=="read":
        ok,out=run(ctx,"read_source_file",path=path)
        assert ok and line in out, repr(out)
    else:
        ok,out=run(ctx,"search_code",pattern="TARGET_LINE")
        assert ok and path+":2:" in out,out

@pytest.mark.parametrize("mode",["batch","legacy"])
def test_rescore_selection(tmp_path,monkeypatch,mode):
    from evals import rescore as r
    tmp_path = tmp_path / "batch"
    ids=list(r.specs())[:2]
    rows=[]
    for i,key in enumerate(ids):
        name=f"eval-{key}-done"
        d=tmp_path/name
        (d/"prod").mkdir(parents=True)
        (d/"resolver.db").touch()
        rows.append(dict(id=key,evidence=name,passed=bool(i),checks=[{"check":key,"passed":bool(i)}],complete=True))
    if mode=="batch":
        extra=tmp_path/f"eval-{ids[0]}-aborted"
        (extra/"prod").mkdir(parents=True)
        (extra/"resolver.db").touch()
    (tmp_path/("batch.json" if mode=="batch" else "result.json")).write_text(json.dumps(dict(results=rows,status="finished",interrupted=[dict(id=ids[0])] if mode=="batch" else [])))
    # Only exercise discovery and routing. No grader or database contents needed.
    monkeypatch.setattr(r.scoring_v3,"load",lambda path,**kw:path)
    monkeypatch.setattr(r.scoring_v3,"score",lambda ev,spec,checks,schemas:dict(received=checks))
    got=r.rescore(tmp_path)
    assert [(x["id"],x["received"]) for x in got]==[(x["id"],x["checks"]) for x in rows]
