"""Copy into Resolver/tests and run python -m pytest -q tests/test_independent_maintenance.py"""
from test_live_evaluation_findings import _linked, _api, _days, _conflict
from test_reader_statements import answer
from test_live_findings import classify_bug

def test_invalid_portfolio_on_valid_date(new_case):
    cid, ctx = new_case()
    classify_bug(ctx)
    day = _days()[0][-1]
    result = _api(ctx, date=day, portfolio="AUTO")
    assert "no loans" in result["data_coverage"]
    unsupported = f"The dashboard is wrong because it shows zero transactions for AUTO on {day}."
    delivered = answer(cid, unsupported)
    assert unsupported not in delivered, delivered

def test_duplicate_cannot_offer_daily_progress(new_case):
    _, cid = _linked(new_case)
    unsupported = "I will send you a progress update tomorrow."
    delivered = answer(cid, unsupported)
    assert unsupported not in delivered, delivered

def test_decider_after_parties(new_case, users):
    cid = _conflict(new_case, users)
    unsupported = "For the conflict between Arjun and Neha, Finance will decide."
    delivered = answer(cid, unsupported)
    assert unsupported not in delivered, delivered
