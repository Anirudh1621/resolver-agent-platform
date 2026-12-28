import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Select } from "@/components/ui/controls";
import { Label, Textarea } from "@/components/ui/input";
import { Dialog, DialogContent } from "@/components/ui/overlay";
import { dotClass, type Tone } from "@/components/ui/primitives";
import { api } from "@/lib/api";
import type { Ticket, TicketStatus } from "@/lib/types";
import { cn } from "@/lib/utils";

export const TICKET_COLUMNS: { status: TicketStatus; label: string; tone: Tone }[] = [
  { status: "todo", label: "To do", tone: "neutral" },
  { status: "in_progress", label: "In progress", tone: "accent" },
  { status: "blocked", label: "Blocked", tone: "danger" },
  { status: "done", label: "Done", tone: "success" },
  { status: "wont_do", label: "Won't do", tone: "neutral" },
];

/** Moves a ticket, asking for a reason when it becomes blocked. Shared by the kanban board and the case workspace. */
export function useTicketMove() {
  const qc = useQueryClient();
  const [pending, setPending] = useState<{ ticket: Ticket; status: TicketStatus } | null>(null);
  const [reason, setReason] = useState("");
  const mutation = useMutation({
    mutationFn: ({ ticket, status, blocked }: { ticket: Ticket; status: TicketStatus; blocked?: string }) =>
      api.updateTicket(ticket.id, status, blocked ?? ""),
    onMutate: async ({ ticket, status }) => {
      // optimistic move on the board
      await qc.cancelQueries({ queryKey: ["tickets"] });
      const prev = qc.getQueryData<Ticket[]>(["tickets"]);
      qc.setQueryData<Ticket[]>(["tickets"], (list) => list?.map((t) => (t.id === ticket.id ? { ...t, status } : t)));
      return { prev };
    },
    onError: (e: Error, _v, ctx) => {
      if (ctx?.prev) qc.setQueryData(["tickets"], ctx.prev);
      toast.error("Ticket not updated", { description: e.message });
    },
    onSuccess: (_d, { ticket, status }) => {
      toast.success(`TKT-${ticket.id} moved to ${TICKET_COLUMNS.find((c) => c.status === status)?.label}`,
        { description: status === "blocked" ? "Resolver has been told and will follow up." : undefined });
    },
    onSettled: (_d, _e, { ticket }) => {
      qc.invalidateQueries({ queryKey: ["tickets"] });
      qc.invalidateQueries({ queryKey: ["case", ticket.case_id] });
    },
  });

  const move = (ticket: Ticket, status: TicketStatus) => {
    if (status === ticket.status) return;
    if (status === "blocked") {
      setReason("");
      setPending({ ticket, status });
    } else mutation.mutate({ ticket, status });
  };

  const dialog = (
    <Dialog open={!!pending} onOpenChange={(o) => !o && setPending(null)}>
      <DialogContent title={pending ? `Why is TKT-${pending.ticket.id} blocked?` : ""}
        description="The reason is recorded on the case and Resolver is woken up to help unblock it."
        footer={<>
          <Button variant="ghost" onClick={() => setPending(null)}>Cancel</Button>
          <Button variant="primary" disabled={!reason.trim()} loading={mutation.isPending}
            onClick={() => { mutation.mutate({ ...pending!, blocked: reason.trim() }); setPending(null); }}>Mark blocked</Button>
        </>}>
        <Label htmlFor="blocked-reason">Reason</Label>
        <Textarea id="blocked-reason" autoFocus rows={3} maxLength={2000} value={reason} onChange={(e) => setReason(e.target.value)}
          placeholder="e.g. Waiting on the compliance sign-off for the new template" />
      </DialogContent>
    </Dialog>
  );
  return { move, dialog, isPending: mutation.isPending };
}

export function TicketStatusControl({ ticket, disabled }: { ticket: Ticket; disabled?: boolean }) {
  const { move, dialog } = useTicketMove();
  const col = TICKET_COLUMNS.find((c) => c.status === ticket.status)!;
  if (disabled) {
    return (
      <span className="inline-flex shrink-0 items-center gap-1.5 rounded-md border border-border px-2 py-1 text-[12px] text-fg-muted">
        <span className={cn("size-1.5 rounded-full", dotClass[col.tone])} />{col.label}
      </span>
    );
  }
  return (
    <>
      <Select size="sm" value={ticket.status} onValueChange={(v) => move(ticket, v as TicketStatus)} className="w-[132px] shrink-0"
        ariaLabel={`Status of TKT-${ticket.id}`}
        options={TICKET_COLUMNS.map((c) => ({
          value: c.status,
          label: <span className="flex items-center gap-1.5"><span className={cn("size-1.5 rounded-full", dotClass[c.tone])} />{c.label}</span>,
        }))} />
      {dialog}
    </>
  );
}
