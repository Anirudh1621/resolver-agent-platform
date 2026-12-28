"""Labelled example cases for an EMPTY installation, so the local walkthrough works without an API key.

Three examples, each built through the real tool layer and workflow (validated, audited and gated exactly like
the agent's own work), with no model calls:

  1. a successful review: a feature PRD with sourced numbers, approved by the product manager, tickets created;
  2. an incomplete fix: tests pass and the regression test proves one cause, but outcome verification finds the
     dashboard still wrong on every day, so the platform blocks the repair request;
  3. an escalation: every fix attempt failed, so the case was escalated to engineering automatically, with nothing
     deployed.

Every example is flagged (cases.is_example = 1), titled "Example: ...", and its agent messages say they were written
by this script, not by a model. Seeding never starts when a real case exists, so it cannot overwrite real work. People may
use the platform while it runs. Only one process seeds; if it dies halfway, the next start removes its unfinished
examples and builds them again (not if a person has already worked on them). It runs
the sample service's tests and verifier on the platform's own fixed edits (trusted code), which is allowed even in
public mode; nothing a visitor or a model writes is ever executed there.
"""
import json
import logging
import threading
import time
import uuid

from resolver import auth, config, db, sandbox

log = logging.getLogger("resolver.demo")
EXAMPLE_ACTOR = "example-setup"  # audit actor for everything this script does
SEED_TURN = "demo-seed"
CLAIM = "example-cases"
CLAIM_EXPIRES_S, CLAIM_RENEW_S, CLAIM_RETRY_S = 30, 5, 5
REQUESTS = ("Agents spend too long writing call notes. Can AI draft them?",
            "The collection dashboard total for 9 December does not match the finance ledger.",
            "Dashboard totals are wrong for most of December.")
CONFIRMATION = "Yes, I confirm: agents always confirm a summary before it is saved."
APPROVAL_COMMENT = "Clear scope and a measurable goal."   # also how the script's own approval is told from a person's
NOTE = "\n\n_(Example written by Resolver's setup script to show the workflow, not by an AI model.)_"

_STATUS_FILTER = {"path": "collections_app/dashboard.py", "find": "p.status != 'REVERSED'",
                  "replace": "p.status = 'SUCCESS'", "count": 2}
_STATUS_TEST = {"path": "tests/test_bounced_regression.py", "content": (
    "from collections_app.dashboard import collection_summary\n\n"
    "def test_bounced_payments_are_not_collected(conn):\n"
    "    conn.executemany('INSERT INTO payments VALUES (?,?,?,?,?,?)', [\n"
    "        ('P1', 'L-1', 1000, '2026-12-01T06:00:00Z', 'SUCCESS', 'UPI'),\n"
    "        ('P2', 'L-1', 900, '2026-12-01T07:00:00Z', 'BOUNCED', 'NACH'),\n"
    "    ])\n"
    "    assert collection_summary(conn, '2026-12-01')['total_collected'] == 1000\n")}
_FIRST_QUERY_ONLY = {"path": "collections_app/dashboard.py",
                     "find": "WHERE date(p.paid_at) = ? AND p.status != 'REVERSED'{portfolio_filter}\n        \"\"\",\n"
                             "        params,\n    ).fetchone()",
                     "replace": "WHERE date(p.paid_at, '+5 hours', '+30 minutes') = ? AND p.status = 'SUCCESS'"
                                "{portfolio_filter}\n        \"\"\",\n        params,\n    ).fetchone()"}


def _tool(ctx, name, **args):
    from resolver.agent.registry import execute
    ok, out = execute(ctx, name, args)
    if not ok:
        raise RuntimeError(f"demo seed: {name} failed: {out}")
    try:
        return json.loads(out)
    except ValueError:
        return out


def _case(user_id: str, text: str):
    from resolver import workflow
    from resolver.agent.registry import ToolContext
    cid = workflow.create_case(auth.get_user(user_id), text, wake=False, example=True)
    return ToolContext(case_id=cid, turn_id=SEED_TURN)


def _say(ctx, text: str) -> None:
    db.add_message(ctx.case_id, "agent", text + NOTE, author_id="agent", meta={"scripted": "example"})


def _first_message(ctx) -> int:
    return db.q1("SELECT id FROM messages WHERE case_id=? AND author_type='user' ORDER BY id", (ctx.case_id,))["id"]


def _remove(conn, ids: list[int]) -> None:
    """Delete every row that belongs to these example cases (any table with a case_id column), then the cases."""
    marks = ",".join("?" * len(ids))
    tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")]
    for table in tables:
        cols = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
        if "case_id" in cols:
            conn.execute(f"DELETE FROM {table} WHERE case_id IN ({marks})", ids)
    conn.execute(f"DELETE FROM cases WHERE is_example=1 AND id IN ({marks})", ids)


def _used_by_a_person(conn, found) -> bool:
    """Is there anything on the example cases that this script did not write itself? Messages are compared directly as
    well: a message is saved a moment before its audit entry."""
    examples = [r[0] for r in found if r[2]]
    marks = ",".join("?" * len(examples))
    own = (*REQUESTS, CONFIRMATION)
    return (any(r[1] not in REQUESTS for r in found if r[2])
            or conn.execute(f"SELECT 1 FROM messages WHERE case_id IN ({marks}) AND author_type='user' AND content NOT IN "
                            f"({','.join('?' * len(own))}) LIMIT 1", [*examples, *own]).fetchone() is not None
            or conn.execute(f"SELECT 1 FROM audit_log WHERE case_id IN ({marks}) AND actor_type='user' AND NOT (action='case.created' "
                            f"OR (action='approval.decided' AND instr(details, ?))) LIMIT 1", [*examples, APPROVAL_COMMENT]).fetchone() is not None)


def _discard_untouched(conn, found) -> bool:
    """Remove unfinished examples. False: a person has used one of them, so the entire set stays as it is."""
    examples = [r[0] for r in found if r[2]]
    if not examples:
        return True
    if _used_by_a_person(conn, found):
        return False
    _remove(conn, examples)
    return True


def _credit_the_script(conn) -> None:
    """The tool calls were made by this script, not by a model: attribute them honestly, so the activity feed does not
    credit them to the agent and agent metrics (tool calls, reliability) leave them out."""
    conn.execute("UPDATE audit_log SET actor_type='system', actor_id=? WHERE turn_id=?", (EXAMPLE_ACTOR, SEED_TURN))


def _claim(owner: str) -> str:
    """'mine': this process seeds now. 'busy': another live process is seeding. 'done': there is nothing to seed."""
    with db.tx() as conn:
        if conn.execute("SELECT 1 FROM audit_log WHERE action='demo.seeded' LIMIT 1").fetchone():
            return "done"
        held = conn.execute("SELECT renewed_at FROM setup_claims WHERE name=?", (CLAIM,)).fetchone()
        if held and 0 <= time.time() - held[0] < CLAIM_EXPIRES_S:
            return "busy"
        found = conn.execute("SELECT id, description, is_example FROM cases").fetchall()
        if not _discard_untouched(conn, found):
            _credit_the_script(conn)
            return "done"
        if any(not r[2] for r in found):
            return "done"
        conn.execute("INSERT OR REPLACE INTO setup_claims (name, owner, renewed_at) VALUES (?,?,?)", (CLAIM, owner, time.time()))
    return "mine"


def _keep_claim(owner: str, stop: threading.Event) -> None:
    while not stop.wait(CLAIM_RENEW_S):
        try:
            db.execute("UPDATE setup_claims SET renewed_at=? WHERE name=? AND owner=?", (time.time(), CLAIM, owner))
        except Exception:
            log.warning("could not renew the claim on the example cases", exc_info=True)


def seed_examples() -> int | None:
    """Seed the examples if the installation is empty. Returns how many cases were created, or None while another
    process is creating them."""
    owner = uuid.uuid4().hex
    state = _claim(owner)
    if state != "mine":
        return None if state == "busy" else 0
    stop = threading.Event()
    threading.Thread(target=_keep_claim, args=(owner, stop), name="demo-claim", daemon=True).start()
    try:
        return _build_examples(owner)
    finally:
        stop.set()
        db.execute("DELETE FROM setup_claims WHERE name=? AND owner=?", (CLAIM, owner))


def _build_examples(owner: str) -> int:
    from resolver import workflow
    from resolver.agent import orchestrator  # noqa: F401  (registers the tools)
    users = {u: auth.get_user(u) for u in ("arjun", "priya", "riya")}
    try:
        with sandbox.trusted_execution():
            # 1. A successful review ---------------------------------------------------------------------------------
            c = _case("arjun", REQUESTS[0])
            _tool(c, "set_classification", category="new_feature", confidence=0.85,
                  rationale="This asks for a new capability, AI-drafted call notes, rather than reporting something "
                            "that is broken.")
            msg = _first_message(c)
            _tool(c, "update_prd", change_note="first complete draft", sections={
                "problem_statement": f"Agents say note-taking slows them down after every call [msg #{msg}].",
                "target_users": "Calling agents in the early and mid DPD buckets.",
                "goals_and_success_metrics": "Wrap-up time per connected call down 40% (suggested target).",
                "proposed_solution": "Draft a summary when the call ends; the agent edits and confirms it.",
                "acceptance_criteria": "- Draft appears when the call ends\n- Agent can edit before saving"})
            db.add_message(c.case_id, "user", CONFIRMATION, author_id="arjun")
            confirmed = db.q1("SELECT MAX(id) AS id FROM messages WHERE case_id=? AND author_type='user'", (c.case_id,))["id"]
            _tool(c, "record_decision", topic="summary_review", statement="Agents always confirm a summary before it is "
                  "saved", status="agreed", source_user="arjun", evidence_message_id=confirmed)
            ap = _tool(c, "request_approval", kind="prd", summary="PRD v1 for AI-drafted call notes")["approval_id"]
            workflow.decide_approval(users["priya"], ap, "approved", APPROVAL_COMMENT, wake=False)
            _tool(c, "create_tickets", kind="engineering", tickets=[
                {"title": "Call-summary drafting service", "description": "Generate a draft from the call transcript.",
                 "acceptance_criteria": ["Draft stored with the call", "Agent confirmation recorded"]},
                {"title": "Summary review panel in the agent workspace", "description": "Edit and confirm the draft.",
                 "acceptance_criteria": ["Edit before save", "Keyboard accessible"], "depends_on": [0]}])
            _say(c, "Priya approved the PRD, so I created two engineering tickets from it. The 40% goal is labelled as a "
                    "suggested target because nobody has measured today's wrap-up time yet.")

            # 2. An incomplete fix: tests pass, the outcome does not --------------------------------------------------
            c = _case("riya", REQUESTS[1])
            _tool(c, "set_classification", category="bug", confidence=0.85,
                  rationale="The dashboard total is lower than the finance ledger for the same day.")
            _tool(c, "call_service_api", path="/dashboard/summary", params={"date": "2026-12-09"})
            attempt = _tool(c, "propose_fix", hypothesis="BOUNCED payments are counted as collected.",
                            root_cause="The status filter keeps BOUNCED payments.", edits=[_STATUS_FILTER],
                            new_files=[_STATUS_TEST])["attempt_id"]
            _tool(c, "run_tests", attempt_id=attempt)
            result = _tool(c, "verify_fix", attempt_id=attempt, path="/dashboard/summary", params={"date": "2026-12-09"})
            _say(c, "My first fix passes every test, and my new test proves bounced payments were counted. But the "
                    f"platform's outcome check still finds differences ({result.get('summary', '').rstrip('.')}), so it blocked the "
                    "repair request. Another cause is left: I'm comparing the remaining differences by day.")

            # 3. An escalation after every attempt failed ---------------------------------------------------------------
            earlier = c.case_id   # by its own number: a person may have created a case in the meantime
            c = _case("riya", REQUESTS[2])
            _tool(c, "set_classification", category="bug", confidence=0.8, rationale="Dashboard differs from the ledger.")
            _tool(c, "dismiss_duplicate", original_case_id=earlier, reason="The other report is about a single day. This one "
                  "covers most of the month, so it may have more causes.")
            for n in range(config.settings.max_fix_attempts):  # each fixes the total but not the channel breakdown
                attempt = _tool(c, "propose_fix", hypothesis=f"Attempt {n + 1}: count SUCCESS payments by IST day.",
                                root_cause="UTC grouping and bounced payments.", edits=[_FIRST_QUERY_ONLY])["attempt_id"]
                _tool(c, "run_tests", attempt_id=attempt)
            _say(c, "None of my three attempts passed the tests (the channel breakdown no longer added up to the total), "
                    "so the platform escalated the case to engineering with every attempt and its results attached. "
                    "Nothing was deployed; production is unchanged.")
    except Exception:
        with db.tx() as conn:   # never leave a half-built example behind, but never delete what a person wrote either
            if conn.execute("SELECT 1 FROM setup_claims WHERE name=? AND owner=?", (CLAIM, owner)).fetchone():
                if not _discard_untouched(conn, conn.execute("SELECT id, description, is_example FROM cases").fetchall()):
                    _credit_the_script(conn)
                    log.warning("an example case is already in use, so the unfinished examples were kept")
        raise
    with db.tx() as conn:
        _credit_the_script(conn)
    n = db.q1("SELECT COUNT(*) AS n FROM cases WHERE is_example=1")["n"]
    db.audit("demo.seeded", {"cases": n}, actor_type="system", actor_id=EXAMPLE_ACTOR)
    return n


def seed_in_background() -> None:
    if not config.settings.demo_examples:
        return

    def run():
        try:
            while (n := seed_examples()) is None:   # another process is at it: take over if it dies
                time.sleep(CLAIM_RETRY_S)
            if n:
                log.info("seeded %d labelled example cases", n)
        except Exception:  # an example must never stop the server
            log.exception("could not seed the example cases")
    threading.Thread(target=run, name="demo-seed", daemon=True).start()
