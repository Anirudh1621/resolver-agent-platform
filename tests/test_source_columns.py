"""Read exact text across column boundaries via the same registry used by the agent."""
import dataclasses
import re

import pytest
from conftest import run
from resolver import config, sandbox


@pytest.mark.parametrize("budget", [400, 800, 5000])
@pytest.mark.parametrize("unit", [" a\t ", "₹😃हिंदी", 'a"b\\'])
def test_columns(new_case, monkeypatch, budget, unit):
    _, ctx = new_case()
    monkeypatch.setattr(config, "settings", dataclasses.replace(config.settings, tool_result_max_chars=budget))
    path = "collections_app/columns.py"
    text = (unit * 3000)[:budget * 2] + " END  "
    (sandbox.ensure_prod() / path).write_text("before\n" + text + "\nafter\n", encoding="utf-8")
    args = dict(path=path, start_line=2)
    ok, result = run(ctx, "read_source_file", **args)
    assert ok and len(result) <= budget and "start_column=" in result
    body, _, hint = result.partition(" [... ")
    assembled = body[6:]
    for index in range(500):
        col = int(re.search(r"start_column=(\d+)", hint)[1])
        assert col == len(assembled) + 1
        extra = {"ignored" * 40: 1} if index % 2 else {}
        ok, page = run(ctx, "read_source_file", **args, start_column=col, **extra)
        assert ok and len(page) <= budget
        if extra:
            page = page.rpartition("\n")[0]
        hint, _, chunk = page.partition("\n")
        assert chunk
        assembled += chunk
        if "start_column=" not in hint:
            break
    assert assembled == text
    assert "start_line=3" in hint


@pytest.mark.parametrize("col", [0, -1, 100])
def test_bad_column(new_case, col):
    _, ctx = new_case()
    path = "collections_app/columns.py"
    (sandbox.ensure_prod() / path).write_text("abc\n")
    assert not run(ctx, "read_source_file", path=path, start_column=col)[0]


def test_column_scope(new_case):
    _, ctx = new_case()
    path = "collections_app/columns.py"
    (sandbox.ensure_prod() / path).write_text("abc\nxyz\n")
    ok, page = run(ctx, "read_source_file", path=path, start_column=2, end_line=1)
    assert ok and page.partition("\n")[2] == "bc" and "start_line=2" not in page
    assert not run(ctx, "read_source_file", path=path, start_column=2, attempt_id=999999)[0]


@pytest.mark.parametrize("budget", [400, 5000])
def test_search_shows_match_near_end(new_case, monkeypatch, budget):
    _, ctx = new_case()
    monkeypatch.setattr(config, "settings", dataclasses.replace(config.settings, tool_result_max_chars=budget))
    path = "collections_app/columns.py"
    (sandbox.ensure_prod() / path).write_text(("z" * 8000 + "NEEDLE_730\n") * 91)
    ok, result = run(ctx, "search_code", pattern="NEEDLE_730", **{"k"*220: 1})
    assert ok and len(result) <= budget and "NEEDLE_730" in result and "column 8001" in result
    count = int(re.search(r"(\d+) more matches left out", result)[1])
    assert result.count("NEEDLE_730") + count == 91
