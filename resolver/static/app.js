// Resolver UI: vanilla JS, polls the API. No build step.
const S = { user: localStorage.getItem("user") || "riya", users: [], me: null, caseId: null, detail: null,
  tab: "overview", view: "cases", lastMsgSig: "", lastTabSig: "" };
const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

async function api(path, opts = {}) {
  const res = await fetch(path, { ...opts, headers: { "Content-Type": "application/json", "X-User-Id": S.user, ...(opts.headers || {}) } });
  if (!res.ok) {
    let msg = res.statusText;
    try { msg = (await res.json()).detail || msg; } catch (e) {}
    if (!opts.quiet) alert(`Error ${res.status}: ${msg}`);
    throw new Error(msg);
  }
  const ct = res.headers.get("content-type") || "";
  return ct.includes("json") ? res.json() : res.text();
}
const post = (p, body) => api(p, { method: "POST", body: JSON.stringify(body || {}) });

// Minimal markdown: paragraphs, lists, bold, code, headings.
function md(text) {
  const lines = esc(text).split("\n");
  let html = "", list = null;
  const inline = (s) => s.replace(/`([^`]+)`/g, "<code>$1</code>").replace(/\*\*([^*]+)\*\*/g, "<b>$1</b>");
  for (const ln of lines) {
    const ul = ln.match(/^\s*[-*] (.*)/), ol = ln.match(/^\s*\d+[.)] (.*)/);
    if (ul || ol) {
      const tag = ul ? "ul" : "ol";
      if (list !== tag) { if (list) html += `</${list}>`; html += `<${tag}>`; list = tag; }
      html += `<li>${inline((ul || ol)[1])}</li>`; continue;
    }
    if (list) { html += `</${list}>`; list = null; }
    const h = ln.match(/^#{1,4} (.*)/);
    if (h) html += `<p><b>${inline(h[1])}</b></p>`;
    else if (ln.trim()) html += `<p>${inline(ln)}</p>`;
  }
  if (list) html += `</${list}>`;
  return html;
}
const chip = (v, extra = "") => v ? `<span class="chip ${esc(v)} ${extra}">${esc(v)}</span>` : "";
const userName = (id) => (S.users.find((u) => u.id === id) || { name: id }).name;
const can = (perm) => S.me && (S.me.permissions.includes("*") || S.me.permissions.includes(perm));

// ------------------------------------------------------------------ boot
async function boot() {
  S.users = await api("/api/users");
  $("userSel").innerHTML = S.users.map((u) => `<option value="${u.id}">${esc(u.name)} - ${esc(u.title)} (${u.role})</option>`).join("");
  $("userSel").value = S.user;
  $("userSel").onchange = async (e) => { S.user = e.target.value; localStorage.setItem("user", S.user); await loadMe(); S.lastMsgSig = S.lastTabSig = ""; refresh(); };
  const h = await api("/api/health");
  $("llmBadge").textContent = `${h.llm.provider} / ${h.llm.model}` + (h.llm.configured ? "" : " (NOT CONFIGURED)");
  $("llmBadge").className = "badge " + (h.llm.configured ? "ok" : "bad");
  document.querySelectorAll(".nav").forEach((b) => b.onclick = () => showView(b.dataset.view));
  document.querySelectorAll(".tab").forEach((b) => b.onclick = () => { S.tab = b.dataset.tab; S.lastTabSig = "";
    document.querySelectorAll(".tab").forEach((x) => x.classList.toggle("active", x === b)); renderTab(); });
  document.querySelectorAll(".ex").forEach((a) => a.onclick = (e) => { e.preventDefault(); $("newCaseText").value = a.textContent; });
  $("newCaseBtn").onclick = newCase;
  $("sendBtn").onclick = send;
  $("msgText").onkeydown = (e) => { if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) send(); };
  $("notifBtn").onclick = toggleNotifs;
  $("modalClose").onclick = () => $("modal").classList.add("hidden");
  $("kbBtn").onclick = searchKb;
  $("kbQuery").onkeydown = (e) => { if (e.key === "Enter") searchKb(); };
  $("runFollowups").onclick = async () => { const r = await post(`/api/admin/run-followups?advance_hours=${$("advHours").value || 0}`); alert(JSON.stringify(r)); };
  $("resetSandbox").onclick = async () => { if (confirm("Reset the sample service to its original (buggy) code?")) { await post("/api/admin/reset-sandbox"); alert("Sandbox reset."); } };
  const fromHash = parseInt(location.hash.replace("#case-", ""));
  if (fromHash) S.caseId = fromHash;
  await loadMe();
  refresh();
  setInterval(refresh, 2500);
}

async function loadMe() { S.me = await api("/api/me"); }

function showView(v) {
  S.view = v;
  document.querySelectorAll(".nav").forEach((b) => b.classList.toggle("active", b.dataset.view === v));
  document.querySelectorAll(".view").forEach((el) => el.classList.toggle("hidden", el.id !== `view-${v}`));
  if (v === "approvals") renderApprovals();
  if (v === "metrics") renderMetrics();
  if (v === "knowledge") searchKb();
  if (v === "admin") renderAdmin();
}

async function refresh() {
  try {
    const [cases, notifs, aps] = await Promise.all([api("/api/cases"), api("/api/notifications"), api("/api/approvals")]);
    renderCaseList(cases);
    const unread = notifs.filter((n) => !n.read).length;
    $("notifCount").textContent = unread; $("notifCount").classList.toggle("hidden", !unread);
    $("notifPanel").innerHTML = notifs.map((n) => `<div class="n ${n.read ? "" : "unread"}" data-case="${n.case_id || ""}">
      <div>${esc(n.message)}</div><div class="muted" style="font-size:11px">${esc(n.recipient)} · ${esc(n.created_at)}</div></div>`).join("") || "<div class='muted'>No notifications</div>";
    $("notifPanel").querySelectorAll(".n").forEach((el) => el.onclick = () => { if (el.dataset.case) { openCase(+el.dataset.case); $("notifPanel").classList.add("hidden"); } });
    $("apCount").textContent = aps.length; $("apCount").classList.toggle("hidden", !aps.length);
    if (S.caseId && S.view === "cases") await loadCase();
  } catch (e) { console.error(e); }
}

async function toggleNotifs() {
  const p = $("notifPanel");
  p.classList.toggle("hidden");
  if (!p.classList.contains("hidden")) await post("/api/notifications/read");
}

// ------------------------------------------------------------------ cases
function renderCaseList(cases) {
  $("caseList").innerHTML = cases.map((c) => `<div class="case-item ${c.id === S.caseId ? "active" : ""}" data-id="${c.id}">
    <div class="t">#${c.id} ${esc(c.title)}</div>
    <div class="m">${chip(c.status)}${chip(c.category)} ${c.busy ? "working..." : ""} ${c.needs_human ? "needs human" : ""}<br>${esc(userName(c.requester_id))} · ${esc(c.updated_at)}</div></div>`).join("")
    || "<div class='muted' style='padding:10px'>No cases visible to you yet.</div>";
  $("caseList").querySelectorAll(".case-item").forEach((el) => el.onclick = () => openCase(+el.dataset.id));
}

function openCase(id) { S.caseId = id; S.lastMsgSig = S.lastTabSig = ""; location.hash = `case-${id}`; showView("cases"); loadCase(); }

async function newCase() {
  const text = $("newCaseText").value.trim();
  if (!text) return;
  $("newCaseBtn").disabled = true;
  try { const r = await post("/api/cases", { text }); $("newCaseText").value = ""; openCase(r.id); refresh(); }
  finally { $("newCaseBtn").disabled = false; }
}

async function send() {
  const text = $("msgText").value.trim();
  if (!text || !S.caseId) return;
  await post(`/api/cases/${S.caseId}/messages`, { text });
  $("msgText").value = "";
  loadCase();
}

function closeCaseView() {
  S.caseId = null; S.detail = null; S.lastMsgSig = S.lastTabSig = "";
  $("caseHeader").textContent = "Select or raise a case.";
  $("messages").innerHTML = ""; $("tabBody").innerHTML = "";
  $("busy").classList.add("hidden"); $("errorBar").classList.add("hidden");
}

async function loadCase() {
  let d;
  // Quiet: after switching user, the open case may not be visible to the new user (RBAC); just close it.
  try { d = await api(`/api/cases/${S.caseId}`, { quiet: true }); } catch (e) { closeCaseView(); return; }
  S.detail = d;
  const c = d.case, cls = c.classification || {};
  $("caseHeader").innerHTML = `<h3>#${c.id} ${esc(c.title)}</h3>${chip(c.status)}${chip(cls.category)}
    ${cls.confidence != null ? `<span class="muted">confidence ${Math.round(cls.confidence * 100)}%</span>` : ""}
    <span class="muted"> · requester ${esc(userName(c.requester_id))} · priority ${esc(c.priority)}</span>
    ${c.duplicate_of ? ` · duplicate of <a href="#" onclick="openCase(${c.duplicate_of});return false">#${c.duplicate_of}</a>` : ""}`;
  $("busy").classList.toggle("hidden", !c.busy);
  const lastTool = (d.activity || []).find((a) => a.action.startsWith("tool."));
  $("busyStep").textContent = c.busy && lastTool ? `(last action: ${lastTool.action.slice(5)})` : "";
  $("errorBar").classList.toggle("hidden", !c.last_error);
  $("errorBar").innerHTML = c.last_error ? `Last agent error: ${esc(c.last_error).slice(0, 300)} <button onclick="retryTurn()">Retry agent</button>` : "";
  const sig = JSON.stringify(d.messages.map((m) => m.id));
  if (sig !== S.lastMsgSig) {
    S.lastMsgSig = sig;
    $("messages").innerHTML = d.messages.map((m) => {
      if (m.author_type === "event") return `<div class="msg event">${esc(m.content)}</div>`;
      const who = m.author_type === "agent" ? "Resolver (AI agent)" : userName(m.author_id);
      return `<div class="msg ${m.author_type}"><div class="who">${esc(who)} · ${esc(m.created_at)}</div>${md(m.content)}</div>`;
    }).join("");
    $("messages").scrollTop = $("messages").scrollHeight;
  }
  renderTab();
}

async function retryTurn() { await post(`/api/cases/${S.caseId}/retry`); loadCase(); }

// ------------------------------------------------------------------ detail tabs
function renderTab() {
  const d = S.detail;
  if (!d) return;
  const sig = S.tab + JSON.stringify([d.case, d.prd, d.decisions, d.conflicts, d.attempts, d.pull_requests, d.tickets, d.approvals, d.followups,
    S.tab === "activity" ? d.activity.length : 0, S.user]);
  if (sig === S.lastTabSig) return;
  S.lastTabSig = sig;
  const body = { overview: tabOverview, activity: tabActivity, fix: tabFix, prd: tabPrd, work: tabWork }[S.tab](d);
  $("tabBody").innerHTML = body;
}

function tabOverview(d) {
  const c = d.case, cls = c.classification || {}, facts = c.facts || {};
  const hist = (cls.history || []).slice().reverse().map((h) => `<div class="act"><b>${esc(h.category)}</b> (${Math.round((h.confidence || 0) * 100)}%) by ${esc(h.by === "agent" ? "agent" : userName(h.by))} · ${esc(h.at)}<br>${esc(h.rationale)}</div>`).join("");
  const cats = ["bug", "new_feature", "enhancement", "config_or_operational", "duplicate", "unclear"];
  return `<h4>Classification</h4>
    ${cls.category ? `<div class="card">${chip(cls.category)} <span class="muted">${Math.round((cls.confidence || 0) * 100)}%</span><p>${esc(cls.rationale)}</p>
      ${(cls.evidence || []).length ? `<ul>${cls.evidence.map((e) => `<li>${esc(e)}</li>`).join("")}</ul>` : ""}</div>` : "<p class='muted'>Not classified yet.</p>"}
    ${hist ? `<details><summary>Classification history (${cls.history.length})</summary>${hist}</details>` : ""}
    <h4>Summary</h4><p>${esc(c.summary) || "<span class='muted'>-</span>"}</p>
    ${c.resolution ? `<h4>Resolution</h4><p>${esc(c.resolution)}</p>` : ""}
    <h4>Known facts (agent memory)</h4>
    ${Object.keys(facts).length ? `<table>${Object.entries(facts).map(([k, f]) => `<tr><td><b>${esc(k)}</b></td><td>${esc(f.value)}${f.previous && f.previous.length ? `<div class="muted">was: ${esc(f.previous[f.previous.length - 1].value)}</div>` : ""}</td><td class="muted">${esc(f.source)}</td></tr>`).join("")}</table>` : "<p class='muted'>None recorded yet.</p>"}
    <h4>Open questions</h4>${(c.open_questions || []).length ? `<ul>${c.open_questions.map((q) => `<li>${esc(q)}</li>`).join("")}</ul>` : "<p class='muted'>None.</p>"}
    <h4>Human feedback</h4>
    <div class="card">
      <div class="row">Classification is
        <button onclick="feedback('classification','correct')">correct</button> or wrong, should be
        <select id="fbCorr">${cats.map((x) => `<option>${x}</option>`).join("")}</select></div>
      <input id="fbComment" placeholder="Why? (saved as a lesson for future cases)" style="width:100%">
      <div class="row"><button onclick="feedback('classification','incorrect')">Correct the classification</button>
        <button onclick="feedback('response','incorrect')">Mark last agent reply as wrong</button></div>
      ${d.feedback.map((f) => `<div class="act">${esc(userName(f.user_id))}: ${esc(f.target)} ${esc(f.verdict)} ${esc(f.correction || "")} ${esc(f.comment || "")}</div>`).join("")}
    </div>
    <h4>Participants</h4><p>${(c.participants || []).map((p) => esc(userName(p))).join(", ")}</p>
    ${can("case.view_all") ? `<div class="row"><select id="addPart">${S.users.filter((u) => !(c.participants || []).includes(u.id)).map((u) => `<option value="${u.id}">${esc(u.name)} - ${esc(u.title)}</option>`).join("")}</select>
      <button onclick="addParticipant()">Add to case</button></div>` : ""}
    <div class="row"><button onclick="showContext()">Show the agent's case file (what it sees)</button>
      ${can("case.close") ? `<button class="danger" onclick="closeCase()">Close case</button>` : ""}</div>
    <h4>Case cost &amp; latency</h4>${metricsTable(d.metrics)}`;
}

function tabActivity(d) {
  return `<p class="muted">Every tool call, decision and human action, newest first (audit log).</p>` + d.activity.map((a) => {
    const det = a.details || {};
    if (a.action.startsWith("tool.")) {
      return `<div class="act ${a.ok ? "" : "err"}"><details><summary><b>${esc(a.action.slice(5))}</b> ${a.ok ? "" : "(error)"} <span class="muted">${esc(a.ts)} · ${a.latency_ms ?? "?"} ms</span></summary>
        <pre>args: ${esc(JSON.stringify(det.args, null, 1))}</pre><pre>${esc(det.result)}</pre></details></div>`;
    }
    const cls = a.action.startsWith("turn.") ? "turn" : (a.ok ? "" : "err");
    return `<div class="act ${cls}"><b>${esc(a.action)}</b> <span class="muted">${esc(a.actor_type)}${a.actor_id ? ":" + esc(a.actor_id) : ""} · ${esc(a.ts)}</span>
      ${Object.keys(det).length ? `<div class="muted">${esc(JSON.stringify(det)).slice(0, 300)}</div>` : ""}</div>`;
  }).join("");
}

function approvalButtons(ap) {
  if (!ap || ap.status !== "pending" || !(S.me.role === ap.requested_role || S.me.role === "admin")) return "";
  return `<div class="row"><input id="apc-${ap.id}" placeholder="comment" style="flex:1">
    <button class="primary" onclick="decide(${ap.id},'approved')">Approve</button><button class="danger" onclick="decide(${ap.id},'rejected')">Reject</button></div>`;
}

function tabFix(d) {
  const attempts = d.attempts.map((a) => `<div class="card"><div class="h"><b>Attempt #${a.attempt_no}</b>${chip(a.test_status)}</div>
    <p><b>Hypothesis:</b> ${esc(a.hypothesis)}</p><p><b>Root cause:</b> ${esc(a.root_cause)}</p>
    <details><summary>Diff (${esc(a.changed_files.join(", "))})</summary><pre>${esc(a.diff)}</pre></details>
    <details><summary>Test output</summary><pre>${esc(a.test_output)}</pre></details></div>`).join("");
  const prs = d.pull_requests.map((p) => {
    const ap = d.approvals.find((x) => x.subject_ref === `PR-${p.id}`);
    return `<div class="card"><div class="h"><b>PR-${p.id} ${esc(p.title)}</b>${chip(p.status)}</div>${md(p.description)}
      <details><summary>Diff</summary><pre>${esc(p.diff)}</pre></details>
      ${p.review_comment ? `<p class="muted">Review by ${esc(userName(p.reviewer_id))}: ${esc(p.review_comment)}</p>` : ""}
      ${approvalButtons(ap)}${ap && ap.status === "pending" && !approvalButtons(ap) ? "<p class='muted'>Awaiting review by an engineer.</p>" : ""}</div>`;
  }).join("");
  return `<h4>Pull requests</h4>${prs || "<p class='muted'>None.</p>"}<h4>Fix attempts (isolated workspaces)</h4>${attempts || "<p class='muted'>None.</p>"}`;
}

function tabPrd(d) {
  const p = d.prd;
  const decs = d.decisions.map((x) => `<tr><td>D-${x.id}</td><td>${chip(x.status)}</td><td><b>${esc(x.topic)}</b><br>${esc(x.statement)}</td><td class="muted">${esc(userName(x.agreed_by || x.source_user || ""))}</td></tr>`).join("");
  const confs = d.conflicts.map((c) => `<div class="card"><div class="h"><b>CF-${c.id} on D-${c.decision_id}</b>${chip(c.status, "conflict")}</div>
    <p><b>Agreed:</b> ${esc(c.existing_statement)}</p><p><b>${esc(userName(c.raised_by))} wants:</b> ${esc(c.proposed_statement)}</p><p class="muted">${esc(c.rationale)}</p>
    ${c.status === "open" && can("conflict.resolve") ? `<div class="row"><button onclick="resolveConflict(${c.id},'keep_existing')">Keep agreed</button>
      <button onclick="resolveConflict(${c.id},'accept_new')">Accept new</button><button onclick="resolveConflict(${c.id},'custom')">Custom...</button></div>` : ""}
    ${c.resolution ? `<p><b>Resolution</b> (${esc(userName(c.resolved_by))}): ${esc(c.resolution)}</p>` : ""}</div>`).join("");
  const ap = d.approvals.filter((a) => a.kind === "prd").slice(-1)[0];
  if (!p) return `<p class="muted">No PRD for this case.</p>${decs ? `<h4>Decisions</h4><table>${decs}</table>` : ""}${confs}`;
  return `<div class="row"><b>PRD v${p.version}</b>${chip(p.status)}<a href="#" onclick="showPrdMd();return false">view as markdown</a></div>
    ${ap ? `<div class="card">Approval AP-${ap.id} ${chip(ap.status)} ${esc(ap.comment || "")}${approvalButtons(ap)}</div>` : ""}
    ${confs ? `<h4>Conflicts</h4>${confs}` : ""}
    <h4>Decisions (agreed = locked)</h4>${decs ? `<table>${decs}</table>` : "<p class='muted'>None.</p>"}
    ${d.prd_sections.filter((s) => p.sections[s]).map((s) => `<h4>${esc(s.replace(/_/g, " "))}</h4>${md(p.sections[s])}`).join("")}
    <h4>Version history</h4>${d.prd_versions.map((v) => `<div class="act">v${v.version} · ${esc(v.author)} · ${esc(v.created_at)}: ${esc(v.change_note)}</div>`).join("")}`;
}

function tabWork(d) {
  const statuses = ["todo", "in_progress", "blocked", "done", "wont_do"];
  const tickets = d.tickets.map((t) => `<div class="card"><div class="h"><b>TKT-${t.id} ${esc(t.title)}</b>${chip(t.status)}</div>
    <div class="muted">${esc(t.kind)} · assignee: ${esc(t.assignee_role)}${t.depends_on.length ? " · depends on " + t.depends_on.map((x) => "TKT-" + x).join(", ") : ""}</div>
    ${t.blocked_reason ? `<p><b>Blocked:</b> ${esc(t.blocked_reason)}</p>` : ""}
    <details><summary>Details</summary>${md(t.description)}${t.acceptance_criteria.length ? `<b>Acceptance criteria</b><ul>${t.acceptance_criteria.map((a) => `<li>${esc(a)}</li>`).join("")}</ul>` : ""}</details>
    ${can("ticket.update") ? `<div class="row"><select id="ts-${t.id}">${statuses.map((s) => `<option ${s === t.status ? "selected" : ""}>${s}</option>`).join("")}</select>
      <input id="tb-${t.id}" placeholder="blocked reason / comment" style="flex:1"><button onclick="updTicket(${t.id})">Update</button></div>` : ""}</div>`).join("");
  const aps = d.approvals.map((a) => `<div class="card"><div class="h"><b>AP-${a.id} ${esc(a.kind)}</b>${chip(a.status)}</div>
    <p>${esc(a.summary)}</p><div class="muted">for ${esc(a.requested_role)}${a.decided_by ? ` · decided by ${esc(userName(a.decided_by))}: ${esc(a.comment || "")}` : ""}</div>${approvalButtons(a)}</div>`).join("");
  const fus = d.followups.map((f) => `<div class="act">${chip(f.status)} due ${esc(f.due_at)}: ${esc(f.reason)}</div>`).join("");
  return `<h4>Tickets</h4>${tickets || "<p class='muted'>None.</p>"}<h4>Approvals</h4>${aps || "<p class='muted'>None.</p>"}<h4>Scheduled follow-ups</h4>${fus || "<p class='muted'>None.</p>"}`;
}

function metricsTable(m) {
  return `<table><tr><td>LLM calls</td><td>${m.llm.calls} (${m.llm.failed_calls} failed)</td></tr>
    <tr><td>Tokens in / out</td><td>${m.llm.prompt_tokens} / ${m.llm.completion_tokens}</td></tr>
    <tr><td>Est. cost</td><td>$${m.llm.est_cost_usd}</td></tr><tr><td>Latency p50 / p95</td><td>${m.llm.latency_ms_p50} / ${m.llm.latency_ms_p95} ms</td></tr>
    <tr><td>Turns · tool calls · tool errors</td><td>${m.agent.turns} · ${m.agent.tool_calls} · ${m.agent.tool_errors}</td></tr></table>`;
}

// ------------------------------------------------------------------ actions
async function feedback(target, verdict) {
  await post(`/api/cases/${S.caseId}/feedback`, { target, verdict, correction: target === "classification" ? $("fbCorr").value : "", comment: $("fbComment").value });
  S.lastTabSig = ""; loadCase();
}
async function decide(id, decision) {
  const el = $(`apc-${id}`);
  await post(`/api/approvals/${id}/decide`, { decision, comment: el ? el.value : "" });
  S.lastTabSig = ""; refresh(); if (S.view === "approvals") renderApprovals();
}
async function resolveConflict(id, outcome) {
  let statement = "";
  if (outcome === "custom") { statement = prompt("Resolved requirement statement:"); if (!statement) return; }
  const comment = prompt("Comment for the record (optional):") || "";
  await post(`/api/conflicts/${id}/resolve`, { outcome, statement, comment });
  S.lastTabSig = ""; loadCase();
}
async function updTicket(id) {
  const status = $(`ts-${id}`).value, txt = $(`tb-${id}`).value;
  await api(`/api/tickets/${id}`, { method: "PATCH", body: JSON.stringify({ status, blocked_reason: status === "blocked" ? txt : "", comment: txt }) });
  S.lastTabSig = ""; loadCase();
}
async function addParticipant() { await post(`/api/cases/${S.caseId}/participants`, { text: $("addPart").value }); S.lastTabSig = ""; loadCase(); }
async function closeCase() { const t = prompt("Closing comment:"); if (t !== null) { await post(`/api/cases/${S.caseId}/close`, { text: t }); loadCase(); } }
async function showContext() { modal(await api(`/api/cases/${S.caseId}/context`)); }
async function showPrdMd() { modal(await api(`/api/cases/${S.caseId}/prd.md`)); }
function modal(text) { $("modalBody").textContent = text; $("modal").classList.remove("hidden"); }

// ------------------------------------------------------------------ other views
async function renderApprovals() {
  const aps = await api("/api/approvals");
  $("approvalsBody").innerHTML = aps.map((a) => `<div class="card"><div class="h"><b>AP-${a.id} ${esc(a.kind)} ${esc(a.subject_ref || "")}</b>
    <a href="#" onclick="openCase(${a.case_id});return false">case #${a.case_id}: ${esc(a.case_title)}</a></div><p>${esc(a.summary)}</p>${approvalButtons(a)}</div>`).join("")
    || `<p class="muted">Nothing pending for role '${esc(S.me.role)}'. Switch user (top right) to an approver: Priya (PM), Dev (engineer), Kavita (compliance).</p>`;
}

async function renderMetrics() {
  const m = await api("/api/metrics");
  const stat = (k, v) => `<div class="stat"><div class="v">${esc(v)}</div><div class="k">${esc(k)}</div></div>`;
  $("metricsBody").innerHTML = `<div class="grid">
    ${stat("cases", m.cases.total)}${stat("LLM calls", m.llm.calls)}${stat("failed LLM calls", m.llm.failed_calls)}
    ${stat("tokens in / out", `${m.llm.prompt_tokens} / ${m.llm.completion_tokens}`)}${stat("est. cost (USD)", m.llm.est_cost_usd)}
    ${stat("latency p50 / p95 (ms)", `${m.llm.latency_ms_p50} / ${m.llm.latency_ms_p95}`)}${stat("agent turns", m.agent.turns)}
    ${stat("LLM calls per turn", m.agent.avg_llm_calls_per_turn)}${stat("tool error rate", m.agent.tool_error_rate)}
    ${stat("re-classifications", m.agent.reclassifications)}${stat("step budget exhausted", m.agent.step_budget_exhausted)}
    ${stat("human corrections", m.quality.classification_corrections)}</div>
    <h3>Cases by status</h3><pre>${esc(JSON.stringify(m.cases.by_status, null, 1))}</pre>
    <h3>Tool usage</h3><pre>${esc(JSON.stringify(m.agent.tool_usage, null, 1))}</pre>`;
}

async function searchKb() {
  const q = $("kbQuery").value.trim();
  const rows = await api(`/api/knowledge?q=${encodeURIComponent(q)}`);
  $("kbBody").innerHTML = rows.map((r) => `<div class="card"><div class="h"><b>${esc(r.id)} ${esc(r.title)}</b><span>${chip(r.kind)}${chip(r.status)}</span></div>
    <div class="muted">authority ${r.authority} · updated ${esc(r.updated || r.updated_at)} · ${esc(r.source)}${r.superseded_by ? " · superseded by " + esc(r.superseded_by) : ""}${r.score != null ? " · score " + r.score : ""}</div>
    ${r.content ? `<details><summary>content</summary>${md(r.content)}</details>` : ""}</div>`).join("");
}

async function renderAdmin() {
  const faults = await api("/api/admin/faults");
  $("faultsBody").innerHTML = faults.map((f) => `<div class="row"><label><input type="checkbox" ${f.enabled ? "checked" : ""} onchange="toggleFault('${f.name}', this.checked)">
    <b>${esc(f.name)}</b></label><span class="muted">${esc(f.description)}</span></div>`).join("");
  try {
    const audit = await api("/api/audit?limit=80");
    $("auditBody").innerHTML = audit.map((a) => `<div class="act ${a.ok ? "" : "err"}"><b>${esc(a.action)}</b> case ${a.case_id ?? "-"} · ${esc(a.actor_type)}:${esc(a.actor_id || "")} · ${esc(a.ts)}</div>`).join("");
  } catch (e) { $("auditBody").innerHTML = "<p class='muted'>Requires a role that can view all cases.</p>"; }
}
async function toggleFault(name, enabled) { await post("/api/admin/faults", { name, enabled }); renderAdmin(); }

boot();
