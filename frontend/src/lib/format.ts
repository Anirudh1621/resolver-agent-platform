// Formatting and display labels. Server timestamps are UTC ("2026-12-13T14:32:41Z"); display is local.

export const parseTs = (ts?: string | null) => (ts ? new Date(ts) : null);

export function relativeTime(ts?: string | null, now = Date.now()): string {
  const d = parseTs(ts);
  if (!d) return "-";
  const s = Math.round((now - d.getTime()) / 1000);
  if (s < 0) {
    const f = -s;
    if (f < 3600) return `in ${Math.max(1, Math.round(f / 60))}m`;
    if (f < 86400) return `in ${Math.round(f / 3600)}h`;
    return `in ${Math.round(f / 86400)}d`;
  }
  if (s < 45) return "just now";
  if (s < 3600) return `${Math.round(s / 60)}m ago`;
  if (s < 86400) return `${Math.round(s / 3600)}h ago`;
  if (s < 86400 * 7) return `${Math.round(s / 86400)}d ago`;
  const sameYear = d.getFullYear() === new Date(now).getFullYear();
  return d.toLocaleDateString(undefined, sameYear ? { month: "short", day: "numeric" } : { month: "short", day: "numeric", year: "numeric" });
}

export function absoluteTime(ts?: string | null): string {
  const d = parseTs(ts);
  if (!d) return "-";
  return d.toLocaleString(undefined, { month: "short", day: "numeric", year: "numeric", hour: "2-digit", minute: "2-digit" });
}

/** Date and time for logs: seconds matter when reading an audit trail. */
export function logTime(ts?: string | null): string {
  const d = parseTs(ts);
  if (!d) return "-";
  const sameYear = d.getFullYear() === new Date().getFullYear();
  return d.toLocaleString(undefined, { month: "short", day: "numeric", ...(sameYear ? {} : { year: "numeric" }),
    hour: "2-digit", minute: "2-digit", second: "2-digit" });
}

export const plural = (n: number, word: string, many = `${word}s`) => `${n.toLocaleString()} ${n === 1 ? word : many}`;

export function clockTime(ts?: string | null): string {
  const d = parseTs(ts);
  return d ? d.toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" }) : "-";
}

export function compact(n?: number | null): string {
  if (n == null) return "-";
  if (Math.abs(n) >= 1_000_000) return `${(n / 1_000_000).toFixed(n >= 10_000_000 ? 0 : 1)}M`;
  if (Math.abs(n) >= 10_000) return `${Math.round(n / 1000)}k`;
  if (Math.abs(n) >= 1000) return `${(n / 1000).toFixed(1)}k`;
  return String(n);
}

export const pct = (v?: number | null, digits = 0) => (v == null ? "-" : `${(v * 100).toFixed(digits)}%`);

export function ms(v?: number | null): string {
  if (v == null) return "-";
  if (v < 1000) return `${Math.round(v)} ms`;
  return `${(v / 1000).toFixed(v < 10_000 ? 1 : 0)} s`;
}

export function minutes(m?: number | null): string {
  if (m == null) return "-";
  if (m < 1) return "< 1 min";
  if (m < 90) return `${Math.round(m)} min`;
  if (m < 60 * 48) return `${(m / 60).toFixed(1)} h`;
  return `${(m / 1440).toFixed(1)} d`;
}

export function duration(s?: number | null): string {
  if (s == null) return "-";
  if (s < 60) return `${s.toFixed(s < 10 ? 1 : 0)}s`;
  return `${Math.floor(s / 60)}m ${Math.round(s % 60)}s`;
}

export const usd = (v?: number | null) => (v == null ? "-" : v === 0 ? "$0.00" : v < 0.01 ? `$${v.toFixed(4)}` : `$${v.toFixed(2)}`);

/** Timeline events are written for the agent as well as people; tidy them for display (older rows included). */
export function eventText(text: string): string {
  return text
    .replace(/^Status: ([a-z_]+) -> ([a-z_]+)\./, (_, a: string, b: string) => `Status: ${STATUS_LABEL[a] ?? a} → ${STATUS_LABEL[b] ?? b}.`)
    .replace(/^Classified as ([a-z_]+)/, (_, c: string) => `Classified as ${(CATEGORY_LABEL[c] ?? c).toLowerCase()}`)
    .replace(/ Comment: -\./g, "")
    .replace(/(?<!\.)\.\.(?!\.)/g, ".");
}

export const humanize = (s?: string | null) => (s ? s.replace(/_/g, " ").replace(/^\w/, (c) => c.toUpperCase()) : "-");

export const CATEGORY_LABEL: Record<string, string> = {
  bug: "Bug",
  new_feature: "New feature",
  enhancement: "Enhancement",
  config_or_operational: "Config / operational",
  duplicate: "Duplicate",
  unclear: "Unclear",
};

export const STATUS_LABEL: Record<string, string> = {
  new: "New",
  gathering_info: "Gathering info",
  investigating: "Investigating",
  fixing: "Fixing",
  awaiting_review: "Awaiting review",
  deployed: "Fix deployed",
  awaiting_approval: "Awaiting approval",
  in_progress: "In progress",
  awaiting_validation: "Awaiting validation",
  resolved: "Resolved",
  escalated: "Escalated",
  reopened: "Reopened",
  duplicate: "Duplicate",
  closed: "Closed",
};

export const ROLE_LABEL: Record<string, string> = {
  requester: "Requester",
  pm: "Product manager",
  engineer: "Engineer",
  compliance: "Compliance",
  finance: "Finance",
  admin: "Admin",
};

export const TRIGGER_LABEL: Record<string, string> = {
  new_case: "New request",
  user_message: "Reply",
  new_input: "New input during turn",
  continue: "Auto-continue",
  approval: "Human approval",
  conflict_resolved: "Conflict resolved",
  ticket_update: "Ticket update",
  feedback: "Human feedback",
  followup: "Follow-up due",
  retry: "Automatic retry",
  manual_retry: "Manual retry",
  live_check: "Live check failed",
};

export const APPROVAL_LABEL: Record<string, string> = {
  prd: "PRD approval",
  pr_merge: "Merge pull request",
  config_change: "Configuration change",
  compliance_review: "Compliance review",
  data_access: "Data access",
  resolution: "Resolution sign-off",
};
export const approvalLabel = (kind?: string | null) => (kind ? APPROVAL_LABEL[kind] ?? humanize(kind) : "-");

export function initials(name?: string) {
  if (!name) return "?";
  const parts = name.split(/\s+/).filter(Boolean);
  return (parts[0]?.[0] ?? "") + (parts.length > 1 ? parts[parts.length - 1][0] : "");
}

export function greeting(date = new Date()) {
  const h = date.getHours();
  return h < 5 ? "Working late" : h < 12 ? "Good morning" : h < 17 ? "Good afternoon" : "Good evening";
}

/** Appended to empty-state help on the public demo, where the agent never runs. */
export const AGENT_OFF_NOTE = " The AI agent is switched off on this public demo, so nothing new is produced here.";
