import type {
  Account, AuthConfig, Analytics, Approval, CaseDetail, CaseSummary, Conflict, EvalResults, Fault, Health, KnowledgeDetail, KnowledgeItem,
  Me, Metrics, Notification, Overview, PrdVersion, RolesInfo, SystemInfo, Ticket, TicketStatus, User, AuditEntry,
} from "./types";

export class ApiError extends Error {
  constructor(public status: number, message: string) {
    super(message);
  }
}

let currentUser: string | null = null;
export const setApiUser = (id: string | null) => {
  currentUser = id;
};
export const getApiUser = () => currentUser;

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  // X-Resolver-Client: another site cannot add this header, so the server knows a change made with the session cookie came from this app.
  const headers: Record<string, string> = { "Content-Type": "application/json", "X-Resolver-Client": "web", ...(init.headers as Record<string, string>) };
  if (currentUser) headers["X-User-Id"] = currentUser;   // a demo persona; a registered account uses its session cookie
  let res: Response;
  try {
    res = await fetch(path, { ...init, headers });
  } catch {
    throw new ApiError(0, "Cannot reach the Resolver server. Check that it is running.");
  }
  if (!res.ok) {
    let message = res.statusText || `HTTP ${res.status}`;
    try {
      const body = await res.json();
      if (typeof body.detail === "string") message = body.detail;
      else if (Array.isArray(body.detail)) message = body.detail.map((d: { msg: string }) => d.msg).join("; ");
    } catch {
      /* not JSON */
    }
    throw new ApiError(res.status, message);
  }
  const type = res.headers.get("content-type") || "";
  return (type.includes("json") ? res.json() : res.text()) as Promise<T>;
}

const post = <T = { ok: boolean }>(path: string, body?: unknown) =>
  request<T>(path, { method: "POST", body: JSON.stringify(body ?? {}) });

export const api = {
  health: () => request<Health>("/api/health"),
  users: () => request<User[]>("/api/users"),
  me: () => request<Me>("/api/me"),
  authConfig: () => request<AuthConfig>("/api/auth/config"),
  register: (body: { name: string; email: string; password: string; title?: string; department?: string }) =>
    post<User>("/api/auth/register", body),
  login: (email: string, password: string) => post<User>("/api/auth/login", { email, password }),
  logout: () => post("/api/auth/logout"),
  forgotPassword: (email: string) => post<{ ok: boolean; detail: string }>("/api/auth/forgot", { email }),
  resetPassword: (token: string, password: string) => post("/api/auth/reset", { token, new: password }),
  updateProfile: (body: { name: string; title: string; department: string }) => post<User>("/api/auth/profile", body),
  changePassword: (current: string, password: string) => post("/api/auth/password", { current, new: password }),
  accounts: () => request<Account[]>("/api/admin/accounts"),
  updateAccount: (id: string, body: { role?: string; department?: string; disabled?: boolean }) =>
    post<User>(`/api/admin/accounts/${encodeURIComponent(id)}`, body),
  overview: () => request<Overview>("/api/overview"),

  cases: () => request<CaseSummary[]>("/api/cases"),
  case: (id: number) => request<CaseDetail>(`/api/cases/${id}`),
  createCase: (text: string) => post<{ id: number }>("/api/cases", { text }),
  /** `version`: the answer to confirm that the person could see when they wrote this ("" if there was none). */
  sendMessage: (id: number, text: string, version: string) => post(`/api/cases/${id}/messages`, { text, version }),
  addParticipant: (id: number, userId: string) => post(`/api/cases/${id}/participants`, { text: userId }),
  retry: (id: number) => post<{ ok: boolean; queued: boolean; detail?: string }>(`/api/cases/${id}/retry`),
  feedback: (id: number, body: { target: string; verdict: string; correction?: string; comment?: string }) =>
    post(`/api/cases/${id}/feedback`, body),
  close: (id: number, text: string) => post(`/api/cases/${id}/close`, { text }),
  confirm: (id: number, version: string) => post<{ ok: boolean; status: string }>(`/api/cases/${id}/confirm`, { version }),
  decideDuplicate: (id: number, body: { other: number; different: boolean; comment: string }) =>
    post<{ ok: boolean; standing: string }>(`/api/cases/${id}/duplicate-check`, body),
  checkLive: (id: number) => post<{ ok: boolean; status: string; summary: string; case_status: string }>(`/api/cases/${id}/check-live`),
  reopen: (id: number, text: string) => post<{ ok: boolean; status: string }>(`/api/cases/${id}/reopen`, { text }),
  caseContext: (id: number) => request<string>(`/api/cases/${id}/context`),
  caseReport: (id: number) => request<string>(`/api/cases/${id}/report.md`),
  prdMarkdown: (id: number) => request<string>(`/api/cases/${id}/prd.md`),
  prdVersion: (id: number, v: number) => request<PrdVersion>(`/api/cases/${id}/prd/versions/${v}`),

  approvals: () => request<Approval[]>("/api/approvals"),
  approvalHistory: () => request<Approval[]>("/api/approvals/history"),
  decide: (id: number, decision: "approved" | "rejected", comment: string) =>
    post<{ ok: boolean; case_status: string }>(`/api/approvals/${id}/decide`, { decision, comment }),
  conflicts: () => request<Conflict[]>("/api/conflicts"),
  resolveConflict: (id: number, outcome: string, statement: string, comment: string) =>
    post(`/api/conflicts/${id}/resolve`, { outcome, statement, comment }),
  confirmDecision: (id: number, accept: boolean, statement: string) => post<{ ok: boolean; status: string }>(`/api/decisions/${id}/confirm`, { accept, statement }),
  tickets: () => request<Ticket[]>("/api/tickets"),
  updateTicket: (id: number, status: TicketStatus, blocked_reason = "", comment = "") =>
    request(`/api/tickets/${id}`, { method: "PATCH", body: JSON.stringify({ status, blocked_reason, comment }) }),

  notifications: () => request<Notification[]>("/api/notifications"),
  readAll: () => post("/api/notifications/read"),
  readOne: (id: number) => post(`/api/notifications/${id}/read`),

  knowledge: (q: string, kind = "") =>
    request<KnowledgeItem[]>(`/api/knowledge?q=${encodeURIComponent(q)}&kind=${encodeURIComponent(kind)}`),
  knowledgeItem: (id: string) => request<KnowledgeDetail>(`/api/knowledge/${encodeURIComponent(id)}`),

  metrics: () => request<Metrics>("/api/metrics"),
  analytics: () => request<Analytics>("/api/analytics"),
  evals: () => request<EvalResults>("/api/evals"),
  evalReport: (name: string) => request<string>(`/api/evals/${name}`),

  roles: () => request<RolesInfo>("/api/roles"),
  system: () => request<SystemInfo>("/api/admin/system"),
  models: () => request<{ current: string; models: string[] }>("/api/admin/models"),
  setModel: (model: string) => post<{ ok: boolean; model: string }>("/api/admin/model", { model }),
  audit: (params: { action?: string; case_id?: string; failed_only?: boolean; before_id?: number; limit?: number }) => {
    const q = new URLSearchParams();
    if (params.action) q.set("action", params.action);
    if (params.case_id) q.set("case_id", params.case_id);
    if (params.failed_only) q.set("failed_only", "true");
    if (params.before_id) q.set("before_id", String(params.before_id));
    q.set("limit", String(params.limit ?? 100));
    return request<AuditEntry[]>(`/api/audit?${q}`);
  },
  faults: () => request<Fault[]>("/api/admin/faults"),
  setFault: (name: string, enabled: boolean) => post("/api/admin/faults", { name, enabled }),
  runFollowups: (hours: number) =>
    post<{ followups: number; reminders: number; retries: number }>(`/api/admin/run-followups?advance_hours=${hours}`),
  resetSandbox: () => post("/api/admin/reset-sandbox"),
};

export function downloadText(filename: string, text: string, type = "text/markdown") {
  const url = URL.createObjectURL(new Blob([text], { type }));
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
