from datetime import date, datetime

import pytest

from src import nasdaq_watch as nw
from src.market_days import read_snapshot
from src.nasdaq_feeds import ET, sessions_through


DAY = "2026-12-24"  # half day
MID = datetime(2026, 12, 24, 11, 45, tzinfo=ET)


def sample(price=100, vol=10):
    days = sessions_through(date.fromisoformat(DAY), 260)
    series = {s: dict.fromkeys(days, 100.) for s in ("NDX", "IXIC", "INX")}
    series["NDX"][DAY] = price
    for s in ("VIX", "VXN"):
        series[s] = {d: 12. + (i % 100) / 10 for i, d in enumerate(days)}
        series[s][DAY] = vol
    return series


def fail(*args, **kwargs):
    raise AssertionError("不应调用")


def test_daily_only_and_watch_closed(tmp_path, monkeypatch):
    series = sample()
    calls = []
    def source(folder, local, day, **kwargs):
        calls.append((folder, day.isoformat(), kwargs))
        return series, {"VXN": "CNBC 收盘参考"}
    monkeypatch.setattr(nw, "load_market", source)
    now = datetime(2026, 12, 26, 5, 30)
    body = nw.make_daily(tmp_path, now=now, dry_run=True)
    assert "休市" in body and "12/24" in body and "参考" in body
    assert "VIX" in body and "VXN" in body and "纳斯达克综合" not in body
    assert len(body.splitlines()) == 3
    for n in (now, datetime(2026,12,25,2,15), datetime(2026,12,25,4,15),datetime(2026,12,24,22)):
        assert nw.watch(tmp_path, now=n, send=fail) == 0
    assert calls == [(tmp_path, DAY, {"save": False})]


def test_daily_not_blocked(tmp_path, monkeypatch):
    monkeypatch.setattr(nw, "load_market", fail)
    assert "暂不可用" in nw.make_daily(tmp_path, now=MID)


def test_levels_and_retry(tmp_path, monkeypatch):
    data = sample(84, 29)
    def source(folder, local, day, **kwargs):
        assert kwargs["live"]
        return data, {s: "11:39" for s in ("VXN","VIX","NDX")}
    monkeypatch.setattr(nw, "load_market", source)
    calls = []
    send = lambda **kwargs: calls.append(kwargs)
    assert nw.watch(tmp_path, now=MID, send=fail, dry_run=True) == 0
    assert not list(tmp_path.iterdir())
    with pytest.raises(AssertionError):
        nw.watch(tmp_path, now=MID, send=fail)
    assert not list(tmp_path.iterdir())
    nw.watch(tmp_path, now=MID, send=send)
    nw.watch(tmp_path, now=MID, send=send)
    assert len(calls) == 1
    md = calls[0]["markdown"]
    assert "5%" in md and "15%" in md and "VXN、VIX 进入" in md and "11:39" in md
    assert "纳指100 84.00" in md and "盘中" in md
    assert "20日低位（第0分位）｜40日低位（第0分位）" in md
    state = read_snapshot(tmp_path / "nasdaq_alerts.json")
    assert sorted(state["active"]) == ["dd10", "dd15", "vol"]
    data["NDX"][DAY] = 79
    nw.watch(tmp_path, now=MID, send=send)
    assert len(calls) == 2
    assert "20%" in calls[-1]["markdown"] and "单日" not in calls[-1]["markdown"]


def test_day_bands_reversals_and_repeats():
    series = sample()
    old = {}
    for value, reason in [(97, "跌幅达到 3%"),(96, None),(95,"跌幅达到 5%"),
                           (103, "涨幅达到 3%"), (97,None), (105, "涨幅达到 5%")]:
        series["NDX"][DAY] = value
        reasons,old,_ = nw.evaluate(series,DAY,old)
        if reason:
            assert len(reasons) == 1 and reason in reasons[0]
        else:
            assert not reasons
    for d in series.values():
        d["2026-12-28"] = d[DAY]
    series["NDX"]["2026-12-28"] = 109
    assert "涨幅达到 3%" in nw.evaluate(series,"2026-12-28",old)[0][0]


def test_current_old_drawdown_not_replayed_and_rolling_latch():
    series = sample(89)
    series["NDX"]["2026-12-23"] = 88
    reasons,old,_ = nw.evaluate(series,DAY,{})
    assert not reasons and "dd10" in old["active"]
    for day, value, cross in [("2026-12-28",91,False),("2026-12-29",89,False),
                              ("2026-12-30",92,False),("2026-12-31",90,True)]:
        series["NDX"][day] = value
        reasons,old,_ = nw.evaluate(series,day,old)
        assert any("高点" in r for r in reasons) == cross
    assert nw.evaluate(series, DAY, old)[:2] == ([], old)


def test_volatility_combined_and_missing():
    series = sample(100, 31)
    del series["VIX"][DAY]
    reasons,state,_ = nw.evaluate(series,DAY,{})
    assert len(reasons) == 1 and "VXN" in reasons[0]
    for day, vxn, vix, cross in [("2026-12-28", 14,None, False), ("2026-12-29",14,35,False),
                                   ("2026-12-30",14,14,False), ("2026-12-31",32,32,True)]:
        series["NDX"][day] = 100
        series["VXN"][day] = vxn
        if day == "2026-12-29":
            # Prior sessions are backfilled once the official CSV is available.
            series["VIX"][DAY] = 14
            series["VIX"]["2026-12-28"] = 14
        series["VIX"][day] = vix
        reasons,state,_ = nw.evaluate(series,day,state)
        assert bool(reasons) == cross
    series["NDX"]["2027-01-04"] = None
    assert nw.evaluate(series, "2027-01-04",state)[:2] == ([],state)


def test_close_after_half_day_no_repeat(tmp_path,monkeypatch):
    def source(folder, local, day, **kwargs):
        assert kwargs["live"] is False and kwargs["save"] is True
        return sample(103), {}
    monkeypatch.setattr(nw, "load_market", source)
    calls = []
    for hour in [2, 3]:
        nw.watch(tmp_path, send=lambda **kw: calls.append(kw), now=datetime(2026,12,25,hour,45))
    assert len(calls) == 1 and "收盘" in calls[0]["markdown"]


@pytest.mark.parametrize("labels", [
    {}, {"NDX": "CNBC 收盘参考"},
    {s: "CNBC 收盘参考" for s in ("NDX", "VIX", "VXN")},
])
def test_daily_notes_do_not_create_a_fourth_line(tmp_path, monkeypatch, labels):
    monday = datetime(2026, 12, 28, 18, 30, tzinfo=ET)
    series = sample(100.5)
    for values in series.values():
        values["2026-12-28"] = values[DAY]
    monkeypatch.setattr(nw, "load_market", lambda *a, **kw: (series, labels))
    for now in (monday, datetime(2026, 12, 26, 5, 30)):
        text, png = nw.make_daily_card(tmp_path, now=now, dry_run=True)
        assert png and len(text.splitlines()) == 3
        assert ("休市" in text) == (now != monday)
        assert ("参考" in text) == bool(labels)
        assert "纳指观察" not in text and "标普500" not in text
        assert "12/28" in text if now == monday else "12/24" in text
