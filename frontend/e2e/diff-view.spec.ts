import { expect, test } from "@playwright/test";
import { parseUnifiedDiff } from "../src/lib/diff";

const show = (diff: string) => parseUnifiedDiff(diff).map((f) => ({ path: f.path, added: f.added, removed: f.removed, lines: f.lines.map((l) => `${l.kind}:${l.text}`) }));

test("a removed or added line that looks like a file heading is still shown as a change", () => {
  const diff = "--- a/q.sql\n+++ b/q.sql\n@@ -1,3 +1,3 @@\n SELECT 1\n--- only settled payments\n+++ all payments\n FROM p\n\n--- a/b.py\n+++ b/b.py\n@@ -1 +1 @@\n-x\n+y\n";
  const files = show(diff);
  expect(files.map((f) => [f.path, f.added, f.removed])).toEqual([["q.sql", 1, 1], ["b.py", 1, 1]]);
  expect(files[0].lines).toContain("del:-- only settled payments");
  expect(files[0].lines).toContain("add:++ all payments");
});

test("a change of the last line break only can be seen", () => {
  const [file] = show("--- a/a.py\n+++ b/a.py\n@@ -1 +1 @@\n-total = 1\n+total = 1\n\\ No newline at end of file\n");
  expect(file.lines.slice(0, 4)).toEqual(["hunk:@@ -1 +1 @@", "del:total = 1", "add:total = 1", "note:No newline at end of file"]);
});

// Every row in full: kind, text, old line number, new line number.
const rows = (diff: string) => parseUnifiedDiff(diff).map((f) => [f.path, f.lines.map((l) => [l.kind, l.text, l.oldNo ?? null, l.newNo ?? null])]);
const file = (name: string) => `--- a/${name}\n+++ b/${name}\n@@ -1,2 +1,2 @@\n-old\n+new\n \n`;
const ONE = [["hunk", "@@ -1,2 +1,2 @@", null, null], ["del", "old", 1, null], ["add", "new", null, 1], ["ctx", "", 2, 2]];

test("the empty piece after the last line break and the line between two files are not rows", () => {
  expect(rows(file("one") + "\n" + file("two"))).toEqual([["one", ONE], ["two", ONE]]);
  expect(rows(file("one") + file("two"))).toEqual([["one", ONE], ["two", ONE]]);
  expect(rows(file("one") + "\n\n")).toEqual([["one", ONE]]);
});

test("a blank context line is shown whether or not it kept its leading space", () => {
  const want = [["a.py", [["hunk", "@@ -1,4 +1,4 @@", null, null], ["ctx", "a", 1, 1], ["ctx", "", 2, 2], ["del", "b", 3, null], ["add", "c", null, 3], ["ctx", "", 4, 4]]]];
  expect(rows("--- a/a.py\n+++ b/a.py\n@@ -1,4 +1,4 @@\n a\n \n-b\n+c\n \n")).toEqual(want);
  expect(rows("--- a/a.py\n+++ b/a.py\n@@ -1,4 +1,4 @@\n a\n\n-b\n+c\n\n")).toEqual(want);
});

test("lines that look like a file heading inside a hunk stay changes, up to the next hunk", () => {
  const diff = "--- a/q.sql\n+++ b/q.sql\n@@ -1,1 +1,1 @@\n--- old note\n+++ new note\n@@ -9 +9 @@\n-x\n+y\n";
  expect(rows(diff)).toEqual([["q.sql", [["hunk", "@@ -1,1 +1,1 @@", null, null], ["del", "-- old note", 1, null], ["add", "++ new note", null, 1],
    ["hunk", "@@ -9 +9 @@", null, null], ["del", "x", 9, null], ["add", "y", null, 9]]]]);
});

test("numbers continue across a missing final line break and a second hunk", () => {
  const diff = "--- a/a.py\n+++ b/a.py\n@@ -3,2 +3,2 @@\n keep\n-last\n\\ No newline at end of file\n+last\n@@ -20,0 +20,1 @@\n+added\n";
  expect(rows(diff)).toEqual([["a.py", [["hunk", "@@ -3,2 +3,2 @@", null, null], ["ctx", "keep", 3, 3], ["del", "last", 4, null], ["note", "No newline at end of file", null, null],
    ["add", "last", null, 4], ["hunk", "@@ -20,0 +20,1 @@", null, null], ["add", "added", null, 20]]]]);
});
