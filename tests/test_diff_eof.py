import pytest
from resolver import sandbox


@pytest.mark.parametrize("old_end", ["", "\n"])
@pytest.mark.parametrize("new_end", ["", "\n"])
def test_last_line_change_is_readable(tmp_path, monkeypatch, old_end, new_end):
    ws = tmp_path / "work"
    ws.mkdir()
    monkeypatch.setattr(sandbox, "ensure_prod", lambda: tmp_path)
    (tmp_path / "amount.py").write_text("total = 10" + old_end)
    (ws / "amount.py").write_text("total = 25" + new_end)
    diff = sandbox.diff_against_prod(ws, ["amount.py"])
    marker = "\\ No newline at end of file\n"
    assert diff.split("@@\n", 1)[1] == (
        "-total = 10\n" + ("" if old_end else marker)
        + "+total = 25\n" + ("" if new_end else marker)
    )
    sandbox.check_mergeable(ws, ["amount.py"], diff)
    (ws / "amount.py").write_text("total = 25" + ("" if new_end else "\n"))
    with pytest.raises(sandbox.MergeError):
        sandbox.check_mergeable(ws, ["amount.py"], diff)
