"""What happens to a case after an engineer decides on its repair request.

The state of the case must not depend on the model's next answer. A merged repair used to leave the case in
"awaiting review" until the agent woke up and set another status, so a requester could not confirm a repair that was
already live. The platform now records the outcome itself:

  approved   -> files deployed -> status 'deployed' -> live check -> status 'awaiting_validation'
  rejected   -> status 'fixing': the case goes back to work
  not deployed (an error while copying) -> the old files are put back, the approval waits for another try

A deployment replaces several files, and the process can stop between two of them. So the plan (every file with its
content before and after) is saved in the same transaction as the approval, before the first file is touched, and the
files are copied while the database's write lock is held. That lock ends with the process: a plan that is still open
when somebody else gets the lock belongs to a deployment that was cut off. `recover()` then compares production with the
plan and restores the old version, or records the new one if all of it arrived. It never says "unchanged" without that
comparison. When a file has other content, nothing is overwritten: the deployment is marked 'recovery_required', an
engineer is told, and no repair can be prepared or deployed until production is one complete version again.

The live check is the outcome check that the candidate passed before the review, now run against the code that is really
in production. Only a passed check, with nothing else open on the case, asks the requester to confirm. If it fails or
cannot run, the case stays 'deployed', an engineer is told, and the check can be run again: by an engineer, by the
agent when it wants to ask for confirmation, or by the background worker (a few times). Nothing here resolves a case:
that stays the requester's own decision.

A repair that was rejected, or never got as far as production, is not something a requester can confirm (`undelivered`).
If their problem is answered in another way, the agent has to say so explicitly, and the requester sees both.
"""
import logging
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from resolver import db, sandbox, verification

log = logging.getLogger("resolver.delivery")
TERMINAL = ("closed", "resolved", "duplicate")
RUN_EXPIRES_S = 330          # three batches of at most 90 s, plus a margin: after this a running check counts as dead
AUTO_TRIES = 3               # a check that could not run is repeated by the worker until it was tried this often
AUTO_RETRY_S = 60
INTERRUPTED_MERGE_S = 60     # an approval that never got deployed, because the process stopped in between
UNPROVEN = ("pending", "running", "failed", "error")
UNFINISHED = "('copying', 'recovery_required')"


def _age(at: str | None, now: datetime | None = None) -> float:
    if not at:
        return float("inf")
    then = datetime.strptime(at, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    return ((now or datetime.now(timezone.utc)) - then).total_seconds()


def merged_repair(case_id: int) -> dict | None:
    """The repair request that was deployed last for this case."""
    return db.q1("SELECT * FROM pull_requests WHERE case_id=? AND status='merged' ORDER BY id DESC", (case_id,))


def _open_repair(case_id: int) -> dict | None:
    return db.q1("SELECT * FROM pull_requests WHERE case_id=? AND status='open' ORDER BY id DESC", (case_id,))


def _since_merge(case_id: int, pr_id: int, *actions: str) -> bool:
    """Did one of these things happen after this repair was deployed?"""
    merged = db.q1("SELECT MAX(id) AS id FROM audit_log WHERE case_id=? AND action='deploy.merged' AND json_extract(details, '$.pr')=?",
                   (case_id, pr_id))["id"]
    return merged is not None and db.q1(f"SELECT 1 FROM audit_log WHERE case_id=? AND id>? AND ok=1 AND action IN ({','.join('?' * len(actions))})",
                                        (case_id, merged, *actions)) is not None


def undelivered(case_id: int) -> str | None:
    """The newest repair of this case if it never reached production, in words, or None. A repair that was deployed
    later replaces the ones before it. While a request is open there is another answer: it waits for its review."""
    if _open_repair(case_id):
        return None
    merged = merged_repair(case_id)
    pr = db.q1("SELECT id, status FROM pull_requests WHERE case_id=? AND id>? ORDER BY id DESC", (case_id, merged["id"] if merged else 0))
    if pr and pr["status"] == "reverted":
        return f"the repair PR-{pr['id']} was removed from production when {RESET}, so it is not installed"
    if pr:
        return f"the repair PR-{pr['id']} was {'rejected' if pr['status'] == 'rejected' else 'closed'} and is not installed"
    attempt = db.q1("SELECT attempt_no FROM fix_attempts WHERE case_id=? ORDER BY id DESC", (case_id,))
    if attempt and (not merged or _since_merge(case_id, merged["id"], "tool.propose_fix")):
        return f"repair attempt #{attempt['attempt_no']} was never deployed"
    return None


def newest_work(case_id: int) -> dict:
    """The newest repair request and attempt of a case. When this changes, an earlier statement about the repair is out of date."""
    return db.q1("SELECT (SELECT MAX(id) FROM pull_requests WHERE case_id=?) AS pr, (SELECT MAX(id) FROM fix_attempts WHERE case_id=?) AS attempt",
                 (case_id, case_id))


def record_other_answer(case_id: int, text: str, turn_id: str | None = None) -> None:
    """The agent says explicitly what the requester gets instead of the repair that was not deployed."""
    db.audit("case.other_answer", {"text": text, "instead_of": undelivered(case_id), "work": newest_work(case_id)}, case_id=case_id,
             turn_id=turn_id, actor_type="agent", actor_id="agent")


def other_answer(case_id: int) -> str | None:
    """That statement, while it still fits: not after newer repair work, and not once the requester said it did not help."""
    said = db.q1("SELECT id, details FROM audit_log WHERE case_id=? AND action='case.other_answer' ORDER BY id DESC", (case_id,))
    if not said or said["details"]["work"] != newest_work(case_id) or db.q1(
            "SELECT 1 FROM audit_log WHERE case_id=? AND id>? AND action='case.reopened'", (case_id, said["id"])):
        return None
    return said["details"]["text"]


def proposal(case_id: int, text: str = "", instead: str | None = None) -> dict:
    """What the requester is asked to confirm. It is saved with the request, so their confirmation belongs to exactly this
    answer and this repair (confirmation.py). `text`: the agent's words; without them a deployed repair speaks for itself."""
    merged, missing = merged_repair(case_id), undelivered(case_id)
    if missing:
        text = instead or other_answer(case_id) or text
    elif instead and not text:
        text = instead
    elif merged and not text:
        checked = " and passed the platform's live check" if merged["live_check"].get("status") == "passed" else ""
        text = f"The repair PR-{merged['id']} is deployed{checked}: {merged['title'].strip().rstrip('.')}."
    return {"text": text, "pr": merged["id"] if merged and not missing else None, "work": newest_work(case_id),
            **({"instead": instead} if instead else {})}


def blockers(case_id: int, answered: bool = False) -> list[str]:
    """What still has to happen before this case may be confirmed or resolved. `answered`: the agent is just now saying
    what it offers instead of a repair that was not deployed."""
    out = [f"PR-{p['id']} is still open" for p in db.q("SELECT id FROM pull_requests WHERE case_id=? AND status='open'", (case_id,))]
    out += [f"approval AP-{a['id']} ({a['kind']}) is pending"
            for a in db.q("SELECT id, kind FROM approvals WHERE case_id=? AND status='pending'", (case_id,))]
    out += [f"ticket TKT-{t['id']} is {t['status']}"
            for t in db.q("SELECT id, status FROM tickets WHERE case_id=? AND status NOT IN ('done','wont_do')", (case_id,))]
    pr = merged_repair(case_id)
    if pr and pr["live_check"].get("status") in UNPROVEN:
        out.append(f"the live check of PR-{pr['id']} has not passed")
    if (missing := undelivered(case_id)) and not answered and not other_answer(case_id):
        out.append(missing)
    return out


# ------------------------------------------------------------------ recording the engineer's decision

def _move(case_id: int, to: str, reason: str, **kw) -> bool:
    """Change the status, its audit entry and its timeline line together. False when the case was not in a state for it."""
    with db.tx():
        return _move_now(case_id, to, reason, **kw)


def _move_now(case_id: int, to: str, reason: str, *, actor_type="system", actor_id="platform", only_from: tuple = (),
              event: str | None = None) -> bool:
    """_move for a caller that already is in a transaction."""
    case = db.get_case(case_id)
    if case["status"] == to or case["status"] in TERMINAL or (only_from and case["status"] not in only_from):
        return False
    last = db.q1("SELECT MAX(id) AS id FROM messages WHERE case_id=?", (case_id,))["id"]
    # last_message_id: only a confirmation written after this point counts, and only for this proposal (confirmation.py)
    asked = {"last_message_id": last, "proposal": proposal(case_id)} if to == "awaiting_validation" else {}
    db.update_case(case_id, status=to, **({"resolution": asked["proposal"]["text"]} if asked else {}))
    db.audit("case.status", {"from": case["status"], "to": to, "reason": reason, **asked},
             case_id=case_id, actor_type=actor_type, actor_id=actor_id)
    if event:
        db.add_message(case_id, "event", f"Status: {case['status']} -> {to}. {event}", author_id="system")
    return True


def _record_merge(d: dict, user_id: str, comment: str) -> None:
    """The files are in production. From here on the case is 'deployed' until the live check has an answer."""
    if db.execute_count("UPDATE pull_requests SET status='merged', reviewer_id=?, review_comment=?, updated_at=?, live_check=? "
                        "WHERE id=? AND status!='merged'",
                        (user_id, comment, db.now(), {"status": "pending", "tries": 0, "at": db.now()}, d["pr_id"])):
        db.audit("deploy.merged", {"pr": d["pr_id"], "files": [f["path"] for f in d["files"]]}, case_id=d["case_id"],
                 actor_type="user", actor_id=user_id)
        _move_now(d["case_id"], "deployed", f"PR-{d['pr_id']} was merged and deployed", actor_type="user", actor_id=user_id)


def record_rejection(pr_id: int, user: dict, comment: str) -> None:
    pr = db.q1("SELECT * FROM pull_requests WHERE id=?", (pr_id,))
    if not pr or not db.execute_count("UPDATE pull_requests SET status='rejected', reviewer_id=?, review_comment=?, updated_at=? "
                                      "WHERE id=? AND status='open'", (user["id"], comment, db.now(), pr_id)):
        return
    _move(pr["case_id"], "fixing", f"PR-{pr_id} was rejected", actor_type="user", actor_id=user["id"], only_from=("awaiting_review",))


# ------------------------------------------------------------------ deploying, all or nothing

def unfinished(case_id: int | None = None) -> dict | None:
    """The approved deployment that has not reached a complete version yet, if any. There is never more than one."""
    return db.q1(f"SELECT * FROM deployments WHERE state IN {UNFINISHED} AND case_id=COALESCE(?, case_id) ORDER BY id", (case_id,))


def production_busy() -> str | None:
    """Why no repair may be prepared or deployed at this moment. Names no case: this text is shown on other cases too."""
    d = unfinished()
    if not d:
        return None
    if d["state"] == "copying":
        return "A repair is being deployed at this moment. Try again in a minute."
    return ("Production needs recovery first: the deployment of a repair was cut off, and an engineer has to put the files right. "
            "Until then no other repair can be prepared or deployed.")


def recovery_view(pr_id: int) -> dict | None:
    """For the page and the report of the case: a deployment that waits for an engineer, without the file contents."""
    return db.q1("SELECT detail, updated_at AS at FROM deployments WHERE pr_id=? AND state='recovery_required'", (pr_id,))


def begin(ap: dict, pr: dict, attempt: dict) -> int:
    """Save the plan. Belongs into the transaction that records the approval: there is no approval without its plan."""
    return db.insert("deployments", {"case_id": pr["case_id"], "pr_id": pr["id"], "approval_id": ap["id"], "state": "copying",
                                     "files": sandbox.plan_deployment(Path(attempt["workspace"]), attempt["changed_files"]),
                                     "created_at": db.now(), "updated_at": db.now()})


def install(deployment_id: int, attempt: dict) -> str | None:
    """Copy the files and record the result in one transaction. Returns None, or why the repair is not deployed."""
    with db.tx():
        d = db.q1("SELECT * FROM deployments WHERE id=? AND state='copying'", (deployment_id,))
        if not d:
            return "the approval was given back by a recovery that ran at the same moment. Approve it again"
        try:
            sandbox.merge_to_prod(Path(attempt["workspace"]), attempt["changed_files"])
        except Exception as e:
            return _settle(d, str(e) or type(e).__name__)
        _finish(d, "deployed")
        ap = _approval(d)
        _record_merge(d, ap["decided_by"], ap["comment"] or "")
    return None


def _approval(d: dict) -> dict:
    return db.q1("SELECT * FROM approvals WHERE id=?", (d["approval_id"],))


def _finish(d: dict, state: str) -> None:
    """The contents are only needed while the deployment is open."""
    db.update("deployments", "id", d["id"], {"state": state, "detail": "", "updated_at": db.now(), "files": [{"path": f["path"]} for f in d["files"]]})
    if d["state"] == "recovery_required":
        db.update_case(d["case_id"], needs_human=0)


def _settle(d: dict, why: str, by: dict | None = None) -> str | None:
    """A deployment did not end normally: bring production back to one complete version, as far as that can be proven, and
    record which one it is. Runs in the caller's transaction. Returns None when the new version is complete, otherwise
    what happened. `by`: an engineer who looked at production themselves."""
    ref, ap, problem = f"PR-{d['pr_id']}", _approval(d), ""
    found = state = sandbox.deployment_state(d["files"])
    if state in ("before", "mixed"):  # with 'before' there can still be a half-written copy next to a file
        try:
            sandbox.undo_deployment(d["files"])
        except OSError as e:
            problem = str(e)
        state = sandbox.deployment_state(d["files"])
    if state == "after":
        _finish(d, "deployed")
        _record_merge(d, ap["decided_by"], ap["comment"] or "")
        return None
    if state == "before" and not problem:
        _give_back(d, why, f"{ref} could not be deployed: {why.rstrip('.')}. {'The files that had arrived were put back. ' if found == 'mixed' else ''}"
                           f"Production is unchanged (every file of the repair was compared) and AP-{ap['id']} is still waiting: it can be approved again.")
        return f"the approval is still pending: {why}"
    versions = {f["path"]: sandbox.file_version(f) for f in d["files"]}
    if by and not problem and not {"after", "unreadable"} & set(versions.values()):
        _give_back(d, why, f"{by['name']} checked production: no file of {ref} is installed. AP-{ap['id']} is waiting again. It can only be approved "
                           f"if production still has the code it was prepared for.", by)
        return f"the approval is still pending: {why}"
    words = {"after": "new version", "before": "version from before", "other": "neither version", "unreadable": "cannot be read"}
    detail = "; ".join(f"{path}: {words[v]}" for path, v in versions.items()) or "the prepared files no longer exist, so there is nothing to compare with"
    detail += f". {problem[0].upper()}{problem[1:]}" if problem else ""
    if (d["state"], d["detail"]) != ("recovery_required", detail):
        db.update("deployments", "id", d["id"], {"state": "recovery_required", "error": why, "detail": detail, "updated_at": db.now()})
    if d["state"] != "recovery_required":  # say it once, not every minute
        db.update_case(d["case_id"], needs_human=1)
        db.audit("deploy.recovery_required", {"pr": d["pr_id"], "error": why[:300], "files": versions}, case_id=d["case_id"], ok=False)
        db.add_message(d["case_id"], "event", f"The deployment of {ref} was cut off and production may be only partly updated. The platform could not "
                                              f"safely put it right by itself, so an engineer has to. Until then no other repair can be deployed.", author_id="system")
        db.notify("role:engineer", f"Case #{d['case_id']}: production needs recovery after the deployment of {ref} was cut off. {detail}. "
                                   f"Look at the Fix tab.", d["case_id"])
    return f"production needs recovery by an engineer: {why}"


def _give_back(d: dict, why: str, event: str, by: dict | None = None) -> None:
    """The repair is not in production: nothing was decided after all, and the engineer can approve again."""
    _finish(d, "undone")
    db.update("approvals", "id", d["approval_id"], {"status": "pending", "decided_by": None, "comment": None, "decided_at": None})
    db.audit("deploy.failed", {"pr": d["pr_id"], "error": why[:300]}, case_id=d["case_id"], ok=False,
             actor_type="user" if by else "system", actor_id=by["id"] if by else None)
    db.add_message(d["case_id"], "event", event, author_id=by["id"] if by else "system")


def recover(by: dict | None = None, now: datetime | None = None) -> int:
    """Finish the deployment that a stopped process left behind. Runs when the platform starts, in the background worker,
    and when an engineer asks for it after putting files right by hand. Can be repeated. Returns how many are settled."""
    _adopt_older_merges(now)
    settled = 0
    for row in db.q(f"SELECT id FROM deployments WHERE state IN {UNFINISHED}"):
        with db.tx():
            d = db.q1(f"SELECT * FROM deployments WHERE id=? AND state IN {UNFINISHED}", (row["id"],))
            if not d:
                continue
            ref = f"PR-{d['pr_id']}"
            if _settle(d, d["error"] or "the platform stopped while the files were being copied", by) is None:
                db.add_message(d["case_id"], "event", f"{ref} is deployed. The platform stopped before it could record that.", author_id="system")
            elif not unfinished():
                db.notify("role:engineer", f"Case #{d['case_id']}: {ref} was not deployed, because the deployment was cut off. It is waiting for "
                                           f"approval again.", d["case_id"])
            settled += not unfinished()
    return settled


def _adopt_older_merges(now: datetime | None) -> None:
    """An approval that was cut off in an older version, which saved no plan. A file that already has the new content gets
    no 'before', because nobody wrote down what it replaced: such a mix is never undone by guessing."""
    for ap in db.q("SELECT * FROM approvals WHERE kind='pr_merge' AND status='approved'"):
        pr = db.q1("SELECT * FROM pull_requests WHERE id=? AND status='open'", (int((ap["subject_ref"] or "PR-0").split("-")[1]),))
        if not pr or _age(ap["decided_at"], now) < INTERRUPTED_MERGE_S:
            continue
        attempt = db.q1("SELECT * FROM fix_attempts WHERE id=?", (pr["attempt_id"],))
        with db.tx():
            if unfinished() or _approval({"approval_id": ap["id"]})["status"] != "approved":
                continue
            try:
                files = [{k: v for k, v in f.items() if k != "before" or v != f["after"]}
                         for f in sandbox.plan_deployment(Path(attempt["workspace"]), attempt["changed_files"])]
            except (OSError, ValueError):
                files = []
            db.insert("deployments", {"case_id": pr["case_id"], "pr_id": pr["id"], "approval_id": ap["id"], "state": "copying", "files": files,
                                      "created_at": db.now(), "updated_at": db.now()})


RESET = "the sample service was reset"
AFTER_RESET = ("deployed", "awaiting_validation")   # a case that waits for the live check or the requester's confirmation of a repair


def reset_production(user: dict) -> None:
    """A fresh copy of the sample service is one complete version again, so a deployment that was cut off ends here.

    Every repair that was deployed is gone from production with it. Its request becomes 'reverted' (the merge, the live check
    and any confirmation stay recorded), so nothing calls it deployed any more. A case that was waiting for its live check or
    for the requester's confirmation goes back to work: its confirmation request no longer exists, so a page or a message that
    still answers it is refused (409), and only a new answer can be confirmed. All of this happens in the transaction of the
    reset, so no deployment, check or confirmation can come in between."""
    with db.tx():  # nobody deploys, checks or confirms meanwhile
        sandbox.ensure_prod(reset=True)
        if d := unfinished():
            _give_back(d, RESET, f"{user['name']} reset the sample service, so PR-{d['pr_id']} is not installed. "
                                 f"AP-{d['approval_id']} is waiting again. It can only be approved if production has the "
                                 f"code it was prepared for.", user)
        _revert_deployed(user)


def _revert_deployed(user: dict) -> None:
    """For reset_production, inside its transaction."""
    removed: dict[int, list[int]] = {}
    for pr in db.q("SELECT * FROM pull_requests WHERE status='merged' ORDER BY id"):
        db.update("pull_requests", "id", pr["id"], {"status": "reverted", "updated_at": db.now(),
                                                    "live_check": {**pr["live_check"], "reverted_at": db.now(), "reverted_by": user["id"]}})
        db.audit("deploy.reverted", {"pr": pr["id"], "why": RESET, "live_check": pr["live_check"].get("status")},
                 case_id=pr["case_id"], actor_type="user", actor_id=user["id"])
        removed.setdefault(pr["case_id"], []).append(pr["id"])
    for case_id, prs in removed.items():
        refs = " and ".join(f"PR-{p}" for p in prs)
        said = f"{user['name']} reset the sample service, so {refs} {'is' if len(prs) == 1 else 'are'} no longer installed."
        if _move_now(case_id, "fixing", f"{RESET}: {refs} removed from production", actor_type="user", actor_id=user["id"],
                     only_from=AFTER_RESET, event=said + " The earlier confirmation request is withdrawn; a repair has to be deployed again."):
            db.update_case(case_id, needs_human=1)
            db.notify("role:engineer", f"Case #{case_id}: {said} The case is back in work.", case_id)
        elif (status := db.get_case(case_id)["status"]) not in TERMINAL:
            db.add_message(case_id, "event", said, author_id=user["id"])
        elif status in ("resolved", "closed"):
            # the case keeps its result as history (the confirmation stays recorded), and the reader learns what holds today
            db.add_message(case_id, "event", f"{said} This case stays {status} as a record of what happened; the live service does not "
                                             f"have this repair now, so the problem may be back.", author_id=user["id"])


# ------------------------------------------------------------------ the live check

def _measure(pr: dict) -> dict:
    """The contract check of the repair, run against production itself. {status, summary}."""
    if why := production_busy():  # production may have parts of two versions: no result would mean anything
        raise sandbox.PreviewError(why)
    v = db.q1("SELECT * FROM verifications WHERE attempt_id=? ORDER BY id DESC", (pr["attempt_id"],))
    found = v and verification.verifier_for((v["complaint"] or {}).get("path", ""))
    if not found:  # only possible for repairs merged by a version that did not verify outcomes yet
        return {"status": "unsupported", "summary": "The platform has no automatic check for this result, so a person has to compare it."}
    res = found[1](sandbox.ensure_prod())
    passes = (res.get("coverage") or {}).get("passes") or []
    if len(passes) < 2:
        return {"status": res["status"], "summary": res["summary"]}
    live, changed = passes[0], passes[1]
    return {"status": res["status"], "summary": (
        f"{live['days_ok']} of {live['days_total']} days and {live['combos_ok']} of {live['combos_total']} day and portfolio "
        f"combinations match the finance ledger. With changed test data, {changed['days_ok']} of {changed['days_total']} days are right.")}


def check_live(case_id: int, actor_type: str = "system", actor_id: str = "platform") -> dict | None:
    """Check the deployed repair on production, record the answer, and move the case on when it passed. Returns the
    recorded check ('running' when another check is already at it), or None when nothing was deployed."""
    pr = merged_repair(case_id)
    if not pr:
        return None
    token = uuid.uuid4().hex
    with db.tx():  # one check at a time; one that died with its process is taken over
        before = db.q1("SELECT live_check FROM pull_requests WHERE id=?", (pr["id"],))["live_check"]
        if before.get("status") in ("passed", "unsupported") or (before.get("status") == "running" and _age(before.get("at")) < RUN_EXPIRES_S):
            return before
        tries = before.get("tries", 0) + 1
        db.update("pull_requests", "id", pr["id"], {"live_check": {**before, "status": "running", "tries": tries, "at": db.now(), "token": token}})
    if not _open_repair(case_id):
        _move(case_id, "deployed", f"PR-{pr['id']} is deployed", only_from=("awaiting_review",))
    try:
        result = _measure(pr)
    except Exception as e:  # whatever went wrong, the case needs an honest state and another try
        if not isinstance(e, (verification.VerificationError, sandbox.PreviewError, OSError)):
            log.exception("live check of PR-%s failed unexpectedly", pr["id"])
        result = {"status": "error", "summary": f"The check could not run: {str(e)[:300] or type(e).__name__}"}
    passed, ref = result["status"] == "passed", f"PR-{pr['id']}"
    needs_engineer = result["status"] in ("failed", "unsupported") or (result["status"] == "error" and tries >= AUTO_TRIES)
    record = {**result, "tries": tries, "at": db.now(), "by": actor_id, "flagged": needs_engineer}
    said = {"passed": f"Live check after deploying {ref}: passed. {result['summary']}",
            "failed": f"Live check after deploying {ref}: FAILED. {result['summary']} The case is not ready to be confirmed.",
            "unsupported": f"Live check after deploying {ref}: not possible. {result['summary']}",
            "error": f"Live check after deploying {ref}: no result yet. {result['summary']}"
                     + (" An engineer has to look at it." if needs_engineer else " It will be tried again."),
            }[result["status"]]
    with db.tx():
        if not db.execute_count("UPDATE pull_requests SET live_check=? WHERE id=? AND json_extract(live_check, '$.token')=?",
                                (record, pr["id"], token)):
            return db.q1("SELECT live_check FROM pull_requests WHERE id=?", (pr["id"],))["live_check"]  # taken over meanwhile
        db.audit("deploy.checked", {"pr": pr["id"], "status": result["status"], "try": tries, "summary": result["summary"]},
                 case_id=case_id, actor_type=actor_type, actor_id=actor_id, ok=passed)
        db.add_message(case_id, "event", said, author_id="system" if actor_type != "user" else actor_id)
        if needs_engineer and db.get_case(case_id)["status"] not in TERMINAL:
            db.update_case(case_id, needs_human=1)
            db.notify("role:engineer", f"Case #{case_id}: the live check of {ref} {'failed' if result['status'] == 'failed' else 'has no result'}. "
                                       f"Look at the Fix tab.", case_id)
        elif passed and before.get("flagged"):
            db.update_case(case_id, needs_human=0)
    if passed:
        advance(case_id, after_check=True)
    return record


def overtaken(case_id: int, pr_id: int) -> bool:
    """Since this repair was deployed: did the requester reopen the case, or did work on another repair start?"""
    return _since_merge(case_id, pr_id, "case.reopened", "tool.propose_fix")


def advance(case_id: int, after_check: bool = False) -> bool:
    """Ask the requester to confirm, once the deployed repair passed its live check and nothing else is open. Called
    after the check and whenever something that was in the way is done."""
    case, pr = db.get_case(case_id), merged_repair(case_id)
    if not pr or pr["live_check"].get("status") != "passed" or blockers(case_id):
        return False
    if case["status"] != "deployed" and (not after_check or case["status"] == "reopened" or overtaken(case_id, pr["id"])):
        return False  # the agent or a person moved the case somewhere else on purpose
    if not _move(case_id, "awaiting_validation", f"PR-{pr['id']} is live and passed the live check",
                 event="The repair is live and passed the platform's check. The requester decides whether the problem is solved."):
        return False
    db.notify(case["requester_id"], f"The repair for case #{case_id} is live. Please check it and confirm that your problem is solved.", case_id)
    return True


def not_ready(case_id: int, answered: bool = False, check: bool = True) -> str | None:
    """Why the requester cannot be asked to confirm yet, or None. Runs a missing live check now (`check`): this is the agent's
    way to try again. Cases without a repair are not affected. `answered`: see blockers()."""
    if pr := _open_repair(case_id):
        return f"PR-{pr['id']} has not been merged, so nothing has been delivered yet"
    if (missing := undelivered(case_id)) and not answered and not other_answer(case_id):
        return missing
    pr = merged_repair(case_id)
    if not pr:
        return None
    live = pr["live_check"]
    if check and live.get("status") not in ("passed", "unsupported"):
        live = check_live(case_id)
    if live.get("status") not in ("passed", "unsupported"):
        return f"the live check of PR-{pr['id']} has not passed: {live.get('summary') or 'it is still running'}"
    waiting = blockers(case_id, answered)
    return "; ".join(waiting) if waiting else None


# ------------------------------------------------------------------ catching up

def resume(advance_s: float = 0.0) -> list[dict]:
    """For the background worker: finish what a stopped process, a failed check or an open blocker left behind. Also picks up
    cases from older versions that were merged but still say "awaiting review". Returns one row per case it worked on."""
    now, out = datetime.now(timezone.utc) + timedelta(seconds=advance_s), []
    out += [{"status": "merge_recovered"}] * recover(now=now)
    if unfinished():  # production has parts of two versions, so there is nothing to measure
        return out
    for case in db.q("SELECT id, status FROM cases WHERE status IN ('deployed', 'awaiting_review') ORDER BY id"):
        pr = merged_repair(case["id"])
        if not pr or _open_repair(case["id"]):
            continue
        live = pr["live_check"]
        status, age = live.get("status"), _age(live.get("at"), now)
        due = (not status or (status == "running" and age >= RUN_EXPIRES_S) or (status == "pending" and age >= AUTO_RETRY_S)
               or (status == "error" and live.get("tries", 0) < AUTO_TRIES and age >= AUTO_RETRY_S))
        if due:
            out.append({"case_id": case["id"], **(check_live(case["id"]) or {})})
        elif status == "passed" and advance(case["id"]):
            out.append({"case_id": case["id"], "status": "passed"})
    return out
