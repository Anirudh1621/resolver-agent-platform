import { useQuery } from "@tanstack/react-query";
import { GripVertical, KanbanSquare, Link2, Search } from "lucide-react";
import { useMemo, useState } from "react";
import { Link } from "react-router";
import { PageHeader } from "@/components/layout/PageHeader";
import { TICKET_COLUMNS, TicketStatusControl, useTicketMove } from "@/components/TicketStatusControl";
import { Select } from "@/components/ui/controls";
import { Input } from "@/components/ui/input";
import { Badge, dotClass, EmptyState, Skeleton } from "@/components/ui/primitives";
import { api } from "@/lib/api";
import { humanize, relativeTime, ROLE_LABEL } from "@/lib/format";
import { useDocumentTitle } from "@/lib/hooks";
import { useSession } from "@/lib/session";
import type { Ticket, TicketStatus } from "@/lib/types";
import { cn } from "@/lib/utils";

function TicketCard({ t, canMove, onDragStart }: { t: Ticket; canMove: boolean; onDragStart: (e: React.DragEvent) => void }) {
  return (
    <article draggable={canMove} onDragStart={onDragStart}
      className={cn("group rounded-lg border border-border bg-surface p-3 shadow-soft transition-shadow", canMove && "cursor-grab hover:shadow-pop active:cursor-grabbing")}>
      <div className="flex items-start gap-1.5">
        {canMove && <GripVertical className="mt-0.5 size-3.5 shrink-0 text-fg-subtle/50 group-hover:text-fg-subtle" />}
        <div className="min-w-0 flex-1">
          <div className="flex items-center gap-1.5 text-[11px] text-fg-subtle">
            <span className="font-mono">TKT-{t.id}</span>
            <Badge className="text-[10.5px]">{humanize(t.kind)}</Badge>
          </div>
          <h3 className="mt-1 text-[13px] font-medium leading-snug text-fg">{t.title}</h3>
          {t.status === "blocked" && t.blocked_reason && <p className="mt-1.5 rounded bg-danger/10 px-2 py-1 text-[11.5px] text-danger">{t.blocked_reason}</p>}
          <div className="mt-2 flex flex-wrap items-center gap-x-2 gap-y-1 text-[11.5px] text-fg-subtle">
            <span>{ROLE_LABEL[t.assignee_role] ?? t.assignee_role}</span>
            {!!t.acceptance_criteria.length && <span>· {t.acceptance_criteria.length} criteria</span>}
            {!!t.depends_on.length && <span className="flex items-center gap-0.5">· <Link2 className="size-3" />{t.depends_on.map((d) => `TKT-${d}`).join(", ")}</span>}
          </div>
          <div className="mt-2 flex items-center justify-between gap-2 border-t border-border/70 pt-2">
            <Link to={`/cases/${t.case_id}?tab=work`} className="min-w-0 truncate text-[11.5px] text-fg-muted hover:text-accent">
              #{t.case_id} {t.case_title}
            </Link>
            <span className="shrink-0 text-[11px] text-fg-subtle">{relativeTime(t.updated_at)}</span>
          </div>
          <div className="mt-2 sm:hidden"><TicketStatusControl ticket={t} disabled={!canMove} /></div>
        </div>
      </div>
    </article>
  );
}

export default function Tickets() {
  useDocumentTitle("Tickets");
  const { can } = useSession();
  const tickets = useQuery({ queryKey: ["tickets"], queryFn: api.tickets });
  const { move, dialog } = useTicketMove();
  const [query, setQuery] = useState("");
  const [role, setRole] = useState("all");
  const [over, setOver] = useState<TicketStatus | null>(null);
  const canMove = can("ticket.update");

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    return (tickets.data ?? []).filter((t) => (role === "all" || t.assignee_role === role)
      && (!q || `tkt-${t.id} ${t.title} ${t.description} ${t.case_title}`.toLowerCase().includes(q)));
  }, [tickets.data, query, role]);
  const roles = [...new Set((tickets.data ?? []).map((t) => t.assignee_role))];

  const onDrop = (status: TicketStatus) => (e: React.DragEvent) => {
    e.preventDefault();
    setOver(null);
    const id = Number(e.dataTransfer.getData("text/ticket"));
    const t = tickets.data?.find((x) => x.id === id);
    if (t) move(t, status);
  };

  return (
    <>
      <PageHeader title="Tickets" />
      <div className="flex min-h-0 flex-1 flex-col">
        <div className="flex flex-wrap items-center gap-2 border-b border-border px-4 py-3 md:px-6">
          <div className="relative w-full sm:w-64">
            <Search className="pointer-events-none absolute left-2.5 top-1/2 size-3.5 -translate-y-1/2 text-fg-subtle" />
            <Input value={query} onChange={(e) => setQuery(e.target.value)} placeholder="Search tickets" className="pl-8" aria-label="Search tickets" />
          </div>
          <Select size="sm" value={role} onValueChange={setRole} className="w-[160px]" ariaLabel="Filter by assignee role"
            options={[{ value: "all", label: "All assignees" }, ...roles.map((r) => ({ value: r, label: ROLE_LABEL[r] ?? r }))]} />
          <p className="ml-auto hidden text-[12px] text-fg-subtle md:block">
            {canMove ? "Drag cards between columns. Blocking a ticket asks for a reason and tells Resolver." : "Read-only for your role: PMs and engineers can move tickets."}
          </p>
        </div>
        {tickets.isLoading ? (
          <div className="grid flex-1 grid-cols-1 gap-3 p-4 md:grid-cols-3 xl:grid-cols-5">{[0, 1, 2].map((i) => <Skeleton key={i} className="h-48 rounded-lg" />)}</div>
        ) : !tickets.data?.length ? (
          <EmptyState className="flex-1" icon={<KanbanSquare />} title="No tickets yet"
            description="Resolver creates engineering tickets with acceptance criteria and dependencies once a PM approves a PRD." />
        ) : (
          <div className="flex min-h-0 flex-1 gap-3 overflow-x-auto p-4 md:px-6">
            {TICKET_COLUMNS.map((col) => {
              const items = filtered.filter((t) => t.status === col.status);
              return (
                <section key={col.status} aria-label={col.label}
                  onDragOver={(e) => { if (canMove) { e.preventDefault(); setOver(col.status); } }}
                  onDragLeave={() => setOver((o) => (o === col.status ? null : o))}
                  onDrop={onDrop(col.status)}
                  className={cn("flex w-[280px] shrink-0 flex-col rounded-xl border border-border bg-bg-subtle transition-colors md:w-auto md:min-w-[200px] md:flex-1",
                    over === col.status && "border-accent/50 bg-accent/[0.05]")}>
                  <header className="flex items-center gap-2 px-3 py-2.5">
                    <span className={cn("size-2 rounded-full", dotClass[col.tone])} />
                    <h2 className="text-[12.5px] font-semibold text-fg">{col.label}</h2>
                    <span className="rounded-full bg-surface-2 px-1.5 text-[11px] tabular-nums text-fg-subtle">{items.length}</span>
                  </header>
                  <div className="min-h-[80px] flex-1 space-y-2 overflow-y-auto px-2 pb-2">
                    {items.map((t) => (
                      <TicketCard key={t.id} t={t} canMove={canMove}
                        onDragStart={(e) => { e.dataTransfer.setData("text/ticket", String(t.id)); e.dataTransfer.effectAllowed = "move"; }} />
                    ))}
                    {!items.length && <p className="px-2 py-4 text-center text-[11.5px] text-fg-subtle">{canMove ? "Drop here" : "Empty"}</p>}
                  </div>
                </section>
              );
            })}
          </div>
        )}
      </div>
      {dialog}
    </>
  );
}
