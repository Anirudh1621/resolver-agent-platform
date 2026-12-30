import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Bell, BellOff, CheckCheck } from "lucide-react";
import { useState } from "react";
import { useNavigate } from "react-router";
import { Button } from "@/components/ui/button";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/overlay";
import { EmptyState } from "@/components/ui/primitives";
import { api } from "@/lib/api";
import { relativeTime } from "@/lib/format";
import { useSession } from "@/lib/session";
import { cn } from "@/lib/utils";

export function NotificationsButton() {
  const { me, publicMode } = useSession();
  const qc = useQueryClient();
  const navigate = useNavigate();
  const [open, setOpen] = useState(false);
  const q = useQuery({ queryKey: ["notifications"], queryFn: api.notifications, enabled: !!me });
  const unread = (q.data ?? []).filter((n) => !n.read).length;
  const readAll = useMutation({ mutationFn: api.readAll, onSuccess: () => qc.invalidateQueries({ queryKey: ["notifications"] }) });

  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger asChild>
        <button className="relative rounded-md p-1.5 text-fg-subtle hover:bg-surface-2 hover:text-fg" aria-label={`Notifications${unread ? `, ${unread} unread` : ""}`}>
          <Bell className="size-[17px]" />
          {unread > 0 && (
            <span className="absolute right-0.5 top-0.5 flex h-[15px] min-w-[15px] items-center justify-center rounded-full bg-accent px-1 text-2xs font-semibold text-accent-fg">
              {unread > 9 ? "9+" : unread}
            </span>
          )}
        </button>
      </PopoverTrigger>
      <PopoverContent className="w-[min(380px,calc(100vw-24px))] p-0">
        <div className="flex items-center justify-between border-b border-border px-3.5 py-2.5">
          <span className="text-sm font-semibold">Notifications</span>
          {!publicMode && (
            <Button variant="ghost" size="sm" disabled={!unread} loading={readAll.isPending} onClick={() => readAll.mutate()}>
              <CheckCheck /> Mark all read
            </Button>
          )}
        </div>
        <div className="max-h-[420px] overflow-y-auto">
          {(q.data ?? []).length === 0 ? (
            <EmptyState icon={<BellOff />} title="You're all caught up" description="Approvals, escalations and replies addressed to you or your role appear here." />
          ) : (
            (q.data ?? []).map((n) => (
              <button key={n.id}
                className={cn("flex w-full gap-2.5 border-b border-border/60 px-3.5 py-2.5 text-left last:border-0 hover:bg-surface-2",
                  !n.read && "bg-accent/[0.04]")}
                onClick={() => {
                  if (!n.read && !publicMode) api.readOne(n.id).then(() => qc.invalidateQueries({ queryKey: ["notifications"] }));
                  if (n.case_id) navigate(`/cases/${n.case_id}`);
                  setOpen(false);
                }}>
                <span className={cn("mt-1.5 size-1.5 shrink-0 rounded-full", n.read ? "bg-transparent" : "bg-accent")} />
                <span className="min-w-0 flex-1">
                  <span className="line-clamp-3 text-sm leading-snug text-fg">{n.message}</span>
                  <span className="mt-1 block text-2xs text-fg-subtle">
                    {n.case_id ? `Case #${n.case_id} · ` : ""}{n.recipient.startsWith("role:") ? `to ${n.recipient.slice(5)} role · ` : ""}{relativeTime(n.created_at)}
                  </span>
                </span>
              </button>
            ))
          )}
        </div>
      </PopoverContent>
    </Popover>
  );
}
