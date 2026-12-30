import { useMutation, useQuery } from "@tanstack/react-query";
import {
  ArrowLeft, Download, FolderSearch, Link2, MoreHorizontal, PanelLeftClose, PanelLeftOpen, PanelRightClose, PanelRightOpen, Plus,
  Radio, UserRound,
} from "lucide-react";
import { useEffect, useState } from "react";
import { Group, Panel, Separator, useDefaultLayout, usePanelRef } from "react-resizable-panels";
import { Link, useNavigate, useParams, useSearchParams } from "react-router";
import { toast } from "sonner";
import { ActivityTab } from "@/components/case/ActivityTab";
import { CaseList } from "@/components/case/CaseList";
import { Conversation } from "@/components/case/Conversation";
import { FixTab } from "@/components/case/FixTab";
import { OverviewTab } from "@/components/case/OverviewTab";
import { PrdTab } from "@/components/case/PrdTab";
import { WorkTab } from "@/components/case/WorkTab";
import { Breadcrumb, PageHeader } from "@/components/layout/PageHeader";
import { useShell } from "@/components/layout/shell-context";
import { CategoryBadge, PriorityIcon, StatusBadge } from "@/components/StatusBadge";
import { Button } from "@/components/ui/button";
import { Segmented, Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/controls";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger, Tooltip } from "@/components/ui/overlay";
import { Badge, EmptyState, Kbd, Skeleton } from "@/components/ui/primitives";
import { api, ApiError, downloadText } from "@/lib/api";
import { relativeTime } from "@/lib/format";
import { isTyping, safeStorage, useDocumentTitle, useMediaQuery } from "@/lib/hooks";
import { useSession } from "@/lib/session";
import type { CaseDetail } from "@/lib/types";
import { cn } from "@/lib/utils";

const TABS = ["overview", "activity", "fix", "prd", "work"] as const;
type TabKey = (typeof TABS)[number];

function Inspector({ detail }: { detail: CaseDetail }) {
  const [params, setParams] = useSearchParams();
  const requested = params.get("tab") as TabKey | null;
  const tab: TabKey = requested && TABS.includes(requested) ? requested : "overview";
  const setTab = (t: string) => setParams((p) => { p.set("tab", t); return p; }, { replace: true });
  const pendingWork = detail.tickets.filter((t) => t.status !== "done" && t.status !== "wont_do").length
    + detail.approvals.filter((a) => a.status === "pending" && a.kind !== "prd" && a.kind !== "pr_merge").length;
  return (
    <Tabs value={tab} onValueChange={setTab} className="flex h-full min-h-0 flex-col bg-surface">
      <TabsList className="shrink-0 overflow-x-auto px-3">
        <TabsTrigger value="overview">Overview</TabsTrigger>
        <TabsTrigger value="activity" count={detail.turns.length}>Activity</TabsTrigger>
        <TabsTrigger value="fix" count={detail.attempts.length + detail.pull_requests.length}>Fix & PRs</TabsTrigger>
        <TabsTrigger value="prd" count={detail.prd ? detail.prd.version : 0}>PRD</TabsTrigger>
        <TabsTrigger value="work" count={pendingWork}>Work</TabsTrigger>
      </TabsList>
      <div className="min-h-0 flex-1 overflow-y-auto">
        <TabsContent value="overview"><OverviewTab detail={detail} /></TabsContent>
        <TabsContent value="activity"><ActivityTab detail={detail} /></TabsContent>
        <TabsContent value="fix"><FixTab detail={detail} /></TabsContent>
        <TabsContent value="prd"><PrdTab detail={detail} /></TabsContent>
        <TabsContent value="work"><WorkTab detail={detail} /></TabsContent>
      </div>
    </Tabs>
  );
}

function CaseHeader({ detail, left, right }: { detail: CaseDetail; left?: React.ReactNode; right?: React.ReactNode }) {
  const { userName } = useSession();
  const c = detail.case;
  const [fullTitle, setFullTitle] = useState(false);
  useEffect(() => setFullTitle(false), [c.id]);
  const report = useMutation({
    mutationFn: () => api.caseReport(c.id),
    onSuccess: (md) => { downloadText(`case-${c.id}-report.md`, md); toast.success("Report downloaded"); },
    onError: (e: Error) => toast.error("Export failed", { description: e.message }),
  });
  return (
    <div className="flex shrink-0 items-start gap-2 border-b border-border bg-surface px-3 py-2.5 md:px-4">
      {left}
      <div className="min-w-0 flex-1">
        <div className="flex items-start gap-2">
          <PriorityIcon priority={c.priority} className="mt-[6px] shrink-0" />
          <span className="mt-0.5 shrink-0 font-mono text-xs text-fg-subtle">#{c.id}</span>
          <h1 className="min-w-0 text-md font-semibold leading-[22px] tracking-[-0.01em] text-fg">
            {/* Long titles are clamped to two lines; a tap or click shows the whole title, also on touch screens. */}
            <button type="button" onClick={() => setFullTitle((v) => !v)} aria-expanded={fullTitle} title={fullTitle ? undefined : c.title}
              className={cn("rounded-sm text-left", !fullTitle && "line-clamp-2")}>{c.title}</button>
          </h1>
          {!!c.is_example && <Badge tone="violet" title="Seeded example to show the workflow, not real work">Example</Badge>}
        </div>
        <div className="mt-1.5 flex flex-wrap items-center gap-x-2 gap-y-1">
          <StatusBadge status={c.status} />
          <CategoryBadge category={c.classification?.category} />
          {!!c.busy && <span className="inline-flex items-center gap-1 text-xs font-medium text-accent"><Radio className="size-3 animate-pulse" />Agent working</span>}
          <span className="inline-flex items-center gap-1 text-xs text-fg-subtle"><UserRound className="size-3" />{userName(c.requester_id)}</span>
          <span className="text-xs text-fg-subtle">opened {relativeTime(c.created_at)}</span>
          {c.duplicate_of && <Link to={`/cases/${c.duplicate_of}`} className="text-xs text-accent hover:underline">duplicate of #{c.duplicate_of}</Link>}
          {c.duplicate_hidden && <span className="text-xs text-fg-subtle">linked to an existing report</span>}
        </div>
      </div>
      <DropdownMenu>
        <DropdownMenuTrigger asChild>
          <Button variant="ghost" size="icon-sm" aria-label="Case actions"><MoreHorizontal /></Button>
        </DropdownMenuTrigger>
        <DropdownMenuContent>
          <DropdownMenuItem onSelect={() => { navigator.clipboard?.writeText(window.location.href); toast.success("Link copied"); }}>
            <Link2 /> Copy link
          </DropdownMenuItem>
          <DropdownMenuItem onSelect={() => report.mutate()}><Download /> Export case report</DropdownMenuItem>
        </DropdownMenuContent>
      </DropdownMenu>
      {right}
    </div>
  );
}

function useCase(caseId?: number) {
  return useQuery({
    queryKey: ["case", caseId],
    queryFn: () => api.case(caseId!),
    enabled: !!caseId,
    retry: (n, e) => !(e instanceof ApiError && [403, 404].includes(e.status)) && n < 2,
    refetchInterval: (q) => (q.state.data?.case.busy ? 6000 : false),
  });
}

function CaseUnavailable({ error }: { error: Error }) {
  const status = error instanceof ApiError ? error.status : 0;
  return (
    <EmptyState className="h-full" icon={<FolderSearch />}
      title={status === 403 ? "You can't view this case" : status === 404 ? "Case not found" : "Could not load the case"}
      description={status === 403 ? "Requesters only see their own cases and cases they were added to. Switch persona to a PM or engineer to see all cases." : error.message}
      action={<Button asChild size="sm"><Link to="/cases">Back to cases</Link></Button>} />
  );
}

function NoCaseSelected({ count }: { count: number }) {
  const shell = useShell();
  return (
    <EmptyState className="h-full" icon={<FolderSearch />} title={count ? "Select a case" : "No cases yet"}
      description={count ? "Pick a case on the left to open its conversation, the agent's activity and any fixes, PRDs or tickets." : "Describe a problem or an idea in plain language. Resolver works out what kind of request it is and takes it from there."}
      action={<div className="flex flex-col items-center gap-3">
        {shell.canCreate && <Button variant="primary" size="sm" onClick={() => shell.openNewCase()}><Plus /> New request</Button>}
        <span className="hidden text-xs text-fg-subtle lg:block"><Kbd>[</Kbd> toggles the case list, <Kbd>]</Kbd> the inspector</span>
      </div>} />
  );
}

const sepClass = "relative w-px bg-border outline-none transition-colors data-[separator=hover]:bg-accent/60 data-[separator=active]:bg-accent data-[separator=focus]:bg-accent before:absolute before:inset-y-0 before:-left-1 before:-right-1 before:content-['']";

function DesktopWorkspace({ caseId }: { caseId?: number }) {
  const cases = useQuery({ queryKey: ["cases"], queryFn: api.cases });
  const detail = useCase(caseId);
  const listRef = usePanelRef();
  const inspectorRef = usePanelRef();
  const [listCollapsed, setListCollapsed] = useState(false);
  const [inspectorCollapsed, setInspectorCollapsed] = useState(false);
  const showInspector = !!caseId && !!detail.data;
  const layout = useDefaultLayout({ id: "resolver.cases", storage: safeStorage(), panelIds: showInspector ? ["list", "main", "inspector"] : ["list", "main"] });

  const toggle = (ref: typeof listRef) => {
    const p = ref.current;
    if (!p) return;
    if (p.isCollapsed()) p.expand();
    else p.collapse();
  };
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (isTyping(e) || e.metaKey || e.ctrlKey || e.altKey) return;
      if (e.key === "[") toggle(listRef);
      if (e.key === "]") toggle(inspectorRef);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  });

  const listToggle = (
    <Tooltip content={<span className="flex items-center gap-1.5">{listCollapsed ? "Show" : "Hide"} case list <Kbd>[</Kbd></span>}>
      <Button variant="ghost" size="icon-sm" onClick={() => toggle(listRef)} aria-label="Toggle case list">
        {listCollapsed ? <PanelLeftOpen /> : <PanelLeftClose />}
      </Button>
    </Tooltip>
  );
  const inspectorToggle = (
    <Tooltip content={<span className="flex items-center gap-1.5">{inspectorCollapsed ? "Show" : "Hide"} inspector <Kbd>]</Kbd></span>}>
      <Button variant="ghost" size="icon-sm" onClick={() => toggle(inspectorRef)} aria-label="Toggle inspector">
        {inspectorCollapsed ? <PanelRightOpen /> : <PanelRightClose />}
      </Button>
    </Tooltip>
  );

  return (
    <Group orientation="horizontal" id="resolver.cases" defaultLayout={layout.defaultLayout} onLayoutChanged={layout.onLayoutChanged}
      className="min-h-0 flex-1">
      <Panel id="list" panelRef={listRef} defaultSize="22" minSize="16" maxSize="36" collapsible collapsedSize="0"
        onResize={(s) => setListCollapsed(s.asPercentage === 0)}>
        <CaseList cases={cases.data ?? []} loading={cases.isLoading} activeId={caseId} />
      </Panel>
      <Separator className={sepClass} />
      <Panel id="main" minSize="30">
        {!caseId ? <NoCaseSelected count={cases.data?.length ?? 0} />
          : detail.error ? <CaseUnavailable error={detail.error} />
            : !detail.data ? <div className="space-y-3 p-5"><Skeleton className="h-12" /><Skeleton className="h-40" /><Skeleton className="h-24" /></div>
              : (
                <div className="flex h-full min-h-0 flex-col">
                  <CaseHeader detail={detail.data} left={<div className="pt-0.5">{listToggle}</div>} right={inspectorToggle} />
                  <div className="min-h-0 flex-1"><Conversation detail={detail.data} /></div>
                </div>
              )}
      </Panel>
      {showInspector && <Separator className={sepClass} />}
      {showInspector && (
        <Panel id="inspector" panelRef={inspectorRef} defaultSize="33" minSize="26" maxSize="55" collapsible collapsedSize="0"
          onResize={(s) => setInspectorCollapsed(s.asPercentage === 0)} className="border-l-0">
          <Inspector detail={detail.data!} />
        </Panel>
      )}
    </Group>
  );
}

function MobileWorkspace({ caseId }: { caseId?: number }) {
  const cases = useQuery({ queryKey: ["cases"], queryFn: api.cases, enabled: !caseId });
  const detail = useCase(caseId);
  const [params] = useSearchParams();
  // A link to a specific tab (from a notification or the palette) opens the details, not the conversation.
  const [pane, setPane] = useState<"chat" | "details">(() => (params.get("tab") ? "details" : "chat"));
  const navigate = useNavigate();
  if (!caseId) return <div className="min-h-0 flex-1"><CaseList cases={cases.data ?? []} loading={cases.isLoading} /></div>;
  if (detail.error) return <CaseUnavailable error={detail.error} />;
  if (!detail.data) return <div className="space-y-3 p-4"><Skeleton className="h-12" /><Skeleton className="h-56" /></div>;
  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <CaseHeader detail={detail.data}
        left={<Button variant="ghost" size="icon-sm" onClick={() => navigate("/cases")} aria-label="Back to cases"><ArrowLeft /></Button>} />
      <div className="shrink-0 border-b border-border bg-surface px-3 py-2">
        <Segmented value={pane} onChange={setPane} className="flex w-full [&>button]:flex-1"
          options={[{ value: "chat", label: "Conversation" }, { value: "details", label: "Details & activity" }]} />
      </div>
      <div className={cn("min-h-0 flex-1", pane !== "chat" && "hidden")}><Conversation detail={detail.data} /></div>
      <div className={cn("min-h-0 flex-1", pane !== "details" && "hidden")}><Inspector detail={detail.data} /></div>
    </div>
  );
}

export default function Cases() {
  const { id } = useParams();
  const caseId = id && /^\d+$/.test(id) ? Number(id) : undefined;
  const desktop = useMediaQuery("(min-width: 1024px)");
  const shell = useShell();
  const cached = useQuery({ queryKey: ["case", caseId], queryFn: () => api.case(caseId!), enabled: false });
  useDocumentTitle(caseId ? `#${caseId} ${cached.data?.case.title ?? ""}`.trim() : "Cases");

  return (
    <>
      <PageHeader
        title={<Breadcrumb items={caseId ? [<Link key="c" to="/cases" className="hover:text-fg">Cases</Link>, `#${caseId}`] : ["Cases"]} />}
        actions={shell.canCreate && <Button size="sm" variant="primary" onClick={() => shell.openNewCase()} className="md:hidden"><Plus /> New request</Button>} />
      {desktop ? <DesktopWorkspace caseId={caseId} /> : <MobileWorkspace caseId={caseId} />}
    </>
  );
}
