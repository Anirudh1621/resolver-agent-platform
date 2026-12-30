import { useQuery } from "@tanstack/react-query";
import {
  Activity, AlertTriangle, ArrowRight, ArrowUpRight, BookOpen, Bot, CheckCircle2, CircleDot, Clock3, Cpu, FlaskConical,
  GitMerge, Inbox, KanbanSquare, Plus, Radio, ShieldCheck, Sparkles, TriangleAlert, UserCheck, Users, Workflow,
  type LucideIcon,
} from "lucide-react";
import { Link } from "react-router";
import { Legend, TrendChart } from "@/components/charts";
import { PageHeader } from "@/components/layout/PageHeader";
import { useShell } from "@/components/layout/shell-context";
import { CategoryBadge, StatusBadge } from "@/components/StatusBadge";
import { Button } from "@/components/ui/button";
import { Tooltip } from "@/components/ui/overlay";
import { Badge, Card, CardHeader, EmptyState, Skeleton, Stat } from "@/components/ui/primitives";
import { api } from "@/lib/api";
import { approvalLabel, compact, greeting, humanize, minutes, ms, pct, relativeTime, ROLE_LABEL, STATUS_LABEL } from "@/lib/format";
import { useRealtimeStatus } from "@/lib/realtime";
import { usePublicMode } from "@/lib/hooks";
import { useSession } from "@/lib/session";
import type { AuditEntry } from "@/lib/types";
import { cn } from "@/lib/utils";

export function bucketLabel(t: string, bucket: "hour" | "day") {
  const d = new Date(bucket === "hour" ? t.replace("Z", ":00Z") : `${t}T00:00:00Z`);
  return bucket === "hour"
    ? d.toLocaleString(undefined, { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" })
    : d.toLocaleDateString(undefined, { month: "short", day: "numeric" });
}

const EVENT_META: Record<string, { icon: LucideIcon; tone: string; label: (a: AuditEntry) => string }> = {
  "case.created": { icon: Inbox, tone: "text-info", label: () => "New request raised" },
  "case.status": { icon: CircleDot, tone: "text-accent", label: (a) => `Status → ${STATUS_LABEL[String(a.details.to)] ?? a.details.to}` },
  "case.reclassified": { icon: Sparkles, tone: "text-violet", label: (a) => `Reclassified ${humanize(String(a.details.from))} → ${humanize(String(a.details.to))}` },
  "case.escalated": { icon: TriangleAlert, tone: "text-danger", label: () => "Escalated to engineering" },
  "case.duplicate": { icon: Inbox, tone: "text-fg-subtle", label: (a) => `Linked as duplicate of #${a.details.original}` },
  "approval.decided": { icon: ShieldCheck, tone: "text-success", label: (a) => `${approvalLabel(String(a.details.kind))} ${a.details.decision}` },
  "deploy.merged": { icon: GitMerge, tone: "text-success", label: (a) => `PR-${a.details.pr} merged and deployed` },
  "deploy.checked": { icon: ShieldCheck, tone: "text-success", label: (a) => `Live check of PR-${a.details.pr} ${a.details.status === "passed" ? "passed" : a.details.status === "failed" ? "failed" : "has no result"}` },
  "deploy.recovery_required": { icon: AlertTriangle, tone: "text-danger", label: (a) => `Production needs recovery after PR-${a.details.pr}` },
  "deploy.failed": { icon: AlertTriangle, tone: "text-danger", label: (a) => `PR-${a.details.pr} could not be deployed` },
  "conflict.resolved": { icon: Users, tone: "text-warning", label: () => "Requirement conflict resolved" },
  "fix.tests": { icon: FlaskConical, tone: "text-violet", label: (a) => `Fix attempt tests ${a.details.status}` },
  "ticket.updated": { icon: KanbanSquare, tone: "text-accent", label: (a) => `Ticket TKT-${a.details.id} → ${humanize(String(a.details.to))}` },
  feedback: { icon: UserCheck, tone: "text-warning", label: (a) => `Human feedback on ${a.details.target}` },
  "prd.decision": { icon: CheckCircle2, tone: "text-accent", label: (a) => `Decision ${a.details.status}: ${a.details.topic}` },
  "turn.llm_error": { icon: AlertTriangle, tone: "text-danger", label: () => "Model call failed" },
  "turn.step_budget_exhausted": { icon: Clock3, tone: "text-warning", label: () => "Turn reached its step budget" },
  "fault.toggled": { icon: AlertTriangle, tone: "text-warning", label: (a) => `Fault ${a.details.name} ${a.details.enabled ? "enabled" : "disabled"}` },
  "sandbox.reset": { icon: Workflow, tone: "text-fg-subtle", label: () => "Sample service reset" },
};

export function ActivityRow({ a, showCase = true }: { a: AuditEntry; showCase?: boolean }) {
  const { userName } = useSession();
  const meta = EVENT_META[a.action] ?? { icon: Activity, tone: "text-fg-subtle", label: () => a.action };
  const Icon = meta.icon;
  return (
    <div className="flex gap-3 py-2">
      <span className={cn("mt-0.5 flex size-6 shrink-0 items-center justify-center rounded-md border border-border bg-surface-2", meta.tone)}>
        <Icon className="size-3.5" />
      </span>
      <div className="min-w-0 flex-1">
        <p className="truncate text-sm text-fg">{meta.label(a)}</p>
        <p className="line-clamp-2 text-xs text-fg-subtle">
          {a.actor_type === "agent" ? "Resolver" : a.actor_id === "example-setup" ? "Example setup" : a.actor_id ? userName(a.actor_id) : "System"}
          {showCase && a.case_id != null && (
            <> · <Link to={`/cases/${a.case_id}`} className="hover:text-fg">#{a.case_id} {a.case_title}</Link></>
          )}
        </p>
      </div>
      <Tooltip content={new Date(a.ts).toLocaleString()}>
        <span className="shrink-0 text-xs tabular-nums text-fg-subtle">{relativeTime(a.ts)}</span>
      </Tooltip>
    </div>
  );
}

function HealthRow({ label, children, ok }: { label: string; children: React.ReactNode; ok?: boolean | null }) {
  return (
    <div className="flex items-center justify-between gap-3 py-1.5 text-sm">
      <span className="shrink-0 text-fg-subtle">{label}</span>
      <span className="flex min-w-0 items-center gap-1.5 truncate text-fg">
        {ok != null && <span className={cn("size-1.5 rounded-full", ok ? "bg-success" : "bg-danger")} />}
        {children}
      </span>
    </div>
  );
}

export default function Overview() {
  const { me, can, isPersona } = useSession();
  const publicMode = usePublicMode();
  const shell = useShell();
  const live = useRealtimeStatus();
  const q = useQuery({ queryKey: ["overview"], queryFn: api.overview });
  const o = q.data;
  const firstName = me?.name.split(" ")[0];

  const headline = !o ? "" : publicMode
    ? `${o.counts.total} case${o.counts.total === 1 ? "" : "s"} to explore. The AI agent is switched off on this public demo.`
    : o.counts.my_approvals
    ? `${o.counts.my_approvals} approval${o.counts.my_approvals > 1 ? "s are" : " is"} waiting for you.`
    : o.attention.length ? `${o.attention.length} case${o.attention.length > 1 ? "s need" : " needs"} a human look.`
      : o.counts.active ? `Resolver is handling ${o.counts.active} active case${o.counts.active > 1 ? "s" : ""}. Nothing needs you right now.`
        : "No open cases. Raise a request to get started.";

  return (
    <>
      <PageHeader title="Overview" actions={shell.canCreate && <Button variant="primary" size="sm" onClick={() => shell.openNewCase()} className="md:hidden"><Plus /> New request</Button>} />
      <div className="flex-1 overflow-y-auto">
        <div className="mx-auto max-w-[1280px] space-y-5 px-4 py-6 md:px-6">
          <section className="flex flex-wrap items-end justify-between gap-4">
            <div>
              <h1 className="text-xl font-semibold tracking-[-0.02em]">{greeting()}{firstName ? `, ${firstName}` : ""}</h1>
              <p className="mt-1 text-base text-fg-muted">
                {q.isLoading ? <Skeleton className="h-4 w-72" /> : q.isError && !o ? <span className="text-danger">The dashboard could not load. <button type="button" onClick={() => q.refetch()} className="font-medium underline">Try again</button></span> : headline}
                {me && <span className="text-fg-subtle"> · {isPersona ? "Guest as" : "Signed in as"} {ROLE_LABEL[me.role]}</span>}
              </p>
            </div>
            <div className="flex flex-wrap gap-1.5">
              {[
                { to: "/approvals", icon: ShieldCheck, label: o?.counts.my_approvals ? `Review approvals (${o.counts.my_approvals})` : "Approvals" },
                { to: "/cases", icon: Inbox, label: "All cases" },
                { to: "/knowledge", icon: BookOpen, label: "Knowledge" },
              ].map((a) => (
                <Button key={a.to} asChild variant="secondary" size="sm">
                  <Link to={a.to}><a.icon /> {a.label}</Link>
                </Button>
              ))}
            </div>
          </section>

          {o && o.counts.total === 0 ? (
            <Card className="p-5">
              <h2 className="text-md font-semibold">Getting started</h2>
              <ol className="mt-3 grid gap-3 text-sm text-fg-muted md:grid-cols-3">
                {(publicMode ? [
                  ["Describe the problem", "Your request is saved to this temporary account."],
                  ["The agent is off here", "On this public demo nobody investigates or answers your request."],
                  ["See it at work", "Run Resolver locally to watch the agent investigate, repair code and write PRDs."],
                ] : [
                  ["Describe the problem", "Write it the way you would tell a colleague. No form to fill in."],
                  ["Answer the agent's questions", "Resolver asks only what it cannot find in code, data or logs."],
                  ["Confirm the outcome", "Fixes and PRDs go to the right people for approval before anything changes."],
                ]).map(([t, d], i) => (
                  <li key={t} className="flex gap-3 rounded-md border border-border bg-surface-2 p-3">
                    <span className="flex size-6 shrink-0 items-center justify-center rounded-full bg-accent-soft text-xs font-semibold text-accent">{i + 1}</span>
                    <span><span className="block font-medium text-fg">{t}</span>{d}</span>
                  </li>
                ))}
              </ol>
              {shell.canCreate && <Button variant="primary" className="mt-4" onClick={() => shell.openNewCase()}><Plus /> Raise your first request</Button>}
            </Card>
          ) : (
          <section className="grid grid-cols-2 gap-3 lg:grid-cols-4">
            {q.isLoading || !o ? [0, 1, 2, 3].map((i) => <Skeleton key={i} className="h-[98px] rounded-lg" />) : (
              <>
                <Stat label="Active cases" value={o.counts.active} icon={<Inbox />} hint={`${o.counts.total} total visible to you`} />
                <Stat label="Resolved" value={o.counts.resolved} icon={<CheckCircle2 />} tone="success"
                  hint={o.outcomes.resolution_minutes_median != null ? `median ${minutes(o.outcomes.resolution_minutes_median)} to resolve` : "none resolved yet"} />
                <Stat label="Waiting on humans" value={o.counts.waiting_on_humans} icon={<UserCheck />} tone="warning"
                  hint={`${o.counts.my_approvals} assigned to your role`} />
                <Stat label="Autonomous resolution" value={pct(o.outcomes.autonomous_rate)} icon={<Bot />} tone="accent"
                  hint={o.outcomes.decided ? `${o.outcomes.autonomous} of ${o.outcomes.decided} closed without escalation` : "no closed-out cases yet"} />
              </>
            )}
          </section>
          )}

          <section className="grid gap-4 lg:grid-cols-[minmax(0,1fr)_340px]">
            <div className="min-w-0 space-y-4">
              <Card>
                <CardHeader title="Recent cases" icon={<Inbox />}
                  actions={<Button asChild variant="ghost" size="sm"><Link to="/cases">View all <ArrowRight /></Link></Button>} />
                <div className="divide-y divide-border/70 px-1 pb-1">
                  {!o ? [0, 1, 2].map((i) => <Skeleton key={i} className="m-3 h-9" />) : o.recent_cases.length ? o.recent_cases.map((c) => (
                    <Link key={c.id} to={`/cases/${c.id}`} className="flex items-center gap-3 rounded-md px-3 py-2.5 hover:bg-surface-2">
                      <span className="w-8 shrink-0 font-mono text-xs text-fg-subtle">#{c.id}</span>
                      <span className="line-clamp-2 min-w-0 flex-1 text-sm text-fg sm:line-clamp-1" title={c.title}>{c.title}</span>
                      {c.busy && <Badge tone="accent"><Radio className="size-3 animate-pulse" /> Working</Badge>}
                      <span className="hidden sm:inline-flex"><CategoryBadge category={c.category} /></span>
                      <StatusBadge status={c.status} />
                      <span className="hidden w-16 text-right text-xs text-fg-subtle md:block">{relativeTime(c.updated_at)}</span>
                    </Link>
                  )) : (
                    <EmptyState icon={<Inbox />} title="No cases yet" description="Describe a problem in plain language and Resolver takes it from there."
                      action={shell.canCreate && o.counts.total > 0 && <Button variant="primary" size="sm" onClick={() => shell.openNewCase()}><Plus /> New request</Button>} />
                  )}
                </div>
              </Card>
              <Card>
                <CardHeader title="Agent activity" icon={<Activity />}
                  description={o ? `Model and tool calls per ${o.bucket}, from the recorded logs` : undefined}
                  actions={<Button asChild variant="ghost" size="sm"><Link to="/analytics">Analytics <ArrowUpRight /></Link></Button>} />
                {o && o.series.length > 1 && (
                  <div className="px-4 pb-1"><Legend items={[{ label: "Model calls", color: "var(--chart-1)" }, { label: "Tool calls", color: "var(--chart-2)" }]} /></div>
                )}
                <div className="px-2 pb-3">
                  {!o ? <Skeleton className="mx-2 h-[200px]" /> : o.series.length > 1 ? (
                    <TrendChart data={o.series} xFormat={(t) => bucketLabel(t, o.bucket)}
                      series={[{ key: "llm_calls", name: "Model calls", color: "var(--chart-1)" },
                        { key: "tool_calls", name: "Tool calls", color: "var(--chart-2)" }]} />
                  ) : (
                    <EmptyState icon={<Activity />} title={o.series.length ? "Not enough history for a trend" : "No activity yet"}
                      description={o.series.length
                        ? `${o.series[0].llm_calls} model calls and ${o.series[0].tool_calls} tool calls recorded so far, all in one ${o.bucket}. The chart appears once there are two.`
                        : publicMode ? "The AI agent is switched off on this public demo, so no activity is recorded." : "Charts fill in as the agent works on requests."} />
                  )}
                </div>
              </Card>

            </div>

            <div className="min-w-0 space-y-4">
              <Card>
                <CardHeader title="Needs your attention" icon={<UserCheck />} />
                <div className="px-4 pb-3">
                  {!o ? <Skeleton className="h-16" /> : !o.approvals.length && !o.attention.length ? (
                    <p className="py-3 text-sm text-fg-subtle">Nothing is waiting on you.{publicMode ? "" : " Resolver notifies you when it needs a decision."}</p>
                  ) : (
                    <div className="space-y-1.5">
                      {o.approvals.map((a) => (
                        <Link key={`a${a.id}`} to={`/cases/${a.case_id}`} className="block rounded-md border border-border bg-surface-2/50 px-3 py-2 hover:border-border-strong">
                          <div className="flex items-center gap-2">
                            <Badge tone="warning">{approvalLabel(a.kind)}</Badge>
                            <span className="truncate text-xs text-fg-subtle">#{a.case_id} · {relativeTime(a.created_at)}</span>
                          </div>
                          <p className="mt-1 line-clamp-2 text-sm text-fg">{a.summary}</p>
                        </Link>
                      ))}
                      {o.attention.map((c) => (
                        <Link key={`c${c.id}`} to={`/cases/${c.id}`} className="flex items-start gap-2 rounded-md border border-border bg-surface-2/50 px-3 py-2 hover:border-border-strong">
                          <AlertTriangle className="mt-0.5 size-3.5 shrink-0 text-danger" />
                          <span className="min-w-0">
                            <span className="line-clamp-2 text-sm text-fg">#{c.id} {c.title}</span>
                            <span className="block truncate text-xs text-fg-subtle">
                              {c.error ? `Agent error: ${c.error}` : c.needs_human ? "Flagged for human review" : STATUS_LABEL[c.status]}
                            </span>
                          </span>
                        </Link>
                      ))}
                    </div>
                  )}
                </div>
              </Card>

              <Card>
                <CardHeader title="Agent health" icon={<Cpu />}
                  actions={o && (publicMode ? <Badge tone="neutral" dot>Off on this demo</Badge> : o.health.llm.configured && !o.health.faults.length
                    ? <Badge tone="success" dot>Operational</Badge> : <Badge tone={o.health.llm.configured ? "warning" : "danger"} dot>
                      {o.health.llm.configured ? "Degraded" : "Not configured"}</Badge>)} />
                <div className="divide-y divide-border/60 px-4 pb-3">
                  {!o ? <Skeleton className="h-28" /> : (
                    <>
                      <HealthRow label="Model" ok={o.health.llm.configured}>
                        <span className="truncate font-mono text-xs">{o.health.llm.provider} / {o.health.llm.model}</span>
                      </HealthRow>
                      <HealthRow label="Last model call" ok={o.health.last_call ? !!o.health.last_call.ok : null}>
                        {o.health.last_call ? `${ms(o.health.last_call.latency_ms)} · ${relativeTime(o.health.last_call.ts)}` : "none yet"}
                      </HealthRow>
                      <HealthRow label="Error rate (last 50 calls)">{pct(o.health.recent_error_rate, 1)}</HealthRow>
                      <HealthRow label="Latency p50 / p95">{o.llm_summary.calls ? `${ms(o.llm_summary.latency_ms_p50)} / ${ms(o.llm_summary.latency_ms_p95)}` : "no calls yet"}</HealthRow>
                      <HealthRow label="Working now">{o.health.busy_cases} case{o.health.busy_cases === 1 ? "" : "s"}</HealthRow>
                      <HealthRow label="Follow-up worker" ok={o.health.worker_enabled === false ? null : o.health.worker_running}>
                        {o.health.worker_running ? "Running" : o.health.worker_enabled === false ? "Off (by configuration)" : "Stopped"}
                      </HealthRow>
                      <HealthRow label="Live updates" ok={live === "live"}>{live === "live" ? "Streaming" : humanize(live)}</HealthRow>
                      <HealthRow label="Tokens processed">{compact(o.llm_summary.prompt_tokens + o.llm_summary.completion_tokens)}</HealthRow>
                      {o.health.faults.length > 0 && (
                        <div className="pt-2">
                          <div className="flex items-center gap-1.5 rounded-md bg-warning/10 px-2.5 py-1.5 text-xs text-warning">
                            <TriangleAlert className="size-3.5" /> Fault injection active: {o.health.faults.join(", ")}
                            {can("faults.manage") && <Link to="/admin?tab=demo" className="ml-auto underline">Manage</Link>}
                          </div>
                        </div>
                      )}
                    </>
                  )}
                </div>
              </Card>

              <Card>
                <CardHeader title="Recent activity" icon={<Activity />} />
                <div className="divide-y divide-border/60 px-4 pb-2">
                  {!o ? <Skeleton className="h-32" /> : o.activity.length ? o.activity.slice(0, 8).map((a) => <ActivityRow key={a.id} a={a} />)
                    : <p className="py-3 text-sm text-fg-subtle">No activity yet.</p>}
                </div>
              </Card>
            </div>
          </section>
        </div>
      </div>
    </>
  );
}
