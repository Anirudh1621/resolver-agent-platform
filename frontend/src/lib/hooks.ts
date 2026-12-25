import { useQuery } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { api } from "./api";

export function useMediaQuery(query: string) {
  const [matches, setMatches] = useState(() => typeof window !== "undefined" && window.matchMedia(query).matches);
  useEffect(() => {
    const mql = window.matchMedia(query);
    const on = () => setMatches(mql.matches);
    on();
    mql.addEventListener("change", on);
    return () => mql.removeEventListener("change", on);
  }, [query]);
  return matches;
}

/** True while focus is in a field, so single-key shortcuts do not fire while typing. */
export const isTyping = (e: KeyboardEvent) => {
  const t = e.target as HTMLElement | null;
  return !!t && (t.isContentEditable || ["INPUT", "TEXTAREA", "SELECT"].includes(t.tagName));
};

export function useDocumentTitle(title?: string) {
  useEffect(() => {
    document.title = title ? `${title} · Resolver` : "Resolver";
  }, [title]);
}

export function safeStorage() {
  try {
    return window.localStorage;
  } catch {
    return undefined;
  }
}

/** The server's public read-only demo flag (every change is refused there; the UI explains instead of erroring). */
export function usePublicMode() {
  const health = useQuery({ queryKey: ["health"], queryFn: api.health, staleTime: 60_000 });
  return !!health.data?.public_mode;
}
