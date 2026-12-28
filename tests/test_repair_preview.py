"""What a person approves is what is merged: the preview of a repair is exact, and a pending one survives an update of its format."""
import difflib
import random

import pytest

from resolver import sandbox

MARK = "\\ No newline at end of file\n"


@pytest.fixture
def files(tmp_path, monkeypatch):
    ws = tmp_path / "work"
    ws.mkdir()
    monkeypatch.setattr(sandbox, "ensure_prod", lambda: tmp_path)

    def write(old: str | None, new: str, name="a.py"):
        if old is not None:
            (tmp_path / name).write_text(old, encoding="utf-8", newline="\n")
        (ws / name).write_text(new, encoding="utf-8", newline="\n")
        return ws
    return write


def rebuild(old: str, diff: str) -> str:
    """Apply a unified diff to `old` the way `patch` does, checking every context and removed line on the way."""
    lines, out, at = old.split("\n"), [], 0
    lines = [ln + "\n" for ln in lines[:-1]] + ([lines[-1]] if lines[-1] else [])
    body = diff.split("\n")
    assert body[0].startswith("--- a/") and body[1].startswith("+++ b/")
    i = 2
    while i < len(body) - 1:
        if body[i].startswith("@@"):
            first, count = (body[i].split()[1][1:].split(",") + ["1"])[:2]
            start = int(first) - (int(count) > 0)
            out += lines[at:start]
            at = start
        else:
            text = body[i][1:] + "\n"
            if body[i + 1:i + 2] == [MARK.rstrip("\n")]:
                text = text[:-1]
            if body[i][0] in " -":
                assert lines[at] == text
                at += 1
            if body[i][0] in " +":
                out.append(text)
            if not text.endswith("\n"):
                i += 1
        i += 1
    return "".join(out + lines[at:])


@pytest.mark.parametrize("odd", ["\x0c", "\x0b", "\x1c", "\x85", "\u2028", "\u2029"])
def test_only_the_real_end_of_a_file_is_marked(files, odd):
    ws = files(f"a = 1{odd}b = 2\nc = 3\n", f"a = 1{odd}b = 9\nc = 3\n")
    diff = sandbox.diff_against_prod(ws, ["a.py"])
    assert diff.split("@@\n", 1)[1] == f"-a = 1{odd}b = 2\n+a = 1{odd}b = 9\n c = 3\n" and MARK not in diff


def test_every_preview_can_be_applied_and_gives_the_same_file(files):
    dice = random.Random(29)
    pieces = ["a\n", "b\n", "\n", " \n", "-- x\n", "++ y\n", "\\ No newline\n", "q\x0cr\n", "₹🙂\u2028z\n", "@@ -1 +1 @@\n"]
    for _ in range(400):
        old = "".join(dice.choices(pieces, k=dice.randrange(12))) + dice.choice(["", "", "end", "x\x0c"])
        new = "".join(p for p in dice.choices(pieces, k=dice.randrange(12))) + dice.choice(["", "", "end", "x\x0c"])
        if dice.random() < 0.5:
            new = old.replace("b\n", dice.choice(["", "B\n"]), 1) + dice.choice(["", "tail"])
        diff = sandbox.diff_against_prod(files(old, new), ["a.py"])
        assert rebuild(old, diff) == new if diff else old == new


@pytest.mark.parametrize("old, new", [("total = 10", "total = 25"), ("x = 1\n", "x = 2"), (None, "def test_a():\n    assert 1"), ("a\x0cb\n", "a\x0cc\n")])
def test_a_repair_that_was_waiting_before_the_format_changed_can_still_be_merged(files, old, new):
    ws = files(old, new)
    waiting = "".join(difflib.unified_diff((old or "").splitlines(True), new.splitlines(True), "a/a.py", "b/a.py"))
    assert waiting != sandbox.diff_against_prod(ws, ["a.py"])
    sandbox.check_mergeable(ws, ["a.py"], waiting)
    for changed_old, changed_new in (("other = 5\n" + (old or ""), new), (old, new + "\nextra = 1\n")):  # any real change is still refused
        files(changed_old, changed_new)
        with pytest.raises(sandbox.MergeError):
            sandbox.check_mergeable(ws, ["a.py"], waiting)
        files(old, new)
        if old is None:
            (sandbox.ensure_prod() / "a.py").unlink(missing_ok=True)
