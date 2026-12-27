"""Volume move labels + fund-flow cell formatting."""

import pandas as pd

from src.cn_flow import (
    CnFlowSnapshot,
    RetailDumpConfig,
    classify_retail_stance,
    classify_volume_move,
    day_change_pct,
    looks_like_cn_etf,
)


def _hist(closes: list[float], volumes: list[float]) -> pd.DataFrame:
    n = len(closes)
    return pd.DataFrame(
        {
            "date": pd.date_range("2026-01-01", periods=n, freq="B"),
            "close": closes,
            "volume": volumes,
        }
    )


def test_volume_down_high_is_fangliang():
    # 20 quiet days then a spike down day
    closes = [10.0] * 20 + [9.5]
    volumes = [100.0] * 20 + [200.0]
    label, ratio = classify_volume_move(_hist(closes, volumes), -5.0)
    assert label == "放量下跌"
    assert ratio is not None and ratio >= 1.3


def test_volume_down_low_is_suoliang():
    closes = [10.0] * 20 + [9.7]
    volumes = [100.0] * 20 + [50.0]
    label, ratio = classify_volume_move(_hist(closes, volumes), -3.0)
    assert label == "缩量下跌"
    assert ratio is not None and ratio <= 0.7


def test_volume_up_high_is_fangliang_up():
    closes = [10.0] * 20 + [10.5]
    volumes = [100.0] * 20 + [180.0]
    label, _ = classify_volume_move(_hist(closes, volumes), 5.0)
    assert label == "放量上涨"


def test_day_change_pct():
    hist = _hist([10.0, 11.0], [1.0, 1.0])
    assert abs(day_change_pct(hist, 11.0) - 10.0) < 1e-6


def test_etf_codes_detected():
    assert looks_like_cn_etf("515980")
    assert looks_like_cn_etf("159509")
    assert looks_like_cn_etf("588000")
    assert not looks_like_cn_etf("600036")
    assert not looks_like_cn_etf("601899")


def test_cell_text_includes_retail_and_holders():
    snap = CnFlowSnapshot(
        volume_label="缩量下跌",
        volume_ratio=0.6,
        change_pct=-1.2,
        main_net_pct=-3.5,
        big_net_pct=-2.0,
        retail_net_pct=4.1,
        main_net_amt=-1.2e8,
        holders=708390,
        holders_change_pct=19.8,
    )
    text = snap.cell_text()
    assert "缩量下跌" in text
    assert "小单+4.1%" in text
    assert "大单-2.0%" in text
    assert "股东70.8万户" in text
    assert "+19.8%" in text


def test_cell_text_says_retail_selling():
    snap = CnFlowSnapshot(
        volume_label="缩量下跌",
        volume_ratio=0.6,
        change_pct=-1.2,
        main_net_pct=None,
        big_net_pct=None,
        retail_net_pct=-2.4,
        main_net_amt=None,
        holders=None,
        holders_change_pct=None,
        retail_stance="dump",
        retail_stance_label="近5日小单净流出较多",
        retail_week_mean=-2.5,
        retail_outflow_days=3,
    )
    text = snap.cell_text()
    assert "近5日小单净流出较多" in text
    assert "均-2.5%" in text
    assert "3日净流出" in text
    assert "可买" not in text


def test_retail_stance_says_buy_or_sell():
    cfg = RetailDumpConfig()
    stance, label, mean, days = classify_retail_stance(
        [-3.0, -2.5, -4.0, -1.5, -2.2],
        cfg=cfg,
    )
    assert stance == "dump"
    assert "小单净流出" in label
    assert "可买" not in label
    assert mean is not None and mean < -2.0
    assert days == 5

    # 股价涨不改变「净流出」判断：只看资金流向
    stance2, label2, _, _ = classify_retail_stance(
        [-3.0, -2.5, -4.0, -1.5, -2.2],
        week_change_pct=+3.0,
        cfg=cfg,
    )
    assert stance2 == "dump"
    assert "小单净流出" in label2

    buy, buy_label, _, _ = classify_retail_stance(
        [2.0, 1.8, 3.1, 1.6, 2.2],
        cfg=cfg,
    )
    assert buy == "buyish"
    assert "小单净流入" in buy_label


def test_fetch_holder_count_zijin_via_f10():
    """紫金在旧 RPT_HOLDERNUM_DET 为空，应能从 F10 接口拿到户数。"""
    from src.cn_flow import fetch_holder_count

    out = fetch_holder_count("601899")
    assert out is not None
    assert out["holders"] and out["holders"] > 100_000
    assert out["as_of"]


def test_cell_text_fund_holder_structure():
    snap = CnFlowSnapshot(
        volume_label="放量下跌",
        volume_ratio=1.5,
        change_pct=-2.0,
        main_net_pct=-0.8,
        big_net_pct=-0.9,
        retail_net_pct=1.6,
        main_net_amt=None,
        holders=None,
        holders_change_pct=None,
        fund_retail_pct=66.06,
        fund_inst_pct=2.91,
        fund_shares=6_621_564_118,
        fund_as_of="2026-06-30",
    )
    text = snap.cell_text()
    assert "个人66.1%" in text
    assert "机构2.9%" in text
    assert "66.22亿份" in text
    assert "股东" not in text


def _flow(hist):
    return pd.DataFrame({
        "日期": hist["date"].dt.date,
        "主力净流入-净占比": 2.2,
        "超大单净流入-净占比": 2.0,
        "大单净流入-净占比": 0.2,
        "小单净流入-净占比": -2.3,
    })


def test_missing_flow_keeps_valid_volume_and_holder_date(monkeypatch):
    from src import cn_flow
    hist = _hist([10] * 21, [100] * 20 + [200])

    def fail(code):
        raise ConnectionError()

    monkeypatch.setattr(cn_flow, "fetch_fund_flow_df", fail)
    monkeypatch.setattr(cn_flow, "fetch_holder_count", lambda c: {"as_of": "2025-12-31", "holders": 1234})
    snapshot = cn_flow.build_cn_flow("601899", hist, 9.5)
    text = snapshot.cell_text()
    assert "资金流向未取得" in text and "放量下跌" in text
    assert "股东1234户（2025-12-31）" in text
    assert "观望" not in text and not snapshot.retail_stance


def test_missing_date_or_stale_or_future_flow_does_not_classify(monkeypatch):
    from src import cn_flow
    hist = _hist([10] * 21, [100] * 21)
    for day in (None, pd.NaT, "2025-12-30", "2026-02-01", "无日期"):
        df = _flow(hist)
        df.loc[df.index[-1], "日期"] = day
        monkeypatch.setattr(cn_flow, "fetch_fund_flow_df", lambda c: df)
        snapshot = cn_flow.build_cn_flow("600036", hist, 10, include_holders=False)
        assert snapshot.main_net_pct is None and snapshot.retail_net_pct is None
        assert "资金流向未取得" in snapshot.cell_text()
        assert "小单" not in snapshot.cell_text() and snapshot.retail_week_mean is None


def test_partial_week_keeps_current_flow_without_guessing_stance(monkeypatch):
    from src import cn_flow
    hist = _hist([10] * 21, [100] * 21)
    for mode in ("gap", "missing", "duplicate"):
        df = _flow(hist)
        if mode == "gap":
            df = df.drop(index=18)
        elif mode == "duplicate":
            df.loc[18, "日期"] = df.loc[17, "日期"]
        else:
            df.loc[18, "小单净流入-净占比"] = float("nan")
        monkeypatch.setattr(cn_flow, "fetch_fund_flow_df", lambda c: df)
        snapshot = cn_flow.build_cn_flow("600036", hist, 10, include_holders=False)
        text = snapshot.cell_text()
        assert "小单-2.3%" in text and "小单历史不足" in text
        assert snapshot.retail_week_mean is None and snapshot.retail_stance == "insufficient"
        assert "观望" not in text and "均" not in text


def test_complete_week_preserves_date_and_distinct_order_sizes(monkeypatch):
    from src import cn_flow
    hist = _hist([10] * 21, [100] * 21)
    monkeypatch.setattr(cn_flow, "fetch_fund_flow_df", lambda c: _flow(hist))
    snapshot = cn_flow.build_cn_flow("600036", hist, 10, include_holders=False)
    text = snapshot.cell_text()
    assert str(hist["date"].iloc[-1].date()) in text
    assert "主力+2.2%" in text and "大单+0.2%" in text and "小单-2.3%" in text
    assert "近5日小单净流出较多" in text and "散户" not in text
    off = cn_flow.build_cn_flow(
        "600036", hist, 10, include_holders=False, retail_cfg=RetailDumpConfig(enabled=False)
    )
    assert not off.retail_stance and "近5日" not in off.cell_text()


def test_old_history_and_old_flow_together_are_not_current(monkeypatch):
    from types import SimpleNamespace
    from src import cn_flow

    hist = _hist([10] * 22, [100] * 22)
    bars = {"600036": hist, "601899": hist.iloc[:-1]}
    bundles = [
        SimpleNamespace(market="cn", code=code, hist=frame, price=10,
                        as_of=str(frame["date"].iloc[-1].date()))
        for code, frame in bars.items()
    ]
    monkeypatch.setattr(cn_flow, "fetch_fund_flow_df", lambda c: _flow(bars[c]))
    flows = cn_flow.collect_cn_flows(bundles, sleep_s=0, include_holders=False)
    assert flows["600036"].retail_stance == "dump"
    assert "资金流向未取得" in flows["601899"].cell_text()
    assert "量能未取得" in flows["601899"].cell_text()


def test_insufficient_small_order_history_never_becomes_neutral():
    for series in ([], [1.1] * 4, [1.1] * 4 + [float("inf")], [1.1] * 4 + [float("nan")]):
        status, label, mean, _ = classify_retail_stance(series)
        assert status == "insufficient" and "历史不足" in label and mean is None


def test_missing_volume_never_falls_back_to_prior_day():
    hist = _hist([10] * 22, [100] * 20 + [220, float("nan")])
    assert classify_volume_move(hist, -2) == ("量能未取得", None)
    assert classify_volume_move(hist.iloc[:18], -2) == ("量能历史不足", None)
    assert classify_volume_move(hist.iloc[:-1], None) == ("量能未取得", None)
