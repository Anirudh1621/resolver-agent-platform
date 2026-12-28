import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Check, X } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { api } from "@/lib/api";
import { useSession } from "@/lib/session";
import type { CaseDetail } from "@/lib/types";

/** Decisions the agent recorded for this person that they have not confirmed. Only they can answer. */
export function ConfirmDecisions({ detail }: { detail: CaseDetail }) {
  const { me } = useSession();
  const qc = useQueryClient();
  const mine = detail.decisions.filter((d) => d.status === "proposed" && d.confirmation_asked_at && d.source_user === me?.id);
  const answer = useMutation({
    mutationFn: ({ id, accept, statement }: { id: number; accept: boolean; statement: string }) => api.confirmDecision(id, accept, statement),
    onSuccess: (_, v) => { toast.success(v.accept ? `D-${v.id} confirmed` : `D-${v.id} rejected`); qc.invalidateQueries({ queryKey: ["case", detail.case.id] }); },
    onError: (e: Error) => { toast.error("Answer not recorded", { description: e.message }); qc.invalidateQueries({ queryKey: ["case", detail.case.id] }); },
  });
  if (!mine.length) return null;
  return (
    <div className="mx-4 mb-2 max-h-[40vh] space-y-2.5 overflow-y-auto rounded-lg border border-warning/40 bg-warning/[0.06] px-3 py-2.5 text-[12.5px] md:mx-6" role="region" aria-label="Decisions to confirm" tabIndex={0}>
      <p className="font-medium text-fg">Did Resolver understand you correctly?</p>
      {mine.map((d) => {
        const busy = answer.isPending && answer.variables.id === d.id;
        return (
          <div key={d.id} className="flex flex-wrap items-center gap-2">
            <div className="min-w-[220px] flex-1">
              <p className="text-fg"><span className="text-fg-subtle">D-{d.id}</span> {d.statement}</p>
              {d.quote && <p className="text-fg-muted">You wrote: “{d.quote}”</p>}
            </div>
            <div className="flex shrink-0 gap-2">
            <Button size="sm" variant="success" disabled={busy} onClick={() => answer.mutate({ id: d.id, accept: true, statement: d.statement })} aria-label={`Confirm D-${d.id}`}><Check /> Confirm</Button>
            <Button size="sm" variant="secondary" disabled={busy} onClick={() => answer.mutate({ id: d.id, accept: false, statement: d.statement })} aria-label={`Reject D-${d.id}`}><X /> Not agreed</Button>
            </div>
          </div>
        );
      })}
    </div>
  );
}
