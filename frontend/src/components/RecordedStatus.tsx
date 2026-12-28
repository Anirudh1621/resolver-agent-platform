import { AlertTriangle, CheckCircle2, Clock3, DatabaseZap } from "lucide-react";
import type { RepairStatus, StatusItem } from "@/lib/types";
import { cn } from "@/lib/utils";

const TONE = {
  done: { icon: CheckCircle2, className: "text-success", label: "Done" },
  pending: { icon: Clock3, className: "text-warning", label: "Pending" },
  attention: { icon: AlertTriangle, className: "text-danger", label: "Needs attention" },
} as const;

/** What the database says happened, written by the platform. It is shown apart from the AI's own words on purpose. */
export function RecordedStatus({ items, className }: { items: StatusItem[]; className?: string }) {
  if (!items.length) return null;
  return (
    <section aria-label="Recorded by the platform" className={cn("rounded-md border border-border bg-surface px-3 py-2", className)}>
      <h3 className="flex items-center gap-1.5 text-[11.5px] font-medium text-fg-subtle"><DatabaseZap className="size-3.5" /> Recorded by the platform</h3>
      <ul className="mt-1 space-y-0.5">
        {items.map((i) => {
          const t = TONE[i.tone];
          return (
            <li key={i.text} className="flex items-start gap-2 text-[12.5px] text-fg">
              <t.icon className={cn("mt-[3px] size-3.5 shrink-0", t.className)} aria-hidden /><span><span className="sr-only">{t.label}: </span>{i.text}</span>
            </li>
          );
        })}
      </ul>
    </section>
  );
}

const checkpoints = ["Tests", "Outcome", "Review", "Deploy", "Live check"];

export function RepairProgress({ status }: { status: RepairStatus }) {
  return (
    <section aria-label="Repair progress" className="mx-4 my-3 rounded-lg border border-border bg-surface p-3 md:mx-6">
      <div className="flex flex-wrap items-baseline justify-between gap-1">
        <h3 className="text-sm font-semibold">{status.title}</h3>
        <span className="text-xs text-fg-subtle">{status.attempt ? "Attempt #" + status.attempt : "Case record"}</span>
      </div>
      <p className="mt-1 text-[13px] text-fg-subtle">{status.detail}</p>
      {status.attempt && (
        <ol className="mt-3 grid grid-cols-5 gap-1">
          {checkpoints.map((label, i) => {
            const state = status.steps[i];
            const tone = TONE[state === "waiting" ? "pending" : state];
            return (
              <li key={label} className="flex flex-col items-center gap-1 text-center text-xs [overflow-wrap:anywhere]">
                <span className={cn("h-1 w-full rounded-full", state === "done" ? "bg-success" : state === "attention" ? "bg-danger" : "bg-border")} />
                <tone.icon className={cn("size-4", tone.className)} aria-hidden />
                <span>{label}<span className="sr-only">, {tone.label}</span></span>
              </li>
            );
          })}
        </ol>
      )}
    </section>
  );
}
