import hljs from "highlight.js/lib/core";
import bash from "highlight.js/lib/languages/bash";
import diffLang from "highlight.js/lib/languages/diff";
import javascript from "highlight.js/lib/languages/javascript";
import json from "highlight.js/lib/languages/json";
import markdown from "highlight.js/lib/languages/markdown";
import python from "highlight.js/lib/languages/python";
import sql from "highlight.js/lib/languages/sql";
import typescript from "highlight.js/lib/languages/typescript";
import yaml from "highlight.js/lib/languages/yaml";
import { Check, Copy, FileCode2 } from "lucide-react";
import { useMemo, useState } from "react";
import { toast } from "sonner";
import { cn } from "@/lib/utils";

for (const [name, lang] of Object.entries({ bash, diff: diffLang, javascript, json, markdown, python, sql, typescript, yaml })) {
  hljs.registerLanguage(name, lang);
}
hljs.registerAliases(["py"], { languageName: "python" });
hljs.registerAliases(["sh", "shell", "console"], { languageName: "bash" });
hljs.registerAliases(["js", "jsx"], { languageName: "javascript" });
hljs.registerAliases(["ts", "tsx"], { languageName: "typescript" });

export function highlight(code: string, language?: string): string {
  try {
    if (language && hljs.getLanguage(language)) return hljs.highlight(code, { language }).value;
  } catch {
    /* fall through */
  }
  return escapeHtml(code);
}

export const escapeHtml = (s: string) =>
  s.replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]!);

export function languageFor(path?: string) {
  const ext = path?.split(".").pop()?.toLowerCase();
  return ({ py: "python", sql: "sql", json: "json", md: "markdown", ts: "typescript", tsx: "typescript", js: "javascript",
    yml: "yaml", yaml: "yaml", sh: "bash" } as Record<string, string>)[ext ?? ""];
}

export function CopyButton({ text, className, label = "Copy" }: { text: string; className?: string; label?: string }) {
  const [done, setDone] = useState(false);
  return (
    <button
      type="button"
      aria-label={label}
      className={cn("inline-flex items-center gap-1 rounded-md px-1.5 py-1 text-[11.5px] text-fg-subtle transition-colors hover:bg-surface-3 hover:text-fg", className)}
      onClick={() => {
        navigator.clipboard.writeText(text).then(() => {
          setDone(true);
          setTimeout(() => setDone(false), 1400);
        }, () => toast.error("Clipboard is not available in this browser context"));
      }}
    >
      {done ? <Check className="size-3.5 text-success" /> : <Copy className="size-3.5" />}
      {done ? "Copied" : label}
    </button>
  );
}

export function CodeBlock({ code, language, title, className, maxHeight = 420, wrap }:
  { code: string; language?: string; title?: string; className?: string; maxHeight?: number; wrap?: boolean }) {
  const html = useMemo(() => highlight(code.replace(/\n$/, ""), language), [code, language]);
  return (
    <div className={cn("group overflow-hidden rounded-lg border border-border bg-bg-subtle", className)}>
      <div className="flex h-8 items-center justify-between border-b border-border bg-surface-2/60 pl-3 pr-1">
        <span className="flex items-center gap-1.5 truncate font-mono text-[11.5px] text-fg-subtle">
          <FileCode2 className="size-3.5" />
          {title || language || "text"}
        </span>
        <CopyButton text={code} />
      </div>
      <pre className={cn("overflow-auto p-3 font-mono text-[12.5px] leading-[1.6]", wrap ? "whitespace-pre-wrap break-words" : "")} style={{ maxHeight }}>
        <code className="hljs" dangerouslySetInnerHTML={{ __html: html }} />
      </pre>
    </div>
  );
}
