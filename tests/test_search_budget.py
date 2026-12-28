"""Check the final serialized size, including long matching reference numbers."""
import json

import pytest
from conftest import run
from test_full_answers import ANSWERS, END, solved, web  # noqa: F401

from resolver import config


@pytest.mark.parametrize("body", [
    ANSWERS["very long"],
    'Check "branch", "debit", "credit", "amount".\n' * 80 + END,
], ids=["long", "quoted"])
def test_five_matches_with_long_reference_numbers(new_case, web, body):
    query = " ".join(f"settlementreferenceforbranch{i:03}" for i in range(14))
    _, ctx = new_case(query)
    for i in range(5):
        solved(web, new_case, f"Way {i}. " + body, query)
    ok, out = run(ctx, "search_knowledge", query=query, kinds=["case_resolution"])
    assert ok and len(out) <= config.settings.tool_result_max_chars
    results = json.loads(out)
    assert len(results) == 5
    assert all(END in r["content"] and r["id"] for r in results)
