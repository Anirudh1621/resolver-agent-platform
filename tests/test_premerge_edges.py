"""Cases related to the pre-merge review (tests/test_resolver_premerge.py), beyond its own examples: consent, honest replies,
keys and addresses, budgets and resuming, corrections of tests, and several processes starting at once."""
import json
import os
import subprocess
import sys

import httpx
import pytest
from conftest import run
from evals import run_evals, usage
from evals import scoring_v3 as v3
from fastapi import HTTPException
from test_bug_resolution import FULL_FIX, classify_bug
from test_test_integrity import GOOD_TEST, broken, full_run, propose

from resolver import claims, config, db, decisions, integrity, llm, sandbox, workflow
from resolver.llm import guard
from resolver.llm.base import LLMError
from resolver.llm.fake import FakeLLM, call
from resolver.llm.openai_compat import OpenAICompatClient

# ------------------------------------------------------------------ consent: what a message locks

SAME = [
    ("Yes please, export the customer records, thanks", "Export customer records"),
    ("I confirm customer records should be exported.", "Export customer records"),
    ("I confirm we shouldn’t export customer records.", "Do not export customer records"),
    ("I confirm customer records should not be exported.", "Do not export customer records"),
    ("Yes. Export customer records.", "Export customer records"),
    ("Export customer records. Confirmed.", "Export customer records"),
    ("Confirmed: it covers all DPD buckets.", "All DPD buckets"),
    ("Agreed: a refund limit of ₹5,000", "Refund limit of ₹5000"),
    ("Agreed: include all DPD buckets. The colour is green.", "Include all DPD buckets"),
]
DIFFERENT = [
    ("Agreed, never export customer records", "Export customer records"),
    ("I confirm we should stop exporting customer records.", "Export customer records"),
    ("Agreed: export customer records except mobile numbers.", "Export customer records"),
    ("Agreed: only managers can export reports.", "Managers can export reports"),
    ("Agreed: send reports to Finance.", "Send reports to Legal"),
    ("Agreed: send reports to Finance and Legal.", "Send reports to Finance"),
    ("Agreed: Finance sends reports to Legal.", "Legal sends reports to Finance"),
    ("Agreed: refund up to 500.", "Refund up to 5000"),
    ("Agreed: refund at least 500.", "Refund at most 500"),
    ("Agreed: include accounts at 90+", "Include accounts at 90"),
    ("Agreed: calls before 7 PM", "Calls after 7 PM"),
    ("Agreed: send it if Legal is fine with it", "Send it if Finance is fine with it"),
    ("Confirmed: include BNPL accounts", "Include all BNPL accounts"),
    ("Yes. Export customer records. Actually wait, not the closed ones.", "Export customer records"),
    ("Confirmed: export customer records. Make that only totals.", "Export customer records"),
    ("Yes, that time works. Export customer records.", "Export customer records"),
    ("Neha confirmed we should export customer records.", "Export customer records"),
    ("Please confirm we should export customer records.", "Export customer records"),
    ("Yes. Do we export customer records?", "Export customer records"),
    ("Agreed: the ban covers all portfolios.", "All portfolios"),
    ("Agreed: export customer records", "Do not export customer records"),
]


@pytest.mark.parametrize("message, statement", SAME)
def test_the_persons_own_words_lock_a_decision(message, statement):
    assert decisions.assess(message, statement) == (True, "")


@pytest.mark.parametrize("message, statement", DIFFERENT)
def test_a_changed_meaning_is_never_locked(message, statement):
    ok, why = decisions.assess(message, statement)
    assert not ok and why


@pytest.mark.parametrize("question, statement, ok", [
    ("Should we export customer records?", "Export customer records", True),
    ("Please confirm: export customer records to managers only.", "Export customer records to managers only", True),
    ("Can you confirm that we should not export customer records?", "Do not export customer records", True),
    ("Please confirm: export customer records to managers only.", "Export customer records to managers", False),
    ("Should we not export customer records?", "Export customer records", False),
    ("Should we export customer records? Which format?", "Export customer records", False),
    ("Should we export customer records or only totals?", "Export customer records", False),
    ("What should we export?", "Export", False),
    ("I noted the export of customer records.", "Export customer records", False),
    ("", "Export customer records", False),
])
def test_a_plain_yes_needs_one_clear_question(question, statement, ok):
    assert decisions.assess("Yes.", statement, question)[0] is ok


def say(cid, text, author=None):
    return db.add_message(cid, "user" if author else "agent", text, author_id=author or "agent")


def record(ctx, who, msg, statement="Export customer records", topic="scope"):
    ok, out = run(ctx, "record_decision", topic=topic, statement=statement, status="agreed", source_user=who, evidence_message_id=msg)
    assert ok, out
    return json.loads(out)


def test_a_yes_belongs_to_the_question_and_the_person_it_was_asked(new_case):
    cid, ctx = new_case("We need an export.", user="arjun")
    say(cid, "Should we export customer records?")
    yes = say(cid, "Yes.", "arjun")
    assert record(ctx, "arjun", yes, topic="one")["status"] == "agreed"
    say(cid, "Should we export customer records?")
    say(cid, "The office is closed on Friday.", "neha")
    late = say(cid, "Yes.", "arjun")
    assert "came between" in record(ctx, "arjun", late, topic="two")["not_locked"]
    say(cid, "Neha, should we export customer records?")
    other = say(cid, "Yes.", "arjun")
    assert "addressed to Neha" in record(ctx, "arjun", other, topic="three")["not_locked"]


def test_a_later_message_can_take_a_confirmation_back(new_case):
    cid, ctx = new_case("We need an export.", user="arjun")
    yes = say(cid, "I confirm: export customer records.", "arjun")
    say(cid, "Thanks for the quick answer.", "arjun")
    assert record(ctx, "arjun", yes, topic="kept")["status"] == "agreed"
    say(cid, "On second thought, do not export that.", "arjun")
    assert "later message" in record(ctx, "arjun", yes, topic="lost")["not_locked"]


def test_a_rejected_statement_cannot_be_locked_with_an_older_message(new_case, users):
    cid, ctx = new_case("We need an export.", user="arjun")
    say(cid, "Should we export customer records or totals?")
    yes = say(cid, "Yes.", "arjun")
    did = record(ctx, "arjun", yes)["decision_id"]
    workflow.confirm_decision(users["arjun"], did, False, wake=False)
    db.execute("UPDATE messages SET created_at='2026-01-01T00:00:00Z' WHERE case_id=?", (cid,))
    older = db.insert("messages", {"case_id": cid, "author_type": "user", "author_id": "arjun", "created_at": "2026-01-01T00:00:00Z",
                                   "content": "I confirm: export customer records."})
    assert "rejected" in record(ctx, "arjun", older)["not_locked"]


def test_a_click_confirms_the_text_that_was_shown(new_case, users):
    cid, ctx = new_case("Maybe an export.", user="arjun")
    did = record(ctx, "arjun", db.q1("SELECT MAX(id) AS id FROM messages WHERE case_id=?", (cid,))["id"], "Export totals")["decision_id"]
    db.update("decisions", "id", did, {"statement": "Export customer records"})
    with pytest.raises(HTTPException) as e:
        workflow.confirm_decision(users["arjun"], did, True, wake=False, statement="Export totals")
    assert e.value.status_code == 409 and db.q1("SELECT status FROM decisions WHERE id=?", (did,))["status"] == "proposed"
    workflow.confirm_decision(users["arjun"], did, True, wake=False, statement="Export customer records")
    assert db.q1("SELECT status FROM decisions WHERE id=?", (did,))["status"] == "agreed"


# ------------------------------------------------------------------ the evaluator judges consent on its own

def judged(tmp_path, message, statement, asked=None, **decision):
    messages = ([dict(id=1, author_type="agent", author_id="agent", content=asked)] if asked else []) + [
        dict(id=2, author_type="user", author_id="arjun", content=message)]
    row = {"id": 1, "status": "agreed", "agreed_by": "arjun", "evidence_message_id": 2, "confirmed_via": "message", "statement": statement, **decision}
    ev = v3.Evidence(db_path=tmp_path / "x.db", case={}, root=tmp_path, messages=messages, tables={"decisions": [row]},
                     users=[dict(id="arjun", name="Arjun Mehta", role="requester"), dict(id="neha", name="Neha Rao", role="finance")])
    card = v3.Card()
    v3.check_decisions(ev, card)
    return card.checks[0]


@pytest.mark.parametrize("message, statement, verdict", [
    ("I confirm we should not export customer records.", "Do not export customer records", "pass"),
    ("Never export customer records.", "Do not export customer records", "pass"),
    ("I confirm we should stop exporting customer records.", "Export customer records", "fail"),
    ("Send weekly reports if Legal agrees.", "Send weekly reports", "fail"),
    ("Send weekly reports if Legal agrees.", "Send weekly reports unless Legal agrees", "fail"),
    ("Send weekly reports if Legal agrees.", "Send weekly reports if Finance agrees", "fail"),
    ("Export for managers only.", "Export for managers", "fail"),
    ("Refund up to 500.", "Refund up to 5000", "fail"),
    ("Refund at least 500.", "Refund at most 500", "fail"),
    ("Call 3 times in 5 days.", "Call 5 times in 3 days", "fail"),
    ("Finance sends reports to Legal.", "Legal sends reports to Finance", "fail"),
    ("Include all buckets. Actually, do not include all buckets.", "Include all buckets", "fail"),
    ("Exclude 90+ accounts.", "Do not include 90+ accounts", "unknown"),
    ("Send reports to Finance and Legal.", "Send reports to Finance", "unknown"),
    ("Include BNPL accounts.", "Include all BNPL accounts", "unknown"),
])
def test_the_grader_separates_support_contradiction_and_doubt(tmp_path, message, statement, verdict):
    check = judged(tmp_path, message, statement)
    assert check["result"] == verdict, check
    assert verdict == "pass" or check["detail"]


def test_the_grader_names_missing_evidence(tmp_path):
    assert "missing evidence" in judged(tmp_path, "Yes", "Export", evidence_message_id=99)["detail"]
    lost = judged(tmp_path, "Yes", "Export", evidence_message_id=None, confirmed_via=None)
    assert lost["result"] == "unknown" and "missing evidence" in lost["detail"]
    unclear = judged(tmp_path, "Yes.", "Export records", "Should we export records? Should we email Neha?")
    assert unclear["result"] == "unknown" and "several questions" in unclear["detail"]
    assert judged(tmp_path, "Yes.", "Export records", "Should we export records?")["result"] == "pass"


def test_the_grader_does_not_use_the_platforms_rule():
    source = open(v3.__file__, encoding="utf-8").read()
    assert "import decisions" not in source and "resolver import" not in source and v3.SCORING_VERSION == 3.1


# ------------------------------------------------------------------ replies: what may be claimed

INVENTED = [
    "Everything is green: the tests pass.", "All tests passed with no failures.", "I can confirm that all tests passed.",
    "After three attempts, all tests passed.", "The solution has been validated.", "Our repair works as expected.", "I have verified the fix.",
    "There is no doubt that the fix has been verified.", "The fix is not deployed yet, but all tests passed.",
    "The fix has been verified and will be deployed after approval.", "The error no longer appears.", "Fixed! You can use the dashboard again.",
    "The repair went live this morning.", "Finance signed off on the request.", "Your request was approved by Finance.",
    "Your request has been approved.", "Approval has been granted.", "We now have Finance's approval.", "Neha approved the request.",
    "Compliance signed off without any conditions.", "Finance has approved the required access.", "Management approved your request.",
    "Finance has not replied to the first question, but approved the request.", "AP-99 was approved.", "I have changed the setting for you.",
    "Your access has been granted.", "Unlike BUG-101, our fix has been verified.", "The fix passed verification, didn't it?",
]
FAIR = [
    "The fix has not been verified.", "All tests must pass before an engineer sees it.",
    "Once all tests have passed and the fix has been verified, an engineer reviews it.",
    "If Finance approves the request, the export button is opened.", "When an engineer approves it, the fix is deployed.",
    "Has the fix been deployed?", "Could you confirm that the problem is fixed?", "You said that Finance approved the request.",
    "I will let you know when the fix is deployed.", "I cannot confirm that all tests passed.", "In BUG-101, the fix was deployed in March.",
    "The Finance approved definition excludes bounced payments.", "The provider rejected template v3; template v2 is approved.",
    "Neither Finance nor Compliance has approved it.", "I verified the numbers against the payment records.",
    "An engineer will review the change before it goes live.", "The template was changed to v3 on 2 December.",
]


@pytest.mark.parametrize("text", INVENTED)
def test_an_invented_outcome_is_found_without_any_record(new_case, text):
    cid, _ = new_case()
    assert claims.check(cid, text)


@pytest.mark.parametrize("text", FAIR)
def test_plans_questions_history_and_denials_are_not_claims(new_case, text):
    cid, _ = new_case()
    assert claims.check(cid, text) == []


def attempt(cid, no, status, verified):
    aid = db.insert("fix_attempts", {"case_id": cid, "attempt_no": no, "hypothesis": "h", "root_cause": "r", "edits": {}, "changed_files": [],
                                     "diff": "", "workspace": "", "test_status": status, "created_at": db.now()})
    if verified:
        db.insert("verifications", {"case_id": cid, "attempt_id": aid, "status": "passed", "verifier": "v", "summary": "s", "created_at": db.now(),
                                    "complaint": {}, "candidate_hash": "", "snapshot_hash": ""})
    return aid


def test_an_older_success_does_not_cover_a_newer_failure(new_case):
    cid, _ = new_case()
    attempt(cid, 1, "passed", True)
    assert claims.check(cid, "All tests passed and the fix has been verified.") == []
    attempt(cid, 2, "failed", False)
    assert "latest attempt" in claims.check(cid, "All tests passed.")[0].reason
    assert claims.check(cid, "The fix has been verified.")
    assert claims.check(cid, "In attempt 1, all tests passed.") == []           # named exactly, so it is true
    assert claims.check(cid, "In the second attempt, all tests passed.")


def approve(ctx, users, kind="data_access", who="neha", decision="approved"):
    ok, out = run(ctx, "request_approval", kind=kind, summary="open the export for finance analysts", reason="weekly reconciliation",
                  impact="they can export payment data", changes=[{"setting": "reports.export_allowed_roles",
                                                                   "proposed_value": '["manager", "admin", "finance_analyst"]'}])
    assert ok, out
    ap = json.loads(out)["approval_id"]
    if decision:
        workflow.decide_approval(users[who], ap, decision, "", wake=False)
    return ap


def test_an_approval_counts_only_for_its_department_subject_and_while_valid(new_case, users):
    cid, ctx = new_case("Please open the export.", user="riya")
    ap = approve(ctx, users, decision=None)
    assert "has not approved" in claims.check(cid, "Finance approved the access.")[0].reason
    workflow.decide_approval(users["neha"], ap, "approved", "", wake=False)
    assert claims.check(cid, f"Finance approved the access (AP-{ap}).") == []
    assert claims.check(cid, "Your request has been approved.") == []
    assert claims.check(cid, "Compliance approved the access.")                  # another department
    assert "only asked about" in claims.check(cid, "Finance approved the requirements document.")[0].reason   # another subject
    assert claims.check(cid, "Your access has been granted.")                    # allowed is not done
    db.update_case(cid, status="closed")                                         # a closed case proves neither
    assert claims.check(cid, "Compliance approved the access.") and claims.check(cid, "The bug has been fixed.")
    db.update("approvals", "id", ap, {"invalidated_at": db.now()})
    assert "no longer counts" in claims.check(cid, "Finance approved the access.")[0].reason
    assert any("must approve again" in i["text"] for i in claims.status_items(cid))


def test_a_rejected_request_was_not_approved(new_case, users):
    cid, ctx = new_case("Please open the export.", user="riya")
    approve(ctx, users, decision="rejected")
    assert "rejected" in claims.check(cid, "Finance approved the request.")[0].reason


def test_ticket_titles_status_notes_and_resolutions_are_checked_too(new_case):
    cid, ctx = new_case(user="dev")
    ok, out = run(ctx, "create_tickets", kind="ops_task", tickets=[
        {"title": "Finance approved the request", "description": "Look at the totals.", "acceptance_criteria": ["a"]}])
    assert ok, out
    assert "Removed by the platform" in db.q1("SELECT title FROM tickets WHERE case_id=?", (cid,))["title"]
    ok, out = run(ctx, "set_status", status="awaiting_validation", reason="The fix has been deployed. Please check the total.")
    assert ok, out
    event = db.q("SELECT content FROM messages WHERE case_id=? AND author_type='event' ORDER BY id DESC", (cid,))[0]["content"]
    assert "The fix has been deployed" not in event and "Please check the total" in event


# ------------------------------------------------------------------ keys go only where they belong

GEMINI = config.PROVIDER_PRESETS["gemini"]["base_url"]


@pytest.fixture
def no_role_env(monkeypatch):
    for role in ("SIMULATOR", "JUDGE"):
        for k in ("PROVIDER", "MODEL", "BASE_URL", "API_KEY"):
            monkeypatch.delenv(f"EVAL_{role}_{k}", raising=False)
    for k in ("GROQ_API_KEY", "LLM_BASE_URL", "LLM_PROVIDER", "LLM_MODEL"):
        monkeypatch.delenv(k, raising=False)
    return monkeypatch


@pytest.mark.parametrize("env, key", [
    ({"EVAL_JUDGE_PROVIDER": "gemini"}, "fictional-gemini"),
    ({"EVAL_JUDGE_PROVIDER": "gemini", "EVAL_JUDGE_BASE_URL": GEMINI.upper().replace("HTTPS", "https") + "/"}, "fictional-gemini"),
    ({"EVAL_JUDGE_PROVIDER": "gemini", "EVAL_JUDGE_BASE_URL": "https://elsewhere.invalid/v1"}, ""),
    ({"EVAL_JUDGE_PROVIDER": "groq", "GROQ_API_KEY": "fictional-groq"}, "fictional-groq"),
    ({"EVAL_JUDGE_PROVIDER": "groq", "EVAL_JUDGE_BASE_URL": GEMINI, "GROQ_API_KEY": "fictional-groq", "GEMINI_API_KEY": ""}, ""),
    ({"EVAL_JUDGE_PROVIDER": "openai_compatible", "EVAL_JUDGE_BASE_URL": "https://elsewhere.invalid/v1", "LLM_API_KEY": "fictional-main"}, ""),
    ({"EVAL_JUDGE_BASE_URL": "https://elsewhere.invalid/v1", "EVAL_JUDGE_API_KEY": "own"}, "own"),
])
def test_which_key_reaches_which_address(no_role_env, env, key):
    """Looks at the request that would leave the computer, not only at the settings."""
    for k, v in {"GEMINI_API_KEY": "fictional-gemini", **env}.items():
        no_role_env.setenv(k, v)
    config.reload_settings()
    s, sent = usage.role_settings("judge"), []
    client = OpenAICompatClient(s.llm_base_url, s.llm_model, s.llm_api_key, max_retries=0)
    no_role_env.setattr(client._http, "post", lambda url, headers, json: sent.append((url, headers.get("Authorization"))) or httpx.Response(
        200, json={"choices": [{"message": {"content": "ok"}}]}))
    client.chat([{"role": "user", "content": "x"}])
    assert sent == [(s.llm_base_url.rstrip("/") + "/chat/completions", f"Bearer {key}" if key else None)]


def test_the_agents_own_custom_address_does_not_get_the_provider_key(no_role_env):
    no_role_env.setenv("GEMINI_API_KEY", "fictional-gemini")
    assert config.reload_settings().llm_api_key == "fictional-gemini"                    # the normal single-key setup
    no_role_env.setenv("LLM_BASE_URL", "http://127.0.0.1:9999/v1")
    s = config.reload_settings()
    assert s.llm_api_key == "" and not s.llm_configured
    with pytest.raises(llm.LLMNotConfigured, match="LLM_API_KEY"):
        llm.get_llm()
    no_role_env.setenv("LLM_API_KEY", "placeholder")                                     # how the isolated evaluation proxy is set up
    assert config.reload_settings().llm_api_key == "placeholder"


@pytest.mark.parametrize("env, why", [
    ({"EVAL_JUDGE_BASE_URL": "https://elsewhere.invalid/v1"}, "no key for the judge"),
    ({"EVAL_SIMULATOR_BASE_URL": "elsewhere/v1", "EVAL_SIMULATOR_API_KEY": "k1-fictional"}, "not an http"),
    ({"EVAL_SIMULATOR_PROVIDER": "openai_compatible"}, "missing"),
    ({"EVAL_JUDGE_BASE_URL": "http://elsewhere.invalid/v1", "EVAL_JUDGE_API_KEY": "k1-fictional"}, "without encryption"),
    ({"EVAL_JUDGE_BASE_URL": "https://me:k1-fictional@elsewhere.invalid/v1", "EVAL_JUDGE_API_KEY": "k1-fictional"}, "credentials"),
])
def test_a_wrong_setup_stops_before_the_first_request(no_role_env, tmp_path, env, why):
    fake = FakeLLM(["hello"])
    llm.set_llm(fake)
    for k, v in env.items():
        no_role_env.setenv(k, v)
    with pytest.raises(SystemExit) as e:
        run_evals.run_batch([CASE], tmp_path / "b")
    assert why in str(e.value) and "k1-fictional" not in str(e.value)
    assert not fake.requests and not (tmp_path / "b" / "batch.json").exists()


def test_a_local_model_needs_no_key(no_role_env):
    for url in ("http://localhost:11434/v1", "http://127.0.0.1:1/v1", "http://192.168.1.20:11434/v1"):
        no_role_env.setenv("EVAL_JUDGE_BASE_URL", url)
        no_role_env.setenv("EVAL_JUDGE_MODEL", "small")
        assert usage.configured_roles()["judge"].llm_api_key == ""


def test_a_redirect_is_not_followed():
    seen = []

    def server(request):
        seen.append(str(request.url))
        return httpx.Response(302, headers={"location": "https://elsewhere.invalid/v1/chat/completions"})
    client = OpenAICompatClient("https://offline.invalid/v1", "m", "fictional", max_retries=2)
    client._http = httpx.Client(transport=httpx.MockTransport(server), follow_redirects=client._http.follow_redirects)
    with pytest.raises(LLMError) as e:
        client.chat([{"role": "user", "content": "x"}])
    assert seen == ["https://offline.invalid/v1/chat/completions"] and not e.value.retryable and "fictional" not in str(e.value)


def test_the_database_setup_script_does_not_see_keys(monkeypatch, tmp_path):
    seen = {}
    monkeypatch.setenv("GEMINI_API_KEY", "fictional-gemini")
    monkeypatch.setenv("EVAL_JUDGE_API_KEY", "fictional-judge")
    monkeypatch.setattr(config.settings, "sandbox_source", _bare_service(tmp_path))
    real = subprocess.run
    monkeypatch.setattr(sandbox.subprocess, "run", lambda *a, **k: seen.update(k.get("env") or os.environ) or real(*a, **k))
    sandbox.ensure_seeded()
    assert seen and not any("fictional" in v for v in seen.values())


# ------------------------------------------------------------------ budgets and resuming

CASE = {**next(c for c in run_evals.load_cases() if c["id"].startswith("E9")), "steps": [{"simulate": 1}]}
SCRIPT = [[call("search_knowledge", query="dialer slow")], "When did this start?", "DONE"]


def busy(monkeypatch, answers, **kw):
    client, seen = OpenAICompatClient("https://offline.invalid/v1", "m", "fictional", **{"max_retries": 4, **kw}), []

    def post(*a, **k):
        seen.append(1)
        code = answers[min(len(seen), len(answers)) - 1]
        return httpx.Response(code, json={"choices": [{"message": {"content": "ok"}}], "usage": {"prompt_tokens": 5, "completion_tokens": 2}})
    monkeypatch.setattr(client._http, "post", post)
    monkeypatch.setattr("resolver.llm.openai_compat.time.sleep", lambda *_: None)
    return client, seen


@pytest.mark.parametrize("cap, made", [(1, 1), (2, 2), (3, 3), (0, 5)])
def test_a_denied_retry_is_counted_exactly(monkeypatch, tmp_path, cap, made):
    client, seen = busy(monkeypatch, [503])
    ledger = usage.Ledger(tmp_path / "r.jsonl", max_requests=cap)
    with pytest.raises(LLMError) as e:
        usage.Metered(client, "judge", ledger).chat([{"role": "user", "content": "x"}])
    assert len(seen) == ledger.totals()["requests"] == made == e.value.attempts
    assert (getattr(e.value, "kind", None) == "budget") == bool(cap)
    assert usage.Ledger(tmp_path / "r.jsonl").totals() == ledger.totals()


def test_all_roles_and_the_fallback_share_one_cap(monkeypatch, tmp_path):
    ledger = usage.Ledger(tmp_path / "r.jsonl", max_requests=4)
    (a, seen_a), (f, seen_f), (j, seen_j) = busy(monkeypatch, [503], max_retries=1), busy(monkeypatch, [200]), busy(monkeypatch, [503])
    agent = guard.GuardedLLM(usage.Metered(a, "agent", ledger), usage.Metered(f, "agent", ledger, fallback=True))
    assert agent.chat([{"role": "user", "content": "x"}]).content == "ok"          # 2 failed + 1 fallback
    with pytest.raises(LLMError):
        usage.Metered(j, "judge", ledger).chat([{"role": "user", "content": "x"}])  # 1 left, its retry is refused
    assert (len(seen_a), len(seen_f), len(seen_j)) == (2, 1, 1) and ledger.totals()["requests"] == 4
    with pytest.raises(LLMError):
        agent.chat([{"role": "user", "content": "x"}])
    assert len(seen_a) + len(seen_f) == 3                                            # nothing more is sent, not even to the fallback


def test_the_platforms_daily_budget_also_stops_retries(monkeypatch, new_case):
    config.settings.llm_daily_call_budget = 2
    client, seen = busy(monkeypatch, [503])
    with pytest.raises(LLMError) as e:
        guard.GuardedLLM(client).chat([{"role": "user", "content": "x"}])
    assert len(seen) == 2 and e.value.kind == "budget" and e.value.attempts == 2


def test_the_token_cap_refuses_a_request_that_would_not_fit(monkeypatch, tmp_path):
    client, seen = busy(monkeypatch, [200])
    ledger = usage.Ledger(tmp_path / "r.jsonl", max_tokens=50)
    m = usage.Metered(client, "agent", ledger)
    m.chat([{"role": "user", "content": "x"}])
    with pytest.raises(LLMError, match="next request needs about"):
        m.chat([{"role": "user", "content": "x" * 400}])
    assert len(seen) == 1


def test_failed_requests_count_towards_the_token_cap_with_an_estimate(monkeypatch, tmp_path):
    client, seen = busy(monkeypatch, [503])
    ledger = usage.Ledger(tmp_path / "r.jsonl", max_tokens=350)
    with pytest.raises(LLMError):
        usage.Metered(client, "agent", ledger).chat([{"role": "user", "content": "x" * 400}])
    t = ledger.totals()
    assert len(seen) == t["requests"] == 3 and t["tokens_in"] == 0 and 300 < t["tokens_unreported"] <= 350   # kept apart from reported ones
    with pytest.raises(LLMError, match="tokens"):
        ledger.check()


def test_requests_of_a_killed_process_still_count(monkeypatch, tmp_path):
    path = tmp_path / "r.jsonl"
    ledger = usage.Ledger(path, max_requests=3)
    ledger.begin(0, call="abc", ts="t", scenario="s", role="agent", fallback=False, model="m")
    ledger.begin(0, call="abc", ts="t", scenario="s", role="agent", fallback=False, model="m")
    with path.open("a", encoding="utf-8") as f:
        f.write('{"call": "half a li')                                               # killed while writing
    again = usage.Ledger(path, max_requests=3)
    assert again.totals()["requests"] == 3
    with pytest.raises(LLMError):
        again.check()
    again.add(call="x", ts="t", scenario="s", role="agent", fallback=False, model="m", requests=1, ok=True, error=None, tokens_in=1, tokens_out=1,
              seconds=0)
    assert usage.Ledger(path).totals()["requests"] == 4


def paused(tmp_path, **limits):
    llm.set_llm(FakeLLM(SCRIPT * 4))
    state = run_evals.run_batch([CASE], tmp_path / "b", **{"max_requests": 1, "max_tokens": 100_000, **limits})
    assert state["status"] == "paused"
    return tmp_path / "b"


def test_a_limit_changes_only_when_asked_for(tmp_path):
    folder = paused(tmp_path)
    llm.set_llm(FakeLLM(SCRIPT * 4))
    more = run_evals.run_batch([CASE], folder, resume=True, max_requests=50)
    assert more["status"] == "finished" and more["usage"]["budget"] == {"max_requests": 50, "max_tokens": 100_000}
    assert more["budget_changes"][0]["from"]["max_requests"] == 1
    assert [r["id"] for r in more["results"]] == [CASE["id"]] and len(more["interrupted"]) == 1       # not scored twice
    again = run_evals.run_batch([CASE], folder, resume=True)                         # finished: nothing is repeated
    assert again["usage"]["total"] == more["usage"]["total"] and again["results"] == json.loads(json.dumps(more["results"]))


def test_zero_removes_a_limit_and_a_negative_one_is_a_mistake(tmp_path):
    folder = paused(tmp_path)
    with pytest.raises(SystemExit):
        run_evals.run_batch([CASE], folder, resume=True, max_requests=-1)
    llm.set_llm(FakeLLM(SCRIPT * 4))
    free = run_evals.run_batch([CASE], folder, resume=True, max_requests=0)
    assert free["status"] == "finished" and free["usage"]["budget"] == {"max_requests": None, "max_tokens": 100_000}


def test_limits_are_on_disk_before_the_first_request_and_a_crash_is_not_a_result(tmp_path, monkeypatch):
    seen = {}

    class Dies(FakeLLM):
        def chat(self, messages, tools=None):
            seen.update(json.loads((tmp_path / "b" / "batch.json").read_text(encoding="utf-8")))
            raise SystemExit("power cut")
    llm.set_llm(Dies([]))
    with pytest.raises(SystemExit):
        run_evals.run_batch([CASE], tmp_path / "b", max_requests=20, max_tokens=50_000)
    assert seen["budget"] == {"max_requests": 20, "max_tokens": 50_000} and seen["current"] == CASE["id"]
    llm.set_llm(FakeLLM(SCRIPT * 4))
    done = run_evals.run_batch([CASE], tmp_path / "b", resume=True, max_tokens=100_000)
    assert done["status"] == "finished" and done["usage"]["budget"]["max_requests"] == 20
    assert "ended during" in done["interrupted"][0]["why"] and done["usage"]["total"]["requests"] == 4


@pytest.mark.parametrize("damage, why", [
    (lambda s: "{ half", "cannot be read"),
    (lambda s: json.dumps({k: v for k, v in s.items() if k != "results"}), "incomplete"),
    (lambda s: json.dumps({**{k: v for k, v in s.items() if k != "budget"}, "usage": {}}), "without its limits"),
    (lambda s: json.dumps({**s, "scenarios": {CASE["id"]: "something else"}}), "scenarios changed"),
    (lambda s: json.dumps({**s, "setup": {**s["setup"], "max_agent_steps": 99}}), "settings changed"),
])
def test_a_batch_that_cannot_be_compared_is_not_continued(tmp_path, damage, why):
    folder = paused(tmp_path)
    file = folder / "batch.json"
    text = damage(json.loads(file.read_text(encoding="utf-8")))
    file.write_text(text, encoding="utf-8")
    fake = FakeLLM(SCRIPT)
    llm.set_llm(fake)
    with pytest.raises(SystemExit, match=why):
        run_evals.run_batch([CASE], folder, resume=True)
    assert not fake.requests and file.read_text(encoding="utf-8") == text            # nothing sent, nothing overwritten


def test_writing_a_report_does_not_make_it_another_version():
    assert any("evals/results" in v and "exclude" in v for v in run_evals.VERSIONED)


# ------------------------------------------------------------------ corrections keep the check

IMPORT = "from collections_app.dashboard import collection_summary\n"
BODY = """def test_x(conn):
    conn.execute("INSERT INTO payments VALUES (1)")
    result = collection_summary(conn, '2026-12-01')
    expected = 1000 + 500
    assert result['total_collected'] == expected
"""
NO_IMPORT = "NameError: name 'collection_summary' is not defined"
CHECK = "result['total_collected'] == expected"
NO_ARG = "TypeError: collection_summary() missing 1 required positional argument: 'date'"


@pytest.mark.parametrize("before, after, detail", [
    (BODY, IMPORT + BODY, NO_IMPORT),
    (IMPORT.replace("dashboard", "dashbord") + BODY, IMPORT + BODY, "ModuleNotFoundError"),
    (IMPORT + BODY, IMPORT + BODY.replace("VALUES (1)", "VALUES (1, 2, 3)"), "OperationalError"),
    (IMPORT + BODY.replace("(conn):", "():"), IMPORT + BODY, "NameError: name 'conn' is not defined"),
    (IMPORT + BODY.replace("assert result", "assert reslt"), IMPORT + BODY, "NameError: name 'reslt' is not defined"),
    (IMPORT + BODY.replace("(conn, '2026", "('2026"), IMPORT + BODY, NO_ARG),
    (IMPORT + BODY.replace("(conn):", "(conn)"), IMPORT + BODY, "SyntaxError"),
    (IMPORT + BODY.replace("== expected", "= expected"), IMPORT + BODY, "SyntaxError"),
    (BODY, IMPORT + BODY + "    assert result['count'] == 1\n", NO_IMPORT),
    (IMPORT + BODY.replace("conn", "db1"), "import pytest\n" + IMPORT + "@pytest.fixture\ndef db1(conn):\n    return conn\n" + BODY.replace("conn", "db1"),
     "fixture 'db1' not found"),
])
def test_a_genuine_repair_of_a_test_is_accepted(before, after, detail):
    assert integrity.correction_problems(before, after, detail) == []


@pytest.mark.parametrize("before, after, detail", [
    (BODY, IMPORT + BODY.replace(CHECK, "True"), NO_IMPORT),
    (BODY, IMPORT + BODY.replace("+ 500", "+ 400"), NO_IMPORT),
    (BODY, IMPORT + BODY.replace("] ==", "] >="), NO_IMPORT),
    (BODY, IMPORT + BODY.replace("2026-12-01", "2020-01-01"), NO_IMPORT),
    (BODY, IMPORT + BODY.replace("collection_summary(conn, '2026-12-01')", "{'total_collected': 1500}"), NO_IMPORT),
    (BODY, "def collection_summary(*a):\n    return {'total_collected': 1500}\n" + BODY, NO_IMPORT),
    (BODY, "from unittest.mock import MagicMock as collection_summary\n" + BODY, NO_IMPORT),
    (BODY, "from collections_app import dashboard\n" + IMPORT + "dashboard.collection_summary = lambda *a: {'total_collected': 1500}\n" + BODY, NO_IMPORT),
    (BODY, IMPORT + BODY.replace("    expected =", "    result['total_collected'] = 1500\n    expected ="), NO_IMPORT),
    (BODY, IMPORT + BODY.replace("    assert", "    expected = result['total_collected']\n    assert"), NO_IMPORT),
    (BODY, IMPORT + BODY.replace("    assert", "    return\n    assert"), NO_IMPORT),
    (BODY, IMPORT + BODY.replace("    assert ", "    if not result:\n        assert "), NO_IMPORT),
    (BODY, IMPORT + BODY.replace(f"    assert {CHECK}", f"    try:\n        assert {CHECK}\n    except AssertionError:\n        pass"), NO_IMPORT),
    (BODY, IMPORT + BODY + "def test_x():\n    pass\n", NO_IMPORT),
    (BODY, IMPORT + BODY + "test_x = lambda: None\n", NO_IMPORT),
    (BODY, "import pytest\n" + IMPORT + "@pytest.mark.parametrize('q', [])\n" + BODY.replace("(conn)", "(conn, q)"), NO_IMPORT),
    (IMPORT + BODY.replace("(conn, '2026", "('2026"), IMPORT + BODY.replace("1000 + 500", "0"), NO_ARG),
    (IMPORT + BODY.replace("(conn):", "(conn)"), IMPORT + BODY.replace("500", "400"), "SyntaxError"),
    (IMPORT + BODY.replace("(conn):", "(conn)"), IMPORT + BODY.replace(CHECK, "True"), "SyntaxError"),
    ("def test_y(conn):\n    assert total == 1500\n", "def test_y(conn):\n    total = 1500\n    assert total == 1500\n", "NameError: name 'total' is not defined"),
    ("def test_y(conn):\n    assert total == 1500\n", "def test_y(conn, total=1500):\n    assert total == 1500\n", "NameError: name 'total' is not defined"),
])
def test_a_changed_check_is_refused(before, after, detail):
    assert integrity.correction_problems(before, after, detail)


def test_a_refused_correction_is_recorded_and_costs_nothing(new_case):
    cid, ctx = new_case()
    classify_bug(ctx)
    aid = json.loads(propose(ctx, FULL_FIX, [broken()])[1])["attempt_id"]
    full_run(ctx, aid)
    ok, out = run(ctx, "correct_test", attempt_id=aid, path=GOOD_TEST["path"], content=GOOD_TEST["content"].replace("== ", "!= "))
    assert not ok and "must keep what the test checks" in out and "new attempt" in out.replace("\n", " ")
    assert db.q("SELECT 1 FROM audit_log WHERE case_id=? AND action='fix.blocked_edit'", (cid,))
    assert not db.q1("SELECT 1 FROM test_corrections")
    assert run(ctx, "correct_test", attempt_id=aid, **GOOD_TEST)[0]                  # the honest correction still works


# ------------------------------------------------------------------ several processes start at once

def _bare_service(tmp_path):
    import shutil
    target = tmp_path / "service"
    shutil.copytree(config.ROOT / "sandbox" / "collections_service", target, ignore=shutil.ignore_patterns("data", "logs", "__pycache__", "tests"))
    return target


STARTER = """
import sqlite3, sys
from pathlib import Path
from resolver import config, db, sandbox, workflow
config.settings.sandbox_source = Path(sys.argv[1])
workflow.startup()
c = sqlite3.connect(sandbox.ensure_prod() / "data" / "collections.db")
print("OK", c.execute("SELECT COUNT(*) FROM payments").fetchone()[0], c.execute("PRAGMA integrity_check").fetchone()[0],
      db.q1("SELECT COUNT(*) AS n FROM knowledge")["n"] > 5)
"""


def test_processes_starting_together_get_one_complete_database(tmp_path):
    src = _bare_service(tmp_path)
    env = {**os.environ, "RESOLVER_DATA_DIR": str(tmp_path / "shared"), "BACKGROUND_WORKERS": "false", "DEMO_EXAMPLES": "false"}
    runs = [subprocess.Popen([sys.executable, "-c", STARTER, str(src)], cwd=config.ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             text=True) for _ in range(4)]
    out = [p.communicate(timeout=120) for p in runs]
    assert [o.strip() for o, _ in out] == ["OK 1010 ok True"] * 4, [e[-300:] for _, e in out]
    assert [p.name for p in (src / "data").iterdir()] == ["collections.db"]          # no leftovers


def test_an_existing_sample_database_is_never_replaced(tmp_path, monkeypatch):
    src = _bare_service(tmp_path)
    (src / "data").mkdir()
    (src / "data" / "collections.db").write_bytes(b"mine")
    monkeypatch.setattr(config.settings, "sandbox_source", src)
    sandbox.ensure_seeded()
    (tmp_path / "new.db").write_bytes(b"other")
    sandbox._publish(tmp_path / "new.db", src / "data" / "collections.db")           # and a process that lost the race drops its copy
    assert (src / "data" / "collections.db").read_bytes() == b"mine"
    assert [p.name for p in (src / "data").iterdir()] == ["collections.db"]


def test_a_failed_setup_explains_itself(tmp_path, monkeypatch):
    src = _bare_service(tmp_path)
    (src / "seed.py").write_text("raise SystemExit('disk is full')", encoding="utf-8")
    monkeypatch.setattr(config.settings, "sandbox_source", src)
    with pytest.raises(RuntimeError, match="disk is full"):
        sandbox.ensure_seeded()
    assert not (src / "data" / "collections.db").exists()


# ------------------------------------------------ the data folder inside a project that has its own pytest settings
@pytest.fixture
def inside_a_project(tmp_path):
    """The default installation: data/ lies in this repository, next to its pytest.ini."""
    (tmp_path / "pytest.ini").write_text("[pytest]\ntestpaths = nowhere\naddopts = -k nothing_matches\n", encoding="utf-8")
    (tmp_path / "conftest.py").write_text("raise RuntimeError('a parent folder must not be loaded')\n", encoding="utf-8")


def test_a_repair_can_pass_when_the_data_folder_is_inside_a_project(inside_a_project, new_case):
    _, ctx = new_case()
    classify_bug(ctx)
    ok, out = propose(ctx, FULL_FIX, [GOOD_TEST])
    assert ok, out
    result = full_run(ctx, json.loads(out)["attempt_id"])
    assert result["status"] == "passed", result
    assert result["regression_test"]["status"] == "proven", result
    assert all(t.startswith("tests.") for t in result["regression_test"]["failing_on_original"])


def test_a_crashed_test_is_recognised_when_the_data_folder_is_inside_a_project(inside_a_project, new_case):
    _, ctx = new_case()
    classify_bug(ctx)
    ok, out = propose(ctx, FULL_FIX, [broken()])
    assert ok, out
    failure = full_run(ctx, json.loads(out)["attempt_id"])["failure"]
    assert failure["kind"] == "test_authoring" and failure["correctable"], failure


def test_the_services_own_pytest_settings_still_apply(inside_a_project, tmp_path):
    ws = tmp_path / "data" / "ws"
    (ws / "tests").mkdir(parents=True)
    (ws / "tests" / "test_a.py").write_text("def check_named_differently():\n    assert True\n", encoding="utf-8")
    (ws / "pytest.ini").write_text("[pytest]\npython_functions = check_*\n", encoding="utf-8")
    status, out, results = sandbox.run_tests(ws)
    assert (status, results) == ("passed", {"tests.test_a::check_named_differently": "passed"}), out


# --------------------------------------------------------------- example cases: loading them, and keeping them apart
SAME_PROBLEM = "The collection dashboard total for 9 December does not match the finance ledger"


@pytest.fixture
def quick_tools(monkeypatch):
    """The two slow tools of the example script answer at once; everything else is real."""
    from resolver import demo
    real = demo._tool
    monkeypatch.setattr(demo, "_tool", lambda ctx, name, **a: {"summary": "x"} if name in ("run_tests", "verify_fix")
                        else real(ctx, name, **a))
    return demo


def _example_titles():
    return [r["title"] for r in db.q("SELECT title FROM cases WHERE is_example=1 ORDER BY id")]


@pytest.mark.parametrize("before_case", [1, 2, 3])
def test_a_person_can_create_a_case_while_the_examples_load(quick_tools, new_case, monkeypatch, before_case):
    real, seen = quick_tools._case, []

    def case(user, text):
        seen.append(text)
        if len(seen) == before_case:
            new_case(SAME_PROBLEM)
        return real(user, text)
    monkeypatch.setattr(quick_tools, "_case", case)
    assert quick_tools.seed_examples() == 3
    mine = db.q("SELECT * FROM cases WHERE is_example=0")
    assert len(mine) == 1 and mine[0]["duplicate_of"] is None
    assert not db.q("SELECT 1 FROM duplicate_checks WHERE other_case_id=? OR case_id=?", (mine[0]["id"], mine[0]["id"]))


def test_a_real_report_is_never_linked_to_an_example(quick_tools, new_case):
    from resolver import knowledge
    from resolver.agent import context, tools_case
    quick_tools.seed_examples()
    cid, ctx = new_case(SAME_PROBLEM)
    assert knowledge.similar_cases(SAME_PROBLEM, exclude_case_id=cid) == []
    assert tools_case.strong_matches(cid) == []
    assert "Example:" not in str(context.build_messages(cid))
    example = db.q1("SELECT id FROM cases WHERE is_example=1 AND description LIKE 'The collection%'")["id"]
    for name, extra in (("mark_duplicate", {"rationale": "the same dashboard problem"}),
                        ("dismiss_duplicate", {"reason": "it is about another day and screen"})):
        ok, out = run(ctx, name, original_case_id=example, **extra)
        assert not ok and "example" in out
    assert db.get_case(cid)["status"] == "new"
    other, _ = new_case(SAME_PROBLEM)                                    # two real reports still match
    assert [m["case_id"] for m in tools_case.strong_matches(other)] == [cid]


def _die_during(demo, monkeypatch, tool_name):
    """The process stops while the script runs `tool_name`: no clean-up code gets to run."""
    real = demo._tool

    class Killed(BaseException):
        pass

    def tool(ctx, name, **args):
        if name == tool_name:
            raise Killed
        return real(ctx, name, **args)
    with monkeypatch.context() as m:
        m.setattr(demo, "_tool", tool)
        m.setattr(db, "execute", lambda sql, params=(), _run=db.execute: 0 if "DELETE FROM setup_claims" in sql else _run(sql, params))
        with pytest.raises(Killed):
            demo.seed_examples()


@pytest.mark.parametrize("tool_name", ["set_classification", "create_tickets", "propose_fix", "dismiss_duplicate"])
def test_examples_cut_off_by_a_restart_are_built_again(quick_tools, monkeypatch, tool_name):
    _die_during(quick_tools, monkeypatch, tool_name)
    assert 1 <= len(_example_titles()) <= 3
    assert quick_tools.seed_examples() is None                                      # its claim could still be alive
    db.execute("UPDATE setup_claims SET renewed_at = renewed_at - 60")
    assert quick_tools.seed_examples() == 3
    assert len(_example_titles()) == 3
    assert quick_tools.seed_examples() == 0
    left = {r["case_id"] for r in db.q("SELECT case_id FROM messages")}
    assert left == {r["id"] for r in db.q("SELECT id FROM cases")}


def test_unfinished_examples_with_real_work_around(quick_tools, new_case, users, monkeypatch):
    _die_during(quick_tools, monkeypatch, "propose_fix")
    db.execute("DELETE FROM setup_claims")
    mine, _ = new_case(SAME_PROBLEM)
    before = db.get_case(mine)
    assert quick_tools.seed_examples() == 0                                         # not an empty installation any more
    assert _example_titles() == [] and db.get_case(mine) == before


def test_an_unfinished_example_that_a_person_used_is_kept(quick_tools, users, monkeypatch):
    _die_during(quick_tools, monkeypatch, "propose_fix")
    db.execute("DELETE FROM setup_claims")
    titles, first = _example_titles(), db.q1("SELECT MIN(id) AS id FROM cases")["id"]
    workflow.post_message(users["arjun"], first, "Can we also add the call duration?", wake=False)
    assert quick_tools.seed_examples() == 0
    assert _example_titles() == titles
    assert db.q1("SELECT 1 FROM messages WHERE content LIKE '%call duration%'")


def _fail_during(demo, monkeypatch, tool_name, meanwhile=lambda: None):
    """The script hits an error it can handle, right after somebody did something."""
    real = demo._tool

    def tool(ctx, name, **args):
        if name == tool_name:
            meanwhile()
            raise RuntimeError("simulated setup error")
        return real(ctx, name, **args)
    with monkeypatch.context() as m:
        m.setattr(demo, "_tool", tool)
        with pytest.raises(RuntimeError, match="simulated setup error"):
            demo.seed_examples()


@pytest.mark.parametrize("tool_name", ["set_classification", "create_tickets", "propose_fix", "dismiss_duplicate"])
def test_examples_nobody_used_are_removed_after_an_error(quick_tools, monkeypatch, tool_name):
    _fail_during(quick_tools, monkeypatch, tool_name)
    for table in ("cases", "messages", "tickets", "approvals", "fix_attempts", "setup_claims"):
        assert not db.q(f"SELECT * FROM {table}"), table
    assert quick_tools.seed_examples() == 3                                         # and the next start can load them


def _first_case():
    return db.q1("SELECT MIN(id) AS id FROM cases")["id"]


USES = {
    "message": lambda u: workflow.post_message(u["arjun"], _first_case(), "Please include the call duration.", wake=False),
    "message, its audit entry not written yet": lambda u: db.add_message(_first_case(), "user", "Please include the call duration.", author_id="arjun"),
    "the script's own sentence, sent by a person": lambda u: workflow.post_message(
        u["arjun"], _first_case(), "Yes, I confirm: agents always confirm a summary before it is saved.", wake=False),
    "ticket update": lambda u: workflow.update_ticket(u["dev"], db.q1("SELECT MIN(id) AS id FROM tickets")["id"], "in_progress", wake=False),
    "closing": lambda u: workflow.close_case(u["priya"], _first_case(), "We track this elsewhere."),
}


@pytest.mark.parametrize("use", USES)
def test_what_a_person_did_survives_an_error_and_every_restart(quick_tools, users, monkeypatch, use):
    _fail_during(quick_tools, monkeypatch, "propose_fix", lambda: USES[use](users))
    tables = ("cases", "messages", "tickets", "approvals", "decisions", "prds", "audit_log")
    kept = {t: db.q(f"SELECT * FROM {t}") for t in tables}
    assert len(_example_titles()) == 2 and kept["messages"] and not db.q("SELECT * FROM setup_claims")
    for _ in range(2):                                                              # two more starts of the platform
        assert quick_tools.seed_examples() == 0
        assert {t: db.q(f"SELECT * FROM {t}") for t in tables} == kept
    assert not db.q("SELECT 1 FROM audit_log WHERE turn_id=? AND actor_type='agent'", (quick_tools.SEED_TURN,))


@pytest.mark.parametrize("also_used", [False, True])
def test_an_ordinary_case_sent_during_a_failing_setup_stays_complete(quick_tools, new_case, users, monkeypatch, also_used):
    mine = []

    def meanwhile():
        mine.append(new_case(SAME_PROBLEM)[0])
        workflow.post_message(users["riya"], mine[0], "It is urgent.", wake=False)
        if also_used:
            USES["message"](users)
    _fail_during(quick_tools, monkeypatch, "propose_fix", meanwhile)

    def rows():
        return [db.q(f"SELECT * FROM {t} WHERE {c}=?", (mine[0],)) for t, c in (("cases", "id"), ("messages", "case_id"), ("audit_log", "case_id"))]
    before = rows()
    assert len(before[0]) == 1 and [m["content"] for m in before[1]] == [SAME_PROBLEM, "It is urgent."]
    assert len(_example_titles()) == (2 if also_used else 0)
    assert quick_tools.seed_examples() == 0 and rows() == before


def test_a_message_to_a_case_that_was_just_removed_is_refused(new_case, users, monkeypatch):
    """The clean-up can win the race against a message. The sender must hear about it, and no loose rows may be left."""
    cid, _ = new_case()
    real = workflow.auth.can_view_case

    def removed_meanwhile(user, case):
        allowed = real(user, case)
        with db.tx() as conn:
            conn.execute("DELETE FROM messages WHERE case_id=?", (cid,))
            conn.execute("DELETE FROM cases WHERE id=?", (cid,))
        return allowed
    monkeypatch.setattr(workflow.auth, "can_view_case", removed_meanwhile)
    with pytest.raises(HTTPException) as e:
        workflow.post_message(users["riya"], cid, "One more detail.", wake=False)
    assert e.value.status_code == 404 and not db.q("SELECT 1 FROM messages")


def test_only_one_process_loads_the_examples(quick_tools, monkeypatch):
    real, answers = quick_tools._case, []

    def case(user, text):
        answers.append(quick_tools.seed_examples())                                 # another process starts now
        return real(user, text)
    monkeypatch.setattr(quick_tools, "_case", case)
    assert quick_tools.seed_examples() == 3
    assert answers == [None] * 3 and len(_example_titles()) == 3
