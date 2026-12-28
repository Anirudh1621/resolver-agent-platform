export interface DiffLine {
  kind: "add" | "del" | "ctx" | "hunk" | "note";
  text: string;
  oldNo?: number;
  newNo?: number;
}

export interface FileDiffData {
  path: string;
  lines: DiffLine[];
  added: number;
  removed: number;
}

/** Parses a unified diff (git or difflib style) into files with numbered lines.
 *
 * Each hunk heading says how many old and new lines follow ("@@ -1,2 +1,2 @@"; a missing count means 1). A row that
 * is completely empty is a blank context line only while the hunk still expects lines on both sides (some tools drop
 * the leading space of a blank line). Otherwise it is a separator between files or the empty piece after the last line
 * break, and it is not shown. A blank context line that keeps its leading space is always shown. */
export function parseUnifiedDiff(diff: string): FileDiffData[] {
  const files: FileDiffData[] = [];
  let file: FileDiffData | null = null;
  let oldNo = 0;
  let newNo = 0;
  let oldLeft = 0;
  let newLeft = 0;
  const rows = diff.split("\n");
  // A removed line "-- x" and an added line "++ x" look like a heading. A real heading is always these three lines, and
  // it never stands where the current hunk still expects lines.
  const isHeading = (i: number) => !!rows[i]?.startsWith("--- ") && !!rows[i + 1]?.startsWith("+++ ") && !!rows[i + 2]?.startsWith("@@ ");
  let newPath = false;
  for (const [i, raw] of rows.entries()) {
    if (newPath) {
      newPath = false;
      const p = raw.slice(4).replace(/^b\//, "").trim();
      if (file && p !== "/dev/null") file.path = p;
      continue;
    }
    if (oldLeft <= 0 && newLeft <= 0 && raw.startsWith("diff --git")) continue;
    if (oldLeft <= 0 && newLeft <= 0 && isHeading(i)) {
      file = { path: raw.slice(4).replace(/^a\//, "").trim(), lines: [], added: 0, removed: 0 };
      files.push(file);
      newPath = true;
      continue;
    }
    if (raw === "" && !(oldLeft > 0 && newLeft > 0)) continue;
    if (!file) {
      file = { path: "changes", lines: [], added: 0, removed: 0 };
      files.push(file);
    }
    const hunk = /^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@(.*)/.exec(raw);
    if (hunk) {
      oldNo = Number(hunk[1]);
      newNo = Number(hunk[3]);
      oldLeft = hunk[2] === undefined ? 1 : Number(hunk[2]);
      newLeft = hunk[4] === undefined ? 1 : Number(hunk[4]);
      file.lines.push({ kind: "hunk", text: raw });
    } else if (raw.startsWith("+")) {
      file.lines.push({ kind: "add", text: raw.slice(1), newNo: newNo++ });
      file.added++;
      newLeft--;
    } else if (raw.startsWith("-")) {
      file.lines.push({ kind: "del", text: raw.slice(1), oldNo: oldNo++ });
      file.removed++;
      oldLeft--;
    } else if (raw.startsWith(" ") || raw === "") {
      file.lines.push({ kind: "ctx", text: raw.slice(1), oldNo: oldNo++, newNo: newNo++ });
      oldLeft--;
      newLeft--;
    } else if (raw.startsWith("\\")) {
      file.lines.push({ kind: "note", text: raw.slice(1).trim() });
    }
  }
  return files.filter((f) => f.lines.length);
}
