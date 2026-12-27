from dataclasses import replace
from datetime import date, datetime, timedelta
from unittest.mock import Mock

import pytest

from src import etf_premium as etf
from src import nasdaq_morning, notify
from src.market_days import read_snapshot, write_snapshot
from src.premium_rank import RANK_NOTE, rank_labels, session_window

NOW = datetime(2026, 12, 28, 11, 0, 21)
PRIOR = date(2026, 12, 25)
FUNDS = {"159509": "纳指科技ETF", "159941": "纳指ETF广发"}


def history_calendar(folder):
    days = []
    months = {}
    for offset in range(75):
        day = PRIOR - timedelta(days=offset)
        # Include one weekday closure in the fixture. Neither this nor the weekend counts.
        active = day.weekday() < 5 and offset != 3
        months.setdefault(day.strftime("%Y-%m"), {})[day.isoformat()] = "1" if active else "0"
        if active:
            days.append(day.isoformat())
    for month, flags in months.items():
        write_snapshot(folder / "calendar" / f"{month}.json", {"days": flags})
    return days


def quote(code):
    return etf.PremiumQuote(
        code, FUNDS[code], 1.1, 1, 10, as_of=NOW.isoformat(" "), amount=25, prev_close=1.09
    )


@pytest.mark.parametrize(
    ("below", "text"),
    [
        (0, "第0分位 · 偏低"),
        (4, "第20分位 · 偏低"),
        (5, "第25分位 · 适中"),
        (15, "第75分位 · 适中"),
        (16, "第80分位 · 偏高"),
        (20, "第100分位 · 偏高"),
    ],
)
def test_band_edges(below, text):
    history = {str(i): -1 if i < below else 1 for i in range(20)}
    assert rank_labels(0, history, list(history)) == {"rank20": text, "rank40": "样本不足 20/40"}


def test_tied_values_and_decimal_percentiles():
    history = {str(i): 2.0000000001 for i in range(40)}
    assert rank_labels(2, history, list(history)) == {
        "rank20": "第50分位 · 适中",
        "rank40": "第50分位 · 适中",
    }
    assert rank_labels(2, {k: int(k) for k in history}, list(history)) == {
        "rank20": "第12.5分位 · 偏低",
        "rank40": "第6.25分位 · 偏低",
    }


def test_exact_prior_windows_cross_month_and_stop_at_unknown_date(tmp_path):
    days = history_calendar(tmp_path)
    assert session_window(tmp_path, PRIOR) == days[:40]
    assert session_window(tmp_path, None) == []
    path = tmp_path / "calendar" / "2026-12.json"
    flags = read_snapshot(path)["days"]
    del flags[days[3]]
    write_snapshot(path, {"days": flags})
    assert session_window(tmp_path, PRIOR) == days[:3]


def test_ranked_table_and_fallback_text_compare_each_etf_only_to_its_own_prior_closes(tmp_path):
    days = history_calendar(tmp_path)
    for code, count in zip(FUNDS, (17, 2)):
        history = {d: 8 if i < count else 13 for i, d in enumerate(days)}
        history.update({"2026-12-28": -1, "2026-12-29": -1, "2026-12-22": -1})
        write_snapshot(tmp_path / "etf" / f"{code}-closes.json", history)
    spec = nasdaq_morning.quote_table(tmp_path, FUNDS, {c: quote(c) for c in FUNDS}, NOW, PRIOR)
    tech, wide = spec["rows"]
    assert tech["rank20"] == "第85分位 · 偏高" and tech["rank40"] == "第42.5分位 · 适中"
    assert wide["rank20"] == "第10分位 · 偏低" and wide["rank40"] == "第5分位 · 偏低"
    text = notify._mobile_stack_table(spec)
    assert all(k not in text for k in ("现价", "涨跌", "变化", "收窄", "扩大"))
    assert "参考溢价 +10.00%\n近20日溢价" in text
    assert "近20日溢价 第85分位 · 偏高 ｜ 近40日溢价 第42.5分位 · 适中" in text
    assert text.count(RANK_NOTE) == 1 and text.count("分位 ·") == 4


def test_missing_or_invalid_closes_never_replaced_by_older_samples(tmp_path):
    days = history_calendar(tmp_path)
    code = "159509"
    path = tmp_path / "etf" / f"{code}-closes.json"
    history = {d: 11 for d in days}
    history.pop(days[21])
    write_snapshot(path, history)

    def row(q):
        return nasdaq_morning.quote_table(tmp_path, {code: "科技"}, {code: q}, NOW, PRIOR)["rows"][0]

    valid = row(quote(code))
    assert valid["rank20"] == "第0分位 · 偏低" and valid["rank40"] == "样本不足 39/40"
    history[days[2]] = "nan"
    write_snapshot(path, history)
    assert row(quote(code))["rank20"] == "样本不足 19/20"
    for q in (
        None,
        quote("159941"),
        replace(quote(code), amount=0),
        replace(quote(code), as_of="2026-12-25 15:00:00"),
    ):
        invalid = row(q)
        assert invalid["rank20"] == invalid["rank40"] == "待更新"


def test_close_is_retained_if_annual_stats_feed_fails(tmp_path, monkeypatch):
    code = "159509"
    path = tmp_path / "etf" / f"{code}-closes.json"
    days = history_calendar(tmp_path)
    write_snapshot(path, {d: 11 for d in days})
    monkeypatch.setattr(etf, "latest_session", lambda now, folder: now.date())
    monkeypatch.setattr(
        etf,
        "fetch_spot_premiums",
        lambda codes, now, session: {code: replace(quote(code), as_of=now.isoformat(" "))},
    )
    monkeypatch.setattr(etf, "_baseline", Mock(side_effect=ConnectionError))
    etf.collect_premiums({code}, tmp_path, now=NOW)
    assert NOW.date().isoformat() not in read_snapshot(path)
    etf.collect_premiums({code}, tmp_path, now=NOW.replace(hour=16))
    saved = read_snapshot(path)
    assert saved[NOW.date().isoformat()] == 10 and saved[days[39]] == 11
