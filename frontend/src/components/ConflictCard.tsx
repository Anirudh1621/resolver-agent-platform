import { useMutation, useQueryClient } from "@tanstack/react-query";
import { ArrowRightLeft, Scale } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Input, Label, Textarea } from "@/components/ui/input";
import { Dialog, DialogContent } from "@/components/ui/overlay";
import { Badge, Card } from "@/components/ui/primitives";
import { api } from "@/lib/api";
import { relativeTime } from "@/lib/format";
import { useSession } from "@/lib/session";
import type { Conflict } from "@/lib/types";

type Outcome = "keep_existing" | "accept_new" | "custom";

export function ConflictCard({ conflict: c, showCase }: { conflict: Conflict; showCase?: boolean }) {
  const { can, me, userName } = useSession();
  const qc = useQueryClient();
  const [choice, setChoice] = useState<Outcome | null>(null);
  const [statement, setStatement] = useState("");
  const [comment, setComment] = useState("");
  const resolve = useMutation({
    mutationFn: () => api.resolveConflict(c.id, choice!, statement, comment),
    onSuccess: () => {
      toast.success(`Conflict CF-${c.id} resolved`, { description: "Both stakeholders are informed; the PRD keeps the full history." });
      setChoice(null);
      qc.invalidateQueries({ queryKey: ["case", c.case_id] });
      qc.invalidateQueries({ queryKey: ["conflicts"] });
    },
    onError: (e: Error) => toast.error("Could not resolve", { description: e.message }),
  });
  const open = c.status === "open";
  // Compliance has the final say on compliance-domain conflicts; the server enforces the same rule.
  const arbiter = c.arbiter ?? (c.domain === "compliance" ? "compliance" : "pm");
  const mayResolve = c.can_resolve ?? (can("conflict.resolve") && (arbiter !== "compliance" || me?.role === "compliance" || me?.role === "admin"));

  return (
    <Card className={open ? "border-warning/40 p-3.5" : "p-3.5"}>
      <div className="flex flex-wrap items-center gap-1.5">
        <Scale className="size-4 text-warning" />
        <span className="text-[13px] font-semibold">CF-{c.id} · conflicts with agreed decision D-{c.decision_id}</span>
        <Badge tone={open ? "warning" : "success"} dot>{open ? "Open" : "Resolved"}</Badge>
        {arbiter === "compliance" && <Badge tone="violet">Compliance decides</Badge>}
        <span className="text-[12px] text-fg-subtle">
          {relativeTime(c.created_at)}
          {showCase && <> · <Link to={`/cases/${c.case_id}`} className="hover:text-fg">#{c.case_id} {c.case_title}</Link></>}
        </span>
      </div>
      <div className="mt-3 grid gap-2 md:grid-cols-[1fr_auto_1fr]">
        <div className="rounded-md border border-border bg-surface-2/60 p-2.5">
          <p className="text-[11px] font-semibold uppercase tracking-[0.06em] text-fg-subtle">Agreed (locked)</p>
          <p className="mt-1 text-[13px] text-fg">{c.existing_statement}</p>
        </div>
        <ArrowRightLeft className="hidden size-4 self-center text-fg-subtle md:block" />
        <div className="rounded-md border border-warning/30 bg-warning/[0.06] p-2.5">
          <p className="text-[11px] font-semibold uppercase tracking-[0.06em] text-warning">{userName(c.raised_by)} wants</p>
          <p className="mt-1 text-[13px] text-fg">{c.proposed_statement}</p>
        </div>
      </div>
      {c.rationale && <p className="mt-2 text-[12.5px] text-fg-muted">{c.rationale}</p>}
      {c.resolution && (
        <p className="mt-2 rounded-md bg-success/[0.07] px-2.5 py-2 text-[12.5px] text-fg">
          <span className="font-medium text-success">Resolved by {userName(c.resolved_by)}:</span> {c.resolution}
        </p>
      )}
      {open && mayResolve && (
        <div className="mt-3 flex flex-wrap gap-2">
          <Button size="sm" onClick={() => setChoice("keep_existing")}>Keep agreed</Button>
          <Button size="sm" onClick={() => setChoice("accept_new")}>Accept new</Button>
          <Button size="sm" variant="ghost" onClick={() => setChoice("custom")}>Write a resolution…</Button>
        </div>
      )}
      {open && !mayResolve && (
        <p className="mt-3 text-[12px] text-fg-subtle">
          {arbiter === "compliance" ? "A compliance policy applies, so the compliance officer has the final say." : "A product manager arbitrates."} PRD approval and engineering tickets stay blocked until then.
        </p>
      )}
      <Dialog open={!!choice} onOpenChange={(o) => !o && setChoice(null)}>
        <DialogContent
          title={choice === "keep_existing" ? "Keep the agreed decision" : choice === "accept_new" ? "Accept the new requirement" : "Resolve with a new statement"}
          description="The previous decision is superseded, never deleted, and the PRD version history records this resolution."
          footer={<>
            <Button variant="ghost" onClick={() => setChoice(null)}>Cancel</Button>
            <Button variant="primary" loading={resolve.isPending} disabled={choice === "custom" && !statement.trim()} onClick={() => resolve.mutate()}>
              Resolve conflict
            </Button>
          </>}
        >
          {choice === "custom" && (
            <div className="mb-3">
              <Label htmlFor={`stmt-${c.id}`}>Resolved requirement</Label>
              <Textarea id={`stmt-${c.id}`} value={statement} onChange={(e) => setStatement(e.target.value)} rows={3}
                placeholder="e.g. Suggestions cover 0-89 DPD; 90+ DPD accounts are routed to legal recovery." />
            </div>
          )}
          <Label htmlFor={`cmt-${c.id}`}>Comment for the record</Label>
          <Input id={`cmt-${c.id}`} value={comment} onChange={(e) => setComment(e.target.value)} placeholder="Why this outcome (optional)" />
        </DialogContent>
      </Dialog>
    </Card>
  );
}
