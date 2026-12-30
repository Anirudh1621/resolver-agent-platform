import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  AlarmClock, Bot, Check, ChevronRight, Cpu, Database, FlaskConical, KeyRound, Lock, RefreshCw, RotateCcw, Search, Server, ShieldAlert,
  Users, X, Zap,
} from "lucide-react";
import { Fragment, useEffect, useState } from "react";
import { Link, useSearchParams } from "react-router";
import { toast } from "sonner";
import { CodeBlock } from "@/components/Code";
import { PageHeader } from "@/components/layout/PageHeader";
import { Button } from "@/components/ui/button";
import { Select, Switch, Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/controls";
import { Input, Label } from "@/components/ui/input";
import { Dialog, DialogContent, Tooltip } from "@/components/ui/overlay";
import { Badge, Card, CardHeader, EmptyState, Skeleton, Stat } from "@/components/ui/primitives";
import { api } from "@/lib/api";
import { absoluteTime, compact, duration, humanize, logTime, ms, relativeTime, ROLE_LABEL } from "@/lib/format";
import { useDocumentTitle } from "@/lib/hooks";
import { useSession } from "@/lib/session";
import type { AuditEntry } from "@/lib/types";
import { cn } from "@/lib/utils";

const RISK_TONE = { read: "neutral", case_write: "info", sandbox_write: "violet", external_write: "warning" } as const;

function LoadError({ error }: { error: Error }) {
  return <EmptyState icon={<Lock />} title="Could not load this section" description={error.message} />;
}

const LOCKED_TEXT = "Registered accounts use this installation, so the demo administrator cannot change installation-wide settings. Sign in as a registered administrator.";

function NoPermission({ what, perm }: { what: string; perm?: string }) {
  const { me, isPersona } = useSession();
  if (perm && me?.locked_permissions?.includes(perm)) {
    // The reason is stated once at the top of the tab; each card only says who can use it.
    return <p className="flex items-center gap-1.5 text-sm text-fg-subtle"><Lock className="size-3.5 shrink-0" /> Registered administrators only, because registered accounts use this installation.</p>;
  }
  return <EmptyState icon={<Lock />} title="Admin only" description={`${what} requires the administrator role.${isPersona ? " Switch persona to Platform Admin from the account menu." : ""}`} />;
}

// ------------------------------------------------------------------ system

function SystemTab() {
  const sys = useQuery({ queryKey: ["system"], queryFn: api.system, refetchInterval: 15_000 });
  if (sys.error) return <LoadError error={sys.error} />;
  if (!sys.data) return <div className="grid gap-3 sm:grid-cols-4">{[0, 1, 2, 3].map((i) => <Skeleton key={i} className="h-24 rounded-lg" />)}</div>;
  const s = sys.data;
  return (
    <div className="space-y-4">
      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <Stat label="Uptime" value={duration(s.uptime_s)} icon={<Server />} hint={`Python ${s.python}`} />
        <Stat label="Database" value={`${(s.db_bytes / 1_048_576).toFixed(1)} MB`} icon={<Database />} hint={`SQLite, ${compact(s.tables.audit_log)} audit rows`} />
        <Stat label="Background worker" value={s.worker_running ? "Running" : s.worker_enabled === false ? "Off" : "Stopped"}
          tone={s.worker_running ? "success" : s.worker_enabled === false ? undefined : "warning"} icon={<AlarmClock />}
          hint={s.worker_enabled === false ? "BACKGROUND_WORKERS=false: no automatic follow-ups or retries" : `follow-ups every ${s.followup_interval_s}s`} />
        <Stat label="Live clients" value={s.live_clients} icon={<Zap />} hint="open real-time streams" />
      </div>
      <div className="grid gap-4 lg:grid-cols-2">
        <Card>
          <CardHeader icon={<Bot />} title="Agent limits" description="Guardrails enforced by code, not by the prompt." />
          <dl className="grid grid-cols-2 gap-px border-t border-border bg-border text-sm">
            {Object.entries(s.agent).map(([k, v]) => (
              <div key={k} className="bg-surface px-4 py-2.5">
                <dt className="text-fg-subtle">{humanize(k)}</dt>
                <dd className="mt-0.5 font-medium tabular-nums">{typeof v === "boolean" ? (v ? "On" : "Off") : v.toLocaleString()}</dd>
              </div>
            ))}
          </dl>
        </Card>
        <Card>
          <CardHeader icon={<Database />} title="Records" description="Row counts per table." />
          <dl className="grid grid-cols-3 gap-px border-t border-border bg-border text-sm">
            {Object.entries(s.tables).map(([k, v]) => (
              <div key={k} className="bg-surface px-4 py-2.5">
                <dt className="truncate text-fg-subtle">{k}</dt>
                <dd className="mt-0.5 font-medium tabular-nums">{v.toLocaleString()}</dd>
              </div>
            ))}
          </dl>
        </Card>
      </div>
      {!!s.busy_cases.length && (
        <Card className="p-4 text-sm">
          <p className="font-medium">Cases with a turn in progress</p>
          <ul className="mt-1.5 space-y-1">{s.busy_cases.map((c) => <li key={c.id}><Link to={`/cases/${c.id}`} className="text-accent hover:underline">#{c.id} {c.title}</Link></li>)}</ul>
        </Card>
      )}
    </div>
  );
}

// ------------------------------------------------------------------ model

function ModelTab() {
  const { can } = useSession();
  const qc = useQueryClient();
  const sys = useQuery({ queryKey: ["system"], queryFn: api.system });
  const [load, setLoad] = useState(false);
  const models = useQuery({ queryKey: ["models"], queryFn: api.models, enabled: load && can("settings.manage"), retry: false, staleTime: 5 * 60_000 });
  const [choice, setChoice] = useState("");
  const [custom, setCustom] = useState("");
  const setModel = useMutation({
    mutationFn: (m: string) => api.setModel(m),
    onSuccess: (r) => { toast.success(`Model switched to ${r.model}`, { description: "Applies to the next agent turn, until the server restarts." }); qc.invalidateQueries({ queryKey: ["system"] }); qc.invalidateQueries({ queryKey: ["health"] }); },
    onError: (e: Error) => toast.error("Model not changed", { description: e.message }),
  });
  const llm = sys.data?.llm;
  const emb = sys.data?.embeddings;
  return (
    <div className="grid gap-4 lg:grid-cols-2">
      <Card>
        <CardHeader icon={<Cpu />} title="Language model" description="Any OpenAI-compatible endpoint. Provider presets: free tiers or local." />
        {llm ? (
          <div className="space-y-3 border-t border-border px-4 py-3.5 text-sm">
            <div className="grid grid-cols-2 gap-3">
              <div><p className="text-fg-subtle">Provider</p><p className="font-medium">{llm.provider}</p></div>
              <div><p className="text-fg-subtle">Model</p><p className="font-mono font-medium">{llm.model}</p></div>
              <div className="col-span-2"><p className="text-fg-subtle">Endpoint</p><p className="break-all font-mono text-xs">{llm.base_url}</p></div>
              <div><p className="text-fg-subtle">API key</p><p className="flex items-center gap-1 font-medium">
                <KeyRound className="size-3.5" />{llm.configured ? "Configured (never sent to the browser)" : "Missing"}</p></div>
              <div><p className="text-fg-subtle">Pacing · timeout</p><p className="font-medium">{llm.min_interval_s}s between calls · {llm.timeout_s}s</p></div>
              <div><p className="text-fg-subtle">Retries</p><p className="font-medium">{llm.max_retries} with backoff</p></div>
              <div><p className="text-fg-subtle">Pricing per 1M tokens</p><p className="font-medium">${llm.cost_per_mtok_in} in / ${llm.cost_per_mtok_out} out</p></div>
            </div>
            <p className="text-fg-subtle">Presets: {llm.presets.join(", ")}. Change provider and key in the environment (.env).</p>
          </div>
        ) : <Skeleton className="m-4 h-40" />}
      </Card>
      <Card>
        <CardHeader icon={<RefreshCw />} title="Switch model at runtime" description="Useful when a free-tier model is rate-limited. Audited; resets on restart." />
        <div className="space-y-3 border-t border-border px-4 py-3.5">
          {!can("settings.manage") ? <NoPermission what="Switching the model" perm="settings.manage" /> : (
            <>
              {!load ? (
                <Button size="sm" onClick={() => setLoad(true)}><Search /> Load available models from the provider</Button>
              ) : models.isLoading ? <Skeleton className="h-9" />
                : models.error ? <p className="text-sm text-danger">{(models.error as Error).message}</p>
                  : (
                    <div className="flex gap-2">
                      <Select value={choice} onValueChange={setChoice} placeholder={`${models.data?.models.length} models available`} className="flex-1"
                        ariaLabel="Model" options={(models.data?.models ?? []).map((m) => ({ value: m, label: <span className="font-mono text-xs">{m}</span> }))} />
                      <Button variant="primary" disabled={!choice} loading={setModel.isPending} onClick={() => setModel.mutate(choice)}>Switch</Button>
                    </div>
                  )}
              <div>
                <Label htmlFor="custom-model">Or enter a model id</Label>
                <div className="flex gap-2">
                  <Input id="custom-model" value={custom} onChange={(e) => setCustom(e.target.value)} placeholder="e.g. gemini-2.5-flash" className="font-mono" />
                  <Button disabled={!custom.trim()} loading={setModel.isPending} onClick={() => setModel.mutate(custom.trim())}>Apply</Button>
                </div>
              </div>
            </>
          )}
        </div>
      </Card>
      <Card className="lg:col-span-2">
        <CardHeader icon={<FlaskConical />} title="Semantic retrieval" description="Optional embeddings for hybrid knowledge search. Off by default to stay within free-tier quotas." />
        <div className="flex flex-wrap items-center gap-3 border-t border-border px-4 py-3 text-sm">
          <Badge tone={emb?.enabled ? "success" : "neutral"} dot>{emb?.enabled ? "Enabled" : "Disabled"}</Badge>
          {emb?.model && <span className="font-mono">{emb.model}</span>}
          {emb?.cooling_down && <Badge tone="warning">cooling down after an error</Badge>}
          {emb?.last_error && <span className="text-danger">{emb.last_error}</span>}
          <span className="text-fg-subtle">Set EMBEDDINGS_ENABLED=true to fuse embeddings with BM25. Failures fall back to keyword search automatically.</span>
        </div>
      </Card>
    </div>
  );
}

// ------------------------------------------------------------------ confirmation

interface Pending { title: string; body: string; action: string; danger?: boolean; run: () => void }

/** Asks once before an operation that is hard to undo or affects other people. */
function ConfirmDialog({ pending, onClose }: { pending: Pending | null; onClose: () => void }) {
  return (
    <Dialog open={!!pending} onOpenChange={(open) => !open && onClose()}>
      {pending && (
        <DialogContent title={pending.title} footer={<>
          <Button variant="ghost" onClick={onClose}>Cancel</Button>
          <Button variant={pending.danger ? "danger" : "primary"} onClick={() => { pending.run(); onClose(); }}>{pending.action}</Button>
        </>}>
          <p className="text-sm text-fg-muted">{pending.body}</p>
        </DialogContent>
      )}
    </Dialog>
  );
}

// ------------------------------------------------------------------ accounts

const ROLE_OPTIONS = (["requester", "finance", "pm", "engineer", "compliance", "admin"] as const).map((r) => ({ value: r, label: ROLE_LABEL[r] }));

function AccountsTab() {
  const { can, me } = useSession();
  const qc = useQueryClient();
  const admin = can("*");
  const list = useQuery({ queryKey: ["accounts"], queryFn: api.accounts, enabled: admin });
  const [pending, setPending] = useState<Pending | null>(null);
  const update = useMutation({
    mutationFn: ({ id, body }: { id: string; body: { role?: string; disabled?: boolean } }) => api.updateAccount(id, body),
    onSuccess: () => {
      toast.success("Account updated");
      qc.invalidateQueries({ queryKey: ["accounts"] });
      qc.invalidateQueries({ queryKey: ["users"] });
    },
    onError: (e: Error) => toast.error(e.message),
  });
  if (!admin) return <NoPermission what="Managing accounts" />;
  if (me?.kind !== "account") {
    return <EmptyState icon={<Lock />} title="Registered administrators only"
      description="Accounts are managed by an administrator who signs in with a password. The demo administrator cannot see or change registered accounts." />;
  }
  if (list.error) return <LoadError error={list.error} />;
  if (!list.data) return <Skeleton className="h-48 rounded-lg" />;
  return (
    <Card>
      <CardHeader icon={<Users />} title="Registered accounts"
        description="New accounts are requesters. Assign another role here; the change applies on the next request. Disabling an account signs it out everywhere." />
      {!list.data.length ? (
        <EmptyState icon={<Users />} title="No registered accounts yet" description="People appear here after they create an account on the sign-in screen." />
      ) : (
        <div className="overflow-x-auto">
          <table className="w-full text-sm">
            <thead className="text-left text-xs uppercase tracking-[0.06em] text-fg-subtle">
              <tr><th className="px-4 py-2 font-semibold">Person</th><th className="px-4 py-2 font-semibold">Department</th>
                <th className="px-4 py-2 font-semibold">Role</th><th className="px-4 py-2 font-semibold">Active</th></tr>
            </thead>
            <tbody>
              {list.data.map((a) => (
                <tr key={a.id} className="border-t border-border">
                  <td className="px-4 py-2">
                    <div className="font-medium text-fg">{a.name}</div>
                    <div className="text-xs text-fg-subtle">{a.email} · since {absoluteTime(a.created_at)}</div>
                  </td>
                  <td className="px-4 py-2 text-fg-muted">{a.department || "-"}</td>
                  <td className="px-4 py-2">
                    {a.id === me?.id ? <Badge>{ROLE_LABEL[a.role]} (you)</Badge> : (
                      <Select size="sm" value={a.role} options={ROLE_OPTIONS} ariaLabel={`Role of ${a.name}`}
                        onValueChange={(role) => role === "admin"
                          ? setPending({ title: `Make ${a.name} an administrator?`, action: "Make administrator",
                            body: "Administrators can manage every account, change roles, see all cases and change platform settings.",
                            run: () => update.mutate({ id: a.id, body: { role } }) })
                          : update.mutate({ id: a.id, body: { role } })} />
                    )}
                  </td>
                  <td className="px-4 py-2">
                    <Switch checked={!a.disabled} disabled={a.id === me?.id} aria-label={`${a.name} may sign in`}
                      onCheckedChange={(on) => on ? update.mutate({ id: a.id, body: { disabled: false } })
                        : setPending({ title: `Disable ${a.name}'s account?`, action: "Disable account", danger: true,
                          body: "They are signed out everywhere and cannot sign in until the account is enabled again. Their cases are kept.",
                          run: () => update.mutate({ id: a.id, body: { disabled: true } }) })} />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <ConfirmDialog pending={pending} onClose={() => setPending(null)} />
    </Card>
  );
}

// ------------------------------------------------------------------ roles

function RolesTab() {
  const roles = useQuery({ queryKey: ["roles"], queryFn: api.roles, staleTime: Infinity });
  if (!roles.data) return <Skeleton className="h-80 rounded-lg" />;
  const r = roles.data;
  return (
    <div className="space-y-4">
      <Card>
        <CardHeader icon={<Users />} title="Role permissions" description="Enforced on every API request. The UI hides what a role cannot do, but the server is the authority." />
        <div className="overflow-x-auto border-t border-border">
          <table className="w-full text-sm">
            <thead>
              <tr className="border-b border-border">
                <th className="sticky left-0 bg-surface px-4 py-2 text-left font-medium text-fg-subtle">Permission</th>
                {r.roles.map((x) => (
                  <th key={x.role} className="px-3 py-2 text-center font-medium">
                    <Tooltip content={x.description}><span>{ROLE_LABEL[x.role] ?? x.role}</span></Tooltip>
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {r.permissions.map((p) => (
                <tr key={p} className="border-b border-border/60">
                  <td className="sticky left-0 bg-surface px-4 py-1.5 font-mono text-xs">{p}</td>
                  {r.roles.map((x) => {
                    const has = x.all || x.permissions.includes(p);
                    return <td key={x.role} className="px-3 py-1.5 text-center">{has ? <Check className="mx-auto size-4 text-success" /> : <X className="mx-auto size-3.5 text-fg-subtle/40" />}</td>;
                  })}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </Card>
      <Card>
        <CardHeader icon={<Bot />} title="Agent tools" description="What the AI itself may do. Every tool has a risk level; none can write to production. Merging and deploying happen only through a human approval." />
        <div className="grid gap-px border-t border-border bg-border sm:grid-cols-2">
          {r.agent_tools.map((t) => (
            <div key={t.name} className="bg-surface px-4 py-2.5">
              <div className="flex items-center gap-2">
                <span className="font-mono text-xs font-medium">{t.name}</span>
                <Badge tone={RISK_TONE[t.risk as keyof typeof RISK_TONE] ?? "neutral"}>{t.risk.replace("_", " ")}</Badge>
                {!t.enabled && <Badge tone="danger">disabled</Badge>}
              </div>
              <p className="mt-1 text-xs text-fg-muted">{t.description}</p>
            </div>
          ))}
        </div>
      </Card>
    </div>
  );
}

// ------------------------------------------------------------------ audit

function AuditTab() {
  const { userName } = useSession();
  const [action, setAction] = useState("");
  const [caseId, setCaseId] = useState("");
  const [failed, setFailed] = useState(false);
  const [debounced, setDebounced] = useState({ action: "", caseId: "" });
  const [open, setOpen] = useState<AuditEntry | null>(null);
  useEffect(() => {
    const id = window.setTimeout(() => setDebounced({ action: action.trim(), caseId: caseId.trim() }), 300);
    return () => window.clearTimeout(id);
  }, [action, caseId]);
  const audit = useInfiniteQuery({
    queryKey: ["audit", debounced, failed],
    queryFn: ({ pageParam }) => api.audit({ action: debounced.action, case_id: /^\d+$/.test(debounced.caseId) ? debounced.caseId : "", failed_only: failed, before_id: pageParam, limit: 100 }),
    initialPageParam: undefined as number | undefined,
    getNextPageParam: (last) => (last.length === 100 ? last[last.length - 1].id : undefined),
  });
  const rows = audit.data?.pages.flat() ?? [];
  return (
    <Card>
      <div className="flex flex-wrap items-center gap-2 border-b border-border px-4 py-3">
        <Input value={action} onChange={(e) => setAction(e.target.value)} placeholder="Action prefix: tool., case., approval…" className="w-full font-mono text-sm sm:w-64" aria-label="Filter by action" />
        <Input value={caseId} onChange={(e) => setCaseId(e.target.value)} placeholder="Case #" className="w-24" inputMode="numeric" aria-label="Filter by case" />
        <label className="flex items-center gap-2 text-sm text-fg-muted"><Switch checked={failed} onCheckedChange={setFailed} />Failures only</label>
        <span className="ml-auto text-xs text-fg-subtle">{rows.length} entries · append-only</span>
      </div>
      {audit.isLoading ? <Skeleton className="m-4 h-64" /> : !rows.length ? <EmptyState icon={<Search />} title="No matching entries" /> : (
        <div className="overflow-x-auto">
          <table className="w-full text-sm">
            <thead className="text-left text-2xs uppercase tracking-[0.05em] text-fg-subtle">
              <tr className="border-b border-border"><th className="px-4 py-2 font-medium">Time</th><th className="px-2 py-2 font-medium">Actor</th>
                <th className="px-2 py-2 font-medium">Action</th><th className="px-2 py-2 font-medium">Case</th><th className="px-2 py-2 text-right font-medium">Latency</th><th className="px-4 py-2" /></tr>
            </thead>
            <tbody>
              {rows.map((a) => (
                <tr key={a.id} onClick={() => setOpen(a)} className={cn("cursor-pointer border-b border-border/60 hover:bg-surface-2/60", !a.ok && "bg-danger/[0.04]")}>
                  <td className="whitespace-nowrap px-4 py-1.5 tabular-nums text-fg-muted" title={relativeTime(a.ts)}>{logTime(a.ts)}</td>
                  <td className="whitespace-nowrap px-2 py-1.5">{a.actor_type === "agent" ? <span className="text-accent">Resolver</span> : a.actor_type === "user" ? userName(a.actor_id) : <span className="text-fg-subtle">system</span>}</td>
                  <td className="px-2 py-1.5 font-mono text-xs">
                    <span className="flex items-center gap-1.5">{!a.ok && <ShieldAlert className="size-3.5 text-danger" />}{a.action}</span>
                  </td>
                  <td className="px-2 py-1.5">{a.case_id ? <Link to={`/cases/${a.case_id}`} onClick={(e) => e.stopPropagation()} className="text-accent hover:underline">#{a.case_id}</Link> : "-"}</td>
                  <td className="px-2 py-1.5 text-right tabular-nums text-fg-subtle">{a.latency_ms != null ? ms(a.latency_ms) : ""}</td>
                  <td className="px-4 py-1.5 text-right"><ChevronRight className="ml-auto size-3.5 text-fg-subtle" /></td>
                </tr>
              ))}
            </tbody>
          </table>
          {audit.hasNextPage && (
            <div className="p-3 text-center"><Button size="sm" loading={audit.isFetchingNextPage} onClick={() => audit.fetchNextPage()}>Load older entries</Button></div>
          )}
        </div>
      )}
      <Dialog open={!!open} onOpenChange={(o) => !o && setOpen(null)}>
        <DialogContent className="max-w-2xl" title={open ? `${open.action} · #${open.id}` : ""} description={open ? `${absoluteTime(open.ts)} · ${open.actor_type} ${open.actor_id ?? ""}${open.turn_id ? ` · turn ${open.turn_id}` : ""}` : ""}>
          {open && <CodeBlock code={JSON.stringify(open.details, null, 2)} language="json" title="details" maxHeight={460} wrap />}
        </DialogContent>
      </Dialog>
    </Card>
  );
}

// ------------------------------------------------------------------ demo

function DemoTab() {
  const { can, me } = useSession();
  const qc = useQueryClient();
  // The fault list is admin-only on the server too (faults.manage), so other roles do not request it.
  const faults = useQuery({ queryKey: ["faults"], queryFn: api.faults, enabled: can("faults.manage"), retry: false });
  const [hours, setHours] = useState("24");
  const toggle = useMutation({
    mutationFn: ({ name, enabled }: { name: string; enabled: boolean }) => api.setFault(name, enabled),
    onSuccess: (_, v) => { toast(v.enabled ? `Fault “${v.name}” injected` : `Fault “${v.name}” cleared`); qc.invalidateQueries({ queryKey: ["faults"] }); qc.invalidateQueries({ queryKey: ["overview"] }); },
    onError: (e: Error) => toast.error("Fault not changed", { description: e.message }),
  });
  const followups = useMutation({
    mutationFn: () => api.runFollowups(Number(hours) || 0),
    onSuccess: (r) => toast.success("Follow-up sweep finished", { description: `${r.followups} follow-ups fired · ${r.reminders} approval reminders · ${r.retries} retries` }),
    onError: (e: Error) => toast.error("Sweep failed", { description: e.message }),
  });
  const reset = useMutation({
    mutationFn: api.resetSandbox,
    onSuccess: () => toast.success("Sample service reset", { description: "The planted bugs are back, ready for a fresh demonstration." }),
    onError: (e: Error) => toast.error("Reset failed", { description: e.message }),
  });
  const admin = can("faults.manage");
  const [confirmReset, setConfirmReset] = useState(false);
  return (
    <div className="grid gap-4 lg:grid-cols-2">
      <p className="rounded-md border border-warning/30 bg-warning/10 px-3 py-2 text-sm text-fg lg:col-span-2">
        {me?.locked_permissions?.length ? LOCKED_TEXT
          : "These controls change shared state: faults, follow-ups and the sample service affect everyone using this installation."}
      </p>
      <Card className="lg:row-span-2">
        <CardHeader icon={<ShieldAlert />} title="Fault injection" description="Break things on purpose and watch the agent degrade gracefully: retries, honest errors and escalation instead of guessing. Faults switch themselves off after a while, so a demo is never left broken." />
        <div className="divide-y divide-border border-t border-border">
          {!can("faults.manage") ? null : faults.data?.map((f) => (
            <label key={f.name} className={cn("flex items-start gap-3 px-4 py-3", admin && "cursor-pointer")}>
              <div className="min-w-0 flex-1">
                <p className="font-mono text-sm font-medium">{f.name}</p>
                <p className="mt-0.5 text-xs text-fg-muted">{f.description}</p>
                {f.enabled && f.expires_at && (
                  <p className="mt-1 text-xs text-warning">Active · switches itself off {relativeTime(f.expires_at)}</p>
                )}
              </div>
              <Switch checked={f.enabled} disabled={!admin || toggle.isPending} onCheckedChange={(v) => toggle.mutate({ name: f.name, enabled: v })} aria-label={f.name} />
            </label>
          )) ?? <Skeleton className="m-4 h-48" />}
        </div>
        {!admin && <p className="flex items-center gap-1.5 px-4 py-3 text-sm text-fg-subtle"><Lock className="size-3.5" />{me?.locked_permissions?.includes("faults.manage")
          ? "Registered administrators only." : "Only the administrator can view and toggle faults."}</p>}
      </Card>
      <Card>
        <CardHeader icon={<AlarmClock />} title="Run follow-ups now" description="Fires due follow-ups, approval reminders and agent retries. Optionally pretend time has passed." />
        <div className="flex flex-wrap items-end gap-2 border-t border-border px-4 py-3.5">
          {can("followups.run") ? (
            <>
              <div>
                <Label htmlFor="advance">Advance clock by</Label>
                <Select value={hours} onValueChange={setHours} className="w-[150px]" ariaLabel="Advance clock" options={[
                  { value: "0", label: "No time travel" }, { value: "24", label: "24 hours" }, { value: "72", label: "3 days" }, { value: "168", label: "7 days" }]} />
              </div>
              <Button variant="primary" loading={followups.isPending} onClick={() => followups.mutate()}><AlarmClock /> Run sweep</Button>
            </>
          ) : <NoPermission what="Running the follow-up sweep" perm="followups.run" />}
        </div>
      </Card>
      <Card>
        <CardHeader icon={<RotateCcw />} title="Reset the sample service" description="Restores the production copy of the sample collections service with its planted defects, so bug scenarios can be replayed." />
        <div className="border-t border-border px-4 py-3.5">
          {can("sandbox.reset") ? <Button variant="danger-ghost" loading={reset.isPending} onClick={() => setConfirmReset(true)}><RotateCcw /> Reset sample service</Button>
            : <NoPermission what="Resetting the sample service" perm="sandbox.reset" />}
        </div>
      </Card>
      <ConfirmDialog onClose={() => setConfirmReset(false)} pending={confirmReset ? {
        title: "Reset the sample service?", action: "Reset", danger: true, run: () => reset.mutate(),
        body: "This discards every change made to the sample service, including merged fixes, and restores the planted defects." } : null} />
    </div>
  );
}

const ADMIN_TABS = ["system", "model", "accounts", "roles", "audit", "demo"];

export default function Admin() {
  useDocumentTitle("Admin");
  const { can, publicMode } = useSession();
  const [params, setParams] = useSearchParams();
  if (publicMode) {
    return (
      <>
        <PageHeader title="Admin" />
        <div className="flex-1 overflow-y-auto px-4 py-10">
          <EmptyState icon={<Lock />} title="Switched off on the public demo"
            description="The admin area, the audit log, the model settings and the demo controls are not available here. Run Resolver locally to explore them." />
        </div>
      </>
    );
  }
  if (!can("case.view_all")) {
    // The server refuses these endpoints for this role; say so instead of showing loading placeholders.
    return (
      <>
        <PageHeader title="Admin" />
        <div className="flex-1 overflow-y-auto px-4 py-10">
          <EmptyState icon={<Lock />} title="No access"
            description="The admin area is for platform staff: product, engineering, compliance and administrators. Switch persona from the account menu to explore it." />
        </div>
      </>
    );
  }
  const tab = ADMIN_TABS.includes(params.get("tab") ?? "") ? params.get("tab")! : "system";
  return (
    <>
      <PageHeader title="Admin" />
      <div className="flex-1 overflow-y-auto">
        <div className="mx-auto max-w-[1180px] px-4 py-6 md:px-6">
          <h1 className="text-xl font-semibold tracking-[-0.02em]">Platform administration</h1>
          <p className="mt-1 text-sm text-fg-muted">System health, model configuration, access control, the full audit trail and demonstration controls.</p>
          <Tabs value={tab} onValueChange={(t) => setParams({ tab: t }, { replace: true })} className="mt-5">
            <TabsList className="mb-5 overflow-x-auto">
              <TabsTrigger value="system">System</TabsTrigger>
              <TabsTrigger value="model">Model</TabsTrigger>
              <TabsTrigger value="accounts">Accounts</TabsTrigger>
              <TabsTrigger value="roles">Roles & permissions</TabsTrigger>
              <TabsTrigger value="audit">Audit log</TabsTrigger>
              <TabsTrigger value="demo">Demo controls</TabsTrigger>
            </TabsList>
            {[["system", SystemTab], ["model", ModelTab], ["accounts", AccountsTab], ["roles", RolesTab], ["audit", AuditTab], ["demo", DemoTab]].map(([k, C]) => {
              const Comp = C as () => React.JSX.Element;
              return <TabsContent key={k as string} value={k as string}><Fragment><Comp /></Fragment></TabsContent>;
            })}
          </Tabs>
        </div>
      </div>
    </>
  );
}
