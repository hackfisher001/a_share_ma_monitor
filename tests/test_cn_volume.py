from types import SimpleNamespace

import pandas as pd
import pytest

from src import cn_flow, cn_review, cn_volume


def session_data(monkeypatch, *, today=100, start=12, previous=0):
    days = pd.bdate_range(end="2026-12-29", periods=21)
    slots = sorted(cn_volume._SLOTS)
    bars, totals = [], []
    for i, day in enumerate(days):
        volumes = [today if i == 20 else (400 if j < 12 else 100)
                   for j in range(start if i == 20 else previous, 48)]
        totals.append(sum(volumes))
        for slot, volume in zip(slots[-len(volumes):], volumes):
            bars.append({"day": f"{day.date()} {slot}", "volume": str(volume)})
    monkeypatch.setattr(cn_volume, "fetch_bars", lambda symbol: bars)
    monkeypatch.setattr(cn_flow, "fetch_fund_flow_row", lambda code: {})
    return pd.DataFrame({"date": days, "close": 100, "volume": totals}), bars


def recent(hist, code, price):
    snap = cn_flow.build_cn_flow(code, hist, price, include_holders=False)
    row = {"spark": {"values": [100] * len(hist)}, "recent": "日 周\n月"}
    bundle = SimpleNamespace(hist=hist, price=price, as_of="2026-12-29", code=code)
    cn_review.enrich(row, bundle, snap, cn_flow.looks_like_cn_etf(code), None)
    assert row["flow"] == "资金流向未取得"
    return row["recent"], snap.volume_ratio


@pytest.mark.parametrize("code", ["600036", "159941"])
@pytest.mark.parametrize("volume,price,tag", [
    (130, 102, "放量上涨"), (150, 98, "放量下跌"),
    (70, 102, "缩量上涨"), (60, 98, "缩量下跌"),
    (100, 102, ""), (110, 98, ""), (160, 100, ""),
])
def test_daily_volume_labels(monkeypatch, code, volume, price, tag):
    hist, _ = session_data(monkeypatch, today=volume, previous=12)
    text, ratio = recent(hist, code, price)
    assert ratio == pytest.approx(volume / 100)
    assert text == "日 周\n月" + ("\n" + tag if tag else "")


def test_missing_opening_hour_does_not_trigger_false_shrink(monkeypatch):
    hist, _ = session_data(monkeypatch)
    assert cn_flow.classify_volume_move(hist, 2)[0] == "缩量上涨"
    assert recent(hist, "159941", 102) == ("日 周\n月", 1.0)


def test_previous_halts_and_today_full_session(monkeypatch):
    hist, _ = session_data(monkeypatch, start=0, previous=12)
    assert recent(hist, "510300", 98) == ("日 周\n月", 1.0)


@pytest.mark.parametrize("failure", ["missing", "duplicate", "offline"])
def test_unverified_intraday_data_does_not_fall_back_to_raw_volume(monkeypatch, failure):
    hist, bars = session_data(monkeypatch)
    if failure == "missing":
        bars.pop()
    elif failure == "duplicate":
        bars.append(bars[0])
    else:
        def offline(symbol):
            raise TimeoutError()
        monkeypatch.setattr(cn_volume, "fetch_bars", offline)
    assert recent(hist, "159509", 102) == ("日 周\n月", None)
