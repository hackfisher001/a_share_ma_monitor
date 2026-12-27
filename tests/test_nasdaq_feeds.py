"""Offline provider formats, freshness, failover and session boundaries."""
from datetime import datetime, timedelta

import pytest

from src import nasdaq_feeds as feeds
from src.nasdaq_review import metrics

NOW = datetime(2026, 12, 24, 12, 45, tzinfo=feeds.ET)
DAY = NOW.date()
KEY = DAY.isoformat()


class _Response:
    def __init__(self, payload=None, text=""):
        self.payload = payload
        self.text = text
        self.content = text.encode()

    def raise_for_status(self):
        pass

    def json(self):
        return self.payload


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setattr(feeds.requests, "get", lambda *a, **kw: pytest.fail("network disabled"))


def _mock_cnbc(monkeypatch, quotes):
    payload = {"FormattedQuoteResult": {"FormattedQuote": quotes}}
    monkeypatch.setattr(feeds.requests, "get", lambda *a, **k: _Response(payload))


@pytest.mark.parametrize("raw", [
    "12/24/26 12:45PM ET", "12/24/26 12:45:00 PM EST", "12/24/2026 12:45 p.m. ET",
    "2026-12-24 12:45:00", "2026-12-24T17:45:00Z", "2026-12-24T12:45:00-05:00",
    "2026-12-24T12:45:00.000-0500", "12/24/26, 12:45 PM EST",
    "12/24/2026 17:45 UTC", "2026-12-24 12:45",
])
def test_precise_timestamp_beats_date_only(raw):
    assert feeds._cnbc_stamp({"last_time": KEY, "last_timedate": raw}) == NOW
    assert feeds._cnbc_stamp({"last_time": raw, "last_timedate": "12/24/26 EST"}) == NOW


def test_no_implied_today_and_split_clock():
    assert feeds._cnbc_stamp({"last_time": "12:45 PM EST"}) is None
    assert feeds._cnbc_stamp({"last_time": "12:45 PM EST", "last_timedate": "12/24/26 EST"}) == NOW
    stamp = feeds._cnbc_stamp({"last_time": "7/10/26 9:42 AM EDT"})
    assert stamp.hour == 9 and stamp.utcoffset() == timedelta(hours=-4)


def test_live_rejects_stale_and_missing_dates_and_post_close(monkeypatch):
    quotes = [
        None,
        dict(symbol=".VIX", last="14.9", code=0, last_time="12:45PM ET"),
        dict(symbol=".VXN", last="20", code=0, last_time="12/23/26 12:43 PM ET"),
        dict(symbol=".VXN", last="21", code=0, last_time="12/24/26 12:19 PM ET"),
        dict(symbol=".VIX", last="9", code=0, last_time="12/24/26 12:47 PM ET"),
        dict(symbol=".NDX", last="28,000", code="0", last_time=KEY, last_timedate="12/24/26 12:45PM ET"),
    ]
    _mock_cnbc(monkeypatch, quotes)
    assert feeds.cnbc(NOW, live=True) == {"NDX": (NOW, 28000)}
    after = NOW.replace(hour=13, minute=10)
    assert not feeds._valid_tick(after, after)


def test_cnbc_date_only_close_requires_finished_session(monkeypatch):
    _mock_cnbc(monkeypatch, [
        dict(symbol=".VXN", last="20.14", code=0, last_time=KEY, last_timedate="12/24/26 EST"),
        dict(symbol=".VIX", last="15", code=0, last_time=KEY, last_timedate="12/24/26 12:45 PM ET"),
        dict(symbol=".NDX", last="28000", code=0, last_time="2026-12-23"),
    ])
    assert feeds.cnbc(NOW, live=True) == {"VIX": (NOW, 15.0)}
    assert not feeds.cnbc(NOW.replace(hour=13, minute=24), live=False)
    actual = feeds.cnbc(NOW.replace(hour=13, minute=25), live=False)
    assert set(actual) == {"VXN"} and actual["VXN"][1] == 20.14


def test_history_skips_malformed_rows(monkeypatch):
    csv = "\ufeffDATE,CLOSE\n12/23/2026,20\noops,2\n12/24/2026,NaN"
    monkeypatch.setattr(feeds.requests, "get", lambda *a, **k: _Response(text=csv))
    assert feeds.history("VXN") == {"2026-12-23": 20}
    payload = {"data": {"us.NDX": {"qfqday": [None, [], ["bad"], [KEY, "100", "102"]]}}}
    monkeypatch.setattr(feeds.requests, "get", lambda *a, **k: _Response(payload))
    assert feeds.history("NDX") == {KEY: 102}


def test_real_time_never_saved_and_next_session_refreshes(monkeypatch, tmp_path):
    ahead = "2026-12-28"
    supplied = {"2026-12-23": 100, KEY: 105, ahead: 999}
    monkeypatch.setattr(feeds, "history", lambda s: supplied)
    monkeypatch.setattr(feeds, "tx_live", lambda now: {"NDX": (now - timedelta(minutes=10), 102)})
    monkeypatch.setattr(feeds, "cnbc", lambda now, **k: {"NDX": (now, 103), "VXN": (now, 21)})
    rows, labels = feeds.load_market(tmp_path, NOW, DAY, live=True)
    assert rows["NDX"][KEY] == 103 and rows["VXN"][KEY] == 21 and labels["NDX"] == "12:45"
    path = tmp_path / "nasdaq_history.json"
    assert feeds.read_snapshot(path)["NDX"] == {"2026-12-23": 100}
    before_close, _ = feeds.load_market(tmp_path, NOW, DAY)
    assert before_close["NDX"][KEY] is None
    assert KEY not in feeds.read_snapshot(path)["NDX"]
    monday = NOW + timedelta(days=4)
    rows, _ = feeds.load_market(tmp_path, monday, monday.date(), live=True)
    assert rows["NDX"][KEY] == 105 and rows["NDX"][ahead] == 103
    assert feeds.read_snapshot(path)["NDX"] == {"2026-12-23": 100, KEY: 105}


def test_legacy_cache_backfills_only_ndx_for_full_annual_chart(monkeypatch, tmp_path):
    days = feeds.sessions_through(DAY, 320)
    path = tmp_path / "nasdaq_history.json"
    feeds.write_snapshot(path, {s: dict.fromkeys(days[-260:], 100) for s in feeds.SYMBOLS})
    fetched = []

    def history(symbol):
        fetched.append(symbol)
        return dict.fromkeys(days, 100)

    monkeypatch.setattr(feeds, "history", history)
    for _ in range(2):
        rows, _ = feeds.load_market(tmp_path, NOW.replace(hour=14), DAY)
        assert metrics(rows, days[-60])["NDX"]["ma250"] == 100
    assert fetched == ["NDX"]
    saved = feeds.read_snapshot(path)
    assert len(saved["NDX"]) == 320
    assert all(len(saved[s]) == 260 for s in feeds.SYMBOLS if s != "NDX")


def test_live_annual_chart_needs_only_308_cached_closes(monkeypatch, tmp_path):
    days = feeds.sessions_through(DAY, 309)
    path = tmp_path / "nasdaq_history.json"
    cache = {s: dict.fromkeys(days[-260:-1], 100) for s in feeds.SYMBOLS}
    cache["NDX"] = dict.fromkeys(days[:-1], 100)
    feeds.write_snapshot(path, cache)
    fetched = []
    monkeypatch.setattr(feeds, "history", lambda symbol: fetched.append(symbol) or {})
    monkeypatch.setattr(feeds, "tx_live", lambda now: {"NDX": (now, 125)})
    monkeypatch.setattr(feeds, "cnbc", lambda now, **kw: {})
    for _ in range(2):
        rows, _ = feeds.load_market(tmp_path, NOW, DAY, live=True)
        assert metrics(rows, days[-60])["NDX"]["ma250"] == 100
        assert metrics(rows, KEY)["NDX"]["ma250"] == pytest.approx(100.1)
    assert not fetched
    assert feeds.read_snapshot(path) == cache


def test_missing_closed_day_refetches_even_in_large_cache(monkeypatch, tmp_path):
    days = feeds.sessions_through(DAY, 320)
    cache = {s: dict.fromkeys(days, 100) for s in feeds.SYMBOLS}
    cache["NDX"].pop(days[-2])
    cache["VXN"][days[-3]] = 0
    feeds.write_snapshot(tmp_path / "nasdaq_history.json", cache)
    fetched = []
    def history(symbol):
        fetched.append(symbol)
        if symbol == "NDX":
            raise OSError()
        return {days[-3]: 19}
    monkeypatch.setattr(feeds, "history", history)
    now = NOW.replace(hour=14)
    rows, labels = feeds.load_market(tmp_path, now, DAY)
    assert not labels and sorted(fetched) == ["NDX", "VXN"]
    assert rows["VXN"][days[-3]] == 19
    assert rows["NDX"][days[-2]] is None and metrics(rows, KEY)["NDX"]["day_pct"] is None
    assert metrics(rows, KEY)["NDX"]["drawdown"] is None


def test_fallback_close_can_be_labeled_but_not_cached_as_official(monkeypatch, tmp_path):
    _mock_cnbc(monkeypatch, [dict(symbol=".VXN", last="20.14", code=0, last_time=KEY)])
    monkeypatch.setattr(feeds, "history", lambda s: {} if s == "VXN" else {KEY: 100})
    rows, labels = feeds.load_market(tmp_path, NOW.replace(hour=14), DAY)
    assert rows["VXN"][KEY] == 20.14 and labels == {"VXN": "CNBC 收盘参考"}
    assert not feeds.read_snapshot(tmp_path / "nasdaq_history.json")["VXN"]


def test_invalid_sessions_no_write_on_dry_run(monkeypatch, tmp_path):
    with pytest.raises(ValueError):
        feeds.load_market(tmp_path, NOW, DAY + timedelta(days=4))
    with pytest.raises(ValueError):
        feeds.load_market(tmp_path, NOW, DAY - timedelta(days=1), live=True)
    with pytest.raises(ValueError):
        feeds.load_market(tmp_path, NOW + timedelta(days=2), DAY + timedelta(days=1))
    monkeypatch.setattr(feeds, "history", lambda s: {KEY: 42})
    out, _ = feeds.load_market(tmp_path, NOW.replace(hour=15), DAY, save=False)
    assert not list(tmp_path.iterdir()) and out["IXIC"][KEY] == 42
