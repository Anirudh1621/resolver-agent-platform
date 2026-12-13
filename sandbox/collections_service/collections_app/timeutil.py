from datetime import datetime, timedelta, timezone

# India does not observe DST, so a fixed offset is exact and avoids a tzdata dependency.
TIMEZONES = {
    "Asia/Kolkata": timezone(timedelta(hours=5, minutes=30), "IST"),
    "UTC": timezone.utc,
}
IST = TIMEZONES["Asia/Kolkata"]


def parse_utc(ts: str) -> datetime:
    return datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone(timezone.utc)


def to_local(ts_utc: datetime, tz_name: str) -> datetime:
    return ts_utc.astimezone(TIMEZONES[tz_name])
