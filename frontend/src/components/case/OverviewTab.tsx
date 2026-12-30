import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  AlertTriangle, BrainCircuit, CircleHelp, Copy, Download, FileText, History, Lock, MessageSquareWarning, UserPlus,
} from "lucide-react";
import { useState } from "react";
import { Link } from "react-router";
import { toast } from "sonner";
import { CodeBlock } from "@/components/Code";
import { CategoryBadge, StatusBadge } from "@/components/StatusBadge";
import { Button } from "@/components/ui/button";
import { Select } from "@/components/ui/controls";
import { Input, Label } from "@/components/ui/input";
import { Dialog, DialogContent, Tooltip } from "@/components/ui/overlay";
import { Avatar, Badge, Card, Meter, SectionLabel, Skeleton } from "@/components/ui/primitives";
import { api, downloadText } from "@/lib/api";
import { CATEGORY_LABEL, compact, ms, pct, relativeTime } from "@/lib/format";
import { useSession } from "@/lib/session";
import { cn } from "@/lib/utils";
import type { CaseDetail, DuplicateAnswer } from "@/lib/types";

function ContextDialog({ caseId, open, onOpenChange }: { caseId: number; open: boolean; onOpenChange: (o: boolean) => void }) {
  const q = useQuery({ queryKey: ["context", caseId], queryFn: () => api.caseContext(caseId), enabled: open });
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-3xl" title="The agent's case file"
        description="Exactly what the model receives on its next turn: structured state, retrieved knowledge, similar cases and lessons. It is rebuilt from the database every turn, so context stays bounded.">
        {q.data ? <CodeBlock code={q.data} language="markdown" title={`case-${caseId}.md`} maxHeight={520} wrap /> : <Skeleton className="h-64" />}
      </DialogContent>
    </Dialog>
  );
}

const STANDING: Record<DuplicateAnswer["standing"], { label: string; tone?: "warning" | "success" }> = {
  different: { label: "Different problem", tone: "success" },
  pending: { label: "Not confirmed", tone: "warning" },
  not_different: { label: "Difference not accepted", tone: "warning" },
};

/** Staff compare two reports and say whether they are the same problem. Nothing is linked or merged here. */
function DuplicateDecision({ caseId, other, refused }: { caseId: number; other: number; refused?: boolean }) {
  const qc = useQueryClient();
  const [comment, setComment] = useState("");
  const decide = useMutation({
    mutationFn: (different: boolean) => api.decideDuplicate(caseId, { other, different, comment }),
    onSuccess: (_, different) => {
      toast.success(different ? "Recorded: a different problem" : "Recorded: the difference is not accepted",
        { description: different ? "Work on a repair can go on." : "No repair starts on this case until that is settled. The cases were not linked." });
      setComment("");
    },
    onError: (e: Error) => toast.error("Decision not saved", { description: e.message }),
    onSettled: () => qc.invalidateQueries({ queryKey: ["case", caseId] }),
  });
  return (
    <div className="mt-2 flex flex-wrap items-center gap-2">
      <Input value={comment} onChange={(e) => setComment(e.target.value)} maxLength={2000} className="h-8 min-w-48 flex-1"
        aria-label={`What is different from case ${other}?`} placeholder="What is different (or the same)?" />
      <Button size="sm" variant="secondary" disabled={decide.isPending} onClick={() => decide.mutate(true)}>Confirm it is different</Button>
      {!refused && <Button size="sm" variant="ghost" disabled={decide.isPending} onClick={() => decide.mutate(false)}>Do not accept</Button>}
    </div>
  );
}

export function OverviewTab({ detail }: { detail: CaseDetail }) {
  const { userName, users, can, publicMode } = useSession();
  const qc = useQueryClient();
  const c = detail.case;
  const solved = c.status === "resolved" || !!c.confirmed_by;
  const answer = (!solved && (detail.to_confirm?.full_text ?? detail.to_confirm?.text)) || c.resolution;  // the same words as above the button
  const cls = c.classification || {};
  const history = [...(cls.history ?? [])].reverse();
  const facts = Object.entries(c.facts || {});
  const [ctxOpen, setCtxOpen] = useState(false);
  const [correction, setCorrection] = useState<string>(cls.category && cls.category !== "duplicate" ? cls.category : "bug");
  const [comment, setComment] = useState("");
  const [participant, setParticipant] = useState("");
  const invalidate = () => qc.invalidateQueries({ queryKey: ["case", c.id] });

  const feedback = useMutation({
    mutationFn: (body: { target: string; verdict: string; correction?: string }) => api.feedback(c.id, { ...body, comment }),
    onSuccess: (_, v) => {
      toast.success(v.verdict === "correct" ? "Thanks, recorded" : "Correction saved as a lesson",
        { description: v.verdict === "correct" ? undefined : "Similar future cases will see it in the agent's case file." });
      setComment("");
      invalidate();
    },
    onError: (e: Error) => toast.error("Feedback not saved", { description: e.message }),
  });
  const addPart = useMutation({
    mutationFn: () => api.addParticipant(c.id, participant),
    onSuccess: () => { toast.success(`${userName(participant)} added to the case`); setParticipant(""); invalidate(); },
    onError: (e: Error) => toast.error("Could not add participant", { description: e.message }),
  });
  const exportReport = useMutation({
    mutationFn: () => api.caseReport(c.id),
    onSuccess: (md) => { downloadText(`case-${c.id}-report.md`, md); toast.success("Report downloaded"); },
    onError: (e: Error) => toast.error("Export failed", { description: e.message }),
  });

  const conf = cls.confidence ?? 0;
  const confTone = conf >= 0.75 ? "success" : conf >= 0.5 ? "warning" : "danger";
  const candidates = users.filter((u) => !c.participants.includes(u.id));

  return (
    <div className="space-y-5 p-4">
      <section>
        <SectionLabel>Classification</SectionLabel>
        {cls.category ? (
          <Card className="p-3.5">
            <div className="flex items-center justify-between gap-2">
              <CategoryBadge category={cls.category} />
              <span className="text-xs text-fg-subtle">by {cls.by === "agent" ? "Resolver" : userName(cls.by)} · {relativeTime(cls.at)}</span>
            </div>
            <div className="mt-3 flex items-center gap-2.5">
              <Meter value={conf} tone={confTone} className="flex-1" label="Classification confidence" />
              <span className="w-10 text-right text-xs font-medium tabular-nums text-fg">{pct(conf)}</span>
            </div>
            {conf < 0.6 && cls.category !== "unclear" && (
              <p className="mt-2 flex items-center gap-1.5 text-xs text-warning">
                <AlertTriangle className="size-3.5" /> Low confidence: code changes are blocked until the evidence is stronger (60%).
              </p>
            )}
            {cls.rationale && <p className="mt-3 text-sm leading-relaxed text-fg">{cls.rationale}</p>}
            {!!cls.evidence?.length && (
              <ul className="mt-2 space-y-1">
                {cls.evidence.map((e, i) => (
                  <li key={i} className="flex gap-2 text-sm text-fg-muted"><span className="mt-[7px] size-1 shrink-0 rounded-full bg-fg-subtle" />{e}</li>
                ))}
              </ul>
            )}
            {history.length > 1 && (
              <details className="group mt-3">
                <summary className="flex cursor-pointer list-none items-center gap-1.5 text-xs font-medium text-fg-muted hover:text-fg">
                  <History className="size-3.5" /> Classification history ({history.length})
                </summary>
                <ol className="mt-2 space-y-2 border-l border-border pl-3">
                  {history.map((h, i) => (
                    <li key={i} className="text-xs">
                      <div className="flex items-center gap-1.5">
                        <CategoryBadge category={h.category} />
                        <span className="text-fg-subtle">{pct(h.confidence)} · {h.by === "agent" ? "Resolver" : userName(h.by)} · {relativeTime(h.at)}</span>
                      </div>
                      <p className="mt-1 text-fg-muted">{h.rationale}</p>
                    </li>
                  ))}
                </ol>
              </details>
            )}
          </Card>
        ) : <p className="text-sm text-fg-subtle">{publicMode ? "Not classified. Automatic classification is switched off on this public demo." : "Not classified yet. Resolver classifies once it has enough evidence."}</p>}
      </section>

      {c.summary && (
        <section>
          <SectionLabel>Current understanding</SectionLabel>
          <p className="text-sm leading-relaxed text-fg">{c.summary}</p>
        </section>
      )}
      {answer && (
        <section>
          <SectionLabel>{solved ? "Resolution" : "Answer (not confirmed)"}</SectionLabel>
          <p className={cn("whitespace-pre-line break-words rounded-md border p-3 text-sm leading-relaxed text-fg", solved ? "border-success/25 bg-success/[0.06]" : "border-border bg-surface")}>{answer}</p>
        </section>
      )}

      <section>
        <SectionLabel actions={<Tooltip content="Facts the agent recorded with their source. They are shown to it every turn as 'do not ask again'.">
          <BrainCircuit className="size-3.5 text-fg-subtle" /></Tooltip>}>Agent memory · {facts.length} facts</SectionLabel>
        {facts.length ? (
          <div className="overflow-hidden rounded-lg border border-border">
            {facts.map(([k, f]) => (
              <div key={k} className="border-b border-border/70 px-3 py-2 last:border-0">
                <div className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-0.5">
                  <span className="font-mono text-xs text-fg-muted [overflow-wrap:anywhere]">{k}</span>
                  <span className="text-xs text-fg-subtle">source: {f.source}</span>
                </div>
                <p className="mt-1 text-sm leading-relaxed text-fg [overflow-wrap:anywhere]">{f.value}</p>
                {!!f.previous?.length && (
                  <p className="mt-1 text-xs text-fg-subtle line-through decoration-fg-subtle/50">was: {f.previous[f.previous.length - 1].value}</p>
                )}
              </div>
            ))}
          </div>
        ) : <p className="text-sm text-fg-subtle">Nothing recorded yet.</p>}
      </section>

      {!!c.open_questions.length && (
        <section>
          <SectionLabel>Open questions</SectionLabel>
          <ul className="space-y-1.5">
            {c.open_questions.map((q) => (
              <li key={q} className="flex gap-2 text-sm text-fg"><CircleHelp className="mt-0.5 size-3.5 shrink-0 text-info" />{q}</li>
            ))}
          </ul>
        </section>
      )}

      {!!(detail.duplicate_check?.open.length || detail.duplicate_check?.dismissed.length) && (
        <section>
          <SectionLabel>Duplicate check</SectionLabel>
          <div className="space-y-1.5 text-sm">
            {detail.duplicate_check.open.map((d) => (
              <div key={d.id} className="rounded-md border border-warning/40 bg-warning/[0.06] px-3 py-2 text-fg">
                <Badge tone="warning">Not answered</Badge> Very similar to <Link to={`/cases/${d.id}`} className="text-accent underline underline-offset-2">#{d.id} {d.title}</Link>.
                No repair can start until the cases are linked or a difference is confirmed.
                {detail.duplicate_check?.may_decide && <DuplicateDecision caseId={c.id} other={d.id} />}
              </div>
            ))}
            {detail.duplicate_check.dismissed.map((d) => (
              <div key={d.id} className={cn("rounded-md border px-3 py-2", d.holds ? "border-warning/40 bg-warning/[0.06] text-fg" : "border-border text-fg-muted")}>
                <Badge tone={STANDING[d.standing].tone}>{STANDING[d.standing].label}</Badge> <Link to={`/cases/${d.id}`} className="text-accent underline underline-offset-2">#{d.id}</Link>: {d.reason}{" "}
                <span className="text-fg-subtle">({d.by === "agent" ? "Resolver's reason" : userName(d.by)}, {relativeTime(d.at)})</span>
                {d.standing === "pending" && <p className="mt-1">Nobody on this case has described this difference.{d.holds && " No repair can start until they do or it is confirmed here."}</p>}
                {d.standing === "not_different" && <p className="mt-1">Not accepted by {userName(d.confirmed_by ?? "")}.{d.holds && " No repair can start on this case."}</p>}
                {d.standing === "different" && d.confirmed_via === "staff" && <p className="mt-1">Confirmed by {userName(d.confirmed_by ?? "")}.</p>}
                {d.standing === "different" && d.confirmed_via === "report" && <p className="mt-1">Described by the people on this case.</p>}
                {d.comment && <p className="mt-1">Comment: {d.comment}</p>}
                {detail.duplicate_check?.may_decide && d.holds && <DuplicateDecision caseId={c.id} other={d.id} refused={d.standing === "not_different"} />}
              </div>
            ))}
          </div>
        </section>
      )}

      {!!detail.similar_cases.length && (
        <section>
          <SectionLabel>Similar cases</SectionLabel>
          <div className="space-y-1.5">
            {detail.similar_cases.map((s) => (
              <Link key={s.case_id} to={`/cases/${s.case_id}`} className="block rounded-md border border-border p-2.5 hover:border-border-strong hover:bg-surface-2">
                <div className="flex items-start gap-1.5">
                  <span className="mt-px font-mono text-xs text-fg-subtle">#{s.case_id}</span>
                  <span className="line-clamp-2 min-w-0 flex-1 text-sm font-medium">{s.title}</span>
                  {s.likely_duplicate && <Badge tone="warning"><Copy className="size-3" /> Likely duplicate</Badge>}
                </div>
                <div className="mt-1.5 flex flex-wrap items-center gap-1.5">
                  <StatusBadge status={s.status} />
                  <span className="text-xs text-fg-subtle">similarity {pct(s.score)} · {s.matched_terms.slice(0, 4).join(", ")}</span>
                </div>
              </Link>
            ))}
          </div>
        </section>
      )}

      <section>
        <SectionLabel>Participants</SectionLabel>
        <div className="flex flex-wrap gap-1.5">
          {c.participants.map((p) => (
            <span key={p} className="inline-flex items-center gap-1.5 rounded-full border border-border bg-surface-2 py-0.5 pl-0.5 pr-2.5 text-xs">
              <Avatar name={userName(p)} id={p} size={20} />{userName(p)}
              {p === c.requester_id && <span className="text-fg-subtle">· requester</span>}
            </span>
          ))}
        </div>
        {can("case.view_all") && !publicMode && candidates.length > 0 && (
          <div className="mt-2 flex gap-2">
            <Select size="sm" value={participant} onValueChange={setParticipant} placeholder="Loop in a stakeholder…" className="flex-1"
              ariaLabel="Add participant" options={candidates.map((u) => ({ value: u.id, label: `${u.name} · ${u.title}` }))} />
            <Button size="sm" disabled={!participant} loading={addPart.isPending} onClick={() => addPart.mutate()}><UserPlus /> Add</Button>
          </div>
        )}
      </section>

      <section>
        <SectionLabel>Teach the agent</SectionLabel>
        {publicMode ? <p className="text-sm text-fg-subtle">Feedback is switched off on this public demo.</p> : (
        <Card className="space-y-3 p-3.5">
          <div>
            <Label>Is the classification right?</Label>
            <div className="flex flex-wrap gap-2">
              <Button size="sm" disabled={!cls.category} onClick={() => feedback.mutate({ target: "classification", verdict: "correct" })}>Yes, correct</Button>
              <Select size="sm" value={correction} onValueChange={setCorrection} className="w-[176px]" ariaLabel="Correct category"
                options={Object.entries(CATEGORY_LABEL).filter(([k]) => k !== "duplicate").map(([v, l]) => ({ value: v, label: l }))} />
              <Button size="sm" variant="outline" loading={feedback.isPending}
                onClick={() => feedback.mutate({ target: "classification", verdict: "incorrect", correction })}>Correct it</Button>
            </div>
          </div>
          <Input value={comment} onChange={(e) => setComment(e.target.value)} placeholder="Why? Saved as a lesson for similar future cases" aria-label="Feedback comment" />
          <Button size="sm" variant="ghost" onClick={() => feedback.mutate({ target: "response", verdict: "incorrect" })}>
            <MessageSquareWarning /> Mark the last reply as wrong
          </Button>
          {!!detail.feedback.length && (
            <ul className="space-y-1 border-t border-border pt-2">
              {detail.feedback.map((f) => (
                <li key={f.id} className="text-xs text-fg-muted">
                  <b className="font-medium text-fg">{userName(f.user_id)}</b>: {f.target} {f.verdict}{f.correction ? ` → ${f.correction}` : ""}{f.comment ? ` · “${f.comment}”` : ""}
                </li>
              ))}
            </ul>
          )}
        </Card>
        )}
      </section>

      <section>
        <SectionLabel>Cost and effort</SectionLabel>
        <div className="grid grid-cols-2 gap-2 text-xs">
          {[
            ["Model calls", `${detail.metrics.llm.calls}${detail.metrics.llm.failed_calls ? ` (${detail.metrics.llm.failed_calls} failed)` : ""}`],
            ["Tokens in / out", `${compact(detail.metrics.llm.prompt_tokens)} / ${compact(detail.metrics.llm.completion_tokens)}`],
            ["Turns · tool calls", `${detail.metrics.agent.turns} · ${detail.metrics.agent.tool_calls}`],
            ["Latency p50 / p95", detail.metrics.llm.calls ? `${ms(detail.metrics.llm.latency_ms_p50)} / ${ms(detail.metrics.llm.latency_ms_p95)}` : "no model calls"],
          ].map(([k, v]) => (
            <div key={k} className="rounded-md border border-border bg-surface-2/50 px-2.5 py-2">
              <p className="text-fg-subtle">{k}</p>
              <p className="mt-0.5 font-medium tabular-nums text-fg">{v}</p>
            </div>
          ))}
        </div>
      </section>

      <section className="flex flex-wrap gap-2">
        <Button size="sm" onClick={() => setCtxOpen(true)}><FileText /> Agent's case file</Button>
        <Button size="sm" loading={exportReport.isPending} onClick={() => exportReport.mutate()}><Download /> Export report</Button>
        {c.status === "closed" && <Badge><Lock className="size-3" /> Closed</Badge>}
      </section>
      <ContextDialog caseId={c.id} open={ctxOpen} onOpenChange={setCtxOpen} />
    </div>
  );
}
