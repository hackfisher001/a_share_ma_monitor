"""Deterministic review checks. No network, real account or fixture file."""

from datetime import date, timedelta

import pytest

from src.nasdaq_feeds import sessions_through
from src.nasdaq_review import daily_summary, metrics


def _sample(n=260):
    days = sessions_through(date(2026, 12, 24), n)
    series = {s: {d: 100.0 + i for i, d in enumerate(days)}
              for s in ("NDX", "IXIC", "INX", "VIX", "VXN")}
    return days, series


def _lines(series, session, **kwargs):
    text = daily_summary(series, session, **kwargs)
    lines = text.splitlines()
    assert 1 <= len(lines) <= 3 and all(line.strip() for line in lines)
    assert not any(k in text for k in (
        "标普", "纳斯达克综合", "纳综", "跑赢", "跑输", "近5日", "近20日", "均线",
        "252日", "百分位", "排名", "买入", "加仓", "卖出", "减仓",
    ))
    return lines


def test_target_session_no_future_or_out_of_window_samples():
    days, series = _sample()
    for s in series.values():
        s[days[0]] = 8000
        s[days[-1]] = 12000
        s[days[-2]] = 207
    snap = metrics(series, days[-2])
    for row in snap.values():
        assert row["price"] == 207
        assert row["day_pct"] == pytest.approx(100 * (207 / 357 - 1))
        assert row["week_pct"] == pytest.approx(100 * (207 / 353 - 1))
        assert row["month_pct"] == pytest.approx(100 * (207 / 338 - 1))
        assert row["drawdown"] == pytest.approx(100 * (207 / 357 - 1))
        assert row["percentile"] == pytest.approx(100 * 102 / 252)
        for n in (20, 60, 200, 250):
            assert row[f"ma{n}"] == pytest.approx((sum(range(358 - n + 1, 358)) + 207) / n)


@pytest.mark.parametrize(("close", "relation"), [
    (125, "高于年线 24.88%"), (75, "低于年线 24.92%"), (100, "与年线持平"),
])
def test_annual_gap_uses_250_closes_without_changing_252_day_measures(close, relation):
    days, series = _sample(320)
    ndx = series["NDX"] = dict.fromkeys(days, 100)
    ndx[days[-253]], ndx[days[-252]], ndx[days[-251]] = 500, 300, 200
    ndx[days[-1]] = close
    row = metrics(series, days[-1])["NDX"]
    mean = (249 * 100 + close) / 250
    assert row["ma250"] == pytest.approx(mean)
    assert row["drawdown"] == pytest.approx((close / 300 - 1) * 100)
    assert row["percentile"] == pytest.approx((250 if close >= 100 else 1) / 252 * 100)
    first, second, third = _lines(series, days[-1])
    assert {125: "+25.00%", 75: "-25.00%", 100: "持平"}[close] in first
    assert {125: "高位", 75: "低位", 100: "中段"}[close] in second
    assert relation in third


def test_annual_gap_hidden_when_a_required_close_is_missing():
    days, series = _sample(320)
    series["NDX"][days[-250]] = None
    row = metrics(series, days[-1])["NDX"]
    assert row["ma250"] is None and row["ma200"] is not None
    _, _, third = _lines(series, days[-1])
    assert "年线历史不足" in third
    assert not any(label in third for label in ("高于年线", "低于年线", "与年线持平"))


def test_extra_volatility_session_and_missing_price_must_not_shift_windows():
    days, series = _sample()
    monday = next(d for d in reversed(days) if date.fromisoformat(d).weekday() == 0)
    sunday = (date.fromisoformat(monday) - timedelta(days=1)).isoformat()
    series["VIX"][sunday] = 8000
    prior = days[days.index(monday) - 1]
    del series["VXN"][prior]
    snap = metrics(series, monday)
    assert snap["VIX"] == snap["NDX"]
    assert snap["VXN"]["day_pct"] is None
    assert snap["VXN"]["week_pct"] == snap["NDX"]["week_pct"]
    for field in ("percentile", "drawdown", "ma20", "ma60", "ma200", "ma250"):
        assert snap["VXN"][field] is None
    _, _, volatility = _lines(series, monday)
    assert "VXN" in volatility and "不足" in volatility and "正常" not in volatility


def test_five_day_relative_strength_requires_matching_start_date():
    days, series = _sample()
    series["INX"][days[-1]] *= 1.1
    snap = metrics(series, days[-1])
    gap = snap["NDX"]["week_pct"] - snap["INX"]["week_pct"]
    assert gap == pytest.approx(100 * (359 - 359 * 1.1) / 354)
    original = _lines(series, days[-1])
    del series["INX"][days[-6]]
    updated = metrics(series, days[-1])
    assert updated["INX"]["week_pct"] is None
    assert updated["NDX"]["week_pct"] == snap["NDX"]["week_pct"]
    del series["IXIC"]
    assert _lines(series, days[-1]) == original


def test_missing_ndx_allows_only_exact_session_levels():
    days, series = _sample()
    del series["NDX"][days[-1]]
    del series["VIX"][days[-1]]
    snap = metrics(series, days[-1])
    assert snap["NDX"]["price"] is None and snap["VIX"]["price"] is None
    assert snap["VXN"]["price"] == 359
    assert all(v is None for k, v in snap["VXN"].items() if k != "price")
    lines = _lines(series, days[-1])
    assert "纳指100" in lines[0] and "未更新" in lines[0]
    assert not any(k in "".join(lines) for k in ("358.00", "359.00", "正常", "收涨", "收跌", "%"))


@pytest.mark.parametrize("bad", [None, 0, -1, True, float("nan"), float("inf"), "missing"])
def test_invalid_quote_is_neither_zero_nor_copied_forward(bad):
    days, series = _sample()
    series["VIX"][days[-1]] = bad
    assert all(value is None for value in metrics(series, days[-1])["VIX"].values())
    first, _, volatility = _lines(series, days[-1])
    assert "收盘 359.00（+0.28%）" in first
    assert "VIX" in volatility and "未更新" in volatility
    assert "VXN" in volatility and "高" in volatility


def test_short_history_remains_explicit_and_a_new_high_has_zero_drawdown():
    days, series = _sample()
    first = metrics(series, days[0])
    assert first["NDX"]["day_pct"] is None
    partial = metrics(series, days[250])
    assert partial["NDX"]["drawdown"] is None and partial["VIX"]["percentile"] is None
    _, second, volatility = _lines(series, days[250])
    assert "高于年线" in volatility and "20日高位" in second
    assert "历史不足" in volatility and "高位" not in volatility
    full = metrics(series, days[251])
    assert full["NDX"]["drawdown"] == 0 and full["VIX"]["percentile"] == 100
    _, second, volatility = _lines(series, days[251])
    assert "40日高位" in second and "不足" not in second
    assert "高" in volatility


def test_brief_review_shows_price_recent_position_annual_gap_and_volatility():
    days, series = _sample()
    series["NDX"][days[-1]] = 260
    series["NDX"][days[-6]] = 240
    for code in ("VXN", "VIX"):
        series[code][days[-1]] = 17
    first, second, volatility = _lines(series, days[-1])
    assert date.fromisoformat(days[-1]).strftime("%m/%d") in first
    assert "纳指100收盘 260.00（-27.37%）" in first
    assert second == "20日低位（第5分位）｜40日低位（第2.5分位）"
    assert "高于年线" in volatility
    assert all(k in volatility for k in ("VIX", "VXN", "近一年", "低"))
    assert not any(k in volatility.split("｜")[-1] for k in ("%", "17.00", "读数"))


def test_mixed_volatility_is_not_reported_as_jointly_low_or_high():
    days, series = _sample()
    series["VIX"][days[-1]] = 17
    _, _, volatility = _lines(series, days[-1])
    assert "VIX 低位" in volatility and "VXN 高位" in volatility
    assert "%" not in volatility.split("｜")[-1]


def test_three_line_example_with_holiday_and_reference_quotes():
    days, series = _sample()
    # Keep the 252-day peak outside the 250-day average.
    close, mean, previous = 28003.51, 27688.64, 27864.19
    baseline = (250 * mean - previous - close) / 248
    series["NDX"] = dict.fromkeys(days, baseline)
    series["NDX"].update({days[-252]: 31225, days[-2]: previous, days[-1]: close})
    for symbol in ("VIX", "VXN"):
        series[symbol][days[-1]] = 17
    first, position, volatility = _lines(series, days[-1])
    assert first == "12/24 纳指100收盘 28,003.51（+0.50%）"
    assert position == "20日高位（第100分位）｜40日高位（第100分位）"
    assert volatility == "高于年线 1.14%｜VIX、VXN 均处近一年低位"
    header, level, risk = _lines(
        series, days[-1], holiday=True, labels={"NDX": "CNBC 收盘参考", "VXN": "CNBC 收盘参考"},
    )
    assert first in header and "休市" in header and "参考" in header
    assert level == position and volatility in risk and "参考" in risk


def test_missing_prior_close_never_reads_as_flat_or_as_a_two_day_move():
    days, series = _sample()
    series["NDX"][days[-2]] = None
    first, position, _ = _lines(series, days[-1])
    assert "涨跌未更新" in first and "收平" not in first and "%" not in first
    assert "历史不足" in position


def test_bad_session_and_empty_feeds():
    with pytest.raises(ValueError):
        metrics({}, "2026-02-31")
    text = "".join(_lines({}, "2026-12-24"))
    assert "未更新" in text and "正常" not in text and "0.00" not in text


def test_index_level_excludes_current_quote_future_bars_and_non_trading_days():
    days, series = _sample()
    ndx = series["NDX"]
    ndx.update(dict.fromkeys(days[-41:-1], 100))
    ndx.update(dict.fromkeys(days[-41:-34], 130))
    ndx.update({days[-1]: 110, "2026-11-26": 999, "2026-12-28": 888})
    assert _lines(series, days[-1])[1] == "20日高位（第100分位）｜40日高位（第82.5分位）"
    ndx[days[-1]] = 100
    assert _lines(series, days[-1])[1] == "20日中段（第50分位）｜40日中段（第41.25分位）"
    del ndx[days[-41]]
    assert _lines(series, days[-1])[1] == "20日中段（第50分位）｜40日历史不足"
    ndx[days[-8]] = 0
    assert _lines(series, days[-1])[1] == "20日历史不足｜40日历史不足"
