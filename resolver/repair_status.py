"""Read-only projection of one attempt. No agent text or caller-supplied status labels."""
from dataclasses import asdict, dataclass


@dataclass(frozen=True)
class RepairStatus:
    attempt: int | None
    stage: str
    title: str
    detail: str
    steps: tuple[str, ...]  # Tests, outcome, review, deployment, live check

    def payload(self):
        return asdict(self)

    def reply(self):
        return f"{self.title}. {self.detail}"


def project(s: dict) -> RepairStatus | None:
    """Keep the latest attempt distinct from any older, possibly successful, deployment."""
    attempts = s["attempt_list"]
    a = attempts[-1] if attempts else None
    number = a["attempt_no"] if a else None
    pr = next((r for r in reversed(s["pull_requests"]) if a and r["attempt_id"] == a["id"]), None)
    request = pr["status"] if pr else None
    live = (pr.get("live_check") or {}).get("status") if pr else None
    states = ["waiting"] * 5

    def result(stage, title, detail):
        return RepairStatus(number, stage, title, detail, tuple(states))

    if s["cut_off"]:
        states[3] = "attention"
        return result("interrupted", "Deployment interrupted", "An engineer needs to check which files are installed.")
    if not a:
        if s["category"] != "bug" and not s["measured_wrong"] and not s["escalations"]:
            return None
        if s["escalations"]:
            return result("escalated", "With engineering", "No verified repair is recorded here.")
        return result("unverified", "No repair verified", "No repair attempt is recorded on this case.")
    if a["test_status"] == "passed":
        states[0] = "done"
    elif a["test_status"] in ("failed", "error"):
        states[0] = "attention"
    if a["verified"]:
        states[1] = "done"
    elif a.get("outcome_status") in ("failed", "error"):
        states[1] = "attention"
    if request == "reverted":
        states[2:4] = ["done", "attention"]
        return result("removed", "Repair removed", "The sample service was reset. The earlier live check no longer applies.")
    if request == "merged":
        states[2:4] = ["done", "done"]
        if s["overtaken"]:
            return result("outdated", "Previous result superseded", "The current issue needs a fresh check.")
        if live == "passed":
            states[4] = "done"
            return result("checked", "Live check passed", "The deployed repair passed the platform check. Requester confirmation is tracked separately.")
        if live in ("pending", "running", None):
            return result("checking", "Live result pending", "The repair was deployed. No successful live check is recorded yet.")
        states[4] = "attention"
        if live == "failed":
            return result("unproven", "Live check failed", "The deployed repair did not solve the problem in the live service.")
        return result("unproven", "Live result unverified", "Engineering needs to verify the live result.")
    if request in ("rejected", "closed"):
        states[2] = "attention"
        return result("withdrawn", "Review ended", "This proposal was not deployed.")
    if request == "open":
        return result("review", "Awaiting engineering review", "An engineer must approve this proposal before deployment.")
    if s["escalations"]:
        return result("escalated", "With engineering", "This attempt has not been deployed.")
    if states[:2] == ["done", "done"]:
        return result("verified", "Candidate verified", "This attempt has not been submitted for review.")
    if states[1] == "attention":
        if a["outcome_status"] == "failed":
            return result("mismatch", "Outcome check failed", "The proposed repair failed the independent check. Review is blocked.")
        return result("error", "Outcome check unavailable", "The check could not finish. Review is blocked until it passes.")
    if states[0] == "done":
        return result("tested", "Outcome not verified", "Tests passed, but this attempt has not proved that the reported problem is fixed.")
    return result("testing", "Tests have not passed", "This repair is still isolated from the live service.")
