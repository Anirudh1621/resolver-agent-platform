import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Activity, AlertTriangle, Ban, CheckCircle2, FlaskRound, LockKeyhole, FlaskConical, GitBranch, GitMerge, GitPullRequest, GitPullRequestClosed, Microscope, RotateCw, ShieldCheck, Target, XCircle } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { ApprovalCard } from "@/components/ApprovalCard";
import { CodeBlock } from "@/components/Code";
import { DiffViewer } from "@/components/DiffViewer";
import { Markdown } from "@/components/Markdown";
import { Segmented } from "@/components/ui/controls";
import { Button } from "@/components/ui/button";
import { Badge, Card, EmptyState, SectionLabel, type Tone } from "@/components/ui/primitives";
import { api } from "@/lib/api";
import { relativeTime } from "@/lib/format";
import { useSession } from "@/lib/session";
import type { CaseDetail, FixAttempt, PullRequest, Verification } from "@/lib/types";
import { cn } from "@/lib/utils";

const TEST_TONE: Record<string, Tone> = { passed: "success", failed: "danger", error: "danger", not_run: "neutral" };

export function testSummary(output: string) {
  const line = output.split("\n").reverse().find((l) => /\b\d+ (passed|failed|error)/.test(l)) ?? "";
  const n = (k: string) => Number(new RegExp(`(\\d+) ${k}`).exec(line)?.[1] ?? 0);
  const failing = output.split("\n").filter((l) => l.startsWith("FAILED ") || l.startsWith("ERROR ")).map((l) => l.replace(/^(FAILED|ERROR) /, ""));
  return { passed: n("passed"), failed: n("failed"), errors: n("error"), line: line.replace(/=+/g, "").trim(), failing };
}

const REGRESSION: Record<string, { label: string; tone: Tone }> = {
  proven: { label: "Regression test proves the bug", tone: "success" },
  not_failing: { label: "Regression test does not fail on the original", tone: "danger" },
  invalid: { label: "Regression test proves nothing", tone: "danger" },
  missing: { label: "No regression test", tone: "danger" },
  not_run: { label: "Regression test not run", tone: "neutral" },
};
const OUTCOME: Record<string, { label: string; tone: Tone }> = {
  passed: { label: "Outcome verified", tone: "success" },
  failed: { label: "Outcome not verified", tone: "danger" },
  error: { label: "Verification could not run", tone: "danger" },
  unsupported: { label: "Verification unsupported", tone: "warning" },
  stale: { label: "Verification stale", tone: "warning" },
  not_run: { label: "Outcome not checked", tone: "neutral" },
};

const fmt = (v: unknown) => (typeof v === "number" ? v.toLocaleString("en-IN") : v === null || v === undefined ? "–" : String(v));

/** What the platform recorded about the outcome: coverage per pass, and examples of what is still different. */
function VerificationPanel({ v }: { v: Verification }) {
  const passes = v.coverage?.passes ?? [];
  const diffs = (v.mismatches ?? []).filter((m) => m.field);
  const changed = (v.mismatches ?? []).filter((m) => m.request);
  return (
    <div className="space-y-2 rounded-md border border-border bg-surface-2/40 p-2.5">
      <p className="text-[12px] text-fg-muted">
        Checked {v.complaint ? <>the reported request <code className="font-mono text-[11.5px]">{v.complaint.path}</code> </> : null}
        against an independent reference on a throwaway copy of the data ({v.verifier.replaceAll("_", " ")}, verification #{v.id}, {relativeTime(v.created_at)}).
      </p>
      {passes.length > 0 && (
        <div className="overflow-x-auto rounded focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent" tabIndex={0} role="region" aria-label={`Verification coverage for verification #${v.id}`}>
          <table className="w-full min-w-[340px] text-left text-[12px]">
            <caption className="sr-only">Verification coverage</caption>
            <thead className="text-fg-subtle"><tr><th className="py-1 pr-2 font-medium">Check</th><th className="py-1 pr-2 font-medium">Days</th>
              <th className="py-1 pr-2 font-medium">Day × portfolio</th><th className="py-1 font-medium">Differences</th></tr></thead>
            <tbody>
              {passes.map((p) => (
                <tr key={p.name} className="border-t border-border">
                  <td className="py-1 pr-2 text-fg">{p.name}</td>
                  <td className={cn("py-1 pr-2 tabular-nums", p.days_ok === p.days_total ? "text-success" : "text-danger")}>{p.days_ok}/{p.days_total}</td>
                  <td className={cn("py-1 pr-2 tabular-nums", p.combos_ok === p.combos_total ? "text-success" : "text-danger")}>{p.combos_ok}/{p.combos_total}</td>
                  <td className="py-1 tabular-nums">{p.mismatches}</td>
                </tr>
              ))}
              {v.coverage?.unrelated_requests !== undefined && (
                <tr className="border-t border-border">
                  <td className="py-1 pr-2 text-fg">Unrelated endpoints unchanged</td>
                  <td colSpan={2} className={cn("py-1 pr-2 tabular-nums", v.coverage.unrelated_changed ? "text-danger" : "text-success")}>
                    {(v.coverage.unrelated_requests ?? 0) - (v.coverage.unrelated_changed ?? 0)}/{v.coverage.unrelated_requests}</td>
                  <td className="py-1 tabular-nums">{v.coverage.unrelated_changed ?? 0}</td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      )}
      {diffs.length > 0 && (
        <div>
          <p className="mb-1 text-[11.5px] font-medium text-fg">Remaining differences (examples)</p>
          <ul className="space-y-0.5 font-mono text-[11.5px] text-fg-muted">
            {diffs.slice(0, 6).map((m, i) => (
              <li key={i}>{m.date} · {m.portfolio}{m.pass ? ` · ${m.pass}` : ""} · {m.field}:{" "}
                <span className="whitespace-nowrap">expected {fmt(m.expected)},</span>{" "}
                <span className="whitespace-nowrap">got <span className="text-danger">{fmt(m.actual)}</span></span></li>
            ))}
          </ul>
        </div>
      )}
      {changed.length > 0 && <p className="text-[12px] text-danger">Changed unrelated behaviour: {changed.map((m) => m.request).join(", ")}</p>}
      {v.status === "unsupported" && <p className="text-[12px] text-warning">{v.summary} A person must verify this outcome, so no repair request can be opened automatically.</p>}
      {v.status === "error" && <p className="text-[12px] text-danger">{v.summary}</p>}
    </div>
  );
}

const FAILURE: Record<string, string> = {
  test_authoring: "The agent's own new test could not run", assertion: "An assertion failed", existing_test: "An existing test failed",
  service_error: "The service raised an error", timeout: "The tests ran out of time", unknown: "The run failed",
};

/** Notes for the engineer who takes over. Nothing in here counts as verification. */
function Diagnostics({ a }: { a: FixAttempt }) {
  const d = a.diagnostic?.status ? a.diagnostic : null;
  return (
    <>
      {a.failure?.kind && <p className="text-[12px] text-fg-muted"><span className="font-medium text-fg">{FAILURE[a.failure.kind] ?? FAILURE.unknown}:</span> {a.failure.detail}</p>}
      {d && (
        <div className="rounded-md border border-warning/40 bg-warning/[0.06] px-2.5 py-2 text-[12px]" role="note" aria-label="Diagnostic, not verified">
          <p className="flex items-center gap-1.5 font-medium text-fg"><Microscope className="size-3.5 text-warning" />
            {d.status === "matches" ? "Promising but unverified: this code matches the reference" : d.status === "differs" ? "Unverified: this code still differs from the reference" : "Unverified: the comparison could not run"}</p>
          {d.summary && <p className="mt-0.5 text-fg-muted">{d.summary}</p>}
          <p className="mt-0.5 text-fg-subtle">For the engineer who takes over. The attempt never passed all required checks, so it was not submitted.</p>
        </div>
      )}
      {!!a.corrections?.length && (
        <details className="text-[12px]">
          <summary className="cursor-pointer text-fg-muted hover:text-fg"><FlaskRound className="mr-1 inline size-3.5" />The agent corrected its own test {a.corrections.length === 1 ? "once" : `${a.corrections.length} times`} (the service code did not change)</summary>
          {a.corrections.map((c, i) => (
            <div key={i} className="mt-2 space-y-1.5">
              <p className="text-fg-muted">{c.path}: {c.reason}</p>
              <CodeBlock code={c.before} language="python" title="Before" maxHeight={180} />
              <CodeBlock code={c.after} language="python" title="After" maxHeight={180} />
            </div>
          ))}
        </details>
      )}
    </>
  );
}

/** The three independent pieces of evidence a repair request needs, and the platform's verdict. */
function Evidence({ a }: { a: FixAttempt }) {
  const reg = REGRESSION[a.regression?.status ?? "not_run"] ?? REGRESSION.not_run;
  const outcomeKey = a.gate?.verification === "stale" ? "stale" : a.verification?.status ?? "not_run";
  const outcome = OUTCOME[outcomeKey] ?? OUTCOME.not_run;
  return (
    <div className="space-y-2">
      <div className="flex flex-wrap items-center gap-1.5" aria-label="Evidence for this attempt">
        <Badge tone={TEST_TONE[a.test_status]} dot><FlaskConical className="size-3" /> Tests {a.test_status === "passed" ? "passed" : a.test_status.replace("_", " ")}</Badge>
        <Badge tone={reg.tone} dot>{reg.label}</Badge>
        <Badge tone={outcome.tone} dot><Target className="size-3" /> {outcome.label}</Badge>
      </div>
      {a.verification && <VerificationPanel v={a.verification} />}
      {a.gate && (a.gate.ok
        ? <p className="flex items-center gap-1.5 text-[12px] text-success"><ShieldCheck className="size-3.5" /> All checks hold for this exact code and data: a repair request may be opened for human review.</p>
        : a.test_status !== "not_run" && (
          <p className="flex items-start gap-1.5 text-[12px] text-fg-muted"><Ban className="mt-0.5 size-3.5 shrink-0 text-danger" />
            <span><span className="font-medium text-fg">Repair request blocked:</span> {a.gate.reason}</span></p>
        ))}
      {a.regression?.detail && a.regression.status !== "not_run" && <p className="text-[11.5px] text-fg-subtle">Regression test: {a.regression.detail}</p>}
    </div>
  );
}

// "closed" = the case was closed while the pull request was still open (never merged).
const PR_TONE: Record<string, "violet" | "danger" | "success" | "neutral"> = { merged: "violet", rejected: "danger", open: "success", closed: "neutral", reverted: "neutral" };
const PR_TONE_CLASS: Record<string, string> = { merged: "text-violet", rejected: "text-danger", open: "text-success", closed: "text-fg-subtle", reverted: "text-fg-subtle" };

function Attempt({ a, isLatest, baseNo }: { a: FixAttempt; isLatest: boolean; baseNo?: number }) {
  const [view, setView] = useState<"diff" | "tests">("diff");
  const t = testSummary(a.test_output || "");
  return (
    <Card className={cn("overflow-hidden", isLatest && "border-border-strong")}>
      <div className="flex flex-wrap items-center gap-2 border-b border-border px-3.5 py-2.5">
        <GitBranch className="size-4 text-fg-subtle" />
        <span className="text-[13px] font-semibold">Attempt {a.attempt_no}</span>
        {a.gate?.ok && <Badge tone="success" dot>Verified</Badge>}
        {a.base_attempt_id && <Badge>builds on attempt {baseNo ?? "?"}</Badge>}
        <span className="ml-auto text-[11.5px] text-fg-subtle">{relativeTime(a.created_at)} · isolated workspace</span>
      </div>
      <div className="space-y-2 px-3.5 py-3 text-[12.5px]">
        {a.staff_only ? (
          <p className="text-fg-muted" data-testid="attempt-status">{a.status_text}</p>
        ) : (<>
          <p><span className="font-medium text-fg">Hypothesis:</span> <span className="text-fg-muted">{a.hypothesis}</span></p>
          <p><span className="font-medium text-fg">Root cause:</span> <span className="text-fg-muted">{a.root_cause}</span></p>
        </>)}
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
        <Evidence a={a} />
        <Diagnostics a={a} />
      </div>
      {!a.staff_only && <div className="border-t border-border px-3.5 py-3">
        <Segmented value={view} onChange={setView} className="mb-2.5" options={[
          { value: "diff", label: `Diff · ${a.changed_files.length} file${a.changed_files.length === 1 ? "" : "s"}` },
          { value: "tests", label: "Test log" },
        ]} />
        {view === "diff" ? <DiffViewer diff={a.diff} />
          : a.test_output ? <CodeBlock code={a.test_output} language="bash" title="pytest output" maxHeight={380} />
            : <p className="text-[12.5px] text-fg-subtle">Tests have not run for this attempt.</p>}
      </div>}
    </Card>
  );
}

const LIVE: Record<string, { label: string; tone: Tone }> = {
  pending: { label: "Not checked yet", tone: "warning" },
  running: { label: "Checking", tone: "warning" },
  passed: { label: "Passed", tone: "success" },
  failed: { label: "Failed", tone: "danger" },
  error: { label: "No result yet", tone: "danger" },
  unsupported: { label: "Needs a person", tone: "warning" },
};

/** After a merge: does the live service give the right numbers? Only a passed check asks the requester to confirm. */
function LiveCheck({ pr, detail, latest }: { pr: PullRequest; detail: CaseDetail; latest: boolean }) {
  const { can } = useSession();
  const qc = useQueryClient();
  const again = useMutation({
    mutationFn: () => api.checkLive(detail.case.id),
    onSuccess: (r) => {
      if (r.status === "passed") toast.success("The live check passed", { description: r.case_status === "awaiting_validation" ? "The requester can confirm now." : undefined });
      else toast.warning(r.status === "failed" ? "The live check failed" : "The live check has no result", { description: r.summary });
    },
    onError: (e: Error) => toast.error("Could not run the live check", { description: e.message }),
    onSettled: () => { qc.invalidateQueries({ queryKey: ["case", detail.case.id] }); qc.invalidateQueries({ queryKey: ["cases"] }); },
  });
  const live = pr.live_check ?? {};
  const status = live.status;
  const finished = ["resolved", "closed", "duplicate"].includes(detail.case.status);
  if (!status && (finished || detail.case.status === "awaiting_validation")) return null; // merged by an older version, already settled
  const shown = LIVE[status ?? "pending"] ?? LIVE.pending;
  const mayRun = latest && !finished && can("approve:pr_merge") && !["passed", "running", "unsupported"].includes(status ?? "");
  return (
    <div className="rounded-md border border-border bg-surface-2/40 p-2.5 text-[12.5px]" role="group" aria-label={`Live check of PR-${pr.id}`}>
      <div className="flex flex-wrap items-center gap-2">
        <Activity className="size-3.5 text-fg-subtle" />
        <span className="font-medium text-fg">Live check after the deployment</span>
        <Badge tone={shown.tone} dot>{shown.label}</Badge>
        {status && live.at && <span className="text-[11.5px] text-fg-subtle">{relativeTime(live.at)}</span>}
        {mayRun && <Button size="sm" variant="secondary" className="ml-auto" loading={again.isPending} onClick={() => again.mutate()}><RotateCw /> Check again</Button>}
      </div>
      {live.summary && <p className="mt-1.5 text-fg-muted">{live.summary}</p>}
      {latest && !finished && status !== "passed" && <p className="mt-1 text-fg-subtle">The requester is asked to confirm only after this check has passed.</p>}
    </div>
  );
}

/** The deployment stopped half-way and production has content the platform does not know. Nothing else is deployed until an engineer has put it right. */
function Recovery({ pr, detail }: { pr: PullRequest; detail: CaseDetail }) {
  const { can } = useSession();
  const qc = useQueryClient();
  const again = useMutation({
    mutationFn: () => api.checkLive(detail.case.id),
    onSuccess: (r) => {
      if (r.status === "recovery_required") toast.warning("Production is not one complete version yet", { description: r.summary });
      else toast.success(r.status === "recovered" ? "Production is one complete version again" : "The repair is completely installed", { description: r.summary });
    },
    onError: (e: Error) => toast.error("Could not check production", { description: e.message }),
    onSettled: () => { qc.invalidateQueries({ queryKey: ["case", detail.case.id] }); qc.invalidateQueries({ queryKey: ["cases"] }); },
  });
  return (
    <div className="rounded-md border border-danger/40 bg-danger/[0.06] p-2.5 text-[12.5px]" role="group" aria-label={`Recovery after the deployment of PR-${pr.id}`}>
      <div className="flex flex-wrap items-center gap-2">
        <AlertTriangle className="size-3.5 text-danger" />
        <span className="font-medium text-fg">Production needs recovery</span>
        {can("approve:pr_merge") && <Button size="sm" variant="secondary" className="ml-auto" loading={again.isPending} onClick={() => again.mutate()}><RotateCw /> Check production again</Button>}
      </div>
      <p className="mt-1.5 text-fg-muted">The deployment was cut off, and the platform could not safely put production right by itself. No other repair can be prepared or deployed until this is settled.</p>
      <ul className="mt-1.5 space-y-0.5">{pr.recovery!.detail.split("; ").map((line) => <li key={line} className="break-words text-fg">{line}</li>)}</ul>
      {can("approve:pr_merge") && <p className="mt-1.5 text-fg-muted">Put in all files of the new version, or take all of them out, then check again.</p>}
    </div>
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
        description="When a case is a code defect, Resolver reproduces it, writes a fix and a regression test in an isolated copy of the service, runs the suite, verifies the outcome against an independent reference, and only then opens a pull request for human review. Configuration and product requests never change code." />
    );
  }
  return (
    <div className="space-y-5 p-4">
      {origin && !origin.staff_only && (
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
                  {detail.attempts.length} attempt{detail.attempts.length > 1 ? "s" : ""} in total · {detail.attempts.filter((a) => a.test_status === "passed").length} passed the full test suite · {detail.attempts.filter((a) => a.verification?.status === "passed").length} outcome verified</p>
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
                {p.recovery && <Recovery pr={p} detail={detail} />}
                {p.status === "merged" && <LiveCheck pr={p} detail={detail} latest={p.id === Math.max(...detail.pull_requests.filter((x) => x.status === "merged").map((x) => x.id))} />}
                {p.status === "reverted" && (
                  <p className="rounded-md bg-surface-2 px-3 py-2 text-[12.5px]" data-testid="pr-reverted">
                    This repair was deployed, and a reset of the sample service removed it from production
                    {p.live_check.reverted_at ? ` ${relativeTime(p.live_check.reverted_at)}` : ""}. It is not installed now, so it cannot be confirmed.
                  </p>
                )}
                <Markdown>{p.description}</Markdown>
                {p.review_comment && (
                  <p className="rounded-md bg-surface-2 px-3 py-2 text-[12.5px]"><b className="font-medium">{userName(p.reviewer_id)}</b>: {p.review_comment}</p>
                )}
                {!p.staff_only && <DiffViewer diff={p.diff} />}
                {ap && <ApprovalCard approval={ap} compact />}
              </div>
            </Card>
          </section>
        );
      })}

      {!!detail.blocked_edits?.length && (
        <section>
          <SectionLabel>Refused edits · {detail.blocked_edits.length}</SectionLabel>
          <ul className="space-y-1.5">
            {detail.blocked_edits.map((b, i) => (
              <li key={i} className="flex items-start gap-2 rounded-md border border-border px-3 py-2 text-[12.5px]">
                <LockKeyhole className="mt-0.5 size-3.5 shrink-0 text-danger" />
                <span className="min-w-0 flex-1 text-fg-muted"><span className="break-all font-mono text-[11.5px] text-fg">{b.path}</span> {b.reason}</span>
                <span className="shrink-0 text-[11.5px] text-fg-subtle">{relativeTime(b.at)}</span>
              </li>
            ))}
          </ul>
          <p className="mt-1.5 text-[11.5px] text-fg-subtle">The agent tried to change a protected file. The platform refused and nothing was changed.</p>
        </section>
      )}

      <section>
        <SectionLabel>Fix attempts · newest first</SectionLabel>
        <div className="space-y-3">{attempts.map((a, i) => <Attempt key={a.id} a={a} isLatest={i === 0}
          baseNo={attempts.find((x) => x.id === a.base_attempt_id)?.attempt_no} />)}</div>
      </section>
    </div>
  );
}
