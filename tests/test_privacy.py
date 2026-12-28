"""Case privacy: one set of visibility rules for the agent's context, its tools, the API and the timeline.

riya and neha are unrelated requesters; priya (pm) and dev (engineer) are staff. Every check uses a marker phrase that
only appears in riya's case, so a leak anywhere (context, tool result, API payload, model input) is detectable.
"""
import json

from fastapi.testclient import TestClient

from conftest import run

from resolver import db, knowledge, llm, workflow
from resolver.agent import orchestrator
from resolver.agent.context import build_messages, render_case_file
from resolver.llm.fake import FakeLLM, call
from resolver.main import app

SECRET = "Lakeview branch WhatsApp template 132001"
RIYA_TEXT = f"Customers are not receiving WhatsApp reminders from the {SECRET} since Friday."
NEHA_TEXT = "WhatsApp reminders are not reaching customers since Friday."


def h(user):
    return {"X-User-Id": user}


def resolved_case_for_riya(new_case, users):
    """A resolved case of riya's: its resolution becomes CASE-n knowledge and riya's feedback becomes a lesson."""
    cid, ctx = new_case(RIYA_TEXT, user="riya")
    run(ctx, "set_classification", category="config_or_operational", confidence=0.9, rationale="template rejected")
    run(ctx, "set_status", status="awaiting_validation", reason="answer delivered",
        resolution=f"The {SECRET} was re-approved by the provider.")
    workflow.confirm_resolution(users["riya"], cid, "working again", wake=False)
    workflow.give_feedback(users["riya"], cid, "response", "incorrect", comment=f"mention the {SECRET}", wake=False)
    return cid


def test_unrelated_requesters_never_see_each_others_cases(new_case, users):
    riya_case = resolved_case_for_riya(new_case, users)
    assert db.q1("SELECT 1 FROM knowledge WHERE id=?", (f"CASE-{riya_case}",))
    neha_case, ctx = new_case(NEHA_TEXT, user="neha")

    # the agent's case file for neha's case: no title, text, resolution or lesson from riya's case
    case_file = render_case_file(neha_case)
    assert SECRET not in case_file and "Lakeview" not in case_file
    # but the agent may learn that a confidential similar case exists, so it can link a duplicate
    # (since 2026-12: by an opaque reference, so the model cannot repeat the other case's number to the requester)
    assert "match-" in case_file and "another requester's case" in case_file
    assert f"#{riya_case}" not in case_file.replace(f"#{neha_case}", "")

    ok, out = run(ctx, "search_knowledge", query="WhatsApp template not delivered")
    assert ok and SECRET not in out and f"CASE-{riya_case}" not in out and "LESSON-" not in out
    ok, out = run(ctx, "find_similar_cases", query="WhatsApp reminders not delivered")
    assert ok and SECRET not in out
    similar = json.loads(out)
    assert similar[0]["ref"].startswith("match-") and similar[0]["confidential"]
    assert "case_id" not in similar[0] and "title" not in similar[0]

    # organisation-wide knowledge stays available to everyone
    ok, out = run(ctx, "search_knowledge", query="calling hours window for recovery calls")
    assert ok and "POL-COMP-7" in out


def test_the_model_never_receives_another_requesters_case(new_case, users):
    riya_case = resolved_case_for_riya(new_case, users)
    neha_case, _ = new_case(NEHA_TEXT, user="neha")
    fake = FakeLLM([
        [call("find_similar_cases", query="WhatsApp reminders"), call("search_knowledge", query="WhatsApp template")],
        "Thanks, I'm looking into the WhatsApp delivery logs now.",
    ])
    llm.set_llm(fake)
    orchestrator.run_turn(neha_case)
    sent = json.dumps(fake.requests)
    assert len(fake.requests) == 2 and SECRET not in sent and "Lakeview" not in sent
    assert "match-" in sent and f"case #{riya_case}" not in sent  # an opaque pointer only, not the case number


def test_staff_and_an_explicit_participant_can_see_the_shared_case(new_case, users):
    riya_case = resolved_case_for_riya(new_case, users)
    neha_case, ctx = new_case(NEHA_TEXT, user="neha")
    # A staff member's own case has no requester audience to protect: the agent may use riya's resolution.
    staff_case, staff_ctx = new_case("WhatsApp reminder delivery is failing for some branches", user="priya")
    ok, out = run(staff_ctx, "search_knowledge", query="WhatsApp template not delivered")
    assert ok and f"CASE-{riya_case}" in out

    # Sharing is an explicit, authorised staff action. Afterwards neha's case may draw on riya's.
    workflow.add_participant(users["priya"], riya_case, "neha")
    ok, out = run(ctx, "search_knowledge", query="WhatsApp template not delivered")
    assert ok and f"CASE-{riya_case}" in out
    assert SECRET in render_case_file(neha_case)

    # But once a third requester joins neha's case, the shared material is withheld again for everyone on it.
    workflow.add_participant(users["priya"], neha_case, "arjun")
    ok, out = run(ctx, "search_knowledge", query="WhatsApp template not delivered")
    assert ok and f"CASE-{riya_case}" not in out


def test_api_follows_the_same_rules_when_switching_users(new_case, users):
    riya_case = resolved_case_for_riya(new_case, users)
    neha_case, ctx = new_case(NEHA_TEXT, user="neha")
    run(ctx, "find_similar_cases", query="WhatsApp reminders")
    with TestClient(app) as c:
        for user, can_see in (("riya", True), ("neha", False), ("priya", True), ("riya", True), ("neha", False)):
            assert (c.get(f"/api/cases/{riya_case}", headers=h(user)).status_code == 200) == can_see
            assert (c.get(f"/api/cases/{riya_case}/report.md", headers=h(user)).status_code == 200) == can_see
            ids = {r["id"] for r in c.get("/api/knowledge", params={"q": "WhatsApp template"}, headers=h(user)).json()}
            assert (f"CASE-{riya_case}" in ids) == can_see
        detail = c.get(f"/api/cases/{neha_case}", headers=h("neha")).json()
        assert all(s.get("case_id") != riya_case for s in detail["similar_cases"])
        assert SECRET not in json.dumps(detail)                       # case file dialog, activity, everything
        hidden = [a for a in detail["activity"] if a["action"] == "tool.find_similar_cases"]
        assert hidden and "hidden" in hidden[0]["details"]["result"]
        staff = c.get(f"/api/cases/{neha_case}", headers=h("priya")).json()
        shown = [a for a in staff["activity"] if a["action"] == "tool.find_similar_cases"]
        assert "hidden" not in shown[0]["details"]["result"]
        context = c.get(f"/api/cases/{neha_case}/context", headers=h("neha"))
        assert context.status_code == 200 and SECRET not in context.text
        # requesters cannot post into, confirm or reopen someone else's case
        assert c.post(f"/api/cases/{riya_case}/messages", json={"text": "me too"}, headers=h("neha")).status_code == 403
        assert c.post(f"/api/cases/{riya_case}/reopen", json={"text": "still broken"},
                      headers=h("neha")).status_code == 403


def test_linking_a_duplicate_does_not_share_the_original(new_case, users):
    riya_case, _ = new_case(RIYA_TEXT, user="riya")
    neha_case, ctx = new_case(NEHA_TEXT, user="neha")
    ok, out = run(ctx, "mark_duplicate", original_case_id=riya_case, rationale="same template rejection")
    res = json.loads(out)
    assert ok and res["requester_can_view_original"] is False and "original_title" not in res
    assert "neha" not in db.get_case(riya_case)["participants"]
    # the original's timeline is read by riya: neha's report is mentioned without its content
    event = db.q1("SELECT content FROM messages WHERE case_id=? AND content LIKE 'Duplicate report linked%'",
                  (riya_case,))["content"]
    assert "confidential" in event and NEHA_TEXT not in event
    assert db.q1("SELECT 1 FROM notifications WHERE recipient='role:pm' AND case_id=?", (riya_case,))
    with TestClient(app) as c:
        assert c.get(f"/api/cases/{riya_case}", headers=h("neha")).status_code == 403
    # neha is told what happened to the original, without its content
    workflow.close_case(users["priya"], riya_case, "template re-approved by the provider")
    note = db.q1("SELECT message FROM notifications WHERE recipient='neha' ORDER BY id DESC")["message"]
    assert f"case #{neha_case}" in note and "closed" in note and SECRET not in note


def test_notifications_cannot_pull_a_requester_into_a_case(new_case, users):
    cid, ctx = new_case(RIYA_TEXT, user="riya")
    ok, out = run(ctx, "notify_stakeholder", recipient="neha", message="Do you see this too?")
    assert not ok and "cannot see this case" in out
    ok, out = run(ctx, "notify_stakeholder", recipient="role:requester", message="anyone?")
    assert not ok
    assert db.get_case(cid)["participants"] == ["riya"]
    assert not db.q1("SELECT 1 FROM notifications WHERE recipient='neha'")


def test_similar_cases_are_filtered_before_ranking(new_case, users):
    """With k=1, a hidden best match must not consume the only slot (filtering after ranking would return nothing)."""
    riya_case, _ = new_case(RIYA_TEXT, user="riya")
    own_case, _ = new_case("WhatsApp reminders failing for my branch customers", user="neha")
    probe, _ = new_case(NEHA_TEXT, user="neha")
    from resolver import access
    top = knowledge.similar_cases(NEHA_TEXT, exclude_case_id=probe, k=1, allow=access.case_filter_for_case(probe))
    assert [s["case_id"] for s in top] == [own_case]
    assert riya_case != own_case
    messages = build_messages(probe)
    assert SECRET not in json.dumps(messages)
