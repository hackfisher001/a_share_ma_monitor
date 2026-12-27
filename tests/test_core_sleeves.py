"""Core sleeve alerts: Nasdaq premium×price matrix + gold shallow adds."""

from src.core_sleeves import (
    CoreSleeveConfig,
    evaluate_gold_add,
    evaluate_nasdaq_premium,
    prefer_cheaper_note,
)
from src.etf_premium import PremiumBaseline, PremiumQuote
import pandas as pd


def _quote(code: str, prem: float, baseline: PremiumBaseline) -> PremiumQuote:
    iopv = 2.0
    price = iopv * (1.0 + prem / 100.0)
    return PremiumQuote(code, "测试", price, iopv, prem, baseline)


def _base() -> PremiumBaseline:
    return PremiumBaseline(
        median_pct=17.6,
        p90_pct=23.7,
        samples=250,
        p10_pct=12.0,
        p25_pct=15.3,
    )


def test_price_low_premium_high_is_buyable():
    """User case: 价低 + 溢价高 → 可小买，不是单纯劝退。"""
    sig = evaluate_nasdaq_premium(
        code="159509",
        name="纳指科技",
        quote=_quote("159509", 26.0, _base()),
        mark={},
        cooldown_days=3,
        year_dd=-12.0,
        price_cheap_dd=10.0,
    )
    assert sig is not None
    assert sig.kind == "nasdaq_buy"
    assert "价低溢价高" in sig.title
    assert "小仓" in sig.headline


def test_both_cheap_is_best_window():
    sig = evaluate_nasdaq_premium(
        code="159509",
        name="纳指科技",
        quote=_quote("159509", 14.0, _base()),
        mark={},
        cooldown_days=3,
        year_dd=-15.0,
        price_cheap_dd=10.0,
    )
    assert sig is not None
    assert sig.kind == "nasdaq_buy"
    assert "双低" in sig.title


def test_rich_premium_without_price_dip_is_avoid():
    sig = evaluate_nasdaq_premium(
        code="159509",
        name="纳指科技",
        quote=_quote("159509", 26.0, _base()),
        mark={},
        cooldown_days=3,
        year_dd=-3.0,
        price_cheap_dd=10.0,
    )
    assert sig is not None
    assert sig.kind == "premium_rich"
    assert "缓加" in sig.headline


def test_premium_cheap_without_price_dip_is_dca_only():
    sig = evaluate_nasdaq_premium(
        code="159509",
        name="纳指科技",
        quote=_quote("159509", 14.0, _base()),
        mark={},
        cooldown_days=3,
        year_dd=-2.0,
        price_cheap_dd=10.0,
    )
    assert sig is not None
    assert sig.kind == "premium_cheap"
    assert "定投" in sig.headline


def test_mid_premium_with_price_dip_buys_on_price():
    sig = evaluate_nasdaq_premium(
        code="159509",
        name="纳指科技",
        quote=_quote("159509", 18.0, _base()),
        mark={},
        cooldown_days=3,
        year_dd=-11.0,
        price_cheap_dd=10.0,
    )
    assert sig is not None
    assert sig.kind == "nasdaq_buy"
    assert "价格偏低" in sig.title


def test_quiet_when_neither_leg_triggers():
    assert (
        evaluate_nasdaq_premium(
            code="159509",
            name="纳指科技",
            quote=_quote("159509", 18.0, _base()),
            mark={},
            cooldown_days=3,
            year_dd=-3.0,
            price_cheap_dd=10.0,
        )
        is None
    )


def test_nasdaq_respects_cooldown():
    sig = evaluate_nasdaq_premium(
        code="159509",
        name="纳指科技",
        quote=_quote("159509", 26.0, _base()),
        mark={"date": "2099-01-01", "price": 2.0},
        cooldown_days=3,
        year_dd=-12.0,
        force=False,
    )
    assert sig is None


def test_prefer_cheaper_picks_lower_vs_own_median():
    b509 = PremiumBaseline(17.6, 23.7, 250, p25_pct=15.3)
    b941 = PremiumBaseline(5.5, 10.8, 250, p25_pct=3.6)
    note = prefer_cheaper_note(
        [
            ("159509", "纳指科技", _quote("159509", 26.0, b509)),
            ("159941", "纳指广发", _quote("159941", 11.0, b941)),
        ]
    )
    assert "159941" in note
    assert "优于" not in note and "跟踪的指数不同" in note
    assert "+5.50 个百分点" in note and "+8.40 个百分点" in note


def test_gold_add_crosses_20d_bands():
    closes = [10.0] * 15 + [10.5, 10.4, 10.3, 10.2, 10.0]
    hist = pd.DataFrame({"close": closes})
    sigs, clear = evaluate_gold_add(
        code="518880",
        name="黄金ETF",
        price=10.0,
        hist=hist,
        levels=(2.0, 4.0, 6.0),
        already_fired=(),
        reset_pct=1.0,
    )
    assert clear is False
    assert {s.level for s in sigs} == {2.0, 4.0}


def test_gold_resets_when_recovered():
    hist = pd.DataFrame({"close": [10.0, 10.2, 10.1]})
    sigs, clear = evaluate_gold_add(
        code="518880",
        name="黄金ETF",
        price=10.15,
        hist=hist,
        levels=(2.0, 4.0),
        already_fired=(2.0,),
        reset_pct=1.0,
    )
    assert sigs == []
    assert clear is True


def test_core_sleeve_config_reads_price_cheap_dd():
    cfg = CoreSleeveConfig.from_dict(
        {
            "nasdaq": {"codes": ["159509"], "price_cheap_dd": 12},
            "gold": {"codes": ["518880"]},
        }
    )
    assert cfg.price_cheap_dd == 12.0
