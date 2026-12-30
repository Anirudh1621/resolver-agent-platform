import { useQuery } from "@tanstack/react-query";
import {
  Bot, CheckCircle2, ChevronRight, Clock3, Coins, Cpu, Download, FileJson, FlaskConical, Gauge, GitMerge, ShieldCheck, Sparkles,
  TriangleAlert, Wrench, XCircle,
} from "lucide-react";
import { Fragment, useState } from "react";
import { Link } from "react-router";
import { BarsChart, CHART_COLORS, Donut, LatencyScatter, Legend, TrendChart } from "@/components/charts";
import { CodeBlock } from "@/components/Code";
import { PageHeader } from "@/components/layout/PageHeader";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger, Tooltip } from "@/components/ui/overlay";
import { Badge, Card, CardHeader, EmptyState, Meter, Skeleton, Stat } from "@/components/ui/primitives";
import { api, downloadText } from "@/lib/api";
import { CATEGORY_LABEL, compact, minutes, ms, pct, plural, usd } from "@/lib/format";
import { useDocumentTitle, usePublicMode } from "@/lib/hooks";
import type { Analytics as AnalyticsData, EvalResults } from "@/lib/types";
import { cn } from "@/lib/utils";
import { bucketLabel } from "./Overview";

const CATEGORY_COLOR: Record<string, string> = {
  bug: "var(--danger)", new_feature: "var(--chart-1)", enhancement: "var(--chart-2)", config_or_operational: "var(--chart-4)",
  duplicate: "var(--fg-subtle)", unclear: "var(--warning)",
};

function toCsv(rows: Record<string, unknown>[]) {
  if (!rows.length) return "";
  const cols = Object.keys(rows[0]);
  const esc = (v: unknown) => { const s = String(v ?? ""); return /[",\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s; };
  return [cols.join(","), ...rows.map((r) => cols.map((c) => esc(r[c])).join(","))].join("\n");
}

function EvalReportDialog({ name, onClose }: { name: string | null; onClose: () => void }) {
  const report = useQuery({ queryKey: ["eval-report", name], queryFn: () => api.evalReport(name!), enabled: !!name });
  return (
    <Dialog open={!!name} onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="max-w-3xl" title={`Evaluation run ${name}`} description="The Markdown report written by evals/run_evals.py, committed under evals/results/.">
        {report.data ? <CodeBlock code={report.data} language="markdown" title={`${name}.md`} maxHeight={520} wrap /> : <Skeleton className="h-64" />}
      </DialogContent>
    </Dialog>
  );
}

function Evaluations({ data }: { data?: EvalResults }) {
  const [open, setOpen] = useState<string | null>(null);
  const [report, setReport] = useState<string | null>(null);
  if (!data) return <Skeleton className="h-64 rounded-lg" />;
  const s = data.summary;
  const latest = data.runs[0];
  const scenarios = new Set(data.runs.flatMap((r) => r.cases.map((c) => c.case))).size;
  const runDate = (name: string) => {
    const m = /^(\d{4})(\d{2})(\d{2})-(\d{2})(\d{2})/.exec(name);
    return m ? new Date(`${m[1]}-${m[2]}-${m[3]}T${m[4]}:${m[5]}:00`).toLocaleString(undefined, { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" }) : name;
  };
  return (
    <Card>
      <CardHeader icon={<FlaskConical />} title="Scenario evaluations"
        description="Recorded end-to-end runs against the real model: each scenario drives a full conversation and checks the outcome." />
      {!data.runs.length ? (
        <EmptyState icon={<FlaskConical />} title="No recorded runs" description="Run python evals/run_evals.py to record one; results appear here." />
      ) : (
        <>
          <div className="grid grid-cols-2 gap-px border-y border-border bg-border sm:grid-cols-4">
            {[
              ["Latest run", latest ? `${latest.passed} / ${latest.total} passed` : "-", latest ? `${runDate(latest.name)} · ${latest.model ?? "model not recorded"}` : ""],
              ["All recorded runs", `${s.passed} / ${s.case_runs} passed`, `${s.runs} runs, newest first`],
              ["Scenarios covered", scenarios, "distinct scenarios across runs"],
              ["Classification accuracy", pct(s.classification_accuracy), `${s.classification_correct} of ${s.classification_graded} graded scenario runs`],
            ].map(([k, v, hint]) => (
              <div key={String(k)} className="bg-surface px-4 py-3">
                <p className="text-xs text-fg-subtle">{k}</p>
                <p className="mt-0.5 text-lg font-semibold tabular-nums">{v}</p>
                {hint && <p className="mt-0.5 truncate text-xs text-fg-subtle">{hint}</p>}
              </div>
            ))}
          </div>
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead className="text-left text-2xs uppercase tracking-[0.05em] text-fg-subtle">
                <tr className="border-b border-border">
                  <th className="px-4 py-2 font-medium">Run</th><th className="px-2 py-2 font-medium">Model</th>
                  <th className="px-2 py-2 font-medium">Scenarios</th><th className="px-2 py-2 font-medium">Result</th><th className="px-4 py-2" />
                </tr>
              </thead>
              <tbody>
                {data.runs.map((r) => (
                  <Fragment key={r.name}>
                    <tr className="cursor-pointer border-b border-border/70 hover:bg-surface-2/60" onClick={() => setOpen(open === r.name ? null : r.name)}>
                      <td className="px-4 py-2 font-mono text-xs">
                        <span className="flex items-center gap-1.5"><ChevronRight className={cn("size-3.5 text-fg-subtle transition-transform", open === r.name && "rotate-90")} />{r.name}</span>
                      </td>
                      <td className="px-2 py-2 text-fg-muted">{r.model ?? "-"}</td>
                      <td className="px-2 py-2 text-fg-muted">{r.cases.map((c) => c.case).join(", ")}</td>
                      <td className="px-2 py-2">
                        <Badge tone={r.passed === r.total ? "success" : r.passed ? "warning" : "danger"} dot>{r.passed}/{r.total} passed</Badge>
                      </td>
                      <td className="px-4 py-2 text-right">
                        <Button size="sm" variant="ghost" onClick={(e) => { e.stopPropagation(); setReport(r.name); }}>Report</Button>
                      </td>
                    </tr>
                    {open === r.name && (
                      <tr className="border-b border-border/70 bg-bg-subtle">
                        <td colSpan={5} className="px-4 py-3">
                          <table className="w-full text-xs">
                            <thead className="text-left text-fg-subtle"><tr>
                              <th className="py-1 pr-2 font-medium">Scenario</th><th className="py-1 pr-2 font-medium">Result</th><th className="py-1 pr-2 font-medium">Checks</th>
                              <th className="py-1 pr-2 font-medium">Category</th><th className="py-1 pr-2 font-medium">Final status</th>
                              <th className="py-1 pr-2 font-medium">Calls</th><th className="py-1 pr-2 font-medium">Time</th>
                            </tr></thead>
                            <tbody>
                              {r.cases.map((c) => (
                                <tr key={c.case} className="border-t border-border/60">
                                  <td className="py-1.5 pr-2 font-mono">{c.case}</td>
                                  <td className="py-1.5 pr-2">{c.result === "PASS" ? <CheckCircle2 className="size-4 text-success" /> : <XCircle className="size-4 text-danger" />}</td>
                                  <td className="py-1.5 pr-2 tabular-nums text-fg-muted">{c.checks}</td>
                                  <td className="py-1.5 pr-2">
                                    <span className={cn(c.category_correct === false && "text-danger")}>{CATEGORY_LABEL[c.category] ?? c.category}</span>
                                    {c.category_correct === false && <span className="text-fg-subtle"> (expected {c.expected_category?.join(" / ")})</span>}
                                  </td>
                                  <td className="py-1.5 pr-2 text-fg-muted">{c.status}</td>
                                  <td className="py-1.5 pr-2 tabular-nums text-fg-muted">{c.calls}</td>
                                  <td className="py-1.5 pr-2 tabular-nums text-fg-muted">{c.time}</td>
                                </tr>
                              ))}
                            </tbody>
                          </table>
                          {!!r.failed_checks.length && (
                            <ul className="mt-2 space-y-0.5 text-xs text-danger">{r.failed_checks.map((f) => <li key={f}>✗ {f}</li>)}</ul>
                          )}
                        </td>
                      </tr>
                    )}
                  </Fragment>
                ))}
              </tbody>
            </table>
          </div>
          <p className="px-4 py-3 text-xs text-fg-subtle">Free-tier model runs. Each run reflects the code at the time it was recorded, so early development runs predate later fixes. Failures are kept on purpose: several of them led to fixes listed in the decision log.</p>
        </>
      )}
      <EvalReportDialog name={report} onClose={() => setReport(null)} />
    </Card>
  );
}

function ToolsTable({ tools }: { tools: AnalyticsData["tools"] }) {
  const max = Math.max(1, ...tools.map((t) => t.calls));
  return (
    <div className="max-h-[360px] overflow-y-auto" tabIndex={0} role="region" aria-label="Tool usage table">
      <table className="w-full text-sm">
        <thead className="sticky top-0 bg-surface text-left text-2xs uppercase tracking-[0.05em] text-fg-subtle">
          <tr className="border-b border-border"><th className="px-4 py-2 font-medium">Tool</th><th className="px-2 py-2 font-medium">Calls</th>
            <th className="px-2 py-2 text-right font-medium">Errors</th><th className="px-2 py-2 text-right font-medium">Avg</th><th className="px-4 py-2 text-right font-medium">p95</th></tr>
        </thead>
        <tbody>
          {tools.map((t) => (
            <tr key={t.name} className="border-b border-border/60">
              <td className="px-4 py-1.5 font-mono text-xs">{t.name}</td>
              <td className="w-[34%] px-2 py-1.5">
                <div className="flex items-center gap-2"><Meter value={t.calls / max} className="flex-1" /><span className="w-7 text-right tabular-nums">{t.calls}</span></div>
              </td>
              <td className={cn("px-2 py-1.5 text-right tabular-nums", t.errors ? "text-danger" : "text-fg-subtle")}>{t.errors}</td>
              <td className="px-2 py-1.5 text-right tabular-nums text-fg-muted">{ms(t.avg_ms)}</td>
              <td className="px-4 py-1.5 text-right tabular-nums text-fg-muted">{ms(t.p95_ms)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/** A trend needs two periods; with one, say what was recorded instead of drawing a lone bar. */
function NoTrend({ bucket, what }: { bucket: string; what?: string }) {
  const publicMode = usePublicMode();
  return <EmptyState icon={<Gauge />} title={what ? "Not enough history for a trend" : "No activity yet"}
    description={what ? `So far, all in one ${bucket}: ${what}. The chart appears once there are two.` : publicMode ? "The AI agent is switched off on this public demo, so no new activity is recorded." : "This fills in as cases are raised and the agent works on them."} />;
}

export default function Analytics() {
  useDocumentTitle("Analytics");
  const a = useQuery({ queryKey: ["analytics"], queryFn: api.analytics });
  const evals = useQuery({ queryKey: ["evals"], queryFn: api.evals, staleTime: 5 * 60_000 });
  const d = a.data;

  const exportMenu = (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button size="sm" disabled={!d}><Download /> Export</Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent>
        <DropdownMenuItem onSelect={() => d && downloadText("resolver-analytics.json", JSON.stringify(d, null, 2), "application/json")}>
          <FileJson /> Full analytics (JSON)
        </DropdownMenuItem>
        <DropdownMenuItem onSelect={() => d && downloadText("resolver-timeseries.csv", toCsv(d.series as unknown as Record<string, unknown>[]), "text/csv")}>
          <Download /> Time series (CSV)
        </DropdownMenuItem>
        <DropdownMenuItem onSelect={() => d && downloadText("resolver-model-calls.csv", toCsv(d.llm.recent as unknown as Record<string, unknown>[]), "text/csv")}>
          <Download /> Recent model calls (CSV)
        </DropdownMenuItem>
        <DropdownMenuItem onSelect={() => d && downloadText("resolver-tools.csv", toCsv(d.tools as unknown as Record<string, unknown>[]), "text/csv")}>
          <Download /> Tool usage (CSV)
        </DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  );

  return (
    <>
      <PageHeader title="Analytics" actions={exportMenu} />
      <div className="flex-1 overflow-y-auto">
        <div className="mx-auto max-w-[1280px] space-y-5 px-4 py-6 md:px-6">
          <div>
            <h1 className="text-xl font-semibold tracking-[-0.02em]">Agent performance</h1>
            <p className="mt-1 text-sm text-fg-muted">Computed live from the audit log and model-call records of the cases you can see. Nothing here is sampled or estimated except cost.</p>
          </div>

          {!d ? (
            <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">{Array.from({ length: 8 }, (_, i) => <Skeleton key={i} className="h-[92px] rounded-lg" />)}</div>
          ) : !d.outcomes.total ? (
            <Card><EmptyState icon={<Gauge />} title="No data yet" description="Analytics fill in as cases are raised and the agent works on them." /></Card>
          ) : (
            <>
              <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
                <Stat label="Cases" value={d.outcomes.total} hint={`${d.outcomes.open} open · ${d.outcomes.resolved} resolved`} icon={<Bot />} />
                <Stat label="Resolved without escalation" value={pct(d.outcomes.autonomous_rate)} tone="success" icon={<Sparkles />}
                  hint={`${d.outcomes.autonomous} of ${d.outcomes.decided} decided cases`} />
                <Stat label="Escalation rate" value={pct(d.outcomes.escalation_rate)} tone="danger" icon={<TriangleAlert />} hint={`${d.outcomes.escalated} escalated`} />
                <Stat label="Median time to resolve" value={minutes(d.outcomes.resolution_minutes_median)} icon={<Clock3 />}
                  hint={`mean ${minutes(d.outcomes.resolution_minutes_avg)}`} />
                <Stat label="Model calls" value={compact(d.llm.calls)} icon={<Cpu />} hint={`${d.llm.failed} failed · ${compact(d.turns.count)} turns`} />
                <Stat label="Tokens" value={compact(d.llm.prompt_tokens + d.llm.completion_tokens)} icon={<Coins />}
                  hint={`${compact(d.llm.prompt_tokens)} in / ${compact(d.llm.completion_tokens)} out · ${usd(d.llm.cost_usd)}`} />
                <Stat label="Model latency p50 / p95" value={d.llm.calls ? ms(d.llm.latency_ms_p50) : "–"} icon={<Gauge />}
                  hint={d.llm.calls ? `p95 ${ms(d.llm.latency_ms_p95)} · avg ${ms(d.llm.latency_ms_avg)}` : "no model calls recorded yet"} />
                <Stat label="Avg steps per turn" value={d.turns.avg_steps.toFixed(1)} icon={<Wrench />}
                  hint={`${d.turns.budget_exhausted} hit the step budget`} />
              </div>

              <div className="grid gap-4 lg:grid-cols-3">
                <Card className="lg:col-span-2">
                  <CardHeader title="Case flow" description={`Per ${d.bucket}`} actions={<Legend items={[
                    { label: "Created", color: CHART_COLORS[0] }, { label: "Resolved", color: "var(--success)" }, { label: "Escalated", color: "var(--danger)" }]} />} />
                  <div className="px-2 pb-3">
                    {d.series.length > 1 ? (
                      <TrendChart data={d.series} xFormat={(t) => bucketLabel(t, d.bucket)} height={230} series={[
                        { key: "created", name: "Created", color: CHART_COLORS[0] }, { key: "resolved", name: "Resolved", color: "var(--success)" },
                        { key: "escalated", name: "Escalated", color: "var(--danger)" }]} />
                    ) : <NoTrend bucket={d.bucket} what={d.series[0] && `${d.series[0].created} created, ${d.series[0].resolved} resolved, ${d.series[0].escalated} escalated`} />}
                  </div>
                </Card>
                <Card>
                  <CardHeader title="Classification" description={d.classification.accuracy != null
                    ? `${pct(d.classification.accuracy)} accurate on ${d.classification.labelled} human-labelled cases`
                    : `${d.classification.reclassifications} reclassifications · ${d.classification.human_corrections} human corrections`} />
                  <div className="px-4 pb-4">
                    {!Object.keys(d.classification.by_category).length ? <EmptyState icon={<Gauge />} title="Nothing classified yet" description="The agent classifies each request on its first turn." /> : <>
                    <Donut height={170} data={Object.entries(d.classification.by_category).map(([k, v]) => ({ name: CATEGORY_LABEL[k] ?? k, value: v, color: CATEGORY_COLOR[k] ?? "var(--fg-subtle)" }))}
                      center={<><span className="text-xl font-semibold">{Object.values(d.classification.by_category).reduce((x, y) => x + y, 0)}</span><span className="text-2xs text-fg-subtle">classified</span></>} />
                    <div className="mt-3"><Legend items={Object.entries(d.classification.by_category).map(([k, v]) => ({ label: CATEGORY_LABEL[k] ?? k, color: CATEGORY_COLOR[k] ?? "var(--fg-subtle)", value: v }))} /></div>
                    </>}
                  </div>
                </Card>
              </div>

              <div className="grid gap-4 lg:grid-cols-2">
                <Card>
                  <CardHeader title="Model usage" description={`Calls and tool calls per ${d.bucket}`} actions={<Legend items={[
                    { label: "Model calls", color: CHART_COLORS[0] }, { label: "Tool calls", color: CHART_COLORS[2] }]} />} />
                  <div className="px-2 pb-3">
                    {d.series.length > 1 ? (
                      <BarsChart data={d.series} xFormat={(t) => bucketLabel(t, d.bucket)} height={220} series={[
                        { key: "llm_calls", name: "Model calls", color: CHART_COLORS[0] }, { key: "tool_calls", name: "Tool calls", color: CHART_COLORS[2] }]} />
                    ) : <NoTrend bucket={d.bucket} what={d.series[0] && `${d.series[0].llm_calls} model calls, ${d.series[0].tool_calls} tool calls`} />}
                  </div>
                </Card>
                <Card>
                  <CardHeader title="Latency of recent model calls" description={`Last ${d.llm.recent.length} calls · dot size is tokens`} />
                  <div className="px-2 pb-3">
                    {!d.llm.recent.length ? <EmptyState icon={<Gauge />} title="No model calls recorded"
                      description="The seeded examples are scripted and make no model calls. Latency appears here once the agent runs with a model." /> :
                    <LatencyScatter data={d.llm.recent.map((r, i) => ({ i: i + 1, latency_ms: r.latency_ms, tokens: r.prompt_tokens + r.completion_tokens, ok: r.ok }))} />}
                  </div>
                </Card>
              </div>

              <div className="grid gap-4 lg:grid-cols-5">
                <Card className="lg:col-span-3">
                  <CardHeader icon={<Wrench />} title="Tool usage" description={`${d.tools.reduce((x, t) => x + t.calls, 0)} calls across ${d.tools.length} tools`} />
                  <ToolsTable tools={d.tools} />
                </Card>
                <div className="space-y-4 lg:col-span-2">
                  <Card className="p-4">
                    <div className="flex items-center gap-2 text-sm font-semibold"><GitMerge className="size-4 text-violet" />Code fixes</div>
                    <div className="mt-3 grid grid-cols-3 gap-2 text-center">
                      {[["Attempts", d.fixes.attempts], ["Passed tests", d.fixes.passed], ["Failed", d.fixes.failed + d.fixes.errored]].map(([k, v]) => (
                        <div key={String(k)} className="rounded-md bg-surface-2/60 py-2"><p className="text-lg font-semibold tabular-nums">{v}</p><p className="text-2xs text-fg-subtle">{k}</p></div>
                      ))}
                    </div>
                    <p className="mt-3 text-xs text-fg-muted">{plural(d.fixes.prs, "PR")} opened · {d.fixes.prs_merged} merged · {d.fixes.prs_rejected} rejected · {d.fixes.prs_open} open</p>
                  </Card>
                  <Card className="p-4">
                    <div className="flex items-center gap-2 text-sm font-semibold"><ShieldCheck className="size-4 text-success" />Human approvals</div>
                    <div className="mt-2 space-y-1.5">
                      {d.approvals.by_kind.map((k) => (
                        <div key={k.kind} className="flex items-center justify-between text-sm">
                          <span className="text-fg-muted">{k.kind.replace("_", " ")}</span>
                          <span className="tabular-nums text-fg-subtle">
                            <span className="text-success">{k.approved}✓</span> · <span className="text-danger">{k.rejected}✗</span> · {k.pending} pending
                          </span>
                        </div>
                      ))}
                      {!d.approvals.by_kind.length && <p className="text-xs text-fg-subtle">No approvals requested yet.</p>}
                    </div>
                    <p className="mt-2 text-xs text-fg-subtle">Average wait for a decision: {minutes(d.approvals.avg_wait_minutes)}</p>
                  </Card>
                </div>
              </div>

              <Card>
                <CardHeader icon={<Coins />} title="Cost by case" description="Token usage priced at the configured per-million-token rates (free tier: $0)." />
                <div className="overflow-x-auto">
                  <table className="w-full text-sm">
                    <thead className="text-left text-2xs uppercase tracking-[0.05em] text-fg-subtle">
                      <tr className="border-y border-border"><th className="px-4 py-2 font-medium">Case</th><th className="px-2 py-2 text-right font-medium">Model calls</th>
                        <th className="px-2 py-2 text-right font-medium">Prompt tokens</th><th className="px-2 py-2 text-right font-medium">Completion</th><th className="px-4 py-2 text-right font-medium">Cost</th></tr>
                    </thead>
                    <tbody>
                      {d.llm.by_case.map((c) => (
                        <tr key={c.case_id} className="border-b border-border/60">
                          <td className="px-4 py-1.5"><Link to={`/cases/${c.case_id}`} className="hover:text-accent"><span className="font-mono text-fg-subtle">#{c.case_id}</span> {c.title}</Link></td>
                          <td className="px-2 py-1.5 text-right tabular-nums">{c.calls}</td>
                          <td className="px-2 py-1.5 text-right tabular-nums text-fg-muted">{compact(c.prompt_tokens)}</td>
                          <td className="px-2 py-1.5 text-right tabular-nums text-fg-muted">{compact(c.completion_tokens)}</td>
                          <td className="px-4 py-1.5 text-right tabular-nums text-fg-muted">{usd(c.cost_usd)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
                <div className="flex flex-wrap gap-x-4 gap-y-1 px-4 py-3 text-xs text-fg-subtle">
                  {d.llm.by_model.map((m) => (
                    <Tooltip key={m.model} content={`${m.failed} failed calls`}><span><span className="font-mono">{m.model}</span>: {m.calls} calls, {compact(m.tokens)} tokens</span></Tooltip>
                  ))}
                </div>
              </Card>
            </>
          )}

          <Evaluations data={evals.data} />
        </div>
      </div>
    </>
  );
}
