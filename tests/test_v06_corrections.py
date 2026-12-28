"""Regression tests for the corrections made after the independent review of V05 (offline, no model, no keys).

1. An amount given as exact or true needs an observation of that amount, in that source, for that day, that still holds
   (resolver/evidence.py). A plain finding ("the statement shows ₹1,860 instead of ₹930") is not checked: that is the V05 contract.
2. Requesters see what was read, not the code or output of a repair that is not deployed (resolver/presentation.py).
3. A legacy result.json row is not taken for a run whose scenario it contradicts, or when it says the run was interrupted (evals/rescore.py).
4. Statements set against the report: universal, enabling, instructing and changed statements about the reported thing; a part named
   by its own qualifier; a split into the part that works and the rest (resolver/outcomes.py, resolver/statements.py).
5. A reset after a confirmed result: the result stays history, and the case says what holds today (resolver/claims.py, delivery.py)."""
import json
import re

import pytest
from conftest import run
from test_live_findings import FULL_FIX, classify_bug
from test_reader_statements import answer
from test_v05_corrections import V2, _evidence, get
from test_delivery import real_repair  # noqa: F401
from resolver import claims, confirmation, db, delivery, evidence, outcomes, statements, workflow
from evals import rescore

DAY = "2026-12-09"


def _rupees(value) -> str:
    v = float(value)
    return f"₹{int(v):,}" if v.is_integer() else f"₹{v:,.2f}"


def _dashboard(ctx, day=DAY):
    ok, out = run(ctx, "call_service_api", path="/dashboard/summary", params={"date": day})
    assert ok, out
    return json.loads(out)["body"]


def _ledger(ctx, day=DAY):
    ok, out = run(ctx, "query_database", sql=f"SELECT business_date, portfolio, settled_amount, txn_count FROM finance_ledger WHERE business_date='{day}' ORDER BY portfolio")
    assert ok, out
    return [line.split(" | ") for line in out.split("\n")[1:] if line.count(" | ") == 3]


def _kept(cid, sentence):
    return sentence in answer(cid, sentence)


# ------------------------------------------------------------------ 1. amounts

def test_an_amount_is_bound_to_its_source(new_case):
    cid, ctx = new_case()
    classify_bug(ctx)
    total = _dashboard(ctx)["total_collected"]
    rows = _ledger(ctx)
    ledger_values = {float(r[2]) for r in rows}
    assert _kept(cid, f"For 9 December the dashboard shows the exact amount of {_rupees(total)}.")
    assert float(total) not in ledger_values
    assert not _kept(cid, f"For 9 December the ledger shows the exact amount of {_rupees(total)}.")                      # the dashboard's figure, given to the ledger
    one = next(r for r in rows if float(r[2]) != float(total))
    assert _kept(cid, f"For 9 December the ledger shows the exact amount of {_rupees(one[2])} for {one[1]}.")
    assert not _kept(cid, f"For 9 December the dashboard shows the exact amount of {_rupees(one[2])}.")                    # the ledger's figure, given to the dashboard


def test_every_row_of_one_reading_counts_but_only_for_its_own_day(new_case):
    cid, ctx = new_case()
    classify_bug(ctx)
    ok, out = run(ctx, "query_database", sql="SELECT business_date, portfolio, settled_amount FROM finance_ledger WHERE business_date BETWEEN '2026-12-08' AND '2026-12-10' ORDER BY business_date, portfolio")
    assert ok, out
    rows = [line.split(" | ") for line in out.split("\n")[1:] if line.count(" | ") == 2]
    assert len(rows) >= 6
    last = rows[-1]
    other_day = next(r[0] for r in rows if r[0] != last[0])
    assert _kept(cid, f"On {last[0]} the ledger shows the exact amount of {_rupees(last[2])} for {last[1]}.")
    if not any(r[0] == other_day and float(r[2]) == float(last[2]) for r in rows):
        assert not _kept(cid, f"On {other_day} the ledger shows the exact amount of {_rupees(last[2])} for {last[1]}.")


def test_a_count_or_an_id_is_not_an_amount(new_case):
    cid, ctx = new_case()
    classify_bug(ctx)
    rows = _ledger(ctx)
    count = next(r[3] for r in rows if not any(float(x[2]) == float(r[3]) for x in rows))
    assert not _kept(cid, f"The ledger shows the exact amount of ₹{count} for 9 December.")                                   # txn_count is a count
    ok, out = run(ctx, "query_database", sql="SELECT loan_id, COUNT(*) AS payments FROM payments GROUP BY loan_id ORDER BY loan_id LIMIT 30")
    assert ok, out
    number = next((n for n in re.findall(r"\d{3,}", out)), None)
    if number:
        assert not _kept(cid, f"The dashboard shows the exact amount of ₹{number}.")


def test_a_reading_from_before_the_last_change_of_production_no_longer_holds(new_case, users):
    cid, ctx = new_case()
    classify_bug(ctx)
    total = _dashboard(ctx)["total_collected"]
    said = f"For 9 December the dashboard shows the exact amount of {_rupees(total)}."
    assert _kept(cid, said)
    db.audit("sandbox.reset", {"by": "test"}, actor_type="user", actor_id=users["admin"]["id"])     # production changed since the reading
    assert not _kept(cid, said)
    _dashboard(ctx)                                                                                   # read again
    assert _kept(cid, said)


def test_a_persons_figure_is_theirs_and_gives_way_to_a_measurement(new_case, users):
    cid, ctx = new_case()
    classify_bug(ctx)
    workflow.post_message(users["riya"], cid, "On 9 December the dashboard shows ₹12,34,567.", wake=False)
    assert _kept(cid, "On 9 December the dashboard shows the exact amount of ₹12,34,567.")                                  # attributed: what the requester saw
    assert not _kept(cid, "The correct amount for 9 December is ₹12,34,567.")                           # but not the true amount
    total = _dashboard(ctx)["total_collected"]
    assert float(total) != 1234567
    assert not _kept(cid, "On 9 December the dashboard shows the exact amount of ₹12,34,567.")                              # a later reading of the same source


def test_a_true_amount_needs_the_ledger_measured(new_case):
    cid, ctx = new_case()
    classify_bug(ctx)
    total = _dashboard(ctx)["total_collected"]
    assert not _kept(cid, f"The correct total for 9 December is {_rupees(total)}.")                      # only the dashboard was read
    rows = _ledger(ctx)
    assert _kept(cid, f"The correct amount for {rows[0][1]} on 9 December is {_rupees(rows[0][2])}.")


def test_observations_are_stored_with_the_reading_and_never_for_a_repair_attempt(new_case):
    cid, ctx = new_case()
    classify_bug(ctx)
    _dashboard(ctx)
    row = db.q1("SELECT details FROM audit_log WHERE case_id=? AND action='tool.call_service_api' ORDER BY id DESC", (cid,))["details"]
    assert any(o[0] == "dashboard" and o[1] == "total_collected" for o in row["observations"]) and not any(o[0] == "candidate" for o in row["observations"])
    assert evidence.from_tool("call_service_api", {"path": "/dashboard/summary", "attempt_id": 1}, json.dumps({"body": {"total_collected": 5}}), "") == []
    assert evidence.from_tool("read_source_file", {"path": "x.py"}, "total = 75000", "") == []


# ------------------------------------------------------------------ 2. what requesters see in the activity

def _attempt(ctx):
    ok, out = run(ctx, "propose_fix", hypothesis="Date filter", root_cause="Date filter", edits=FULL_FIX)
    assert ok, out
    return json.loads(out)["attempt_id"]


def _activity(cid, user, action):
    return [a for a in get(cid, user).json()["activity"] if a["action"] == action]


def test_a_search_or_an_api_call_on_a_repair_attempt_stays_with_the_engineers(new_case):
    cid, ctx = new_case()
    classify_bug(ctx)
    attempt = _attempt(ctx)
    marker = FULL_FIX[0]["replace"].splitlines()[0].strip()
    word = re.findall(r"[A-Za-z_]{5,}", marker)[0]
    ok, found = run(ctx, "search_code", pattern=word, attempt_id=attempt)
    assert ok and word in found
    ok, preview = run(ctx, "call_service_api", path="/dashboard/summary", params={"date": DAY}, attempt_id=attempt)
    assert ok
    for action, secret in (("tool.search_code", word), ("tool.call_service_api", "total_collected")):
        staff, mine = _activity(cid, "dev", action)[-1]["details"], _activity(cid, "riya", action)[-1]["details"]
        assert secret in json.dumps(staff["result"])
        assert secret not in json.dumps(mine) and "not deployed" in mine["result"]
        assert mine["args"].get("attempt_id") == attempt


def test_business_data_read_from_the_live_service_stays_visible(new_case):
    cid, ctx = new_case()
    classify_bug(ctx)
    total = _dashboard(ctx)["total_collected"]
    for user in ("dev", "riya"):
        assert str(total) in json.dumps(_activity(cid, user, "tool.call_service_api")[-1]["details"]["result"])


def test_a_proposed_repair_shows_requesters_its_status_and_engineers_its_change(new_case):
    cid, ctx = new_case()
    classify_bug(ctx)
    _attempt(ctx)
    marker = FULL_FIX[0]["replace"].splitlines()[0].strip()
    staff, mine = _activity(cid, "dev", "tool.propose_fix")[-1]["details"], _activity(cid, "riya", "tool.propose_fix")[-1]["details"]
    assert marker in json.dumps(staff)
    assert marker not in json.dumps(mine) and "@@" not in json.dumps(mine)


def test_an_older_row_that_read_a_repair_attempt_is_hidden_too(new_case):
    cid, ctx = new_case()
    classify_bug(ctx)
    db.audit("tool.read_source_file", {"args": {"path": "collections_app/summary.py", "attempt_id": 7}, "result": "def changed():\n    return 'SECRET-CANDIDATE'", "risk": "read"},
             case_id=cid, actor_type="agent", actor_id="agent")
    assert "SECRET-CANDIDATE" in json.dumps(_activity(cid, "dev", "tool.read_source_file"))
    assert "SECRET-CANDIDATE" not in json.dumps(_activity(cid, "riya", "tool.read_source_file"))


def test_an_engineering_ticket_shows_requesters_its_state_not_the_report(new_case):
    cid, ctx = new_case()
    classify_bug(ctx)
    report = "Attempt 1 changed `WHERE status = 'SUCCESS'` in summary.py.\n```diff\n- old\n+ new\n```"
    for kind in ("bug_escalation", "engineering"):
        db.insert("tickets", {"case_id": cid, "kind": kind, "title": "Dashboard totals", "description": report, "assignee_role": "engineer",
                              "created_at": db.now(), "updated_at": db.now()})
    staff = [t for t in get(cid, "dev").json()["tickets"] if t["kind"] in ("bug_escalation", "engineering")]
    mine = [t for t in get(cid, "riya").json()["tickets"] if t["kind"] in ("bug_escalation", "engineering")]
    assert all("summary.py" in t["description"] for t in staff) and len(mine) == 2
    assert all("summary.py" not in t["description"] and "engineering team" in t["description"] for t in mine)


def test_an_operations_ticket_keeps_its_words_without_code(new_case):
    cid, ctx = new_case()
    classify_bug(ctx)
    db.insert("tickets", {"case_id": cid, "kind": "ops_task", "title": "Call the bank", "description": "Ask the bank for the statement.\n```\nSELECT 1\n```",
                          "assignee_role": "engineer", "created_at": db.now(), "updated_at": db.now()})
    mine = next(t for t in get(cid, "riya").json()["tickets"] if t["kind"] == "ops_task")
    assert "Ask the bank for the statement." in mine["description"] and "SELECT 1" not in mine["description"]


# ------------------------------------------------------------------ 3. legacy results

def _legacy(tmp_path, sid, rows, names):
    root = tmp_path / "runs"
    for n in names:
        _evidence(root, n)
    (root / "result.json").write_text(json.dumps({"results": rows}), encoding="utf-8")
    return root


def test_a_legacy_row_without_a_complete_field_still_matches(new_case, tmp_path):
    new_case()
    sid = list(rescore.specs())[0]
    root = _legacy(tmp_path, sid, [dict(id=sid, evidence=f"eval-{sid}-aa11", checks=[V2], passed=False, score="0/1")], [f"eval-{sid}-aa11"])
    problems = []
    got = rescore.rescore(root, problems)
    assert any(c["check"] == V2["check"] for g in got for c in g["checks"]), problems


def test_completed_and_interrupted_rows_of_one_folder_are_told_apart(new_case, tmp_path):
    new_case()
    first, second = list(rescore.specs())[:2]
    rows = [dict(id=first, evidence=f"eval-{first}-aa11", complete=True, checks=[V2], passed=False, score="0/1"),
            dict(id=second, evidence=f"eval-{second}-bb22", complete=False, checks=[V2], passed=False, score="0/1")]
    root = _legacy(tmp_path, first, rows, [f"eval-{first}-aa11", f"eval-{second}-bb22"])
    problems = []
    got = {g["id"]: g for g in rescore.rescore(root, problems)}
    assert any(c["check"] == V2["check"] for c in got[first]["checks"])
    assert not any(c["check"] == V2["check"] for c in got.get(second, {"checks": []})["checks"])
    assert any(f"eval-{second}-bb22" in p and "incomplete" in p for p in problems), problems


def test_an_ambiguous_legacy_row_is_not_used(new_case, tmp_path):
    new_case()
    sid = list(rescore.specs())[0]
    name = f"eval-{sid}-aa11"
    rows = [dict(id=sid, evidence=name, checks=[V2], passed=False), dict(id=sid, evidence=name, checks=[], passed=True)]
    root = _legacy(tmp_path, sid, rows, [name])
    problems = []
    got = rescore.rescore(root, problems)
    assert not any(c["check"] == V2["check"] for g in got for c in g["checks"]) and problems


def test_the_reason_for_a_refused_row_is_given():
    assert "is for other" in rescore._disagrees({"id": "other"}, "mine")
    assert "incomplete" in rescore._disagrees({"id": "mine", "complete": False}, "mine")
    assert rescore._disagrees({"id": "mine"}, "mine") is None and rescore._disagrees({"complete": True}, "mine") is None


# ------------------------------------------------------------------ 4. statements set against the report

ALLOC = "New cases are being assigned to agents who are on leave."
PORTAL = "Partners cannot upload settlement files to the portal."
SLOW = "Our customer list shows names twice and is very slow."


@pytest.mark.parametrize("report,said,expected", [
    (ALLOC, "Every case reaches an agent who is at work.", True),                 # all of it, without the fault
    (ALLOC, "No case goes to an agent on leave any more.", True),
    (ALLOC, "Agents can rely on their case lists.", True),                        # people may act on it
    (ALLOC, "Go ahead and approve the new case assignments.", True),              # permission to act on it
    (ALLOC, "Cases now reach the right agents.", True),                           # a change
    (PORTAL, "No partner file has been accepted since Monday.", False),           # the same fault, in other words
    (PORTAL, "Every upload of a large file fails.", False),
    (SLOW, "The page asks the database once for every customer.", False),        # how it works, not that all is well
    (ALLOC, "Agents who joined this week get their cases normally.", False),      # a part, named by its own qualifier
    (ALLOC, "Cases assigned by hand are given to present agents.", False),
    (ALLOC, "Please check each new case by hand for now.", False),                # told with care
])
def test_statements_set_against_the_report(report, said, expected):
    assert statements.unplaced(said, report=report) is expected


def test_a_heading_with_nothing_under_it():
    assert statements.unplaced("Missing payments: none.", report="The import skips some payments.")
    assert not statements.unplaced("Repairs deployed: none.", report="The import skips some payments.")


def test_a_part_that_works_and_the_rest_that_does_not():
    report = "Call recordings cannot be played from the case page."
    assert not statements.unplaced("Short recordings play, the long ones do not.", report=report)
    assert statements.unplaced("Recordings play again, the long ones too.", report=report)
    assert statements.unplaced("Short recordings play now, the long ones do not.", report=report)


def test_a_count_of_things_is_a_finding():
    assert not statements.unplaced("The misread addresses are still in 12 files.", report="The address on scanned KYC documents is read incorrectly.")
    assert statements.unplaced("All 12 files are correct now.", report="The address on scanned KYC documents is read incorrectly.")


def test_without_a_report_nothing_is_set_against_it():
    assert not outcomes._against_report("Every case reaches an agent.", "Every case reaches an agent.", "")


def test_a_removed_recommendation_is_replaced_by_the_recorded_one(new_case):
    cid, ctx = new_case("The address on scanned KYC documents is read incorrectly.")
    classify_bug(ctx)
    shown = answer(cid, "Go ahead and approve the pending KYC files.")
    assert "approve the pending" not in shown and "please do not rely on it" in shown
    shown = answer(cid, "Which documents were read wrongly?")
    assert "please do not rely on it" not in shown


# ------------------------------------------------------------------ 5. a reset after a confirmed result

def test_a_reset_keeps_the_result_as_history_and_says_what_holds_today(new_case, users):
    cid, ap = real_repair(new_case)
    workflow.decide_approval(users["dev"], ap, "approved", "ok", wake=False)
    workflow.confirm_resolution(users["riya"], cid, "ok", wake=False, version=confirmation.asked(cid)["version"])
    assert db.get_case(cid)["status"] == "resolved"
    delivery.reset_production(users["admin"])
    assert db.get_case(cid)["status"] == "resolved" and db.get_case(cid)["confirmed_by"]          # history is kept
    s = claims.state(cid)
    assert not claims.solved(s)                                                                    # but it may not be said to be gone now
    for user in ("riya", "dev"):
        items = get(cid, user).json()["status_items"]
        assert any(i["tone"] == "attention" and "stays on record" in i["text"] and "not installed" in i["text"] for i in items)
    events = [m["content"] for m in db.q("SELECT content FROM messages WHERE case_id=? AND author_type='event'", (cid,))]
    assert any("stays resolved as a record" in e for e in events)
    assert "The dashboard is fixed." not in answer(cid, "The dashboard is fixed.")
