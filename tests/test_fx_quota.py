"""FX / QDII quota：只认官方口径变动。"""

from datetime import datetime, timedelta, timezone

import pytest

from src import fx_quota
from src.fx_quota import (
    FxQuotaConfig,
    extract_signals,
    filter_new_signals,
    run_fx_quota_check,
    seed_fund_baseline,
    status_markdown,
)


class _FakeState:
    def __init__(self) -> None:
        self._marks: dict[str, dict] = {}

    def pullback_mark(self, key: str) -> dict:
        return dict(self._marks.get(key) or {})

    def mark_pullback(self, key: str, price: float) -> None:
        from datetime import date

        self._marks[key] = {"date": date.today().isoformat(), "price": float(price)}


def test_media_news_ignored():
    payload = {
        "signals": [
            {
                "kind": "nasdaq_open",
                "date": "2026-09-21",
                "title": "纳指基金放宽限购 基民纷纷拼手速",
                "url": "http://example.com/a",
            },
            {
                "kind": "fund_limit",
                "date": "2026-10-19",
                "title": "郑希旗下QDII基金，重新开门迎客",
                "url": "http://example.com/b",
            },
        ],
        "maxsgRaises": [],
        "changes": [],
        "safe": {
            "asOf": "2026年9月末",
            "prevAsOf": "2026年8月末",
            "totalDeltaUsd": 0,
            "totals": {"total": 1830.09, "securities": 1010},
        },
    }
    assert extract_signals(payload) == []


def test_official_safe_expand_and_maxsg():
    payload = {
        "signals": [
            {
                "kind": "nasdaq_open",
                "date": "2026-09-21",
                "title": "媒体报道应被忽略",
                "url": "http://example.com/a",
            }
        ],
        "maxsgRaises": [
            {
                "code": "000834",
                "name": "大成纳斯达克100",
                "prevMaxsg": 10,
                "maxsg": 100,
            }
        ],
        "changes": [
            {
                "action": "新进",
                "name": "噪声机构",
                "deltaUsd": 5.8,
                "quotaUsd": 5.8,
            },
            {
                "action": "扩容",
                "name": "华夏基金管理有限公司",
                "deltaUsd": 5.0,
                "quotaUsd": 69.5,
                "approveDate": "2026-08-26",
            },
        ],
        "safe": {
            "asOf": "2026年9月末",
            "prevAsOf": "2026年8月末",
            "totalDeltaUsd": 0,
            "totals": {"total": 1830.09, "securities": 1010},
            "pdfUrl": "http://example.com/p.pdf",
        },
    }
    sigs = extract_signals(payload)
    kinds = {s.kind for s in sigs}
    assert kinds == {"maxsg", "safe_table"}
    assert not any("噪声机构" in s.title for s in sigs)
    assert not any("媒体" in s.title for s in sigs)


def test_total_increase_emits_safe_table():
    payload = {
        "signals": [],
        "maxsgRaises": [],
        "changes": [],
        "safe": {
            "asOf": "2026年10月末",
            "prevAsOf": "2026年9月末",
            "totalDeltaUsd": 12.5,
            "totals": {"total": 1842.59},
            "pdfUrl": None,
        },
    }
    sigs = extract_signals(payload)
    assert len(sigs) == 1
    assert sigs[0].kind == "safe_table"
    assert "+12.50" in sigs[0].title


def test_cooldown_suppresses_repeat():
    state = _FakeState()
    payload = {
        "signals": [],
        "maxsgRaises": [
            {"code": "000834", "name": "大成纳斯达克100", "prevMaxsg": 10, "maxsg": 100}
        ],
        "changes": [],
        "safe": {"totals": {}, "totalDeltaUsd": 0},
    }
    sigs = extract_signals(payload)
    assert len(sigs) == 1
    fresh = filter_new_signals(sigs, state, cooldown_days=7, force=False)
    assert len(fresh) == 1
    state.mark_pullback(f"fx:{sigs[0].fingerprint}", 0.0)
    again = filter_new_signals(sigs, state, cooldown_days=7, force=False)
    assert again == []


def test_status_markdown_has_total():
    md = status_markdown(
        {
            "safe": {
                "asOf": "2026年9月末",
                "totals": {"total": 1830.09, "securities": 1010},
                "totalDeltaUsd": 0,
            },
            "signals": [],
            "maxsgRaises": [],
            "changes": [],
        },
        dashboard_url="http://example.com/fx",
    )
    assert "1830.09" in md
    assert "媒体消息不推送" in md


def test_config_defaults_no_scan():
    cfg = FxQuotaConfig.from_dict({})
    assert cfg.with_scan is False
    assert cfg.cooldown_days == 7


def test_safe_table_does_not_repeat_after_seven_days():
    state = _FakeState()
    payload = {"safe": {"prevAsOf": "2026年8月末", "asOf": "2026年9月末",
                        "totalDeltaUsd": 3, "totals": {"total": 1803}}}
    signals = extract_signals(payload)
    state._marks[f"fx:{signals[0].fingerprint}"] = {"date": "2020-01-01"}
    assert not filter_new_signals(signals, state, cooldown_days=7)
    payload["safe"].update(prevAsOf="2026年9月末", asOf="2026年10月末")
    assert filter_new_signals(extract_signals(payload), state, cooldown_days=7)


def test_malformed_data_does_not_create_fake_expansion():
    payload = {
        "safe": {"prevAsOf": "2026年9月末", "asOf": "2026年9月末",
                 "totalDeltaUsd": 3, "totals": {"total": 1803}},
        "changes": [
            None, {"name": "异常", "action": "扩容", "quotaUsd": 10, "deltaUsd": "NaN"},
            {"name": "异常", "action": "扩容", "quotaUsd": 10, "deltaUsd": 12},
            {"name": "异常", "action": "扩容", "quotaUsd": None, "deltaUsd": 10},
        ],
    }
    assert not extract_signals(payload)


@pytest.mark.parametrize("payload", [
    {}, {"refreshing": True, "safe": {"asOf": "2026年9月末"}},
    {"error": "timeout", "safe": {"asOf": "2026年9月末"}},
])
def test_fetch_error_not_reported_as_no_change(monkeypatch, payload, tmp_path):
    state = _FakeState()
    state.path = tmp_path / "alert_state.json"
    monkeypatch.setattr(fx_quota, "_get_json", lambda *a, **kw: payload)
    n, status = run_fx_quota_check(FxQuotaConfig(refresh=False), state)
    assert n == -1 and "无法判断" in status
    assert not state._marks


def _fund(n=1, **fields):
    row = {"code": f"{n:06d}", "name": f"基金{n}", "exchange": False,
           "sgzt": "限大额", "maxsg": 10, "status": "limited", "buyable": True,
           "currency": "CNY"}
    return dict(row, **fields)


def _updated(offset=0):
    return (datetime.now(timezone.utc) + timedelta(seconds=offset)).isoformat(timespec="milliseconds")


@pytest.fixture
def market(monkeypatch, tmp_path):
    state = _FakeState()
    state.path = tmp_path / "alert_state.json"
    sent = []
    replies = {
        "fx": {"safe": {"asOf": "2026年9月末", "totalDeltaUsd": 0}, "updatedAt": _updated(),
               "maxsgRaises": [{"code": "000001", "prevMaxsg": 10, "maxsg": 100}]},
        "nasdaq": {"market": {"id": "nasdaq", "label": "纳指", "nameKeys": []},
                   "updatedAt": _updated(), "funds": [_fund()]},
        "spx": {"market": "spx", "updatedAt": _updated(), "funds": [_fund(888)]},
    }

    def fake_get(url, timeout):
        return replies["fx" if url.endswith("fx-quota") else url.split("=")[-1]]

    monkeypatch.setattr(fx_quota, "_get_json", fake_get)
    monkeypatch.setattr(fx_quota, "_post", lambda *a, **kw: pytest.fail("不应刷新"))
    monkeypatch.setattr("src.notify.send_alert", lambda **kw: sent.append(kw))
    return FxQuotaConfig(refresh=False), state, replies, sent


def test_snapshot_accepts_object_and_legacy_market_but_rejects_mismatch(market):
    cfg, state, replies, sent = market
    assert seed_fund_baseline(cfg, state, do_refresh=False) == {"nasdaq": 1, "spx": 1}
    replies["nasdaq"]["market"] = {"id": "spx"}
    assert run_fx_quota_check(cfg, state)[0] == -1
    assert not sent


def test_silent_on_no_change_and_dry_run_doesnt_ack(market):
    cfg, state, replies, sent = market
    path = state.path.with_name("fx_quota_snapshot.json")
    assert run_fx_quota_check(FxQuotaConfig(), state, dry_run=True) == (0, None)
    assert not path.exists()
    assert run_fx_quota_check(cfg, state) == (0, None)
    before = path.read_bytes()
    replies["nasdaq"].update(updatedAt=_updated(1), funds=[_fund(maxsg=100)])
    assert run_fx_quota_check(cfg, state, dry_run=True)[0] == 1
    assert run_fx_quota_check(cfg, state, send=False)[0] == 1
    assert not sent and not state._marks and path.read_bytes() == before
    assert run_fx_quota_check(cfg, state)[0] == 1
    assert run_fx_quota_check(cfg, state) == (0, None)
    assert len(sent) == 1 and "10.00 → 100.00 元" in sent[0]["markdown"]


def test_delivery_retry_only_unacknowledged_batch(market, monkeypatch):
    cfg, state, replies, sent = market
    replies["nasdaq"]["funds"] = [_fund(i) for i in range(1, 14)]
    assert seed_fund_baseline(cfg, state, do_refresh=False) == {"nasdaq": 13, "spx": 1}
    replies["nasdaq"].update(updatedAt=_updated(1), funds=[_fund(i, maxsg=100) for i in range(1, 14)])

    def send(**kw):
        sent.append(kw)
        if len(sent) == 2:
            raise RuntimeError("network error")

    monkeypatch.setattr("src.notify.send_alert", send)
    with pytest.raises(RuntimeError):
        run_fx_quota_check(cfg, state)
    assert run_fx_quota_check(cfg, state)[0] == 1
    assert sent[1] == sent[2]
    assert "000013" in sent[2]["markdown"]


def test_resume_even_if_cap_did_not_increase_and_repeated_pause(market):
    cfg, state, replies, sent = market
    paused = _fund(status="paused", sgzt="暂停申购", buyable=False, maxsg=0.01, currency="USD")
    opened = _fund(status="open", sgzt="开放申购", maxsg=None, currency="USD")
    replies["nasdaq"]["funds"] = [paused]
    seed_fund_baseline(cfg, state, do_refresh=False)
    for i, (row, n) in enumerate([(opened, 1), (opened, 0), (paused, 0), (opened, 1)], 1):
        replies["nasdaq"].update(updatedAt=_updated(i), funds=[row])
        assert run_fx_quota_check(cfg, state)[0] == n
    assert len(sent) == 2
    assert "恢复申购（开放申购，限额请核实）" in sent[0]["markdown"]


@pytest.mark.parametrize("fields", [
    {"currency": "USD", "maxsg": 100}, {"exchange": True, "maxsg": 100},
    {"maxsg": None}, {"maxsg": 0}, {"maxsg": "NaN"}, {"maxsg": 5},
    {"maxsg": 100, "buyable": False}, {"status": "unknown", "maxsg": 100},
    {"sgzt": "暂停申购", "status": "paused", "buyable": False, "maxsg": 100},
])
def test_missing_suspended_changed_currency_or_smaller_doesnt_alert(market, fields):
    cfg, state, replies, sent = market
    seed_fund_baseline(cfg, state, do_refresh=False)
    replies["nasdaq"].update(updatedAt=_updated(1), funds=[_fund(**fields), _fund(88)])
    assert run_fx_quota_check(cfg, state) == (0, None)
    assert not sent


@pytest.mark.parametrize("limit", [None, 100_000_000_000])
def test_open_is_not_claimed_unlimited(market, limit):
    cfg, state, replies, sent = market
    seed_fund_baseline(cfg, state, do_refresh=False)
    replies["nasdaq"].update(updatedAt=_updated(1), funds=[_fund(sgzt="开放申购", maxsg=limit)])
    assert run_fx_quota_check(cfg, state)[0] == 1
    md = sent[0]["markdown"]
    assert "限大额 → 开放申购，限额请核实" in md
    assert "无限制" not in md and "100000000000" not in md


def test_stale_market_does_not_block_another_market_or_advance_baseline(market):
    cfg, state, replies, sent = market
    seed_fund_baseline(cfg, state, do_refresh=False)
    replies["nasdaq"].update(updatedAt=_updated(-90000), funds=[_fund(maxsg=1000)])
    replies["spx"].update(updatedAt=_updated(1), funds=[_fund(888, maxsg=100)])
    assert run_fx_quota_check(cfg, state)[0] == -1
    assert len(sent) == 1 and "000888" in sent[0]["markdown"]
    replies["nasdaq"].update(updatedAt=_updated(1), funds=[_fund(maxsg=100)])
    assert run_fx_quota_check(cfg, state)[0] == 1
    assert len(sent) == 2 and "000001" in sent[1]["markdown"]


def test_all_funds_including_unknown_limits_and_closed_period_seed_quietly(market):
    cfg, state, replies, sent = market
    replies["nasdaq"]["funds"] = [_fund(i) for i in range(1, 58)]
    replies["spx"]["funds"] = (
        [_fund(i) for i in range(58, 90)]
        + [_fund(i, maxsg=None) for i in range(90, 105)]
        + [_fund(i, sgzt="封闭期", status="paused", buyable=False, maxsg=None) for i in range(105, 109)]
    )
    assert seed_fund_baseline(cfg, state, do_refresh=False) == {"nasdaq": 57, "spx": 51}
    assert len(fx_quota._read_baseline(state.path.with_name("fx_quota_snapshot.json"))) == 108
    assert run_fx_quota_check(cfg, state) == (0, None)
    assert not sent


@pytest.mark.parametrize("label, action", [("封闭期", "封闭期结束，可申购"), ("暂停申购", "恢复申购")])
def test_resume_with_unknown_cap_but_require_confirmed_buyability(market, label, action):
    cfg, state, replies, sent = market
    replies["nasdaq"]["funds"] = [_fund(sgzt=label, status="paused", buyable=False)]
    seed_fund_baseline(cfg, state, do_refresh=False)
    # 上游未返回该产品，或虽有限购字样却没有明确可买标志，均不能推算已开放。
    for i, rows in enumerate([[_fund(88)], [_fund(maxsg=None, buyable=None), _fund(88)]], 1):
        replies["nasdaq"].update(updatedAt=_updated(i), funds=rows)
        assert run_fx_quota_check(cfg, state) == (0, None)
    replies["nasdaq"].update(updatedAt=_updated(3), funds=[_fund(maxsg=None)])
    assert run_fx_quota_check(cfg, state)[0] == 1
    assert len(sent) == 1
    assert f"{action}（限大额，限额请核实）" in sent[0]["markdown"]
    replies["nasdaq"].update(updatedAt=_updated(4), funds=[_fund(maxsg=100)])
    assert run_fx_quota_check(cfg, state) == (0, None)


@pytest.mark.parametrize("returned, expected", [(10, 0), (5, 0), (100, 1)])
def test_missing_limit_is_not_treated_as_zero_and_preserves_prior_cap(market, returned, expected):
    cfg, state, replies, sent = market
    seed_fund_baseline(cfg, state, do_refresh=False)
    for i in (1, 2):
        replies["nasdaq"].update(updatedAt=_updated(i), funds=[_fund(maxsg=None)])
        assert run_fx_quota_check(cfg, state) == (0, None)
    replies["nasdaq"].update(updatedAt=_updated(3), funds=[_fund(maxsg=returned)])
    assert run_fx_quota_check(cfg, state)[0] == expected
    assert len(sent) == expected
    if expected:
        assert "上次已知申购上限 10.00 → 100.00 元" in sent[0]["markdown"]


def test_unknown_cap_can_still_become_open(market):
    cfg, state, replies, sent = market
    replies["nasdaq"]["funds"] = [_fund(maxsg=None)]
    seed_fund_baseline(cfg, state, do_refresh=False)
    replies["nasdaq"].update(updatedAt=_updated(1), funds=[_fund(sgzt="开放申购", status="open", maxsg=None)])
    assert run_fx_quota_check(cfg, state)[0] == 1
    assert "限大额 → 开放申购，限额请核实" in sent[0]["markdown"]
