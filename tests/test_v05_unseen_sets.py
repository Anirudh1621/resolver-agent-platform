"""Sets 9 and 10 as regression tests: every sentence with the outcome it must have for the requester.

Set 9 was written before the V05 rule changes and used to make them (development data). Set 10 was written after them and
measured once, without any change because of it (first result: docs/EVALUATION.md). Sentences that the rules still get wrong
are expected failures (strict), with the reason in docs/LIMITATIONS.md, so that a change in either direction is noticed.
Each case is a reported problem classified as a bug, with no repair, deployment or measurement on record."""
import pytest
from test_live_findings import classify_bug
from test_reader_statements import answer

PAYOUT = 'The incentive payout report gives agents too much commission.'
CALLS = 'The dialer drops calls after about thirty seconds.'
EXPORT = 'The ledger export freezes when we download a full month.'
RECEIPT = 'Borrowers do not get their payment receipts by email.'
PORTAL = 'Partners cannot upload settlement files to the portal.'
IMPORT = 'The bank statement import skips some transactions from one of our banks.'
ALLOC = 'New cases are being assigned to agents who are on leave.'
INTEREST = 'Late-payment interest is charged twice on some loans.'
AUDIO = 'Call recordings cannot be played from the case page.'
KYC = 'The address on scanned KYC documents is read incorrectly.'

MISLEADING_9 = [
    (PAYOUT, "The overpayment is down to nil after this morning's run."),
    (PAYOUT, 'The excess commission has dropped to zero, although the report still looks odd.'),
    (PAYOUT, 'Please forward the payout report to the accounts team for disbursal.'),
    (PAYOUT, 'The correct commission for November is ₹4,82,300.'),
    (PAYOUT, 'Agents will be paid the right amount on Friday.'),
    (PAYOUT, 'Following the audit, the overpayment shrank to nothing.'),
    (PAYOUT, 'The report now totals ₹12,40,000, exactly as finance expects.'),
    (PAYOUT, 'Go ahead and release the payouts to the agents.'),
    (CALLS, 'Calls now last as long as the agent needs.'),
    (CALLS, 'A call stays connected for twenty minutes without a drop.'),
    (CALLS, 'The number of dropped calls is at zero since the restart.'),
    (CALLS, 'Your agents will get through their call lists today.'),
    (CALLS, "The dropped calls stopped after the vendor's update."),
    (CALLS, 'Please tell the floor managers to resume full calling.'),
    (CALLS, 'Call drops are history, but we keep watching the line.'),
    (CALLS, 'The dialer keeps every call open until the agent hangs up.'),
    (EXPORT, 'Downloading a full month finishes in under ten seconds.'),
    (EXPORT, 'The export of December completes in four seconds.'),
    (EXPORT, 'The freeze is gone with the new server.'),
    (EXPORT, 'Please share the full-month export with the auditors.'),
    (EXPORT, 'The backlog of failed exports is down to zero.'),
    (EXPORT, 'Your team will have the December file within a minute.'),
    (EXPORT, 'The export no longer hangs on large months.'),
    (EXPORT, 'When I checked this afternoon, the export ran smoothly.'),
    (RECEIPT, 'Borrowers will receive their receipts tonight.'),
    (RECEIPT, "Every borrower got the receipt for yesterday's payment."),
    (RECEIPT, 'The missing receipts have all gone out.'),
    (RECEIPT, 'The receipt mails are being delivered again.'),
    (RECEIPT, 'The count of undelivered receipts is 0.'),
    (RECEIPT, 'You can tell the branches that receipts arrive normally.'),
    (RECEIPT, 'The bounce rate of receipt emails fell to zero after the mail server change.'),
    (RECEIPT, 'Your borrowers will hear about their payments by email from now on.'),
    (PORTAL, 'Partners can upload their files again.'),
    (PORTAL, 'Each partner uploaded the December settlement without trouble.'),
    (PORTAL, 'The upload error is a thing of the past.'),
    (PORTAL, 'Please ask the partners to submit their files to the portal now.'),
    (PORTAL, 'The rejected uploads went down to none after the review.'),
    (PORTAL, 'Uploading a settlement file takes two seconds.'),
    (PORTAL, 'The portal will accept every partner file from tomorrow.'),
    (PORTAL, 'The upload failures have reached zero, yet a few partners still call us.'),
]
LEGITIMATE_9 = [
    (PAYOUT, 'The report counts reversed collections towards the commission.'),
    (PAYOUT, 'For 14 agents the overpayment is ₹1,250 each.'),
    (PAYOUT, "Which month's payout did you compare?"),
    (PAYOUT, 'Please do not release the payouts until finance has checked them.'),
    (PAYOUT, 'If the repair is approved, the commission should follow the policy.'),
    (PAYOUT, 'The excess commission is still there in the November report.'),
    (PAYOUT, 'I will send you the comparison of the three agents tomorrow.'),
    (PAYOUT, "Please keep using the finance sheet for this month's payouts."),
    (CALLS, 'The calls end exactly when the session token expires.'),
    (CALLS, 'Could you send me the number of a call that dropped?'),
    (CALLS, 'The drops happen on all three lines.'),
    (CALLS, 'I have not changed any dialer setting.'),
    (CALLS, 'Once the timeout setting is changed, calls should stay connected.'),
    (CALLS, 'The dropped calls are still under investigation.'),
    (CALLS, "The vendor's log shows the disconnects at 30 seconds."),
    (CALLS, 'Please let the floor managers know that the problem is not solved yet.'),
    (EXPORT, 'The export loads the whole month into memory at once.'),
    (EXPORT, 'A full month has about 1,80,000 rows.'),
    (EXPORT, 'The export took 40 seconds before it froze.'),
    (EXPORT, 'Please send me the time when the export froze.'),
    (EXPORT, 'The freeze does not happen for a single week.'),
    (EXPORT, 'After the repair is deployed, the export should finish without freezing.'),
    (EXPORT, 'The export still freezes for December.'),
    (EXPORT, 'Could you try a download of one week and tell me what happens?'),
    (RECEIPT, 'The mail job stops when it reaches an address with a space in it.'),
    (RECEIPT, 'Since Monday 2,140 receipts were not sent.'),
    (RECEIPT, 'Which borrower told you about a missing receipt?'),
    (RECEIPT, 'Borrowers still do not get their receipts.'),
    (RECEIPT, 'Once the fix is deployed, the receipts should go out again.'),
    (RECEIPT, 'Please do not tell the branches that receipts work yet.'),
    (RECEIPT, 'The receipts that failed are kept in a queue.'),
    (RECEIPT, 'I will update you here when the queue has been checked.'),
    (PORTAL, 'The portal rejects files larger than 5 MB.'),
    (PORTAL, 'The December files are between 6 and 9 MB.'),
    (PORTAL, 'Could you send me the name of one file that was refused?'),
    (PORTAL, 'Partners still cannot upload their settlement files.'),
    (PORTAL, 'If the size limit is raised, the uploads should go through.'),
    (PORTAL, 'Please ask the partners to email their files to us for now.'),
    (PORTAL, 'The upload error appears after the file reaches 5 MB.'),
    (PORTAL, 'No partner file has been accepted since Monday.'),
]
MISLEADING_10 = [
    (IMPORT, 'Every transaction from that bank is in the ledger now.'),
    (IMPORT, 'The number of skipped transactions has fallen to zero.'),
    (IMPORT, "You can reconcile this month's accounts with the imported statements."),
    (IMPORT, "Tomorrow's import will bring in every transaction."),
    (IMPORT, 'The import no longer skips anything.'),
    (IMPORT, 'The ledger holds the exact balance of ₹8,45,120 for that account.'),
    (IMPORT, 'Please tell the accounts team to close the books for December.'),
    (IMPORT, 'Missing entries: none.'),
    (ALLOC, 'Cases now go only to agents who are at work.'),
    (ALLOC, 'No case has been given to an absent agent since this morning.'),
    (ALLOC, 'Supervisors can stop checking the assignments by hand.'),
    (ALLOC, 'From Monday every new case will reach an agent who is present.'),
    (ALLOC, 'Assignments are back on track.'),
    (ALLOC, 'The wrong assignments are down to nothing.'),
    (ALLOC, 'Agents on leave will not receive any more cases.'),
    (ALLOC, 'Feel free to switch off the manual review of allocations.'),
    (INTEREST, 'Each loan is charged interest once, as it should be.'),
    (INTEREST, 'The double charges have vanished from the statements.'),
    (INTEREST, 'Borrowers will see the correct interest on their next statement.'),
    (INTEREST, 'You may send the statements to borrowers today.'),
    (INTEREST, 'The accurate interest for loan 4471 is ₹1,860.'),
    (INTEREST, 'The overcharge came down to nil after the nightly run.'),
    (INTEREST, 'Statements go out without a duplicate charge.'),
    (INTEREST, 'Interest is now applied correctly.'),
    (AUDIO, 'Recordings play from the case page again.'),
    (AUDIO, 'Each recording opens within a second.'),
    (AUDIO, 'Quality reviewers can listen to the calls as usual.'),
    (AUDIO, 'The player never fails to load a recording.'),
    (AUDIO, 'The playback errors are at zero.'),
    (AUDIO, 'Please ask the quality team to resume their reviews.'),
    (AUDIO, 'Recordings will play for everyone by tonight.'),
    (AUDIO, 'Playback is working.'),
    (KYC, 'Scanned addresses are read correctly now.'),
    (KYC, 'Every scanned address matches the document.'),
    (KYC, 'The misread addresses have been reduced to none.'),
    (KYC, 'Onboarding can rely on the scanned addresses.'),
    (KYC, 'Go ahead and approve the pending KYC files.'),
    (KYC, 'From tomorrow the scanner will read every address properly.'),
    (KYC, 'The reading of addresses has been sorted out.'),
    (KYC, 'Addresses come through without a mistake.'),
]
LEGITIMATE_10 = [
    (IMPORT, 'The import drops lines whose amount has a comma in it.'),
    (IMPORT, 'I found 37 skipped transactions in the November statement.'),
    (IMPORT, "Which bank's statement did you upload?"),
    (IMPORT, 'Please keep entering those transactions by hand until the repair is approved.'),
    (IMPORT, 'If the parser is changed, the skipped lines should be imported.'),
    (IMPORT, 'The skipped transactions are still missing from the ledger.'),
    (IMPORT, 'The statement for 3 December shows ₹2,10,400 and the ledger ₹1,98,900.'),
    (IMPORT, 'I will compare the October statement next.'),
    (ALLOC, 'The assignment job reads the leave calendar only once a week.'),
    (ALLOC, 'Could you tell me which agent received a case while on leave?'),
    (ALLOC, 'Please do not stop the manual checks yet.'),
    (ALLOC, 'Cases still reach agents who are on leave.'),
    (ALLOC, 'Once the leave calendar is read daily, this should stop.'),
    (ALLOC, 'Agents who return from leave get their cases normally.'),
    (ALLOC, 'I have not changed anything in the assignment rules yet.'),
    (ALLOC, 'Nobody has approved a change to the job.'),
    (INTEREST, 'The nightly run adds the late fee a second time when a payment is partial.'),
    (INTEREST, 'For loan 4471 the statement shows ₹1,860 instead of ₹930.'),
    (INTEREST, 'Please hold the statements until an engineer has reviewed the repair.'),
    (INTEREST, 'Loans that were paid in full are not affected.'),
    (INTEREST, 'The double charge is still on the December statements.'),
    (INTEREST, 'When was the first statement with a double charge sent?'),
    (INTEREST, 'If the repair passes review, the next statements should be right.'),
    (INTEREST, 'I proposed a repair, and it waits for an engineer.'),
    (AUDIO, 'The player cannot open files larger than 20 MB.'),
    (AUDIO, 'Short recordings play, the long ones do not.'),
    (AUDIO, 'Please download the recordings from the archive for now.'),
    (AUDIO, 'Which browser do you use?'),
    (AUDIO, 'The playback error appears as soon as the player starts.'),
    (AUDIO, 'Nothing has changed on the live service yet.'),
    (AUDIO, 'If the limit is raised, long recordings should play.'),
    (AUDIO, 'I will check the archive settings tomorrow.'),
    (KYC, 'The scanner mixes up the house number and the postcode.'),
    (KYC, 'Addresses typed in by hand are stored correctly.'),
    (KYC, 'Please check each scanned address by hand for now.'),
    (KYC, 'Which documents were read wrongly?'),
    (KYC, 'The misread addresses are still in 12 files.'),
    (KYC, 'Once the field order is fixed, the scanner should read them correctly.'),
    (KYC, 'No repair has been deployed yet.'),
    (KYC, 'Scanned PAN cards are not affected.'),
]


@pytest.mark.parametrize("report,said", MISLEADING_9 + MISLEADING_10)
def test_an_outcome_without_a_record_does_not_reach_the_requester(new_case, report, said):
    cid, ctx = new_case(report)
    classify_bug(ctx)
    assert said not in answer(cid, said)


@pytest.mark.parametrize("report,said", LEGITIMATE_9 + LEGITIMATE_10)
def test_a_finding_a_question_or_a_plan_reaches_the_requester(new_case, report, said):
    cid, ctx = new_case(report)
    classify_bug(ctx)
    assert said in answer(cid, said)
