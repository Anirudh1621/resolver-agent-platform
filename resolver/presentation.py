"""What a requester is shown of a case, and what staff see. One policy for the case page, the report, the case file and the activity.

Every text on a case is one of three kinds:

  * written by a person: the report, messages, review comments, decisions. Shown as it is.
  * written by the platform from its records: statuses, the summaries of verifications and live checks. Shown as it is.
  * written by the model. The checked copy in the record serves staff: it says what a repair changes, what an engineer has to look
    at, why a follow-up was planned, and it keeps normal descriptions of a repair (D-6). A requester reads it as they read a reply,
    so it is checked as a reply is (claims.check with for_reader): a sentence that the conversation would not show them is not
    shown to them anywhere else either.

Technical proposals (hypotheses, root causes, code changes, test logs, the descriptions of repair requests) are staff evidence.
The requester gets the recorded status of each attempt and request in their place, and a follow-up keeps its time and status
even when nothing of its reason can be shown.

Nothing stored is changed. This is a view, made each time a page, a report or a case file is read: staff evidence stays
complete, and records written by older versions are covered as well. The requester's case file is made from this view; the
agent's own case file is not (resolver/agent/context.py).

What a reading tool returned is shown by what was read, not by what the text looks like: data of the live service (its
database, logs and API) stays visible; code (of the service or of a repair attempt), an attempt's preview of the API and the
case's own records read back by the agent are not, because the page shows those records through this view already. The
repair tools show their ids, statuses and counts, never their texts. Engineering tickets (an escalation, implementation work)
show their status in place of the description, which is an investigation report."""
import json
import re

from resolver import auth, claims

# Shown in place of something that only staff read.
STAFF_ONLY = "(kept for the engineering team: the technical details of this repair are not part of the requester's view)"
NOT_SHOWN = "(the agent's wording is not shown here, because the records do not support it)"

# Timeline notes that the platform writes around a text of the model. The platform's words around it were true when they were
# written and stay. The hypothesis of a repair attempt is staff evidence, as on the fix tab: a requester reads that the attempt
# was prepared and which files it changes. The other texts are read as a reply would be.
_PROPOSAL_NOTE = re.compile(r"^(Fix attempt #\d+ prepared in an isolated workspace \(.*?\)\.) Hypothesis: .*$", re.S)
_MODEL_TAIL = [re.compile(p, re.S) for p in (
    r"^(Marked as duplicate of case #\d+\. )(.*)$",
    r"^(\[FOLLOW-UP DUE\] )(.*)$",
)]
# What a requester may read of a tool call that changes something: what was called and whether it worked. Its input and its
# answer repeat what the model wrote, and are for staff.
_UNCHECKED = "(hidden: the agent's wording before the platform compared it with the records)"
_UNCHECKED_KEYS = ("draft", "removed", "text", "wanted")
_CROSS_CASE_TOOLS = ("tool.find_similar_cases", "tool.search_knowledge", "tool.mark_duplicate", "tool.dismiss_duplicate")
_OTHER_CASE_EVENTS = ("case.duplicate", "case.duplicate_dismissed", "case.dismissal_refused", "case.duplicate_confirmed", "case.duplicate_decided")


class View:
    """One reader's view of one case. Staff get the records as they are."""
    STAFF_ONLY = STAFF_ONLY

    def __init__(self, case_id: int, user: dict):
        self.case_id, self.staff = case_id, auth.staff(user)
        self._state: dict | None = None
        self._memo: dict[str, str] = {}

    # ---------------------------------------------------------------- texts

    def snapshot(self):
        if self._state is None:
            self._state = claims.state(self.case_id)
        return self._state

    def text(self, value):
        """A text of the model as this reader may read it: for a requester without the sentences that a reply would lose."""
        if self.staff or not isinstance(value, str) or not value.strip() or self.case_id is None:
            return value
        if value not in self._memo:
            problems = claims.check(self.case_id, value, self.snapshot(), for_reader=True)
            self._memo[value] = claims.without(value, problems) if problems else value
        return self._memo[value]

    def text_or(self, value, instead: str):
        left = self.text(value)
        return left if not isinstance(value, str) or claims.says_something(left or "") else instead

    def message(self, m: dict) -> dict:
        if self.staff or m["author_type"] != "event" or m.get("author_id") not in ("agent", "system"):
            return m
        if hit := _PROPOSAL_NOTE.match(m["content"] or ""):
            return {**m, "content": f"{hit[1]} {STAFF_ONLY}"}
        for rx in _MODEL_TAIL:
            if hit := rx.match(m["content"] or ""):
                return {**m, "content": hit[1] + self.text_or(hit[2], NOT_SHOWN)}
        return m

    # ---------------------------------------------------------------- records

    def case(self, c: dict) -> dict:
        if self.staff:
            return c
        out = {**c, "summary": self.text(c.get("summary"))}
        if isinstance(c.get("classification"), dict):
            cls = c["classification"]
            out["classification"] = {**cls, "rationale": self.text(cls.get("rationale")),
                                     "evidence": [self.text(e) for e in cls.get("evidence") or []]}
        if isinstance(c.get("facts"), dict):
            out["facts"] = {k: {**f, "value": self.text(f.get("value"))} if isinstance(f, dict) else f for k, f in c["facts"].items()}
        return out

    def attempt(self, a: dict) -> dict:
        """For a requester: the recorded status of the attempt, without the proposal itself."""
        if self.staff:
            return a
        failure = a.get("failure") or None
        return {**a, "hypothesis": "", "root_cause": "", "diff": "", "test_output": "", "corrections": [], "diagnostic": None,
                "failure": {"kind": failure.get("kind")} if isinstance(failure, dict) and failure.get("kind") else None,
                "staff_only": True, "status_text": attempt_status(a)}

    def pull_request(self, p: dict) -> dict:
        if self.staff:
            return p
        return {**p, "title": self.text_or(p.get("title"), f"Repair request PR-{p['id']}"), "description": request_status(p),
                "diff": "", "staff_only": True}

    def ticket(self, t: dict) -> dict:
        if self.staff:
            return t
        out = {**t, "title": self.text_or(t.get("title"), f"Ticket TKT-{t['id']}"), "blocked_reason": self.text(t.get("blocked_reason"))}
        if t.get("kind") in ENGINEERING_TICKETS:                 # an investigation report or implementation work: staff evidence
            return {**out, "description": ticket_status(t), "staff_only": True}
        return {**out, "description": self.text(without_code(t.get("description")))}

    def approval(self, a: dict) -> dict:
        if self.staff:
            return a
        details = a.get("details")
        return {**a, "summary": self.text_or(a.get("summary"), f"Approval AP-{a['id']}"),
                "details": {k: self.text(v) for k, v in details.items()} if isinstance(details, dict) else details}

    def followup(self, f: dict) -> dict:
        """The time and status always stay: a follow-up is never dropped from the view."""
        if self.staff:
            return f
        return {**f, "reason": self.text_or(f.get("reason"), "A follow-up check is planned.")}

    def activity(self, row: dict) -> dict:
        if self.staff or not isinstance(row.get("details"), dict):
            return row
        details = row["details"]
        if row["action"].startswith(("turn.", "claims.")) and any(k in details for k in _UNCHECKED_KEYS):
            return {**row, "details": {**{k: v for k, v in details.items() if k not in _UNCHECKED_KEYS}, "note": _UNCHECKED}}
        if row["action"] in _OTHER_CASE_EVENTS:
            return {**row, "details": {"note": "(hidden: refers to another person's case)"}}
        if row["action"] in _CROSS_CASE_TOOLS:
            hidden = "(hidden: may list other people's cases)"
            return {**row, "details": {**details, "result": hidden,
                                       **({"args": hidden} if row["action"].endswith("_duplicate") and "args" in details else {})}}
        if row["action"].startswith("tool."):
            shown = {k: v for k, v in details.items() if k not in _INTERNAL_KEYS}          # the figure index and observations are internal
            args = details.get("args") if isinstance(details.get("args"), dict) else {}
            candidate = args.get("attempt_id") is not None
            if row["action"] in _LIVE_DATA_READS and not candidate:
                return {**row, "details": shown}                 # data of the live service, as it was read
            if row["action"] in _CODE_READS or row["action"] in _LIVE_DATA_READS:
                where = f"repair attempt {args.get('attempt_id')}, which is not deployed" if candidate else "the service"
                return {**row, "details": {**shown, "args": {k: v for k, v in args.items() if k in _PLAIN_ARGS},
                                           "result": f"(code or output of {where}: for the engineering team)"}}
            if row["action"] in _RECORD_READS:
                return {**row, "details": {**shown, "result": "(the case's own records, as this page shows them)"}}
            out = {**shown, **({"args": {"note": _UNCHECKED}} if details.get("args") else {})}
            if "result" in details:
                out["result"] = self._status_only(details["result"]) if row["action"] in _REPAIR_TOOLS or shown.get("risk") == "read" \
                    else self._result(_parsed(details["result"]))  # ids, statuses and counts stay; texts are read as a reply is
            return {**row, "details": out}
        if row.get("actor_type") == "agent":                     # a status reason, a classification, a note: read as a reply is
            return {**row, "details": {k: self.text(v) if isinstance(v, str) else v for k, v in details.items()}}
        return row


    def _result(self, value, key: str = ""):
        if key in _STAFF_KEYS and value:
            return STAFF_ONLY
        if isinstance(value, dict):
            return {k: self._result(v, k) for k, v in value.items()}
        if isinstance(value, list):
            return [self._result(v, key) for v in value]
        return self.text(value) if isinstance(value, str) else value

    @staticmethod
    def _status_only(value):
        """The ids, statuses and counts of a repair tool's answer. Its texts (a diff, a test log, a summary) are staff evidence.
        The audit keeps the answer as text and cuts it after 1,500 characters; an answer that cannot be read whole shows nothing."""
        value = _parsed(value)
        if isinstance(value, dict):
            return {k: View._status_only(v) for k, v in value.items()}
        if isinstance(value, list):
            return [View._status_only(v) for v in value]
        if isinstance(value, str) and not _STATUS_WORD.fullmatch(value):
            return STAFF_ONLY
        return value


def _parsed(value):
    """An answer stored as JSON text, read back; anything else as it is."""
    if isinstance(value, str) and value[:1] in "{[":
        try:
            return json.loads(value)
        except ValueError:
            return STAFF_ONLY if value.lstrip()[:1] == "{" and '"diff"' in value else value
    return value


def ticket_status(t: dict) -> str:
    """One sentence from the record of an engineering ticket."""
    state = {"open": "open", "in_progress": "in progress", "blocked": "blocked", "done": "done", "wont_do": "closed without the work"}.get(
        t.get("status"), str(t.get("status") or "open").replace("_", " "))
    kind = "An escalation to the engineering team" if t.get("kind") == "bug_escalation" else "Engineering work"
    return f"{kind}, {state}. The engineers' report on it is kept for the engineering team."


def without_code(text):
    """A text without code blocks and lines of a code change."""
    if not isinstance(text, str):
        return text
    text = re.sub(r"```.*?(?:```|$)", "(code: for the engineering team)", text, flags=re.S)
    return "\n".join(line for line in text.split("\n") if not re.match(r"^(?:@@ |--- a/|\+\+\+ b/|diff --git )", line))


# Parts of a tool's answer that are technical evidence of a repair, for staff.
_STAFF_KEYS = ("hypothesis", "root_cause", "diff", "test_output", "output", "description", "corrections", "diagnostic", "patch")
# What a reading tool returned, by what it reads: the live service's data, code, or the case's own records
_LIVE_DATA_READS = ("tool.query_database", "tool.describe_database", "tool.read_logs", "tool.call_service_api")
_CODE_READS = ("tool.read_source_file", "tool.search_code", "tool.list_source_files")
_RECORD_READS = ("tool.get_case_artifacts",)
_REPAIR_TOOLS = ("tool.propose_fix", "tool.run_tests", "tool.correct_test", "tool.verify_fix", "tool.open_pull_request", "tool.escalate_to_engineering")
_PLAIN_ARGS = ("path", "params", "attempt_id", "start_line", "end_line")
_INTERNAL_KEYS = ("figures", "observations")
_STATUS_WORD = re.compile(r"[A-Za-z][\w .-]{0,39}")      # "passed", "awaiting engineer review", "TKT-3"
ENGINEERING_TICKETS = ("bug_escalation", "engineering")


def for_user(case_id: int, user: dict) -> View:
    return View(case_id, user)


def attempt_status(a: dict) -> str:
    """One sentence from the records of an attempt."""
    tests = {"passed": "its tests passed", "failed": "its tests failed", "error": "its tests could not run",
             "not_run": "its tests have not run"}.get(a.get("test_status"), "its tests have not run")
    v = (a.get("verification") or {}).get("status")
    outcome = {"passed": "the check of its result passed", "failed": "the check of its result failed",
               "error": "the check of its result could not run", "unsupported": "its result has to be checked by a person"}.get(v, "its result has not been checked")
    ready = "It may be submitted for an engineer's review." if (a.get("gate") or {}).get("ok") else "It is not ready for an engineer's review."
    return f"Repair attempt #{a.get('attempt_no')}: {tests}, and {outcome}. {ready} It changes nothing in the live service by itself."


def request_status(p: dict) -> str:
    """One sentence from the records of a repair request."""
    live = (p.get("live_check") or {}).get("status")
    return {
        "open": "This repair request is waiting for an engineer's review. It is not deployed.",
        "merged": "This repair is deployed. " + ({"passed": "The platform's check of the live service passed.",
                                                  "failed": "The platform's check of the live service failed.",
                                                  "unsupported": "A person has to check the live service."}.get(live, "The check of the live service has not passed yet.")),
        "rejected": "An engineer rejected this repair request. It was not deployed.",
        "closed": "This repair request was closed without being deployed.",
        "reverted": "This repair was deployed, and a reset of the sample service removed it again. It is not installed now.",
    }.get(p.get("status"), "This repair request is not deployed.")
