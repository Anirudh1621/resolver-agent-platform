import { useQuery } from "@tanstack/react-query";
import { ShieldCheck } from "lucide-react";
import { ApprovalCard } from "@/components/ApprovalCard";
import { ConflictCard } from "@/components/ConflictCard";
import { PageHeader } from "@/components/layout/PageHeader";
import { EmptyState, SectionLabel, Skeleton } from "@/components/ui/primitives";
import { api } from "@/lib/api";
import { ROLE_LABEL } from "@/lib/format";
import { useSession } from "@/lib/session";

export default function Approvals() {
  const { me } = useSession();
  const approvals = useQuery({ queryKey: ["approvals"], queryFn: api.approvals });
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
          {empty && (
            <EmptyState icon={<ShieldCheck />} title="Nothing pending for your role"
              description="Switch persona from the account menu to an approver: Priya (PM) approves PRDs, Dev (engineer) merges PRs, Kavita (compliance) reviews regulatory changes." />
          )}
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
        </div>
      </div>
    </>
  );
}
