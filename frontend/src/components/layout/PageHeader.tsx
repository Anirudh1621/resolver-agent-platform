import { Menu } from "lucide-react";
import type { ReactNode } from "react";
import { NotificationsButton } from "@/components/Notifications";
import { Tooltip } from "@/components/ui/overlay";
import { useRealtimeStatus } from "@/lib/realtime";
import { cn } from "@/lib/utils";
import { useShell } from "./shell-context";

/** The top bar of every page: title or breadcrumb on the left, page actions plus global status on the right. */
export function PageHeader({ title, actions, className }: { title: ReactNode; actions?: ReactNode; className?: string }) {
  const shell = useShell();
  const live = useRealtimeStatus();
  return (
    <header className={cn("sticky top-0 z-20 flex h-12 shrink-0 items-center gap-2 border-b border-border bg-bg/85 px-3 backdrop-blur-md md:px-5", className)}>
      <button className="rounded-md p-1.5 text-fg-subtle hover:bg-surface-2 md:hidden" onClick={shell.openMobileNav} aria-label="Open navigation">
        <Menu className="size-[18px]" />
      </button>
      <div className="flex min-w-0 flex-1 items-center gap-2 text-[13.5px] font-medium text-fg">{title}</div>
      <div className="flex items-center gap-1.5">
        {actions}
        <Tooltip content={live === "live" ? "Live: updates stream from the server" : live === "connecting" ? "Connecting to live updates…" : "Live updates offline: refreshing every 20 s"}>
          <span className="hidden items-center gap-1.5 rounded-md px-2 py-1 text-[11.5px] text-fg-subtle sm:inline-flex">
            <span className={cn("size-1.5 rounded-full", live === "live" ? "bg-success" : live === "connecting" ? "bg-warning animate-pulse-dot" : "bg-fg-subtle")} />
            {live === "live" ? "Live" : live === "connecting" ? "Connecting" : "Offline"}
          </span>
        </Tooltip>
        <NotificationsButton />
      </div>
    </header>
  );
}

export function Breadcrumb({ items }: { items: ReactNode[] }) {
  return (
    <nav aria-label="Breadcrumb" className="flex min-w-0 items-center gap-1.5">
      {items.map((it, i) => (
        <span key={i} className={cn("flex min-w-0 items-center gap-1.5", i < items.length - 1 ? "text-fg-subtle" : "text-fg")}>
          {i > 0 && <span className="text-fg-subtle/60">/</span>}
          <span className="truncate">{it}</span>
        </span>
      ))}
    </nav>
  );
}
