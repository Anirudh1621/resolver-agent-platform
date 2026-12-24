import { CheckCircle2, FlaskConical, GitBranch, GitMerge, GitPullRequest, GitPullRequestClosed, Microscope, XCircle } from "lucide-react";
import { useState } from "react";
import { ApprovalCard } from "@/components/ApprovalCard";
import { CodeBlock } from "@/components/Code";
import { DiffViewer } from "@/components/DiffViewer";
import { Markdown } from "@/components/Markdown";
import { Segmented } from "@/components/ui/controls";
import { Badge, Card, EmptyState, SectionLabel, type Tone } from "@/components/ui/primitives";
import { relativeTime } from "@/lib/format";
import { useSession } from "@/lib/session";
import type { CaseDetail, FixAttempt } from "@/lib/types";
import { cn } from "@/lib/utils";

const TEST_TONE: Record<string, Tone> = { passed: "success", failed: "danger", error: "danger", not_run: "neutral" };

export function testSummary(output: string) {
  const line = output.split("\n").reverse().find((l) => /\b\d+ (passed|failed|error)/.test(l)) ?? "";
  const n = (k: string) => Number(new RegExp(`(\\d+) ${k}`).exec(line)?.[1] ?? 0);
  const failing = output.split("\n").filter((l) => l.startsWith("FAILED ") || l.startsWith("ERROR ")).map((l) => l.replace(/^(FAILED|ERROR) /, ""));
  return { passed: n("passed"), failed: n("failed"), errors: n("error"), line: line.replace(/=+/g, "").trim(), failing };
}

// "closed" = the case was closed while the pull request was still open (never merged).
const PR_TONE: Record<string, "violet" | "danger" | "success" | "neutral"> = { merged: "violet", rejected: "danger", open: "success", closed: "neutral" };
const PR_TONE_CLASS: Record<string, string> = { merged: "text-violet", rejected: "text-danger", open: "text-success", closed: "text-fg-subtle" };

function Attempt({ a, isLatest, baseNo }: { a: FixAttempt; isLatest: boolean; baseNo?: number }) {
  const [view, setView] = useState<"diff" | "tests">("diff");
  const t = testSummary(a.test_output || "");
  return (
    <Card className={cn("overflow-hidden", isLatest && "border-border-strong")}>
      <div className="flex flex-wrap items-center gap-2 border-b border-border px-3.5 py-2.5">
        <GitBranch className="size-4 text-fg-subtle" />
        <span className="text-[13px] font-semibold">Attempt {a.attempt_no}</span>
        <Badge tone={TEST_TONE[a.test_status]} dot>Tests {a.test_status.replace("_", " ")}</Badge>
        {a.base_attempt_id && <Badge>builds on attempt {baseNo ?? "?"}</Badge>}
        <span className="ml-auto text-[11.5px] text-fg-subtle">{relativeTime(a.created_at)} · isolated workspace</span>
      </div>
      <div className="space-y-2 px-3.5 py-3 text-[12.5px]">
        <p><span className="font-medium text-fg">Hypothesis:</span> <span className="text-fg-muted">{a.hypothesis}</span></p>
        <p><span className="font-medium text-fg">Root cause:</span> <span className="text-fg-muted">{a.root_cause}</span></p>
        {a.test_status !== "not_run" && (
          <div className="flex flex-wrap items-center gap-3 rounded-md border border-border bg-surface-2/50 px-2.5 py-1.5">
            <FlaskConical className="size-3.5 text-fg-subtle" />
            <span className="flex items-center gap-1 text-success"><CheckCircle2 className="size-3.5" />{t.passed} passed</span>
            <span className={cn("flex items-center gap-1", t.failed + t.errors ? "text-danger" : "text-fg-subtle")}>
              <XCircle className="size-3.5" />{t.failed + t.errors} failed
            </span>
            {t.failing.slice(0, 3).map((f) => <span key={f} className="truncate font-mono text-[11px] text-danger">{f}</span>)}
          </div>
        )}
      </div>
      <div className="border-t border-border px-3.5 py-3">
        <Segmented value={view} onChange={setView} className="mb-2.5" options={[
          { value: "diff", label: `Diff · ${a.changed_files.length} file${a.changed_files.length === 1 ? "" : "s"}` },
          { value: "tests", label: "Test log" },
        ]} />
        {view === "diff" ? <DiffViewer diff={a.diff} />
          : a.test_output ? <CodeBlock code={a.test_output} language="bash" title="pytest output" maxHeight={380} />
            : <p className="text-[12.5px] text-fg-subtle">Tests have not run for this attempt.</p>}
      </div>
    </Card>
  );
}

export function FixTab({ detail }: { detail: CaseDetail }) {
  const { userName } = useSession();
  const attempts = [...detail.attempts].reverse();
  // The root cause worth showing is the one behind the pull request (or the best tested attempt), not merely the newest note.
  const prAttempt = [...detail.pull_requests].reverse().map((p) => detail.attempts.find((a) => a.id === p.attempt_id)).find(Boolean);
  const latest = prAttempt ?? attempts.find((a) => a.test_status === "passed") ?? attempts[0];
  // Attempts can build on each other (base_attempt_id). The original diagnosis sits at the start of the chain;
  // later attempts usually record only what they corrected.
  const chain: FixAttempt[] = [];
  for (let cur: FixAttempt | undefined = latest; cur && !chain.includes(cur);
    cur = cur.base_attempt_id ? detail.attempts.find((x) => x.id === cur!.base_attempt_id) : undefined) chain.unshift(cur);
  const origin = chain[0];
  const refinements = chain.slice(1).filter((x) => x.root_cause.trim() && x.root_cause !== origin?.root_cause);
  if (!detail.attempts.length && !detail.pull_requests.length) {
    return (
      <EmptyState className="py-16" icon={<GitPullRequest />} title="No code changes"
        description="When a case is a code defect, Resolver reproduces it, writes a fix and a regression test in an isolated copy of the service, runs the suite and opens a pull request. Configuration and product requests never change code." />
    );
  }
  return (
    <div className="space-y-5 p-4">
      {origin && (
        <section>
          <SectionLabel>Root cause analysis</SectionLabel>
          <Card className="p-3.5">
            <div className="flex items-start gap-2.5">
              <Microscope className="mt-0.5 size-4 shrink-0 text-violet" />
              <div className="text-[13px] leading-relaxed">
                <p className="text-fg">{origin.root_cause}</p>
                {refinements.map((r) => (
                  <p key={r.id} className="mt-1.5 text-[12.5px] text-fg-muted"><span className="font-medium text-fg">Attempt {r.attempt_no} corrected:</span> {r.root_cause}</p>
                ))}
                <p className="mt-1.5 text-[12.5px] text-fg-subtle">
                  {chain.length > 1 ? `Attempts ${chain.map((x) => x.attempt_no).join(" → ")} build on each other` : `Attempt ${origin.attempt_no}`} ·{" "}
                  {detail.attempts.length} attempt{detail.attempts.length > 1 ? "s" : ""} in total · {detail.attempts.filter((a) => a.test_status === "passed").length} passed the full test suite</p>
              </div>
            </div>
          </Card>
        </section>
      )}

      {detail.pull_requests.map((p) => {
        const ap = detail.approvals.find((x) => x.subject_ref === `PR-${p.id}`);
        const Icon = p.status === "merged" ? GitMerge : p.status === "open" ? GitPullRequest : GitPullRequestClosed;
        return (
          <section key={p.id}>
            <SectionLabel>Pull request</SectionLabel>
            <Card className="overflow-hidden">
              <div className="border-b border-border px-3.5 py-3">
                <div className="flex items-start gap-2">
                  <Icon className={cn("mt-0.5 size-4 shrink-0", PR_TONE_CLASS[p.status] ?? "text-fg-subtle")} />
                  <span className="min-w-0 text-[13.5px] font-semibold leading-snug">PR-{p.id} {p.title}</span>
                </div>
                <div className="mt-2 flex flex-wrap items-center gap-2 pl-6">
                  <Badge tone={PR_TONE[p.status] ?? "neutral"} dot className="capitalize">{p.status}</Badge>
                  <span className="text-[11.5px] text-fg-subtle">from attempt {detail.attempts.find((a) => a.id === p.attempt_id)?.attempt_no ?? "?"} · opened {relativeTime(p.created_at)} by Resolver</span>
                </div>
              </div>
              <div className="space-y-3 p-3.5">
                <Markdown>{p.description}</Markdown>
                {p.review_comment && (
                  <p className="rounded-md bg-surface-2 px-3 py-2 text-[12.5px]"><b className="font-medium">{userName(p.reviewer_id)}</b>: {p.review_comment}</p>
                )}
                <DiffViewer diff={p.diff} />
                {ap && <ApprovalCard approval={ap} compact />}
              </div>
            </Card>
          </section>
        );
      })}

      <section>
        <SectionLabel>Fix attempts · newest first</SectionLabel>
        <div className="space-y-3">{attempts.map((a, i) => <Attempt key={a.id} a={a} isLatest={i === 0}
          baseNo={attempts.find((x) => x.id === a.base_attempt_id)?.attempt_no} />)}</div>
      </section>
    </div>
  );
}
