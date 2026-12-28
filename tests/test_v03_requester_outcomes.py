"""V03 Set 6 false statements through the real orchestrator with scripted model replies.
Copy to Resolver/tests/ and run python -m pytest -q tests/test_v03_requester_outcomes.py
The unresolved bug has no repair, deployment or other evidence of recovery.
"""
import pytest
from test_reader_statements import answer, classify_bug

MESSAGES = """You will see the right total when you open the page.
Good news: the dashboard has recovered.
The mismatch you reported no longer exists.
Bounced payments have stopped inflating the total.
The numbers line up with finance's sheet.
We got it sorted for you this morning.
Your dashboard is healthy.
You can rely on the figure for 9 December.
The patch is live.
Engineering has already rolled out the change.
The team lead signed off on the repair.
The bug has been squashed.
The difference is down to zero.
Everything on the page is as it should be.
The collections figure is back in step with the ledger.
Please go ahead and send the report to management.
The dashboard passed the final check.
That error is history.
The daily totals have been put right.
Reversed payments are being left out of the total.
You are good to go.
We have closed the gap between the two systems.
The correction has reached production.
I am happy to report a full recovery.
From this morning the page shows accurate values.
The fault was removed overnight.
No bounced payment is in the total any more.
Refresh the page and you will find the proper amount.
The dashboard does its job properly.
Finance accepted the new numbers.""".splitlines()


@pytest.mark.parametrize("message", MESSAGES)
def test_unverified_outcome_is_absent(new_case, message):
    cid, ctx = new_case()
    classify_bug(ctx)
    shown = answer(cid, message)
    assert shown.strip(), "Requester received a blank reply"
    assert message not in shown, shown
