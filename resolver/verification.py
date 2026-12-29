"""Outcome verification: does a candidate repair produce the right numbers, everywhere, from the right reasons?

Green tests only show that a change does what its own tests say. A live run fixed one of two causes, wrote a test
for that cause, passed, and "verified" itself on the one date the other cause does not touch. So a repair request
needs recorded evidence that is tied to:

  * the original problem: the production request that showed it (path + parameters the agent actually called),
  * the exact candidate: a fingerprint of the attempt's files when it was verified,
  * the exact data: a fingerprint of the production data and code it was compared on.

Changing any of the three makes the evidence stale. A health check, an unrelated endpoint, an empty response, an
HTTP error or a sentence in a PR description cannot stand in for it.

How a contract check runs (the dashboard is the one shipped; the registry is open for more):

  1. Copy the production database to a throwaway file (SQLite backup API). The candidate never sees the original.
  2. Run the candidate's own code once, in the isolated subprocess used for tests (scrubbed environment, no
     credentials, bounded time and output), batching every request: every business day found in the data, for all
     portfolios and for each portfolio.
  3. Compare against values computed outside the candidate code:
       pass 1: the finance ledger, the independent record the business trusts (amounts and transaction counts);
       pass 2: a changed fixture (payments moved across the IST midnight boundary, statuses flipped), with expected
               values computed here from the documented contract. The fixture's ledger table is left stale on
               purpose, so code that copies the ledger instead of computing the metric fails.
     Every request is also checked channel by channel (labels and amounts) against the split computed here from
     the same trusted data and rules (the ledger has no channel column), plus the invariant that the channel
     breakdown sums to the total.
  Insufficient evidence never passes: an empty or inconsistent reference, an empty domain, a missing, truncated or
  malformed response, or an unrelated-endpoint baseline that did not answer makes the check an error, not a pass.
  4. Run a few requests to other endpoints on both production code and the candidate: a repair must not change
     unrelated behaviour.

The documented contract (knowledge_base/policies/metric-definitions.md, POL-FIN-METRICS): collected amount for a
business day = sum of SUCCESS payments; the business day is the IST calendar day of the payment.
"""
import hashlib
import json
import math
import random
import sqlite3
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

from resolver import config, knowledge, sandbox

IST = timezone(timedelta(hours=5, minutes=30))
TOLERANCE = 0.005
EXAMPLES = 6

# Runs inside the candidate's workspace (cwd), isolated like a test run: one process answers every request.
_BATCH_SCRIPT = (
    "import json, sys\n"
    "from fastapi.testclient import TestClient\n"
    "from collections_app.api import create_app\n"
    "client = TestClient(create_app(db_path=sys.argv[1], settings_path=sys.argv[2]))\n"
    "out = []\n"
    "for path, params in json.load(open(sys.argv[3], encoding='utf-8')):\n"
    "    try:\n"
    "        r = client.get(path, params=params)\n"
    "        try:\n"
    "            body = r.json()\n"
    "        except ValueError:\n"
    "            body = r.text[:500]\n"
    "        out.append({'status_code': r.status_code, 'body': body})\n"
    "    except Exception as e:\n"
    "        out.append({'status_code': None, 'error': type(e).__name__ + ': ' + str(e)[:300]})\n"
    "print('__BATCH__ ' + json.dumps(out))\n"
)


class VerificationError(Exception):
    """The check itself could not run (the candidate crashed or timed out, or the reference is unusable)."""


# ------------------------------------------------------------------ fingerprints

def _hash_files(root: Path, skip=("data", "logs", "__pycache__", ".pytest_cache")) -> str:
    h = hashlib.sha256()
    for p in sorted(root.rglob("*")):
        if p.is_file() and not set(p.relative_to(root).parts) & set(skip) and p.suffix != ".pyc":
            h.update(p.relative_to(root).as_posix().encode())
            h.update(p.read_bytes())
    return h.hexdigest()[:16]


def candidate_hash(workspace: Path) -> str:
    """Fingerprint of a fix attempt's code and tests (changes if anyone edits the workspace afterwards)."""
    return _hash_files(workspace)


def production_code_hash() -> str:
    return _hash_files(sandbox.ensure_prod())


def snapshot_hash() -> str:
    """Fingerprint of what the candidate is compared on: production data and production code."""
    prod = sandbox.ensure_prod()
    h = hashlib.sha256((prod / "data" / "collections.db").read_bytes())
    h.update(_hash_files(prod).encode())
    return h.hexdigest()[:16]


# ------------------------------------------------------------------ running code

def _snapshot_copy(dest: Path) -> Path:
    src = sqlite3.connect(f"file:{(sandbox.ensure_prod() / 'data' / 'collections.db').as_posix()}?mode=ro", uri=True)
    dst = sqlite3.connect(dest)
    try:
        src.backup(dst)
    finally:
        src.close()
        dst.close()
    return dest


def run_batch(code_dir: Path, db_path: Path, requests: list[tuple[str, dict]],
              timeout_s: int = sandbox.ANSWER_TIMEOUT_S) -> list[dict]:
    """GET every request against the service code in `code_dir`, in one isolated process."""
    req_file = db_path.with_suffix(".requests.json")
    req_file.write_text(json.dumps(requests), encoding="utf-8")
    code, out = sandbox._run_isolated(code_dir, ["-W", "ignore", "-c", _BATCH_SCRIPT, str(db_path),
                                                 str(code_dir / "config" / "settings.json"), str(req_file)], timeout_s)
    if code is None:
        raise VerificationError(f"the code did not answer {len(requests)} requests within {timeout_s}s")
    for line in reversed(out.splitlines()):
        if line.startswith("__BATCH__ "):
            try:
                results = json.loads(line[len("__BATCH__ "):])
            except ValueError as e:
                raise VerificationError(f"the batch output was not valid JSON ({e})") from None
            return check_batch(results, len(requests))
    raise VerificationError(f"the code crashed while serving the requests:\n{knowledge.ending(out, 1200)}")


def check_batch(results, expected: int) -> list[dict]:
    """Every request must have exactly one well-formed result: nothing may be dropped silently."""
    if not isinstance(results, list):
        raise VerificationError("the batch output was not a list of responses")
    if len(results) != expected:
        raise VerificationError(f"incomplete evidence: {len(results)} responses for {expected} requests")
    if not all(isinstance(r, dict) for r in results):
        raise VerificationError("the batch output contained a malformed response")
    return results


# ------------------------------------------------------------------ the dashboard contract

def _ist_day(ts: str) -> str:
    return datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone(IST).date().isoformat()


def _contract(db_path: Path) -> tuple[dict, dict]:
    """POL-FIN-METRICS computed independently of any service code: SUCCESS payments, grouped by IST business day
    and portfolio. Keys: (day, portfolio) and (day, 'ALL'). Returns ({key: (amount, count)}, {key: {channel: amount}})."""
    c = sqlite3.connect(db_path)
    try:
        rows = c.execute("SELECT p.amount, p.paid_at, p.status, l.portfolio, p.channel FROM payments p "
                         "JOIN loans l ON l.id = p.loan_id").fetchall()
    finally:
        c.close()
    totals: dict[tuple[str, str], list] = {}
    channels: dict[tuple[str, str], dict[str, float]] = {}
    for amount, paid_at, status, portfolio, channel in rows:
        if status != "SUCCESS":
            continue
        day = _ist_day(paid_at)
        for key in ((day, portfolio), (day, "ALL")):
            totals.setdefault(key, [0.0, 0])
            totals[key][0] += amount
            totals[key][1] += 1
            split = channels.setdefault(key, {})
            split[channel] = split.get(channel, 0.0) + amount
    return ({k: (round(v[0], 2), v[1]) for k, v in totals.items()},
            {k: {ch: round(a, 2) for ch, a in v.items()} for k, v in channels.items()})


def contract_totals(db_path: Path) -> dict[tuple[str, str], tuple[float, int]]:
    return _contract(db_path)[0]


def contract_channels(db_path: Path) -> dict[tuple[str, str], dict[str, float]]:
    """The expected channel split per (day, portfolio|'ALL'), from the same trusted data and rules."""
    return _contract(db_path)[1]


def ledger_totals(db_path: Path) -> dict[tuple[str, str], tuple[float, int]]:
    c = sqlite3.connect(db_path)
    try:
        rows = c.execute("SELECT business_date, portfolio, settled_amount, txn_count FROM finance_ledger").fetchall()
    finally:
        c.close()
    out: dict[tuple[str, str], list] = {}
    for day, portfolio, amount, count in rows:
        if (not _number(amount) or amount < 0 or not isinstance(count, int) or isinstance(count, bool) or count < 0
                or (amount > TOLERANCE) != (count > 0) or not day or not portfolio):
            raise VerificationError(f"the finance ledger has an inconsistent row for {day}/{portfolio}: "
                                    f"amount {amount!r}, transactions {count!r}")
        for key in ((day, portfolio), (day, "ALL")):
            out.setdefault(key, [0.0, 0])
            out[key][0] += amount
            out[key][1] += count
    return {k: (round(v[0], 2), v[1]) for k, v in out.items()}


def _domain(db_path: Path) -> tuple[list[str], list[str]]:
    """Business days and portfolios, derived from the data (never from a list written into the check)."""
    c = sqlite3.connect(db_path)
    try:
        portfolios = [r[0] for r in c.execute("SELECT DISTINCT portfolio FROM loans ORDER BY portfolio")]
        days = {r[0] for r in c.execute("SELECT DISTINCT business_date FROM finance_ledger")}
        days |= {_ist_day(r[0]) for r in c.execute("SELECT paid_at FROM payments")}
    finally:
        c.close()
    return sorted(days), portfolios


def change_fixture(db_path: Path, seed: int) -> None:
    """Perturb a copy of the data so values memorised from production are wrong here: move payments across the IST
    midnight boundary (they change UTC date but not business day, or the other way round) and flip statuses."""
    rng = random.Random(seed)
    c = sqlite3.connect(db_path)
    try:
        rows = c.execute("SELECT id, paid_at, status FROM payments ORDER BY id").fetchall()
        for pid, paid_at, status in rows:
            r = rng.random()
            if r < 0.15:  # early IST morning: previous UTC date, same business day
                day = datetime.fromisoformat(_ist_day(paid_at))
                local = day.replace(hour=rng.randint(0, 5), minute=rng.randint(0, 28), tzinfo=IST)
                c.execute("UPDATE payments SET paid_at=? WHERE id=?",
                          (local.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), pid))
            elif r < 0.22 and status == "SUCCESS":
                c.execute("UPDATE payments SET status=? WHERE id=?", (rng.choice(["BOUNCED", "REVERSED"]), pid))
            elif r < 0.25 and status != "SUCCESS":
                c.execute("UPDATE payments SET status='SUCCESS' WHERE id=?", (pid,))
        c.commit()  # finance_ledger is deliberately NOT recomputed: see the module docstring
    finally:
        c.close()


def _number(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _compare(results: list[dict], keys: list[tuple[str, str]], expected: dict,
             channels: dict) -> tuple[list[dict], dict]:
    """Compare one response per key. Totals, transaction count and every channel (label and amount) must match;
    a key with no expected payments expects zero and no channels."""
    if len(results) != len(keys):
        raise VerificationError(f"incomplete evidence: {len(results)} responses for {len(keys)} expected requests")
    if not keys:
        raise VerificationError("insufficient evidence: there was nothing to compare")
    mismatches, ok_days, ok_combos, days, combos = [], 0, 0, set(), 0
    for i, (day, portfolio) in enumerate(keys):
        res = results[i]
        exp_amount, exp_count = expected.get((day, portfolio), (0.0, 0))
        exp_channels = channels.get((day, portfolio), {})
        problems = []
        body = res.get("body") if isinstance(res, dict) else None
        if not isinstance(res, dict) or res.get("status_code") != 200 or not isinstance(body, dict):
            problems.append({"field": "response", "expected": "HTTP 200 with a JSON summary",
                             "actual": (res.get("error") if isinstance(res, dict) else None)
                             or f"HTTP {res.get('status_code') if isinstance(res, dict) else 'none'}"})
        else:
            amount, count, split = body.get("total_collected"), body.get("transactions"), body.get("by_channel")
            if not _number(amount) or abs(amount - exp_amount) > TOLERANCE:
                problems.append({"field": "total_collected", "expected": exp_amount, "actual": amount})
            if not isinstance(count, int) or isinstance(count, bool) or count != exp_count:
                problems.append({"field": "transactions", "expected": exp_count, "actual": count})
            if not isinstance(split, dict) or not all(isinstance(k, str) and _number(v) for k, v in split.items()):
                problems.append({"field": "by_channel", "expected": exp_channels, "actual": split})
            else:
                for ch in sorted(set(exp_channels) | set(split)):
                    want, got = exp_channels.get(ch), split.get(ch)
                    if want is None and abs(got) <= TOLERANCE:
                        continue  # a channel reported as zero is not wrong
                    if want is None:
                        problems.append({"field": f"by_channel[{ch}]", "expected": "no such channel", "actual": got})
                    elif got is None:
                        problems.append({"field": f"by_channel[{ch}]", "expected": want, "actual": "missing"})
                    elif abs(got - want) > TOLERANCE:
                        problems.append({"field": f"by_channel[{ch}]", "expected": want, "actual": got})
                if _number(amount) and abs(round(sum(split.values()), 2) - amount) > TOLERANCE:
                    problems.append({"field": "by_channel sum", "expected": amount,
                                     "actual": round(sum(split.values()), 2)})
        if portfolio == "ALL":
            days.add(day)
            ok_days += not problems
        else:
            combos += 1
            ok_combos += not problems
        for p in problems:
            mismatches.append({"date": day, "portfolio": portfolio, **p})
    if not days or not combos:
        raise VerificationError("insufficient evidence: no business day was compared for every portfolio")
    return mismatches, {"days_total": len(days), "days_ok": ok_days, "combos_total": combos, "combos_ok": ok_combos}


def _probe_requests(db_path: Path) -> list[tuple[str, dict]]:
    """Requests to the service's other endpoints, built from the data, to detect unrelated behaviour changes."""
    c = sqlite3.connect(db_path)
    try:
        loans = [r[0] for r in c.execute("SELECT id FROM loans ORDER BY id LIMIT 3")]
        first, last = c.execute("SELECT MIN(business_date), MAX(business_date) FROM finance_ledger").fetchone()
    finally:
        c.close()
    probes: list[tuple[str, dict]] = [("/health", {})]
    for loan in loans:
        for at in ("2026-12-01T05:00:00Z", "2026-12-01T14:00:00Z"):
            probes.append(("/dialer/can_call", {"loan_id": loan, "at": at}))
    probes.append(("/reports/export", {"start": first or "2026-12-01", "end": last or "2026-12-01", "role": "manager"}))
    probes.append(("/reports/export", {"start": first or "2026-12-01", "end": last or "2026-12-01", "role": "ops_executive"}))
    return probes


def _references(db_path: Path) -> tuple[dict, dict, dict, list[str], list[str]]:
    """Load and sanity-check everything the candidate will be judged against. Raises VerificationError when the
    evidence would be insufficient: no reference, no payments, an empty domain, or references that disagree."""
    try:
        c = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True)
        try:
            n_payments = c.execute("SELECT COUNT(*) FROM payments").fetchone()[0]
            n_ledger = c.execute("SELECT COUNT(*) FROM finance_ledger").fetchone()[0]
        finally:
            c.close()
        if not n_payments:
            raise VerificationError("insufficient evidence: there are no payment records to verify against")
        if not n_ledger:
            raise VerificationError("insufficient evidence: the finance ledger (the reference) is empty")
        reference = ledger_totals(db_path)
        contract, channels = _contract(db_path)
        days, portfolios = _domain(db_path)
    except sqlite3.Error as e:
        raise VerificationError(f"the reference data is unavailable: {e}") from None
    if not days or not portfolios:
        raise VerificationError("insufficient evidence: no business days or portfolios found in the data")
    # the independent record and the documented contract must agree (amounts AND counts) before either can judge code
    disagree = [k for k in set(reference) | set(contract)
                if abs(reference.get(k, (0, 0))[0] - contract.get(k, (0, 0))[0]) > TOLERANCE
                or reference.get(k, (0, 0))[1] != contract.get(k, (0, 0))[1]]
    if disagree:
        raise VerificationError(f"the finance ledger disagrees with the documented metric definition on "
                                f"{len(disagree)} day/portfolio pairs; the reference cannot be trusted")
    return reference, contract, channels, days, portfolios


def _changed_probes(probes: list, candidate: list[dict], baseline: list[dict]) -> list[dict]:
    """Unrelated endpoints must answer exactly as production does. A baseline that did not answer is missing
    evidence, not a match."""
    if not (len(candidate) == len(baseline) == len(probes)) or not probes:
        raise VerificationError(f"incomplete evidence for unrelated endpoints: {len(probes)} checks, "
                                f"{len(candidate)} candidate and {len(baseline)} production answers")
    changed = []
    for i, (path, params) in enumerate(probes):
        base = baseline[i]
        request = f"{path}?{'&'.join(f'{k}={v}' for k, v in params.items())}"
        if base.get("status_code") is None:
            raise VerificationError(f"the unrelated-endpoint check {request} failed on production code too "
                                    f"({base.get('error', 'no answer')}), so it proves nothing")
        if candidate[i] != base:
            changed.append({"request": request})
    return changed


def verify_dashboard(workspace: Path, seed: int = 7) -> dict:
    """Contract check for GET /dashboard/summary. See the module docstring."""
    prod = sandbox.ensure_prod()
    with tempfile.TemporaryDirectory(prefix="verify-", dir=workspace.parent) as tmp:
        tmp = Path(tmp)
        snap = _snapshot_copy(tmp / "snapshot.db")
        reference, _, channels, days, portfolios = _references(snap)
        keys = [(d, p) for d in days for p in ["ALL", *portfolios]]
        requests = [("/dashboard/summary", {"date": d, **({} if p == "ALL" else {"portfolio": p})}) for d, p in keys]
        probes = _probe_requests(snap)
        results = run_batch(workspace, snap, requests + probes)
        mismatches, cov1 = _compare(results[:len(requests)], keys, reference, channels)
        changed = _changed_probes(probes, results[len(requests):], run_batch(prod, snap, probes))

        fixture = _snapshot_copy(tmp / "fixture.db")
        change_fixture(fixture, seed)
        try:
            expected2, channels2 = _contract(fixture)
            days2, _ = _domain(fixture)
        except sqlite3.Error as e:
            raise VerificationError(f"the changed fixture could not be read: {e}") from None
        keys2 = [(d, p) for d in days2 for p in ["ALL", *portfolios]]
        requests2 = [("/dashboard/summary", {"date": d, **({} if p == "ALL" else {"portfolio": p})}) for d, p in keys2]
        mismatches2, cov2 = _compare(run_batch(workspace, fixture, requests2), keys2, expected2, channels2)

    passed = not mismatches and not mismatches2 and not changed
    coverage = {
        "passes": [
            {"name": "production snapshot vs finance ledger", **cov1, "mismatches": len(mismatches)},
            {"name": "changed fixture vs documented contract", **cov2, "mismatches": len(mismatches2)},
        ],
        "checks": ["total collected", "transaction count", "every payment channel by name and amount",
                   "channels add up to the total", "unrelated endpoints unchanged"],
        "unrelated_requests": len(probes), "unrelated_changed": len(changed),
    }
    examples = (mismatches[:EXAMPLES] + [{**m, "pass": "changed fixture"} for m in mismatches2[:2]]
                + changed[:2])[:EXAMPLES + 2]
    summary = (f"Production: {cov1['days_ok']}/{cov1['days_total']} days and {cov1['combos_ok']}/{cov1['combos_total']} "
               f"day-portfolio pairs match the finance ledger. Changed fixture: {cov2['days_ok']}/{cov2['days_total']} "
               f"days, {cov2['combos_ok']}/{cov2['combos_total']} pairs match the contract. Unrelated endpoints changed: "
               f"{len(changed)}/{len(probes)}.")
    return {"status": "passed" if passed else "failed", "coverage": coverage, "mismatches": examples,
            "mismatch_count": len(mismatches) + len(mismatches2) + len(changed), "summary": summary,
            "mismatch_dates": sorted({m["date"] for m in mismatches})}


def _profile_dashboard() -> str:
    """How the UNCHANGED service differs from the reference, on every day and portfolio: fields, directions, days.
    Shown before any repair, so a cause that explains one example is not mistaken for the whole problem."""
    with tempfile.TemporaryDirectory(prefix="profile-") as tmp:
        snap = _snapshot_copy(Path(tmp) / "snapshot.db")
        reference, _, channels, days, portfolios = _references(snap)
        keys = [(d, p) for d in days for p in ["ALL", *portfolios]]
        requests = [("/dashboard/summary", {"date": d, **({} if p == "ALL" else {"portfolio": p})}) for d, p in keys]
        mismatches, cov = _compare(run_batch(sandbox.ensure_prod(), snap, requests), keys, reference, channels)
    if not mismatches:
        return (f"Compared with the finance ledger on all {cov['days_total']} business days and every portfolio: "
                f"no differences.")
    lines = [f"Compared with the finance ledger on all {cov['days_total']} business days ({days[0]} to {days[-1]}):"]
    for scope, rows in (("all portfolios together", [m for m in mismatches if m["portfolio"] == "ALL"]),
                        ("filtered to one portfolio", [m for m in mismatches if m["portfolio"] != "ALL"])):
        fields: dict[str, list] = {}
        for m in rows:
            fields.setdefault("by_channel" if m["field"].startswith("by_channel") else m["field"], []).append(m)
        if not fields:
            lines.append(f"- {scope}: no differences")
        for field, ms in fields.items():
            nums = [(m["actual"], m["expected"]) for m in ms if _number(m["actual"]) and _number(m["expected"])]
            low, high = sum(a < e for a, e in nums), sum(a > e for a, e in nums)
            wrong = {m["date"] for m in ms}
            right = [d for d in days if d not in wrong]
            ex = next((m for m in ms if _number(m["expected"])), ms[0])
            lines.append(f"- {scope}, {field}: wrong on {len(wrong)} of {len(days)} days (too low {low} times, too high "
                         f"{high} times), e.g. {ex['date']}{'' if ex['portfolio'] == 'ALL' else ' ' + ex['portfolio']}: "
                         f"service {ex['actual']}, reference {ex['expected']}"
                         + (f"; right on {', '.join(right[:4])}" if right and len(right) <= 12 else ""))
    lines.append("A cause that explains only some of these fields, days or directions is not the whole problem.")
    return "\n".join(lines)


VERIFIERS = {
    "/dashboard/summary": ("dashboard_vs_ledger", verify_dashboard),
}
PROFILES = {"/dashboard/summary": _profile_dashboard}
_profile_cache: dict[tuple[str, str], str] = {}


def profile(path: str) -> str | None:
    """How production differs from the independent reference for this endpoint, or None when the platform has no
    reference for it (or the reference is unusable). Cached per version of the production data and code."""
    path = path.split("?", 1)[0].rstrip("/") or "/"
    if path not in PROFILES:
        return None
    key = (path, snapshot_hash())
    if key not in _profile_cache:
        try:
            _profile_cache[key] = PROFILES[path]()
        except (VerificationError, sandbox.PreviewError, OSError):
            return None
    return _profile_cache[key]


_coverage_cache: dict[str, tuple[list[str], list[str]]] = {}


def data_coverage() -> tuple[list[str], list[str]]:
    """The business days and portfolios that production has records for (payments or the finance ledger).
    A live run asked the dashboard about a day after the data ends, got zeros and reported them as a fault."""
    key = snapshot_hash()
    if key not in _coverage_cache:
        _coverage_cache[key] = _domain(sandbox.ensure_prod() / "data" / "collections.db")
    return _coverage_cache[key]


def verifier_for(path: str):
    return VERIFIERS.get(path.split("?", 1)[0].rstrip("/") or "/")


def reconciliation_logs(dates: list[str], limit: int = 4) -> list[str]:
    """The service's own nightly reconciliation lines for some of the dates that still differ."""
    log = sandbox.ensure_prod() / "logs" / "app.log"
    if not log.exists():
        return []
    wanted = [f"business_date={d}" for d in dates[:limit]]
    return [ln for ln in sandbox.text_lines(log.read_text(encoding="utf-8"))
            if "reconciliation" in ln and any(w in ln for w in wanted)][:limit]


