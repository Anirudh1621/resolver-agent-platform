import * as DialogPrimitive from "@radix-ui/react-dialog";
import { useQuery } from "@tanstack/react-query";
import { Command, defaultFilter } from "cmdk";
import {
  BarChart3, BookOpen, CornerDownLeft, FileSearch, Inbox, KanbanSquare, LayoutDashboard, Moon, Plus, Settings, ShieldCheck,
  UserRound, type LucideIcon,
} from "lucide-react";
import { useState, type ReactNode } from "react";
import { useNavigate } from "react-router";
import { CategoryBadge, StatusBadge } from "@/components/StatusBadge";
import { Kbd } from "@/components/ui/primitives";
import { api } from "@/lib/api";
import { ROLE_LABEL } from "@/lib/format";
import { useSession } from "@/lib/session";
import { useTheme } from "@/lib/theme";

function Item({ icon: Icon, children, onSelect, value, hint, keywords }:
  { icon: LucideIcon; children: ReactNode; onSelect: () => void; value: string; hint?: ReactNode; keywords?: string[] }) {
  return (
    <Command.Item value={value} onSelect={onSelect} keywords={keywords}
      className="flex h-9 cursor-default items-center gap-2.5 rounded-md px-2.5 text-[13px] text-fg-muted outline-none data-[selected=true]:bg-surface-2 data-[selected=true]:text-fg">
      <Icon className="size-[15px] shrink-0 text-fg-subtle" />
      <span className="flex min-w-0 flex-1 items-center gap-2 truncate">{children}</span>
      {hint}
    </Command.Item>
  );
}

// Always offered while typing, but scored just above zero so it sorts after every real match.
const KNOWLEDGE_SEARCH = "__search_knowledge__";
const filter = (value: string, search: string, keywords?: string[]) =>
  value === KNOWLEDGE_SEARCH ? 0.001 : defaultFilter(value, search, keywords);

const group = "px-1 [&_[cmdk-group-heading]]:px-2.5 [&_[cmdk-group-heading]]:pb-1 [&_[cmdk-group-heading]]:pt-2.5 [&_[cmdk-group-heading]]:text-[11px] [&_[cmdk-group-heading]]:font-semibold [&_[cmdk-group-heading]]:uppercase [&_[cmdk-group-heading]]:tracking-[0.06em] [&_[cmdk-group-heading]]:text-fg-subtle";

export function CommandPalette({ open, onOpenChange, onNewCase }:
  { open: boolean; onOpenChange: (o: boolean) => void; onNewCase: () => void }) {
  const navigate = useNavigate();
  const { users, me, signIn, can } = useSession();
  const { toggle, resolved } = useTheme();
  const [search, setSearch] = useState("");
  const cases = useQuery({ queryKey: ["cases"], queryFn: api.cases, enabled: open && !!me });
  const run = (fn: () => void) => {
    onOpenChange(false);
    setSearch("");
    fn();
  };
  const pages: { to: string; label: string; icon: LucideIcon }[] = [
    { to: "/", label: "Overview", icon: LayoutDashboard },
    { to: "/cases", label: "Cases", icon: Inbox },
    { to: "/approvals", label: "Approvals", icon: ShieldCheck },
    { to: "/tickets", label: "Tickets", icon: KanbanSquare },
    { to: "/knowledge", label: "Knowledge", icon: BookOpen },
    { to: "/analytics", label: "Analytics", icon: BarChart3 },
    ...(can("case.view_all") ? [{ to: "/admin", label: "Admin", icon: Settings }] : []),
  ];

  return (
    <DialogPrimitive.Root open={open} onOpenChange={onOpenChange}>
      <DialogPrimitive.Portal>
        <DialogPrimitive.Overlay className="fixed inset-0 z-50 bg-black/40 backdrop-blur-[2px] animate-fade-in" />
        <DialogPrimitive.Content className="fixed left-1/2 top-[14vh] z-50 w-[calc(100vw-24px)] max-w-[600px] -translate-x-1/2 overflow-hidden rounded-xl border border-border bg-surface shadow-pop animate-pop-in">
          <DialogPrimitive.Title className="sr-only">Command palette</DialogPrimitive.Title>
          <DialogPrimitive.Description className="sr-only">Search cases, pages and actions</DialogPrimitive.Description>
          <Command label="Command palette" loop filter={filter}>
            <div className="flex items-center gap-2 border-b border-border px-3.5">
              <FileSearch className="size-4 text-fg-subtle" />
              <Command.Input value={search} onValueChange={setSearch} autoFocus placeholder="Search cases, pages, actions…"
                className="h-12 flex-1 bg-transparent text-[14px] text-fg outline-none placeholder:text-fg-subtle" />
              <Kbd>Esc</Kbd>
            </div>
            <Command.List className="max-h-[400px] overflow-y-auto pb-1.5">
              <Command.Empty className="py-10 text-center text-[13px] text-fg-subtle">No results.</Command.Empty>
              <Command.Group heading="Actions" className={group}>
                <Item icon={Plus} value="new request" keywords={["raise request", "create case", "new case", "report a problem"]} onSelect={() => run(onNewCase)}>New request</Item>
                <Item icon={Moon} value="switch theme" keywords={["light theme", "dark theme", "light mode", "dark mode", "appearance"]} onSelect={() => run(toggle)}>
                  Switch to {resolved === "dark" ? "light" : "dark"} theme
                </Item>
              </Command.Group>
              {(cases.data ?? []).length > 0 && (
                <Command.Group heading="Cases" className={group}>
                  {(cases.data ?? []).slice(0, 40).map((c) => (
                    <Item key={c.id} icon={Inbox} value={`case ${c.id} ${c.title} ${c.status} ${c.category ?? ""}`}
                      onSelect={() => run(() => navigate(`/cases/${c.id}`))}
                      hint={<span className="hidden items-center gap-1 sm:flex"><CategoryBadge category={c.category} /><StatusBadge status={c.status} /></span>}>
                      <span className="font-mono text-[11.5px] text-fg-subtle">#{c.id}</span>
                      <span className="truncate">{c.title}</span>
                    </Item>
                  ))}
                </Command.Group>
              )}
              <Command.Group heading="Go to" className={group}>
                {pages.map((p) => (
                  <Item key={p.to} icon={p.icon} value={`go to ${p.label}`} onSelect={() => run(() => navigate(p.to))}
                    hint={<CornerDownLeft className="size-3.5 text-fg-subtle" />}>{p.label}</Item>
                ))}
              </Command.Group>
              {search.trim().length > 1 && (
                <Command.Group heading="Search" className={group}>
                  <Item icon={BookOpen} value={KNOWLEDGE_SEARCH}
                    onSelect={() => run(() => navigate(`/knowledge?q=${encodeURIComponent(search.trim())}`))}>
                    Search knowledge for “{search.trim()}”
                  </Item>
                </Command.Group>
              )}
              <Command.Group heading="Switch persona" className={group}>
                {users.filter((u) => u.id !== me?.id).map((u) => (
                  <Item key={u.id} icon={UserRound} value={`switch persona sign in as ${u.name} ${u.role} ${u.title}`}
                    onSelect={() => run(() => signIn(u.id))}
                    hint={<span className="text-[11.5px] text-fg-subtle">{ROLE_LABEL[u.role]}</span>}>
                    Sign in as {u.name}
                  </Item>
                ))}
              </Command.Group>
            </Command.List>
          </Command>
        </DialogPrimitive.Content>
      </DialogPrimitive.Portal>
    </DialogPrimitive.Root>
  );
}
