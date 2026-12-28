import {
  AlertTriangle, Bug, CircleDashed, Copy, Lightbulb, Settings2, Sparkles, type LucideIcon,
} from "lucide-react";
import { Badge, type Tone } from "@/components/ui/primitives";
import { CATEGORY_LABEL, STATUS_LABEL, humanize } from "@/lib/format";
import { cn } from "@/lib/utils";

export const STATUS_TONE: Record<string, Tone> = {
  new: "neutral",
  gathering_info: "info",
  investigating: "info",
  fixing: "violet",
  awaiting_review: "warning",
  deployed: "accent",
  awaiting_approval: "warning",
  in_progress: "accent",
  awaiting_validation: "warning",
  resolved: "success",
  escalated: "danger",
  reopened: "danger",
  duplicate: "neutral",
  closed: "neutral",
};

export function StatusBadge({ status, className }: { status: string; className?: string }) {
  return (
    <Badge tone={STATUS_TONE[status] ?? "neutral"} dot className={className}>
      {STATUS_LABEL[status] ?? humanize(status)}
    </Badge>
  );
}

const CATEGORY_ICON: Record<string, LucideIcon> = {
  bug: Bug,
  new_feature: Sparkles,
  enhancement: Lightbulb,
  config_or_operational: Settings2,
  duplicate: Copy,
  unclear: CircleDashed,
};
const CATEGORY_TONE: Record<string, Tone> = {
  bug: "danger",
  new_feature: "accent",
  enhancement: "violet",
  config_or_operational: "warning",
  duplicate: "neutral",
  unclear: "neutral",
};

export function CategoryBadge({ category, className }: { category?: string | null; className?: string }) {
  if (!category) return null;
  const Icon = CATEGORY_ICON[category] ?? CircleDashed;
  return (
    <Badge tone={CATEGORY_TONE[category] ?? "neutral"} className={cn("[&_svg]:size-3", className)}>
      <Icon className="shrink-0" />
      <span className="truncate leading-[1.35]">{CATEGORY_LABEL[category] ?? humanize(category)}</span>
    </Badge>
  );
}

const PRIORITY: Record<string, { tone: Tone; bars: number }> = {
  critical: { tone: "danger", bars: 4 },
  high: { tone: "warning", bars: 3 },
  medium: { tone: "accent", bars: 2 },
  low: { tone: "neutral", bars: 1 },
};

/** Linear-style priority glyph: four bars, filled by level. */
export function PriorityIcon({ priority, className }: { priority?: string; className?: string }) {
  const p = PRIORITY[priority ?? ""];
  if (!p) {
    return <span className={cn("inline-flex h-3 w-3.5 items-end gap-[2px] opacity-40", className)} role="img" aria-label="priority unknown">
      {[1, 2, 3, 4].map((i) => <span key={i} className="w-[2px] rounded-sm bg-fg-subtle" style={{ height: 3 }} />)}
    </span>;
  }
  if (priority === "critical") {
    return <AlertTriangle className={cn("size-3.5 text-danger", className)} role="img" aria-label="critical priority" />;
  }
  return (
    <span className={cn("inline-flex h-3 w-3.5 items-end gap-[2px]", className)} role="img" aria-label={`${priority} priority`}>
      {[1, 2, 3, 4].map((i) => (
        <span key={i} className={cn("w-[2px] rounded-sm", i <= p.bars ? "bg-fg-muted" : "bg-border-strong")} style={{ height: 3 + i * 2 }} />
      ))}
    </span>
  );
}
