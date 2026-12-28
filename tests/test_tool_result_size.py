"""Every tool answers within the limit. A structured answer stays valid JSON with all its fields, and whatever is missing is said."""
import dataclasses
import json
import random

import pytest
from conftest import run
from test_full_answers import ANSWERS, END, PROBLEM, solved, web  # noqa: F401

from resolver import access, config, db, knowledge, sandbox
from resolver.agent import registry
from resolver.agent.registry import as_json, fit

LONG_IDS = " ".join(f"settlementreferenceforbranch{i:03}" for i in range(14))
BODIES = {"long": ANSWERS["very long"], "quotes": 'Check "branch", "debit", "credit".\n' * 90 + END, "other scripts": ANSWERS["other scripts"],
          "backslashes": "C:\\reports\\pune\\new " * 90 + END}


@pytest.fixture
def limited(monkeypatch):
    return lambda n: monkeypatch.setattr(config, "settings", dataclasses.replace(config.settings, tool_result_max_chars=n))


# ------------------------------------------------------------------ search

@pytest.mark.parametrize("body", BODIES)
def test_search_accounts_for_every_result_at_any_limit(new_case, web, limited, body):
    _, ctx = new_case(LONG_IDS)
    for i in range(5):
        solved(web, new_case, f"Way {i}. " + BODIES[body], LONG_IDS)
    ranked = [r["id"] for r in knowledge.search(LONG_IDS, ["case_resolution"], allow=access.knowledge_filter_for_case(ctx.case_id))]
    assert len(ranked) == 5
    for limit in (20_000, 5000, 4000, 3000, 2000, 1200, 800):
        limited(limit)
        ok, out = run(ctx, "search_knowledge", query=LONG_IDS, kinds=["case_resolution"])
        rows = json.loads(out)
        left = rows.pop()["left_out_for_length"] if "left_out_for_length" in rows[-1] else []
        assert ok and len(out) <= limit and rows and [r["id"] for r in rows] + left == ranked                   # same order, none lost in silence
        assert all(END in r["content"] and r["score"] and r["relevance"] and r["title"] for r in rows)
        assert not left or limit < 3000
        assert all(r.get("signals", {"matched_terms": 1})["matched_terms"] for r in rows)                      # left out, never shown as "nothing matched"
        for ref in left:
            assert run(ctx, "search_knowledge", item_id=ref)[0]


def test_the_room_of_the_ranking_details_goes_to_the_solutions(new_case, web):
    _, ctx = new_case(LONG_IDS)
    for i in range(5):
        solved(web, new_case, f"Way {i}. " + BODIES["long"], LONG_IDS)
    out = run(ctx, "search_knowledge", query=LONG_IDS, kinds=["case_resolution"])[1]
    rows = json.loads(out)
    assert "signals" not in rows[0] and len(rows[0]["content"]) > 600 and len(out) > 4000


def test_an_ordinary_search_is_unchanged(new_case):
    _, ctx = new_case("The permitted calling window")
    ok, out = run(ctx, "search_knowledge", query="permitted calling window", kinds=["policy"])
    found = knowledge.search("permitted calling window", ["policy"], allow=access.knowledge_filter_for_case(ctx.case_id))
    assert ok and json.loads(out) == found and found[0]["signals"]["matched_terms"]


def test_a_result_that_is_left_out_never_names_a_hidden_case(new_case, web, limited):
    hidden = solved(web, new_case, BODIES["long"], LONG_IDS, user="arjun")
    seen = [solved(web, new_case, f"Way {i}. " + BODIES["long"], LONG_IDS) for i in range(4)]
    _, ctx = new_case(LONG_IDS)
    for limit in (5000, 1200):
        limited(limit)
        out = run(ctx, "search_knowledge", query=LONG_IDS, kinds=["case_resolution"])[1]
        assert f"CASE-{hidden}" not in out and all(f'"CASE-{i}"' in out for i in seen)


def test_an_item_is_still_read_completely_next_to_an_ignored_argument(new_case, web):
    first = solved(web, new_case, BODIES["long"], LONG_IDS)
    _, ctx = new_case(PROBLEM)
    text, part, parts = "", 1, 1
    while part <= parts:
        ok, out = run(ctx, "search_knowledge", item_id=f"CASE-{first}", part=part, limit=3)
        head, _, rest = out.partition("]\n")
        rest, _, note = rest.rpartition("\n")
        assert ok and len(out) <= 5000 and note == "[ignored unknown argument 'limit']"
        parts = int(head.split(" of ")[-1].split(",")[0])
        text, part = text + rest, part + 1
    assert text == knowledge.item(f"CASE-{first}")["content"]


# ------------------------------------------------------------------ the other tools

def test_similar_cases_with_many_quotes_stay_complete(new_case, web):
    problem = LONG_IDS + ' "x"' * 90
    made = [solved(web, new_case, BODIES["quotes"], problem) for _ in range(4)]
    _, ctx = new_case(problem)
    ok, out = run(ctx, "find_similar_cases", query=LONG_IDS)
    rows = json.loads(out)
    assert ok and len(out) <= 5000 and sorted(r["case_id"] for r in rows) == made
    assert all(r["score"] and r["status"] == "resolved" and "19:42 IST, never to 18:30." in r["resolution"] for r in rows)


def _ticket(cid, reason):
    return db.insert("tickets", {"case_id": cid, "kind": "engineering", "title": "Check the branch", "description": "d", "acceptance_criteria": [],
                                 "assignee_role": "engineer", "depends_on": [], "status": "blocked", "blocked_reason": reason,
                                 "created_at": db.now(), "updated_at": db.now()})


def test_long_reasons_do_not_hide_the_approvals_of_a_case(new_case):
    cid, ctx = new_case(PROBLEM)
    for _ in range(4):
        _ticket(cid, "Waiting for the bank. " * 90)
    db.insert("approvals", {"case_id": cid, "kind": "prd", "requested_role": "pm", "summary": "s", "status": "rejected", "decided_by": "priya",
                            "comment": "Not yet. " * 400 + "Ask Finance first.", "created_at": db.now()})
    db.insert("followups", {"case_id": cid, "due_at": db.now(), "reason": "ask the bank", "status": "pending", "created_at": db.now()})
    ok, out = run(ctx, "get_case_artifacts")
    got = json.loads(out)
    assert ok and len(out) <= 5000 and len(got["tickets"]) == 4 and got["conflicts"] == [] and got["followups"][0]["reason"] == "ask the bank"
    assert got["approvals"][0]["status"] == "rejected" and got["approvals"][0]["comment"].endswith("Ask Finance first.")


def test_a_shortened_list_says_how_many_are_missing(new_case):
    cid, ctx = new_case(PROBLEM)
    for _ in range(70):
        _ticket(cid, "bank")
    got = json.loads(run(ctx, "get_case_artifacts")[1])
    shown = [t for t in got["tickets"] if isinstance(t, dict)]
    assert 5 < len(shown) < 70 and got["tickets"][-1] == f"... {70 - len(shown)} more left out" and "approvals" in got


def test_the_next_step_after_a_long_test_output_is_not_lost(new_case, monkeypatch):
    out = {"status": "failed", "summary": "E  assert \"a\" == \"b\"\n" * 400, "tests_run": 12, "guidance": "2 attempt(s) left. Read the failing assertion.",
           "escalated": "TKT-7"}
    monkeypatch.setitem(registry.TOOLS, "long_answer", registry.Tool("long_answer", "", {"properties": {}}, "case_write", lambda ctx: out))
    _, ctx = new_case(PROBLEM)
    ok, text = run(ctx, "long_answer")
    got = json.loads(text)
    assert ok and len(text) <= 5000 and {k: got[k] for k in out if k != "summary"} == {k: out[k] for k in out if k != "summary"}
    assert "characters left out" in got["summary"]


def test_the_newest_log_lines_are_the_ones_that_stay(new_case):
    _, ctx = new_case(PROBLEM)
    log = (sandbox.ensure_prod() / "logs" / "app.log").read_text(encoding="utf-8").splitlines()
    for asked in (None, 120):
        ok, out = run(ctx, "read_logs", **({"limit": asked} if asked else {}))
        head, *lines = out.splitlines()
        assert ok and len(out) <= 5000 and lines == log[-len(lines):] and len(lines) > 20
        assert f"showing last {len(lines)}:" in head and f"({(asked or 40) - len(lines)} older ones left out for length" in head
    head, *lines = run(ctx, "read_logs", limit=3)[1].splitlines()
    assert lines == log[-3:] and head.endswith("showing last 3:")
    assert run(ctx, "read_logs", pattern="nothing has this text")[1].startswith("0 matching lines")


def test_code_matches_that_are_left_out_are_mentioned(new_case, limited):
    _, ctx = new_case(PROBLEM)
    limited(100_000)
    lines = run(ctx, "search_code", pattern=".")[1].splitlines()
    assert len(lines) == 81 and lines[-1].endswith("more matches left out: use a narrower pattern")
    assert "left out" not in run(ctx, "search_code", pattern="create_app")[1]


def test_an_ignored_argument_is_mentioned_once_and_breaks_nothing(new_case):
    _, ctx = new_case(PROBLEM)
    for query in ("calling hours", PROBLEM):
        ok, out = run(ctx, "search_knowledge", query=query, limit=3)
        text, _, note = out.rpartition("\n")
        assert ok and note == "[ignored unknown argument 'limit']" and out.count("ignored unknown") == 1 and len(out) <= 5000 and json.loads(text)


@pytest.mark.parametrize("answer", [{"text": "x" * 4980, "next": "go on"}, "y" * 5000], ids=["structure", "text"])
def test_the_note_about_an_ignored_argument_has_its_own_room(new_case, monkeypatch, answer):
    monkeypatch.setitem(registry.TOOLS, "full_answer", registry.Tool("full_answer", "", {"properties": {"day": {"type": "string"}}}, "read", lambda ctx: answer))
    _, ctx = new_case(PROBLEM)
    ok, out = run(ctx, "full_answer", **{"unknown_name" * 40: 1})
    text, _, note = out.rpartition("\n")
    assert ok and len(out) <= 5000 and note.startswith("[ignored unknown argument 'unknown_name") and note.endswith("]")
    assert isinstance(answer, str) or json.loads(text)["next"] == "go on"


def test_the_case_memory_is_made_from_the_complete_answer(new_case):
    cid, ctx = new_case(PROBLEM)
    sql = "SELECT id, loan_id, amount, status, channel, paid_at, paid_at AS again, paid_at AS once_more FROM payments ORDER BY id"
    ok, out = run(ctx, "query_database", sql=sql)
    assert ok and "[truncated" in out and len(out) <= 5000 and out.count("\n") < 60
    assert "-> 60 rows" in db.q1("SELECT text FROM findings WHERE case_id=? AND kind='query_database'", (cid,))["text"]


@pytest.mark.parametrize("limit", [5000, 1000, 400])
def test_no_answer_is_longer_than_the_limit(new_case, limited, limit):
    _, ctx = new_case(PROBLEM)
    limited(limit)
    for name, args in {"describe_database": {}, "query_database": {"sql": "SELECT * FROM payments"}, "read_logs": {}, "list_source_files": {},
                       "read_source_file": {"path": "collections_app/api.py"}, "search_code": {"pattern": "."}, "search_knowledge": {"query": "calling hours"},
                       "find_similar_cases": {"query": PROBLEM}, "get_case_artifacts": {}, "no_such_tool": {},
                       "call_service_api": {"path": "/dashboard/summary?date=2026-12-08"}}.items():
        out = run(ctx, name, **args)[1]
        assert out and len(out) <= limit, name
        if out[0] in "[{":
            json.loads(out)


# ------------------------------------------------------------------ the shortening itself

def test_an_answer_that_fits_is_not_touched():
    out = {"a": "x" * 3000, "b": list(range(150)), "c": None}
    assert fit(out, 5000) == json.dumps(out, ensure_ascii=False, default=str, indent=1) and fit("y" * 5000, 5000) == "y" * 5000


def test_a_long_text_says_exactly_how_much_is_missing():
    out = fit("abcdefghij" * 900, 5000)
    shown, _, note = out.partition("\n... [truncated ")
    assert len(out) <= 5000 and len(shown) + int(note.split()[0]) == 9000 and len(shown) > 4900


def test_any_structure_stays_valid_and_keeps_its_fields():
    rnd = random.Random(7)
    texts = ["short", 'say "yes"\n' * 300, "\\" * 2000, "नमस्ते ₹ 👩‍👩‍👧 " * 200, "\x01" * 900, "x" * 9000, ""]

    def node(depth):
        kind = rnd.choice(["text", "number", "list", "dict"] if depth else ["text", "number"])
        if kind == "list":
            return [node(depth - 1) for _ in range(rnd.randint(0, 60))]
        if kind == "dict":
            return {f"k{i}": node(depth - 1) for i in range(rnd.randint(0, 6))}
        return rnd.choice(texts) if kind == "text" else rnd.choice([1, 2.5, None, True, -7])

    for _ in range(300):
        out = {"status": "failed", "result": node(3), "guidance": "read the failing assertion"}
        for limit in (5000, 2500):
            text = fit(out, limit)
            got = json.loads(text)
            assert len(text) <= limit
            assert "beginning" in got or (list(got) == list(out) and got["status"] == "failed" and got["guidance"] == out["guidance"])


def test_hundreds_of_fields_still_give_a_valid_answer():
    out = {f"field_{i}": 'a "quoted" text' for i in range(900)}
    for limit in (5000, 300):
        got = json.loads(fit(out, limit))
        assert len(fit(out, limit)) <= limit and "narrow your request" in got["note"] and as_json(out).startswith(got["beginning"]) and len(got["beginning"]) > 50
