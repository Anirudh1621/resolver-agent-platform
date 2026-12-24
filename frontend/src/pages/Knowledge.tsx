import { useQuery } from "@tanstack/react-query";
import { ArrowLeft, BookOpen, CalendarClock, FileWarning, Library, Search, ShieldCheck, Sparkles, X } from "lucide-react";
import { useEffect, useState } from "react";
import { useSearchParams } from "react-router";
import { PageHeader } from "@/components/layout/PageHeader";
import { Markdown } from "@/components/Markdown";
import { Button } from "@/components/ui/button";
import { Segmented } from "@/components/ui/controls";
import { Input } from "@/components/ui/input";
import { Tooltip } from "@/components/ui/overlay";
import { Badge, Card, EmptyState, Meter, SectionLabel, Skeleton, type Tone } from "@/components/ui/primitives";
import { api } from "@/lib/api";
import { humanize, pct } from "@/lib/format";
import { useDocumentTitle, useMediaQuery } from "@/lib/hooks";
import type { KnowledgeItem } from "@/lib/types";
import { cn } from "@/lib/utils";

const KINDS = [
  { value: "", label: "All" }, { value: "policy", label: "Policies" }, { value: "doc", label: "Docs" },
  { value: "past_bug", label: "Past bugs" }, { value: "prd", label: "PRDs" }, { value: "case_resolution", label: "Resolutions" },
];
const KIND_LABEL: Record<string, string> = { policy: "Policy", doc: "Doc", past_bug: "Past bug", prd: "PRD", case_resolution: "Resolution" };
const kindLabel = (k: string) => KIND_LABEL[k] ?? humanize(k);
const KIND_TONE: Record<string, Tone> = { policy: "violet", doc: "info", past_bug: "danger", prd: "accent", case_resolution: "success" };

function freshness(updated?: string) {
  if (!updated) return { label: "unknown date", stale: false };
  const days = Math.floor((Date.now() - new Date(updated).getTime()) / 86_400_000);
  const label = days < 1 ? "today" : days < 31 ? `${days}d ago` : days < 365 ? `${Math.round(days / 30)}mo ago` : `${(days / 365).toFixed(1)}y ago`;
  return { label: `updated ${label}`, stale: days > 180 };
}

function ResultRow({ item, active, searching, onSelect }: { item: KnowledgeItem; active: boolean; searching: boolean; onSelect: () => void }) {
  const f = freshness(item.updated);
  const superseded = item.status === "superseded";
  return (
    <button onClick={onSelect} aria-current={active}
      className={cn("block w-full rounded-lg border p-3 text-left transition-colors",
        active ? "border-accent/40 bg-accent/[0.05] shadow-soft" : "border-border bg-surface hover:border-border-strong")}>
      <div className="flex items-center gap-1.5">
        <Badge tone={KIND_TONE[item.kind] ?? "neutral"}>{kindLabel(item.kind)}</Badge>
        <span className="font-mono text-[11px] text-fg-subtle">{item.id}</span>
        {superseded && <Badge tone="warning"><FileWarning className="size-3" />Superseded</Badge>}
        <span className={cn("ml-auto shrink-0 text-[11px]", f.stale ? "text-warning" : "text-fg-subtle")}>{f.label}</span>
      </div>
      <h3 className={cn("mt-1.5 text-[13.5px] font-medium text-fg", superseded && "text-fg-muted")}>{item.title}</h3>
      {!searching && item.preview && <p className="mt-1 line-clamp-2 text-[12px] text-fg-muted">{item.preview}</p>}
      {searching && item.relevance != null && (
        <div className="mt-2 space-y-1.5">
          <div className="flex items-center gap-2">
            <Meter value={item.relevance} className="flex-1" tone={superseded ? "warning" : "accent"} />
            <span className="w-9 text-right text-[11px] tabular-nums text-fg-muted">{pct(item.relevance)}</span>
          </div>
          <div className="flex flex-wrap items-center gap-1 text-[11px] text-fg-subtle">
            {item.signals?.lexical_rank != null && <Tooltip content={`BM25 ${item.signals.bm25.toFixed(2)}`}><span>keyword #{item.signals.lexical_rank}</span></Tooltip>}
            {item.signals?.semantic_rank != null && <span>· semantic #{item.signals.semantic_rank} ({item.signals.semantic?.toFixed(2)})</span>}
            {item.authority > 0 && <span>· authority {item.authority}</span>}
            {item.signals?.matched_terms.slice(0, 5).map((t) => <span key={t} className="rounded bg-surface-2 px-1 font-mono text-[10.5px] text-fg-muted">{t}</span>)}
          </div>
        </div>
      )}
    </button>
  );
}

function DocumentView({ id, onSelect, onBack }: { id: string; onSelect: (id: string) => void; onBack?: () => void }) {
  const doc = useQuery({ queryKey: ["knowledge-item", id], queryFn: () => api.knowledgeItem(id) });
  if (doc.isLoading) return <div className="space-y-3 p-5"><Skeleton className="h-8 w-2/3" /><Skeleton className="h-64" /></div>;
  if (doc.error || !doc.data) return <EmptyState icon={<FileWarning />} title="Document unavailable" description={(doc.error as Error)?.message} />;
  const d = doc.data;
  const f = freshness(d.updated_at);
  return (
    <article className="p-5 md:p-6">
      {onBack && <Button variant="ghost" size="sm" onClick={onBack} className="mb-3 -ml-2"><ArrowLeft /> Results</Button>}
      <div className="flex flex-wrap items-center gap-1.5">
        <Badge tone={KIND_TONE[d.kind] ?? "neutral"}>{kindLabel(d.kind)}</Badge>
        <span className="font-mono text-[11.5px] text-fg-subtle">{d.id}</span>
        <Badge tone={d.status === "active" ? "success" : "warning"} dot>{humanize(d.status)}</Badge>
      </div>
      <h2 className="mt-2 text-[19px] font-semibold tracking-[-0.02em] text-fg">{d.title}</h2>
      <div className="mt-2 flex flex-wrap gap-x-4 gap-y-1 text-[12px] text-fg-subtle">
        <span className={cn("flex items-center gap-1", f.stale && "text-warning")}><CalendarClock className="size-3.5" />{f.label}{f.stale ? " · may be stale" : ""}</span>
        <span className="flex items-center gap-1"><ShieldCheck className="size-3.5" />authority {d.authority}</span>
        <span>{d.words.toLocaleString()} words</span>
        <span className="font-mono">{d.source}</span>
      </div>
      {d.superseded_by && (
        <button onClick={() => onSelect(d.superseded_by!)} className="mt-3 flex w-full items-center gap-2 rounded-md border border-warning/30 bg-warning/10 px-3 py-2 text-left text-[12.5px] text-fg">
          <FileWarning className="size-4 shrink-0 text-warning" />
          Superseded by <b className="font-mono font-medium">{d.superseded_by}</b>. Resolver ranks it lower and cites the newer document.
        </button>
      )}
      {!!d.supersedes.length && (
        <p className="mt-3 text-[12px] text-fg-muted">Replaces {d.supersedes.map((s, i) => (
          <span key={s.id}>{i > 0 && ", "}<button className="font-mono text-accent hover:underline" onClick={() => onSelect(s.id)}>{s.id}</button></span>
        ))}</p>
      )}
      <Markdown className="mt-5 border-t border-border pt-5">{d.content}</Markdown>
      {!!d.related.length && (
        <section className="mt-6 border-t border-border pt-4">
          <SectionLabel>Related documents</SectionLabel>
          <div className="grid gap-2 sm:grid-cols-2">
            {d.related.map((r) => (
              <button key={r.id} onClick={() => onSelect(r.id)} className="rounded-md border border-border p-2.5 text-left hover:border-border-strong hover:bg-surface-2">
                <span className="font-mono text-[11px] text-fg-subtle">{r.id}</span>
                <p className="mt-0.5 line-clamp-1 text-[12.5px] font-medium text-fg">{r.title}</p>
              </button>
            ))}
          </div>
        </section>
      )}
    </article>
  );
}

export default function Knowledge() {
  useDocumentTitle("Knowledge");
  const [params, setParams] = useSearchParams();
  const q = params.get("q") ?? "";
  const kind = params.get("kind") ?? "";
  const selected = params.get("doc");
  const [text, setText] = useState(q);
  const wide = useMediaQuery("(min-width: 1024px)");
  const health = useQuery({ queryKey: ["health"], queryFn: api.health, staleTime: 60_000 });
  const results = useQuery({ queryKey: ["knowledge", q, kind], queryFn: () => api.knowledge(q, kind), placeholderData: (p) => p });

  const set = (patch: Record<string, string | null>) => setParams((p) => {
    Object.entries(patch).forEach(([k, v]) => (v ? p.set(k, v) : p.delete(k)));
    return p;
  }, { replace: true });
  useEffect(() => setText(q), [q]);
  useEffect(() => {
    const id = window.setTimeout(() => text !== q && set({ q: text.trim() || null }), 300);
    return () => window.clearTimeout(id);
  }, [text]); // eslint-disable-line react-hooks/exhaustive-deps

  const searching = !!q.trim();
  const items = results.data ?? [];
  const showList = wide || !selected;
  const showDoc = wide || !!selected;

  return (
    <>
      <PageHeader title="Knowledge" />
      <div className="flex min-h-0 flex-1">
        {showList && (
          <div className={cn("flex min-h-0 flex-col border-border", wide ? "w-[440px] shrink-0 border-r" : "flex-1")}>
            <div className="space-y-2.5 border-b border-border p-4">
              <div className="relative">
                <Search className="pointer-events-none absolute left-3 top-1/2 size-4 -translate-y-1/2 text-fg-subtle" />
                <Input value={text} onChange={(e) => setText(e.target.value)} placeholder="Ask like the agent would: “daily SMS limit”, “DPD bucket”…"
                  className="h-10 pl-9 pr-8 text-[13.5px]" aria-label="Search knowledge" />
                {text && <button onClick={() => setText("")} className="absolute right-3 top-1/2 -translate-y-1/2 text-fg-subtle hover:text-fg" aria-label="Clear search"><X className="size-4" /></button>}
              </div>
              <div className="overflow-x-auto"><Segmented value={kind} onChange={(v) => set({ kind: v || null })} options={KINDS} /></div>
              <p className="flex items-center gap-1.5 text-[11.5px] text-fg-subtle">
                <Sparkles className="size-3.5" />
                {health.data?.embeddings ? "Hybrid search: BM25 keywords + embeddings, fused with reciprocal rank fusion." : "Keyword search (BM25). Semantic embeddings are optional and currently off."}
                {" "}Authority and supersession adjust the ranking.
              </p>
            </div>
            <div className="min-h-0 flex-1 space-y-2 overflow-y-auto p-3">
              {results.isLoading && [0, 1, 2, 3].map((i) => <Skeleton key={i} className="h-20 rounded-lg" />)}
              {!results.isLoading && !items.length && (
                <EmptyState icon={<Library />} title={searching ? "No matches" : "The knowledge base is empty"}
                  description={searching ? "Try fewer or different words. Search uses the same index the agent uses." : undefined} />
              )}
              {searching && !!items.length && <p className="px-1 text-[11.5px] text-fg-subtle">{items.length} result{items.length === 1 ? "" : "s"} for “{q}”, best first</p>}
              {items.map((it) => (
                <ResultRow key={it.id} item={it} searching={searching} active={selected === it.id} onSelect={() => set({ doc: it.id })} />
              ))}
            </div>
          </div>
        )}
        {showDoc && (
          <div className="min-h-0 flex-1 overflow-y-auto bg-surface">
            {selected ? <div className="mx-auto max-w-3xl"><DocumentView id={selected} onSelect={(id) => set({ doc: id })} onBack={wide ? undefined : () => set({ doc: null })} /></div>
              : (
                <div className="flex h-full items-center justify-center p-6">
                  <Card className="max-w-md p-6 text-center">
                    <BookOpen className="mx-auto size-8 text-fg-subtle" />
                    <h2 className="mt-3 text-[15px] font-semibold">The agent's reference library</h2>
                    <p className="mt-1.5 text-[13px] text-fg-muted">
                      Policies, product docs, past bug write-ups, approved PRDs and resolutions of earlier cases. Resolver searches this
                      before answering and cites what it used. Resolved cases are added automatically, so the library grows with use.
                    </p>
                  </Card>
                </div>
              )}
          </div>
        )}
      </div>
    </>
  );
}
