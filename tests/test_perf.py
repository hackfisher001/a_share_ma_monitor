"""Period return unit tests."""

import pandas as pd

from src.perf import change_by_calendar_days, change_by_trading_days, compute_period_changes


def _hist(closes):
    dates = pd.date_range("2025-01-01", periods=len(closes), freq="B")
    return pd.DataFrame({"date": dates, "close": closes})


def test_trading_day_change():
    hist = _hist([100, 110, 121])
    # price 121 vs 1 session ago 110 → +10%
    assert abs(change_by_trading_days(hist, 121.0, 1) - 10.0) < 1e-9
    assert abs(change_by_trading_days(hist, 121.0, 2) - 21.0) < 1e-9


def test_calendar_change():
    hist = _hist([100 + i for i in range(30)])
    pct = change_by_calendar_days(hist, float(hist.iloc[-1]["close"]), 7)
    assert pct is not None


def test_compute_periods_labels():
    hist = _hist([100 + i * 0.5 for i in range(260)])
    ch = compute_period_changes(hist, float(hist.iloc[-1]["close"]))
    assert [c.label for c in ch] == ["1日", "5日", "1周", "1月", "半年", "1年"]


def test_attach_live_close_makes_intraday_change_use_prev_close():
    from datetime import date

    from src.fetch_quotes import attach_live_close

    hist = _hist([15.42, 15.65, 16.66])
    aligned = attach_live_close(hist, 15.25, date(2025, 1, 6))
    # Last hist bar is 2025-01-03; live session is 2025-01-06 → append.
    pct = change_by_trading_days(aligned, 15.25, 1)
    assert abs(pct - ((15.25 / 16.66) - 1) * 100) < 1e-9


def test_parse_tencent_cn_quote_uses_official_prev_close():
    from datetime import date

    from src.fetch_quotes import parse_tencent_cn_quote

    raw = (
        'v_sz300024="51~机器人~300024~15.25~16.66~16.20~673829~277569~396260~15.24~732~'
        "15.23~83~15.22~182~15.21~240~15.20~712~15.25~2247~15.26~423~15.27~232~15.28~"
        '313~15.29~203~~20260819161442~-1.41~-8.46~16.21~15.12~"'
    )
    spot = parse_tencent_cn_quote(raw)
    assert spot is not None
    assert spot.name == "机器人"
    assert spot.price == 15.25
    assert spot.prev_close == 16.66
    assert spot.as_of == date(2026, 8, 19)


def test_attach_live_close_updates_same_session_bar():
    from datetime import date

    from src.fetch_quotes import attach_live_close

    hist = _hist([15.65, 16.66])
    last = pd.Timestamp(hist.iloc[-1]["date"]).date()
    aligned = attach_live_close(hist, 15.25, last)
    assert len(aligned) == len(hist)
    pct = change_by_trading_days(aligned, 15.25, 1)
    assert abs(pct - ((15.25 / 15.65) - 1) * 100) < 1e-9


def test_bundle_fills_prev_close_when_spot_omits_it(monkeypatch):
    """Realtime quote without 昨收 must not blank out the intraday-dip path."""
    from datetime import date

    import src.fetch_quotes as fq
    from src.fetch_quotes import SpotQuote

    closes = [10.0 + i * 0.1 for i in range(40)]
    closes[-2] = 16.66
    closes[-1] = 16.66
    hist = _hist(closes)
    today = date.today()
    hist = hist.copy()
    hist.loc[hist.index[-1], "date"] = pd.Timestamp(today)
    hist.loc[hist.index[-2], "date"] = pd.Timestamp(today) - pd.Timedelta(days=1)

    monkeypatch.setattr(fq, "fetch_daily_history_cn", lambda code: hist)
    monkeypatch.setattr(
        fq,
        "lookup_spot_cn_detail",
        lambda code: SpotQuote(price=15.25, name="机器人", prev_close=None, as_of=today),
    )
    bundle = fq.build_bundle("300024", name="机器人", market="cn")
    assert bundle.prev_close == 16.66
    assert abs((bundle.price / bundle.prev_close - 1.0) * 100.0 - ((15.25 / 16.66) - 1) * 100) < 1e-9


def test_new_session_does_not_inherit_yesterday_volume():
    from datetime import timedelta
    from src.fetch_quotes import attach_live_close
    hist = _hist([2, 2.1]).assign(volume=[210, 320], amount=[430, 671])
    last = pd.Timestamp(hist.iloc[-1]["date"]).date()
    out = attach_live_close(hist, 2.2, last + timedelta(days=1))
    assert pd.isna(out.iloc[-1]["volume"]) and pd.isna(out.iloc[-1]["amount"])
    assert out.iloc[-2]["volume"] == 320
    assert attach_live_close(hist, 1.6, last - timedelta(days=1)).iloc[-1]["close"] == 2.1
