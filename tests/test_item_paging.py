import dataclasses
import re

import pytest
from conftest import run
from resolver import config, knowledge


@pytest.mark.parametrize("limit", [5000, 800, 400])
@pytest.mark.parametrize("mode", ["always", "alternate", "never"])
def test_long_title_and_ignored_argument_leave_no_gap(new_case, monkeypatch, limit, mode):
    monkeypatch.setattr(config, "settings", dataclasses.replace(config.settings, tool_result_max_chars=limit))
    _, ctx = new_case("Check a policy")
    body = "x" * 4500 + "IMPORTANT_END" + "y" * 550
    knowledge.add_item("GUIDE", "policy", "t" * 200, body, "manual")
    pages = []
    for part in range(1, 501):
        extra = {"a" * 205: 1} if mode == "always" or (mode == "alternate" and part % 2) else {}
        ok, result = run(ctx, "search_knowledge", item_id="GUIDE", part=part, **extra)
        assert ok and len(result) <= limit
        header, sep, text = result.partition("]\n")
        assert sep and "[truncated" not in text
        if extra:
            text, sep, note = text.rpartition("\n")
            assert sep and note.startswith("[ignored unknown argument")
        pages.append(text)
        if part == int(re.search(r"part \d+ of (\d+)", header)[1]):
            break
    assert "".join(pages) == body
