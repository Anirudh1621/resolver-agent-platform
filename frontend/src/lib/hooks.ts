import { useEffect, useState } from "react";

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
