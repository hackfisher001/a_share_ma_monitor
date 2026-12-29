from dataclasses import replace

import pandas as pd
import pytest

from src import cn_flow, cn_sse, cn_chart, cn_review, fetch_quotes, reports, notify

DAYS = ["2026-12-" + d for d in ("21", "22", "23", "24", "25", "28", "29")]
CODE = "600036"
SAMPLE = """<div class="m_feed_item" id="item-987">
<div class="m_feed_txt"><a>:招商银行(600036)</a>2026年12月10日公司股东总数为500000户？</div>
<div class="m_feed_detail m_qa">
<a class="ansface" uid="36"></a><div class="m_feed_txt">{answer}</div>
<div class="m_feed_from"><span>2026年12月17日 17:16</span></div></div></div>"""


def answer(text):
    return cn_sse._answers(SAMPLE.format(answer=text), CODE, "36", DAYS[-1])[0]


def snapshot():
    return cn_flow.CnFlowSnapshot("平量", 1, 0, 1, 1, 1, 1234, 557262, -21.33,
                                  holders_as_of="2026-09-30", holder_scope="A股股东",
                                  holder_history=(("2026-06-30", 708390), ("2026-09-30", 557262)))


def test_only_reply_date_of_record_and_matching_population():
    items = answer("截至2026年9月末，本公司普通股股东总数582,672户，其中A股股东557,262户、H股股东25,410户。")
    assert [(r.day, r.scope, r.count) for r in items] == [
        ("2026-09-30", "总股东", 582672), ("2026-09-30", "A股股东", 557262)]
    assert cn_sse.merge_holders(snapshot(), items) == (snapshot(), None)
    fresh = answer("截至2026年11月30日，公司A股股东户数为530,000户。")
    snap, source = cn_sse.merge_holders(snapshot(), fresh)
    assert source.reply == "2026-12-17" and snap.holders_as_of == "2026-11-30"
    assert snap.holders_change_pct == pytest.approx((530000 / 557262 - 1)*100)
    assert len(snap.holder_history) == 3
    total, _ = cn_sse.merge_holders(snapshot(), answer("截至2026-11-30，股东人数为560000名。"))
    assert total.holder_scope == "总股东" and total.holders_change_pct is None
    assert total.holder_history == (("2026-11-30", 560000),)


@pytest.mark.parametrize("reply", ["以定期报告为准", "目前股东总数为123456户", "截至2026年12月31日股东户数为12345户",
    "截至2026年11月31日股东人数为12123人", "截至2026年11月30日，公司H股股东户数为25115户",
    "截至2026年11月30日股东人数约50万户", "截至2026年11月30日，股东户数减少1000户",
    "截至2026年11月30日，机构股东户数为1000户", "截至2026年11月30日，公司股东总数为10000户左右"])
def test_dont_infer_disclosures(reply):
    assert not answer(reply)


def test_wrong_company_and_invalid_html_are_not_a_successful_empty_search():
    with pytest.raises(ValueError):
        cn_sse._answers(SAMPLE, "600900", "36", DAYS[-1])
    with pytest.raises(ValueError):
        cn_sse._answers(SAMPLE, CODE, "900", DAYS[-1])
    with pytest.raises(ValueError):
        cn_sse._answers("<html></html>", CODE, "36", DAYS[-1])
    assert cn_sse._answers('<a class="m_feed_note">近1个月暂无回复</a>', CODE, "36", DAYS[-1]) == ([], 0)


def test_snapshot_is_retained_on_failure_and_not_saved_in_dry_run(monkeypatch, tmp_path):
    items = answer("截至2026年11月底，股东户数为112233户。")
    monkeypatch.setattr(cn_sse, "_query_replies", lambda *a: items)
    assert cn_sse._disclosures(CODE, DAYS[-1], tmp_path, False) == (items, True)
    assert not list(tmp_path.iterdir())
    cn_sse._disclosures(CODE, DAYS[-1], tmp_path, True)
    def fail(*args):
        raise TimeoutError()
    monkeypatch.setattr(cn_sse, "_query_replies", fail)
    assert cn_sse._disclosures(CODE, DAYS[-1], tmp_path, True) == (items, False)


def test_balance_respects_exact_session_denominators():
    h = {day: {CODE: 100 + i} for i, day in enumerate(DAYS)}
    assert cn_sse._balance(DAYS, h, CODE) == cn_sse.Balance(DAYS[-1], 106, 1, 5)
    del h[DAYS[-1]]
    h[DAYS[-2]][CODE] = 0
    assert cn_sse._balance(DAYS, h, CODE) == cn_sse.Balance(DAYS[-2], 0, -104, -100)
    del h[DAYS[0]]
    assert cn_sse._balance(DAYS, h, CODE).five is None
    del h[DAYS[-2]]
    assert cn_sse._balance(DAYS, h, CODE) is None


def test_sse_pages_filter_incorrect_dates(monkeypatch):
    from unittest.mock import Mock
    calls = []
    def request(url, params, **kwargs):
        page = params["pageHelp.pageNo"]
        calls.append(page)
        resp = Mock()
        resp.json.return_value = {"pageHelp": {"pageCount": 2}, "result": [
            {"stockCode": CODE, "rzye": 9900, "opDate": "20261227" if page == 1 else "20261228"}]}
        return resp
    monkeypatch.setattr(cn_sse.requests, "get", request)
    assert cn_sse._balances(DAYS[-2], {CODE}) == {CODE: 9900}
    assert calls == [1, 2]


def test_live_fields_visible_in_table_and_text_only_for_individuals(monkeypatch, tmp_path):
    hist = pd.DataFrame({"date": pd.bdate_range(end=DAYS[-1], periods=121), "close": 10.})
    b = fetch_quotes.QuoteBundle(CODE, "招行", "cn", 10, 10, 12, DAYS[-1], hist, theme="stock")
    e = replace(b, code="510300", theme="etf")
    snap = replace(snapshot(), trend=cn_flow.FlowTrend((10,)*20, (3,)*20, None))
    monkeypatch.setattr(reports, "collect_cn_flows", lambda *a, **k: {CODE: snap, e.code: snap})
    monkeypatch.setattr(reports, "exchange_shares", lambda *a: {})
    def fake(codes, days, folder, save):
        assert codes == [CODE] and days == DAYS and not save
        return ({CODE: cn_sse.Balance(DAYS[-2], 8526427962, -56012613, -546169209)},
                {CODE: (answer("截至2026年11月30日，公司A股股东户数为56,789户。"), True)})
    monkeypatch.setattr(cn_sse, "collect", fake)
    tabs = reports._market_tables("daily", "cn", [b,e], {}, None, sse_folder=tmp_path, save=False)
    assert len(tabs) == 2 and all(len(tab["columns"]) == 6 for tab in tabs)
    lines = cn_chart.rows(tabs[0]["rows"][0]["detail"])
    assert len(lines) == 2 and lines[0].startswith("主力") and lines[1].startswith("小单")
    assert all("近5日" in line and "近20日" in line for line in lines)
    d = tabs[0]["rows"][0]["detail"]
    assert d["financing"] == "12/28 融资余额 85.26亿  日 -5601万  5日 -5.46亿"
    assert "e互动 11/30 A股股东" in d["holders"]
    assert "上证e互动 · 招行 11/30 A股股东 56,789户" in cn_review.highlights(tabs)
    assert "融资余额" not in cn_review.highlights(tabs)
    text = notify._mobile_stack_table(tabs[0])
    assert "主力" in text and "小单" in text
    assert all(k not in text for k in ("融资余额", "股东", "量能", "流出强度", "今日主力"))
    assert "融资余额" not in notify._mobile_stack_table(tabs[1])


def test_financing_threshold_and_no_routine_qa_line():
    row = {"name": "**招行**", "detail": {"out_days": None}}
    tables = [{"kind": "cn_trends", "etf": False, "rows": [row]}]
    for balance in (None, cn_sse.Balance(DAYS[-2], 100, 2, None),
                    cn_sse.Balance(DAYS[-2], 109, 3, 9)):
        cn_review.add_sse(row, balance, None, True)
        assert not cn_review.highlights(tables)
    cn_review.add_sse(row, cn_sse.Balance(DAYS[-2], 90, -3, -10), None, True)
    assert "招行 -10.0%（12/28）" in cn_review.highlights(tables)
    assert "暂无更新" not in cn_review.highlights(tables)
