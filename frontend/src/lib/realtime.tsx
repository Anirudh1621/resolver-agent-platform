import { useQueryClient } from "@tanstack/react-query";
import { createContext, useContext, useEffect, useRef, useState, type ReactNode } from "react";

type Status = "connecting" | "live" | "offline";
const Ctx = createContext<Status>("connecting");

interface ChangeEvent {
  kind: "case" | "message" | "activity" | "notification";
  case_id: number | null;
}

/**
 * One EventSource per signed-in user. The server sends "what changed" (never data); we invalidate exactly the
 * queries that depend on it and React Query re-fetches the ones on screen. Bursts are coalesced (one tool call
 * writes several rows). If the stream drops, the browser reconnects; meanwhile a slow fallback poll keeps the
 * UI correct.
 */
export function RealtimeProvider({ userId, children }: { userId: string | null; children: ReactNode }) {
  const qc = useQueryClient();
  const [status, setStatus] = useState<Status>("connecting");
  const pending = useRef<{ cases: Set<number>; global: boolean; notifications: boolean }>({
    cases: new Set(), global: false, notifications: false,
  });
  const timer = useRef<number | null>(null);

  useEffect(() => {
    if (!userId) return;
    const flush = () => {
      timer.current = null;
      const p = pending.current;
      p.cases.forEach((id) => qc.invalidateQueries({ queryKey: ["case", id] }));
      if (p.cases.size || p.global) {
        for (const key of ["cases", "overview", "approvals", "tickets", "conflicts", "analytics", "metrics", "audit", "system"]) {
          qc.invalidateQueries({ queryKey: [key] });
        }
      }
      if (p.notifications) qc.invalidateQueries({ queryKey: ["notifications"] });
      pending.current = { cases: new Set(), global: false, notifications: false };
    };
    const schedule = () => {
      if (timer.current == null) timer.current = window.setTimeout(flush, 200);
    };

    const es = new EventSource(`/api/events?user=${encodeURIComponent(userId)}`);
    es.addEventListener("ready", () => setStatus("live"));
    es.addEventListener("change", (e) => {
      const { events } = JSON.parse((e as MessageEvent).data) as { events: ChangeEvent[] };
      for (const ev of events) {
        if (ev.kind === "notification") pending.current.notifications = true;
        if (ev.case_id != null) pending.current.cases.add(ev.case_id);
        else pending.current.global = true;
      }
      schedule();
    });
    es.addEventListener("resync", () => {
      qc.invalidateQueries();
    });
    es.onerror = () => setStatus(es.readyState === EventSource.CLOSED ? "offline" : "connecting");

    // Fallback: if the stream is down (proxy without streaming support, laptop asleep), refresh every 20 s.
    const poll = window.setInterval(() => {
      if (es.readyState !== EventSource.OPEN) qc.invalidateQueries();
    }, 20_000);
    return () => {
      es.close();
      window.clearInterval(poll);
      if (timer.current != null) window.clearTimeout(timer.current);
    };
  }, [userId, qc]);

  return <Ctx.Provider value={status}>{children}</Ctx.Provider>;
}

export const useRealtimeStatus = () => useContext(Ctx);
