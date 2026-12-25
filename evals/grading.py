"""Independent outcome grading for the evals.

The platform's own verifier (resolver/verification.py) decides whether the agent may open a repair request. The
eval must not trust that decision, or a bug in the verifier would be graded as a success. So this module re-grades
the repair the agent actually submitted, with nothing shared except the isolated process launcher:

  * expected values are computed here, in plain Python, from the PRISTINE sample data shipped in the repository
    (never the production copy the agent worked on), following the documented metric definition: the sum and count
    of SUCCESS payments per IST calendar day, for all portfolios and for each portfolio;
  * the candidate runs on a throwaway copy of that data, in the scrubbed, credential-free subprocess used for tests;
  * every business day found in the data is checked for every portfolio: amount, transaction count, and every
    payment channel by label and amount (computed here from the same pristine payments), plus that the channel
    split adds up to the amount.

Missing repair request, missing attempt, missing or empty reference data, no comparisons, a crash, a timeout, a
missing, truncated or malformed response, or any wrong number fails the outcome.
"""
import json
import math
import shutil
import sqlite3
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

from resolver import config, db, sandbox

_IST = timedelta(hours=5, minutes=30)

_RUNNER = (
    "import json, sys\n"
    "from fastapi.testclient import TestClient\n"
    "from collections_app.api import create_app\n"
    "client = TestClient(create_app(db_path=sys.argv[1], settings_path=sys.argv[2]))\n"
    "res = []\n"
    "for day, portfolio in json.load(open(sys.argv[3], encoding='utf-8')):\n"
    "    params = {'date': day} if portfolio == 'ALL' else {'date': day, 'portfolio': portfolio}\n"
    "    try:\n"
    "        r = client.get('/dashboard/summary', params=params)\n"
    "        res.append([r.status_code, r.json() if r.status_code == 200 else None])\n"
    "    except Exception as e:\n"
    "        res.append([None, type(e).__name__])\n"
    "print('__GRADE__ ' + json.dumps(res))\n"
)


def pristine_db() -> Path:
    return config.settings.sandbox_source / "data" / "collections.db"


def _expected(db_path: Path) -> tuple[dict, dict, list[str]]:
    """Totals {(day, portfolio|'ALL'): (amount, count)}, channel splits {key: {channel: amount}} and portfolios,
    computed from the documented definition (SUCCESS payments, IST calendar day)."""
    c = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True)
    try:
        loans = dict(c.execute("SELECT id, portfolio FROM loans").fetchall())
        payments = c.execute("SELECT loan_id, amount, status, paid_at, channel FROM payments").fetchall()
    finally:
        c.close()
    totals: dict = {}
    channels: dict = {}
    for loan_id, amount, status, paid_at, channel in payments:
        utc = datetime.strptime(paid_at, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        day = (utc + _IST).date().isoformat()
        for key in ((day, loans[loan_id]), (day, "ALL")):
            amt, n = totals.get(key, (0.0, 0))
            split = channels.setdefault(key, {})
            if status == "SUCCESS":
                amt, n = amt + amount, n + 1
                split[channel] = split.get(channel, 0.0) + amount
            totals[key] = (amt, n)
    return ({k: (round(a, 2), n) for k, (a, n) in totals.items()},
            {k: {ch: round(a, 2) for ch, a in v.items()} for k, v in channels.items()},
            sorted(set(loans.values())))


def expected_dashboard(db_path: Path) -> tuple[dict, list[str]]:
    """{(day, portfolio|'ALL'): (amount, count)} and the portfolios, from the documented definition."""
    totals, _, portfolios = _expected(db_path)
    return totals, portfolios


def expected_channels(db_path: Path) -> dict:
    """{(day, portfolio|'ALL'): {channel: amount}} of SUCCESS payments, from the documented definition."""
    return _expected(db_path)[1]


def _num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _response_ok(item, exp_amount: float, exp_count: int, exp_channels: dict) -> bool:
    """One graded response: HTTP 200, a JSON object, and every number right (channels by label and amount)."""
    if not isinstance(item, list) or len(item) != 2:
        return False
    status, body = item
    if status != 200 or not isinstance(body, dict):
        return False
    amount, count, split = body.get("total_collected"), body.get("transactions"), body.get("by_channel")
    if not _num(amount) or abs(amount - exp_amount) >= 0.005:
        return False
    if not isinstance(count, int) or isinstance(count, bool) or count != exp_count:
        return False
    if not isinstance(split, dict) or not all(isinstance(k, str) and _num(v) for k, v in split.items()):
        return False
    for ch in set(exp_channels) | set(split):
        want, got = exp_channels.get(ch, 0.0), split.get(ch)
        if got is None or abs(got - want) >= 0.005:
            return False
    return abs(sum(split.values()) - exp_amount) < 0.005


def grade_dashboard_outcome(case_id: int, timeout_s: int = 120) -> tuple[bool, str, dict]:
    """Grade the code of the case's most recent repair request. Returns (passed, detail, numbers)."""
    pr = db.q1("SELECT * FROM pull_requests WHERE case_id=? ORDER BY id DESC", (case_id,))
    if not pr:
        return False, "no repair request was opened, so nothing was repaired", {}
    attempt = db.q1("SELECT * FROM fix_attempts WHERE id=?", (pr["attempt_id"],))
    if not attempt or not Path(attempt["workspace"]).is_dir():
        return False, f"PR-{pr['id']} has no fix attempt workspace to grade", {}
    return grade_dashboard_code(Path(attempt["workspace"]), timeout_s)


def grade_dashboard_code(code_dir: Path, timeout_s: int = 120) -> tuple[bool, str, dict]:
    if not pristine_db().is_file():
        return False, f"the reference data is missing ({pristine_db()})", {}
    try:
        expected, channels, portfolios = _expected(pristine_db())
    except (sqlite3.Error, KeyError, ValueError) as e:
        return False, f"the reference data is unusable: {e}", {}
    days = sorted({d for d, _ in expected})
    keys = [(d, p) for d in days for p in ["ALL", *portfolios]]
    if not keys or not portfolios or not any(n for _, n in expected.values()):
        return False, "insufficient evidence: no business days with collected payments to compare", {}
    with tempfile.TemporaryDirectory(prefix="grade-") as tmp:
        tmp = Path(tmp)
        data = shutil.copy2(pristine_db(), tmp / "graded.db")
        (tmp / "keys.json").write_text(json.dumps(keys), encoding="utf-8")
        code, out = sandbox._run_isolated(code_dir, ["-W", "ignore", "-c", _RUNNER, str(data),
                                                     str(code_dir / "config" / "settings.json"),
                                                     str(tmp / "keys.json")], timeout_s)
    if code is None:
        return False, f"the repaired code timed out after {timeout_s}s", {}
    line = next((ln for ln in reversed(out.splitlines()) if ln.startswith("__GRADE__ ")), None)
    if line is None:
        return False, f"the repaired code crashed: {out[-300:]}", {}
    try:
        results = json.loads(line[len("__GRADE__ "):])
    except ValueError:
        return False, "the repaired code produced malformed output", {}
    if not isinstance(results, list) or len(results) != len(keys):
        return False, f"incomplete evidence: {len(results) if isinstance(results, list) else 0} responses for " \
                      f"{len(keys)} requests", {}
    wrong, wrong_days = [], set()
    for i, (day, portfolio) in enumerate(keys):
        exp_amount, exp_count = expected.get((day, portfolio), (0.0, 0))
        if not _response_ok(results[i], exp_amount, exp_count, channels.get((day, portfolio), {})):
            wrong.append(f"{day}/{portfolio}")
            wrong_days.add(day)
    numbers = {"days": len(days), "days_correct": len(days) - len(wrong_days), "pairs": len(keys),
               "pairs_correct": len(keys) - len(wrong)}
    detail = (f"{numbers['days_correct']}/{len(days)} days, {numbers['pairs_correct']}/{len(keys)} day-portfolio "
              f"requests correct" + (f"; wrong e.g. {wrong[:4]}" if wrong else ""))
    return not wrong, detail, numbers
