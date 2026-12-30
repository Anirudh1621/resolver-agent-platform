import { ArrowDownWideNarrow, Inbox, Radio, Search, TriangleAlert, X } from "lucide-react";
import { useMemo, useState } from "react";
import { NavLink } from "react-router";
import { CategoryBadge, PriorityIcon, StatusBadge } from "@/components/StatusBadge";
import { Select, Segmented } from "@/components/ui/controls";
import { Input } from "@/components/ui/input";
import { Tooltip } from "@/components/ui/overlay";
import { EmptyState, Skeleton } from "@/components/ui/primitives";
import { CATEGORY_LABEL, relativeTime } from "@/lib/format";
import { useSession } from "@/lib/session";
import type { CaseSummary } from "@/lib/types";
import { cn } from "@/lib/utils";

type Scope = "open" | "waiting" | "done" | "all";
const WAITING = ["awaiting_review", "awaiting_approval", "awaiting_validation", "escalated"];
const DONE = ["resolved", "closed", "duplicate"];
const PRIORITY_RANK: Record<string, number> = { critical: 0, high: 1, medium: 2, low: 3, unknown: 4 };

function inScope(c: CaseSummary, scope: Scope) {
  if (scope === "all") return true;
  if (scope === "done") return DONE.includes(c.status);
  if (scope === "waiting") return WAITING.includes(c.status) || !!c.needs_human;
  return !DONE.includes(c.status);
}

export function CaseList({ cases, loading, activeId }: { cases: CaseSummary[]; loading: boolean; activeId?: number }) {
  const { userName } = useSession();
  const [query, setQuery] = useState("");
  const [scope, setScope] = useState<Scope>("open");
  const [category, setCategory] = useState("all");
  const [sort, setSort] = useState("updated");

  const counts = useMemo(() => ({
    open: cases.filter((c) => inScope(c, "open")).length,
    waiting: cases.filter((c) => inScope(c, "waiting")).length,
    done: cases.filter((c) => inScope(c, "done")).length,
  }), [cases]);

  const visible = useMemo(() => {
    const q = query.trim().toLowerCase();
    const list = cases.filter((c) => inScope(c, scope)
      && (category === "all" || c.category === category)
      && (!q || `#${c.id} ${c.title} ${c.summary} ${userName(c.requester_id)}`.toLowerCase().includes(q)));
    const by: Record<string, (a: CaseSummary, b: CaseSummary) => number> = {
      updated: (a, b) => b.updated_at.localeCompare(a.updated_at),
      created: (a, b) => b.created_at.localeCompare(a.created_at),
      priority: (a, b) => (PRIORITY_RANK[a.priority] ?? 9) - (PRIORITY_RANK[b.priority] ?? 9) || b.updated_at.localeCompare(a.updated_at),
      id: (a, b) => a.id - b.id,
    };
    return [...list].sort(by[sort]);
  }, [cases, scope, category, query, sort, userName]);

  return (
    <div className="flex h-full min-h-0 flex-col bg-bg-subtle">
      <div className="space-y-2 border-b border-border p-3">
        <div className="relative">
          <Search className="pointer-events-none absolute left-2.5 top-1/2 size-3.5 -translate-y-1/2 text-fg-subtle" />
          <Input value={query} onChange={(e) => setQuery(e.target.value)} placeholder="Search cases" className="pl-8 pr-7" aria-label="Search cases" />
          {query && (
            <button onClick={() => setQuery("")} className="absolute right-2 top-1/2 -translate-y-1/2 text-fg-subtle hover:text-fg" aria-label="Clear search">
              <X className="size-3.5" />
            </button>
          )}
        </div>
        <Segmented value={scope} onChange={setScope} className="flex w-full [&>button]:flex-1 [&>button]:px-1.5" options={[
          { value: "open", label: <>Open <span className="tabular-nums text-fg-subtle">{counts.open}</span></> },
          { value: "waiting", label: <>Waiting <span className="tabular-nums text-fg-subtle">{counts.waiting}</span></> },
          { value: "done", label: <>Done <span className="tabular-nums text-fg-subtle">{counts.done}</span></> },
          { value: "all", label: "All" },
        ]} />
        <div className="flex gap-2">
          <Select size="sm" value={category} onValueChange={setCategory} className="flex-1" ariaLabel="Filter by category"
            options={[{ value: "all", label: "All categories" }, ...Object.entries(CATEGORY_LABEL).map(([v, l]) => ({ value: v, label: l }))]} />
          <Tooltip content="Sort order">
            <span className="flex">
              <Select size="sm" value={sort} onValueChange={setSort} className="w-[118px]" ariaLabel="Sort cases" options={[
                { value: "updated", label: <span className="flex items-center gap-1.5"><ArrowDownWideNarrow className="size-3.5" />Updated</span> },
                { value: "created", label: "Newest" },
                { value: "priority", label: "Priority" },
                { value: "id", label: "Case number" },
              ]} />
            </span>
          </Tooltip>
        </div>
      </div>
      <div className="min-h-0 flex-1 overflow-y-auto p-1.5" role="list">
        {loading && [0, 1, 2, 3].map((i) => <Skeleton key={i} className="m-1.5 h-[68px] rounded-md" />)}
        {!loading && !visible.length && (
          <EmptyState icon={<Inbox />} title={cases.length ? "No matching cases" : "No cases yet"}
            description={cases.length ? "Try a different filter or search." : "Raise a request with “New request”."} />
        )}
        {visible.map((c) => (
          <NavLink key={c.id} to={`/cases/${c.id}`} role="listitem"
            className={cn("mb-0.5 block rounded-md border border-transparent px-2.5 py-2.5 transition-colors",
              c.id === activeId ? "border-border bg-surface shadow-soft" : "hover:bg-surface-2")}>
            <div className="flex items-start gap-2">
              <PriorityIcon priority={c.priority} className="mt-[5px] shrink-0" />
              <span className="mt-px shrink-0 font-mono text-xs text-fg-subtle">#{c.id}</span>
              <span className="line-clamp-2 min-w-0 flex-1 text-sm font-medium leading-5 text-fg" title={c.title}>{c.title}</span>
              {c.busy ? <Tooltip content="Agent is working"><Radio className="size-3.5 shrink-0 animate-pulse text-accent" /></Tooltip>
                : c.has_error || c.needs_human ? <Tooltip content={c.has_error ? "Last agent turn failed" : "Needs a human look"}>
                  <TriangleAlert className="size-3.5 shrink-0 text-danger" /></Tooltip> : null}
            </div>
            <div className="mt-1.5 flex min-w-0 flex-wrap items-center gap-1.5 pl-[22px]">
              <StatusBadge status={c.status} />
              <CategoryBadge category={c.category} />
            </div>
            <div className="mt-1 flex items-center gap-2 pl-[22px] text-xs text-fg-subtle">
              <span className="min-w-0 flex-1 truncate">{userName(c.requester_id)} · {c.message_count} {c.message_count === 1 ? "message" : "messages"}</span>
              <span className="shrink-0">{relativeTime(c.updated_at)}</span>
            </div>
          </NavLink>
        ))}
      </div>
    </div>
  );
}
