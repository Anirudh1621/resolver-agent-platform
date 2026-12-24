import { ChevronDown, FileDiff } from "lucide-react";
import { useMemo, useState } from "react";
import { CopyButton, escapeHtml, highlight, languageFor } from "@/components/Code";
import { cn } from "@/lib/utils";

interface Line {
  kind: "add" | "del" | "ctx" | "hunk";
  text: string;
  oldNo?: number;
  newNo?: number;
}

interface FileDiffData {
  path: string;
  lines: Line[];
  added: number;
  removed: number;
}

/** Parses a unified diff (git or difflib style) into files with numbered lines. */
export function parseUnifiedDiff(diff: string): FileDiffData[] {
  const files: FileDiffData[] = [];
  let file: FileDiffData | null = null;
  let oldNo = 0;
  let newNo = 0;
  for (const raw of diff.split("\n")) {
    if (raw.startsWith("diff --git")) continue;
    if (raw.startsWith("--- ")) {
      file = { path: raw.slice(4).replace(/^a\//, "").trim(), lines: [], added: 0, removed: 0 };
      files.push(file);
      continue;
    }
    if (raw.startsWith("+++ ")) {
      const p = raw.slice(4).replace(/^b\//, "").trim();
      if (file && p !== "/dev/null") file.path = p;
      continue;
    }
    if (!file) {
      file = { path: "changes", lines: [], added: 0, removed: 0 };
      files.push(file);
    }
    const hunk = /^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@(.*)/.exec(raw);
    if (hunk) {
      oldNo = Number(hunk[1]);
      newNo = Number(hunk[2]);
      file.lines.push({ kind: "hunk", text: raw });
    } else if (raw.startsWith("+")) {
      file.lines.push({ kind: "add", text: raw.slice(1), newNo: newNo++ });
      file.added++;
    } else if (raw.startsWith("-")) {
      file.lines.push({ kind: "del", text: raw.slice(1), oldNo: oldNo++ });
      file.removed++;
    } else if (raw.startsWith(" ") || (raw === "" && file.lines.length)) {
      file.lines.push({ kind: "ctx", text: raw.slice(1), oldNo: oldNo++, newNo: newNo++ });
    }
  }
  return files.filter((f) => f.lines.length);
}

const rowTone = {
  add: "bg-success/10",
  del: "bg-danger/10",
  ctx: "",
  hunk: "bg-accent/8 text-fg-subtle",
};

function FileBlock({ file, defaultOpen }: { file: FileDiffData; defaultOpen: boolean }) {
  const [open, setOpen] = useState(defaultOpen);
  const lang = languageFor(file.path);
  return (
    <div className="overflow-hidden rounded-lg border border-border bg-bg-subtle">
      <button type="button" onClick={() => setOpen(!open)}
        className="flex h-9 w-full items-center gap-2 border-b border-border bg-surface-2/60 px-3 text-left hover:bg-surface-2">
        <ChevronDown className={cn("size-3.5 text-fg-subtle transition-transform", !open && "-rotate-90")} />
        <FileDiff className="size-3.5 text-fg-subtle" />
        <span className="min-w-0 flex-1 truncate font-mono text-[12px] text-fg">{file.path}</span>
        <span className="font-mono text-[11.5px] text-success">+{file.added}</span>
        <span className="font-mono text-[11.5px] text-danger">-{file.removed}</span>
      </button>
      {open && (
        <div className="max-h-[480px] overflow-auto" tabIndex={0} role="region" aria-label={`Diff of ${file.path}`}>
          <table className="w-full border-collapse font-mono text-[12px] leading-[1.55]">
            <tbody>
              {file.lines.map((l, i) => (
                <tr key={i} className={rowTone[l.kind]}>
                  {l.kind === "hunk" ? (
                    <td colSpan={4} className="px-3 py-1 text-[11.5px]">{l.text}</td>
                  ) : (
                    <>
                      <td className="w-10 select-none border-r border-border/60 pr-2 text-right align-top text-fg-subtle/70">{l.oldNo ?? ""}</td>
                      <td className="w-10 select-none border-r border-border/60 pr-2 text-right align-top text-fg-subtle/70">{l.newNo ?? ""}</td>
                      <td className={cn("w-5 select-none text-center align-top",
                        l.kind === "add" ? "text-success" : l.kind === "del" ? "text-danger" : "text-transparent")}>
                        {l.kind === "add" ? "+" : l.kind === "del" ? "−" : " "}
                      </td>
                      <td className="whitespace-pre pr-4 align-top">
                        <code className="hljs" dangerouslySetInnerHTML={{ __html: lang ? highlight(l.text, lang) : escapeHtml(l.text) }} />
                      </td>
                    </>
                  )}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

export function DiffViewer({ diff, className }: { diff: string; className?: string }) {
  const files = useMemo(() => parseUnifiedDiff(diff || ""), [diff]);
  if (!files.length) return <p className="text-[12.5px] text-fg-subtle">No changes recorded.</p>;
  const added = files.reduce((a, f) => a + f.added, 0);
  const removed = files.reduce((a, f) => a + f.removed, 0);
  return (
    <div className={cn("space-y-2", className)}>
      <div className="flex items-center justify-between text-[12px] text-fg-subtle">
        <span>
          {files.length} file{files.length > 1 ? "s" : ""} changed ·{" "}
          <span className="text-success">+{added}</span> <span className="text-danger">-{removed}</span>
        </span>
        <CopyButton text={diff} label="Copy diff" />
      </div>
      {files.map((f, i) => <FileBlock key={f.path + i} file={f} defaultOpen={files.length <= 3} />)}
    </div>
  );
}
