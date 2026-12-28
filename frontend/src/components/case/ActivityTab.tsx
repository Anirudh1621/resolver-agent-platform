import {
  AlertTriangle, Check, CheckCircle2, ChevronRight, CircleDot, Clock3, Coins, Cpu, Timer, TriangleAlert, UserRound, Wrench, XCircle,
} from "lucide-react";
import { useMemo, useState } from "react";
import { CodeBlock } from "@/components/Code";
import { Segmented } from "@/components/ui/controls";
import { Tooltip } from "@/components/ui/overlay";
import { Badge, EmptyState, type Tone } from "@/components/ui/primitives";
import { absoluteTime, clockTime, compact, duration, humanize, ms, plural, relativeTime, STATUS_LABEL, TRIGGER_LABEL, usd } from "@/lib/format";
import { useSession } from "@/lib/session";
import type { AuditEntry, CaseDetail, Turn } from "@/lib/types";
import { cn } from "@/lib/utils";

const STAGES = [
  { key: "intake", label: "Intake", statuses: ["new", "gathering_info"] },
  { key: "investigate", label: "Diagnose", statuses: ["investigating"] },
  { key: "act", label: "Act", statuses: ["fixing", "in_progress"] },
  { key: "review", label: "Review", statuses: ["awaiting_review", "awaiting_approval"] },
  { key: "validate", label: "Validate", statuses: ["deployed", "awaiting_validation"] },
  { key: "resolved", label: "Resolved", statuses: ["resolved", "closed", "duplicate"] },
];

function Lifecycle({ detail }: { detail: CaseDetail }) {
  const seen = new Set<string>(["new"]);
  detail.activity.forEach((a) => {
    if (a.action === "case.status" && a.details.to) seen.add(String(a.details.to));
    if (a.action === "case.escalated") seen.add("escalated");
  });
  seen.add(detail.case.status);
  if (detail.attempts.length) seen.add("fixing");
  const current = STAGES.findIndex((s) => s.statuses.includes(detail.case.status));
  const escalated = detail.case.status === "escalated";
  return (
    <div className="rounded-lg border border-border bg-surface-2/40 p-3">
      <div className="flex items-center justify-between">
        <span className="text-[11.5px] font-semibold uppercase tracking-[0.06em] text-fg-subtle">Lifecycle</span>
        <span className="text-[12px] text-fg-muted">{STATUS_LABEL[detail.case.status] ?? humanize(detail.case.status)}</span>
      </div>
      <ol className="mt-3 flex items-center">
        {STAGES.map((s, i) => {
          const reached = s.statuses.some((st) => seen.has(st)) || (current >= 0 && i < current);
          const isCurrent = i === current;
          return (
            <li key={s.key} className="flex flex-1 items-center last:flex-none">
              <Tooltip content={{ intake: "Intake: understand the request", investigate: "Diagnose: gather evidence", act: "Act: fix the code or write the PRD", review: "Review: human approval", validate: "Validate: check the live service, then the requester confirms", resolved: "Resolved" }[s.key]}>
                <span className={cn("flex size-6 shrink-0 items-center justify-center rounded-full border text-[10px] font-semibold transition-colors",
                  isCurrent ? "border-accent bg-accent text-accent-fg" : reached ? "border-success/40 bg-success/15 text-success" : "border-border bg-surface text-fg-subtle")}>
                  {reached && !isCurrent ? <Check className="size-3" /> : i + 1}
                </span>
              </Tooltip>
              {i < STAGES.length - 1 && <span className={cn("mx-1 h-px flex-1", reached && i < current ? "bg-success/40" : "bg-border")} />}
            </li>
          );
        })}
      </ol>
      <div className="mt-1.5 flex justify-between text-[10.5px] text-fg-subtle">
        {STAGES.map((s) => <span key={s.key} className="w-12 truncate text-center first:text-left last:text-right">{s.label}</span>)}
      </div>
      {escalated && (
        <p className="mt-2.5 flex items-center gap-1.5 rounded-md bg-danger/10 px-2.5 py-1.5 text-[12px] text-danger">
          <TriangleAlert className="size-3.5" /> Escalated to engineering with the full investigation; production unchanged.
        </p>
      )}
    </div>
  );
}

const TURN_TONE: Record<Turn["status"], Tone> = { completed: "success", failed: "danger", running: "accent", incomplete: "neutral" };

function ToolCall({ a }: { a: AuditEntry }) {
  const [open, setOpen] = useState(false);
  const name = a.action.slice(5);
  const args = a.details.args;
  const result = typeof a.details.result === "string" ? a.details.result : "";
  const loop = !!a.details.loop_detected;
  return (
    <li className="rounded-md border border-border bg-surface">
      <button onClick={() => setOpen(!open)} aria-expanded={open}
        className="flex w-full items-center gap-2 px-2.5 py-1.5 text-left hover:bg-surface-2">
        <ChevronRight className={cn("size-3.5 shrink-0 text-fg-subtle transition-transform", open && "rotate-90")} />
        {a.ok ? <CheckCircle2 className="size-3.5 shrink-0 text-success" /> : <XCircle className="size-3.5 shrink-0 text-danger" />}
        <span className="min-w-0 flex-1 truncate font-mono text-[12px] text-fg">{name}</span>
        {loop && <Badge tone="warning">loop blocked</Badge>}
        {a.details.risk && a.details.risk !== "read" && <Badge tone={a.details.risk === "external_write" ? "warning" : "neutral"}>{String(a.details.risk).replace("_", " ")}</Badge>}
        <span className="w-14 shrink-0 text-right text-[11px] tabular-nums text-fg-subtle">{ms(a.latency_ms)}</span>
      </button>
      {open && (
        <div className="space-y-2 border-t border-border p-2.5">
          <CodeBlock code={JSON.stringify(args ?? {}, null, 2)} language="json" title="input" maxHeight={240} />
          {result && <CodeBlock code={result} title={a.ok ? "output" : "error returned to the model"} maxHeight={280} wrap />}
          <p className="text-[11px] text-fg-subtle">{absoluteTime(a.ts)} · results above 1,500 characters are stored truncated</p>
        </div>
      )}
    </li>
  );
}

function TurnCard({ turn, events, defaultOpen }: { turn: Turn; events: AuditEntry[]; defaultOpen: boolean }) {
  const [open, setOpen] = useState(defaultOpen);
  const tools = events.filter((e) => e.action.startsWith("tool.")).reverse();
  const other = events.filter((e) => !e.action.startsWith("tool.") && !["turn.start", "turn.end"].includes(e.action)).reverse();
  return (
    <div className="relative pl-6">
      <span className={cn("absolute left-[5px] top-3 size-2.5 rounded-full border-2 border-surface",
        turn.status === "failed" ? "bg-danger" : turn.status === "running" ? "bg-accent animate-pulse" : "bg-success")} />
      <div className="rounded-lg border border-border bg-surface shadow-soft">
        <button onClick={() => setOpen(!open)} aria-expanded={open} className="w-full px-3 py-2.5 text-left hover:bg-surface-2/60">
          <div className="flex items-center gap-2">
            <Cpu className="size-3.5 text-accent" />
            <span className="text-[13px] font-medium text-fg">{turn.turn_id === "demo-seed" ? "Example setup script (no model)" : "Agent turn"}</span>
            <span className="text-[12px] text-fg-subtle">· {TRIGGER_LABEL[turn.trigger ?? ""] ?? humanize(turn.trigger)}</span>
            {turn.turn_id !== "demo-seed" && <Badge tone={TURN_TONE[turn.status]} dot className="ml-auto">{humanize(turn.status)}</Badge>}
          </div>
          <div className="mt-1.5 flex flex-wrap gap-x-3 gap-y-1 text-[11.5px] text-fg-subtle">
            <span className="flex items-center gap-1"><Clock3 className="size-3" />{clockTime(turn.started_at)}</span>
            <span className="flex items-center gap-1"><Timer className="size-3" />{duration(turn.duration_s)}</span>
            <span className="flex items-center gap-1"><Wrench className="size-3" />{plural(turn.tool_calls, "tool")}{turn.tool_errors ? ` · ${plural(turn.tool_errors, "error")}` : ""}</span>
            <span className="flex items-center gap-1"><Cpu className="size-3" />{turn.llm_calls} model calls{turn.llm_errors ? ` · ${turn.llm_errors} failed` : ""}</span>
            <Tooltip content={`${turn.prompt_tokens.toLocaleString()} prompt / ${turn.completion_tokens.toLocaleString()} completion tokens`}>
              <span className="flex items-center gap-1"><Coins className="size-3" />{compact(turn.prompt_tokens + turn.completion_tokens)} tokens · {usd(turn.cost_usd)}</span>
            </Tooltip>
            {turn.budget_exhausted && <span className="flex items-center gap-1 text-warning"><AlertTriangle className="size-3" />step budget reached</span>}
          </div>
          {turn.tools.length > 0 && (
            <div className="mt-2 flex flex-wrap items-center gap-1">
              {turn.tools.map((t, i) => (
                <span key={t} className="flex items-center gap-1">
                  {i > 0 && <ChevronRight className="size-3 text-fg-subtle/60" />}
                  <span className="rounded border border-border bg-surface-2 px-1.5 py-px font-mono text-[10.5px] text-fg-muted">{t}</span>
                </span>
              ))}
            </div>
          )}
        </button>
        {open && (
          <div className="space-y-2 border-t border-border p-2.5">
            {tools.length ? <ul className="space-y-1">{tools.map((a) => <ToolCall key={a.id} a={a} />)}</ul>
              : <p className="px-1 text-[12px] text-fg-subtle">No tool calls in this turn (reply only).</p>}
            {other.map((e) => (
              <p key={e.id} className="flex items-center gap-1.5 px-1 text-[12px] text-fg-muted">
                <CircleDot className={cn("size-3", e.ok ? "text-accent" : "text-danger")} />{e.action}
                {e.details.to ? ` → ${e.details.to}` : ""}{e.details.error ? `: ${String(e.details.error).slice(0, 160)}` : ""}
              </p>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}

function HumanEvent({ a }: { a: AuditEntry }) {
  const { userName } = useSession();
  const summary = a.details.decision ? `${a.details.kind} ${a.details.decision}` : a.details.to ? `→ ${a.details.to}`
    : a.details.text ? `“${String(a.details.text).slice(0, 120)}”` : a.details.outcome ? String(a.details.outcome) : "";
  return (
    <div className="relative pl-6">
      <span className={cn("absolute left-[5px] top-2 size-2.5 rounded-full border-2 border-surface", a.ok ? "bg-warning" : "bg-danger")} />
      <div className="flex items-start gap-2 rounded-md px-2 py-1.5 text-[12.5px]">
        <UserRound className="mt-0.5 size-3.5 shrink-0 text-fg-subtle" />
        <span className="min-w-0 flex-1 text-fg-muted">
          <b className="font-medium text-fg">{a.actor_type === "user" ? userName(a.actor_id) : a.actor_id === "example-setup" ? "Example setup" : "System"}</b> · {a.action} {summary}
        </span>
        <span className="shrink-0 text-[11px] text-fg-subtle">{relativeTime(a.ts)}</span>
      </div>
    </div>
  );
}

type Filter = "all" | "agent" | "human" | "errors";

export function ActivityTab({ detail }: { detail: CaseDetail }) {
  const [filter, setFilter] = useState<Filter>("all");
  const byTurn = useMemo(() => {
    const m = new Map<string, AuditEntry[]>();
    detail.activity.forEach((a) => a.turn_id && m.set(a.turn_id, [...(m.get(a.turn_id) ?? []), a]));
    return m;
  }, [detail.activity]);
  const items = useMemo(() => {
    const turns = detail.turns
      .filter((t) => filter !== "human" && (filter !== "errors" || t.tool_errors || t.llm_errors || t.status === "failed"))
      .map((t) => ({ ts: t.started_at, turn: t }));
    const human = detail.activity
      .filter((a) => !a.turn_id && filter !== "agent" && (filter !== "errors" || !a.ok) && !a.action.startsWith("followups"))
      .map((a) => ({ ts: a.ts, event: a }));
    return [...turns, ...human].sort((a, b) => b.ts.localeCompare(a.ts));
  }, [detail, filter]);

  return (
    <div className="space-y-4 p-4">
      <Lifecycle detail={detail} />
      <div className="flex items-center justify-between gap-2">
        <Segmented value={filter} onChange={setFilter} options={[
          { value: "all", label: "All" }, { value: "agent", label: "Agent" }, { value: "human", label: "Human" }, { value: "errors", label: "Errors" },
        ]} />
        <span className="text-[11.5px] text-fg-subtle">{detail.turns.length} turns · newest first</span>
      </div>
      {!items.length ? (
        <EmptyState icon={<Cpu />} title="Nothing here yet" description="Every agent turn, tool call and human action is recorded in the audit log and shown here." />
      ) : (
        <div className="relative space-y-2.5 before:absolute before:bottom-2 before:left-[9px] before:top-2 before:w-px before:bg-border">
          {items.map((it, i) => "turn" in it
            ? <TurnCard key={it.turn.turn_id} turn={it.turn} events={byTurn.get(it.turn.turn_id) ?? []} defaultOpen={i === 0} />
            : <HumanEvent key={`e${it.event.id}`} a={it.event} />)}
        </div>
      )}
      <p className="text-[11.5px] text-fg-subtle">
        Shows recorded actions and evidence: tool inputs, outputs, timings and token usage. The model's private reasoning is not stored.
      </p>
    </div>
  );
}
