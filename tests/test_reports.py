"""Report table content and ranking."""

import pandas as pd

from src.fetch_quotes import QuoteBundle
from src.reports import (
    CN_ETF_TITLE,
    CN_STOCK_TITLE,
    _build_tables,
    _row_daily,
    _split_cn_bundles,
    _year_position,
    run_report,
)


def _bundle(name: str, code: str, start: float, end: float) -> QuoteBundle:
    dates = pd.date_range("2025-06-20", periods=300, freq="B")
    closes = [start + (end - start) * i / 299 for i in range(300)]
    hist = pd.DataFrame({"date": dates, "close": closes})
    return QuoteBundle(
        code=code,
        name=name,
        market="cn",
        price=end,
        ma30=float(hist["close"].tail(30).mean()),
        high_252=float(hist["close"].tail(252).max()),
        as_of=str(dates[-1].date()),
        hist=hist,
        theme="stock",
    )


def test_daily_row_omits_code_and_summarizes_horizons():
    bundle = _bundle("测试股票", "600000", 80.0, 120.0)
    row = _row_daily(bundle)

    assert "code" not in row
    assert set(row) == {"name", "price", "spark", "recent", "position"}
    assert len(row["spark"]["values"]) >= 252
    assert len(set(row["spark"]["years"])) == 2
    assert "日 " in row["recent"] and "周 " in row["recent"] and "月 " in row["recent"]
    assert "MA30 " in row["position"] and "一年 " in row["position"]
    assert "年位 " in row["position"] and "距高 " in row["position"]


def test_year_position_uses_one_year_range():
    bundle = _bundle("测试股票", "600000", 80.0, 120.0)
    position, drawdown = _year_position(bundle)

    assert position == 100.0
    assert drawdown == 0.0


def test_split_cn_bundles_into_stocks_and_etfs():
    stock = _bundle("招商银行", "600036", 80.0, 120.0)
    etf = _bundle("沪深300ETF", "510300", 80.0, 110.0)
    etf.theme = "sector_etf"
    gold = _bundle("黄金ETF华安", "518880", 80.0, 105.0)
    gold.theme = "macro"

    stocks, etfs = _split_cn_bundles([stock, etf, gold])

    assert [b.code for b in stocks] == ["600036"]
    assert {b.code for b in etfs} == {"510300", "518880"}


def test_build_tables_can_merge_one_cn_group():
    stock_a = _bundle("偏强", "600001", 80.0, 120.0)
    stock_b = _bundle("偏弱", "600002", 120.0, 90.0)

    tables = _build_tables("daily", [stock_a, stock_b], group_label=CN_STOCK_TITLE)

    assert len(tables) == 1
    assert tables[0]["title"].startswith(f"{CN_STOCK_TITLE}｜按近1月强→弱")
    assert tables[0]["rows"][0]["name"] == "**偏强**"


def test_tables_rank_stronger_recent_performance_first():
    weak = _bundle("偏弱", "600001", 120.0, 90.0)
    strong = _bundle("偏强", "600002", 80.0, 120.0)

    tables = _build_tables("daily", [weak, strong])

    assert [c["name"] for c in tables[0]["columns"]] == [
        "name",
        "price",
        "spark",
        "recent",
        "position",
    ]
    assert tables[0]["rows"][0]["name"] == "**偏强**"
    assert "按近1月强→弱" in tables[0]["title"]


def test_daily_row_annotates_premium_under_price():
    from src.etf_premium import PremiumQuote
    from src.reports import _row_daily, _row_for

    bundle = _bundle("纳指科技ETF", "159509", 2.0, 2.8)
    bundle.theme = "nasdaq_cn"
    premiums = {
        "159509": PremiumQuote("159509", "纳指科技ETF", 2.8, 2.2, 27.3)
    }
    row = _row_for("daily", bundle, premiums)
    assert "溢价 +27.3%" in row["price"]
    # Untagged symbols stay plain.
    plain = _row_for("daily", _bundle("沪深300ETF", "510300", 4.0, 4.6), premiums)
    assert "溢价" not in plain["price"]


def test_run_report_handles_multiple_markets(monkeypatch):
    """Regression: the CN branch used to rebind `stocks` to QuoteBundles, which
    crashed the *next* market's collect_bundles with AttributeError. Only shows
    when one report covers more than one market."""
    import src.reports as reports

    def fake_collect(stocks, market_filter=None):
        theme = "stock" if market_filter == "cn" else "nasdaq_us"
        return [_bundle("测试", "X1", 80.0, 120.0)], []

    monkeypatch.setattr(reports, "collect_bundles", fake_collect)
    monkeypatch.setattr(reports, "collect_cn_flows", lambda *a, **k: {})
    monkeypatch.setattr(reports, "prepare_news_digest", lambda *a, **k: (None, None))
    monkeypatch.setattr(reports, "send_alert", lambda **kw: "feishu")

    watchlist = [
        {"code": "600036", "name": "招商银行", "market": "cn", "theme": "stock"},
        {"code": "QQQM", "name": "纳指100ETF", "market": "us", "theme": "nasdaq_us"},
    ]
    exit_code = run_report(watchlist, "daily", dry_run=True, markets=["cn", "us"])

    assert exit_code == 0


def _mock_reports(monkeypatch):
    import src.reports as reports

    equity = _bundle("招商银行", "600036", 80, 90)
    etf = _bundle("纳指科技ETF", "159509", 3.1, 2.8)
    etf.theme = "nasdaq_cn"
    us = _bundle("纳指100ETF", "QQQM", 90, 100)
    us.theme, us.market = "nasdaq_us", "us"

    def collect(stocks, market_filter=None):
        return ([equity, etf], []) if market_filter == "cn" else ([us], [])

    calls, marks = [], []
    monkeypatch.setattr(reports, "collect_bundles", collect)
    monkeypatch.setattr(reports, "collect_cn_flows", lambda *a, **k: {})
    monkeypatch.setattr(reports, "send_alert", lambda **kw: calls.append(kw) or "feishu")
    monkeypatch.setattr(
        reports, "prepare_news_digest",
        lambda *a, **k: ("新闻标题", lambda: marks.append("sent")),
    )
    return calls, marks


def test_daily_reports_combine_tables_and_only_mark_news_after_sending(monkeypatch):
    from src.etf_premium import PremiumQuote

    calls, marks = _mock_reports(monkeypatch)
    q = PremiumQuote(
        code="159509", name="纳指科技", price=2.8, iopv=2.2, premium_pct=27.27,
        as_of="2025-01-01 15:00:00", source="测试源", amount=456000000,
        prev_premium_pct=28.30, prev_day="2024-12-31",
    )
    run_report(
        [], markets=["cn", "us"], action_markdown="待确认事项",
        premium_codes={"159509", "159941"}, premiums={"159509": q},
    )
    assert marks == ["sent", "sent"]
    assert len(calls) == 2
    cn, us = calls
    assert len(cn["tables"]) == 2 and len(us["tables"]) == 1
    assert cn["tables"][0]["title"].startswith(CN_STOCK_TITLE)
    assert cn["tables"][1]["title"].startswith(CN_ETF_TITLE)
    assert "1 涨 · 1 跌" in cn["markdown"]
    assert "招商银行 +" in cn["markdown"] and "纳指科技ETF -" in cn["markdown"]
    # A stale premium must appear neither in the body nor under a newer price.
    assert cn["tables"][1]["rows"][0]["price"] == "2.800"
    assert "溢价" not in cn["markdown"] and "测试源" not in cn["markdown"]
    assert "待确认事项" in cn["markdown"] and "待确认事项" not in us["markdown"]
    assert "溢价" not in us["markdown"]
    assert all(c["footer_markdown"] == "新闻标题" for c in calls)
    assert all("股息率" not in c["markdown"] for c in calls)


def test_cn_daily_keeps_matching_premium_only_in_etf_table(monkeypatch):
    from src.etf_premium import PremiumQuote

    calls, _ = _mock_reports(monkeypatch)
    day = _bundle("纳指科技ETF", "159509", 3.1, 2.8).as_of
    q = PremiumQuote(code="159509", name="纳指科技ETF", price=2.8, iopv=2.2,
                     premium_pct=27.27, as_of=f"{day} 15:00:00", source="测试源")
    run_report([{"code": "159509", "premium": True}], markets=["cn"], premiums={"159509": q})
    assert len(calls) == 1
    card = calls[0]
    assert card["tables"][1]["rows"][0]["price"] == "2.800\n溢价 +27.3%"
    assert all(word not in card["markdown"] for word in ("溢价", "参考净值", "测试源", "27.27%"))


def test_send_failure_and_dry_run_leave_news_unmarked(monkeypatch):
    import pytest
    import src.reports as reports

    calls, marks = _mock_reports(monkeypatch)
    run_report([], markets=["cn"], dry_run=True)
    assert not calls and not marks

    def fail(**kw):
        raise RuntimeError("reject")

    monkeypatch.setattr(reports, "send_alert", fail)
    with pytest.raises(RuntimeError, match="reject"):
        run_report([], markets=["cn"])
    assert not marks


def test_weekly_is_unavailable_including_manual_requests(monkeypatch):
    import pytest
    calls, marks = _mock_reports(monkeypatch)
    with pytest.raises(ValueError, match="未知报告类型"):
        run_report([], "weekly", markets=["cn", "us"])
    assert not calls and not marks


def test_monthly_report_unavailable(monkeypatch):
    import pytest
    calls, marks = _mock_reports(monkeypatch)
    with pytest.raises(ValueError, match="未知报告类型"):
        run_report([], "monthly", markets=["cn", "us"])
    assert not calls and not marks


def test_all_missing_market_still_reports_data_failure(monkeypatch):
    import src.reports as reports

    calls, marks = _mock_reports(monkeypatch)
    monkeypatch.setattr(reports, "collect_bundles", lambda *a, **k: ([], ["cn:600036"]))
    assert run_report([], markets=["cn"]) == 1
    assert len(calls) == 1 and "行情缺失" in calls[0]["markdown"]
    assert "cn:600036" in calls[0]["markdown"] and not marks


def test_daily_market_cards_keep_qqqm_and_news_without_an_extra_nasdaq_card(monkeypatch):
    calls, marks = _mock_reports(monkeypatch)
    assert run_report([], markets=["cn", "hk", "us", "us"]) == 0
    cn, hk, us = calls
    assert "美股" in us["title"] and us["markdown"].startswith("**美股")
    assert us["tables"][0]["rows"][0]["name"] == "**纳指100ETF**"
    for card in (cn, hk, us):
        assert "持仓日报" in card["title"] and "chart_png" not in card
        assert card["footer_markdown"] == "新闻标题" and card["tables"]
    assert marks == ["sent"] * 3


def test_us_daily_dry_run_only_previews_holdings(monkeypatch, caplog):
    import logging

    calls, marks = _mock_reports(monkeypatch)
    with caplog.at_level(logging.INFO):
        assert run_report([], markets=["us"], dry_run=True) == 0
    assert not calls and not marks
    previews = [msg for msg in caplog.messages if msg.startswith("[dry-run]")]
    assert len(previews) == 1
    assert "持仓日报" in previews[0] and "新闻标题" in previews[0]
    assert "纳指日报" not in caplog.text


def _mock_nasdaq_commands(monkeypatch, tmp_path):
    import sys
    from types import SimpleNamespace
    from unittest.mock import Mock

    import src.main as main

    module = SimpleNamespace(
        make_daily_card=Mock(return_value=("纳指收盘复盘", b"chart")),
        watch=Mock(return_value=3),
        run_morning=Mock(return_value=4),
    )
    monkeypatch.setitem(sys.modules, "src.nasdaq_watch", module)
    monkeypatch.setitem(sys.modules, "src.nasdaq_morning", module)
    monkeypatch.setattr(main, "ROOT", tmp_path)
    monkeypatch.setattr(main, "load_dotenv", lambda _: monkeypatch.setenv("STATE_FILE", "custom/state.json"))
    monkeypatch.setattr(main, "send_alert", Mock(side_effect=AssertionError("unexpected real send")))
    monkeypatch.setattr(main, "run_ma_scan", Mock(side_effect=AssertionError("unexpected regular scan")))
    monkeypatch.setattr(main, "run_report", Mock(return_value=0))
    monkeypatch.setattr(main, "collect_premiums", Mock(return_value={}))
    return main, module


def test_nasdaq_watch_command_is_standalone(monkeypatch, tmp_path):
    import pytest

    main, module = _mock_nasdaq_commands(monkeypatch, tmp_path)
    monkeypatch.setattr("sys.argv", ["monitor", "--nasdaq-watch", "--dry-run"])
    with pytest.raises(SystemExit) as exit_info:
        main.main()
    assert exit_info.value.code == 3
    module.watch.assert_called_once_with(tmp_path / "custom", send=main.send_alert, dry_run=True)
    module.make_daily_card.assert_not_called()
    module.run_morning.assert_not_called()
    main.run_report.assert_not_called()


def test_morning_command_only_runs_nasdaq_with_selected_watchlist(monkeypatch, tmp_path):
    import pytest

    main, module = _mock_nasdaq_commands(monkeypatch, tmp_path)
    custom = tmp_path / "custom-watch.yaml"
    custom.write_text('stocks:\n  - {market: cn, code: "159509", premium: true}\n  - {market: us, code: QQQM}\n')
    stocks = [{"market": "cn", "code": "159509", "premium": True}, {"market": "us", "code": "QQQM"}]
    for dry_run in (False, True):
        args = ["monitor", "--nasdaq-morning", "-c", str(custom)]
        if dry_run:
            args.append("--dry-run")
        monkeypatch.setattr("sys.argv", args)
        module.run_morning.reset_mock()
        with pytest.raises(SystemExit) as result:
            main.main()
        assert result.value.code == 4
        module.run_morning.assert_called_once_with(
            tmp_path / "custom", stocks, send=main.send_alert, dry_run=dry_run, funds={}
        )
    module.watch.assert_not_called()
    module.make_daily_card.assert_not_called()
    main.run_report.assert_not_called()
    main.run_ma_scan.assert_not_called()
    main.collect_premiums.assert_not_called()


def test_ordinary_reports_never_trigger_nasdaq_review(monkeypatch, tmp_path):
    import pytest

    main, module = _mock_nasdaq_commands(monkeypatch, tmp_path)
    (tmp_path / "watchlist.yaml").write_text(
        'stocks:\n  - {market: cn, code: "600036"}\n  - {market: us, code: QQQM}\n'
    )
    for args, markets in (
        (["--report", "daily", "--market", "us"], ["us"]),
        (["--report", "daily", "--market", "cn"], ["cn"]),
        (["--report", "daily", "--market", "cn,us"], ["cn", "us"]),
        (["--report", "daily", "--market", "all"], None),
        (["--digest"], None),
    ):
        main.run_report.reset_mock()
        monkeypatch.setattr("sys.argv", ["monitor", *args])
        with pytest.raises(SystemExit) as result:
            main.main()
        assert result.value.code == 0
        main.run_report.assert_called_once()
        params = main.run_report.call_args.kwargs
        assert params["markets"] == markets
        assert "us_review" not in params and "us_chart_png" not in params
    module.make_daily_card.assert_not_called()
    module.run_morning.assert_not_called()
    module.watch.assert_not_called()
    main.run_ma_scan.assert_not_called()


def test_installer_schedules_one_morning_run_and_retains_us_jobs():
    from pathlib import Path

    script = (Path(__file__).resolve().parents[1] / "scripts" / "install_aliyun.sh").read_text()
    jobs = [line for line in script.splitlines() if "./scripts/run_once.sh" in line and "cron.log" in line]
    morning = [line for line in jobs if "--nasdaq-morning" in line]
    assert len(morning) == 1 and morning[0].startswith('echo "0 11 * * 1-5 cd ')
    assert not any("--nasdaq-open" in line for line in jobs)
    reports = [line for line in jobs if "--report daily --market us" in line]
    assert len(reports) == 1 and reports[0].startswith('echo "30 5 * * 2-6 cd ')
    assert sum("--nasdaq-watch" in line for line in jobs) == 2
