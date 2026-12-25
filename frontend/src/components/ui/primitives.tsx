import type { HTMLAttributes, ReactNode } from "react";
import { cn } from "@/lib/utils";
import { initials } from "@/lib/format";

export type Tone = "neutral" | "accent" | "success" | "warning" | "danger" | "info" | "violet";

const toneClass: Record<Tone, string> = {
  neutral: "bg-surface-3 text-fg-muted border-border",
  accent: "bg-accent/12 text-accent border-accent/25",
  success: "bg-success/12 text-success border-success/25",
  warning: "bg-warning/12 text-warning border-warning/25",
  danger: "bg-danger/12 text-danger border-danger/25",
  info: "bg-info/12 text-info border-info/25",
  violet: "bg-violet/12 text-violet border-violet/25",
};

export const dotClass: Record<Tone, string> = {
  neutral: "bg-fg-subtle",
  accent: "bg-accent",
  success: "bg-success",
  warning: "bg-warning",
  danger: "bg-danger",
  info: "bg-info",
  violet: "bg-violet",
};

export const textTone: Record<Tone, string> = {
  neutral: "text-fg-subtle",
  accent: "text-accent",
  success: "text-success",
  warning: "text-warning",
  danger: "text-danger",
  info: "text-info",
  violet: "text-violet",
};

export function Badge({ tone = "neutral", dot, className, children, ...props }:
  HTMLAttributes<HTMLSpanElement> & { tone?: Tone; dot?: boolean }) {
  return (
    <span
      className={cn("inline-flex h-[20px] items-center gap-1.5 whitespace-nowrap rounded-[5px] border px-1.5 text-[11.5px] font-medium leading-none",
        toneClass[tone], className)}
      {...props}
    >
      {dot && <span className={cn("size-1.5 rounded-full", dotClass[tone])} />}
      {children}
    </span>
  );
}

export function Card({ className, ...props }: HTMLAttributes<HTMLDivElement>) {
  return <div className={cn("rounded-lg border border-border bg-surface shadow-soft", className)} {...props} />;
}

export function CardHeader({ title, description, icon, actions, className }:
  { title: ReactNode; description?: ReactNode; icon?: ReactNode; actions?: ReactNode; className?: string }) {
  return (
    <div className={cn("flex items-start justify-between gap-3 px-4 pt-3.5 pb-2", className)}>
      <div className="flex min-w-0 items-center gap-2">
        {icon && <span className="text-fg-subtle [&_svg]:size-4">{icon}</span>}
        <div className="min-w-0">
          <h3 className="truncate text-[13px] font-semibold tracking-[-0.005em] text-fg">{title}</h3>
          {description && <p className="mt-0.5 text-[12px] text-fg-subtle">{description}</p>}
        </div>
      </div>
      {actions && <div className="flex shrink-0 items-center gap-1">{actions}</div>}
    </div>
  );
}

export function Kbd({ children, className }: { children: ReactNode; className?: string }) {
  return (
    <kbd className={cn("inline-flex h-[18px] min-w-[18px] items-center justify-center rounded border border-border bg-surface-2 px-1 font-sans text-[10.5px] font-medium text-fg-subtle", className)}>
      {children}
    </kbd>
  );
}

export function Skeleton({ className }: { className?: string }) {
  return <div className={cn("skeleton h-4", className)} />;
}

export function Separator({ className, vertical }: { className?: string; vertical?: boolean }) {
  return <div className={cn(vertical ? "w-px self-stretch" : "h-px w-full", "bg-border", className)} />;
}

const avatarTones = ["bg-[#e0e7ff] text-[#3730a3]", "bg-[#dcfce7] text-[#166534]", "bg-[#fef3c7] text-[#92400e]",
  "bg-[#fce7f3] text-[#9d174d]", "bg-[#e0f2fe] text-[#075985]", "bg-[#ede9fe] text-[#5b21b6]", "bg-[#f1f5f9] text-[#334155]"];

export function Avatar({ name, id, size = 24, className }: { name?: string; id?: string | null; size?: number; className?: string }) {
  const seed = (id || name || "?").split("").reduce((a, c) => a + c.charCodeAt(0), 0);
  return (
    <span
      className={cn("inline-flex shrink-0 select-none items-center justify-center rounded-full font-semibold uppercase ring-1 ring-black/[0.06] dark:ring-white/10 dark:brightness-90",
        avatarTones[seed % avatarTones.length], className)}
      style={{ width: size, height: size, fontSize: Math.max(9, size * 0.4) }}
      aria-hidden
    >
      {initials(name)}
    </span>
  );
}

export function Meter({ value, tone = "accent", className, label }: { value: number; tone?: Tone; className?: string; label?: string }) {
  const a11y = label
    ? { role: "meter", "aria-label": label, "aria-valuenow": Math.round(value * 100), "aria-valuemin": 0, "aria-valuemax": 100 }
    : { "aria-hidden": true };
  return (
    <div className={cn("h-1.5 w-full overflow-hidden rounded-full bg-surface-3", className)} {...a11y}>
      <div className={cn("h-full rounded-full transition-[width] duration-500", dotClass[tone])}
        style={{ width: `${Math.max(2, Math.min(100, value * 100))}%` }} />
    </div>
  );
}

export function EmptyState({ icon, title, description, action, className }:
  { icon?: ReactNode; title: string; description?: ReactNode; action?: ReactNode; className?: string }) {
  return (
    <div className={cn("flex flex-col items-center justify-center px-6 py-10 text-center animate-fade-in", className)}>
      {icon && (
        <div className="mb-3 flex size-10 items-center justify-center rounded-xl border border-border bg-surface-2 text-fg-subtle shadow-soft [&_svg]:size-[18px]">
          {icon}
        </div>
      )}
      <p className="text-[13.5px] font-medium text-fg">{title}</p>
      {description && <p className="mt-1 max-w-sm text-[12.5px] leading-relaxed text-fg-subtle">{description}</p>}
      {action && <div className="mt-4">{action}</div>}
    </div>
  );
}

export function Stat({ label, value, hint, icon, tone, className }:
  { label: string; value: ReactNode; hint?: ReactNode; icon?: ReactNode; tone?: Tone; className?: string }) {
  return (
    <Card className={cn("px-4 py-3.5", className)}>
      <div className="flex items-center justify-between">
        <span className="text-[12px] font-medium text-fg-subtle">{label}</span>
        {icon && <span className={cn("[&_svg]:size-4", tone ? textTone[tone] : "text-fg-subtle")}>{icon}</span>}
      </div>
      <div className="mt-1.5 text-[22px] font-semibold tabular-nums tracking-[-0.02em] text-fg">{value}</div>
      {hint && <div className="mt-0.5 truncate text-[12px] text-fg-subtle">{hint}</div>}
    </Card>
  );
}

export function SectionLabel({ children, className, actions }: { children: ReactNode; className?: string; actions?: ReactNode }) {
  return (
    <div className={cn("mb-2 flex items-center justify-between", className)}>
      <h4 className="text-[11.5px] font-semibold uppercase tracking-[0.06em] text-fg-subtle">{children}</h4>
      {actions}
    </div>
  );
}

export function Spinner({ className }: { className?: string }) {
  return (
    <span className={cn("inline-flex gap-[3px]", className)} aria-label="working">
      {[0, 1, 2].map((i) => (
        <span key={i} className="size-[5px] rounded-full bg-current animate-pulse-dot" style={{ animationDelay: `${i * 160}ms` }} />
      ))}
    </span>
  );
}
