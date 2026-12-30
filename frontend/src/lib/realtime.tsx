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
 * writes several rows).
 *
 * Reconnection: the browser retries a dropped stream by itself, but gives up for good after an HTTP error (for
 * example a 502 from the proxy while the server restarts), so we reconnect ourselves with back-off. After any
 * reconnect we refresh everything once, because changes made while we were away were never announced. While the
 * stream is down, a slow poll keeps the screen roughly current.
 */
/** `persona`: a demo persona is named in the URL (EventSource cannot send headers); an account is known by its session cookie. */
export function RealtimeProvider({ userId, persona = true, children }: { userId: string | null; persona?: boolean; children: ReactNode }) {
  const qc = useQueryClient();
  const [status, setStatus] = useState<Status>("connecting");
  const pending = useRef<{ cases: Set<number>; global: boolean; notifications: boolean }>({
    cases: new Set(), global: false, notifications: false,
  });
  const timer = useRef<number | null>(null);

  useEffect(() => {
    if (!userId) return;
    let es: EventSource | null = null;
    let reconnectTimer: number | null = null;
    let attempts = 0;
    let connectedBefore = false;
    let disposed = false;

    const flush = () => {
      timer.current = null;
      const p = pending.current;
      p.cases.forEach((id) => qc.invalidateQueries({ queryKey: ["case", id] }));
      if (p.cases.size || p.global) {
        for (const key of ["cases", "overview", "approvals", "approval-history", "tickets", "conflicts", "analytics", "metrics", "audit", "system"]) {
          qc.invalidateQueries({ queryKey: [key] });
        }
      }
      if (p.notifications) qc.invalidateQueries({ queryKey: ["notifications"] });
      pending.current = { cases: new Set(), global: false, notifications: false };
    };
    const schedule = () => {
      if (timer.current == null) timer.current = window.setTimeout(flush, 200);
    };

    const connect = () => {
      const source = new EventSource(persona ? `/api/events?user=${encodeURIComponent(userId)}` : "/api/events");
      es = source;
      source.addEventListener("ready", () => {
        setStatus("live");
        attempts = 0;
        if (connectedBefore) qc.invalidateQueries(); // catch up on what happened while disconnected
        connectedBefore = true;
      });
      source.addEventListener("change", (e) => {
        const { events } = JSON.parse((e as MessageEvent).data) as { events: ChangeEvent[] };
        for (const ev of events) {
          if (ev.kind === "notification") pending.current.notifications = true;
          if (ev.case_id != null) pending.current.cases.add(ev.case_id);
          else pending.current.global = true;
        }
        schedule();
      });
      source.addEventListener("resync", () => {
        qc.invalidateQueries();
      });
      source.onerror = () => {
        if (source.readyState !== EventSource.CLOSED) {
          setStatus("connecting"); // the browser is already retrying
          return;
        }
        setStatus("offline");
        source.close();
        const delay = Math.min(30_000, 1_000 * 2 ** attempts++);
        reconnectTimer = window.setTimeout(() => {
          if (!disposed) connect();
        }, delay);
      };
    };
    connect();

    const poll = window.setInterval(() => {
      if (es?.readyState !== EventSource.OPEN) qc.invalidateQueries();
    }, 20_000);
    return () => {
      disposed = true;
      es?.close();
      window.clearInterval(poll);
      if (reconnectTimer != null) window.clearTimeout(reconnectTimer);
      if (timer.current != null) window.clearTimeout(timer.current);
    };
  }, [userId, persona, qc]);

  return <Ctx.Provider value={status}>{children}</Ctx.Provider>;
}

export const useRealtimeStatus = () => useContext(Ctx);
