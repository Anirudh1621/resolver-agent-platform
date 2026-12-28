"""The agent may not touch the evidence it is judged by, may repair only its own broken test, and unverified work is
handed to engineers as exactly that."""
import json
from pathlib import Path

import pytest
from conftest import run
from test_bug_resolution import FULL_FIX, REGRESSION_TEST, classify_bug, reproduce, verify

from resolver import db, integrity, sandbox

GOOD_TEST = REGRESSION_TEST if isinstance(REGRESSION_TEST, dict) else REGRESSION_TEST[0]


def propose(ctx, edits=(), new_files=(), **kw):
    return run(ctx, "propose_fix", hypothesis="h", root_cause="r", edits=list(edits), new_files=list(new_files), **kw)


def full_run(ctx, attempt_id):
    ok, out = run(ctx, "run_tests", attempt_id=attempt_id)
    assert ok, out
    return json.loads(out)


def broken(content=None):
    """The good regression test without its import: it crashes before it can say anything about the bug."""
    text = content or GOOD_TEST["content"]
    return {"path": GOOD_TEST["path"], "content": "\n".join(ln for ln in text.splitlines() if "import" not in ln) + "\n"}


@pytest.mark.parametrize("path", ["tests/test_dashboard.py", "tests/conftest.py", "tests/TEST_Dashboard.py", "pytest.ini",
                                  "collections_app/../tests/test_dashboard.py", "sitecustomize.py", "tests/helper.py"])
def test_existing_tests_and_test_configuration_cannot_be_replaced(new_case, path):
    cid, ctx = new_case()
    classify_bug(ctx)
    ok, out = propose(ctx, FULL_FIX, [{"path": path, "content": "def test_x():\n    assert True\n"}])
    assert not ok, out
    assert db.q1("SELECT COUNT(*) AS n FROM fix_attempts")["n"] == 0      # no attempt is consumed
    blocked = db.q("SELECT details FROM audit_log WHERE case_id=? AND action='fix.blocked_edit'", (cid,))
    assert blocked, "a refused edit must be visible to reviewers"


@pytest.mark.parametrize("body", [
    "import pytest\n@pytest.mark.skip\ndef test_x(conn):\n    assert 1 == 2\n",
    "import pytest\n@pytest.mark.xfail\ndef test_x(conn):\n    assert 1 == 2\n",
    "import pytest\ndef test_x(conn):\n    pytest.skip('later')\n",
])
def test_a_new_test_may_not_be_disabled(new_case, body):
    _, ctx = new_case()
    classify_bug(ctx)
    ok, out = propose(ctx, FULL_FIX, [{"path": "tests/test_new.py", "content": body}])
    assert not ok and "not an acceptable test" in out


def test_a_crashing_own_test_can_be_corrected_without_using_an_attempt(new_case):
    cid, ctx = new_case()
    classify_bug(ctx)
    ok, out = propose(ctx, FULL_FIX, [broken()])
    a = json.loads(out)["attempt_id"]
    code = sandbox.diff_against_prod(Path(db.q1("SELECT workspace FROM fix_attempts")["workspace"]), ["collections_app/dashboard.py"])
    res = full_run(ctx, a)
    assert res["status"] != "passed" and res["failure"]["kind"] == "test_authoring" and "correct_test" in res["guidance"]
    ok, out = run(ctx, "correct_test", attempt_id=a, **GOOD_TEST)
    assert ok, out
    assert db.q1("SELECT COUNT(*) AS n FROM fix_attempts")["n"] == 1
    kept = db.q1("SELECT * FROM test_corrections WHERE case_id=?", (cid,))
    assert "import" not in kept["before"] and kept["after"] == GOOD_TEST["content"]            # both versions stay
    ws = Path(db.q1("SELECT workspace FROM fix_attempts")["workspace"])
    assert sandbox.diff_against_prod(ws, ["collections_app/dashboard.py"]) == code              # the repair did not change
    res = full_run(ctx, a)
    assert res["status"] == "passed" and res["regression_test"]["status"] == "proven"
    reproduce(ctx)
    assert verify(ctx, a)["status"] == "passed"                                                  # verified as usual
    ok, out = run(ctx, "open_pull_request", attempt_id=a, title="t", description="d")
    assert ok, out
    from resolver import claims
    figures = [i["text"] for i in claims.status_items(cid) if "before" in i["text"]]                # measured, not told by the model
    assert any(f.startswith("Total collected") and "after the repair is deployed" in f for f in figures), figures


def test_a_correction_may_not_weaken_the_test_or_touch_another_file(new_case):
    _, ctx = new_case()
    classify_bug(ctx)
    a = json.loads(propose(ctx, FULL_FIX, [broken()])[1])["attempt_id"]
    ok, _ = run(ctx, "correct_test", attempt_id=a, **GOOD_TEST)
    assert not ok                                                                                # before any test run
    full_run(ctx, a)
    ok, out = run(ctx, "correct_test", attempt_id=a, path=GOOD_TEST["path"], content="def test_other():\n    pass\n")
    assert not ok and "may not remove tests or assertions" in out
    ok, out = run(ctx, "correct_test", attempt_id=a, path="tests/test_dashboard.py", content=GOOD_TEST["content"])
    assert not ok
    ok, out = run(ctx, "correct_test", attempt_id=a, path="collections_app/dashboard.py", content="x = 1\n")
    assert not ok
    assert not db.q1("SELECT 1 FROM test_corrections")


def test_a_failed_assertion_is_a_result_and_not_a_free_correction(new_case):
    _, ctx = new_case()
    classify_bug(ctx)
    wrong = {"path": "tests/test_wrong.py", "content": (
        "from collections_app.dashboard import collection_summary\n\n"
        "def test_total(conn):\n    assert collection_summary(conn, '2026-12-01')['total_collected'] == 123456\n")}
    a = json.loads(propose(ctx, FULL_FIX, [wrong])[1])["attempt_id"]
    res = full_run(ctx, a)
    assert res["status"] == "failed" and "correct_test" not in res.get("guidance", "")
    ok, out = run(ctx, "correct_test", attempt_id=a, path=wrong["path"], content=wrong["content"].replace("123456", "0"))
    assert not ok and "could not run" in out


def test_only_two_corrections_per_case(new_case):
    _, ctx = new_case()
    classify_bug(ctx)
    a = json.loads(propose(ctx, FULL_FIX, [broken()])[1])["attempt_id"]
    for n in (1, 2):
        full_run(ctx, a)
        ok, out = run(ctx, "correct_test", attempt_id=a, path=GOOD_TEST["path"], content=f"# try {n}\n" + broken()["content"])
        assert ok, out
    res = full_run(ctx, a)
    assert "correct_test" not in res.get("guidance", "")
    ok, out = run(ctx, "correct_test", attempt_id=a, **GOOD_TEST)
    assert not ok and "corrections for this case are used" in out


def test_correct_code_with_a_broken_test_reaches_engineering_as_unverified(new_case):
    """What happened twice in the baseline evals: the code was right, its test could not run, the work was lost."""
    cid, ctx = new_case()
    classify_bug(ctx)
    reproduce(ctx)
    a = None
    for _ in range(3):
        ok, out = propose(ctx, FULL_FIX, [broken()])
        assert ok, out
        a = json.loads(out)["attempt_id"]
        full_run(ctx, a)
    from resolver.agent import tools_fix
    tools_fix.settle(cid, "test")
    ticket = db.q1("SELECT * FROM tickets WHERE case_id=? AND kind='bug_escalation'", (cid,))
    assert ticket and db.get_case(cid)["status"] == "escalated"
    assert ticket["description"].startswith("## Recorded by the platform")
    row = db.q1("SELECT diagnostic FROM fix_attempts WHERE id=?", (a,))
    assert row["diagnostic"]["status"] == "matches"                       # the engineer learns the code looks right
    assert not db.q1("SELECT 1 FROM verifications WHERE status='passed'")  # but it is never presented as verified
    ok, _ = run(ctx, "open_pull_request", attempt_id=a, title="t", description="d")
    assert not ok and not db.q1("SELECT 1 FROM pull_requests")


def test_failures_are_classified_by_cause():
    own = {"tests/test_new.py"}

    def kind(output, results=None, details=None, status="failed", others=True):
        return integrity.classify_failure(status, output, results or {}, details or {}, own, others)
    assert kind("timed out after 120 s", status="error")["correctable"] is False
    f = kind("E   AssertionError", {"tests.test_new::test_a": "failed"}, {"tests.test_new::test_a": "AssertionError: assert 1 == 2"})
    assert f["kind"] == "assertion" and not f["correctable"]
    f = kind("x", {"tests.test_dashboard::test_b": "failed", "tests.test_new::test_a": "passed"},
             {"tests.test_dashboard::test_b": "assert 1 == 2"}, others=False)
    assert f["kind"] == "existing_test" and not f["correctable"]
