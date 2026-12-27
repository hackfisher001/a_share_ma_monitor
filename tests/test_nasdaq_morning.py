"""Offline Beijing session tests. Never contact a webhook or the exchange."""

from dataclasses import replace
from datetime import date, datetime, timedelta
from unittest.mock import Mock
import pytest

from src import nasdaq_morning as morning, etf_premium as etf
from src.market_days import write_snapshot
from src.notify import _mobile_stack_table
from src.us_session import latest_close

NOW = datetime(2026, 12, 28, 11, 0, 12)
CODES = ("159509", "159941")
STOCKS = [
    dict(code=c, name=n, market="cn", theme="nasdaq_cn")
    for c, n in zip(CODES, ("纳指科技ETF", "纳指ETF广发"))
] + [
    dict(code="QQQM", name="纳指100ETF", market="us", theme="nasdaq_us"),
    dict(code="518880", name="黄金", market="cn", theme="sector_etf"),
]


def q(c, stamp=NOW):
    price = 2.2 if c == "159509" else 1.02
    return etf.PremiumQuote(
        c,
        "测试",
        price,
        2.0 if c == "159509" else 1.0,
        10.0 if c == "159509" else 2.0,
        as_of=stamp.isoformat(" "),
        prev_close=2.00 if c == "159509" else 1.20,
        amount=51003,
    )


@pytest.fixture
def setup(monkeypatch, tmp_path):
    monkeypatch.setattr(morning, "beijing_now", lambda: NOW)
    write_snapshot(
        tmp_path / "calendar" / "2026-12.json",
        {"days": {"2026-12-25": "1", "2026-12-28": "1", "2026-12-29": "0"}, "refresh_at": 9999999999},
    )
    for c, prior in zip(CODES, (12, 1.5)):
        write_snapshot(tmp_path / "etf" / (c + "-closes.json"), {"2026-12-24": -12, "2026-12-25": prior})
    monkeypatch.setattr(etf, "_tencent", lambda codes: {c: q(c) for c in codes})
    monkeypatch.setattr(etf, "_eastmoney", lambda codes: {})
    monkeypatch.setattr(
        morning,
        "make_daily_card",
        Mock(return_value=("休市｜12/24 纳指100收涨 0.50%\n第二行\n第三行", b"chart")),
    )
    monkeypatch.setattr(morning.time, "sleep", lambda t: pytest.fail("unexpected wait"))
    return Mock(return_value="feishu")


def test_monday_one_combined_card_beginning_after_holiday(setup, tmp_path):
    assert latest_close(NOW) == date(2026, 12, 24)
    for _ in range(2):
        assert morning.run_morning(tmp_path, STOCKS, send=setup) == 0
    assert setup.call_count == 1
    data = setup.call_args.kwargs
    assert (
        data["title"] == "纳指日报" and not data["chart_after_tables"] and data["chart_png"] == b"chart"
    )
    assert data["markdown"].startswith("美东 12/24") and len(data["markdown"].splitlines()) == 3
    (table,) = data["tables"]
    assert table["title"] == "12/28 场内 ETF · 参考溢价"
    assert [col["name"] for col in table["columns"]] == ["name", "premium", "rank20", "rank40"]
    tech, wide = table["rows"]
    assert tech["name"] == "纳指科技ETF\n159509 · 11:00"
    assert tech["premium"] == "+10.00%" and wide["premium"] == "+2.00%"
    assert set(tech) == set(wide) == {"name", "premium", "rank20", "rank40"}
    assert "11:00" in _mobile_stack_table(table)
    assert not any(s in str(table) for s in ("QQQM", "518880"))


@pytest.mark.parametrize(
    "when",
    [
        NOW.replace(hour=5),
        NOW.replace(hour=9, minute=30),
        NOW.replace(minute=29),
        NOW.replace(hour=10, minute=30),
        NOW.replace(hour=10, minute=59),
        NOW.replace(minute=10),
        NOW.replace(day=27),
        NOW.replace(day=29),
    ],
)
def test_no_old_report_or_closed_day(setup, tmp_path, monkeypatch, when):
    monkeypatch.setattr(morning, "beijing_now", lambda: when)
    fetch = Mock(side_effect=AssertionError("unexpected morning quote request"))
    monkeypatch.setattr(morning, "fetch_spot_premiums", fetch)
    assert morning.run_morning(tmp_path, STOCKS, send=setup) == 0
    assert not setup.called and not morning.make_daily_card.called


def test_only_retry_the_missing_11am_quote_then_send_once(setup, tmp_path, monkeypatch):
    calls = []

    def primary(codes):
        calls.append(codes)
        return {c: q(c) if c == CODES[0] or len(calls) > 1 else replace(q(c), amount=0) for c in codes}

    monkeypatch.setattr(etf, "_tencent", primary)
    snooze = Mock()
    monkeypatch.setattr(morning.time, "sleep", snooze)
    morning.run_morning(tmp_path, STOCKS, send=setup)
    assert calls == [set(CODES), {CODES[1]}]
    assert snooze.call_count == 1 and setup.call_count == 1
    assert "待更新" not in str(setup.call_args.kwargs)


def test_pre_1100_uses_second_feed_and_no_fabricated_change(setup, tmp_path, monkeypatch):
    monkeypatch.setattr(
        etf, "_tencent", lambda codes: {c: q(c, NOW - timedelta(seconds=18)) for c in codes}
    )
    secondary = Mock(return_value={c: replace(q(c), prev_close=None) for c in CODES})
    monkeypatch.setattr(etf, "_eastmoney", secondary)
    write_snapshot(tmp_path / "etf" / "159509-closes.json", {"2026-12-24": 9.55})
    morning.run_morning(tmp_path, STOCKS, send=setup)
    secondary.assert_called_once_with(set(CODES))
    row = setup.call_args.kwargs["tables"][0]["rows"][0]
    assert row["premium"] == "+10.00%" and row["rank20"] == "样本不足 0/20"


def test_zero_turnover_and_old_quotes_never_shown(setup, tmp_path, monkeypatch):
    monkeypatch.setattr(morning, "MAX_WAIT_SECONDS", 0)
    monkeypatch.setattr(
        etf,
        "_tencent",
        lambda codes: {
            CODES[0]: replace(q(CODES[0]), amount=0),
            CODES[1]: q(CODES[1], NOW - timedelta(days=3)),
        },
    )
    morning.run_morning(tmp_path, STOCKS, send=setup)
    assert all(
        row["premium"] == row["rank20"] == row["rank40"] == "待更新" and "price" not in row
        for row in setup.call_args.kwargs["tables"][0]["rows"]
    )


def test_no_confirmed_market_no_data_no_push(setup, tmp_path, monkeypatch):
    monkeypatch.setattr(morning, "MAX_WAIT_SECONDS", 0)
    monkeypatch.setattr(morning, "_session_status", lambda *args: None)
    monkeypatch.setattr(etf, "_tencent", lambda codes: {})
    assert morning.run_morning(tmp_path, STOCKS, send=setup) == 1
    setup.assert_not_called()


def test_dry_run_and_failure_no_sent_marker(setup, tmp_path):
    state = tmp_path / "nasdaq_morning.json"
    morning.run_morning(tmp_path, STOCKS, send=setup, dry_run=True)
    assert not setup.called and not state.exists()
    setup.side_effect = TimeoutError()
    with pytest.raises(TimeoutError):
        morning.run_morning(tmp_path, STOCKS, send=setup)
    assert not state.exists()


def test_four_funds_are_visible_once_in_the_configured_order_and_keep_their_curves(
    setup, tmp_path, monkeypatch
):
    funds = {"159941": "广发", "513390": "博时", "159509": "科技", "513650": "南方"}
    monkeypatch.setattr(
        morning, "load_curves", lambda folder, codes, *a, **kw: [{"id": c} for c in codes]
    )
    morning.run_morning(tmp_path, STOCKS, send=setup, funds=funds)
    assert setup.call_count == 1 and morning.make_daily_card.call_args.kwargs["include_sp500"]
    card = setup.call_args.kwargs
    assert not card["chart_after_tables"] and len(card["tables"]) == 2
    for i, t in enumerate(card["tables"]):
        assert len(t["rows"]) == 2 and t["title"].endswith(f"{i + 1}/2")
        for j, r in enumerate(t["rows"]):
            c = list(funds)[2 * i + j]
            assert c in r["name"] and t["curves"][j]["id"] == c and "待更新" not in r["premium"]


def test_odd_number_of_funds_preserves_last_row_even_if_charts_are_unavailable():
    spec = {"rows": [1, 2, 3], "curves": None, "title": "场内溢价"}
    pages = morning.split_tables(spec)
    assert [p["rows"] for p in pages] == [[1, 2], [3]]
    assert all(p["curves"] is None for p in pages)


def test_only_current_premiums_and_no_opening_comparison(setup, tmp_path, monkeypatch):
    funds = {"159941": "广发", "513390": "博时", "159509": "科技", "513650": "南方"}
    fetch = Mock(wraps=morning.fetch_spot_premiums)
    monkeypatch.setattr(morning, "fetch_spot_premiums", fetch)
    for _ in range(2):
        assert morning.run_morning(tmp_path, STOCKS, funds=funds, send=setup) == 0
    assert fetch.call_count == 1 and fetch.call_args.args == (set(funds), NOW, NOW.date())
    assert setup.call_count == 1
    assert not (tmp_path / "nasdaq_open.json").exists()
    for spec in setup.call_args.kwargs["tables"]:
        text = _mobile_stack_table(spec)
        assert text.count("11:00") == 2 and "参考溢价" in text
        assert not any(t in text for t in ("09:30", "10:30", "早盘", "复牌", "未采到", "较早盘"))
        for row in spec["rows"]:
            assert set(row) == {"name", "premium", "rank20", "rank40"}
