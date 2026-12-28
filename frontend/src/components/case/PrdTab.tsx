import { useMutation, useQuery } from "@tanstack/react-query";
import { diffWords } from "diff";
import { CheckCircle2, Circle, Download, FileText, GitCompareArrows, Handshake, ListChecks } from "lucide-react";
import { useMemo, useState } from "react";
import { toast } from "sonner";
import { ApprovalDetails } from "@/components/ApprovalDetails";
import { ApprovalCard } from "@/components/ApprovalCard";
import { ConflictCard } from "@/components/ConflictCard";
import { Markdown } from "@/components/Markdown";
import { Button } from "@/components/ui/button";
import { Segmented, Select } from "@/components/ui/controls";
import { Badge, Card, EmptyState, SectionLabel, Skeleton, type Tone } from "@/components/ui/primitives";
import { api, downloadText } from "@/lib/api";
import { humanize, relativeTime } from "@/lib/format";
import { useSession } from "@/lib/session";
import type { CaseDetail, Decision, PrdVersion } from "@/lib/types";
import { cn } from "@/lib/utils";

const REQUIRED = ["problem_statement", "target_users", "goals_and_success_metrics", "proposed_solution", "acceptance_criteria"];
const PRD_TONE: Record<string, Tone> = { draft: "neutral", in_review: "warning", approved: "success", needs_rework: "danger" };
const DECISION_TONE: Record<Decision["status"], Tone> = { agreed: "success", proposed: "info", superseded: "neutral", rejected: "danger" };

function DiffText({ before, after }: { before: string; after: string }) {
  const parts = useMemo(() => diffWords(before, after), [before, after]);
  return (
    <p className="whitespace-pre-wrap text-[12.5px] leading-relaxed text-fg">
      {parts.map((p, i) => (
        <span key={i} className={cn(p.added && "rounded-sm bg-success/15 text-success", p.removed && "rounded-sm bg-danger/12 text-danger line-through")}>
          {p.value}
        </span>
      ))}
    </p>
  );
}

function Compare({ caseId, versions, current }: { caseId: number; versions: number[]; current: number }) {
  const [from, setFrom] = useState("1");
  const [to, setTo] = useState(String(current));
  const a = useQuery({ queryKey: ["prd-version", caseId, from], queryFn: () => api.prdVersion(caseId, Number(from)) });
  const b = useQuery({ queryKey: ["prd-version", caseId, to], queryFn: () => api.prdVersion(caseId, Number(to)) });
  const opts = versions.map((v) => ({ value: String(v), label: `Version ${v}` }));
  const changed = (x?: PrdVersion, y?: PrdVersion) =>
    [...new Set([...Object.keys(x?.sections ?? {}), ...Object.keys(y?.sections ?? {})])]
      .filter((k) => (x?.sections[k] ?? "") !== (y?.sections[k] ?? ""));
  const keys = changed(a.data, b.data);
  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center gap-2 text-[12.5px] text-fg-muted">
        Compare <Select size="sm" value={from} onValueChange={setFrom} options={opts} className="w-[118px]" ariaLabel="Base version" />
        with <Select size="sm" value={to} onValueChange={setTo} options={opts} className="w-[118px]" ariaLabel="Target version" />
      </div>
      {(a.isLoading || b.isLoading) && <Skeleton className="h-40" />}
      {a.data && b.data && (keys.length ? keys.map((k) => (
        <Card key={k} className="p-3">
          <h4 className="mb-1.5 text-[12px] font-semibold uppercase tracking-[0.05em] text-fg-subtle">{humanize(k)}</h4>
          <DiffText before={a.data.sections[k] ?? ""} after={b.data.sections[k] ?? ""} />
        </Card>
      )) : <p className="text-[12.5px] text-fg-subtle">No section changes between these versions.</p>)}
      {b.data?.change_note && <p className="text-[12px] text-fg-subtle">v{to} change note: “{b.data.change_note}” by {b.data.author}</p>}
    </div>
  );
}

export function PrdTab({ detail }: { detail: CaseDetail }) {
  const { userName } = useSession();
  const [view, setView] = useState<"document" | "compare" | "history">("document");
  const prd = detail.prd;
  const exportMd = useMutation({
    mutationFn: () => api.prdMarkdown(detail.case.id),
    onSuccess: (md) => { downloadText(`case-${detail.case.id}-prd-v${prd?.version}.md`, md); toast.success("PRD exported as Markdown"); },
    onError: (e: Error) => toast.error("Export failed", { description: e.message }),
  });
  if (!prd) {
    return (
      <EmptyState className="py-16" icon={<FileText />} title="No PRD for this case"
        description="For new features and enhancements Resolver gathers requirements through conversation, writes a versioned PRD, detects conflicting stakeholder requirements and requests PM approval before creating tickets." />
    );
  }
  const filled = detail.prd_sections.filter((s) => prd.sections[s]?.trim());
  const prdApprovals = detail.approvals.filter((a) => a.kind === "prd").reverse();
  const openConflicts = detail.conflicts.filter((c) => c.status === "open");
  const versions = detail.prd_versions.map((v) => v.version);

  return (
    <div className="space-y-5 p-4">
      <Card className="p-3.5">
        <div className="flex flex-wrap items-center gap-2">
          <FileText className="size-4 text-accent" />
          <span className="text-[13.5px] font-semibold">PRD · version {prd.version}</span>
          <Badge tone={PRD_TONE[prd.status] ?? "neutral"} dot>{humanize(prd.status)}</Badge>
          <span className="text-[11.5px] text-fg-subtle">updated {relativeTime(prd.updated_at)}</span>
          <Button size="sm" className="ml-auto" loading={exportMd.isPending} onClick={() => exportMd.mutate()}><Download /> Markdown</Button>
        </div>
        <div className="mt-3 flex flex-wrap gap-1">
          {REQUIRED.map((s) => {
            const ok = !!prd.sections[s]?.trim();
            return (
              <span key={s} className={cn("inline-flex items-center gap-1 rounded border px-1.5 py-0.5 text-[11px]",
                ok ? "border-success/30 text-success" : "border-border text-fg-subtle")}>
                {ok ? <CheckCircle2 className="size-3" /> : <Circle className="size-3" />}{humanize(s)}
              </span>
            );
          })}
        </div>
        <p className="mt-2 text-[11.5px] text-fg-subtle">{filled.length} of {detail.prd_sections.length} sections written · required sections must be complete, numbers sourced and conflicts resolved before approval.</p>
        {detail.prd_approval && (
          <p className={cn("mt-2 rounded-md px-2.5 py-1.5 text-[12px]", detail.prd_approval.valid ? "bg-success/[0.07] text-success" : "bg-surface-2 text-fg-muted")}>
            {detail.prd_approval.valid
              ? <>Engineering tickets allowed: {detail.prd_approval.reason}, and it covers exactly the current content.
                {!!detail.prd_approval.open_items && <span className="text-warning"> {detail.prd_approval.open_items} item{detail.prd_approval.open_items === 1 ? " was" : "s were"} still open; see below.</span>}</>
              : <><span className="font-medium text-fg">No valid approval for the current content:</span> {detail.prd_approval.reason}
                {detail.prd_approval.open_conflicts.length > 0 && <> · open conflicts {detail.prd_approval.open_conflicts.join(", ")}</>}
                . Engineering tickets stay blocked until it is approved again.</>}
          </p>
        )}
      </Card>

      {!!detail.prd_open_items && !!(detail.prd_open_items.proposed_decisions?.length || detail.prd_open_items.open_questions?.length || detail.prd_open_items.missing_targets?.length) && (
        <section>
          <SectionLabel>Not settled yet</SectionLabel>
          <ApprovalDetails details={{ ...detail.prd_open_items, confirmed_decisions: undefined }} />
        </section>
      )}

      {!!openConflicts.length && (
        <section>
          <SectionLabel>Open conflicts</SectionLabel>
          <div className="space-y-2">{openConflicts.map((c) => <ConflictCard key={c.id} conflict={c} />)}</div>
        </section>
      )}
      {!!prdApprovals.length && (
        <section>
          <SectionLabel>Approval</SectionLabel>
          <div className="space-y-2">{prdApprovals.slice(0, 2).map((a) => <ApprovalCard key={a.id} approval={a} compact />)}</div>
        </section>
      )}

      <Segmented value={view} onChange={setView} options={[
        { value: "document", label: "Document" },
        { value: "compare", label: <span className="flex items-center gap-1"><GitCompareArrows className="size-3.5" />Compare</span> },
        { value: "history", label: `History · ${detail.prd_versions.length}` },
      ]} />

      {view === "document" && (
        <div className="space-y-4">
          {filled.map((s) => (
            <section key={s}>
              <h3 className="mb-1 text-[12px] font-semibold uppercase tracking-[0.05em] text-fg-subtle">{humanize(s)}</h3>
              <Markdown>{prd.sections[s]}</Markdown>
            </section>
          ))}
        </div>
      )}
      {view === "compare" && (versions.length > 1
        ? <Compare caseId={detail.case.id} versions={versions} current={prd.version} />
        : <p className="text-[12.5px] text-fg-subtle">Only one version exists so far.</p>)}
      {view === "history" && (
        <ol className="space-y-2 border-l border-border pl-4">
          {[...detail.prd_versions].reverse().map((v) => (
            <li key={v.version} className="relative text-[12.5px]">
              <span className="absolute -left-[21px] top-1.5 size-2 rounded-full bg-accent" />
              <span className="font-medium text-fg">v{v.version}</span>
              <span className="text-fg-subtle"> · {userName(v.author)} · {relativeTime(v.created_at)}</span>
              <p className="text-fg-muted">{v.change_note || "No change note"}</p>
            </li>
          ))}
        </ol>
      )}

      <section>
        <SectionLabel actions={<Handshake className="size-3.5 text-fg-subtle" />}>Decisions · {detail.decisions.length}</SectionLabel>
        {detail.decisions.length ? (
          <div className="space-y-1.5">
            {detail.decisions.map((d) => (
              <div key={d.id} className={cn("rounded-md border border-border px-3 py-2", d.status === "superseded" && "opacity-60")}>
                <div className="flex items-center gap-1.5">
                  <span className="font-mono text-[11px] text-fg-subtle">D-{d.id}</span>
                  <span className="text-[12px] font-medium">{d.topic}</span>
                  <Badge tone={d.confirmation_asked_at && d.status === "proposed" ? "warning" : DECISION_TONE[d.status]} className="ml-auto">
                    {d.confirmation_asked_at && d.status === "proposed" ? "waiting for confirmation" : d.status}</Badge>
                </div>
                <p className={cn("mt-1 text-[12.5px] text-fg", d.status === "superseded" && "line-through")}>{d.statement}</p>
                {d.quote && <p className="mt-0.5 text-[12px] text-fg-muted">In their words: “{d.quote}”</p>}
                <p className="mt-0.5 text-[11px] text-fg-subtle">
                  from {userName(d.source_user)}{d.agreed_by ? ` · agreed by ${userName(d.agreed_by)}` : ""}{d.confirmed_via ? { message: " in a message", app: " with the Confirm button", arbitration: " as the ruling on a conflict" }[d.confirmed_via] : ""}{d.superseded_by ? ` · superseded by D-${d.superseded_by}` : ""}
                </p>
              </div>
            ))}
          </div>
        ) : <p className="flex items-center gap-1.5 text-[12.5px] text-fg-subtle"><ListChecks className="size-3.5" />No decisions recorded yet.</p>}
      </section>

      {detail.conflicts.some((c) => c.status === "resolved") && (
        <section>
          <SectionLabel>Resolved conflicts</SectionLabel>
          <div className="space-y-2">{detail.conflicts.filter((c) => c.status === "resolved").map((c) => <ConflictCard key={c.id} conflict={c} />)}</div>
        </section>
      )}
    </div>
  );
}
