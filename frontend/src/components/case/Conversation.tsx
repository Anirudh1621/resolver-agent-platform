import { useMutation, useQueryClient } from "@tanstack/react-query";
import {
  AlertTriangle, ArrowDown, Bell, CheckCircle2, CircleDot, Clock3, Copy as CopyIcon, Eye, GitMerge, Info, RotateCcw, RotateCw, Scale,
  SendHorizonal, ShieldCheck, Sparkles, TriangleAlert, UserPlus, Wrench, type LucideIcon,
} from "lucide-react";
import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { toast } from "sonner";
import { CopyButton } from "@/components/Code";
import { ConfirmDecisions } from "@/components/ConfirmDecisions";
import { LogoMark } from "@/components/Logo";
import { Markdown } from "@/components/Markdown";
import { RecordedStatus, RepairProgress } from "@/components/RecordedStatus";
import { Button } from "@/components/ui/button";
import { Tooltip } from "@/components/ui/overlay";
import { Avatar, Badge, Kbd, Spinner } from "@/components/ui/primitives";
import { api } from "@/lib/api";
import { absoluteTime, clockTime, eventText, relativeTime, ROLE_LABEL } from "@/lib/format";
import { usePublicMode } from "@/lib/hooks";
import { useSession } from "@/lib/session";
import type { CaseDetail, Message, StatusItem } from "@/lib/types";
import { cn } from "@/lib/utils";

function eventIcon(text: string): { icon: LucideIcon; tone: string } {
  const t = text.toLowerCase();
  if (t.startsWith("i couldn't reach the ai model") || t.includes("not configured")) return { icon: AlertTriangle, tone: "text-danger" };
  if (t.includes("escalat")) return { icon: TriangleAlert, tone: "text-danger" };
  if (t.startsWith("live check")) return t.includes(": passed.") ? { icon: ShieldCheck, tone: "text-success" } : { icon: AlertTriangle, tone: "text-danger" };
  if (t.includes(" could not be deployed") || t.startsWith("the deployment of pr-")) return { icon: AlertTriangle, tone: "text-danger" };
  if (t.includes(". offered instead: ")) return { icon: Info, tone: "text-warning" };
  if (t.startsWith("status:")) return { icon: CircleDot, tone: "text-accent" };
  if (t.startsWith("classif")) return { icon: Sparkles, tone: "text-violet" };
  if (t.includes("merged")) return { icon: GitMerge, tone: "text-success" };
  if (t.includes(" approved ap-") || t.includes(" rejected ap-")) return { icon: ShieldCheck, tone: "text-success" };
  if (t.startsWith("decision d-") || t.includes(" confirmed decision") || t.includes(" rejected decision")) return { icon: Scale, tone: "text-fg-subtle" };
  if (t.includes("conflict")) return { icon: Scale, tone: "text-warning" };
  if (t.startsWith("notified")) return { icon: Bell, tone: "text-fg-subtle" };
  if (t.includes("follow-up") || t.startsWith("reminder")) return { icon: Clock3, tone: "text-warning" };
  if (t.includes(" added ")) return { icon: UserPlus, tone: "text-fg-subtle" };
  if (t.startsWith("continuing automatically")) return { icon: RotateCw, tone: "text-fg-subtle" };
  if (t.startsWith("marked as duplicate") || t.startsWith("duplicate report")) return { icon: CopyIcon, tone: "text-fg-subtle" };
  return { icon: Info, tone: "text-fg-subtle" };
}

/** True for a moment after the answer changed on an open page, so that a click meant for the old answer does not hit the new one. */
function useJustChanged(version?: string) {
  const [read, setRead] = useState(version);
  const changed = !!read && !!version && read !== version;
  useEffect(() => {
    if (read === version) return;
    const id = window.setTimeout(() => setRead(version), changed ? 2500 : 0);
    return () => window.clearTimeout(id);
  }, [read, version, changed]);
  return changed;
}

/** The requester decides whether the delivered fix or answer solved the problem: confirm (resolves the case) or
 *  reopen with what is still wrong. Staff can also reopen a resolved or closed case. */
function ValidationPanel({ detail }: { detail: CaseDetail }) {
  const c = detail.case;
  const { me, can, userName } = useSession();
  const qc = useQueryClient();
  const [reason, setReason] = useState("");
  const [reopening, setReopening] = useState(false);
  const isRequester = !!me && (me.id === c.requester_id || me.role === "admin");
  const done = () => { setReason(""); setReopening(false); qc.invalidateQueries({ queryKey: ["case", c.id] }); qc.invalidateQueries({ queryKey: ["cases"] }); };
  const confirm = useMutation({
    mutationFn: (version: string) => api.confirm(c.id, version),
    onSuccess: () => { toast.success("Thanks, the case is resolved"); done(); },
    onError: (e: Error) => { toast.error("Could not confirm", { description: e.message }); done(); },
  });
  const reopen = useMutation({
    mutationFn: () => api.reopen(c.id, reason.trim()),
    onSuccess: () => { toast.success("Case reopened", { description: "Resolver picks it up with what you wrote." }); done(); },
    onError: (e: Error) => toast.error("Could not reopen", { description: e.message }),
  });
  const justChanged = useJustChanged(detail.to_confirm?.version);
  const awaiting = c.status === "awaiting_validation" && isRequester;
  const reopenable = ["resolved", "closed"].includes(c.status) && can("case.message") && !!me;
  if (!awaiting && !reopenable) return null;
  return (
    <div className="mx-4 mb-2 rounded-lg border border-accent/30 bg-accent/[0.05] px-3 py-2.5 text-sm md:mx-6" role="region" aria-label="Confirm the outcome">
      {awaiting ? (
        <div className="flex flex-wrap items-center gap-2">
          <p className="min-w-[220px] flex-1 text-fg"><span className="font-medium">Did this solve your problem?</span> The case is resolved only when you confirm.
            <span role="status" className="font-medium">{justChanged && " The answer has just changed. Please read it first."}</span></p>
          {detail.to_confirm?.text && (
            <div role="group" aria-label="Answer to confirm" tabIndex={0}
              className="order-first max-h-24 w-full overflow-y-auto whitespace-pre-line break-words text-fg-muted">
              <span className="font-medium text-fg">Answer:</span> {detail.to_confirm.full_text ?? detail.to_confirm.text}
            </div>
          )}
          <Button size="sm" variant="success" loading={confirm.isPending} disabled={justChanged} onClick={() => confirm.mutate(detail.to_confirm?.version ?? "")}><CheckCircle2 /> Yes, it's solved</Button>
          <Button size="sm" variant="secondary" onClick={() => setReopening((o) => !o)} aria-expanded={reopening}><RotateCcw /> No, still a problem</Button>
        </div>
      ) : (
        <div className="flex flex-wrap items-center gap-2">
          <p className="min-w-[220px] flex-1 text-fg-muted">This case is {c.status}{c.confirmed_by ? ` (confirmed by ${userName(c.confirmed_by)})` : ""}. Still seeing the problem?</p>
          <Button size="sm" variant="secondary" onClick={() => setReopening((o) => !o)} aria-expanded={reopening}><RotateCcw /> Reopen</Button>
        </div>
      )}
      {reopening && (
        <div className="mt-2 flex flex-col gap-2 sm:flex-row">
          <label htmlFor={`reopen-${c.id}`} className="sr-only">What is still wrong?</label>
          <textarea id={`reopen-${c.id}`} value={reason} onChange={(e) => setReason(e.target.value)} rows={2} maxLength={20000}
            placeholder="What is still wrong? (required)"
            className="min-h-[36px] flex-1 resize-y rounded-md border border-border bg-surface px-2 py-1.5 text-sm text-fg outline-none focus:border-accent/50" />
          <Button size="sm" variant="primary" disabled={!reason.trim()} loading={reopen.isPending} onClick={() => reopen.mutate()}>Reopen case</Button>
        </div>
      )}
    </div>
  );
}

function EventRow({ m }: { m: Message }) {
  const [open, setOpen] = useState(false);
  const { icon: Icon, tone } = eventIcon(m.content);
  const long = m.content.length > 180;
  return (
    <div className="group flex items-start gap-2.5 px-4 py-1 md:px-6">
      <span className={cn("mt-[3px] flex size-5 shrink-0 items-center justify-center", tone)}><Icon className="size-3.5" /></span>
      <button type="button" disabled={!long} onClick={() => setOpen(!open)}
        className={cn("min-w-0 flex-1 text-left text-sm leading-relaxed text-fg-muted", !open && long && "line-clamp-2", long && "cursor-pointer")}>
        {eventText(m.content)}
      </button>
      <Tooltip content={absoluteTime(m.created_at)}>
        <span className="mt-[3px] shrink-0 text-2xs tabular-nums text-fg-subtle opacity-0 transition-opacity group-hover:opacity-100">{clockTime(m.created_at)}</span>
      </Tooltip>
    </div>
  );
}

function MessageRow({ m, example, status }: { m: Message; example?: boolean; status?: StatusItem[] }) {
  const { userById } = useSession();
  const agent = m.author_type === "agent";
  const author = agent ? null : userById(m.author_id);
  return (
    <article className={cn("group relative flex gap-3 px-4 py-3 md:px-6", agent && "bg-accent/[0.035]")}>
      {agent && <span className="absolute inset-y-0 left-0 w-[2px] bg-accent/60" />}
      <div className="pt-0.5">{agent ? <LogoMark size={26} /> : <Avatar name={author?.name ?? m.author_id ?? "?"} id={m.author_id} size={26} />}</div>
      <div className="min-w-0 flex-1">
        <header className="flex flex-wrap items-center gap-x-2 gap-y-0.5">
          <span className="text-sm font-semibold text-fg">{agent ? "Resolver" : author?.name ?? m.author_id}</span>
          {agent ? (m.meta?.scripted === "test_fixture"
            ? <Badge tone="violet" title="Written by the browser-test seed script, not by a model">Test fixture, no model</Badge>
            : example || m.meta?.scripted === "example"
              ? <Badge tone="violet" title="Written by the setup script to show the workflow, not by a model">Example, no model</Badge>
              : <Badge tone="accent">AI agent</Badge>) : author && <span className="text-xs text-fg-subtle">{[author.title, ROLE_LABEL[author.role]].filter((t, i, all) => t && all.indexOf(t) === i).join(" · ")}</span>}
          <Tooltip content={absoluteTime(m.created_at)}>
            <time className="text-xs text-fg-subtle" dateTime={m.created_at}>{relativeTime(m.created_at)}</time>
          </Tooltip>
          {agent && m.meta?.steps != null && <span className="text-xs text-fg-subtle">· {m.meta.steps} step{m.meta.steps === 1 ? "" : "s"}</span>}
          <CopyButton text={m.content} className="absolute right-3 top-2 opacity-0 transition-opacity group-hover:opacity-100 focus:opacity-100" />
        </header>
        <Markdown className="mt-1">{m.content}</Markdown>
        {status && <RecordedStatus items={status} className="mt-2.5" />}
      </div>
    </article>
  );
}

function WorkingIndicator({ detail }: { detail: CaseDetail }) {
  const turn = detail.turns.find((t) => t.status === "running") ?? detail.turns[0];
  const lastTool = detail.activity.find((a) => a.action.startsWith("tool."));
  const [, tick] = useState(0);
  useEffect(() => {
    const id = window.setInterval(() => tick((x) => x + 1), 1000);
    return () => window.clearInterval(id);
  }, []);
  const started = turn ? new Date(turn.started_at).getTime() : Date.now();
  const elapsed = Math.max(0, Math.round((Date.now() - started) / 1000));
  return (
    <div className="mx-4 my-2 rounded-lg border border-accent/25 bg-accent/[0.05] px-3.5 py-2.5 md:mx-6" role="status" aria-live="polite">
      <div className="flex items-center gap-2.5 text-sm text-fg">
        <LogoMark size={20} />
        <span className="font-medium">Resolver is working</span>
        <Spinner className="text-accent" />
        <span className="ml-auto text-xs tabular-nums text-fg-subtle">{elapsed < 3600 ? `${elapsed}s` : ""}</span>
      </div>
      {turn && turn.tools.length > 0 && (
        <div className="mt-2 flex flex-wrap items-center gap-1 pl-[30px]">
          {turn.tools.slice(-6).map((t, i, arr) => (
            <span key={t + i} className={cn("inline-flex items-center gap-1 rounded border px-1.5 py-0.5 font-mono text-2xs",
              i === arr.length - 1 ? "border-accent/40 bg-accent/10 text-accent" : "border-border bg-surface text-fg-subtle")}>
              <Wrench className="size-3" />{t}
            </span>
          ))}
          <span className="text-xs text-fg-subtle">· {turn.tool_calls} tool calls · {turn.llm_calls} model calls</span>
        </div>
      )}
      {!turn?.tools.length && lastTool && (
        <p className="mt-1 pl-[30px] text-xs text-fg-subtle">Last action: {lastTool.action.slice(5)}</p>
      )}
    </div>
  );
}

function suggestions(detail: CaseDetail, meId?: string): string[] {
  const c = detail.case;
  const mine = c.requester_id === meId || c.participants.includes(meId ?? "");
  const out: string[] = [];
  if (c.status === "awaiting_validation" && mine) out.push("Yes, I checked and it's working now.", "No, the problem is still there.");
  if (c.status === "resolved" && mine) out.push("This is happening again.");
  if (detail.attempts.length) out.push("What was the root cause?");
  if (detail.prd) out.push("Summarise the PRD decisions so far.");
  out.push("What have you found so far?", "What happens next, and who is it waiting on?");
  return [...new Set(out)].slice(0, 4);
}

const draftKey = (id: number) => `resolver.draft.${id}`;
const shownKey = (id: number) => `resolver.draft.${id}.answer`;

const TECHNICAL = /^(Fix attempt #|Tests for fix attempt #|Corrected its own test|Outcome verification for attempt #)/;

/** Events that change where the case stands without the agent: a person's decision, a deployment that did not end normally, and the platform's live check. */
const DECIDED = / (approved|rejected) AP-\d+|^Live check after|^PR-\d+ (could not be|is) deployed|^The deployment of PR-\d+ was cut off|AP-\d+ is waiting again/;

/** Requesters read a conversation, not a build log: repair steps next to each other become one line they can open. */
function foldTechnical(messages: Message[], engineering: boolean): (Message | Message[])[] {
  if (engineering) return messages;
  const out: (Message | Message[])[] = [];
  for (const m of messages) {
    const last = out[out.length - 1];
    if (m.author_type !== "event" || !TECHNICAL.test(m.content)) out.push(m);
    else if (Array.isArray(last)) last.push(m);
    else out.push([m]);
  }
  return out;
}

function TechnicalSteps({ steps }: { steps: Message[] }) {
  return (
    <details className="group/steps">
      <summary className="flex cursor-pointer list-none items-center gap-2.5 px-4 py-1 text-sm text-fg-muted hover:text-fg md:px-6 [&::-webkit-details-marker]:hidden">
        <span className="flex size-5 shrink-0 items-center justify-center text-fg-subtle"><Wrench className="size-3.5" /></span>
        Resolver worked on a repair in a separate copy · <span className="underline underline-offset-2">{steps.length} technical step{steps.length === 1 ? "" : "s"}</span>
      </summary>
      {steps.map((m) => <EventRow key={m.id} m={m} />)}
    </details>
  );
}

export function Conversation({ detail }: { detail: CaseDetail }) {
  const { me, can } = useSession();
  const qc = useQueryClient();
  const c = detail.case;
  const scroller = useRef<HTMLDivElement>(null);
  const content = useRef<HTMLDivElement>(null);
  const stick = useRef(true);
  const lastTop = useRef(0);
  const lastCount = useRef(0);
  const [unseen, setUnseen] = useState(0);
  const [text, setText] = useState(() => sessionStorage.getItem(draftKey(c.id)) ?? "");
  const area = useRef<HTMLTextAreaElement>(null);
  // Which answer was on the page when they began to write. If it changes before they send, "yes" still means the one they saw.
  const shown = useRef(sessionStorage.getItem(shownKey(c.id)) ?? "");
  const write = (value: string, afresh = !text.trim()) => {
    if (afresh) shown.current = detail.to_confirm?.version ?? "";
    setText(value);
  };

  // Drafts survive switching cases and live updates.
  useEffect(() => {
    setText(sessionStorage.getItem(draftKey(c.id)) ?? "");
    shown.current = sessionStorage.getItem(shownKey(c.id)) ?? "";
    stick.current = true;
    lastCount.current = 0;
  }, [c.id]);
  useEffect(() => {
    try {
      if (text) {
        sessionStorage.setItem(draftKey(c.id), text);
        sessionStorage.setItem(shownKey(c.id), shown.current);
      } else {
        sessionStorage.removeItem(draftKey(c.id));
        sessionStorage.removeItem(shownKey(c.id));
      }
    } catch {
      /* ignore */
    }
  }, [text, c.id]);

  // Keep the reader's scroll position: follow new messages only when already at the bottom.
  useLayoutEffect(() => {
    const el = scroller.current;
    if (!el) return;
    const added = detail.messages.length - lastCount.current;
    if (lastCount.current === 0 || stick.current) {
      el.scrollTop = el.scrollHeight;
      setUnseen(0);
    } else if (added > 0) {
      setUnseen((u) => u + added);
    }
    lastCount.current = detail.messages.length;
  }, [detail.messages.length, c.busy]);

  // Text wraps and fonts load after the first paint, and panels open below: stay at the newest message meanwhile.
  useEffect(() => {
    const el = scroller.current;
    if (!el) return;
    const watch = new ResizeObserver(() => { if (stick.current) el.scrollTop = el.scrollHeight; });
    watch.observe(el);
    if (content.current) watch.observe(content.current);
    return () => watch.disconnect();
  }, []);

  const onScroll = () => {
    const el = scroller.current!;
    // Only the reader can leave the newest message, by moving up. A panel that opens below also changes the distance to the end.
    if (el.scrollHeight - el.scrollTop - el.clientHeight < 80) stick.current = true;
    else if (el.scrollTop < lastTop.current - 1) stick.current = false;
    lastTop.current = el.scrollTop;
    if (stick.current) setUnseen(0);
  };

  const send = useMutation({
    mutationFn: (body: string) => api.sendMessage(c.id, body, shown.current),
    onSuccess: () => {
      setText("");
      stick.current = true;
      qc.invalidateQueries({ queryKey: ["case", c.id] });
    },
    onError: (e: Error) => toast.error("Message not sent", { description: e.message }),
  });
  const retry = useMutation({
    mutationFn: () => api.retry(c.id),
    onSuccess: (r) => (r.queued ? toast.success("Retrying the agent turn") : toast(r.detail ?? "Resolver is already working on this case")),
    onError: (e: Error) => toast.error("Retry failed", { description: e.message }),
  });

  const submit = () => {
    const body = text.trim();
    if (body && !send.isPending) send.mutate(body);
  };
  const chips = useMemo(() => suggestions(detail, me?.id), [detail, me?.id]);
  const publicMode = usePublicMode();
  const { isPersona } = useSession();
  const readOnly = publicMode && isPersona;      // registered accounts may still write on their own requests
  const engineering = can("case.view_all");
  const rows = useMemo(() => foldTechnical(detail.messages, engineering), [detail.messages, engineering]);
  const lastReply = detail.messages.findLast((m) => m.author_type === "agent")?.id;  // the current state goes with the newest reply only
  // ...unless something was decided after that reply. The agent may not have answered yet, and the state must be visible anyway.
  // the progress card shows the repair's stage, so the recorded lines leave out what would only repeat it
  const statusItems = (detail.status_items ?? []).filter((i) => !(detail.repair_status && i.part === "repair"));
  const newerState = detail.messages.some((m) => m.author_type === "event" && m.id > (lastReply ?? 0) && DECIDED.test(m.content));

  // auto-size the composer
  useLayoutEffect(() => {
    const el = area.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${Math.min(el.scrollHeight, 200)}px`;
  }, [text]);

  return (
    <div className="relative flex h-full min-h-0 flex-col bg-surface">
      <div ref={scroller} onScroll={onScroll} className="min-h-0 flex-1 overflow-y-auto py-3" aria-label="Conversation">
        <div ref={content}>
          {rows.map((r) => (Array.isArray(r) ? <TechnicalSteps key={r[0].id} steps={r} />
            : r.author_type === "event" ? <EventRow key={r.id} m={r} />
              : <MessageRow key={r.id} m={r} example={!!detail.case.is_example} status={r.id === lastReply && !newerState ? statusItems : undefined} />))}
          {detail.repair_status && <RepairProgress status={detail.repair_status} />}
          {newerState && <RecordedStatus items={statusItems} className="mx-4 my-2 md:mx-6" />}
          {!!c.busy && <WorkingIndicator detail={detail} />}
        </div>
      </div>

      {unseen > 0 && (
        <button onClick={() => { const el = scroller.current!; el.scrollTo({ top: el.scrollHeight, behavior: "smooth" }); }}
          className="absolute bottom-[132px] left-1/2 z-10 flex -translate-x-1/2 items-center gap-1.5 rounded-full border border-border bg-surface px-3 py-1 text-xs font-medium text-fg shadow-pop animate-pop-in">
          <ArrowDown className="size-3.5" /> {unseen} new
        </button>
      )}

      {c.last_error && !c.busy && (
        <div className="mx-4 mb-2 flex items-start gap-2.5 rounded-lg border border-danger/30 bg-danger/[0.07] px-3 py-2 text-sm md:mx-6" role="alert">
          <AlertTriangle className="mt-0.5 size-4 shrink-0 text-danger" />
          <div className="min-w-0 flex-1">
            <p className="font-medium text-fg">The last agent turn did not finish</p>
            <p className="line-clamp-2 text-fg-muted">{c.last_error}</p>
            <p className="mt-0.5 text-fg-subtle">
              {c.next_retry_at
                ? <>Your input is saved. Resolver retries automatically {new Date(c.next_retry_at).getTime() > Date.now() ? relativeTime(c.next_retry_at) : "shortly"}, or retry now.</>
                : <>Your input is saved. Automatic retries are paused because this needs a fix first (for example the API key or model); retry once it is fixed.</>}
            </p>
          </div>
          <Button size="sm" variant="secondary" loading={retry.isPending} onClick={() => retry.mutate()}><RotateCw /> Retry</Button>
        </div>
      )}

      {!publicMode && <ConfirmDecisions detail={detail} />}
      {!publicMode && <ValidationPanel key={c.id} detail={detail} />}

      {publicMode && !readOnly && (
        <div className="flex items-start gap-2 border-t border-border bg-warning/10 px-4 py-2.5 text-sm text-fg md:px-6">
          <Eye className="mt-0.5 size-4 shrink-0" /> The AI agent is switched off on this public demo. Your messages are saved, but nobody will answer them.
        </div>
      )}
      {readOnly ? (
        <div className="flex items-center gap-2 border-t border-border bg-surface px-4 py-3 text-sm text-fg-muted md:px-6">
          <Eye className="size-4 shrink-0" /> Read-only public demo: guests can look but not reply. Run Resolver locally to talk to the agent.
        </div>
      ) : (
      <div className="border-t border-border bg-surface px-3 pb-3 pt-2 md:px-5">
        <div className={cn("mb-2 flex gap-1.5 overflow-x-auto pb-0.5", publicMode && "hidden")}>
          {chips.map((s) => (
            <button key={s} onClick={() => { write(s, true); area.current?.focus(); }}
              className="shrink-0 rounded-full border border-border bg-surface-2 px-2.5 py-1 text-xs text-fg-muted transition-colors hover:border-border-strong hover:text-fg">
              {s}
            </button>
          ))}
        </div>
        <div className="flex items-end gap-2 rounded-lg border border-border bg-bg-subtle p-1.5 shadow-soft transition-[border-color,box-shadow] focus-within:border-accent/50 focus-within:ring-[3px] focus-within:ring-accent/12">
          <textarea ref={area} value={text} onChange={(e) => write(e.target.value)} rows={1} maxLength={20000}
            aria-label="Reply to Resolver"
            placeholder={publicMode ? "Add a note to your request…" : c.busy ? "Resolver is working. You can still add information…" : "Reply to Resolver…"}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
                e.preventDefault();
                submit();
              }
            }}
            className="max-h-[200px] min-h-[36px] flex-1 resize-none bg-transparent px-2 py-2 text-base leading-relaxed text-fg outline-none placeholder:text-fg-subtle" />
          <Button variant="primary" size="icon" onClick={submit} disabled={!text.trim()} loading={send.isPending} aria-label="Send">
            {!send.isPending && <SendHorizonal />}
          </Button>
        </div>
        <p className="mt-1.5 hidden items-center gap-1 text-2xs text-fg-subtle sm:flex">
          <Kbd>Enter</Kbd> send · <Kbd>Shift</Kbd><Kbd>Enter</Kbd> new line · drafts are kept per case
        </p>
      </div>
      )}
    </div>
  );
}
