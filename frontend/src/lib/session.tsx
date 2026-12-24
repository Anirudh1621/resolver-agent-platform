import { useQuery, useQueryClient } from "@tanstack/react-query";
import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from "react";
import { api, ApiError, setApiUser } from "./api";
import type { Me, User } from "./types";

const KEY = "resolver.user";

function readStored(): string | null {
  try {
    return localStorage.getItem(KEY);
  } catch {
    return null;
  }
}

interface Session {
  userId: string | null;
  me: Me | undefined;
  meLoading: boolean;
  meError: Error | null;
  users: User[];
  signIn: (id: string) => void;
  signOut: () => void;
  can: (perm: string) => boolean;
  userName: (id?: string | null) => string;
  userById: (id?: string | null) => User | undefined;
}

const Ctx = createContext<Session | null>(null);

// Sign-in is simplified: the user picks one of the seeded personas. Every request carries X-User-Id and the
// server enforces permissions, so switching persona switches what the API allows.
export function SessionProvider({ children }: { children: ReactNode }) {
  const qc = useQueryClient();
  const [userId, setUserId] = useState<string | null>(() => {
    const id = readStored();
    setApiUser(id);
    return id;
  });
  const users = useQuery({ queryKey: ["users"], queryFn: api.users, staleTime: Infinity });
  const me = useQuery({ queryKey: ["me", userId], queryFn: api.me, enabled: !!userId, retry: false });

  const signIn = useCallback((id: string) => {
    try {
      localStorage.setItem(KEY, id);
    } catch {
      /* private mode: session lasts for this tab */
    }
    setApiUser(id);
    setUserId(id);
    qc.removeQueries({ predicate: (q) => q.queryKey[0] !== "users" });
  }, [qc]);

  const signOut = useCallback(() => {
    try {
      localStorage.removeItem(KEY);
    } catch {
      /* ignore */
    }
    setApiUser(null);
    setUserId(null);
    qc.clear();
  }, [qc]);

  const value = useMemo<Session>(() => {
    const list = users.data ?? [];
    const perms = me.data?.permissions ?? [];
    return {
      userId,
      me: me.data,
      meLoading: me.isLoading,
      meError: me.error,
      users: list,
      signIn,
      signOut,
      can: (perm) => perms.includes("*") || perms.includes(perm),
      userName: (id) => (id === "agent" ? "Resolver" : id === "system" ? "System" : list.find((u) => u.id === id)?.name ?? id ?? "-"),
      userById: (id) => list.find((u) => u.id === id),
    };
  }, [userId, me.data, me.isLoading, me.error, users.data, signIn, signOut]);

  // A stored id the server no longer knows (e.g. a fresh database) signs the browser out instead of failing every call.
  useEffect(() => {
    if (userId && me.error instanceof ApiError && me.error.status === 401) signOut();
  }, [userId, me.error, signOut]);

  return <Ctx.Provider value={value}>{children}</Ctx.Provider>;
}

export function useSession() {
  const ctx = useContext(Ctx);
  if (!ctx) throw new Error("useSession outside SessionProvider");
  return ctx;
}
