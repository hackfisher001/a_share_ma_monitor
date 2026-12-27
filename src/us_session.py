"""Offline U.S. equity regular sessions. Exchange-local dates, Beijing inputs.

Checked against the published 2026–2028 calendars:
https://www.nasdaq.com/market-activity/stock-market-holiday-schedule
https://www.nyse.com/trade/hours-calendars
Special closures must be added when announced. Excludes extended trading,
futures, and options hours.
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta
from functools import lru_cache
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
_BEIJING = ZoneInfo("Asia/Shanghai")
_DAY = timedelta(days=1)
_SPECIAL_CLOSURES = {
    date(2025, 1, 9),  # Nasdaq Equity Trader Alert 2025-1
}


def local_time(now: datetime | None = None) -> datetime:
    """Convert an instant to Eastern time. Naive inputs are Beijing wall time."""
    if now is None:
        return datetime.now(ET)
    if now.utcoffset() is None:
        now = now.replace(tzinfo=_BEIJING)
    return now.astimezone(ET)


def _observed(day: date) -> date:
    if day.weekday() == 5:
        return day - _DAY
    if day.weekday() == 6:
        return day + _DAY
    return day


def _good_friday(year: int) -> date:
    # Gregorian Easter via the Meeus/Jones/Butcher algorithm, minus two days.
    a = year % 19
    b, c = divmod(year, 100)
    d, e = divmod(b, 4)
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = divmod(c, 4)
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    month, offset = divmod(h + l - 7 * m + 114, 31)
    return date(year, month, offset + 1) - 2 * _DAY


@lru_cache(maxsize=16)
def _calendar(year: int) -> tuple[frozenset[date], frozenset[date]]:
    def nth(month: int, weekday: int, occurrence: int) -> date:
        first = date(year, month, 1)
        return first + ((weekday - first.weekday()) % 7 + 7 * (occurrence - 1)) * _DAY

    new_year = date(year, 1, 1)
    may_end = date(year, 5, 31)
    thanksgiving = nth(11, 3, 4)
    holidays = {
        # Saturday Jan 1 never closes the preceding year-end Friday.
        new_year + _DAY if new_year.weekday() == 6 else new_year,
        nth(1, 0, 3),  # Martin Luther King Jr. Day
        nth(2, 0, 3),  # Washington's Birthday
        _good_friday(year),
        may_end - may_end.weekday() * _DAY,  # Memorial Day
        _observed(date(year, 7, 4)),
        nth(9, 0, 1),  # Labor Day
        thanksgiving,
        _observed(date(year, 12, 25)),
    }
    if year >= 2022:
        holidays.add(_observed(date(year, 6, 19)))
    # Only when July 3 or Christmas Eve itself is a trading day. A full
    # holiday on Friday does not move the early close to Thursday.
    early = {date(year, 7, 3), thanksgiving + _DAY, date(year, 12, 24)}
    return frozenset(holidays), frozenset(early)


def is_session(day: date) -> bool:
    """Whether the given U.S. date has a regular equity session."""
    return day.weekday() < 5 and day not in _SPECIAL_CLOSURES and day not in _calendar(day.year)[0]


def session_close(day: date) -> datetime:
    """Return the scheduled Eastern close. A closed day has no valid close."""
    if not is_session(day):
        raise ValueError(f"{day} 美股休市")
    hour = 13 if day in _calendar(day.year)[1] else 16
    return datetime.combine(day, time(hour), tzinfo=ET)


def latest_close(now: datetime | None = None) -> date:
    """Most recent completed regular session, including the exact close."""
    local = local_time(now)
    day = local.date()
    while not is_session(day) or local < session_close(day):
        day -= _DAY
    return day


def in_session(now: datetime | None = None) -> bool:
    """Regular hours only. Opening instant included, closing instant excluded."""
    local = local_time(now)
    day = local.date()
    return is_session(day) and local.time() >= time(9, 30) and local < session_close(day)
