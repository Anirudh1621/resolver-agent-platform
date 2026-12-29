"""What may be said about a case: the recorded state, and a check of AI-written text against it.

The model writes replies, tickets, approval summaries and pull request descriptions. It can be wrong about what
happened: a live run told a customer that an engineer would deploy "the fix" when no attempt had passed, and another
said Finance had been asked for approval when nobody had asked them. So the platform keeps two things apart:

  * `state()`: what the database says happened. It is written by Python and shown next to a reply as a status panel.
  * `check()`: sentences in AI-written text that the state contradicts. A status panel beside a false sentence is not
    enough, so a reply with a contradiction is rewritten once by the model, checked again, and if it is still wrong
    replaced by `safe_reply()`, which contains recorded facts only. Text that is stored (tickets, summaries) loses the
    sentence and says so (`clean()`).

The check is deliberately simple to explain: it looks at one claim at a time, ignores denials ("has not been deployed"),
conditions ("once it is approved") and history ("fixed in BUG-101") about that same claim, and only objects when a record
would have to exist and does not. Three rules keep "a record" honest: tests and verification are those of the newest
attempt (or the one the sentence names); an approval must be by that department, for that subject, and still valid; and a
closed case proves neither a repair nor an approval. It catches explicit statements, not everything a reader might infer
(docs/LIMITATIONS.md).

For the requester (`for_reader`) the check is stricter, because no list of wordings is complete: while the problem is not solved, a sentence
stays only if it is clearly a question, a finding, a plan, a step of the work or something that is still open (statements.py). Everything
else is reported as `unclear`: the model is asked to say it differently, and if it does not, the sentence is taken out (`without()`).

Statements that something works again are not tied to one wording. `_outcome_claimed()` looks for a thing the case is about, next
to any way of saying that it is right now, and `solved()` decides from the records alone whether that may be said: only after a
passed live check, a finished ticket or the requester's confirmation. Proposed, tested, verified, submitted and deployed are
earlier steps (`progress()`), and none of them is enough. No list of wordings is
complete, so there is a second safeguard that does not depend on one: a reply on an unsolved problem that hints at any change and does
not say that the problem is open gets the recorded step added (`left_out()`).
"""
import json
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from resolver import auth, db, delivery, duplicates, evidence, findings, statements, verification

ROLE_NAMES = {"pm": "Product", "engineer": "Engineering", "compliance": "Compliance", "finance": "Finance",
              "admin": "the platform administrator"}
KIND_NAMES = {"prd": "requirements sign-off", "config_change": "setting change", "compliance_review": "compliance review",
              "resolution": "resolution sign-off", "pr_merge": "repair review", "data_access": "data access"}


@dataclass
class Problem:
    sentence: str
    reason: str
    unclear: bool = False     # not a known contradiction, but the reader could take it for a result that no record shows


# ------------------------------------------------------------------ the recorded state

def state(case_id: int) -> dict:
    from resolver.agent.tools_fix import latest_verification
    from resolver.agent.tools_product import open_conflicts
    case = db.get_case(case_id)
    attempts = db.q("SELECT id, attempt_no, test_status, failure FROM fix_attempts WHERE case_id=? ORDER BY id", (case_id,))
    for attempt in attempts:
        outcome = (latest_verification(attempt["id"]) or {}).get("status")
        attempt.update(verified=outcome == "passed", outcome_status=outcome)
    verified = [a["attempt_no"] for a in attempts if a["verified"]]
    prs = db.q("SELECT id, attempt_id, status, live_check FROM pull_requests WHERE case_id=? ORDER BY id", (case_id,))
    last_pr = next((p for p in reversed(prs) if p["status"] in ("open", "merged")), None)
    merged = next((p for p in reversed(prs) if p["status"] == "merged"), None)
    evidence = (latest_verification(last_pr["attempt_id"]) or {}).get("coverage") if last_pr else None
    tickets = db.q("SELECT id, kind, status FROM tickets WHERE case_id=? ORDER BY id", (case_id,))
    on_case = {case["requester_id"], *(case["participants"] or [])}
    comparison = db.q1("SELECT text FROM findings WHERE case_id=? AND kind='comparison' ORDER BY id DESC", (case_id,))
    return {
        "category": (case["classification"] or {}).get("category"), "report": f"{case['description']}",
        "measured_wrong": bool(comparison and "no differences." not in comparison["text"]),    # the platform compared the service itself
        "overtaken": bool(merged and delivery.overtaken(case_id, merged["id"])),               # reopened, or a new attempt, after the deployment
        "case_status": case["status"], "duplicate_of": case["duplicate_of"], "attempts": len(attempts), "attempt_list": attempts,
        "requester_id": case["requester_id"],
        "others": [u for u in db.q("SELECT id, name, role FROM users WHERE role='requester'") if u["id"] not in on_case],
        "tests_passed": any(a["test_status"] == "passed" for a in attempts), "verified_attempts": verified,
        "to_submit": attempts[-1]["attempt_no"] if attempts and attempts[-1]["verified"] and not any(
            p["attempt_id"] == attempts[-1]["id"] for p in prs) else None,
        "unrelated_test": bool(attempts and (attempts[-1]["failure"] or {}).get("unrelated")),   # it fails without the repair, too
        "figures": (evidence or {}).get("reported_figures"), "figures_pr": last_pr["id"] if last_pr else None,   # whose figures
        "open_questions": case["open_questions"] or [],
        "pull_requests": prs, "deployed": merged is not None,
        "live": {"pr": merged["id"], **merged["live_check"]} if merged else {},   # the check of the live service after the merge
        "waits_for": delivery.blockers(case_id) if merged and case["status"] == "deployed" else [],
        "cut_off": delivery.unfinished(case_id) is not None,                       # production may have a part of a repair
        "undelivered": delivery.undelivered(case_id), "other_answer": delivery.other_answer(case_id),
        "escalations": [t["id"] for t in tickets if t["kind"] == "bug_escalation" and t["status"] not in ("done", "wont_do")],
        "tickets": tickets, "work_done": _work_done(case_id, tickets), "confirmed": bool(case["confirmed_by"]),
        "approvals": db.q("SELECT id, kind, status, requested_role, decided_by, invalidated_at, summary, details FROM approvals WHERE "
                          "case_id=? AND kind != 'pr_merge' ORDER BY id", (case_id,)),
        "conflicts": [{"id": c["id"], "arbiter": "compliance" if c["domain"] == "compliance" else "pm"}
                      for c in open_conflicts(case_id)],
        "ruled": {(auth.get_user(c["resolved_by"]) or {}).get("role") for c in db.q(
            "SELECT resolved_by FROM conflicts WHERE case_id=? AND status='resolved'", (case_id,))},
        "contacted": sorted({n["recipient"] for n in db.q("SELECT recipient FROM notifications WHERE case_id=?", (case_id,))}),
        "agreed_by": sorted({d["agreed_by"] for d in db.q("SELECT agreed_by FROM decisions WHERE case_id=? AND "
                                                          "status='agreed'", (case_id,)) if d["agreed_by"]}),
        "awaiting_confirmation": db.q("SELECT id, source_user, statement FROM decisions WHERE case_id=? AND "
                                      "status='proposed' AND confirmation_asked_at IS NOT NULL ORDER BY id", (case_id,)),
        "unconfirmed_difference": bool(duplicates.unconfirmed(case_id)),
        "followup": db.q1("SELECT due_at, reason FROM followups WHERE case_id=? AND status='pending' ORDER BY due_at",
                          (case_id,)),
    }


def _work_done(case_id: int, tickets: list[dict]) -> bool:
    """People finished the work outside of the platform: something is done, nothing is still open, and nobody has reopened the case since."""
    if not any(t["status"] == "done" for t in tickets) or any(t["status"] not in ("done", "wont_do") for t in tickets):
        return False
    newest = {r["action"]: r["id"] for r in db.q("SELECT action, MAX(id) AS id FROM audit_log WHERE case_id=? AND action IN ('ticket.updated', 'case.reopened') "
                                                 "GROUP BY action", (case_id,))}
    return newest.get("case.reopened", 0) <= newest.get("ticket.updated", 0)


def solved(s: dict) -> bool:
    """May it be said that the reported problem is gone? Only with a result, not because a step on the way was taken."""
    if s["case_status"] == "duplicate" and s["duplicate_of"]:
        return solved(state(s["duplicate_of"]))
    if s["cut_off"] or s["undelivered"] and not s["other_answer"] or s["overtaken"]:
        return False
    if s["case_status"] == "resolved" or s["case_status"] == "closed" and s["confirmed"]:   # closing a case repairs nothing
        return True
    if s["deployed"]:
        return s["live"].get("status") == "passed"
    return s["work_done"]


def open_problem(s: dict) -> bool:
    """Something was reported as wrong, and no record shows that it is solved. A request for something new is no such case."""
    if solved(s) or s["other_answer"] and not s["measured_wrong"] and s["category"] != "bug":
        return False                                                # another answer than a repair: for a real fault, the fault is still there
    if s["attempts"] or s["escalations"] or s["measured_wrong"] or s["category"] == "bug":
        return True
    return s["category"] not in ("new_feature", "enhancement") and bool(_COMPLAINS.search(s["report"]))


def progress(s: dict) -> tuple[str, str]:
    """The furthest step the records prove while the problem is not proven solved: (step, sentence for the reader)."""
    live = s["live"].get("status")
    if s["cut_off"]:
        return "deployment_cut_off", "the deployment of the repair was cut off, so it is not certain what is running now"
    if any(p["status"] == "open" for p in s["pull_requests"]):
        return "awaiting_review", "a repair is still waiting for an engineer's review and is not deployed"
    if s["overtaken"]:
        return "reopened", "the problem came up again after the last deployment and is not solved yet"
    if s["deployed"]:
        return "deployed", ("the repair is deployed, but the check of the live service failed" if live == "failed" else
                            "the repair is deployed, but the check of the live service has not passed yet" if live in delivery.UNPROVEN else
                            "the repair is deployed, but nobody has checked the live result yet")
    if s["escalations"]:
        return "escalated", "the case is with engineering, and no repair has been deployed"
    if s["to_submit"]:
        return "verified", "a repair has passed all checks, but it has not been reviewed or deployed yet"
    if s["undelivered"] and s["pull_requests"]:
        return "rejected", s["undelivered"]
    if s["attempts"]:
        return ("tested", "a repair has passed its tests, but not the check of its result, and it is not deployed") if s["attempt_list"][-1]["test_status"] == "passed" \
            else ("proposed", "no repair has passed all checks yet, and nothing has been deployed")
    if s["case_status"] == "closed":
        return "closed", "the case was closed, and no change to the live service is recorded"
    if s["case_status"] == "duplicate":
        return "linked", ("this report is linked to another one, and no solution is recorded there yet. You will get a message here "
                          "when that case is resolved or closed")
    return "investigating", "no change to the live service is recorded, so nothing shows that the problem is gone"


IN_PROGRESS = "Repair in progress; not verified yet and not deployed"
OUTCOME_NOT_MET = {"failed": "The latest repair failed the independent check: the reported problem is still there; not deployed",
                   "error": "The independent check of the latest repair could not finish, so it is not verified; not deployed"}


def status_items(case_id: int, st: dict | None = None) -> list[dict]:
    """The state as short plain-language lines: [{tone, text}]. tone: done | pending | attention. Lines that only name the stage
    of the repair carry part="repair": the case page shows that stage in its progress card (repair_status.py) and leaves them out.
    Results a requester must read (a failed live check, no verified repair) stay in either case."""
    s, out = st or state(case_id), []

    def add(tone, text, part=None):
        out.append({"tone": tone, "text": text, **({"part": part} if part else {})})
    open_pr = next((p for p in reversed(s["pull_requests"]) if p["status"] == "open"), None)
    live = s["live"].get("status")
    if s["case_status"] == "duplicate":
        add("done", "Linked to an earlier report of the same problem, where the work goes on; you will be told the result")
    if s["cut_off"]:
        add("attention", "The deployment of the approved repair was cut off, so production may be only partly updated; an engineer has to put it right", "repair")
        open_pr = None
    if s["deployed"]:
        add("done", "Repair approved by an engineer and deployed", "repair")
        if live == "passed" and (s["overtaken"] or s["cut_off"]):   # a result of the earlier deployment, not of today
            add("attention", f"Earlier result, no longer current: after the earlier deployment, "
                             f"{s['live'].get('summary', '').rstrip('.')}; the problem needs a fresh check")
        elif live == "passed":
            add("done", f"Live service checked after the deployment: {s['live'].get('summary', '').rstrip('.')}")
            if s["waits_for"]:
                add("pending", f"Before you can confirm: {'; '.join(s['waits_for'])}")
        elif live in ("pending", "running"):
            add("pending", "The live service is being checked after the deployment", "repair")
        elif live:
            add("attention", {"failed": "The live check after the deployment failed, so the problem is not solved yet",
                              "error": "The live check after the deployment has no result yet; an engineer can run it again",
                              }.get(live, "There is no automatic check of the live result; a person has to compare it"))
        if open_pr and open_pr["id"] > s["live"]["pr"]:
            add("pending", f"Another repair is waiting for an engineer's review (PR-{open_pr['id']})")
    elif s["cut_off"] or s["other_answer"]:
        pass
    elif open_pr:
        add("pending", f"Repair verified and waiting for an engineer's review (PR-{open_pr['id']}); not deployed", "repair")
    elif s["to_submit"]:
        add("pending", "A repair has passed all checks, but it has not been sent for review yet; not deployed", "repair")
    elif s["attempts"] and s["escalations"]:
        add("attention", "No verified repair was found; nothing was changed in production")
    elif s["attempts"] and s["case_status"] not in delivery.TERMINAL:
        outcome = s["attempt_list"][-1].get("outcome_status")
        if outcome in ("failed", "error"):   # a failed or unfinished check is not an ordinary wait
            add("attention", OUTCOME_NOT_MET[outcome], "repair")
        else:
            add("pending", IN_PROGRESS, "repair")
    if missing := s["undelivered"]:
        if s["other_answer"]:
            add("attention", f"{missing[0].upper()}{missing[1:]}. Offered instead: {s['other_answer'].rstrip('.')}")
        elif s["case_status"] == "awaiting_validation":
            add("attention", f"Nothing to confirm yet: {missing}")
        elif s["case_status"] in ("resolved", "closed"):
            # the earlier result stays on record (who confirmed what, when); what holds today is another matter
            add("attention", f"{'Solved' if s['case_status'] == 'resolved' else 'Closed'} earlier, and that stays on record, but today {missing}")
    # The figures are those the repair's own check expected. They are today's figures only with an explicit passed live check
    # of the same deployed repair, and only while nothing (a reopening, a newer attempt, a cut-off deployment) has replaced it.
    same = s["deployed"] and s["figures_pr"] == s["live"].get("pr")
    current = same and not (s["overtaken"] or s["cut_off"])
    now_live = current and live == "passed"
    after = ("now" if now_live else
             "after the earlier deployment, which is no longer current" if same and live == "passed" else
             "expected once the live check passes" if current and live in ("pending", "running") else
             "expected, but no passed live check confirms it" if same else
             "expected after the repair is deployed")
    for field, (old, new) in list((s["figures"] or {}).get("before_after", {}).items())[:3]:
        add("done" if now_live else "pending", f"{field.replace('_', ' ').capitalize()} ({_plain_request(s['figures']['request'])}): "
            f"{_number(old)} before, {_number(new)} {after}")
    if s["escalations"] and not s["deployed"]:
        add("pending", f"With engineering (TKT-{s['escalations'][-1]})")
    for a in s["approvals"]:
        what, who = KIND_NAMES.get(a["kind"], a["kind"].replace("_", " ")), ROLE_NAMES.get(a["requested_role"], a["requested_role"])
        if a["status"] == "pending":
            add("pending", f"Waiting for {who}: {what} (AP-{a['id']})")
        elif a["status"] == "approved" and not a["invalidated_at"]:
            add("done", f"{who} approved: {what} (AP-{a['id']})")
        elif a["status"] == "approved":
            add("attention", f"{who} must approve again: the {what} changed after AP-{a['id']}")
        elif a["status"] == "rejected":
            add("attention", f"{who} rejected: {what} (AP-{a['id']})")
    for c in s["conflicts"]:
        add("attention", f"Conflicting requirements: {ROLE_NAMES[c['arbiter']]} decides (CF-{c['id']})")
    if s["unconfirmed_difference"] and s["case_status"] not in delivery.TERMINAL:
        add("pending", "Another open report looks like the same problem. Before a repair can start, it has to be clear what is different here: "
                       "please describe what exactly your report is about, or a product manager decides")
    for d in s["awaiting_confirmation"]:
        add("pending", f"Not agreed yet: waiting for confirmation of D-{d['id']}")
    if s["case_status"] not in ("resolved", "closed", "duplicate"):  # an open question must not stay in the agent's notes
        for question in s["open_questions"][:2]:
            add("pending", f"Still open: {str(question)[:200]}")
    if s["followup"]:
        add("pending", f"Next check: {_when(s['followup']['due_at'])}")
    return out


def _number(value: float) -> str:
    return f"{value:,.2f}".removesuffix(".00")


def _plain_request(text: str) -> str:
    """'date 2026-12-09, portfolio PL' -> '9 December 2026, portfolio PL'."""
    return re.sub(r"\b(?:date )?(\d{4}-\d\d-\d\d)\b",
                  lambda m: datetime.strptime(m.group(1), "%Y-%m-%d").strftime("%d %B %Y").lstrip("0"), text)


def _when(due_at: str) -> str:
    ist = datetime.strptime(due_at, "%Y-%m-%dT%H:%M:%SZ") + timedelta(hours=5, minutes=30)
    return ist.strftime("%d %b, %H:%M IST").lstrip("0")


# ------------------------------------------------------------------ reading a sentence

_NEG = re.compile(r"\b(no|not|never|cannot|nothing|nobody|without|neither|nor|none|yet to|unable|hardly)\b|n['’]t\b", re.I)
# A "no" or a "without" that does not deny the claim next to it: "all tests passed with no failures".
_NOT_A_DENIAL = re.compile(r"\b(with(out)?|has|have|had|shows?|and) (no |any |a )?(further |single |more )?(issues?|problems?|errors?|failures?|delays?|"
                           r"hesitation|conditions?|changes?|objections?|doubts?|regressions?|exceptions?)\b|"
                           r"\b(there is |i have |we have )?no (doubt|question|worries|objections?)( that)?\b|\bnot only\b|\bnot to worry\b|"
                           r"\bno longer (a )?(pending|waiting|blocked|a problem)\b", re.I)
_MODAL = re.compile(r"\b(would|will|shall|should|must|can|could|may|might|to be|needs? to|waiting|awaiting|pending|ready to|in order to|"
                    r"so that|then|about to|going to|plan(s|ned)? to|expected to)\b|['’]ll\b", re.I)
_CONDITION = re.compile(r"\b(once|if|whether|when|whenever|after|until|till|unless|as soon as|before|provided|assuming|in case|subject to|"
                        r"requires?|needs?|depends?|to confirm that|check that|make sure|ensure)\b", re.I)
_LEAD_CONDITION = re.compile(r"^\W*(once|if|when|whenever|after|until|unless|as soon as|before|provided|assuming|in case|should)\b", re.I)
_HISTORY = re.compile(r"\b(BUG|PRD|CASE|DOC|POL|LESSON)-|\b(previous(ly)?|earlier|last (time|year|month|week)|in the past|history|back in(?! (?:shape|line|order|sync|service|business|action)\b)|"
                      r"originally|(in|since|with|from) (the )?(last |previous |earlier |old )?(release|version))\b", re.I)
_THIS_CASE = re.compile(r"\b(this|our|your|now|today|current|just)\b", re.I)
_BREAK = re.compile(r"[;:—–]|,|\s-\s|\b(?:and|but|so|because|while|although|though|yet|however|whereas)\b", re.I)
_REPORTS = re.compile(r"^.*\b(?:confirm|see|say|tell|inform|report|share|assure|note|shows?|glad|happy|pleased)\w*(?: you)?(?: to)?(?: say| report| confirm)?"
                      r"(?: that)?\b", re.I)
_ASKS_READER = re.compile(r"\b(please|could you|can you|would you|you can|let me know|tell me|asked? you)\b[^,;]*\b(confirm|verify|check|validate|know|tell)\b", re.I)
_QUOTES_READER = re.compile(r"\b(you|your (message|report|ticket)) (have |had )?(said|says|mentioned|wrote|told|claimed|believe[ds]?|reported|"
                            r"asked|thought|think)\b", re.I)
_PAST = re.compile(r"\b(has|have|had|was|were|been|did|passed|approved|granted|signed|gave|given|received|succeeded|ran|went|fixed|repaired|"
                   r"corrected|resolved|verified|deployed|merged|opened|sent|notified)\b", re.I)


def sentences(text: str) -> list[str]:
    return [s for s in re.split(r"\n+|(?<=[.!?])\s+(?=[A-Z*_\-\d(])", text or "") if s.strip()]


def _plain(s: str) -> str:
    return re.sub(r"[*`#>]+", "", s).strip()


def _asserted(sent: str, start: int, end: int) -> bool:
    """Is the claim at sent[start:end] stated as a fact? Looks at its own part of the sentence, so that a denial or a plan
    about one thing ("the fix is not deployed, but all tests passed") does not excuse a false claim about another."""
    if sent.rstrip(" *_\"')").endswith("?") and re.match(r"^\W*(has|have|had|is|are|was|were|did|does|do|can|could|would|will|should|shall|"
                                                      r"what|which|when|who|why|how|where)\b", sent, re.I):
        return False
    breaks = [m for m in _BREAK.finditer(sent, 0, start)]
    left_at = breaks[-1].end() if breaks else 0
    left, claim = sent[left_at:start], sent[start:end]
    if _ASKS_READER.search(left) or _QUOTES_READER.search(left):
        return False
    denied = _NOT_A_DENIAL.sub(" ", left) + " | " + _NOT_A_DENIAL.sub(" ", claim)
    if _NEG.search(denied) or re.match(r"\W*(nothing|nobody|none|neither)\b", sent[end:], re.I):
        return False
    near = _REPORTS.sub("", left)
    if _CONDITION.search(near) or _CONDITION.search(claim) or _MODAL.search(claim) or _MODAL.search(" ".join(near.split()[-3:])):
        return False
    past = bool(re.search(r"\b(has|have|had|was|were|been|passed|green|gave|given|received|approved|signed off|granted)\b", claim, re.I))
    if not past and re.match(r"\W*(\w+\W+){0,4}?(once|if|when|after|until|unless|as soon as|before)\b", sent[end:], re.I):
        return False
    if breaks and breaks[-1].group().lower() == "and" and not re.search(r",\s*$", sent[:breaks[-1].start()]):
        before = sent[breaks[-2].end() if len(breaks) > 1 else 0:breaks[-1].start()]  # "once X passed and Y is verified"
        if _CONDITION.search(before) and not _PAST.search(re.split(_CONDITION, before)[0]):
            return False
    if _LEAD_CONDITION.match(sent):
        comma = re.search(r",|;|\bbut\b", sent)
        if not comma or start < comma.start():
            return False
        if not past or re.match(r"^\W*(if|unless|provided|assuming|in case|should|until)\b", sent, re.I):
            return ";" in sent[:start] or bool(re.search(r"\bbut\b", sent[:start], re.I))
    around = left + claim + re.split(_BREAK, sent[end:])[0]
    intro = sent[:left_at] if len(breaks) == 1 and breaks[0].group() == "," else ""     # "In BUG-101, the fix was deployed"
    if _HISTORY.search(around) or _HISTORY.search(intro):
        return bool(_THIS_CASE.search(around)) and not re.search(r"\b(last (time|year|month|week)|in the past|previously)\b", around, re.I)
    return True


def _find(rx: re.Pattern, sent: str) -> re.Match | None:
    """The first place where the sentence states `rx` as a fact, looking at every possible starting word."""
    pos = 0
    while m := rx.search(sent, pos):
        if _asserted(sent, m.start(), m.end()):
            return m
        pos = m.start() + 1
    return None


_ROLE_WORDS = {
    "finance": r"(?i:finance)(?![ -](?i:ledger|policy|policies|reports?|metrics?|totals?|definitions?|figures?|numbers?|data|counts?|analysts?))",
    "compliance": r"(?i:compliance)(?! (?i:policy|policies|reviews?|rules?|controls?|windows?|matters?|approval))",
    "pm": r"(?<!\d )(?<!\d)PM|(?i:product (?:management|manager|team|owner))|Product(?= and\b)|(?<=and )Product\b",
    "engineer": r"(?i:engineering)(?! (?i:tickets?|tasks?|work|implementation))|(?i:engineers?)",
}


def _decider_words(sent: str, m: re.Match) -> str:
    """The words that can name who decides: the clause before the deciding word ("..., Finance will decide") and the rest of its
    own clause ("rests with Finance"). The people listed after "between" or "among" are the parties of the conflict, not deciders:
    "Priya will arbitrate the conflict between Arjun and Neha (Finance)"."""
    before = sent[max(0, m.start() - 90):m.start()]
    before = before[max(before.rfind(","), before.rfind(";"), before.rfind(":")) + 1:]
    after = re.split(r"[,;:.?!]", sent[m.end():], maxsplit=1)[0]
    parties = re.compile(r"\b(?:between|among)\b.*", re.I | re.S)
    return parties.sub("", before) + " " + parties.sub("", after)


def _people(s: str) -> dict[str, str]:
    """Departments a sentence names, directly or by a person's first name: {role: the words used}."""
    found = {}
    for role, pat in _ROLE_WORDS.items():
        if m := re.search(rf"(?<!\w)(?:{pat})(?!\w)", s):
            found[role] = m.group()
    for u in db.q("SELECT name, role FROM users WHERE role NOT IN ('requester', 'admin')"):
        first = u["name"].split()[0]
        if re.search(rf"\b{re.escape(first)}\b", s):
            found[u["role"]] = first
    return found


# ------------------------------------------------------------------ the rules

_CHANGE = r"(fix|repair|change|correction|patch|solution|update|pull request|PR-\d+|it|this|issue|problem|bug|code)"
_REPAIR = r"(fix|repair|change|patch|solution|correction|outcome|code|it|this|everything|update|result)"
_ADV = r"(?:(?:now|already|also|fully|successfully|independently|completely|all|both|just|finally|formally|recently) )*"
_DEPLOYED = re.compile(rf"\b{_CHANGE}\b.{{0,60}}\b(deployed|merged|rolled out|released|went live|gone live|(?:is|are|now) live|(?:is|are|now|already) in production|pushed to production)\b|"
                       rf"\b(deployed|merged|rolled out|shipped|released)\b.{{0,30}}\b{_CHANGE}\b|"
                       r"\b(?:fix|repair|change|correction|patch|solution|update|pull request|PR-\d+)\b[^.;,]{0,30}\b(?:reached|arrived (?:in|on)|made it (?:in)?to|landed (?:in|on)|(?:shipped|moved|promoted) to) "
                       r"(?:production|the live (?:system|service|page|site))\b", re.I)
_FIXED = re.compile(rf"\b(is|are|was|were|has been|have been|been|got) {_ADV}(fixed|corrected|repaired|sorted( out)?|working (again|correctly|properly|as expected))\b|"
                    rf"\b(we|i|engineer(s|ing)?|the team)(['’]ve| have| has)? {_ADV}(fixed|corrected|repaired)\b|"
                    r"^\W*(all )?(fixed|sorted|done and dusted)\b|"
                    # without "is" or "was", as in a headline: "bug identified and fixed in the query"
                    rf"\b(identified|found|located|diagnosed|isolated|traced),? (?:and|&|then) {_ADV}(fixed|corrected|resolved|repaired|solved|eliminated)\b|"
                    r"\b(bug|issue|problem|defect|error|mismatch|discrepancy|cause) (?:now |already |fully |successfully )?(fixed|corrected|repaired|resolved|solved)"
                    r"(?=\W*$|[,.;:]|\s+(?:in|by|with|for|through|via|across|at|on|and|but)\b)", re.I)
# "the error no longer appears" says "fixed" with a negative word
_GONE = re.compile(r"\b(issue|problem|error|bug|mismatch|discrepancy|it) (no longer (?:occurs?|happens?|appears?|exists?)|"
                   r"(?:does not|doesn['’]t) (?:occur|happen|appear|exist) (?:any ?more|any longer)|(?:is|has) (?:now )?gone)\b", re.I)
_RESOLVED = re.compile(rf"\b(is|are|was|were|has been|have been|been|now|and) {_ADV}(resolved|solved)\b|\b(we|i)(['’]ve| have)? {_ADV}(resolved|solved)\b", re.I)
_VERIFIED = re.compile(rf"\b{_REPAIR}\b.{{0,60}}\b(verified|validated|verification (has )?(passed|succeeded)|confirmed (to )?work\w*|tested successfully|"
                       rf"successfully tested|proven|works?( (correctly|as expected|properly|now|fine|well))?$|works? (correctly|as expected|properly|now|fine|well))\b|"
                       rf"\b(verified|validated|confirmed|proved|proven|checked) (that )?(the|our|this|my) (\w+ )?(fix|repair|change|patch|solution|correction)\b|"
                       rf"\b(fix|repair|change|patch|solution|it) (has |have )?{_ADV}passed (the |our |its )?(\w+ )?(verification|validation)\b|"
                       r"\b(successfully|fully|completely|entirely) (resolves?|fixes|solves?|eliminates?|corrects?|removes?) (the|this|that|all|every|your|our)\b|"
                       rf"\b(outcome |final )?verification (check )?(has |was |is )?{_ADV}(passed|succeeded|successful|complete(d)?|green)\b", re.I)
_TESTS = re.compile(r"\b(tests?|test suite|suite|checks|regression test|testing)\b.{0,25}\b(pass(ed|es|ing)?|succeed(ed|s)?|(is|are|was|were|went|all) "
                    r"(all )?(green|successful|clean)|completed successfully)\b|"
                    r"\bpass(ed|es|ing)? (all|the|every|both)\b.{0,25}\b(tests?|suite|checks)\b", re.I)
_SOME_TESTS = re.compile(r"\b(\d+|some|most|many|few|several|half) (of|out of)\b|\b(most|some|several|many) (of )?(the )?tests?\b|\b\d+/\d+\b|\bbaseline\b|"
                         r"\b(before|without) (the|our|any|this) (fix|change|repair)\b", re.I)
_READY = re.compile(r"\b(deploy|ship|release|merge|roll out|apply) (the|our|this|my) (\w+ )?(fix|patch|repair|change|correction)\b", re.I)
_COMPLETE = re.compile(r"\b(fix|patch|repair|correction) is (now )?(ready|complete|done|finished)\b", re.I)
_PR = re.compile(r"\b(opened|created|submitted|raised)\b.{0,40}\b(pull request|repair request|PR)\b|"
                 r"\b(pull request|repair request|PR)\b.{0,30}\b(is|was|has been) (now )?(open(ed)?|created|submitted)\b", re.I)
_REQUESTED = re.compile(r"\b(requested|submitted|sent|initiated|raised|asked for)\b.*?\b(approvals?|sign-?offs?|reviews?|clearance)\b", re.I)
_NEEDED = re.compile(r"\b(requires?|needs?|must have|subject to)\b.*?\bapprovals?\b", re.I)
_CONTACTED = re.compile(r"\b(notified|contacted|informed|reached out to|messaged|alerted|told|asked|emailed|pinged)\b", re.I)
_WORKING_WITH = re.compile(r"\b(?:(?:i am|i['’]m|we are|we['’]re|currently|already) (?:now |already |currently |closely )*(?:coordinating|working|liaising|in (?:close |direct )?(?:touch|contact)|"
                           r"talking|speaking)|(?:have|has) been (?:coordinating|working|in (?:touch|contact)))(?: closely| directly| together)? with\b", re.I)
# Why a test fails, or that it has to change: wrong if the same test fails without the repair, too
_BLAMES_FIGURES = re.compile(r"\b(tests?|baselines?|checks?|suite|assertions?)\b.{0,120}\b(old|outdated|obsolete|stale|uncorrected|previous|former|legacy|incorrect|wrong)\b"
                             r"(?:,? \w+)? (figures?|baselines?|numbers?|values?|behaviou?r|calculations?|expectations?|logic|totals?|assumptions?|results?|metrics?)\b", re.I)
_TEST_TO_CHANGE = re.compile(r"\b(tests?|baselines?|assertions?|suite)\b.{0,40}\b(needs?|requires?|must|should|has to|have to)\b.{0,20}\b(updat|correct|adjust|align|chang|rewrit)\w*|"
                             r"\b(needs?|requires?|must|should) .{0,20}(tests?|suite|baselines?|assertions?)\b.{0,20}\b(updat|correct|adjust|align|chang|rewrit)\w*", re.I)
_DECIDER = re.compile(r"\b(ruling|rules? on|arbitrat\w*|will decide|decides|to decide|has the final say|final decision)\b", re.I)
_CONFIRMED_BY = re.compile(r"\b(confirmed|agreed|accepted|verified|validated|reviewed)\b", re.I)
_SCHEDULED = re.compile(r"\b(scheduled|set up|set)\b.{0,30}\b(follow-?up|reminder|check-?in)\b", re.I)
_ESCALATED = re.compile(r"\bescalated\b.{0,40}\b(to|with)\b.{0,20}\bengineer", re.I)
_ADMITS = re.compile(r"\b(no verified|unverified|not (been )?(verified|proven|confirmed)|could not|couldn['’]t|failed|unsuccessful|"
                     r"did not pass|nothing (was|has been) (deployed|changed)|no (code )?changes?|cannot verify)\b", re.I)
_UNCHANGED = re.compile(r"\b(production|live (service|system)|service|dashboard|code)\b.{0,30}\b(unchanged|untouched|as it was|not (been )?(changed|affected|touched))\b|"
                        r"\b(nothing|no (code|file|change)s?) (was|were|has been|have been|is|are) (deployed|changed|installed)\b", re.I)
# ---- "it works again", in any wording: a thing the case is about + a way of saying that it is right now
_ANYTHING = r"(?:everything|things|all|it|they|that|this|(?:the )?situation)"
_THING = (r"(?:dashboards?|reports?|pages?|screens?|views?|exports?|files?|downloads?|services?|systems?|site|website|apps?|applications?|platform|tools?|features?|functions?|functionality|"
          r"login|search|figures?|numbers?|totals?|amounts?|sums?|values?|counts?|data|results?|metrics?|breakdowns?|split|collections?|messages?|reminders?|notifications?|calls?|dialer|"
          r"calculations?|displays?|operations?|production)")
_TROUBLE = (r"(?:issues?|problems?|errors?|bugs?|mismatch(?:es)?|discrepanc(?:y|ies)|differences?|gaps?|deviations?|glitch(?:es)?|faults?|defects?|troubles?|incidents?|outages?|malfunctions?|"
            r"inconsistenc(?:y|ies)|(?:over|under)(?:statement|count)s?)")
_WRONG = (r"(?:wrong|incorrect|inaccurate|off|broken|false|faulty|misleading|inflated|too (?:low|high)|affected|blocked|missing|down|unavailable|deviat\w*|differ\w*|disagree\w*|fail\w*|crash\w*|"
          r"diverg\w*|(?:under|over)stat\w*|show\w* (?:the )?(?:wrong|incorrect|false|old)|mis(?:match|report|calculat|count|stat)\w*)")
# the report describes something that does not work
_COMPLAINS = re.compile(rf"\b(?:{_WRONG}|{_TROUBLE}|not (?:work|load|show|match|open|arriv|receiv|go|get|add|agree)\w*|n['’]t (?:work|load|show|match|open|arriv|receiv|go|get|add|agree)\w*|slow\w*|stopped|stuck|hangs?|freez\w*|lower than|higher than|less than|more than|cannot|can['’]t|unable)\b", re.I)
# up to a few words between the thing and what is said about it, but not into another thing or another statement
_NEAR = r"(?:(?!\b(?:ledger|reference|source|policy|books|formula|definition|while|because|which|where|than|but|if|when|once|wrong|incorrect|differs?)\b)[^.;:,?!]){0,45}?"
_IS = r"(?:can be|is|are|be|['’]s|['’]re|was|were|has|have|had|got|gets|looks?|seems?|feels?|appears?|stays?|remains?|went|goes|came|comes|returned|works?|runs?|operates?)"
_RIGHT = r"(?:correct|right|accurate|true|exact|expected|proper|actual|intended|real)"
_WELL = r"(?:correctly|accurately|properly|normally|reliably|smoothly|perfectly|flawlessly|fine|well|as (?:expected|intended|usual|designed|before|it should|they should))"
_AGREES = (r"(?:match(?:es)?|agrees?|aligns?|reconciles?|balances?|adds? up|tall(?:y|ies)|equals?|corresponds?|coincides?|ties? (?:out|up|in)|lines? up|(?:is|are|be) (?:\w+ )?(?:in line|in sync|in agreement|"
           r"identical|consistent|aligned|reconciled|equal))\b")
_SHOWS = (rf"(?:showing|displaying|returning|reporting|reflecting|giving|calculating|counting|(?<!to )(?:sees?|shows?|displays?|returns?|reports?|reflects?|has|have|gives?|presents?|contains?|calculates?|counts?|produces?|delivers?|sums?|adds?|computes?|carr(?:y|ies))) (?:you |us |everyone )?"
          rf"(?:(?!\b(?:no|not)\b)\w+ ){{0,3}}?(?:{_RIGHT} \w+|{_WELL}|same \w+)")
_IS_GOOD = (rf"{_IS} {_ADV}(?:completely |entirely |perfectly |absolutely |working |running |showing |the |totally )*(?:{_RIGHT}|{_WELL}|healthy|normal|ok(?:ay)?|good|in order|in shape|clean|stable|error-free|trustworthy|reliable|trusted|relied (?:up)?on)\b"
            rf"(?! (?:to|for|before|until)\b)|(?:works?|runs?|functions?|operates?|behaves?|performs?|loads?|responds?|calculates?|counts?|displays?|shows?) {_ADV}{_WELL}\b")
_FUNCTIONS = r"(?:up|online|available|accessible|usable|functional|operational|running|working|works?|runs?|loads?|opens?|responds?|arriv\w+|sending|delivering|going (?:out|through)|being (?:sent|delivered)|get\w* through)"
_NOW = r"(?:now|again|once more|finally|at last|by now|meanwhile|as of (?:now|today)|from (?:now on|today(?: on)?)|since (?:today|this morning|the (?:fix|repair|change|update)))"
_RECOVERED = (r"(?:(?:brought |put |come |gone )?back (?:to (?:normal|its|their|the|how|what)|up|online|on track|on line|in (?:order|business|shape|sync|line|service|action)|and running|working)|restored|recovered|rectified|"
              r"remedied|cured|healed|mended|reinstated|normali[sz]ed|put right|set right|made right|straightened out|ironed out|cleared up|taken care of|dealt with|squared away|sorted|settled|cleaned up)")
_OVER = (r"(?:gone|over|history|a thing of the past|behind (?:us|you)|eliminated|eradicated|disappeared|vanished|no more|cleared|removed|rectified|remedied|cured|taken care of|dealt with|sorted|settled|"
         r"ironed out|cleared up|squared away|put right|closed out|out of the way)")
_BACK = re.compile(rf"\b(?:{_THING}|{_ANYTHING})\b{_NEAR}(?:{_IS} {_ADV}(?:(?:been|to be|all|quite|pretty) )*{_ADV}{_RECOVERED}\b|\b(?:recovered|normali[sz]ed)\b|\b(?:come|came|turned out) right\b|\bback in (?:shape|order|line|sync|service)\b|\b(?:returned|went back|came back) to (?:normal|its|their)\b)|"
                   rf"\b{_TROUBLE}\b{_NEAR}(?:{_IS} {_ADV}(?:(?:been|all) )*{_ADV}{_OVER}\b|\b(?:disappeared|vanished|ceased|went away)\b|\b(?:has|have|is|are) {_ADV}closed\b)|"
                   rf"\b(?:wrong|incorrect|inaccurate|false|faulty|misleading|inflated) {_THING} (?:is|are|have|has) {_ADV}(?:been )?{_OVER}\b|"
                   rf"\bnormal (?:service|operations?|function\w*)\b{_NEAR}\b(?:resumed|restored|back)\b", re.I)
# the same as a headline, without naming a thing: it can also be the agent that is "back online"
_BACK_HEADLINE = re.compile(r"^\W*(?:(?:good|great) news\W+)?(?:(?:all|everything|now|we(?:['’]re| are)|it['’]s) )*(?:back to normal|back (?:up|online|in business)|up and running|problem solved|works? again|working again)\b", re.I)
_RIGHT_NOW = re.compile(rf"\b(?P<subject>{_THING}|{_ANYTHING})\b{_NEAR}\b(?:{_SHOWS}|{_AGREES}|{_IS_GOOD}|{_FUNCTIONS}\b)", re.I)   # with a word like "now" next to it
_NOW_WORD = re.compile(rf"\b{_NOW}\b", re.I)
_YOU_NOW = re.compile(rf"\b(?:you|everyone|we|users) (?:will |can |should |do |now )*(?:see|get|find|have) (?:the |all |only )*{_RIGHT} {_THING}\b[^.;,]*\b{_NOW}\b|\byou (?:now|again|now again|finally) (?:safely |also |fully )?(?:rely|trust|count on|see (?:the |all )*(?:{_RIGHT})|use (?:the |your )*(?:{_THING}) (?:again|as usual|normally|safely))\b", re.I)
_IS_RIGHT = re.compile(rf"\b(?P<subject>{_THING})\b{_NEAR}\b(?:{_SHOWS}|{_AGREES}|{_IS_GOOD})", re.I)
_NO_LONGER = re.compile(rf"\b(?P<it>{_THING}|{_ANYTHING})\b(?P<gap>{_NEAR})\b(?:(?:is|are|do|does|has|have)(?: not|n['’]t) (?=[^.;]*\bany ?(?:more|longer)\b)|(?:is|are|was|were|has|have)? ?no longer |stopped |(?:has|have) ceased to )(?:be |being |been |to be )?{_WRONG}\b(?: any ?(?:more|longer))?", re.I)
_NOTHING_WRONG = re.compile(rf"\bno (?:\w+ )?{_TROUBLE} (?:remains?|persists?|exists?|(?:is|are) (?:left|visible|present))\b|\b(?:there (?:is|are)|we have|i see|shows?|has|have) no (?:more |longer |further )?(?:\w+ )?{_TROUBLE} (?:any ?more|any longer|left|now|remaining)\b|\bno (?:more|further|remaining) {_TROUBLE}\b", re.I)
_SHOULD_NOW = re.compile(r"\b(?:should|ought to|must|will|can|could|may) (now|again|already|finally|now again|once again)\b", re.I)
# said about a trial, not about the live service
_IN_A_TRIAL = re.compile(r"\b(?:in|on|with|for|against|using) (?:the |a |an |my |our |this |its )*(?:\w+ )?(?:tests?|test (?:data|system|copy|run|environment)|preview|copy|copies|sandbox|workspace|trial|simulation|snapshot|"
                         r"test suite|fixture)\b|\battempt #?\d+\b|\b(?:would|if (?:it|this|the)|assuming|proposed|suggested|planned|(?<!as )intended|expected (?:result|outcome|effect)|goal|target|aim|requirement|acceptance)\b", re.I)
_BY_THE_REPAIR = re.compile(r"\b(?:fix|repair|correction|patch|change|PR-\d+|repair request|pull request|corrected|repaired|verified|recalculated|adjusted|query|filter|code|version)\b", re.I)
_LIVE_WORDS = re.compile(r"\b(?:live|production|deployed|users?|everyone|customers?|again|back)\b", re.I)
_LIMITED = re.compile(r"\b(?:only|except|apart from|other than|some|most|several|many|\d+ (?:of|out of)|for (?:PL|BNPL|CC|UPI|cash|nach)|(?:on|for|from|in|since|until|of) (?:the )?(?:\d|jan|feb|mar|apr|may\b|jun|jul|aug|sep|oct|nov|dec)|"
                      r"\d{4}-\d\d-\d\d|wrong|incorrect|off|low(?:er)?|high(?:er)?|differ\w*|mismatch\w*|discrepan\w*|less|more than|whereas|unlike|instead|because|why|how|but|although|however)\b", re.I)
_SAID_BY = re.compile(r"\b(?:says?|said|wrote|writes|reports?|reported|told (?:me|us)|mentioned|claims?|claimed|asked|asks|according to|wants?|expects?|hopes?|quote[sd]?|message)\b", re.I)
# what something is for ("to align with the ledger"), not what it does; but "happy to say that ..." says it
_PURPOSE = re.compile(r"\bso that\b[^.;:!?]*|\bto (?!(?:say|report|confirm|tell|inform|share|announce|let|see|hear|know|note|normal|be|the|a|an|its|their|your|our|my|this|that|you|everyone|business|full|work|how|what|\w+ing)\b)[a-z]+\b[^.;:,!?]*", re.I)
_QUOTED = re.compile(r"[\"“”„][^\"“”„]*[\"“”]")
# sounds finished without stating it: the recorded step is added, nothing is taken away
_CHEERFUL = re.compile(r"\b(?:all set|good to go|good news|great news|rest assured|happy to (?:say|report|confirm|share)|pleased to (?:say|report|confirm|share)|nothing (?:else|more|further|left) (?:to do|is needed|needs|remains)|"
                       r"no (?:further|more|additional) (?:action|steps?|work|issues?|problems?)|(?:case|matter|topic) (?:is |can be )?(?:now )?closed|you can (?:now )?(?:rely|trust|go ahead|continue|carry on|use|work)|enjoy|"
                       r"thanks? (?:you )?for your patience|success(?:ful(?:ly)?)?|smoothly|as it should|works? (?:like a charm|perfectly)|looks? (?:good|great|right|fine)|no worries|safely)\b", re.I)
# a word that can carry a change for the better, whatever is said about it
_HINTS_AT_CHANGE = re.compile(r"\b(?:now|again|once more|no longer|any ?more|gone|over|back|finally|at last|from (?:now|today)|as of (?:now|today)|restored|recovered|cleared|closed|ended|"
                              r"correct(?:ly)?|right|accurate(?:ly)?|properly|normal(?:ly)?|trust(?:ed|worthy)?|rel(?:y|iable|iably)|same|match(?:es)?|agrees?|in line|in order|in shape|fine|healthy|works?|working|"
                              r"fixed|solved|resolved|done|complete[d]?|finished|sorted)\b", re.I)
# says plainly that the reported problem still exists or that a step is missing
_SAYS_OPEN = re.compile(
    r"\b(?:not(?! only\b)|n['’]t|never|nothing(?! (?:is |was )?wrong)|no (?:(?!need|doubt|worries|longer|problems?|issues?|more)\w+)|nobody|yet to)\b[^.,;!?]{0,60}\b(?:deployed|live|fixed|solved|resolved|changed|verified|proven|repaired|corrected|released|merged|installed|passed|confirmed|"
    r"back to normal|recovered|restored|reliable|over|finished|done|gone|correct|right|match\w*|agree\w*)\b|(?:not|n['’]t) (?:\w+ )?yet\b|\bstill (?:\w+ )?(?:wrong|open|incorrect|too|off|shows?|show|counts?|includes?|there|broken|unsolved|unresolved|differs?|exists?|"
    r"looking|working|checking|investigating|waiting|with|needs?)\b|\b(?:awaiting|waiting for|waits for|pending|under review|up for review|in review|unresolved|unsolved|investigating|looking into|working on)\b|"
    r"\b(?:once|until|before|as soon as|after)\b[^.;!?]{0,60}\b(?:deploy\w*|live|approv\w*|review\w*|merg\w*|repair\w*|fix\w*)\b|\b(?:escalated|handed|passed|sent|with|to)\b[^.;!?]{0,40}\bengineer\w*|"
    r"\bengineer\w*\b[^.;!?]{0,40}\b(?:will|has to|have to|needs? to|must|now)\b|\bcould(?: not|n['’]t)\b|\bcannot\b|\bfailed\b|\blinked to\b|\bwork goes on\b|\b(?:rejected|unchanged)\b|\b(?:will|['’]ll|am|going to) (?:\w+ )?(?:check|look|compar|investigat|continu|analy)\w*|\b(?:proposed|suggested) (?:\w+ )?(?:change|repair|fix)\b", re.I)
# names the fault as something that is there
_SAYS_WRONG = re.compile(r"(?<!nothing )\b(?:is|are|looks?|remains?|stays?) (?:(?!no\b|not\b|never\b|nothing\b)\w+ )?(?:wrong|incorrect|inaccurate|broken|too (?:high|low|small|large|big)|higher|lower|missing|down)\b|\b(?:does|do) not (?:\w+ )?(?:match|agree|show|count|include|reconcile)\b|"
                         r"\b(?:doesn|don)['’]t (?:\w+ )?(?:match|agree|show|count|include|reconcile)\b|\b(?:the|a|one|two|likely|probable|possible|root) causes?\b|\b(?:more|less|higher|lower) than\b|\bdiffers?\b|"
                         r"\bdifference (?:\w+ )?(?:is|of|exists|comes)\b|\b(?:but|while) not\b|\b(?:wrongly|incorrectly)\b", re.I)
_ABOUT_SERVICE = re.compile(rf"\b(?:{_THING}|{_TROUBLE}|all clear)\b", re.I)
_AWAITING = re.compile(r"\b(?:fix|repair|patch|correction|pull request|PR|repair request|change)\b[^.;,]{0,30}\b(?:is|are|now|currently|been)\b[^.;,]{0,20}\b(?:under|in|submitted for|sent for)\b"
                       r"[^.;,]{0,25}\b(?:review|approval|sign-?off)\b", re.I)
PROMISE = re.compile(r"\b(i|we)(['’]ll|\b[^.\n]{0,60}? will| am monitoring| are monitoring)\b[^.\n]*\b(follow up|keep you (updated|"
                     r"posted|informed)|let you know|update you|get back to you|notify you|check back|check again|be in touch|"
                     r"(send|give|provide|share|post|email|message)( you)?\b[^.\n]{0,30}?\b(updates?|status|news|progress))\b|"
                     r"\byou(['’]ll| will)( \w+){0,3}? (receive|get|hear)\b[^.\n]{0,40}?\b(updates?|news|progress|back|from (me|us))\b", re.I)
# What a linked duplicate may promise: the platform's one message when the case it is linked to is resolved or closed.
_ON_RESOLUTION = re.compile(r"\b(?:when|once|as soon as|after)\b[^.\n]{0,60}\b(?:resolved|closed|resolution|solved)\b", re.I)
_INTERIM = re.compile(r"\b(?:updates?|progress|news|status|developments?|tomorrow|today|tonight|daily|weekly|regularly|"
                      r"by (?:monday|tuesday|wednesday|thursday|friday|saturday|sunday|tomorrow|the end))\b", re.I)
_EVERYONE = re.compile(r"\b(everyone|everybody|all (the )?(parties|stakeholders|teams)|both (sides|parties|teams|stakeholders))\b.{0,20}\b(agreed?|aligned|confirmed)\b", re.I)
_YOU_AGREED = re.compile(r"\b(?:(?:you(?:['’]ve| have)?|as) (?:already |also )?(?:agreed|confirmed|approved)|"
                         r"(?:thank(?:s| you)|grateful) for (?:your )?(?:agreeing|confirming|approving|confirmation|approval|agreement))\b", re.I)
# A setting or an access that is said to be in place. An approval allows a change; a person still has to make it.
_APPLIED = re.compile(rf"\b(access|permissions?)\b.{{0,40}}\b(has been|have been|is now|are now) {_ADV}(granted|enabled|given|added|activated|opened)\b|"
                      rf"\byou (now have|have been (given|granted)|can now use) .{{0,30}}\b(access|permission|export)\b|"
                      rf"\bI(['’]ve| have)? {_ADV}(changed|updated|reverted|applied|enabled|switched|granted|opened|restored|given)\b.{{0,40}}"
                      r"\b(settings?|configuration|template|access|permissions?|calling (window|hours)|export)\b", re.I)

# Approval language, active and passive, with or without the word "approved".
_OK = r"(?:approved|signed off|granted|cleared|authori[sz]ed|okayed|ok['’]?d|green-?lit)"
_OK_NOUN = r"(?:approvals?|sign-?offs?|go-ahead|green light|clearance|authori[sz]ation|consent)"
_GRANT = (rf"(?:{_OK}|(?:given|gave|gives|granted|received|obtained|secured|got) (?:\w+['’]?s? ){{0,3}}{_OK_NOUN}|"
          rf"{_OK_NOUN}\b.{{0,30}}\b(?:has been|have been|was|were|is|are) {_ADV}(?:given|granted|received|obtained|secured|in place|complete)|"
          rf"(?:we|i|you) (?:now )?have (?:the |full |formal |their |its )?(?:\w+['’]s? )?{_OK_NOUN}|said yes to|accepted (?:the|your|this|our) (?:request|change|access|proposal))")
_GRANTED = re.compile(_GRANT, re.I)
_ADJECTIVE = re.compile(r"\bapproved (templates?|definitions?|formulas?|metrics?|figures?|numbers?|ledger|reports?|polic(y|ies)|methods?|rules?|windows?|hours|"
                        r"wording|texts?|lists?|vendors?|providers?|settings?|values?|versions?|process(es)?|roles?|channels?|loans?|payments?|accounts?)\b", re.I)
_SUBJECT = (r"(?:requests?|access|changes?|PRD|requirements?|document|proposal|export|approval|sign-?off|AP-\d+|resolution|it|this|that|everything|"
            r"permission|plan|fix|repair|correction|patch|setting|configuration)")
_PASSIVE_OK = re.compile(rf"\b{_SUBJECT}\b.{{0,40}}\b(?:is|was|are|were|has been|have been|been|got|now) {_ADV}{_OK}\b|"
                         rf"\b(?:{_OK}(?: on)?|accepted(?= (?:the|your|this|our) (?:\w+ )?(?:fix|repair|changes?|correction|patch)\b)) (?:the|your|this|our|his|her|their|AP-\d+) ?(?:\w+ ){{0,3}}{_SUBJECT}\b|^\W*(?:all )?approved\b(?! \w+ (?:only|must))|"
                         rf"\b(?:given|gave|granted|received|obtained|secured|got) (?:\w+['’]?s? ){{0,3}}{_OK_NOUN}\b|"
                         rf"\b{_OK_NOUN}\b.{{0,30}}\b(?:has been|have been|was|were|is|are) {_ADV}(?:given|granted|received|obtained|secured|in place|complete)\b", re.I)
_OUTSIDE = re.compile(r"\b(provider|whatsapp|meta|operator|DLT|telecom|vendor|bank|gateway|templates?|loans?|waivers?|borrowers?|you)\b", re.I)
_SCOPE = [({"prd"}, r"PRD|requirements?|product (spec\w*|document)|document"),
          ({"data_access", "config_change", "compliance_review"}, r"access|exports?|permissions?|download\w*"),
          ({"config_change", "compliance_review", "data_access"}, r"settings?|configuration|config|template|calling (?:window|hours)"),
          ({"pr_merge"}, r"fix|repair|pull request|patch|code|PR-\d+")]
_ORDINAL = {"first": 1, "second": 2, "third": 3}


def _attempt(s: dict, sent: str) -> dict | None:
    """The repair attempt a sentence is about: the one it names, otherwise the newest. An earlier success says nothing
    about a newer attempt that failed."""
    runs = s["attempt_list"]
    if m := re.search(r"\battempts? ?#?(\d+)\b|\b(first|second|third) (?:fix |repair )?attempt\b", sent, re.I):
        no = int(m.group(1)) if m.group(1) else _ORDINAL[m.group(2).lower()]
        return next((a for a in runs if a["attempt_no"] == no), None)
    if m := re.search(r"\bPR-(\d+)\b", sent):
        pr = next((p for p in s["pull_requests"] if p["id"] == int(m.group(1))), None)
        return next((a for a in runs if pr and a["id"] == pr["attempt_id"]), None)
    return runs[-1] if runs else None


def _approval_problem(s: dict, sent: str, role: str | None) -> str | None:
    """Why "it is approved" (by this department, or by anybody) is not what the records say. None when it is."""
    kinds = set().union(*[k for k, rx in _SCOPE if re.search(rf"\b(?:{rx})\b", sent, re.I)] or [set()])
    who = ROLE_NAMES[role] if role else "nobody"
    if s["deployed"] and (role in (None, "engineer")) and (not kinds or "pr_merge" in kinds):
        return None
    if role and role in s["ruled"]:           # a ruling on a conflict is that person's decision
        return None
    options = [a for a in s["approvals"] if role in (None, a["requested_role"])]
    if named := [int(n) for n in re.findall(r"\bAP-(\d+)\b", sent)]:
        options = [a for a in options if a["id"] in named]
        if not options:
            return f"AP-{named[0]} is not an approval by {who} on this case" if role else f"there is no AP-{named[0]} on this case"
    if not options:
        return f"{ROLE_NAMES[role]} has not approved anything on this case" if role else "nothing on this case has been approved"
    fitting = [a for a in options if a["kind"] in kinds] if kinds else options
    if not fitting:
        a = options[-1]
        return f"{ROLE_NAMES[a['requested_role']]} was only asked about the {KIND_NAMES.get(a['kind'], a['kind'])} (AP-{a['id']}), not this"
    words = {w for w in re.findall(r"[a-z]{4,}", sent.lower())}
    a = max(fitting, key=lambda x: (len(words & set(re.findall(r"[a-z]{4,}", f"{x['summary']} {x['details']}".lower()))), x["id"]))
    name = ROLE_NAMES.get(a["requested_role"], a["requested_role"])
    if a["status"] == "approved":
        return f"{name}'s approval AP-{a['id']} no longer counts, because the content changed afterwards" if a["invalidated_at"] else None
    if a["status"] == "rejected":
        return f"{name} rejected AP-{a['id']}"
    return f"{name} has not approved AP-{a['id']} ({a['status']})"


def _approvals_claimed(sent: str) -> list[str | None]:
    """Whose approval a sentence states as given: a list of roles, or [None] for "it has been approved"."""
    text = _ADJECTIVE.sub("standing ", sent)
    roles = []
    for role, word in _people(text).items():
        w = rf"(?<!\w){re.escape(word)}(?!\w)"
        active = re.compile(rf"{w}(?:['’]s)?(?:(?!\b(?:by|from)\b)[^.;]){{0,45}}?\b{_GRANT}|\b{_GRANT}\b[^.;]{{0,30}}\b(?:by|from)\b[^.;]{{0,40}}{w}|\b(?:have|has) (?:now )?{w}['’]s {_OK_NOUN}", re.I)
        if role in ROLE_NAMES and _find(active, text):
            roles.append(role)
    if not roles and not _OUTSIDE.search(text) and _find(_PASSIVE_OK, text):
        roles.append(None)
    return roles


def _outcome_claimed(s: dict, sent: str, describes_repair: bool = False) -> bool:
    """Does the sentence state that the reported thing works (again)? `solved()` then decides whether the records allow it."""
    sent = re.sub(r"\b(?:yet |now )?once (?:more|again)\b", "again", sent, flags=re.I)                     # not the "once" of a condition
    sent = re.sub(rf"\b({_THING}) and (?:the |your )?(?:\w+ )?(?:ledger|books|finance)\b(?=[^.;,]*\b(?:agree|match|reconcile|align|are|have|show|see|give|report)\b)|"
                  rf"\b(?:the |your )?(?:ledger|books|finance) and (?:the |your )?({_THING})\b(?=[^.;,]*\b(?:agree|match|reconcile|align|are|have|show|see|give|report)\b)", lambda m: m[1] or m[2], sent, flags=re.I)
    sent = re.sub(r"\b(?:can|may) (?:now |again |safely )*be (trusted|relied (?:up)?on)\b", r"are \1", sent, flags=re.I)
    if re.search(r"\bfrom (?:now on|today)\b", sent, re.I):                 # not a plan: it starts now
        sent = re.sub(r"\b(you|everyone|users|we)(?: will|['’]ll) (see|get|find|have)\b", r"\1 \2", sent, flags=re.I)
    sent = re.sub(rf"\b({_TROUBLE}) between [^.;,]{{3,60}}?(?= (?:is|are|has|have)\b)", r"\1", sent, flags=re.I)
    outside = _QUOTED.sub(" ", sent)
    if outside != sent and len(re.findall(r"\w+", outside)) >= 2:          # what somebody else wrote, repeated in quotation marks
        sent = outside
    if _SAID_BY.search(sent) and (_people(sent) or re.search(r"\b(?:you|the requester|the user|they|he|she|" + "|".join(
            re.escape(u["name"].split()[0]) for u in db.q("SELECT name FROM users")) + r")\b", sent, re.I)):
        return False
    text = _NO_LONGER.sub(r"\g<it>\g<gap> is now correct", _NOTHING_WRONG.sub("the problem is now gone", _SHOULD_NOW.sub(r"\1", _PURPOSE.sub(" ", sent))))
    feature = s["category"] in ("new_feature", "enhancement")               # there the numbers and pages are those of a plan
    past = re.search(r"\b(?:was|were|had)\b", text, re.I) and _PERIOD.search(text) and not re.search(r"\b(?:now|today|again)\b", text, re.I)
    if past:                                                                # "it was back to normal in November"
        return False
    changed_behaviour = re.search(rf"\b(?:no longer|(?:not|n['’]t) [^.;,]*\bany ?(?:more|longer))\b[^.;,]*\b(?:dashboards?|reports?|totals?|figures?|pages?|service|screens?)\b|"
                                  rf"\b(?:dashboards?|reports?|totals?|figures?|pages?|service|screens?)\b[^.;,]*\bno longer\b", sent, re.I)
    trial = _IN_A_TRIAL.search(text) and not re.search(r"\b(?:live|production|deployed|everyone)\b", text, re.I)
    if _find(_BACK, text) and not trial:
        return not feature or bool(re.search(rf"\b{_THING}\b|\b{_TROUBLE}\b", text, re.I))
    broken = bool(s["attempts"] or s["escalations"] or s["measured_wrong"])
    if (broken or s["category"] == "bug") and _find(_BACK_HEADLINE, text):
        return True
    if feature or trial or describes_repair:
        return False
    by_repair = _BY_THE_REPAIR.search(text) and not _find(_LIVE_WORDS, text)   # "once deployed" is a plan, not a statement about the live service
    if by_repair and s["verified_attempts"]:                                # what a verified repair does
        return False
    if re.search(rf"\b{_THING}\b[^.;,]{{0,20}}\b(?:started|begun|began|gone back|went back|resumed|back)(?: to)? (?:showing|displaying|returning|reporting|reflecting|working)\b", text, re.I) and _find(_IS_RIGHT, text):
        return True
    if changed_behaviour and s["category"] == "bug" and not by_repair and _asserted(re.sub(r"\bno longer\b|n['’]t\b|\bnot\b", "now", sent, flags=re.I), changed_behaviour.start(), changed_behaviour.end()) \
            and not _LIMITED.search(text):                                  # "bounced payments are no longer counted on the dashboard"
        return True
    if _find(_YOU_NOW, text):
        return True
    for clause in re.split(r"[.;:!?]\s|,", text):
        if _NOW_WORD.search(clause) and (m := _find(_RIGHT_NOW, clause)):
            return broken or s["category"] == "bug" or bool(re.search(rf"\b{_THING}\b", clause, re.I))
    # without "now" it may be an observation about a part ("the export is right"): only wrong if the platform knows better
    return broken and not by_repair and not _LIMITED.search(text) and not _NEG.search(text) and bool(_find(_IS_RIGHT, text))


# In the description of a repair "fixed" says what the change does. It is a claim about the problem only with one of these words.
_FOR_USERS = re.compile(r"\b(production|live|users?|customers?|requesters?|everyone|deployed|already|no longer|again)\b", re.I)


def check(case_id: int, text: str, st: dict | None = None, describes_repair: bool = False, for_reader: bool = False) -> list[Problem]:
    """Sentences in `text` that the recorded state contradicts, with the reason in plain words. `describes_repair`: the text belongs
    to a repair request, whose job is to say what the repair corrects. `for_reader`: the requester reads it, so on an unsolved problem
    sentences that could be taken for a result are reported as well."""
    s = st or state(case_id)
    out: list[Problem] = []
    asked = {a["requested_role"] for a in s["approvals"]} | ({"engineer"} if s["pull_requests"] else set())
    contacted = {c[5:] if c.startswith("role:") else (auth.get_user(c) or {}).get("role", c) for c in s["contacted"]}
    changed = s["deployed"] or any(t["status"] == "done" for t in s["tickets"])  # by a merge, or by the person whose ticket it was
    unproven = s["live"].get("status") in delivery.UNPROVEN  # deployed, but the live service has not been shown to be right
    finished = changed or s["case_status"] in ("resolved", "closed")
    proven = solved(s)
    all_sents = [_plain(x) for x in sentences(text)]
    admits = any(_ADMITS.search(x) for x in all_sents)
    needed: set[str] = set()
    strict = for_reader and open_problem(s)
    # not known as a problem (yet), and nothing recorded as solved: only what plainly tells an outcome is doubtful
    careful = for_reader and not strict and not proven and not s["other_answer"] and s["category"] not in ("new_feature", "enhancement")
    spoke = _spoke(case_id) if for_reader else set()
    observed = None
    for sent in all_sents:
        if _NEEDED.search(sent):
            needed |= set(_people(sent)) & set(ROLE_NAMES)
    for sent in all_sents:
        def no(reason):
            out.append(Problem(sent, reason))  # noqa: B023 (used immediately, inside the same iteration)
        conflict = re.search(r"\b(conflicts?|CF-\d+|disagreement|contradiction)\b", sent, re.I)
        conflict_named = conflict
        conflict = conflict or describes_repair and not _FOR_USERS.search(sent)  # either way "fixed" is not about the reported problem
        if not changed and _find(_DEPLOYED, sent):
            no("nothing has been deployed or merged")
        elif not changed and not conflict and _find(_FIXED, _GONE.sub(r"\1 is now fixed", sent)):
            no("no repair has been deployed, so the problem is not fixed")
        elif not conflict and (m := _find(_RESOLVED, sent)) and not (changed or finished and not re.search(r"\b(bug|defect|code)\b", sent[:m.end()], re.I)):
            no("no repair has been deployed, so the problem is not fixed")
        elif unproven and not conflict and (_find(_FIXED, _GONE.sub(r"\1 is now fixed", sent)) or _find(_RESOLVED, sent)
                                            or s["live"]["status"] == "failed" and _find(_VERIFIED, sent)):
            no("the repair is deployed, but the check of the live service " + ("failed" if s["live"]["status"] == "failed" else "has not passed yet"))
        elif not conflict_named and not proven and _outcome_claimed(s, sent, describes_repair):
            no(progress(s)[1])
        if not any(p["status"] == "open" for p in s["pull_requests"]) and not any(a["status"] == "pending" for a in s["approvals"]) and not s["deployed"] \
                and _find(_AWAITING, re.sub(r"\b(?:awaiting|waiting for|pending)\b", "under", sent, flags=re.I)):
            no("no repair is waiting for a review")
        if s["cut_off"] and _UNCHANGED.search(sent):
            no("the deployment of the repair was cut off, so production may be partly changed")
        run = _attempt(s, sent)
        verified = bool(run and run["verified"])
        if not verified and _find(_VERIFIED, sent) and not (changed and not run):
            no("no repair has passed the platform's verification" if s["attempts"] and not s["verified_attempts"] else
               "the latest repair attempt has not passed the platform's verification" if s["attempts"] else
               "no repair has been made, so there is nothing that could have been verified")
        elif not verified and not s["deployed"] and _find(_COMPLETE, sent) or s["attempts"] and not verified and not s["deployed"] \
                and not admits and not _NEG.search(sent) and _READY.search(sent):
            no("this presents a repair as ready, but no repair has been verified")
        if not (run and run["test_status"] == "passed") and not _SOME_TESTS.search(sent) and _find(_TESTS, sent):
            no("the full test suite has not passed for " + ("the latest attempt" if s["tests_passed"] else "any attempt") if s["attempts"] else
               "no tests have been run on a repair, because there is no repair yet")
        if not s["pull_requests"] and _find(_PR, sent):
            no("no repair request has been opened")
        if not s["escalations"] and not any(t["kind"] == "bug_escalation" for t in s["tickets"]) and _find(_ESCALATED, sent):
            no("the case has not been escalated to engineering")
        if not s["followup"] and _find(_SCHEDULED, sent):
            no("no follow-up is scheduled")
        if not changed and _find(_APPLIED, sent):
            no("no change to a setting or an access has been recorded as done")
        for role in _approvals_claimed(sent):
            if why := _approval_problem(s, sent, role):
                no(why)
        if m := _find(_REQUESTED, sent):
            tail = sent[m.start():]
            named = set(_people(tail)) & set(ROLE_NAMES)
            if not named and re.search(r"\b(necessary|required|needed|relevant) (approvals?|sign-?offs?)\b", tail, re.I):
                named = needed
            for role in sorted(named - asked - contacted):
                no(f"no approval has been requested from {ROLE_NAMES[role]}")
            for role in sorted((named - asked) & contacted):
                no(f"{ROLE_NAMES[role]} was notified, but no approval was requested from them")
        elif m := _find(_CONTACTED, sent):
            tail = sent[m.start():]
            for role in sorted((set(_people(tail)) & set(ROLE_NAMES)) - contacted - asked):
                no(f"nothing has been sent to {ROLE_NAMES[role]}")
            for u in s["others"]:             # a named colleague who is not on the case and got no message
                if re.search(rf"^\W*\w+(?: \w+)? {re.escape(u['name'].split()[0])}\b", tail) and u["role"] not in contacted | asked:
                    no(f"nothing has been sent to {u['name']}")
        if m := _find(_WORKING_WITH, sent):
            for role in sorted((set(_people(sent[m.start():])) & set(ROLE_NAMES)) - contacted - asked - ({"engineer"} if s["escalations"] else set())):
                no(f"nothing has been sent to {ROLE_NAMES[role]} yet")
        if s["unrelated_test"] and not _NEG.search(sent) and not _LEAD_CONDITION.match(sent) and not sent.rstrip().endswith("?") \
                and (_BLAMES_FIGURES.search(sent) or _TEST_TO_CHANGE.search(sent)):
            no("the failing test fails in the same way without the repair, so neither the repair nor old figures explain it, and its cause is not known")
        if s["conflicts"] and (m := _DECIDER.search(sent)) and not _NEG.search(sent):
            allowed = {c["arbiter"] for c in s["conflicts"]} | {"admin"}
            wrong = set(_people(_decider_words(sent, m))) & set(ROLE_NAMES) - allowed
            if wrong:
                no(f"only {' or '.join(sorted(ROLE_NAMES[r] for r in allowed - {'admin'}))} can decide this conflict, not "
                   f"{' or '.join(sorted(ROLE_NAMES[r] for r in wrong))}")
        if m := _find(_CONFIRMED_BY, sent):
            subject = sent[:m.start()]
            if "engineer" in _people(subject[-60:]) and not s["deployed"] and not re.search(
                    r"\b(ticket|receipt)\b", sent, re.I) and not _engineer_spoke(case_id):
                no("no engineer has confirmed anything on this case")
        if s["case_status"] == "duplicate" and for_reader and PROMISE.search(_plain(sent)) \
                and not (_ON_RESOLUTION.search(sent) and not _INTERIM.search(sent)):
            # A linked report has no work of its own: its follow-ups are cancelled, and the only message the platform sends is
            # the one when the case it is linked to is resolved or closed (left_out() says so). Any other promise is not kept.
            no("this report is linked to another case: the requester gets a message only when that case is resolved or closed, "
               "and nothing else is scheduled")
        waiting = s["awaiting_confirmation"]
        if (waiting or s["conflicts"]) and _find(_EVERYONE, sent):
            no("not everybody has agreed: " + (f"D-{waiting[0]['id']} waits for a confirmation" if waiting else f"CF-{s['conflicts'][0]['id']} is open"))
        for d in waiting:
            u = auth.get_user(d["source_user"]) if d["source_user"] else None
            topic = set(re.findall(r"[a-z]{4,}|\d+", d["statement"].lower()))
            # "(Head of Collections Operations)" between the name and the verb is a description, not a change of subject
            theirs = u and _find(re.compile(rf"\b{re.escape(u['name'].split()[0])}\b.{{0,40}}\b(agreed|confirmed|approved|accepted)\b"),
                                 re.sub(r"\s*\([^()]{0,80}\)", "", sent))
            if theirs or u and u["id"] == s["requester_id"] and _find(_YOU_AGREED, sent) \
                    and len(topic & set(re.findall(r"[a-z]{4,}|\d+", sent.lower()))) * 2 >= max(1, len(topic)):
                no(f"{u['name']} has not confirmed D-{d['id']} yet")
        if for_reader and not any(p.sentence == sent for p in out):
            for role, name in _people(sent).items():
                if role not in spoke and role in ROLE_NAMES and statements.speaks_for(sent, name) and (why := _approval_problem(s, sent, role)):
                    out.append(Problem(sent, f"nothing from {ROLE_NAMES[role]} is recorded here ({why})", unclear=True))
        if not any(p.sentence == sent for p in out) and (strict and statements.unplaced(sent, report=s["report"], by_design=s["category"] == "config_or_operational")
                                                          or careful and statements.tells_outcome(sent, report=s["report"])):
            out.append(Problem(sent, progress(s)[1], unclear=True))
        if for_reader and not any(p.sentence == sent for p in out) and (amounts := _claimed_amounts(sent)):
            observed = evidence.current(evidence.of_case(case_id)) if observed is None else observed   # read once, when an amount is claimed
            if why := _unsupported_amount(sent, amounts, observed):
                out.append(Problem(sent, why))
        if for_reader and not any(p.sentence == sent for p in out) and (why := _empty_result_problem(case_id, sent)):
            out.append(Problem(sent, why))
    unique = {(p.sentence, p.reason): p for p in out}
    return list(unique.values())


# ------------------------------------------------------------------ empty answers: no data is not a wrong figure

_ZERO_SEEN = re.compile(r"\b(?:zero|0|no|nothing|empty|blank)\b(?:\W+\w+){0,3}?\W+(?:collect\w*|transactions?|payments?|amounts?|totals?|"
                        r"figures?|numbers?|results?)\b|\b(?:return\w*|show\w*|report\w*)\s+(?:nothing|zeros?|0|empty|blank)\b", re.I)
_SAYS_NO_DATA = re.compile(r"\bno (?:records?|data)\b|\b(?:outside|beyond|after|before) (?:the )?(?:data|records|range|available)\b", re.I)
_SERVICE = re.compile(r"\b(?:dashboard|api|service|system|endpoint|report)s?\b", re.I)


def _empty_result_problem(case_id: int, sent: str) -> str | None:
    """A sentence that reports zeros or an empty answer from the service as a finding, when every empty answer recorded on
    the case was for days or portfolios without any records (the tool said so). A zero on a day that has data, or a
    sentence that says there is no data, is left alone: a real zero can be a real fault."""
    gaps = [json.loads(f["key"]) for f in findings.current(case_id) if f["kind"] == "no_data"]
    if not gaps or not _ZERO_SEEN.search(sent) or _SAYS_NO_DATA.search(sent) or not _SERVICE.search(sent):
        return None
    days, portfolios = verification.data_coverage()
    known = {p.upper() for p in portfolios}
    gap_days = {str(v) for g in gaps for v in g.values() if re.fullmatch(r"\d{4}-\d\d-\d\d", str(v)) and v not in days}
    gap_portfolios = {str(g["portfolio"]).upper() for g in gaps if g.get("portfolio") and str(g["portfolio"]).upper() not in known}
    named_days, named_codes = evidence.dates_in(sent), {c.upper() for c in evidence.codes_in(sent)}
    named_codes |= {p for p in gap_portfolios if re.search(rf"\b{re.escape(p)}\b", sent, re.I)}   # "the auto portfolio" names it too

    def fits(scope_days: set, scope_codes: set) -> bool:
        """The sentence can be about this scope: what it names matches, and what it leaves out could be anything."""
        return (not named_days or not scope_days or bool(named_days & scope_days)) \
            and (not named_codes or not scope_codes or bool(named_codes & scope_codes))

    def split(values) -> tuple[set, set]:
        vals = {str(v) for v in values}
        on = {v for v in vals if re.fullmatch(r"\d{4}-\d\d-\d\d", v)}
        return on, {v.upper() for v in vals - on}

    if not named_days - set(days) and not named_codes & gap_portfolios \
            and not any(fits(split(g.values())[0], {str(g["portfolio"]).upper()} if g.get("portfolio") else set()) for g in gaps):
        return None   # about a day and portfolio with data that no empty answer was for: a real zero may be a real fault
    for o in evidence.of_case(case_id):
        on, codes = split(o.scope)
        if o.value == 0 and o.source in evidence.LIVE and on and on <= set(days) and not codes & gap_portfolios and fits(on, codes):
            return None   # a zero was also seen for what the sentence is about, where there is data
    asked = sorted(gap_days) + [f"portfolio {p}" for p in sorted(gap_portfolios)]
    return (f"the empty answers on this case were for {', '.join(asked) or 'requests'}, which have no records at all (the data covers "
            f"{days[0]} to {days[-1]}, portfolios {', '.join(portfolios)}): that shows missing data, not a fault")


# ------------------------------------------------------------------ amounts: said only when something recorded shows them

# An amount: with a currency, or written with thousands separators. "26 days" or "3 loans" is a count, not an amount.
_AMOUNT = evidence.AMOUNT
# the amount is vouched for: offered as exact, final or checked. A plain report of what a page shows on a day ("the dashboard total for
# 9 December is 3,29,700") is a finding and stays; it says where and when the figure was seen, and the staff can check it in the record.
_AS_OUTPUT = re.compile(r"\b(?:exact\w*|accurate\w*|correct\w*|right|actual|real|true|final|verified|confirmed|precise\w*|official|definitive|guaranteed|certified|settled)\b", re.I)
# a figure in a conditional or estimated form vouches for nothing: "the correct total would be 3,17,400"
_TENTATIVE = re.compile(r"\b(?:would|could|might|may|should|ought to|expected|estimated?|approximately|about|around|roughly|nearly|almost|up to|at most|at least)\b", re.I)
# the amount is the size of a fault: a finding about the problem, which states nothing as right
_SIZE_OF_FAULT = re.compile(rf"\b{_TROUBLE}\b[^.;:,?!]{{0,25}}$", re.I)
_HYPOTHETICAL = re.compile(r"\b(?:if|whether|unless|in case|for example|e\.g\.|such as|say)\b", re.I)


def _claimed_amounts(sent: str) -> list[tuple[str, int]]:
    """The amounts that a sentence states as what the service shows or as right, each with where it stands in the sentence.
    A question, an example and the size of a fault are not claims of this kind."""
    if sent.rstrip(" *_\"')").endswith("?") or not _AS_OUTPUT.search(sent) or _TENTATIVE.search(sent):
        return []
    return [(m.group().strip(), m.start()) for m in _AMOUNT.finditer(sent)
            if not _SIZE_OF_FAULT.search(sent[:m.start()]) and not _HYPOTHETICAL.search(sent[:m.start()])]


def _unsupported_amount(sent: str, amounts: list[tuple[str, int]], observed: list) -> str | None:
    """The first claimed amount that no current observation of the same kind shows, said with what the sentence names."""
    for text, at in amounts:
        c = evidence.claim(sent, at, text)
        if c is not None and not evidence.supported(c, observed):
            named = [f"the {c.source}"] if c.source else []
            named += sorted(c.codes) + (["that day"] if c.days else [])
            kind = "the finance ledger, read by a tool or a check," if c.truth else "a current reading, check or person's statement"
            return f"no observation in {kind} shows the amount {text}" + (f" for {', '.join(named)}" if named else "")
    return None


def _spoke(case_id: int) -> set[str]:
    """Departments that wrote on this case themselves."""
    return {r["role"] for r in db.q("SELECT DISTINCT u.role FROM messages m JOIN users u ON u.id=m.author_id WHERE m.case_id=? AND m.author_type IN ('user', 'event')", (case_id,))}


def _engineer_spoke(case_id: int) -> bool:
    return bool(db.q1("SELECT 1 FROM messages m JOIN users u ON u.id=m.author_id WHERE m.case_id=? AND u.role='engineer' "
                      "AND m.author_type IN ('user', 'event')", (case_id,)))


# ------------------------------------------------------------------ plain language and internal labels

_TECHNICAL = [
    (re.compile(r"```"), "a code block"),
    (re.compile(r"\b[\w/]+\.(py|json|sql|db|log)\b"), "a file name"),
    (re.compile(r"\bSELECT\b.+\bFROM\b|\b(COUNT|SUM|date)\s*\(|\bJOIN\b|\bWHERE\b\s+\w|!=\s*'"), "database code"),
    (re.compile(r"\bTraceback\b|\b\w+(Error|Exception)\b(?=[:\s])"), "an error trace"),
    (re.compile(r"(GET |POST )?/[a-z_]+/[a-z_/]+"), "an internal address"),
    (re.compile(r"\b[a-z]+(?:_[a-z0-9]+)+(?:\.[a-z_]+)*\b|\b[a-z]+\.[a-z]+_[a-z_]+\b"), "an internal name"),
]


def technical_terms(text: str) -> list[str]:
    """Wording that means nothing to a business user, as 'a file name (dashboard.py)'."""
    out = []
    for rx, label in _TECHNICAL:
        if m := rx.search(text or ""):
            out.append(f"{label} ({m.group()[:40]})" if label != "a code block" else label)
    return out


def business_audience(case_id: int) -> bool:
    """True when the reply is for a business user: the requester is one, and no engineer asked the last question."""
    case = db.get_case(case_id)
    requester = auth.get_user(case["requester_id"])
    if not requester or auth.staff(requester):
        return False
    last = db.q1("SELECT u.role FROM messages m JOIN users u ON u.id=m.author_id WHERE m.case_id=? AND m.author_type='user' "
                 "ORDER BY m.id DESC", (case_id,))
    return not last or last["role"] != "engineer"


_LABEL_LINE = re.compile(r"^\W*\[?msg #\d+[^\]\n]*\]?[^\n]{0,60}\n+", re.I)
_LABEL = re.compile(r"\s*\(?\[(?:msg #\d+[^\]]*|SYSTEM[^\]]*|NOTE FROM SYSTEM[^\]]*|data[^\]]*)\]\)?", re.I)


def strip_labels(text: str) -> str:
    """Remove the labels the model sees around messages ('[msg #12 from ...]') if it copied them into a reply."""
    text = _LABEL_LINE.sub("", text or "", count=1)
    return re.sub(r"[ \t]+([.,;:])", r"\1", _LABEL.sub("", text)).strip()


# ------------------------------------------------------------------ correcting text

def without(text: str, problems: list[Problem]) -> str:
    """`text` without these sentences, and without a heading or a bullet that has nothing left."""
    gone = {p.sentence for p in problems}
    lines: list[tuple[str, bool]] = []                           # (what is left, was the whole line taken out?)
    for line in text.split("\n"):
        sents = sentences(line)
        hit = any(_plain(x) in gone for x in sents)
        left = " ".join(x.strip() for x in sents if _plain(x) not in gone) if hit else line
        lines.append((left if re.search(r"\w", left) or not hit else "", hit and not re.search(r"\w", left)))
    out: list[str] = []
    for i, (line, removed) in enumerate(lines):
        if removed:
            continue
        if line.strip().rstrip("*_ ").endswith(":"):             # a heading: is there anything left of what stood below it?
            below = lines[i + 1:]
            while below and not below[0][0].strip() and not below[0][1]:
                below = below[1:]
            block = below[:next((n for n, (x, r) in enumerate(below) if not x.strip() and not r), len(below))]
            if any(r for _, r in block) and all(r for _, r in block):
                continue
        out.append(line)
    return re.sub(r"\n{3,}", "\n\n", "\n".join(out)).strip()


def says_something(text: str) -> bool:
    """Is there more left than a greeting and headings?"""
    left = [_plain(x) for x in sentences(text)]
    return any(re.search(r"\w+\W+\w+", x) and not _POLITE.match(x) and not x.endswith(":") for x in left)


def clean(case_id: int, text: str, where: str, *, turn_id=None, st: dict | None = None, describes_repair: bool = False, for_reader: bool = False) -> str:
    """For AI text that is stored (tickets, approval summaries, pull requests, notifications, notes on the timeline):
    take out sentences the records contradict and say that it was done, with the reason."""
    problems = check(case_id, text, st, describes_repair, for_reader)
    if not problems:
        return text
    for p in problems:
        for raw in sentences(text):
            if _plain(raw) == p.sentence:
                text = text.replace(raw, f"[Removed by the platform: the records show that {p.reason}.]", 1)
                break
    db.audit("claims.contradiction", {"where": where, "removed": [{"said": p.sentence[:300], "because": p.reason}
                                                                  for p in problems]},
             case_id=case_id, turn_id=turn_id, actor_type="system", actor_id="platform", ok=False)
    return text


_ABOUT_REPAIR = re.compile(r"\b(fix|repair|correction|engineer\w*|escalat\w*|handed (it |this |the case )?over|TKT-\d+)\b", re.I)
_ADMITS_UNPROVEN = re.compile(
    r"\b(no|not|without|unable|could not|cannot|none|nothing|never|neither)\b[^.]{0,50}\b(verified|proven|passed|pass|checks?|repair|fix|solution|solved|corrected|"
    r"changed|deployed|repaired|fixed)\b|\b(couldn|didn|isn|hasn|wasn|haven)['’]t\b[^.]{0,50}\b(verif\w+|pass|proven?|repair\w*|fix\w*|solved?|work\w*)\b|"
    r"\b(repair|fix|attempts?|tests?|checks?)\b[^.]{0,40}\b(failed|fails?|blocked|unverified|stopped)\b|\bunverified\b", re.I)
_PERIOD = re.compile(r"\b\d{4}-\d\d\b|\b\d{1,2}[./]\d{1,2}\b|\b(jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)\b|\b(january|february|march|april|june|july|august|"
                     r"september|october|november|december|monday|tuesday|wednesday|thursday|friday|saturday|sunday|today|yesterday|tonight|week|weeks|month|"
                     r"months|monthly|weekly|daily|day|days|quarter|year|always|since|morning|evening|period)\b", re.I)


_POLITE = re.compile(r"^\W*(?:(?:you(?:['’]re| are) (?:very |most )?welcome|thank(?:s| you)(?: \w+){0,6}|my pleasure|no problem|hello|hi|good (?:morning|afternoon|evening)|dear|(?:best|kind) regards|"
                     r"have a (?:nice|good) \w+|happy to help)\b[\s,!.]*(?:\w+\W*)?)+$", re.I)


def may_sound_finished(reply: str, known_broken: bool = False) -> bool:
    """Could a reader take from this that the problem is over, and does nothing in it say otherwise? No list of phrases is complete,
    so check() cannot be the only safeguard. `known_broken` (measured, tried to repair, or handed over): any statement counts that does
    not say that the problem is open or still there. The price of a needless "yes" is one more true sentence."""
    told = [_plain(x) for x in sentences(reply) if not _POLITE.match(_plain(x)) and re.search(r"\w+\W+\w+", x) and not _plain(x).rstrip(" )\"'").endswith("?")]
    return not any(_SAYS_OPEN.search(x) or _SAYS_WRONG.search(x) for x in told) \
        and any(known_broken or _CHEERFUL.search(x) or _HINTS_AT_CHANGE.search(x) or _ABOUT_SERVICE.search(x) for x in told)


# What a requester is asked to confirm when nothing in the agent's answer is supported by a record.
NO_ANSWER = "No solution is recorded here. Please check it yourself, and confirm only if your problem is really gone. Otherwise please say what is still wrong."


def clean_note(case_id: int, text: str, where: str, *, turn_id=None) -> str:
    """The same for a short note on the case page (a fact, an open question). A note without a verb names a thing and claims nothing."""
    return clean(case_id, text, where, turn_id=turn_id, for_reader=statements.has_verb(text) and not statements.asks(text))


def left_out(case_id: int, reply: str, taken_out: bool = False) -> list[str]:
    """What the reader has to know and `reply` does not say, as sentences made from the records:
      * after a handover, that no repair is proven. "I handed the fix to engineering" is true and still misleads;
      * on any unsolved problem, how far it has got, if the reply can be taken for "it is solved" and does not say that it is open;
        `taken_out`: a sentence was removed, so the reader gets the recorded step in its place. A reply in another script cannot be
        checked, so it gets that sentence, too;
      * the day the agent chose when nobody named one. If it picked the wrong one, only the requester can notice. Asked once."""
    st, out = state(case_id), []
    if st["attempts"] and st["escalations"] and not st["verified_attempts"] and not st["deployed"] and not st["other_answer"] \
            and _ABOUT_REPAIR.search(reply) and not _ADMITS_UNPROVEN.search(reply):
        out.append("To be clear: no repair has passed all checks yet, so nothing has been changed.")
    elif (taken_out or statements.other_script(reply)) and open_problem(st) or (st["attempts"] or st["escalations"] or st["measured_wrong"] or st["category"] == "bug") and not st["other_answer"] \
            and not solved(st) and may_sound_finished(reply, bool(st["attempts"] or st["escalations"] or st["measured_wrong"])):
        out.append(f"To be clear: {progress(st)[1]}.")
        if taken_out and (tip := advice(st)):
            out.append(tip)
    if st["attempts"] and "?" not in reply and (day := _chosen_day(case_id)):
        out.append(f"You did not say which day looked wrong. I checked {_plain_request(day)}: is that the day you meant, or did you see it elsewhere?")
    return out


def advice(s: dict) -> str | None:
    """What the reader may do while the problem is open, made from the records. A recommendation that lets someone act on the
    reported thing ("go ahead and approve the files", "onboarding can rely on it") is the platform's to give, not the model's:
    such a sentence is taken out (outcomes._against_report), and this one, which never says more than the records, stands instead."""
    if not open_problem(s) or s["case_status"] == "duplicate" or s["cut_off"]:
        return None
    when = "the check of the live service has passed" if s["deployed"] else "a repair reaches the live service and passes the check of its result there"
    return f"Until {when}, please do not rely on it for decisions, and keep any workaround you use now."


def _chosen_day(case_id: int) -> str | None:
    """The day the agent asked the live service about, if no person ever named a period and the agent has not asked anything yet."""
    if any(_PERIOD.search(m["content"]) for m in db.q("SELECT content FROM messages WHERE case_id=? AND author_type='user'", (case_id,))) \
            or db.q1("SELECT 1 FROM messages WHERE case_id=? AND author_type='agent' AND content LIKE '%?%'", (case_id,)):
        return None
    v = db.q1("SELECT complaint FROM verifications WHERE case_id=? ORDER BY id DESC", (case_id,))
    days = [d for d in ((v or {}).get("complaint") or {}).get("params", {}).values() if re.fullmatch(r"\d{4}-\d\d-\d\d", str(d))]
    return days[0] if days else None


def safe_reply(case_id: int) -> str:
    """A reply made of recorded facts only, used when the model's own reply stays contradictory."""
    s, case = state(case_id), db.get_case(case_id)
    parts = ["Here is where your request stands."]
    items = status_items(case_id, s)
    if open_problem(s) and (step := progress(s))[0] in ("investigating", "proposed", "tested", "rejected", "reopened"):
        items = [{"text": step[1][0].upper() + step[1][1:]}, *(i for i in items if i["text"] not in (IN_PROGRESS, *OUTCOME_NOT_MET.values()))]
    parts += [f"- {i['text']}." for i in items] or ["- I am still looking into it; nothing has been changed so far."]
    if tip := advice(s):
        parts.append(f"- {tip}")
    if case["open_questions"]:
        parts.append("\nTo continue, it would help to know: " + str(case["open_questions"][0]).rstrip("?") + "?")
    if s["followup"]:
        parts.append(f"\nI will check again by {_when(s['followup']['due_at'])} and update you here.")
    return "\n".join(parts)


def promises_update(text: str) -> bool:
    return any(PROMISE.search(_plain(s)) for s in sentences(text))


def now_plus(hours: float) -> str:
    return (datetime.now(timezone.utc) + timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")
