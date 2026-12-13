from datetime import datetime, timezone

from collections_app.dialer import can_call


def utc(h, m):
    return datetime(2026, 12, 1, h, m, tzinfo=timezone.utc)


def test_call_allowed_inside_window(settings):
    # 06:00 UTC = 11:30 IST
    assert can_call(settings, utc(6, 0), {"dnd": 0}) == (True, None)


def test_call_blocked_after_7pm_ist(settings):
    # 13:45 UTC = 19:15 IST
    assert can_call(settings, utc(13, 45), {"dnd": 0}) == (False, "OUTSIDE_PERMITTED_WINDOW")


def test_call_blocked_before_8am_ist(settings):
    # 02:00 UTC = 07:30 IST
    assert can_call(settings, utc(2, 0), {"dnd": 0}) == (False, "OUTSIDE_PERMITTED_WINDOW")


def test_dnd_borrower_blocked(settings):
    assert can_call(settings, utc(6, 0), {"dnd": 1}) == (False, "BORROWER_DND")


def test_daily_attempt_limit(settings):
    assert can_call(settings, utc(6, 0), {"dnd": 0, "attempts_today": 3}) == (False, "DAILY_ATTEMPT_LIMIT")
