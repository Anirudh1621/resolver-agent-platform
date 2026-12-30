// Shapes returned by the Resolver API (resolver/api/*). Kept in one place so every screen agrees.

export type Role = "requester" | "pm" | "engineer" | "compliance" | "finance" | "admin";

export interface User {
  id: string;
  name: string;
  role: Role;
  title: string;
  /** "demo": a seeded persona anyone may pick; "account": a registered person who signs in */
  kind?: "demo" | "account";
  department?: string;
}

export interface Me extends User {
  permissions: string[];
  /** Installation-wide permissions a demo persona may not use while registered accounts exist (enforced by the server). */
  locked_permissions?: string[];
  email?: string | null;
  created_at?: string | null;
}

export interface AuthConfig {
  registration: boolean;
  demo_personas: boolean;
  public_mode: boolean;
  password_min: number;
  /** false: no email service and no local reset links, so there is no password recovery */
  password_reset: boolean;
  password_reset_note: string | null;
}

export interface Account {
  id: string;
  name: string;
  title: string;
  department: string;
  role: Role;
  email: string;
  disabled: number;
  created_at: string;
}

export type Category = "bug" | "new_feature" | "enhancement" | "config_or_operational" | "duplicate" | "unclear";

export interface CaseSummary {
  id: number;
  title: string;
  status: string;
  requester_id: string;
  participants: string[];
  category: Category | null;
  confidence: number | null;
  priority: string;
  busy: number;
  needs_human: number;
  pending_retry: number;
  has_error: boolean;
  duplicate_of: number | null;
  summary: string;
  created_at: string;
  updated_at: string;
  message_count: number;
  /** Seeded, labelled example (not real work). */
  is_example?: number;
}

export interface ClassificationEntry {
  category: Category;
  confidence: number;
  rationale: string;
  evidence?: string[];
  at: string;
  by: string;
  duplicate_of?: number;
}

export interface Fact {
  value: string;
  source: string;
  at: string;
  previous?: { value: string; source: string; at: string }[];
}

export interface CaseRecord {
  id: number;
  title: string;
  description: string;
  requester_id: string;
  status: string;
  classification: Partial<ClassificationEntry> & { history?: ClassificationEntry[] };
  facts: Record<string, Fact>;
  open_questions: string[];
  summary: string;
  resolution: string;
  priority: string;
  duplicate_of: number | null;
  /** This case is linked to a report the viewer may not open. */
  duplicate_hidden?: boolean;
  participants: string[];
  busy: number;
  pending_retry: number;
  needs_human: number;
  last_error: string | null;
  /** When the next automatic retry of a failed turn is due; null when retries are paused (configuration error). */
  next_retry_at?: string | null;
  retry_count?: number;
  /** Set when the requester confirmed the delivered fix or answer solved their problem. */
  confirmed_at?: string | null;
  confirmed_by?: string | null;
  is_example?: number;
  created_at: string;
  updated_at: string;
}

/** One recorded fact about a case, written by the platform and never by the model. */
export interface StatusItem {
  tone: "done" | "pending" | "attention";
  text: string;
  /** "repair": only names the repair's stage, which the progress card shows */
  part?: "repair";
}

export interface Message {
  id: number;
  case_id: number;
  author_type: "user" | "agent" | "event";
  author_id: string | null;
  content: string;
  /** `scripted` marks agent-side messages written by a setup script (examples, browser-test fixtures), not a model. */
  meta: { turn_id?: string; steps?: number; scripted?: "example" | "test_fixture"; status?: StatusItem[]; answer_shown?: string };
  created_at: string;
}

export interface AuditEntry {
  id: number;
  ts: string;
  case_id: number | null;
  turn_id: string | null;
  actor_type: "agent" | "user" | "system";
  actor_id: string | null;
  action: string;
  details: Record<string, unknown> & { args?: unknown; result?: string; risk?: string };
  ok: number;
  latency_ms: number | null;
  case_title?: string;
}

export interface Turn {
  turn_id: string;
  case_id: number;
  trigger: string | null;
  started_at: string;
  ended_at: string | null;
  duration_s: number | null;
  steps: number;
  tool_calls: number;
  tool_errors: number;
  tools: string[];
  llm_calls: number;
  llm_errors: number;
  prompt_tokens: number;
  completion_tokens: number;
  llm_ms: number;
  cost_usd: number;
  budget_exhausted: boolean;
  status: "completed" | "failed" | "running" | "incomplete";
}

export interface FixAttempt {
  id: number;
  attempt_no: number;
  hypothesis: string;
  root_cause: string;
  changed_files: string[];
  diff: string;
  base_attempt_id: number | null;
  test_status: "not_run" | "passed" | "failed" | "error";
  test_output: string;
  /** Does the attempt's new test fail on the original code (proving the bug) and pass on the candidate? */
  regression?: { status?: "proven" | "not_failing" | "invalid" | "missing" | "not_run"; detail?: string; failing_on_original?: string[] };
  /** The latest recorded outcome verification of this attempt (independent reference, all days and segments). */
  verification?: Verification | null;
  /** Whether the platform would open a repair request from this attempt now, and why not. */
  gate?: { ok: boolean; reason: string; verification?: string };
  /** Why the last full test run failed, classified by the platform. */
  failure?: { kind?: string; detail?: string; file?: string | null } | null;
  /** For engineers: how the code of an unverified attempt compares with the reference. Never counts as verification. */
  diagnostic?: { status?: "matches" | "differs" | string; summary?: string; mismatches?: number } | null;
  /** Repairs of the agent's own test that could not run. */
  corrections?: { path: string; reason: string; before: string; after: string; created_at: string }[];
  /** A requester's view: the proposal is kept for staff, and status_text gives the recorded status instead. */
  staff_only?: boolean;
  status_text?: string;
  created_at: string;
}

export interface VerificationPass {
  name: string;
  days_ok: number;
  days_total: number;
  combos_ok: number;
  combos_total: number;
  mismatches: number;
}

export interface Verification {
  id: number;
  status: "passed" | "failed" | "error" | "unsupported";
  summary: string;
  verifier: string;
  complaint: { path: string; params: Record<string, string> } | null;
  coverage: { passes?: VerificationPass[]; checks?: string[]; unrelated_requests?: number; unrelated_changed?: number } | null;
  /** Examples of remaining differences: a day/portfolio field (expected vs actual), or an unrelated request that changed. */
  mismatches: { date?: string; portfolio?: string; field?: string; expected?: unknown; actual?: unknown; pass?: string;
    request?: string }[] | null;
  created_at: string;
}

export interface PullRequest {
  id: number;
  case_id: number;
  attempt_id: number;
  title: string;
  description: string;
  diff: string;
  /** A requester's view: the description is the recorded status, and the code change is kept for staff. */
  staff_only?: boolean;
  /** reverted: it was deployed, and a reset of the sample service removed it from production again. */
  status: "open" | "merged" | "rejected" | "closed" | "reverted";
  reviewer_id: string | null;
  review_comment: string | null;
  /** The platform's check of the live service after the merge. Empty for repairs merged by an older version. */
  live_check: { status?: "pending" | "running" | "passed" | "failed" | "error" | "unsupported"; summary?: string; tries?: number; at?: string; reverted_at?: string };
  /** The deployment was cut off and the platform could not prove what belongs in production: an engineer has to. */
  recovery: { detail: string; at: string } | null;
  created_at: string;
  updated_at: string;
}

export interface Ticket {
  id: number;
  case_id: number;
  kind: string;
  title: string;
  description: string;
  acceptance_criteria: string[];
  assignee_role: string;
  status: TicketStatus;
  blocked_reason: string | null;
  depends_on: number[];
  created_at: string;
  updated_at: string;
  case_title?: string;
}

export type TicketStatus = "todo" | "in_progress" | "blocked" | "done" | "wont_do";

export interface ApprovalDetails {
  changes?: { setting: string; current: unknown; proposed: unknown }[];
  scope?: string;
  reason?: string;
  impact?: string;
  warnings?: string[];
  confirmed_decisions?: string[];
  proposed_decisions?: string[];
  open_questions?: string[];
  missing_targets?: string[];
}

export interface Approval {
  id: number;
  case_id: number;
  kind: string;
  subject_ref: string | null;
  requested_role: string;
  summary: string;
  status: "pending" | "approved" | "rejected" | "superseded";
  decided_by: string | null;
  comment: string | null;
  created_at: string;
  decided_at: string | null;
  case_title?: string;
  /** Why approving would be refused right now (stale content, open conflicts, failed repair evidence). */
  blockers?: string[];
  details?: ApprovalDetails | null;
  /** False for an approver who may decide but not open the case (Finance). */
  can_open_case?: boolean;
}

export interface Decision {
  id: number;
  case_id: number;
  topic: string;
  statement: string;
  status: "proposed" | "agreed" | "superseded" | "rejected";
  source_user: string | null;
  agreed_by: string | null;
  superseded_by: number | null;
  /** The person's own words the decision was taken from. */
  quote?: string | null;
  confirmed_via?: "message" | "app" | "arbitration" | null;
  confirmation_asked_at?: string | null;
  created_at: string;
  updated_at: string;
}

export interface Conflict {
  id: number;
  case_id: number;
  decision_id: number;
  existing_statement: string;
  proposed_statement: string;
  raised_by: string | null;
  rationale: string;
  status: "open" | "resolved";
  resolution: string | null;
  resolved_by: string | null;
  resolved_at: string | null;
  created_at: string;
  case_title?: string;
  /** 'compliance' when a compliance policy or officer is involved: then only compliance (or admin) decides. */
  domain?: "product" | "compliance";
  arbiter?: "pm" | "compliance";
  can_resolve?: boolean;
}

export interface PrdApprovalState {
  valid: boolean;
  reason: string;
  approval_id: number | null;
  pending_approval_id: number | null;
  open_conflicts: string[];
  prd_version: number | null;
  open_items?: number;
}

export interface Prd {
  case_id: number;
  version: number;
  sections: Record<string, string>;
  status: "draft" | "approved" | "awaiting_approval" | string;
  updated_at: string;
}

export interface PrdVersionMeta {
  version: number;
  change_note: string;
  author: string;
  created_at: string;
}

export interface PrdVersion extends PrdVersionMeta {
  sections: Record<string, string>;
  decisions: Decision[];
}

export interface Followup {
  id: number;
  case_id: number;
  due_at: string;
  reason: string;
  status: "pending" | "done" | "cancelled";
  /** Scheduled by the platform because the case waits for someone. */
  auto?: number;
  created_at: string;
}

export interface FeedbackEntry {
  id: number;
  case_id: number;
  user_id: string;
  target: string;
  verdict: string;
  correction: string | null;
  comment: string | null;
  created_at: string;
}

export interface SimilarCase {
  case_id: number;
  /** Absent for a case the viewer may not see (listed as confidential: id, status and similarity only). */
  confidential?: boolean;
  title: string;
  status: string;
  category: Category | null;
  score: number;
  likely_duplicate: boolean;
  matched_terms: string[];
  summary: string;
  resolution: string;
}

export interface Metrics {
  llm: { calls: number; failed_calls: number; prompt_tokens: number; completion_tokens: number; est_cost_usd: number;
    latency_ms_p50: number; latency_ms_p95: number };
  agent: { turns: number; avg_llm_calls_per_turn: number; tool_calls: number; tool_errors: number; tool_error_rate: number;
    tool_usage: Record<string, number>; reclassifications: number; step_budget_exhausted: number };
  quality: { feedback_total: number; feedback_incorrect: number; classification_corrections: number };
  cases: { total: number; by_status: Record<string, number> };
}

export interface CaseDetail {
  case: CaseRecord;
  messages: Message[];
  prd: Prd | null;
  prd_sections: string[];
  prd_versions: PrdVersionMeta[];
  decisions: Decision[];
  conflicts: Conflict[];
  attempts: FixAttempt[];
  pull_requests: PullRequest[];
  tickets: Ticket[];
  approvals: Approval[];
  followups: Followup[];
  feedback: FeedbackEntry[];
  activity: AuditEntry[];
  turns: Turn[];
  similar_cases: SimilarCase[];
  metrics: Metrics;
  prd_approval?: PrdApprovalState;
  conflict_arbiters?: Record<string, "pm" | "compliance">;
  status_items?: StatusItem[];
  repair_status?: RepairStatus | null;
  /** The answer that waits for the requester's confirmation. `version` is sent back, so an outdated page cannot confirm a newer answer. */
  to_confirm?: { text: string; full_text?: string; version: string } | null;
  prd_open_items?: ApprovalDetails;
  /** Staff only. */
  duplicate_check?: {
    may_decide: boolean;
    open: { id: number; title: string; status: string }[];
    dismissed: DuplicateAnswer[];
  } | null;
  blocked_edits?: { at: string; path?: string; reason?: string }[];
}

export interface Notification {
  id: number;
  recipient: string;
  case_id: number | null;
  message: string;
  read: number;
  created_at: string;
}

export interface SeriesPoint {
  t: string;
  created: number;
  resolved: number;
  escalated: number;
  llm_calls: number;
  tokens: number;
  tool_calls: number;
  tool_errors: number;
}

export interface Outcomes {
  total: number;
  by_status: Record<string, number>;
  open: number;
  resolved: number;
  escalated: number;
  duplicates: number;
  autonomous: number;
  decided: number;
  autonomous_rate: number | null;
  escalation_rate: number | null;
  resolution_minutes_avg: number | null;
  resolution_minutes_median: number | null;
}

export interface Analytics {
  bucket: "hour" | "day";
  series: SeriesPoint[];
  outcomes: Outcomes;
  classification: { by_category: Record<string, number>; reclassifications: number; human_corrections: number;
    labelled: number; correct: number; accuracy: number | null };
  tools: { name: string; calls: number; errors: number; avg_ms: number; p95_ms: number }[];
  llm: {
    calls: number; failed: number; prompt_tokens: number; completion_tokens: number; cost_usd: number;
    latency_ms_p50: number; latency_ms_p95: number; latency_ms_avg: number;
    by_model: { model: string; calls: number; tokens: number; failed: number }[];
    by_case: { case_id: number; title: string; calls: number; prompt_tokens: number; completion_tokens: number; cost_usd: number }[];
    recent: { id: number; ts: string; case_id: number | null; latency_ms: number; prompt_tokens: number; completion_tokens: number; ok: boolean }[];
  };
  turns: { count: number; avg_steps: number; avg_duration_s: number | null; avg_llm_calls: number; budget_exhausted: number; llm_errors: number };
  fixes: { attempts: number; passed: number; failed: number; errored: number; prs: number; prs_merged: number; prs_rejected: number; prs_open: number };
  approvals: { by_kind: { kind: string; pending: number; approved: number; rejected: number; superseded: number }[];
    pending: number; avg_wait_minutes: number | null };
}

export interface Overview {
  user: Me;
  counts: { total: number; active: number; resolved: number; escalated: number; waiting_on_humans: number;
    my_approvals: number; open_conflicts: number; unread_notifications: number };
  outcomes: Outcomes;
  series: SeriesPoint[];
  bucket: "hour" | "day";
  llm_summary: { calls: number; failed: number; prompt_tokens: number; completion_tokens: number;
    latency_ms_p50: number; latency_ms_p95: number; cost_usd: number };
  approvals: Approval[];
  attention: { id: number; title: string; status: string; needs_human: boolean; error: string }[];
  recent_cases: { id: number; title: string; status: string; priority: string; category: Category | null; busy: boolean; updated_at: string }[];
  activity: AuditEntry[];
  health: {
    llm: { provider: string; model: string; configured: boolean };
    last_call: { ts: string; ok: number; latency_ms: number; error: string | null; model: string } | null;
    recent_error_rate: number | null;
    busy_cases: number;
    pending_retries: number;
    needs_human: number;
    faults: string[];
    worker_running: boolean;
    worker_enabled?: boolean;
    live_clients: number;
    autofix_enabled: boolean;
  };
}

export interface KnowledgeItem {
  id: string;
  kind: string;
  title: string;
  status: string;
  authority: number;
  superseded_by: string | null;
  updated: string;
  source: string;
  preview?: string;
  words?: number;
  score?: number;
  relevance?: number;
  content?: string;
  signals?: { lexical_rank: number | null; bm25: number; semantic_rank: number | null; semantic: number | null; matched_terms: string[] };
}

export interface KnowledgeDetail {
  id: string;
  kind: string;
  title: string;
  content: string;
  source: string;
  authority: number;
  status: string;
  superseded_by: string | null;
  updated_at: string;
  words: number;
  supersedes: { id: string; title: string }[];
  related: KnowledgeItem[];
}

export interface EvalCaseRow {
  case: string;
  result: "PASS" | "FAIL" | "ERROR";
  checks: string;
  category: string;
  status: string;
  calls: string;
  tokens: string;
  time: string;
  expected_category: string[] | null;
  category_correct: boolean | null;
}

export interface EvalRun {
  name: string;
  model: string | null;
  cases: EvalCaseRow[];
  passed: number;
  total: number;
  failed_checks: string[];
}

export interface EvalResults {
  runs: EvalRun[];
  summary: { runs: number; case_runs: number; passed: number; classification_graded: number;
    classification_correct: number; classification_accuracy: number | null };
}

export interface SystemInfo {
  uptime_s: number;
  python: string;
  db_bytes: number;
  tables: Record<string, number>;
  worker_running: boolean;
  worker_enabled?: boolean;
  followup_interval_s: number;
  live_clients: number;
  agent: Record<string, number | boolean>;
  llm: { provider: string; model: string; base_url: string; configured: boolean; min_interval_s: number; timeout_s: number;
    max_retries: number; temperature: number | null; cost_per_mtok_in: number; cost_per_mtok_out: number; presets: string[] };
  embeddings: { enabled: boolean; model: string | null; cooling_down: boolean; last_error: string | null };
  busy_cases: { id: number; title: string }[];
}

export interface RolesInfo {
  roles: { role: Role; description: string; all: boolean; permissions: string[] }[];
  permissions: string[];
  agent_tools: { name: string; risk: string; enabled: boolean; description: string }[];
}

export interface Fault {
  name: string;
  description: string;
  enabled: boolean;
  /** Faults switch themselves off; null when disabled or when auto-off is turned off. */
  expires_at?: string | null;
}

export interface Health {
  ok: boolean;
  uptime_s: number;
  llm: { provider: string; model: string; configured: boolean; base_url: string; fallback_model?: string | null;
    budget?: { calls: number; call_budget: number | null; tokens: number; token_budget: number | null; exhausted: boolean } };
  autofix_enabled: boolean;
  embeddings: boolean;
  /** Read-only public demo: every change is refused by the server. */
  public_mode?: boolean;
  limits?: { writes_per_minute: number | null; agent_concurrency: number };
  background_workers?: boolean;
}

/** Why a similar report is (or is said to be) another problem. `standing`: is that confirmed? `holds`: it keeps repairs waiting now. */
export interface DuplicateAnswer {
  id: number;
  reason: string;
  by: string;
  at: string;
  unconfirmed: boolean;
  standing: "different" | "pending" | "not_different";
  holds: boolean;
  confirmed_via: "report" | "staff" | null;
  confirmed_by: string | null;
  comment: string;
}

export interface RepairStatus {
  attempt: number | null;
  stage: string;
  title: string;
  detail: string;
  steps: ("done" | "waiting" | "attention")[];
}
