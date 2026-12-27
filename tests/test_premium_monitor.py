"""Exercise targeted quote parsing, failover, alerts and cron boundaries offline."""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta

import pytest

from src import etf_premium as etf, market_days, ops
from src.state import AlertState


NOW = datetime(2026, 12, 25, 10, 15)
CODES = {"159509", "159941"}


def quote(code="159509", at=NOW, pct=10):
    return etf.PremiumQuote(code, "测试", 2 * (1 + pct / 100), 2, pct, as_of=at.isoformat(" "))


def test_stale_symbol_uses_only_fallback_for_missing(monkeypatch):
    called = []
    def primary(codes):
        called.append(codes)
        return {
            "159509": quote(),
            "159941": replace(quote("159941", NOW - timedelta(minutes=8)), prev_close=2.0),
        }
    def secondary(codes):
        called.append(codes)
        return {"159941": replace(quote("159941"), prev_close=2.05)}
    monkeypatch.setattr(etf, "_tencent", primary)
    monkeypatch.setattr(etf, "_eastmoney", secondary)
    out = etf.fetch_spot_premiums(CODES, NOW, NOW.date())
    assert called == [CODES, {"159941"}] and out["159941"].as_of.endswith("10:15:00")
    assert out["159509"].prev_close is None and out["159941"].prev_close == 2.05


def test_disconnects_one_attempt_per_source_no_reuse(monkeypatch):
    calls = []
    def down(codes):
        calls.append(codes)
        raise ConnectionError
    monkeypatch.setattr(etf, "_tencent", lambda c: {code:quote(code) for code in c})
    monkeypatch.setattr(etf, "_eastmoney", down)
    assert len(etf.fetch_spot_premiums(CODES, NOW, NOW.date())) == 2
    monkeypatch.setattr(etf, "_tencent", down)
    assert not etf.fetch_spot_premiums(CODES, NOW, NOW.date())
    assert calls == [CODES, CODES]


@pytest.mark.parametrize("bad", [0, "nan", "inf", -1, None, "--", ""])
def test_bad_number_or_inconsistent_premium_is_unusable(bad):
    row = {"代码":"159941", "最新价":1, "IOPV实时估值":bad}
    assert etf.parse_eastmoney_etf_row(row) is None
    assert etf.parse_eastmoney_etf_row({**row,"IOPV实时估值":1.1,"基金折价率":-9.09}) is None


@pytest.mark.parametrize(("prior", "expected"), [
    ("1.632", 1.632), (None, None), (0, None), (-1, None), ("inf", None),
    ("nan", None), ("--", None), ("1.6%", None),
])
def test_parse_two_providers_same_quote(monkeypatch, prior, expected):
    fields = [""] * 83
    for index,value in {1:"纳指",2:"159941",3:"1.676",30:"20261225161421",37:"101215",
                        61:"ETF",77:"20.01",78:"1.3966",81:"1.2345"}.items():
        fields[index] = value
    if prior is not None:
        fields[4] = str(prior)
    class Response:
        content = ('v_sz159941="' + "~".join(fields) + '";').encode("gbk")
        def raise_for_status(self):
            pass
        def json(self):
            row = dict(f12="159941", f2=1.676, f441=1.3966, f402=-20.01,
                       f297=20261225, f124=1798184061, f6=1012151553)
            if prior is not None:
                row["f18"] = prior
            return {"data":{"diff":[row]}}
    def get(url, **kwargs):
        if "eastmoney.com" in url:
            assert {"f18", "f6", "f2", "f441", "f402"} <= set(kwargs["params"]["fields"].split(","))
        return Response()
    monkeypatch.setattr(etf.requests, "get", get)
    primary,backup = [f(CODES)["159941"] for f in (etf._tencent,etf._eastmoney)]
    assert primary.iopv == backup.iopv == 1.3966
    assert primary.price == backup.price == 1.676
    assert primary.prev_close == backup.prev_close == expected
    assert primary.source == "腾讯行情" and backup.source == "东方财富"
    assert primary.as_of == "2026-12-25 16:14:21"
    assert backup.as_of == "2026-12-25 15:34:21"
    assert round(primary.premium_pct,2) == round(backup.premium_pct,2) == 20.01
    assert primary.amount == pytest.approx(backup.amount,rel=0.0001)
    assert primary.amount == 1012150000 and backup.amount == 1012151553


def test_previous_premium_reads_only_exact_day_without_creating_or_updating_cache(tmp_path):
    day = NOW.date()
    code = "159509"
    path = tmp_path / "etf" / f"{code}-closes.json"
    assert etf.previous_premium(tmp_path, code, day) is None
    assert not list(tmp_path.iterdir())
    market_days.write_snapshot(path, {"2026-12-24": 1.25, "2026-12-28": 2.5})
    saved = path.read_bytes()
    assert etf.previous_premium(tmp_path, code, day) is None
    assert etf.previous_premium(tmp_path, code, day - timedelta(days=1)) == 1.25
    assert etf.previous_premium(tmp_path, "159941", day - timedelta(days=1)) is None
    assert path.read_bytes() == saved
    path.write_text("{", encoding="utf-8")
    assert etf.previous_premium(tmp_path, code, day) is None


@pytest.mark.parametrize(("raw", "expected"), [
    (0, 0.0), (-0.27, -0.27), ("2.07", 2.07), (None, None), (True, None),
    ("nan", None), ("-inf", None), ("inf", None), ("--", None), ("1%2", None),
    (-100, None), (-150.5, None), ([], None), ({}, None),
])
def test_previous_premium_checks_the_value_without_using_an_older_day(tmp_path, raw, expected):
    path = tmp_path / "etf" / "159509-closes.json"
    market_days.write_snapshot(path, {"2026-12-24": 1.25, "2026-12-25": raw})
    assert etf.previous_premium(tmp_path, "159509", NOW.date()) == expected


def test_overnight_and_lunch_do_not_poll_and_weekend_uses_last_close(tmp_path,monkeypatch):
    monkeypatch.setattr(market_days,"trading_day",lambda day,_: day.weekday()<5)
    for hour, minute in [(3,30),(5,30),(11,35),(12,40),(16,10),(23,30)]:
        assert not market_days.premium_scan_time(NOW.replace(hour=hour,minute=minute),tmp_path)
    assert market_days.premium_scan_time(NOW,tmp_path)
    assert market_days.premium_scan_time(NOW.replace(hour=15,minute=5),tmp_path)
    sunday = NOW + timedelta(days=2)
    assert not market_days.premium_scan_time(sunday,tmp_path)
    assert market_days.latest_session(sunday,tmp_path)==NOW.date()
    assert etf._fresh(quote(at=NOW.replace(hour=15)),sunday,NOW.date())
    assert not etf._fresh(quote(),sunday,NOW.date())
    assert not etf._fresh(quote(),NOW+timedelta(days=3),(NOW+timedelta(days=3)).date())
    assert not etf._fresh(quote(at=NOW+timedelta(minutes=3)),NOW,NOW.date())


def test_latest_close_delta_wont_use_intraday_or_same_day(tmp_path,monkeypatch):
    monkeypatch.setattr(etf,"latest_session",lambda now,d: now.date())
    monkeypatch.setattr(etf,"_baseline",lambda *args: None)
    monkeypatch.setattr(etf, "fetch_spot_premiums", lambda codes, now, d: {
        "159509": replace(quote(at=now, pct=now.day), prev_close=2.12),
    })
    def read(time,save=True):
        return etf.collect_premiums({"159509"},tmp_path,now=time,save=save)["159509"]
    assert read(NOW.replace(hour=15)).prev_premium_pct is None
    monday = NOW + timedelta(days=3)
    morning = read(monday)
    assert morning.prev_premium_pct == 25 and morning.prev_close == 2.12
    assert read(monday.replace(hour=16),False).prev_premium_pct==25
    assert read(monday+timedelta(days=1)).prev_day=="2026-12-25"
    assert etf.previous_premium(tmp_path, "159509", monday.date()) is None
    assert read(monday.replace(hour=16)).prev_premium_pct==25
    assert etf.previous_premium(tmp_path, "159509", monday.date()) == 28
    assert read(monday.replace(hour=17)).prev_premium_pct==25
    assert read(monday+timedelta(days=1)).prev_premium_pct==28


def test_only_consecutive_failures_and_recovery_emit(tmp_path):
    sent=[]
    for healthy in [True,False,True,False,False,False,False,True,True]:
        ops.notify_transition(tmp_path,"premium","溢价",healthy=healthy,detail="test",
                              send=lambda **kw:sent.append(kw["title"]), threshold=3)
    assert sent==["溢价异常","溢价已恢复"]


def test_failed_webhook_progress_is_not_lost(tmp_path):
    def fail(**kwargs):
        raise TimeoutError()
    def check(healthy,send,dry_run=False):
        return ops.notify_transition(tmp_path,"scan","心跳",healthy=healthy,detail="test",
                                     send=send,dry_run=dry_run)
    assert not check(False,fail,True)
    assert not list(tmp_path.iterdir())
    with pytest.raises(TimeoutError):
        check(False,fail)
    assert check(False,lambda **kw:None)
    assert not check(False,fail)
    assert check(True,lambda **kw:None)
    assert not check(True,fail)


def test_sunday_gap_in_cron_is_planned(tmp_path):
    state=AlertState(tmp_path/"s.json")
    state.record_scan_health(checked=25,errors=0,alerts=0)
    state._data["health"]["last_scan_at"]="2026-12-26T03:30:40"
    assert ops.heartbeat_markdown(state,pending_count=0,now=datetime(2026,12,27,21))[1]
    assert not ops.heartbeat_markdown(state,pending_count=0,now=datetime(2026,12,28,21))[1]


def test_scans_report_missing_etfs_and_skip_outside_cn_hours(tmp_path, monkeypatch):
    import src.main as main
    import pandas as pd
    from src.fetch_quotes import QuoteBundle
    watchlist=tmp_path/"watch.yaml"
    watchlist.write_text("""notifications: {action_only: true}
recent_pullback: false
intraday_dip: {enabled: false}
stocks:
  - {code: '159509', market: cn, premium: true}
  - {code: '159941', market: cn, premium: true}
""",encoding="utf-8")
    sent, requests=[], []
    now=[NOW]
    hist=pd.DataFrame({"date":pd.date_range(end=NOW.date(),periods=252),"close":[2.2]*252})
    def bundle(code,name,market):
        return QuoteBundle(code=code,name=code,market=market,price=2.2,ma30=2.2,high_252=2.2,
                           as_of="2026-12-25",hist=hist,live=True,prev_close=2.2)
    monkeypatch.setattr(main,"load_dotenv",lambda *a:None)
    monkeypatch.setenv("STATE_FILE",str(tmp_path/"alerts.json"))
    monkeypatch.setattr(main,"beijing_now",lambda:now[0])
    monkeypatch.setattr(market_days,"trading_day",lambda day,d:True)
    monkeypatch.setattr(main,"send_alert",lambda **kw:sent.append(kw["title"]))
    monkeypatch.setattr(main,"build_bundle",bundle)
    monkeypatch.setattr(main,"collect_premiums",lambda codes,*a,**k: requests.append(codes) or {})
    for _ in range(4):
        assert main.run_ma_scan(watchlist)==1
    assert requests==[CODES]*4 and sent==["ETF 溢价监控异常"]
    now[0]=NOW.replace(hour=23)
    assert main.run_ma_scan(watchlist)==0 and requests==[CODES]*4
    assert sent==["ETF 溢价监控异常"]
    now[0]=NOW
    base=etf.PremiumBaseline(10,16,250,p25_pct=6)
    monkeypatch.setattr(main,"collect_premiums",lambda *a,**k: {c:etf.PremiumQuote(
        c,c,2.2,2.0,10,base,as_of=NOW.isoformat(" ")) for c in CODES})
    assert main.run_ma_scan(watchlist)==0
    assert sent==["ETF 溢价监控异常","ETF 溢价监控已恢复"]


@pytest.mark.parametrize(("hour","save","with_extras"), [(10, True, False), (15,True,True),(16,True,True),(16,False,False)])
def test_morning_funds_archive_only_at_close_without_trading_signals(tmp_path, monkeypatch, hour,save,with_extras):
    when=NOW.replace(hour=hour,minute=5)
    extras={"513390","513650"}
    calls=[]
    def prices(codes,now,session):
        calls.append(codes)
        return {c:replace(quote(c,at=now),amount=3456) for c in codes}
    def baseline(code,*args):
        assert code in CODES
        return None
    monkeypatch.setattr(etf,"latest_session",lambda now,folder: now.date())
    monkeypatch.setattr(etf,"fetch_spot_premiums",prices)
    monkeypatch.setattr(etf,"_baseline",baseline)
    out=etf.collect_premiums(CODES,tmp_path,now=when,save=save,archive_codes=extras|CODES)
    assert calls==[CODES|extras if with_extras else CODES]
    assert set(out)==CODES
    for code in extras:
        assert etf.previous_premium(tmp_path,code,when.date())==(10 if with_extras else None)


def test_zero_turnover_fund_does_not_get_an_archived_close(tmp_path,monkeypatch):
    when=NOW.replace(hour=16)
    monkeypatch.setattr(etf,"latest_session",lambda now,folder: now.date())
    monkeypatch.setattr(etf,"fetch_spot_premiums",lambda *a:{
        "513650":replace(quote("513650",at=when),amount=0),
    })
    assert not etf.collect_premiums(set(),tmp_path,now=when,archive_codes={"513650"})
    assert etf.previous_premium(tmp_path,"513650",when.date()) is None
