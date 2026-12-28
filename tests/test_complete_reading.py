"""What does not fit in one answer is never dropped silently: it is named, and following the answer gives every character exactly once."""
import dataclasses
import json
import random
import re
from pathlib import Path

import pytest
from conftest import run
from test_verified_repair import FULL_FIX, REGRESSION_TEST, attempt, classify_bug

from resolver import config, db, knowledge, sandbox
from resolver.agent import context, tools_fix
from resolver.agent.registry import as_json

LONG_NAME = {"unknown_name_" * 40: 1}
TEXTS = {"words": " ".join(f"step{i}" for i in range(1500)), "other scripts": "भुगतान ₹4,500 🙂 支払い\n" * 400,
         "brackets": "[part 1 of 9]\n[ignored unknown argument 'x']\n" * 150, "one line": "z" * 7001}


@pytest.fixture
def limited(monkeypatch):
    return lambda n: monkeypatch.setattr(config, "settings", dataclasses.replace(config.settings, tool_result_max_chars=n))


# ------------------------------------------------------------------ one knowledge item

def read_item(ctx, limit, seed=0):
    """Every part in order, each asked for with a random ignored argument (or none)."""
    dice, text, part, parts, heads = random.Random(seed), "", 1, 1, []
    while part <= parts:
        extra = dice.choice([{}, {"day": 1}, LONG_NAME, {f"k{i}" * 9: 1 for i in range(30)}])
        ok, out = run(ctx, "search_knowledge", item_id="GUIDE", part=part, **extra)
        assert ok and len(out) <= limit, (part, len(out))
        if extra:
            out, _, note = out.rpartition("\n")
            assert note.startswith("[ignored unknown argument '") and note.endswith("]")
        head, _, page = out.partition("]\n")
        found = re.search(rf" \[part {part} of (\d+)(, go on with part {part + 1})?$", head)
        assert found and int(found[1]) in (parts, int(found[1]) if part == 1 else parts) and bool(found[2]) == (part < int(found[1]))
        parts, text, part = int(found[1]), text + page, part + 1
        heads.append(head)
    assert not run(ctx, "search_knowledge", item_id="GUIDE", part=parts + 1)[0]
    return text, heads


@pytest.mark.parametrize("limit", [400, 450, 640, 1000, 5000])
@pytest.mark.parametrize("name", TEXTS)
@pytest.mark.parametrize("title", ["Short", "नियम " * 60], ids=["short title", "long title"])
def test_the_parts_of_an_item_join_up_exactly(new_case, limited, limit, name, title):
    _, ctx = new_case("Check a policy")
    knowledge.add_item("GUIDE", "policy", title, TEXTS[name], "manual")
    limited(limit)
    for seed in range(1 if limit < 1000 else 4):
        text, _ = read_item(ctx, limit, seed)
        assert text == TEXTS[name]


def test_page_borders_at_every_length_near_one_page(new_case, limited):
    _, ctx = new_case("Check a policy")
    limited(500)
    knowledge.add_item("GUIDE", "policy", "Short", "q" * 3000, "manual")
    size = len(run(ctx, "search_knowledge", item_id="GUIDE")[1].partition("]\n")[2])
    for length in (0, 1, *range(size - 3, size + 9), *range(2 * size - 3, 2 * size + 15)):
        body = "".join(chr(97 + i % 26) for i in range(length))
        knowledge.add_item("GUIDE", "policy", "Short", body, "manual")
        text, _ = read_item(ctx, 500, length)
        assert text == body, length


def test_a_replaced_item_with_a_long_successor_is_complete_or_refused(new_case, limited):
    _, ctx = new_case("Check a policy")
    knowledge.add_item("GUIDE", "policy", "t" * 500, TEXTS["words"], "manual")
    db.execute("UPDATE knowledge SET status='superseded', superseded_by=? WHERE id='GUIDE'", ("POLICY-" + "9" * 60,))
    limited(600)
    text, heads = read_item(ctx, 600)
    assert text == TEXTS["words"] and all(f"superseded by POLICY-{'9' * 60}" in h for h in heads)
    limited(300)                                    # no room for the status line and text: say so, never a cut page
    ok, out = run(ctx, "search_knowledge", item_id="GUIDE")
    assert not ok and "too small" in out


def test_a_title_that_is_shortened_says_so(new_case, limited):
    _, ctx = new_case("Check a policy")
    knowledge.add_item("GUIDE", "policy", "Rules " * 100, "Body", "manual")
    assert "characters left out ...]" in run(ctx, "search_knowledge", item_id="GUIDE")[1]
    limited(400)
    assert "title left out" in run(ctx, "search_knowledge", item_id="GUIDE")[1]


# ------------------------------------------------------------------ the log

@pytest.mark.parametrize("width", [40, 60, 95, 150, 310])
def test_the_newest_log_line_survives_a_long_ignored_argument(new_case, width):
    _, ctx = new_case("Read the log")
    file = sandbox.ensure_prod() / "logs" / "app.log"
    with file.open("a", encoding="utf-8", newline="\n") as f:
        f.writelines(f"2026-12-20T10:{i // 60:02}:{i % 60:02}Z INFO job {i} {'w' * width}\n" for i in range(130))
    log = file.read_text(encoding="utf-8").splitlines()
    ok, out = run(ctx, "read_logs", limit=120, **LONG_NAME)
    head, *lines, note = out.splitlines()
    assert ok and len(out) <= 5000 and note.startswith("[ignored") and lines == log[-len(lines):] and "[truncated" not in out
    assert f"showing last {len(lines)}:" in head


# ------------------------------------------------------------------ files

def read_file(ctx, limit, path, **more):
    """The file's lines as the agent gets them by following the last line of every answer."""
    lines, start = [], 1
    while True:
        ok, out = run(ctx, "read_source_file", path=path, **({"start_line": start} if start > 1 else {}), **more)
        assert ok and len(out) <= limit and "[truncated" not in out, out[-200:]
        *shown, last = out.splitlines()
        if shown and last.startswith("[ignored"):
            *shown, last = shown
        on = re.fullmatch(r"\[lines (\d+)-(\d+) of (\d+) shown: go on with start_line=(\d+)\]", last)
        for ln in shown if on else [*shown, last]:
            number, text = re.fullmatch(r" *(\d+)  (.*)", ln).groups()
            lines.append(text)
            assert int(number) == len(lines)
        if not on:
            return lines
        assert int(on[1]) == start and int(on[2]) == len(lines) and int(on[4]) == len(lines) + 1 and len(lines) >= start
        start = len(lines) + 1


def big_test(lines: int) -> dict:
    body = "".join(f"    'row {i}': \"{'value ' * (i % 9)}{i}\",\n" for i in range(lines))
    return {"path": "tests/test_dashboard_regression.py", "content": REGRESSION_TEST["content"] + f"\n\nROWS = {{\n{body}}}\n"}


def proposal(ctx, new_files, **more):
    ok, out = run(ctx, "propose_fix", hypothesis="h", root_cause="r", edits=FULL_FIX, new_files=new_files, **more)
    assert ok and len(out) <= config.settings.tool_result_max_chars, out
    return json.loads(out)


@pytest.mark.parametrize("limit", [5000, 1200, 700])
def test_a_long_file_is_read_completely(new_case, limited, limit):
    _, ctx = new_case()
    classify_bug(ctx)
    test = big_test(620)
    a = proposal(ctx, [test])["attempt_id"]
    limited(limit)
    assert read_file(ctx, limit, test["path"], attempt_id=a) == test["content"].splitlines()
    assert read_file(ctx, limit, test["path"], attempt_id=a, **LONG_NAME) == test["content"].splitlines()


def test_a_chosen_range_and_positions_outside_the_file(new_case):
    _, ctx = new_case()
    path = "collections_app/dashboard.py"
    lines = (sandbox.ensure_prod() / path).read_text(encoding="utf-8").splitlines()
    ok, out = run(ctx, "read_source_file", path=path, start_line=3, end_line=5)
    assert ok and out == "\n".join(f"{i:4d}  {lines[i - 1]}" for i in (3, 4, 5))
    assert run(ctx, "read_source_file", path=path, start_line=0)[1] == run(ctx, "read_source_file", path=path)[1]
    assert run(ctx, "read_source_file", path=path, end_line=9999)[1].endswith(lines[-1])
    for args in ({"start_line": len(lines) + 1}, {"start_line": 5, "end_line": 4}):
        ok, out = run(ctx, "read_source_file", path=path, **args)
        assert not ok and f"has {len(lines)} lines" in out


def test_a_line_longer_than_an_answer_says_what_is_missing(new_case):
    _, ctx = new_case()
    classify_bug(ctx)
    test = {**REGRESSION_TEST, "content": REGRESSION_TEST["content"] + f"\nBIG = '{'b' * 9000}'\nLAST = 1\n"}
    a = proposal(ctx, [test])["attempt_id"]
    at = next(i for i, ln in enumerate(test["content"].splitlines(), 1) if ln.startswith("BIG"))
    ok, out = run(ctx, "read_source_file", path=test["path"], attempt_id=a, start_line=at)
    assert ok and len(out) <= 5000 and "characters left out ...]" in out and out.endswith(f"go on with start_line={at + 1}]")
    assert run(ctx, "read_source_file", path=test["path"], attempt_id=a, start_line=at + 1)[1].endswith("LAST = 1")


# ------------------------------------------------------------------ the changes of a repair

def whole_lines(shown: str, diff: str) -> bool:
    return diff.startswith(shown) and (not shown or shown.endswith("\n") or shown == diff)


@pytest.mark.parametrize("limit", [5000, 2000, 900, 400])
@pytest.mark.parametrize("rows", [90, 500])
def test_a_long_repair_says_what_is_missing_and_where_to_read_it(new_case, limited, limit, rows):
    _, ctx = new_case()
    classify_bug(ctx)
    limited(limit)
    test = big_test(rows)
    out = proposal(ctx, [test])
    row = db.q1("SELECT * FROM fix_attempts")
    if limit >= 900:
        shown, total = out["diff"].count("\n"), len(row["diff"].splitlines())
        assert whole_lines(out["diff"], row["diff"]) and shown < total and out["changed_files"] == row["changed_files"]
        assert out["diff_note"].startswith(f"only the first {shown} of {total} lines") and test["path"] in out["diff_note"]
        assert f"read_source_file(attempt_id={row['id']}" in out["diff_note"] and out["next"] == "call run_tests with this attempt_id"
    else:                                           # hardly any room: shortened further, but never without a word
        assert "left out" in json.dumps(out) or "only the first" in json.dumps(out)
    if limit >= 700:
        assert read_file(ctx, limit, test["path"], attempt_id=row["id"]) == (Path(row["workspace"]) / test["path"]).read_text(encoding="utf-8").splitlines()


def test_only_files_that_are_not_completely_shown_are_named(new_case):
    _, ctx = new_case()
    classify_bug(ctx)
    out = proposal(ctx, [big_test(500)])
    assert "+++ b/collections_app/dashboard.py" in out["diff"] and "collections_app/dashboard.py" not in out["diff_note"]


def test_a_repair_that_fits_is_shown_completely_without_a_note(new_case):
    _, ctx = new_case()
    classify_bug(ctx)
    for rows in (1, 55):                            # the second one is longer than the old fixed limit of 3,500 characters
        out = proposal(ctx, [big_test(rows)])
        diff = db.q1("SELECT diff FROM fix_attempts WHERE id=?", (out["attempt_id"],))["diff"]
        assert out["diff"] == diff and "diff_note" not in out
    assert len(diff) > 3500


def test_the_warnings_stay_next_to_a_long_diff(new_case):
    _, ctx = new_case()
    classify_bug(ctx)
    ok, text = run(ctx, "propose_fix", hypothesis="h", root_cause="r", edits=[
        *FULL_FIX, {"path": "collections_app/dashboard.py", "find": "def collection_summary(", "replace": "# \"note\" \\ 'x'\n" * 900 + "def collection_summary("}])
    assert ok, text
    out = json.loads(text)
    assert len(text) <= 5000 and "adds no new test file" in out["warning"] and out["next"] and "only the first" in out["diff_note"]


def test_every_length_of_a_repair_is_whole_or_noted():
    dice = random.Random(3)
    for _ in range(400):
        pieces = {f"f{i}{'long_name' * dice.choice([0, 0, 9])}.py": "".join(dice.choice(["+a\n", '+"q" \\ \n', "+" + "w" * 300 + "\n", "-₹🙂\n", " \n"]) for _ in range(dice.randrange(60)))
                  for i in range(dice.randrange(1, 10))}
        whole, out = "\n".join(pieces.values()), {"attempt_id": 1, "diff": "", "next": "n" * dice.randrange(400)}
        tools_fix.show_changes(out, "diff", pieces, 1)
        assert len(as_json(out)) <= config.settings.tool_result_max_chars and whole_lines(out["diff"], whole)
        assert (out["diff"] == whole) == ("diff_note" not in out)
        if "diff_note" in out:
            done, missing = 0, []
            for name, text in pieces.items():
                done += len(text)
                if text and len(out["diff"]) < done:
                    missing.append(name)
                done += 1
            assert all(name in out["diff_note"] for name in missing[:6]) and (f"and {len(missing) - 6} more" in out["diff_note"]) == (len(missing) > 6)


def test_a_long_correction_of_a_test_says_what_is_missing(new_case):
    _, ctx = new_case()
    classify_bug(ctx)
    rows = "".join(f"    'row {i}': 'before',\n" for i in range(400))
    broken = {"path": REGRESSION_TEST["path"], "content": "import no_such_module\n" + REGRESSION_TEST["content"] + f"\n\nROWS = {{\n{rows}}}\n"}
    a = attempt(ctx, FULL_FIX, [broken])
    ok, out = run(ctx, "run_tests", attempt_id=a)
    assert ok and json.loads(out)["failure"]["correctable"], out
    fixed = broken["content"].replace("import no_such_module\n", "").replace("'before'", "'after'")
    ok, out = run(ctx, "correct_test", attempt_id=a, path=broken["path"], content=fixed)
    got = json.loads(out)
    assert ok and len(out) <= 5000 and got["next"] == f"call run_tests(attempt_id={a})"
    assert got["change"].startswith("--- before\n+++ after\n") and got["change_note"].startswith("only the first ")
    assert read_file(ctx, 5000, broken["path"], attempt_id=a) == fixed.splitlines()


# ------------------------------------------------------------------ test output

def test_the_end_of_a_long_text_says_how_much_came_before():
    for length in (0, 1, 499, 500, 501, 560, 5000, 123_456):
        text = "".join(chr(97 + i % 26) for i in range(length))
        out = knowledge.ending(text, 500)
        assert len(out) <= 500 and (out == text) == (length <= 500)
        if length > 500:
            note, _, rest = out.partition("\n")
            assert text.endswith(rest) and note == f"[... {length - len(rest)} earlier characters left out ...]"


def test_failures_left_out_of_a_summary_are_counted():
    lines = [f"FAILED tests/test_x.py::test_{i}" for i in range(60)]
    first, *rest = tools_fix._failure_summary("\n".join(["noise", *lines])).splitlines()
    assert first == "[... 35 earlier lines left out ...]" and rest == lines[-25:]
    assert tools_fix._failure_summary("\n".join(lines[:25])).splitlines() == lines[:25]
    assert "earlier characters left out" in tools_fix._failure_summary("Traceback\n" * 400)


def test_a_stored_test_output_that_is_cut_says_so(new_case, monkeypatch):
    _, ctx = new_case()
    classify_bug(ctx)
    a = attempt(ctx, FULL_FIX, [REGRESSION_TEST])
    monkeypatch.setattr(sandbox, "run_tests_detailed", lambda *a, **k: ("failed", "START\n" + "E  assert 1 == 2\n" * 900, {}, {}))
    ok, out = run(ctx, "run_tests", attempt_id=a)
    assert ok, out
    stored = db.q1("SELECT test_output FROM fix_attempts")["test_output"]
    assert len(stored) <= 6000 and stored.startswith("[... ") and stored.endswith("E  assert 1 == 2\n")


def test_a_crash_shows_its_end_and_what_came_before(new_case):
    _, ctx = new_case()
    classify_bug(ctx)
    a = attempt(ctx, [{"path": "collections_app/dashboard.py", "find": "def collection_summary(", "replace": "import sys\nsys.stderr.write('noise ' * 900)\nraise RuntimeError('LAST WORDS')\ndef collection_summary("}],
                [REGRESSION_TEST])
    ok, out = run(ctx, "call_service_api", path="/dashboard/summary", params={"date": "2026-12-09"}, attempt_id=a)
    assert not ok and out.rstrip().endswith("LAST WORDS") and "earlier characters left out ...]" in out


# ------------------------------------------------------------------ the case file

def test_long_texts_in_the_case_file_say_that_they_are_shortened(new_case):
    cid, ctx = new_case("We need a monthly report")
    text = "Finance needs the total per branch. " * 40 + "LAST RULE: never on a Sunday."
    assert run(ctx, "set_classification", category="new_feature", confidence=0.9, rationale="new capability")[0]
    ok, out = run(ctx, "update_prd", sections={"proposed_solution": text, "problem_statement": "Short problem."}, change_note="first version")
    assert ok, out
    file = context.render_case_file(cid)
    section = file.partition("### proposed_solution\n")[2].partition("\n")[0]
    assert len(section) <= 600 and "characters left out ...]" in section and section.endswith("never on a Sunday.")
    assert "### problem_statement\nShort problem.\n" in file
