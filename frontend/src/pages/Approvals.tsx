import { useQuery } from "@tanstack/react-query";
import { CheckCircle2, ShieldCheck, XCircle } from "lucide-react";
import { Link } from "react-router";
import { ApprovalCard } from "@/components/ApprovalCard";
import { ConflictCard } from "@/components/ConflictCard";
import { PageHeader } from "@/components/layout/PageHeader";
import { Card, EmptyState, SectionLabel, Skeleton } from "@/components/ui/primitives";
import { api } from "@/lib/api";
import { approvalLabel, relativeTime, ROLE_LABEL } from "@/lib/format";
import { useSession } from "@/lib/session";

export default function Approvals() {
  const { me, userName } = useSession();
  const approvals = useQuery({ queryKey: ["approvals"], queryFn: api.approvals });
  const history = useQuery({ queryKey: ["approval-history"], queryFn: api.approvalHistory });
  const conflicts = useQuery({ queryKey: ["conflicts"], queryFn: api.conflicts });
  const loading = approvals.isLoading || conflicts.isLoading;
  const empty = !loading && !approvals.data?.length && !conflicts.data?.length;

  return (
    <>
      <PageHeader title="Approvals" />
      <div className="flex-1 overflow-y-auto">
        <div className="mx-auto max-w-3xl space-y-6 px-4 py-6 md:px-6">
          <div>
            <h1 className="text-[20px] font-semibold tracking-[-0.02em]">Waiting for your decision</h1>
            <p className="mt-1 text-[13px] text-fg-muted">
              Approvals are bound to a role: {me ? <>you see the ones assigned to <b className="font-medium text-fg">{ROLE_LABEL[me.role]}</b>.</> : null}{" "}
              Every decision is audited and wakes the agent to continue.
            </p>
          </div>
          {loading && <div className="space-y-3">{[0, 1].map((i) => <Skeleton key={i} className="h-28 rounded-lg" />)}</div>}
          {empty && (me?.role === "requester" ? (
            <EmptyState icon={<ShieldCheck />} title="Approvals are made by approvers"
              description="Priya (product manager) approves PRDs, Dev (engineer) merges pull requests, Kavita (compliance) reviews regulatory changes and Neha (finance) decides who may see payment data. Switch persona from the account menu to try one." />
          ) : (
            <EmptyState icon={<ShieldCheck />} title="You're all caught up"
              description="Nothing needs a decision from you right now. New requests appear here and in your notifications." />
          ))}
          {!!conflicts.data?.length && (
            <section>
              <SectionLabel>Requirement conflicts · {conflicts.data.length}</SectionLabel>
              <div className="space-y-3">{conflicts.data.map((c) => <ConflictCard key={c.id} conflict={c} showCase />)}</div>
            </section>
          )}
          {!!approvals.data?.length && (
            <section>
              <SectionLabel>Approvals · {approvals.data.length}</SectionLabel>
              <div className="space-y-3">{approvals.data.map((a) => <ApprovalCard key={a.id} approval={a} showCase />)}</div>
            </section>
          )}
          {!!history.data?.length && (
            <section>
              <SectionLabel>Recently decided</SectionLabel>
              <Card className="divide-y divide-border/70">
                {history.data.map((a) => (
                  <Link key={a.id} to={`/cases/${a.case_id}`} className="flex items-start gap-3 px-3.5 py-2.5 hover:bg-surface-2/60">
                    {a.status === "approved" ? <CheckCircle2 className="mt-0.5 size-4 shrink-0 text-success" /> : <XCircle className="mt-0.5 size-4 shrink-0 text-danger" />}
                    <div className="min-w-0 flex-1">
                      <p className="truncate text-[13px] text-fg">
                        <span className="font-medium">{approvalLabel(a.kind)}</span>
                        <span className="text-fg-subtle"> · AP-{a.id}{a.subject_ref ? ` · ${a.subject_ref}` : ""} · #{a.case_id} {a.case_title}</span>
                      </p>
                      <p className="truncate text-[12px] text-fg-subtle">
                        {a.status === "approved" ? "Approved" : "Rejected"} by {a.decided_by ? userName(a.decided_by) : "unknown"}
                        {a.comment ? <> · “{a.comment}”</> : null}
                      </p>
                    </div>
                    <span className="shrink-0 text-[11.5px] tabular-nums text-fg-subtle">{relativeTime(a.decided_at)}</span>
                  </Link>
                ))}
              </Card>
            </section>
          )}
        </div>
      </div>
    </>
  );
}
