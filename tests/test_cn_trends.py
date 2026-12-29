"""A-share daily review: genuine session alignment, volumes and mobile fallback."""
from datetime import date
from io import BytesIO

import pandas as pd
import pytest
from PIL import Image

from src import cn_flow, cn_review, cn_shares, fetch_quotes, notify, reports, table_image


def inputs():
    days = pd.bdate_range(end="2026-12-29", periods=121)
    history = pd.DataFrame({"date": days, "close": range(10, 131), "volume": 1000})
    flow = pd.DataFrame({"日期": days, "主力净流入-净额": [-1e8] * 120 + [-3e8],
                         "小单净流入-净额": 5e7, "主力净流入-净占比": -1.0})
    return history, flow


def test_outflows_exclude_today_and_count_true_days():
    hist, flow = inputs()
    t = cn_flow._trend(flow, hist)
    assert t.outflow_rank == 100 and t.five == -7e8 and t.out_days == 5
    assert cn_review._signal(t, 2) == "今日异常流出"
    flow.iloc[-1, 1] = -1e8
    t = cn_flow._trend(flow, hist)
    assert t.outflow_rank == 50 and "价涨" in cn_review._signal(t, 2)
    flow.iloc[-1, 1] = 2e8
    t = cn_flow._trend(flow, hist)
    assert t.outflow_rank is None and t.out_days == 4 and t.five == -2e8
    assert cn_review._signal(t, -1) == "今日流入 · 5日流出"


def test_partial_series_do_not_invent_a_percentile_or_draw_missing_days():
    hist, flow = inputs()
    assert cn_flow._trend(flow.tail(120), hist).outflow_rank is None
    flow.iloc[-8, 1] = float("nan")
    assert len(cn_flow._trend(flow, hist).main) == 5
    flow.iloc[-2, 0] = flow.iloc[-1, 0]
    assert cn_flow._trend(flow, hist) is None
    hist, flow = inputs()
    flow.iloc[-3, 2] = float("nan")
    assert not cn_flow._trend(flow, hist).small
    assert cn_flow._trend(flow, hist).outflow_rank == 100


def test_holder_trend_never_splices_a_and_total():
    rows = [{"END_DATE": "2026-06-30", "HOLDER_TOTAL_NUM": 734097, "HOLDER_A_NUM": 708390},
            {"END_DATE": "2026-09-30", "HOLDER_TOTAL_NUM": 582672, "HOLDER_A_NUM": 557262},
            {"END_DATE": "2026-03-31", "HOLDER_TOTAL_NUM": 617333}]
    a = cn_flow._holder_trend(rows)
    assert a["scope"] == "A股股东" and len(a["history"]) == 2
    assert a["holders_change_pct"] == pytest.approx(-21.33, abs=0.01)
    rows[1]["HOLDER_A_NUM"] = None
    total = cn_flow._holder_trend(rows)
    assert total["holders"] == 582672 and total["scope"] == "总股东" and len(total["history"]) == 3


def test_shares_compare_exact_sessions_and_label_date(monkeypatch):
    hist, _ = inputs()
    days = hist.date.dt.strftime("%Y-%m-%d").tolist()[-7:]
    data = {days[-2]: 1000, days[-3]: 950, days[0]: 1050}
    monkeypatch.setattr(cn_shares, "_sh", lambda day: {"510300": data.get(day)})
    monkeypatch.setattr(cn_shares, "_sz", lambda *args: data)
    changes = cn_shares.exchange_shares(["510300", "159509"], days)
    assert changes["510300"] == changes["159509"] == cn_shares.ShareChange(days[-2], 1000, 50, -50)
    assert cn_shares._units("691,856.41") == 6918564100
    del data[days[-3]]
    assert cn_shares._change(data, days).day_delta is None
    data[days[-1]] = 5000
    assert cn_shares._change(data, days).day_delta is None
    assert not cn_shares._change({days[-3]: 1000}, days)


def test_quote_volume_uses_same_units_without_replacing_final_bar(monkeypatch):
    hist, _ = inputs()
    items = [""] * 31
    items[1], items[3], items[4], items[6], items[30] = "招行", "13", "12", "975413", "20261229161500"
    q = fetch_quotes.parse_tencent_cn_quote('v_sh600036="' + "~".join(items) + '";')
    assert q.volume == 97541300 and q.as_of == date(2026, 12, 29)
    monkeypatch.setattr(fetch_quotes, "lookup_spot_cn_detail", lambda *args: q)
    monkeypatch.setattr(fetch_quotes, "fetch_daily_history_cn", lambda *args: hist.iloc[:-1])
    assert fetch_quotes.build_bundle("600036").hist.volume.iloc[-1] == 97541300
    monkeypatch.setattr(fetch_quotes, "fetch_daily_history_cn", lambda *args: hist)
    assert fetch_quotes.build_bundle("600036").hist.volume.iloc[-1] == 1000
    items[30] = ""
    assert fetch_quotes.parse_tencent_cn_quote('q="' + "~".join(items) + '";').volume is None


def test_complete_card_keeps_three_series_and_text(monkeypatch):
    hist, flow = inputs()
    monkeypatch.setattr(cn_flow, "fetch_fund_flow_df", lambda code: flow)
    snap = cn_flow.build_cn_flow("600036", hist, 130, include_holders=False)
    monkeypatch.setattr(reports, "collect_cn_flows", lambda *a, **kw: {"600036": snap})
    b = fetch_quotes.QuoteBundle(code="600036", name="招商银行", market="cn", theme="stock",
                                 price=130, ma30=115, high_252=130, as_of="2026-12-29", hist=hist)
    tables = reports._market_tables("daily", "cn", [b], {}, None)
    row = tables[0]["rows"][0]
    prices, main, small = row["detail"]["history"]
    assert len(prices) == len(main) == len(small) == 21
    assert main[0] == small[0] == 0 and main[-1] == -22e8 and small[-1] == 10e8
    assert "连续5日" in cn_review.highlights(tables)
    image = Image.open(BytesIO(table_image.render_table_png(tables[0])))
    assert image.width > 1900 and image.width > image.height
    assert [c["name"] for c in tables[0]["columns"]] == [
        "name", "price", "spark", "recent", "position", "flow"
    ]
    assert tables[0]["title"].startswith("A股个股｜按近1月强→弱")
    text = notify._mobile_stack_table(tables[0])
    assert "净流入额" in text and "主力" in text and "小单" in text
    assert "-7.00亿" in text and "history" not in text


def test_wide_report_keeps_all_six_stocks_and_eight_funds_in_two_tables(monkeypatch):
    from src import cn_chart

    hist, flow = inputs()
    monkeypatch.setattr(cn_flow, "fetch_fund_flow_df", lambda code: flow)
    snap = cn_flow.build_cn_flow("600036", hist, 130, include_holders=False)
    items = []
    for i in range(14):
        code = str((600000 if i < 6 else 510000) + i)
        items.append(fetch_quotes.QuoteBundle(
            code=code, name="自选" + str(i), market="cn", theme="stock" if i < 6 else "etf",
            price=130 + i, ma30=115, high_252=145, as_of="2026-12-29", hist=hist))
    monkeypatch.setattr(reports, "collect_cn_flows", lambda *a, **kw: {b.code: snap for b in items})
    shares = cn_shares.ShareChange("2026-12-28", 1e9, 1e6, 0)
    monkeypatch.setattr(reports, "exchange_shares", lambda codes, days: {c: shares for c in codes})
    pages = reports._market_tables("daily", "cn", items, {}, None)
    assert [len(p["rows"]) for p in pages] == [6, 8]
    for page, group in zip(pages, (items[:6], items[6:])):
        assert [r["code"] for r in page["rows"]] == [b.code for b in reversed(group)]
        assert len(page["columns"]) == 6
        assert all(len(r["spark"]["values"]) >= 121 for r in page["rows"])
        detail = page["rows"][0]["detail"]
        lines = cn_chart.rows(detail)
        assert any("20日" in line and "主力" in line for line in lines)
        assert page["columns"][-1]["display_name"] == "净流入额"
        assert len(lines) == 2 and lines[0].startswith("主力") and lines[1].startswith("小单")
        for row in page["rows"]:
            assert row["flow"].splitlines() == cn_chart.rows(row["detail"])
            assert all(tag not in row["flow"] for tag in ("量能", "主力流出", "持有人", "份额", "价格", "净申赎"))
        assert "估算净申赎" not in notify._mobile_stack_table(page)
        assert Image.open(BytesIO(table_image.render_table_png(page))).width > 1900

def test_stock_flows_show_two_periods_and_preserve_missing_values():
    from src import cn_chart
    d = {"issue": "", "five": ["+4.24%", "-15.50亿", "+3.54亿"],
         "twenty": ["+5.69%", "-55.12亿", "—"]}
    assert cn_chart.rows(d) == [
        "主力  近5日 -15.50亿  近20日 -55.12亿", "小单  近5日 +3.54亿  近20日 —"]
    d["issue"] = "资金流向未取得"
    assert cn_chart.rows(d) == ["资金流向未取得"]
