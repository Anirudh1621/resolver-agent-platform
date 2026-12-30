import { useQuery } from "@tanstack/react-query";
import {
  BarChart3, BookOpen, Check, ChevronsLeft, ChevronsRight, Inbox, KanbanSquare, LayoutDashboard, LogOut, Monitor, Moon,
  Plus, Search, Settings, ShieldCheck, Sun, UserRound, type LucideIcon,
} from "lucide-react";
import { NavLink, useNavigate } from "react-router";
import { LogoMark } from "@/components/Logo";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuLabel, DropdownMenuSeparator, DropdownMenuTrigger, Tooltip,
} from "@/components/ui/overlay";
import { Avatar, Kbd } from "@/components/ui/primitives";
import { api } from "@/lib/api";
import { ROLE_LABEL } from "@/lib/format";
import { useRealtimeStatus } from "@/lib/realtime";
import { useSession } from "@/lib/session";
import { useTheme, type ThemeChoice } from "@/lib/theme";
import { cn } from "@/lib/utils";
import { useShell } from "./shell-context";

interface NavItem {
  to: string;
  label: string;
  icon: LucideIcon;
  badge?: number;
  end?: boolean;
}

export function Sidebar({ collapsed, onToggle, onNavigate, mobile }:
  { collapsed: boolean; onToggle?: () => void; onNavigate?: () => void; mobile?: boolean }) {
  const { me, users, signIn, signOut, can, isPersona, publicMode } = useSession();
  const navigate = useNavigate();
  const { theme, setTheme } = useTheme();
  const shell = useShell();
  const live = useRealtimeStatus();
  const cases = useQuery({ queryKey: ["cases"], queryFn: api.cases, enabled: !!me });
  const approvals = useQuery({ queryKey: ["approvals"], queryFn: api.approvals, enabled: !!me });
  const active = (cases.data ?? []).filter((c) => !["resolved", "closed", "duplicate"].includes(c.status)).length;

  // Grouped by what people do: their work, what the platform has learned, running it, and their own account.
  const groups: { label: string; items: NavItem[] }[] = [
    { label: "Workspace", items: [
      { to: "/", label: "Overview", icon: LayoutDashboard, end: true },
      { to: "/cases", label: "Cases", icon: Inbox, badge: active || undefined },
      { to: "/approvals", label: "Approvals", icon: ShieldCheck, badge: approvals.data?.length || undefined },
      { to: "/tickets", label: "Tickets", icon: KanbanSquare },
    ] },
    { label: "Insights", items: [
      { to: "/knowledge", label: "Knowledge", icon: BookOpen },
      { to: "/analytics", label: "Analytics", icon: BarChart3 },
    ] },
    ...(can("case.view_all") && !publicMode ? [{ label: "Manage", items: [{ to: "/admin", label: "Admin", icon: Settings }] }] : []),
    { label: "You", items: [{ to: "/account", label: "Account", icon: UserRound }] },
  ];

  const themes: { value: ThemeChoice; label: string; icon: LucideIcon }[] = [
    { value: "light", label: "Light", icon: Sun },
    { value: "dark", label: "Dark", icon: Moon },
    { value: "system", label: "System", icon: Monitor },
  ];

  return (
    <aside className={cn("flex h-full flex-col border-r border-border bg-bg-subtle transition-[width] duration-200",
      mobile ? "w-[260px]" : collapsed ? "w-[60px]" : "w-[236px]")}>
      <div className={cn("flex h-12 items-center px-3", collapsed && !mobile ? "justify-center" : "justify-between")}>
        <NavLink to="/" className="flex items-center gap-2.5 rounded-md outline-none" onClick={onNavigate} aria-label="Resolver home">
          <LogoMark size={24} />
          {(!collapsed || mobile) && <span className="text-md font-semibold tracking-[-0.02em]">Resolver</span>}
        </NavLink>
        {!mobile && !collapsed && (
          <Tooltip content="Collapse sidebar" side="right">
            <button onClick={onToggle} className="rounded-md p-1 text-fg-subtle hover:bg-surface-2 hover:text-fg" aria-label="Collapse sidebar">
              <ChevronsLeft className="size-4" />
            </button>
          </Tooltip>
        )}
      </div>

      <div className={cn("space-y-1 px-2 pb-2", collapsed && !mobile && "flex flex-col items-center")}>
        {collapsed && !mobile ? (
          <>
            {shell.canCreate && (
              <Tooltip content="New request" side="right">
                <Button variant="primary" size="icon" onClick={() => shell.openNewCase()} aria-label="New request"><Plus /></Button>
              </Tooltip>
            )}
            <Tooltip content="Search (Ctrl K)" side="right">
              <Button variant="ghost" size="icon" onClick={shell.openPalette} aria-label="Search"><Search /></Button>
            </Tooltip>
          </>
        ) : (
          <>
            {shell.canCreate && (
              <Button variant="primary" className="w-full justify-start" onClick={() => { shell.openNewCase(); onNavigate?.(); }}>
                <Plus /> New request
              </Button>
            )}
            <button onClick={() => { shell.openPalette(); onNavigate?.(); }}
              className="flex h-8 w-full items-center gap-2 rounded-md border border-border bg-surface px-2.5 text-sm text-fg-subtle shadow-soft hover:border-border-strong">
              <Search className="size-[15px]" />
              <span className="flex-1 text-left">Search…</span>
              <Kbd>Ctrl</Kbd><Kbd>K</Kbd>
            </button>
          </>
        )}
      </div>

      <nav className="flex-1 overflow-y-auto px-2 py-1" aria-label="Main">
        {groups.map((group, gi) => (
          <div key={group.label} className={cn(gi > 0 && "mt-4")} role="group" aria-label={group.label}>
            {collapsed && !mobile
              ? gi > 0 && <div className="mx-auto mb-3 h-px w-6 bg-border" aria-hidden />
              : <div className="mb-1 px-2.5 text-2xs font-semibold uppercase tracking-[0.08em] text-fg-subtle">{group.label}</div>}
            <div className="space-y-0.5">
        {group.items.map((item) => {
          const link = (
            <NavLink key={item.to} to={item.to} end={item.end} onClick={onNavigate}
              aria-label={collapsed && !mobile ? (item.badge != null ? `${item.label} (${item.badge})` : item.label) : undefined}
              className={({ isActive }) => cn(
                "group relative flex h-8 items-center gap-2.5 rounded-md px-2.5 text-sm font-medium transition-colors",
                collapsed && !mobile && "justify-center px-0",
                isActive ? "bg-surface-3 text-fg before:absolute before:left-0 before:top-2 before:h-4 before:w-[3px] before:rounded-r-full before:bg-accent"
                  : "text-fg-muted hover:bg-surface-2 hover:text-fg")}>
              {({ isActive }) => (
                <>
                  <item.icon className={cn("size-[16px] shrink-0", isActive ? "text-accent" : "text-fg-subtle group-hover:text-fg-muted")} />
                  {(!collapsed || mobile) && <span className="flex-1 truncate">{item.label}</span>}
                  {(!collapsed || mobile) && item.badge != null && (
                    <span className="rounded bg-surface-3 px-1.5 text-2xs tabular-nums text-fg-muted group-hover:bg-surface">{item.badge}</span>
                  )}
                </>
              )}
            </NavLink>
          );
          return collapsed && !mobile ? <Tooltip key={item.to} content={item.label} side="right">{link}</Tooltip> : link;
        })}
            </div>
          </div>
        ))}
      </nav>

      <div className="border-t border-border p-2">
        {collapsed && !mobile && (
          <Tooltip content="Expand sidebar" side="right">
            <button onClick={onToggle} className="mb-1 flex h-8 w-full items-center justify-center rounded-md text-fg-subtle hover:bg-surface-2 hover:text-fg" aria-label="Expand sidebar">
              <ChevronsRight className="size-4" />
            </button>
          </Tooltip>
        )}
        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            <button className={cn("flex w-full items-center gap-2.5 rounded-md p-1.5 text-left hover:bg-surface-2 outline-none",
              collapsed && !mobile && "justify-center")}>
              <span className="sr-only">Account menu: </span>
              <span className="relative">
                <Avatar name={me?.name} id={me?.id} size={28} />
                <span className={cn("absolute -bottom-0.5 -right-0.5 size-2.5 rounded-full border-2 border-bg-subtle",
                  live === "live" ? "bg-success" : live === "connecting" ? "bg-warning" : "bg-fg-subtle")} />
              </span>
              {(!collapsed || mobile) && (
                <span className="min-w-0 flex-1">
                  <span className="block truncate text-sm font-medium text-fg">{me?.name ?? "…"}</span>
                  <span className="block truncate text-xs text-fg-subtle">{me ? `${isPersona ? "Guest · " : ""}${ROLE_LABEL[me.role]}` : ""}</span>
                </span>
              )}
            </button>
          </DropdownMenuTrigger>
          <DropdownMenuContent side="top" align="start" className="w-[260px]">
            {isPersona && (
              <div className="mx-1 mb-1 rounded-md bg-surface-2 px-2.5 py-2 text-xs text-fg-muted">
                Guest session with a demo persona. Sign out to use a registered account.
              </div>
            )}
            {isPersona && <DropdownMenuLabel>Switch persona</DropdownMenuLabel>}
            {isPersona && users.filter((u) => (u.kind ?? "demo") === "demo").map((u) => (
              <DropdownMenuItem key={u.id} onSelect={() => u.id !== me?.id && signIn(u.id)}>
                <Avatar name={u.name} id={u.id} size={20} />
                <span className="min-w-0 flex-1">
                  <span className="block truncate">{u.name}</span>
                  <span className="block truncate text-2xs text-fg-subtle">{u.title}</span>
                </span>
                {u.id === me?.id && <Check className="!text-accent" />}
              </DropdownMenuItem>
            ))}
            {isPersona && <DropdownMenuSeparator />}
            <DropdownMenuItem onSelect={() => { navigate("/account"); onNavigate?.(); }}><UserRound /> Account</DropdownMenuItem>
            <DropdownMenuSeparator />
            <DropdownMenuLabel>Theme</DropdownMenuLabel>
            {themes.map((t) => (
              <DropdownMenuItem key={t.value} onSelect={() => setTheme(t.value)}>
                <t.icon />
                <span className="flex-1">{t.label}</span>
                {theme === t.value && <Check className="!text-accent" />}
              </DropdownMenuItem>
            ))}
            <DropdownMenuSeparator />
            <DropdownMenuItem onSelect={signOut}><LogOut /> Sign out</DropdownMenuItem>
          </DropdownMenuContent>
        </DropdownMenu>
      </div>
    </aside>
  );
}
