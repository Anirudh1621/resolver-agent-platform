import { ArrowRight } from "lucide-react";
import type { ApprovalDetails as Details } from "@/lib/types";

const show = (v: unknown) => (Array.isArray(v) ? v.join(", ") : typeof v === "string" ? v : JSON.stringify(v));

function Group({ title, items }: { title: string; items?: string[] }) {
  if (!items?.length) return null;
  return (
    <div>
      <p className="font-medium text-fg">{title}</p>
      <ul className="mt-0.5 list-disc space-y-0.5 pl-5 text-fg-muted">{items.map((x) => <li key={x}>{x}</li>)}</ul>
    </div>
  );
}

/** Exactly what the approver signs: values read by the platform, and everything that is still open. */
export function ApprovalDetails({ details: d }: { details?: Details | null }) {
  if (!d || !Object.keys(d).length) return null;
  const open = !!(d.proposed_decisions?.length || d.open_questions?.length || d.missing_targets?.length || d.warnings?.length);
  return (
    <div className="mt-2.5 space-y-2 text-[12.5px]">
      {!!d.changes?.length && (
        <div className="rounded-md border border-border">
          {d.changes.map((c) => (
            <div key={c.setting} className="border-b border-border px-2.5 py-2 last:border-0">
              <p className="break-all font-mono text-[11.5px] text-fg-muted">{c.setting}</p>
              <p className="mt-1 flex flex-wrap items-center gap-x-2 gap-y-1">
                <span><span className="text-fg-subtle">Now </span><span className="text-fg">{show(c.current)}</span></span>
                <ArrowRight className="size-3.5 text-fg-subtle" aria-label="changes to" />
                <span><span className="text-fg-subtle">Proposed </span><span className="font-medium text-fg">{show(c.proposed)}</span></span>
              </p>
            </div>
          ))}
        </div>
      )}
      {(d.scope || d.reason || d.impact) && (
        <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1">
          {([["Scope", d.scope], ["Reason", d.reason], ["Impact", d.impact]] as const).filter(([, v]) => v).map(([k, v]) => (
            <div key={k} className="contents"><dt className="text-fg-subtle">{k}</dt><dd className="text-fg">{v}</dd></div>
          ))}
        </dl>
      )}
      <Group title="Confirmed decisions" items={d.confirmed_decisions} />
      {open && (
        <div className="space-y-2 rounded-md border border-warning/40 bg-warning/[0.06] px-2.5 py-2" role="note" aria-label="Not settled yet">
          <Group title="Proposed, not agreed" items={d.proposed_decisions} />
          <Group title="Open questions" items={d.open_questions} />
          <Group title="No measurable target yet" items={d.missing_targets} />
          <Group title="Note" items={d.warnings} />
        </div>
      )}
    </div>
  );
}
