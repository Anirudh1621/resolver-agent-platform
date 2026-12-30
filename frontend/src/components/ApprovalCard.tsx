import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Ban, Check, FileText, KeyRound, GitPullRequest, Scale, Settings2, ShieldCheck, X, type LucideIcon } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router";
import { toast } from "sonner";
import { ApprovalDetails } from "@/components/ApprovalDetails";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Badge, Card } from "@/components/ui/primitives";
import { api } from "@/lib/api";
import { approvalLabel, humanize, relativeTime, ROLE_LABEL } from "@/lib/format";
import { useSession } from "@/lib/session";
import type { Approval } from "@/lib/types";
import { cn } from "@/lib/utils";

const KIND_ICON: Record<string, LucideIcon> = {
  prd: FileText, pr_merge: GitPullRequest, config_change: Settings2, compliance_review: Scale, resolution: ShieldCheck, data_access: KeyRound,
};
const STATUS_TONE = { pending: "warning", approved: "success", rejected: "danger", superseded: "neutral" } as const;

export function ApprovalCard({ approval: a, showCase, compact }: { approval: Approval; showCase?: boolean; compact?: boolean }) {
  const { me, userName, publicMode } = useSession();
  const qc = useQueryClient();
  const [comment, setComment] = useState("");
  const Icon = KIND_ICON[a.kind] ?? ShieldCheck;
  const mayDecide = !publicMode && a.status === "pending" && !!me && (me.role === a.requested_role || me.role === "admin");
  // The server refuses to approve while these hold; rejecting stays possible (and is kept in the history).
  const blockers = a.status === "pending" ? a.blockers ?? [] : [];
  const decide = useMutation({
    mutationFn: (d: "approved" | "rejected") => api.decide(a.id, d, comment),
    onSuccess: (r, d) => {
      if (a.kind === "pr_merge" && d === "approved" && r.case_status === "deployed")
        toast.warning(`AP-${a.id} approved and deployed`, { description: "The requester cannot confirm yet. The Fix tab shows what is missing." });
      else
        toast.success(`AP-${a.id} ${d}`, { description: d === "rejected" ? "Resolver will revisit using your comment."
          : a.kind === "pr_merge" && r.case_status === "awaiting_validation" ? "Deployed, and the live check passed. The requester can confirm now."
          : "Resolver has been notified and continues the work." });
      setComment("");
      qc.invalidateQueries({ queryKey: ["approvals"] });
      qc.invalidateQueries({ queryKey: ["approval-history"] });
      qc.invalidateQueries({ queryKey: ["case", a.case_id] });
      qc.invalidateQueries({ queryKey: ["overview"] });
    },
    onError: (e: Error) => toast.error("Decision not recorded", { description: e.message }),
  });

  return (
    <Card className={cn("p-3.5", a.status === "pending" && mayDecide && "border-warning/40")}>
      <div className="flex items-start gap-3">
        <span className="flex size-8 shrink-0 items-center justify-center rounded-md border border-border bg-surface-2 text-fg-muted">
          <Icon className="size-4" />
        </span>
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-1.5">
            <span className="text-sm font-semibold text-fg">AP-{a.id} · {approvalLabel(a.kind)}</span>
            {a.subject_ref && <Badge>{a.subject_ref}</Badge>}
            <Badge tone={STATUS_TONE[a.status] ?? "neutral"} dot>{humanize(a.status)}</Badge>
          </div>
          <p className="mt-1 text-xs text-fg-subtle">
            For {ROLE_LABEL[a.requested_role] ?? a.requested_role} · requested {relativeTime(a.created_at)}
            {showCase && a.can_open_case === false && <> · from a case you cannot open</>}
            {showCase && a.can_open_case !== false && <> · <Link to={`/cases/${a.case_id}`} className="text-fg-muted hover:text-fg">#{a.case_id} {a.case_title}</Link></>}
          </p>
          <p className={cn("mt-2 whitespace-pre-wrap text-sm leading-relaxed text-fg", compact && "line-clamp-4")}>{a.summary}</p>
          <ApprovalDetails details={a.details} />
          {a.decided_by && (
            <p className="mt-2 text-xs text-fg-subtle">
              {humanize(a.status)} by {userName(a.decided_by)} {relativeTime(a.decided_at)}{a.comment ? `: “${a.comment}”` : ""}
            </p>
          )}
          {blockers.length > 0 && (
            <div className="mt-2 rounded-md border border-danger/30 bg-danger/[0.06] px-2.5 py-2 text-xs" role="note">
              <p className="flex items-center gap-1.5 font-medium text-danger"><Ban className="size-3.5" /> Approval is blocked</p>
              <ul className="mt-1 list-disc space-y-0.5 pl-5 text-fg-muted">{blockers.map((b) => <li key={b}>{b}</li>)}</ul>
            </div>
          )}
          {mayDecide && (
            <div className="mt-3 flex flex-col gap-2 sm:flex-row">
              <Input value={comment} onChange={(e) => setComment(e.target.value)} placeholder="Comment for the record (optional)" className="flex-1"
                aria-label={`Comment on AP-${a.id}`} />
              <div className="flex gap-2">
                <Button variant="success" loading={decide.isPending && decide.variables === "approved"} onClick={() => decide.mutate("approved")}
                  disabled={blockers.length > 0} title={blockers.length ? "Blocked: see the reasons above" : undefined}>
                  <Check /> Approve
                </Button>
                <Button variant="danger-ghost" loading={decide.isPending && decide.variables === "rejected"} onClick={() => decide.mutate("rejected")}>
                  <X /> Reject
                </Button>
              </div>
            </div>
          )}
          {a.status === "pending" && !mayDecide && (
            <p className="mt-2 text-xs text-fg-subtle">Waiting for {ROLE_LABEL[a.requested_role] ?? a.requested_role}. Switch persona to decide.</p>
          )}
        </div>
      </div>
    </Card>
  );
}
