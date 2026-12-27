"""U.S. equity sessions, including Beijing date rollover and DST transitions."""
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from src.us_session import in_session, is_session, latest_close, local_time, session_close


@pytest.mark.parametrize("year,closed,early", [
    (2026, "0101 0119 0216 0403 0525 0619 0703 0907 1126 1225", "1127 1224"),
    (2027, "0101 0118 0215 0326 0531 0618 0705 0906 1125 1224", "1126"),
    (2028, "0117 0221 0414 0529 0619 0704 0904 1123 1225", "0703 1124"),
])
def test_full_calendar_against_exchange_weekday_closures(year, closed, early):
    holidays = set(closed.split())
    half_days = set(early.split())
    day = date(year, 1, 1)
    while day.year == year:
        key = day.strftime("%m%d")
        if day.weekday() >= 5 or key in holidays:
            assert not is_session(day), day
            with pytest.raises(ValueError):
                session_close(day)
        else:
            assert is_session(day), day
            close = session_close(day)
            assert close.tzinfo == ZoneInfo("America/New_York")
            assert close.date() == day
            assert close.hour == (13 if key in half_days else 16)
            assert close.minute == 0
            assert in_session(close - timedelta(microseconds=1))
            assert not in_session(close)
            assert latest_close(close) == day
        day += timedelta(days=1)


@pytest.mark.parametrize("before,after", [
    (datetime(2026, 3, 6, 22, 30), datetime(2026, 3, 9, 21, 30)),
    (datetime(2026, 10, 30, 21, 30), datetime(2026, 11, 2, 22, 30)),
])
def test_open_at_beijing_time_changes_with_dst(before, after):
    for instant in (before, after):
        assert not in_session(instant - timedelta(microseconds=1))
        assert in_session(instant)
        assert local_time(instant).strftime("%H:%M") == "09:30"
        assert latest_close(instant) < local_time(instant).date()
        assert in_session(instant + timedelta(hours=6, minutes=29))
        close = instant + timedelta(hours=6, minutes=30)
        assert not in_session(close)
        assert latest_close(close) == instant.date()


@pytest.mark.parametrize("instant,expected", [
    ("2026-12-25 01:59:59", "2026-12-23"),
    ("2026-12-25 02:00:00", "2026-12-24"),
    ("2026-12-27 00:49:00", "2026-12-24"),
    ("2026-12-29 04:59:59", "2026-12-24"),
    ("2026-12-29 05:00:00", "2026-12-28"),
    ("2026-11-28 01:59:59", "2026-11-25"),
    ("2026-11-28 02:00:00", "2026-11-27"),
    ("2027-01-04 22:31:00", "2026-12-31"),
    ("2027-11-27 02:00:00", "2027-11-26"),
    ("2027-12-25 05:30:00", "2027-12-23"),
    ("2028-01-02 05:30:00", "2027-12-31"),
    ("2028-07-04 01:00:00", "2028-07-03"),
    ("2023-01-03 05:30:00", "2022-12-30"),  # Sunday Jan 1 observed Monday
    ("2025-01-10 05:30:00", "2025-01-08"),  # national day of mourning
])
def test_latest_complete_session_in_beijing(instant, expected):
    assert latest_close(datetime.fromisoformat(instant)) == date.fromisoformat(expected)


def test_aware_utc_input_and_excluded_holiday_or_extended_hours():
    opened = datetime(2026, 12, 24, 14, 30, tzinfo=timezone.utc)
    assert local_time(opened) == local_time(datetime(2026, 12, 24, 22, 30))
    assert in_session(opened)
    assert not in_session(opened + timedelta(days=1))
    assert not in_session(opened + timedelta(hours=4))
    assert not in_session(datetime(2026, 12, 28, 10, 0))  # Sunday evening ET
    assert local_time().tzinfo == ZoneInfo("America/New_York")
