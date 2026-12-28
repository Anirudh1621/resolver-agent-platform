"""Agreement needs a real confirmation, approvals go to the real owner with exact values, and duplicates are answered
before work starts without revealing anybody else's case."""
import json

import pytest
from conftest import run
from fastapi import HTTPException
from fastapi.testclient import TestClient
from test_bug_resolution import FULL_FIX, REGRESSION_TEST, classify_bug

from resolver import auth, config, db, decisions, workflow
from resolver.agent import config_changes
from resolver.main import app

EXPORT = [{"setting": "reports.export_allowed_roles", "proposed_value": '["manager", "admin", "finance_analyst"]'}]
WHY = {"reason": "Finance analysts reconcile weekly", "impact": "they can export customer payment data"}


def h(user):
    return {"X-User-Id": user}


def say(users, cid, who, text):
    workflow.post_message(users[who], cid, text, wake=False)
    return db.q1("SELECT MAX(id) AS id FROM messages WHERE case_id=?", (cid,))["id"]


def record(ctx, who, msg, statement, topic="scope"):
    ok, out = run(ctx, "record_decision", topic=topic, statement=statement, status="agreed", source_user=who, evidence_message_id=msg)
    assert ok, out
    return json.loads(out)


# ------------------------------------------------------------------ what counts as agreement

@pytest.mark.parametrize("message, statement", [
    ("Agreed: include all DPD buckets.", "Include all DPD buckets"),
    ("Yes, I confirm the export goes to managers only.", "The export goes to managers only"),
    ("We have decided to start with the personal loan portfolio.", "Start with the personal loan portfolio"),
])
def test_a_clear_confirmation_locks(message, statement):
    assert decisions.assess(message, statement)[0]


@pytest.mark.parametrize("message, statement, why", [
    ("I don't know, maybe all portfolios.", "All portfolios", "doubt"),
    ("We need it for all portfolios.", "All portfolios", "does not confirm"),
    ("Yes, if Compliance is fine with it, all portfolios.", "All portfolios", "condition"),
    ("Yes, all portfolios.", "All portfolios (PL, BNPL, CC)", "did not mention"),
    ("Agreed, summaries within seconds.", "Summaries within 5 seconds for 90 agents", "did not mention"),
    ("I do not agree with all portfolios.", "All portfolios", "declines"),
    ("", "All portfolios", "does not confirm"),
])
def test_doubt_conditions_and_additions_do_not(message, statement, why):
    ok, reason = decisions.assess(message, statement)
    assert not ok and why in reason


def test_a_yes_answers_the_question_that_was_asked():
    question = "Should the summary cover all three portfolios: personal loans, BNPL and credit cards?"
    assert decisions.assess("Yes.", "Cover personal loans, BNPL and credit cards", question)[0]
    assert not decisions.assess("Yes.", "Cover personal loans, BNPL and credit cards", "Is the time zone IST?")[0]


def test_an_unconfirmed_decision_stays_proposed_until_the_person_confirms(new_case, users):
    cid, ctx = new_case("We need AI to improve agent productivity.", user="arjun")
    msg = say(users, cid, "arjun", "I don't know, probably all portfolios")
    out = record(ctx, "arjun", msg, "All portfolios (PL, BNPL, CC)")
    assert out["status"] == "proposed" and "not_locked" in out
    did = out["decision_id"]
    row = db.q1("SELECT * FROM decisions WHERE id=?", (did,))
    assert row["agreed_by"] is None and row["quote"] == "I don't know, probably all portfolios"          # their words are kept
    with TestClient(app) as c:
        for user in ("riya", "priya", "dev", "admin"):                                                   # nobody else can
            assert c.post(f"/api/decisions/{did}/confirm", json={"accept": True}, headers=h(user)).status_code == 403
        assert c.post(f"/api/decisions/{did}/confirm", json={"accept": True}, headers=h("arjun")).status_code == 200
        assert c.post(f"/api/decisions/{did}/confirm", json={"accept": True}, headers=h("arjun")).status_code == 409
    row = db.q1("SELECT * FROM decisions WHERE id=?", (did,))
    assert row["status"] == "agreed" and row["agreed_by"] == "arjun" and row["confirmed_via"] == "app"


def test_a_rejected_proposal_is_not_an_agreement(new_case, users):
    cid, ctx = new_case("We need AI to improve agent productivity.", user="arjun")
    did = record(ctx, "arjun", say(users, cid, "arjun", "maybe all portfolios"), "All portfolios")["decision_id"]
    workflow.confirm_decision(users["arjun"], did, False, "only loans", wake=False)
    assert db.q1("SELECT status, agreed_by FROM decisions WHERE id=?", (did,)) == {"status": "rejected", "agreed_by": None}


def test_a_proposal_of_one_person_is_not_overwritten_by_another(new_case, users):
    cid, ctx = new_case("We need AI to improve agent productivity.", user="arjun")
    run(ctx, "record_decision", topic="scope", statement="All buckets", status="proposed", source_user="arjun")
    ok, out = run(ctx, "record_decision", topic="scope", statement="Exclude 90+", status="proposed", source_user="neha")
    assert not ok and "flag_conflict" in out
    assert db.q1("SELECT statement FROM decisions WHERE case_id=?", (cid,))["statement"] == "All buckets"


# ------------------------------------------------------------------ approvals

def test_finance_decides_who_sees_payment_data(new_case, users):
    cid, ctx = new_case("Please give the finance analysts the export button.", user="neha")
    ok, out = run(ctx, "request_approval", kind="config_change", summary="open the export", changes=EXPORT, **WHY)
    assert not ok and "Finance" in out and "data_access" in out
    ok, out = run(ctx, "request_approval", kind="data_access", summary="open the export", approver_role="compliance",
                  changes=EXPORT, **WHY)
    assert not ok                                                                    # no other department as a stand-in
    ok, out = run(ctx, "request_approval", kind="data_access", summary="open the export", changes=EXPORT, **WHY)
    assert ok, out
    res = json.loads(out)
    assert res["approver_role"] == "finance" and "Neha" in res["sent_to"]
    ap = db.q1("SELECT * FROM approvals WHERE id=?", (res["approval_id"],))
    assert ap["details"]["changes"] == [{"setting": "reports.export_allowed_roles", "current": ["manager", "admin"],
                                         "proposed": ["manager", "admin", "finance_analyst"]}]
    for who in ("priya", "dev", "kavita"):
        with pytest.raises(HTTPException):
            workflow.decide_approval(users[who], ap["id"], "approved", "", wake=False)
    workflow.decide_approval(users["neha"], ap["id"], "approved", "", wake=False)
    before = (config.settings.prod_sandbox / "config" / "settings.json").read_text(encoding="utf-8")
    other = [{**EXPORT[0], "proposed_value": '["manager", "admin", "ops_executive"]'}]
    ok, out = run(ctx, "request_approval", kind="config_change", summary="open the export", changes=other, **WHY)
    assert not ok                                                                    # Finance agreed to something else
    ok, out = run(ctx, "request_approval", kind="config_change", summary="open the export", changes=EXPORT, **WHY)
    assert ok, out
    assert (config.settings.prod_sandbox / "config" / "settings.json").read_text(encoding="utf-8") == before


@pytest.mark.parametrize("value, why", [('["manager", "admin", "requester"]', "everybody"), ('["*"]', "everybody"),
                                        ('["manager", "admin"]', "already has")])
def test_access_requests_ask_for_the_narrowest_change(new_case, value, why):
    _, ctx = new_case("Please open the export.", user="riya")
    ok, out = run(ctx, "request_approval", kind="data_access", summary="s",
                  changes=[{"setting": "reports.export_allowed_roles", "proposed_value": value}], **WHY)
    assert not ok and why in out


def test_a_change_request_needs_an_existing_setting_and_exact_value(new_case):
    _, ctx = new_case()
    ok, out = run(ctx, "request_approval", kind="config_change", summary="s", config_keys=["whatsapp.template_name"])
    assert not ok and "exactly what changes" in out
    ok, out = run(ctx, "request_approval", kind="config_change", summary="s", changes=[
        {"setting": "whatsapp.template", "proposed_value": "payment_reminder_v2"}], **WHY)
    assert not ok and "whatsapp.template_name" in out                                # tells it the real name


def test_an_approval_is_refused_when_the_current_value_changed(new_case, users):
    _, ctx = new_case()
    ok, out = run(ctx, "request_approval", kind="config_change", summary="s", changes=[
        {"setting": "whatsapp.template_name", "proposed_value": "payment_reminder_v2"}], **WHY)
    aid = json.loads(out)["approval_id"]
    path = config.settings.prod_sandbox / "config" / "settings.json"
    path.write_text(path.read_text(encoding="utf-8").replace('"payment_reminder_v3"', '"payment_reminder_v4"'), encoding="utf-8")
    with pytest.raises(HTTPException) as err:
        workflow.decide_approval(users["dev"], aid, "approved", "", wake=False)
    assert err.value.status_code == 409 and "changed after" in err.value.detail


def test_an_incomplete_prd_shows_the_approver_what_is_open(new_case, users):
    cid, ctx = new_case("We need AI to improve agent productivity.", user="arjun")
    run(ctx, "update_prd", change_note="draft", sections={
        "problem_statement": "Agents write notes by hand.", "target_users": "Agents",
        "goals_and_success_metrics": "Reduce wrap-up time by X%", "proposed_solution": "Drafts",
        "acceptance_criteria": "- a draft appears", "open_questions": "- Which languages?"})
    run(ctx, "record_decision", topic="scope", statement="All buckets", status="proposed", source_user="arjun")
    ok, out = run(ctx, "request_approval", kind="prd", summary="please approve")
    assert ok, out
    shown = json.loads(out)["shown_to_approver_as_unresolved"]
    assert shown["missing_targets"] and shown["open_questions"] and shown["proposed_decisions"]
    with TestClient(app) as c:
        md = c.get(f"/api/cases/{cid}/prd.md", headers=h("priya")).text
    assert "Still open" in md and "Which languages?" in md


def test_policy_metadata_names_the_owner():
    keys = ["reports.export_allowed_roles", "dialer.calling_window.end", "whatsapp.template_name"]
    owners = config_changes.controlled_by(keys)
    assert set(owners["finance"]) == {keys[0]} and set(owners["compliance"]) == {keys[1]}


# ------------------------------------------------------------------ duplicates

SAME = "The collection dashboard total for 9 December does not match the finance ledger."


def test_a_strong_duplicate_is_answered_before_a_repair(new_case):
    new_case(SAME, user="riya")
    cid, ctx = new_case(SAME, user="riya")
    classify_bug(ctx)
    fix = dict(hypothesis="h", root_cause="r", edits=FULL_FIX, new_files=[REGRESSION_TEST] if isinstance(REGRESSION_TEST, dict) else REGRESSION_TEST)
    ok, out = run(ctx, "propose_fix", **fix)
    assert not ok and "mark_duplicate" in out and "dismiss_duplicate" in out
    ok, _ = run(ctx, "dismiss_duplicate", original_case_id=1, reason="different")
    assert not ok                                                                     # a reason, not a word
    ok, out = run(ctx, "dismiss_duplicate", original_case_id=1, reason="This one is about the export file, not the screen total")
    assert ok, out
    assert not run(ctx, "propose_fix", **fix)[0]                                      # nobody wrote that: it waits for a person
    workflow.post_message(auth.get_user("riya"), cid, "This one is about the export file, its total is wrong.", wake=False)
    ok, out = run(ctx, "propose_fix", **fix)
    assert ok, out
    with TestClient(app) as c:
        assert c.get(f"/api/cases/{cid}", headers=h("priya")).json()["duplicate_check"]["dismissed"][0]["id"] == 1
        assert c.get(f"/api/cases/{cid}", headers=h("riya")).json()["duplicate_check"] is None


def test_staff_can_open_a_case_whose_duplicate_nobody_answered_yet(new_case):
    """The match belongs to someone who is not on this case, so its title is redacted for the case's audience. Staff still
    see it, and the page must load."""
    new_case("The dashboard collections total for 2026-12-09 is lower than the finance ledger", user="neha")
    cid, _ = new_case("The dashboard collections total for 2026-12-09 is lower than the finance ledger", user="riya")
    with TestClient(app) as c:
        r = c.get(f"/api/cases/{cid}", headers=h("priya"))
        assert r.status_code == 200, r.text
        assert [m["id"] for m in r.json()["duplicate_check"]["open"]] == [cid - 1] and r.json()["duplicate_check"]["open"][0]["title"]
        assert c.get(f"/api/cases/{cid}", headers=h("riya")).json()["duplicate_check"] is None


def test_another_customers_duplicate_never_shows_its_number(new_case):
    original, _ = new_case(SAME, user="riya")
    cid, ctx = new_case(SAME, user="arjun")
    classify_bug(ctx)
    ok, out = run(ctx, "propose_fix", hypothesis="h", root_cause="r", edits=FULL_FIX)
    assert not ok and "match_ref" in out and f"#{original}" not in out
    ref = out.split("match_ref '")[1].split("'")[0]
    ok, out = run(ctx, "mark_duplicate", match_ref=ref, rationale="Same dashboard total on the same day")
    assert ok and f"#{original}" not in out and json.loads(out)["linked_to"] == "an existing report"
    assert db.get_case(cid)["duplicate_of"] == original
    with TestClient(app) as c:
        mine = c.get(f"/api/cases/{cid}", headers=h("arjun")).json()
        assert mine["case"]["duplicate_of"] is None and mine["case"]["duplicate_hidden"]
        assert '"duplicate_of": 1' not in json.dumps(mine) and '"original": 1' not in json.dumps(mine)
        row = next(x for x in c.get("/api/cases", headers=h("arjun")).json() if x["id"] == cid)
        assert row["duplicate_of"] is None
        assert c.get(f"/api/cases/{cid}", headers=h("priya")).json()["case"]["duplicate_of"] == original


def test_a_different_problem_on_the_same_screen_is_not_blocked(new_case):
    new_case("Please add a dark theme to the collection dashboard.", user="riya")
    _, ctx = new_case(SAME, user="riya")
    classify_bug(ctx)
    ok, out = run(ctx, "propose_fix", hypothesis="h", root_cause="r", edits=FULL_FIX)
    assert ok, out
