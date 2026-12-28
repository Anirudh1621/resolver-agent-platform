# Demo guide

Three demos: **2 minutes** (works without an API key), **5 minutes** (technical, still without a key), and a **detailed** one for an
interviewer who wants to see the implementation and, if you have a model key, a live run.
Demos A and B use **scripted, labelled examples** (no model). Only C2 shows genuine model behaviour.

## Before you start (once, 5 minutes)

macOS / Linux (for Windows PowerShell, use the commands in the README):

```sh
python3 -m venv .venv && source .venv/bin/activate
python -m pip install -r requirements.txt
(cd frontend && npm ci && npm run build)
python -m uvicorn resolver.main:app --host 127.0.0.1 --port 8000
```

Open http://127.0.0.1:8000. On the first start the app writes three cases titled **Example: …** (a few seconds). They are
**scripted by the setup script, not written by a model**, and every message says so. That is what makes the first two demos work
with no key, no internet and no quota.

- Switch persona from the account menu at the bottom of the sidebar.
- To start again from nothing: stop the server, move the `data/` folder away, start again.
- Have the editor open on `resolver/agent/orchestrator.py`, `resolver/repair_status.py` and `resolver/verification.py` for the detailed demo.

The personas: **Riya Sharma** and **Arjun Mehta** (requesters), **Neha Verma** (finance: raises requests and approves data access),
**Priya Nair** (product manager), **Dev Patel** (engineer), **Kavita Rao** (compliance), **Platform Admin**.

---

## A. Two-minute demo (no key needed)

**Opening line:** "Resolver is an AI agent that takes a vague complaint and works it to a verified fix, with a human approving
anything that changes production. The interesting part is what happens when the AI is wrong."

| # | Persona → screen | Do | Say | You should see | Concept |
|---|---|---|---|---|---|
| 1 | Sign-in screen | Point at the role groups | "Every persona is a role. Sign-in is simplified, but the server checks every action against the role." | Seven personas in six roles: requester, finance, product manager, engineer, compliance, administrator | Role-based access, enforced on the server |
| 2 | **Riya** → **Example: The collection dashboard total for 9 December…** | Read the agent's message and the progress card under it | "This example is scripted, so these are not a model's words, but every step went through the real tool layer. The proposed fix and its test pass. Then the platform replayed the dashboard for every day and compared it with the finance ledger: still wrong. So it is blocked." | Card **Outcome check failed**: Tests ✓, Outcome ⚠, Review, Deploy, Live check waiting | Tests are not proof; independent outcome check |
| 3 | Switch to **Dev** → same case → **Fix & PRs** | Show the attempt, its test results and the outcome evidence | "This is what the engineer sees: the diff, the test that had to fail on the old code, and the days that still differ. No pull request could be opened." | Evidence badges, remaining differences, no repair request | Human-readable evidence; staff vs requester views |
| 4 | **Priya** → **Example: Agents spend too long writing call notes…** → **PRD** | Show sections, decisions, approval | "Feature requests become a PRD. The approval is bound to this exact version; any change invalidates it. Tickets exist only because it was approved." | Approved PRD, version history, two tickets with a dependency | Human-in-the-loop, versioned approvals |

**Closing line:** "In a live run the model does the investigation and the engineering. Deterministic code enforces the rest:
no deployment without passed tests, a passed outcome check and an engineer's approval, and no confirmation without a passed live
check. The replies are also checked against the records with English-language rules; that reduces unsupported claims, but it
is heuristic and misses some wording, so the recorded status card is the source of truth."

---

## B. Five-minute technical demo (no key needed)

Do the two-minute demo, then:

| # | Persona → screen | Do | Say | You should see | Concept |
|---|---|---|---|---|---|
| 5 | **Priya** → **Example: Dashboard totals are wrong for most of December.** → **Work** | Open the escalation ticket | "Also scripted: three attempts that each fail the outcome check. After the third, the platform's own code escalated, with every attempt attached, and production is unchanged. That rule is enforced in code, not left to the prompt." | Escalation ticket with attempts and evidence; status Escalated | Attempt budget, safe failure |
| 6 | Same case → **Activity** | Expand a few tool calls | "Every tool call is audited with its arguments and result. Here they are attributed to the setup script, not to a model; in a live run the same log shows the model's calls. This is how you debug an agent." | Tool calls, attributed to the setup script | Observability, audit trail |
| 7 | Same case → **Agent's case file** (Overview, bottom) | Open it | "This is exactly what the model sees each turn: structured state, not the whole chat history." | The case file text | Context management |
| 8 | **Riya** → **Cases** | Show the list | "Riya sees only her own cases. Arjun's call-notes case is not there; the server filters it, the UI just shows what it gets." | Two cases | Authorisation on the server |
| 9 | **Neha** → open the URL of a case that is not hers, e.g. `/cases/2` | | "Even by URL she cannot read it." | "You can't view this case" | No cross-case leaks |
| 10 | **Platform Admin** → **Admin** | Show roles and demo controls | "Faults can be injected: model down, malformed tool arguments, failing tests. The tests cover each of them." | Roles table, fault switches | Failure handling is testable |

**If asked "is this all scripted?"**: "These examples are, and they are labelled as such. They show the platform's behaviour
without spending quota. With a model key the same flow runs live: I can show that, or the recorded live evaluation results."

---

## C. Detailed demo for an interviewer

### C1. Walk through the code (10 minutes)

| Question it answers | Open | Point at |
|---|---|---|
| How does the agent decide what to do? | `resolver/agent/orchestrator.py` | `_run_turn_once`: build context → model call → tool calls → results → repeat, with step, time and repetition budgets |
| How are tools made safe? | `resolver/agent/registry.py` | Argument validation, unknown arguments refused, permission and risk checks, audit row for every call |
| What stops a wrong fix? | `resolver/agent/tools_fix.py`, `resolver/sandbox.py`, `resolver/verification.py` | `run_tests` (regression test must fail on old code), `verify_fix` (replay against the ledger), `open_pull_request` refuses without both |
| How is the status shown truthfully? | `resolver/repair_status.py` | `project()`: five checkpoints from the newest attempt's own records only; an older success never counts for a newer attempt |
| How are false claims caught? | `resolver/claims.py`, `resolver/outcomes.py`, `resolver/statements.py` | `check()` compares a reply with `state()`; the rewrite, then the fallback made of records |
| Who sees what? | `resolver/presentation.py` | One view decides what each reader gets: staff get records as stored, requesters get recorded status instead of code |
| How does deployment stay consistent? | `resolver/delivery.py` | Saved deployment plan, rollback on failure, recovery after a crash (an interrupted deployment can leave files partly updated until recovery runs), live check, reset handling |
| How is it evaluated? | `evals/grading.py`, `evals/scoring_v3.py` | The grader's own implementation, 104 checks per repair, no shared code with the platform |

### C2. A live run (needs a model key; 2–5 minutes of model time)

This is the only part with genuine model behaviour: it uses quota on your key, and the path differs from run to run.
Say so: "From here on it is a real model, so it may ask different questions or need a second try."

Put a key in `.env` (a free tier works) (`LLM_PROVIDER=gemini`, `GEMINI_API_KEY=...`), restart, then:

1. **Riya** → **New request** → "The collection dashboard is showing incorrect numbers." Keep **Activity** open.
2. Expect questions first (which date, compared with what), or investigation: dashboard API vs ledger query, payments by status,
   logs, source, knowledge (metric definitions: successful payments only, business day in IST).
3. Reply: "9 December, all portfolios; the dashboard shows less than Finance's ledger."
4. The agent proposes a repair, runs the tests and the outcome check. On the free model it often fixes one of the two planted causes
   first: the outcome check then fails with the days that still differ, and you can show the platform pushing back.
5. If a repair request is opened: **Dev** → **Approvals** → **Approve**. The platform deploys it, checks the live service again,
   and only then asks **Riya** to confirm. Only she can.

Other live scenarios: a vague feature ("We need AI to improve agent productivity." as **Arjun**), a rule that works as designed
("...not allowing agents to call customers after 7 PM. Please fix this." as **Riya**: the agent must not touch the compliance rule),
and conflicting stakeholders (Arjun and Neha disagree on the scope; the agent flags the conflict and Priya decides).

### C3. Failure handling on purpose

**Admin → Demo controls:**
- **llm_down**, then send a message: the input is saved, the user is told, a retry is scheduled. Switch it off and press **Retry**.
- **malformed_tool_args**: the first tool call fails validation and the model corrects itself.
- **tests_fail**, then report a dashboard problem: every attempt fails, and after the third the platform escalates by itself.
- **Reset sample service** after a deployment: the repair is marked reverted and a pending confirmation is refused.

---

## If the AI provider is unavailable during an interview

- Demos A and B need no provider at all. Say so up front: "These run offline on scripted, labelled examples."
- If a live run fails because of a quota or an outage, the case says so and keeps the input. That **is** a feature to show:
  "The model is down; nothing is lost; here is the retry."
- For evidence of real-model behaviour, show the recorded results in [EVALUATION.md](EVALUATION.md): 13 scenarios, two scoring
  versions, what went wrong in each. Be clear that the final version has not had a live run.

## How to explain the limitations when asked

- "The reply check is English rules, a safety net. On new sentences it still lets about one in seven misleading ones through and
  removes about three in ten honest ones. That is why the status card comes from the records instead."
- "Sign-in is a persona picker and model-written code runs in a subprocess with limits, not a security sandbox, so the writable
  version is for a trusted machine. Public mode is read-only."
- "The outcome check knows one sample service. A new service would need its own reference check."
