"""Outbound dialer rules."""
from datetime import datetime, time

from .timeutil import to_local


def _parse_hhmm(value: str) -> time:
    hours, minutes = value.split(":")
    return time(int(hours), int(minutes))


def can_call(settings: dict, now_utc: datetime, borrower: dict) -> tuple[bool, str | None]:
    """Decide whether an agent may place a collection call to this borrower now.

    The calling window is a compliance control (see settings.dialer.calling_window.policy_ref).
    """
    if borrower.get("dnd"):
        return False, "BORROWER_DND"

    window = settings["dialer"]["calling_window"]
    local_now = to_local(now_utc, window["timezone"])
    start, end = _parse_hhmm(window["start"]), _parse_hhmm(window["end"])
    if not (start <= local_now.time() < end):
        return False, "OUTSIDE_PERMITTED_WINDOW"

    max_attempts = settings["dialer"].get("max_attempts_per_day")
    if max_attempts is not None and borrower.get("attempts_today", 0) >= max_attempts:
        return False, "DAILY_ATTEMPT_LIMIT"
    return True, None
