import { useMutation, useQueryClient } from "@tanstack/react-query";
import { AlarmClock, ClipboardList, Lock, ShieldCheck, Ticket as TicketIcon } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { ApprovalCard } from "@/components/ApprovalCard";
import { Markdown } from "@/components/Markdown";
import { TicketStatusControl } from "@/components/TicketStatusControl";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/input";
import { Dialog, DialogContent } from "@/components/ui/overlay";
import { Badge, Card, EmptyState, SectionLabel } from "@/components/ui/primitives";
import { api } from "@/lib/api";
import { absoluteTime, AGENT_OFF_NOTE as OFF, humanize, relativeTime, ROLE_LABEL } from "@/lib/format";
import { useSession } from "@/lib/session";
import type { CaseDetail } from "@/lib/types";
import { cn } from "@/lib/utils";


function CloseCase({ caseId }: { caseId: number }) {
  const qc = useQueryClient();
  const [open, setOpen] = useState(false);
  const [note, setNote] = useState("");
  const close = useMutation({
    mutationFn: () => api.close(caseId, note),
    onSuccess: () => { toast.success(`Case #${caseId} closed`); setOpen(false); qc.invalidateQueries({ queryKey: ["case", caseId] }); },
    onError: (e: Error) => toast.error("Could not close the case", { description: e.message }),
  });
  return (
    <>
      <Button size="sm" variant="danger-ghost" onClick={() => setOpen(true)}><Lock /> Close case</Button>
      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent title={`Close case #${caseId}?`} description="Closing stops all agent work and follow-ups. The full history stays available."
          footer={<>
            <Button variant="ghost" onClick={() => setOpen(false)}>Cancel</Button>
            <Button variant="danger" loading={close.isPending} disabled={note.trim().length < 5} onClick={() => close.mutate()}>Close case</Button>
          </>}>
          <label htmlFor={`close-${caseId}`} className="mb-1 block text-sm font-medium">Reason (required, shown to everyone on the case)</label>
          <Textarea id={`close-${caseId}`} value={note} onChange={(e) => setNote(e.target.value)} rows={3} maxLength={5000}
            placeholder="e.g. Handled directly by the finance team; no product change needed." />
          {note.trim().length > 0 && note.trim().length < 5 && <p className="mt-1 text-xs text-danger">Write at least a few words.</p>}
        </DialogContent>
      </Dialog>
    </>
  );
}

export function WorkTab({ detail }: { detail: CaseDetail }) {
  const { can, publicMode } = useSession();
  const c = detail.case;
  const otherApprovals = detail.approvals.filter((a) => a.kind !== "prd" && a.kind !== "pr_merge").reverse();
  const pending = detail.followups.filter((f) => f.status === "pending");
  const done = detail.followups.filter((f) => f.status !== "pending");
  const nothing = !detail.tickets.length && !otherApprovals.length && !detail.followups.length;

  return (
    <div className="space-y-5 p-4">
      {nothing && (
        <EmptyState icon={<ClipboardList />} title="No tickets, approvals or follow-ups"
          description={`Engineering tickets appear after a PRD is approved. Config changes and compliance reviews request approval from the right role. Follow-ups are scheduled when Resolver waits on someone.${publicMode ? OFF : ""}`} />
      )}

      {!!detail.tickets.length && (
        <section>
          <SectionLabel>Tickets · {detail.tickets.length}</SectionLabel>
          <div className="space-y-2">
            {detail.tickets.map((t) => (
              <Card key={t.id} className="p-3">
                <div className="flex items-start gap-2">
                  <TicketIcon className="mt-0.5 size-4 shrink-0 text-fg-subtle" />
                  <div className="min-w-0 flex-1">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <span className="font-mono text-2xs text-fg-subtle">TKT-{t.id}</span>
                      <span className="text-sm font-medium">{t.title}</span>
                    </div>
                    <div className="mt-1 flex flex-wrap items-center gap-1.5 text-xs text-fg-subtle">
                      <Badge>{humanize(t.kind)}</Badge>
                      <span>for {ROLE_LABEL[t.assignee_role] ?? t.assignee_role}</span>
                      {!!t.depends_on.length && <span>· depends on {t.depends_on.map((d) => `TKT-${d}`).join(", ")}</span>}
                    </div>
                    {t.blocked_reason && t.status === "blocked" && <p className="mt-1.5 text-xs text-danger">Blocked: {t.blocked_reason}</p>}
                    {t.description && (
                      <details className="mt-1.5">
                        <summary className="cursor-pointer text-xs text-fg-muted hover:text-fg">{t.kind === "bug_escalation" ? "Escalation report" : "Description"}</summary>
                        <div className="mt-1.5 max-h-[420px] overflow-auto rounded-md border border-border bg-surface-2/40 p-2.5" tabIndex={0} role="region" aria-label={`TKT-${t.id} description`}>
                          <Markdown>{t.description}</Markdown>
                        </div>
                      </details>
                    )}
                    {!!t.acceptance_criteria.length && (
                      <details className="mt-1.5">
                        <summary className="cursor-pointer text-xs text-fg-muted hover:text-fg">{t.acceptance_criteria.length} acceptance criteria</summary>
                        <ul className="mt-1 list-disc space-y-0.5 pl-5 text-xs text-fg-muted">{t.acceptance_criteria.map((a) => <li key={a}>{a}</li>)}</ul>
                      </details>
                    )}
                  </div>
                  <TicketStatusControl ticket={t} disabled={!can("ticket.update")} />
                </div>
              </Card>
            ))}
          </div>
        </section>
      )}

      {!!otherApprovals.length && (
        <section>
          <SectionLabel actions={<ShieldCheck className="size-3.5 text-fg-subtle" />}>Approvals</SectionLabel>
          <div className="space-y-2">{otherApprovals.map((a) => <ApprovalCard key={a.id} approval={a} compact />)}</div>
        </section>
      )}

      {!!detail.followups.length && (
        <section>
          <SectionLabel>Follow-ups · {pending.length} pending</SectionLabel>
          <ul className="space-y-1.5">
            {[...pending, ...done.slice(-5).reverse()].map((f) => (
              <li key={f.id} className={cn("flex items-start gap-2.5 rounded-md border border-border px-3 py-2 text-sm", f.status !== "pending" && "opacity-60")}>
                <AlarmClock className={cn("mt-0.5 size-3.5 shrink-0", f.status === "pending" ? "text-warning" : "text-fg-subtle")} />
                <span className="min-w-0 flex-1 text-fg">{f.reason}{!!f.auto && <span className="text-fg-subtle"> · scheduled by the platform</span>}</span>
                <span className="shrink-0 text-xs text-fg-subtle" title={absoluteTime(f.due_at)}>
                  {f.status === "pending" ? `due ${relativeTime(f.due_at)}` : f.status}
                </span>
              </li>
            ))}
          </ul>
          <p className="mt-1.5 text-xs text-fg-subtle">At most 5 pending per case, up to 14 days ahead. Duplicates are merged.</p>
        </section>
      )}

      {can("case.close") && !["closed", "resolved", "duplicate"].includes(c.status) && (
        <section className="border-t border-border pt-4">
          <CloseCase caseId={c.id} />
        </section>
      )}
    </div>
  );
}
