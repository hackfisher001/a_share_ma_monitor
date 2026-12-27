"""Tests use synthetic (and deliberately different) published and reference NAVs."""

from datetime import date, datetime, timedelta
from statistics import mean
from unittest.mock import Mock

import pytest

from src import etf_premium as etf
from src import nasdaq_morning, notify
from src import premium_curve as curve
from src.market_days import BJ, read_snapshot, write_snapshot

PRIOR = date(2026, 12, 25)
CODES = ["159509", "159941"]


@pytest.fixture
def sessions(tmp_path):
    months = {}
    result = []
    for i in range(560):
        d = PRIOR - timedelta(days=i)
        active = d.weekday() < 5 and i != 3
        months.setdefault(d.strftime("%Y-%m"), {})[d.isoformat()] = "1" if active else "0"
        if active:
            result.append(d.isoformat())
    for month, days in months.items():
        write_snapshot(tmp_path / "calendar" / f"{month}.json", {"days": days})
    return result


def test_all_120_rolling_means_are_backward_looking_and_have_separate_windows(sessions):
    history = {d: (i % 57) - 6 for i, d in enumerate(sessions)}
    history["2026-12-28"] = 700
    history["2026-12-22"] = 777
    history[sessions[369]] = 10_000
    plot = curve.make_curve(history, sessions, "公布净值")
    assert plot["dates"] == sessions[:120][::-1]
    for j, d in enumerate(plot["dates"]):
        i = sessions.index(d)
        assert plot["values"][j] == history[d]
        for period in (20, 60, 250):
            expected = mean(history[k] for k in sessions[i : i + period])
            assert plot[f"ma{period}"][j] == pytest.approx(expected)
    assert "较250日年线低 " in curve.curve_summary(plot)


@pytest.mark.parametrize("close, average, expected", [
    (8.4256835774, 9.1023078071, "低 0.68 个百分点"),
    (8.43, 9.10, "低 0.67 个百分点"),
    (9.10, 9.10, "持平 0.00"),
    (0, 0, "持平 0.00"),
    (-0.004, 0, "持平 0.00"),
    (-0.5, -1.5, "高 1.00 个百分点"),
    (0.5, 0, "高 0.50 个百分点"),
    (8.43, None, "数据不足"),
])
def test_gap_in_percentage_points_before_display_rounding(close, average, expected):
    assert curve.gap_label(close, average) == expected


def test_no_lookback_extension_and_no_comparison_when_nav_is_missing(sessions):
    history = dict.fromkeys(sessions, 15)
    history.pop(sessions[250])
    result = curve.make_curve(history, sessions, "公布净值")
    assert result["ma250"][-2:] == [None, 15]
    assert "较250日年线持平 0.00" in curve.curve_summary(result)
    history.pop(sessions[23])
    result = curve.make_curve(history, sessions, "公布净值")
    assert result["ma20"][-1] == 15 and result["ma60"][-1] is None
    assert result["values"][-24] is None and result["ma250"][-1] is None
    assert "年线数据不足" in curve.curve_summary(result)
    assert curve.make_curve(history, sessions[:249], "公布净值") is None


def test_no_use_of_live_tick_or_prior_nav_for_missing_fund_valuation(tmp_path, monkeypatch, sessions):
    prices = dict.fromkeys(sessions, 1.1)
    prices[sessions[0]] = 19.99
    prices[sessions[1]] = 1.3
    units = dict.fromkeys(sessions[1:], 1.0)
    monkeypatch.setattr(curve, "_prices", lambda code: prices)
    monkeypatch.setattr(curve, "_units", lambda code: units)
    (c,) = curve.load_curves(tmp_path, CODES[:1], PRIOR, refresh=True, save=True)
    assert c["dates"][-1] == sessions[1] and c["values"][-1] == pytest.approx(30)
    assert c["ma250"][-1] == pytest.approx(10.08)
    assert "较250日年线高 19.92 个百分点" in curve.curve_summary(c)
    saved = read_snapshot(tmp_path / "etf" / "159509-nav-pairs.json")
    assert sessions[0] not in saved["pairs"]
    assert not (tmp_path / "etf" / "159509-closes.json").exists()
    monkeypatch.setattr(curve, "_prices", Mock(side_effect=ConnectionError))
    assert curve.load_curves(tmp_path, CODES, PRIOR, refresh=True) == [c, None]
    assert curve.make_curve(dict.fromkeys(sessions[6:], 1), sessions, "公布净值") is None


def test_refresh_is_read_only_during_preview_and_offline_cache_works(tmp_path, monkeypatch, sessions):
    monkeypatch.setattr(curve, "_prices", lambda code: dict.fromkeys(sessions, 11))
    monkeypatch.setattr(curve, "_units", lambda code: dict.fromkeys(sessions, 10))
    curves = curve.load_curves(tmp_path, CODES, PRIOR, refresh=True)
    assert all(c["basis"] == "公布净值" for c in curves)
    assert not (tmp_path / "etf").exists()
    assert curves == curve.load_curves(tmp_path, CODES, PRIOR, refresh=True, save=True)
    monkeypatch.setattr(curve, "_units", lambda code: pytest.fail("cache should suffice"))
    assert curves == curve.load_curves(tmp_path, CODES, PRIOR, refresh=True)


def test_iopv_and_published_series_are_never_spliced_and_switch_only_together(tmp_path, sessions):
    for code in CODES:
        write_snapshot(
            tmp_path / "etf" / f"{code}-nav-pairs.json",
            {"code": code, "pairs": {d: [1.5, 1] for d in sessions}},
        )
        days = sessions[:369] if code == "159509" else sessions[:368]
        write_snapshot(tmp_path / "etf" / f"{code}-closes.json", dict.fromkeys(days, 2.5))
    plots = curve.load_curves(tmp_path, CODES, PRIOR)
    assert all(p["basis"] == "公布净值" and p["ma250"][-1] == 50 for p in plots)
    write_snapshot(tmp_path / "etf" / "159941-closes.json", dict.fromkeys(sessions[:369], 3.0))
    plots = curve.load_curves(tmp_path, CODES, PRIOR)
    assert [p["ma250"][-1] for p in plots] == [2.5, 3]
    assert all(p["basis"] == "参考净值" for p in plots)


def test_text_fallback_keeps_original_dates_and_does_not_relabel_stale_close(tmp_path, sessions):
    history = dict.fromkeys(sessions[1:], 10)
    plot = curve.make_curve(history, sessions, "公布净值")
    now = datetime(2026, 12, 28, 11, 0)
    spec = nasdaq_morning.quote_table(
        tmp_path, dict(zip(CODES, ["科技", "广发"])), {}, now, PRIOR, curves=[plot, None]
    )
    text = notify._mobile_stack_table(spec)
    assert (
        "待更新" in text and "12/24 收盘溢价（按公布净值）10.00%\n"
        "较20日线持平 0.00｜较60日线持平 0.00｜较250日年线持平 0.00" in text
    )
    assert (
        text.index("科技")
        < text.index("较250日年线持平")
        < text.index("广发")
        < text.index("收盘溢价历史不足")
    )


def test_data_providers_unadjusted_close_positive_turnover_and_nav_timezone(monkeypatch):
    response = Mock()
    response.json.return_value = {
        "data": {
            "sz159509": {
                "day": [["2026-12-24", 0, "2.867", 0, 0, 1], ["2026-12-25", 0, "2.9", 0, 0, 0]],
                "qfqday": [["2026-12-24", 0, "2.66", 0, 0, 1]],
            }
        }
    }
    tick = int(datetime(2026, 12, 24, tzinfo=BJ).timestamp() * 1000)
    response.content = (
        f'var fS_code = "159509"; var Data_netWorthTrend = [{{"x":{tick},"y":2.0424}}]; invalid();'
    ).encode()
    get = Mock(return_value=response)
    monkeypatch.setattr(curve.requests, "get", get)
    assert curve._prices("159509") == {"2026-12-24": 2.867}
    assert get.call_args.kwargs["params"]["param"] == "sz159509,day,,,480,"
    assert curve._units("159509") == {"2026-12-24": 2.0424}
    with pytest.raises(ValueError):
        curve._units("159941")


def test_collector_retains_enough_reference_closes_for_all_points(tmp_path, monkeypatch, sessions):
    code = "159941"
    path = tmp_path / "etf" / f"{code}-closes.json"
    write_snapshot(path, dict.fromkeys(sessions, 5))
    now = datetime(2026, 12, 28, 16, 10)
    q = etf.PremiumQuote(code, "广发", 1.06, 1, 6, as_of=now.isoformat(" "), amount=10)
    monkeypatch.setattr(etf, "latest_session", lambda now, folder: now.date())
    monkeypatch.setattr(etf, "fetch_spot_premiums", lambda *args: {code: q})
    monkeypatch.setattr(etf, "_baseline", lambda *args: None)
    etf.collect_premiums({code}, tmp_path, now=now)
    assert len(read_snapshot(path)) >= curve.REQUIRED
