import { useQuery, useQueryClient } from "@tanstack/react-query";
import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from "react";
import { api, ApiError, setApiUser } from "./api";
import type { AuthConfig, Me, User } from "./types";

const KEY = "resolver.user";

function readStored(): string | null {
  try {
    return localStorage.getItem(KEY);
  } catch {
    return null;
  }
}

function store(id: string | null) {
  try {
    if (id) localStorage.setItem(KEY, id);
    else localStorage.removeItem(KEY);
  } catch {
    /* private mode: the choice lasts for this tab */
  }
}

interface Session {
  /** The signed-in person: a demo persona or a registered account. */
  userId: string | null;
  /** True for a demo persona (picked without a password), false for an account. */
  isPersona: boolean;
  me: Me | undefined;
  meLoading: boolean;
  meError: Error | null;
  users: User[];
  authConfig: AuthConfig | undefined;
  /** Sign in as a demo persona. */
  signIn: (id: string) => void;
  /** Call after a successful account sign-in or registration: the server has set the session cookie. */
  signedInWithAccount: () => void;
  signOut: () => void;
  can: (perm: string) => boolean;
  /** The public demo: the server refuses every change except a registered account's own requests and messages. */
  publicMode: boolean;
  userName: (id?: string | null) => string;
  userById: (id?: string | null) => User | undefined;
}

const Ctx = createContext<Session | null>(null);

// Two ways in. A demo persona: the id is kept in this browser and sent as X-User-Id (no password). An account: the server
// keeps the session in an HttpOnly cookie that scripts cannot read; we only ask /api/me who is signed in.
// Either way the server enforces the role's permissions.
export function SessionProvider({ children }: { children: ReactNode }) {
  const qc = useQueryClient();
  const [persona, setPersona] = useState<string | null>(() => {
    const id = readStored();
    setApiUser(id);
    return id;
  });
  const [epoch, setEpoch] = useState(0);   // a new sign-in with an account: ask the server again
  const me = useQuery({ queryKey: ["me", persona ?? "account", epoch], queryFn: api.me, retry: false });
  const userId = me.data?.id ?? null;
  const users = useQuery({ queryKey: ["users", userId], queryFn: api.users, staleTime: 5 * 60_000 });
  const authConfig = useQuery({ queryKey: ["auth-config"], queryFn: api.authConfig, staleTime: Infinity });

  const reset = useCallback(() => {
    qc.removeQueries({ predicate: (q) => q.queryKey[0] !== "auth-config" });
    setEpoch((e) => e + 1);
  }, [qc]);

  const signIn = useCallback((id: string) => {
    if (me.data?.kind === "account") void api.logout().catch(() => undefined);   // one person at a time in this browser
    store(id);
    setApiUser(id);
    setPersona(id);
    reset();
  }, [me.data?.kind, reset]);

  const signedInWithAccount = useCallback(() => {
    store(null);
    setApiUser(null);
    setPersona(null);
    reset();
  }, [reset]);

  const signOut = useCallback(() => {
    const wasAccount = !persona;
    store(null);
    setApiUser(null);
    setPersona(null);
    const done = () => {
      qc.clear();
      setEpoch((e) => e + 1);
    };
    if (wasAccount) void api.logout().catch(() => undefined).finally(done);
    else done();
  }, [persona, qc]);

  const value = useMemo<Session>(() => {
    const list = users.data ?? [];
    const perms = me.data?.permissions ?? [];
    const locked = me.data?.locked_permissions ?? [];
    const publicMode = !!authConfig.data?.public_mode;
    // On the public demo only viewing stays, plus an account's own requests and messages, so no control is offered that the server refuses.
    const publicAllows = (perm: string) => perm === "case.view_all" || (!persona && (perm === "case.create" || perm === "case.message"));
    return {
      userId,
      isPersona: !!persona,
      me: me.data,
      meLoading: me.isLoading,
      meError: me.error,
      users: list,
      authConfig: authConfig.data,
      signIn,
      signedInWithAccount,
      signOut,
      can: (perm) => !locked.includes(perm) && (perms.includes("*") || perms.includes(perm)) && (!publicMode || publicAllows(perm)),
      publicMode,
      userName: (id) => (id === "agent" ? "Resolver" : id === "system" ? "System" : list.find((u) => u.id === id)?.name ?? id ?? "-"),
      userById: (id) => list.find((u) => u.id === id),
    };
  }, [userId, persona, me.data, me.isLoading, me.error, users.data, authConfig.data, signIn, signedInWithAccount, signOut]);

  // A stored persona the server no longer knows (e.g. a fresh database) signs the browser out instead of failing every call.
  useEffect(() => {
    if (persona && me.error instanceof ApiError && me.error.status === 401) signOut();
  }, [persona, me.error, signOut]);

  return <Ctx.Provider value={value}>{children}</Ctx.Provider>;
}

export function useSession() {
  const ctx = useContext(Ctx);
  if (!ctx) throw new Error("useSession outside SessionProvider");
  return ctx;
}
