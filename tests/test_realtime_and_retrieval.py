"""Server-Sent Events change feed, hybrid retrieval, duplicate signals and the agent robustness guards."""
import asyncio

from fastapi.testclient import TestClient

from resolver import db, embeddings, events, knowledge, llm, workflow
from resolver.agent import orchestrator
from resolver.api.stream import visible_events
from resolver.llm.fake import FakeLLM, call
from resolver.main import app

from conftest import run


# ------------------------------------------------------------------ realtime

def test_event_bus_delivers_across_threads():
    async def scenario():
        sub = events.bus.subscribe(asyncio.get_running_loop())
        try:
            await asyncio.to_thread(events.publish, "message", 7)
            return await asyncio.wait_for(sub.queue.get(), timeout=2)
        finally:
            events.bus.unsubscribe(sub)
    ev = asyncio.run(scenario())
    assert ev["kind"] == "message" and ev["case_id"] == 7


def test_db_writes_publish_change_events():
    seen = []
    original = events.bus.publish
    events.bus.publish = lambda kind, case_id=None, recipient=None: seen.append((kind, case_id))
    try:
        cid = db.insert("cases", {"title": "t", "description": "d", "requester_id": "riya", "created_at": db.now(),
                                  "updated_at": db.now()})
        db.add_message(cid, "agent", "hello")
        db.notify("role:pm", "ping", cid)
    finally:
        events.bus.publish = original
    assert ("message", cid) in seen and ("case", cid) in seen and ("notification", cid) in seen


def test_stream_only_tells_users_about_what_they_may_see(users):
    riya_case = workflow.create_case(users["riya"], "Dialer is slow", wake=False)
    arjun_case = workflow.create_case(users["arjun"], "Reports are missing", wake=False)
    batch = [{"kind": "message", "case_id": riya_case, "recipient": None},
             {"kind": "message", "case_id": riya_case, "recipient": None},  # duplicate in batch
             {"kind": "message", "case_id": arjun_case, "recipient": None},
             {"kind": "notification", "case_id": None, "recipient": "role:pm"},
             {"kind": "notification", "case_id": None, "recipient": "riya"}]
    assert visible_events(users["riya"], batch) == [{"kind": "message", "case_id": riya_case},
                                                    {"kind": "notification", "case_id": None}]
    assert len(visible_events(users["priya"], batch)) == 3  # staff see every case, plus the PM-role notification


def test_stream_requires_a_known_user():
    with TestClient(app) as c:
        assert c.get("/api/events?user=nobody").status_code == 401


# ------------------------------------------------------------------ retrieval

def test_reciprocal_rank_fusion():
    fused = knowledge.rrf({"a": 1, "b": 2}, {"b": 1, "c": 2})
    assert max(fused, key=fused.get) == "b"  # ranked well by both signals
    assert fused["a"] == 1 / 61


def test_search_reports_its_match_signals():
    res = knowledge.search("calling hours window for recovery calls", kinds=["policy"])
    top = res[0]
    assert top["relevance"] == 1.0 and top["signals"]["lexical_rank"] == 1
    assert "window" in top["signals"]["matched_terms"] and top["signals"]["semantic_rank"] is None
    superseded = [r for r in res if r["status"] != "active"]
    assert superseded and res.index(superseded[0]) > 0  # outdated policy is demoted, not hidden


def test_semantic_signal_finds_paraphrases_and_is_cached():
    calls = []

    def fake_embed(texts):
        calls.append(len(texts))
        # the made-up query word stands for a paraphrase: semantically close to documents about COMP-7 only
        return [[1.0, 0.0] if ("COMP-7" in t or "zzqx" in t) else [0.0, 1.0] for t in texts]

    embeddings.set_embedder(fake_embed)
    try:
        res = knowledge.search("zzqx", k=3)  # no lexical match anywhere: only the semantic signal ranks
        assert res and res[0]["id"] == "POL-COMP-7" and res[0]["signals"]["semantic_rank"] is not None
        assert res[0]["signals"]["lexical_rank"] is None
        knowledge.search("zzqx", k=3)
        assert len(calls) == 2  # documents embedded once (cached in SQLite), query embedded once (in memory)
        assert db.q1("SELECT COUNT(*) AS n FROM embeddings")["n"] == db.q1("SELECT COUNT(*) AS n FROM knowledge")["n"]
    finally:
        embeddings.set_embedder(None)


def test_semantic_failure_falls_back_to_lexical():
    def broken(texts):
        raise RuntimeError("quota exhausted")
    embeddings.set_embedder(broken)
    try:
        res = knowledge.search("calling hours window", kinds=["policy"])
        assert res and res[0]["signals"]["semantic_rank"] is None
        assert embeddings.status()["last_error"].startswith("RuntimeError")
        assert db.q1("SELECT * FROM audit_log WHERE action='embeddings.error'")
    finally:
        embeddings.set_embedder(None)


def test_duplicate_candidates_explain_themselves(new_case):
    cid1, _ = new_case("The collection dashboard is showing incorrect numbers.")
    cid2, _ = new_case("Collection dashboard numbers are incorrect", user="neha")
    sim = knowledge.similar_cases("Collection dashboard numbers are incorrect", exclude_case_id=cid2)[0]
    assert sim["case_id"] == cid1 and sim["likely_duplicate"]
    assert {"dashboard", "incorrect"} <= set(sim["matched_terms"])


# ------------------------------------------------------------------ agent guards

def test_code_changes_need_a_confident_bug_classification(new_case):
    cid, ctx = new_case()
    ok, msg = run(ctx, "set_classification", category="bug", confidence=0.4, rationale="user says numbers are wrong")
    assert ok and "Confidence is low" in msg
    ok, msg = run(ctx, "propose_fix", hypothesis="h", root_cause="r",
                  new_files=[{"path": "tests/test_x.py", "content": "def test_x():\n    assert True\n"}])
    assert not ok and "below the 60% required" in msg
    assert db.q1("SELECT COUNT(*) AS n FROM fix_attempts")["n"] == 0


def test_loop_detection_ignores_key_order_and_whitespace(new_case):
    cid, _ = new_case()
    variants = ['{"query": "dashboard", "kinds": ["policy"]}', '{"kinds":["policy"],"query":"dashboard"}',
                '{ "query" : "dashboard" ,  "kinds" : [ "policy" ] }']
    fake = FakeLLM([[{"tool": "search_knowledge", "args": v}] for v in variants] + ["done"])
    llm.set_llm(fake)
    orchestrator.run_turn(cid)
    last_tool = [m for m in fake.requests[3] if m["role"] == "tool"][-1]
    assert "already made this exact call twice" in last_tool["content"]


def test_followups_are_deduplicated_and_bounded(new_case):
    cid, ctx = new_case()
    ok, first = run(ctx, "schedule_followup", in_hours=4, reason="Chase PR review")
    ok, again = run(ctx, "schedule_followup", in_hours=8, reason="chase PR review ")
    assert "already scheduled" in again
    for i in range(4):
        run(ctx, "schedule_followup", in_hours=1, reason=f"check {i}")
    ok, msg = run(ctx, "schedule_followup", in_hours=10_000, reason="one too many")
    assert not ok and "max 5" in msg
    assert db.q1("SELECT COUNT(*) AS n FROM followups WHERE case_id=?", (cid,))["n"] == 5


def test_idle_follow_up_runs_do_not_flood_the_audit_log():
    workflow.run_followups()
    assert not db.q1("SELECT * FROM audit_log WHERE action='followups.run'")
    workflow.run_followups(manual=True)
    assert db.q1("SELECT * FROM audit_log WHERE action='followups.run'")
