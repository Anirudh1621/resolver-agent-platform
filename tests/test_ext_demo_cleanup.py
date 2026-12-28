"""User input during demo startup must survive even a handled setup failure."""
import pytest
from resolver import db, demo, workflow

def test_user_message_survives_demo_setup_exception(monkeypatch,users):
    original = demo._tool
    def post_then_fail(ctx, name, **kwargs):
        if name == "propose_fix":
            first = db.q1("SELECT MIN(id) AS id FROM cases")["id"]
            workflow.post_message(users["arjun"], first, "Please include the call duration.", wake=False)
            assert db.q1("SELECT 1 FROM messages WHERE content='Please include the call duration.'")
            raise RuntimeError("simulated setup error")
        return original(ctx, name, **kwargs)
    monkeypatch.setattr(demo, "_tool", post_then_fail)
    with pytest.raises(RuntimeError,match="simulated setup error"):
        demo.seed_examples()
    assert db.q1("SELECT 1 FROM messages WHERE content='Please include the call duration.'")
