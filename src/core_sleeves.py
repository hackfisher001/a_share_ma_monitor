"""Dedicated alerts for the two main sleeves: 境内纳指 ETF and 黄金.

Generic MA30 / year-drawdown noise is muted under action_only. These sleeves
are the opposite: timing matters, and each has a different clock.

- 纳指 QDII：不能只看溢价。场内价 = 净值 × (1+溢价)。
  「价低溢价高」往往是净值已经便宜、份额仍被炒贵——可以买，但仓位要小、
  并优先等溢价回落再加。最差组合才是「价不低 + 溢价偏高」。
- 黄金 ETF：溢价常年≈0，只盯近 20 日高点浅回撤。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from typing import Iterable

import pandas as pd

from src.etf_premium import PremiumQuote


DEFAULT_NASDAQ_CODES = ("159509", "159941")
DEFAULT_GOLD_CODES = ("518880",)
DEFAULT_GOLD_ADD_LEVELS = (2.0, 4.0, 6.0)
DEFAULT_GOLD_RESET_PCT = 1.0
DEFAULT_COOLDOWN_DAYS = 3
# Share-price drawdown from 1y high that counts as "价格偏低".
DEFAULT_PRICE_CHEAP_DD = 10.0


@dataclass(frozen=True)
class CoreSleeveConfig:
    enabled: bool = True
    nasdaq_codes: tuple[str, ...] = DEFAULT_NASDAQ_CODES
    gold_codes: tuple[str, ...] = DEFAULT_GOLD_CODES
    premium_cooldown_days: int = DEFAULT_COOLDOWN_DAYS
    # Absolute year-drawdown threshold, e.g. 10 → 距一年高 ≤ -10%.
    price_cheap_dd: float = DEFAULT_PRICE_CHEAP_DD
    gold_add_levels: tuple[float, ...] = DEFAULT_GOLD_ADD_LEVELS
    gold_reset_pct: float = DEFAULT_GOLD_RESET_PCT

    @classmethod
    def from_dict(cls, raw: dict | None) -> "CoreSleeveConfig":
        raw = raw or {}
        nasdaq = raw.get("nasdaq") or {}
        gold = raw.get("gold") or {}
        nasdaq_codes = tuple(
            str(c).strip().zfill(6)
            for c in (nasdaq.get("codes") or DEFAULT_NASDAQ_CODES)
            if str(c).strip()
        )
        gold_codes = tuple(
            str(c).strip().zfill(6)
            for c in (gold.get("codes") or DEFAULT_GOLD_CODES)
            if str(c).strip()
        )
        levels = gold.get("add_from_20d") or DEFAULT_GOLD_ADD_LEVELS
        return cls(
            enabled=bool(raw.get("enabled", True)),
            nasdaq_codes=nasdaq_codes or DEFAULT_NASDAQ_CODES,
            gold_codes=gold_codes or DEFAULT_GOLD_CODES,
            premium_cooldown_days=int(
                nasdaq.get("cooldown_days", raw.get("cooldown_days", DEFAULT_COOLDOWN_DAYS))
            ),
            price_cheap_dd=abs(
                float(nasdaq.get("price_cheap_dd", DEFAULT_PRICE_CHEAP_DD))
            ),
            gold_add_levels=tuple(sorted({abs(float(x)) for x in levels})),
            gold_reset_pct=abs(float(gold.get("reset_pct", DEFAULT_GOLD_RESET_PCT))),
        )


@dataclass(frozen=True)
class SleeveSignal:
    kind: str  # nasdaq_buy | premium_cheap | premium_rich | gold_add
    market: str
    code: str
    name: str
    title: str
    headline: str
    summary_head: str
    extra: str = ""
    severity: float = 0.0
    band_pct: float | None = None
    state_key: str = ""
    level: float | None = None


def _days_since(iso: str) -> int | None:
    text = str(iso or "").strip()
    if not text:
        return None
    try:
        then = date.fromisoformat(text[:10])
    except ValueError:
        try:
            then = datetime.fromisoformat(text).date()
        except ValueError:
            return None
    return (date.today() - then).days


def _cooldown_ok(mark: dict, cooldown_days: int, *, force: bool) -> bool:
    if force:
        return True
    elapsed = _days_since(str(mark.get("date") or ""))
    if elapsed is None:
        return True
    return elapsed >= max(0, int(cooldown_days))


def high_n(hist: pd.DataFrame, n: int = 20) -> float | None:
    if hist is None or hist.empty or "close" not in hist.columns:
        return None
    closes = hist["close"].astype(float).tail(n)
    if closes.empty:
        return None
    return float(closes.max())


def drawdown_from_high(price: float, high: float | None) -> float | None:
    if high is None or high <= 0 or price <= 0:
        return None
    return (price / high - 1.0) * 100.0


def _fmt_dd(year_dd: float | None) -> str:
    return "—" if year_dd is None else f"{year_dd:+.1f}%"


def evaluate_nasdaq_premium(
    *,
    code: str,
    name: str,
    quote: PremiumQuote | None,
    mark: dict,
    cooldown_days: int,
    year_dd: float | None = None,
    price_cheap_dd: float = DEFAULT_PRICE_CHEAP_DD,
    force: bool = False,
) -> SleeveSignal | None:
    """Nasdaq sleeve: premium × share-price drawdown matrix.

    场内价低 ≠ 一定该买，也 ≠ 溢价高就不能买。四象限：

    - 价低 + 溢价低 → 最佳加仓窗
    - 价低 + 溢价高 → 可小买（净值多半已便宜，溢价是入场费）
    - 价不低 + 溢价低 → 定投可继续，不必追大仓
    - 价不低 + 溢价高 → 缓加（最差组合）
    """
    if quote is None or quote.baseline is None or quote.baseline.samples < 60:
        return None
    if not _cooldown_ok(mark, cooldown_days, force=force):
        return None

    code = str(code).zfill(6)
    base = quote.baseline
    prem = quote.premium_pct
    prem_rich = quote.unusual
    prem_cheap = quote.cheap
    price_cheap = year_dd is not None and year_dd <= -abs(price_cheap_dd)
    dd_txt = _fmt_dd(year_dd)

    # 1) Best: cheap share + cheap premium
    if price_cheap and prem_cheap:
        return SleeveSignal(
            kind="nasdaq_buy",
            market="cn",
            code=code,
            name=name,
            title=f"主仓·纳指双低 · {name}",
            headline=(
                f"{name}({code}) **价格偏低**（距一年高 {dd_txt}，门槛 -{price_cheap_dd:g}%）。"
                f"当前溢价 {prem:+.2f}%，达到历史偏低区间（≤{base.cheap_pct:+.2f}%）。"
            ),
            summary_head=f"价 {dd_txt} + 溢价 {prem:+.1f}%（双低）",
            extra=quote.markdown_line(),
            severity=abs(year_dd or 0.0) + max(0.0, base.cheap_pct - prem),
            band_pct=year_dd,
            state_key=f"sleeve:nasdaq:cn:{code}",
        )

    # 2) User's case: cheap share + rich premium → still buyable, size down
    if price_cheap and prem_rich:
        rich_gap = prem - base.median_pct
        return SleeveSignal(
            kind="nasdaq_buy",
            market="cn",
            code=code,
            name=name,
            title=f"主仓·纳指价低溢价高 · {name}",
            headline=(
                f"{name}({code}) 场内价距一年高 **{dd_txt}**，触发原策略「小仓」条件。"
                f"溢价 {prem:+.2f}%，较自身历史中位数 {rich_gap:+.2f} 个百分点。"
                f"若参考净值不变，溢价回落也会使场内价下跌。"
            ),
            summary_head=f"价 {dd_txt} + 溢价 {prem:+.1f}%（价低溢价高）",
            extra=quote.markdown_line(),
            severity=abs(year_dd or 0.0),
            band_pct=year_dd,
            state_key=f"sleeve:nasdaq:cn:{code}",
        )

    # 3) Cheap share, premium in the middle → buy on price
    if price_cheap:
        return SleeveSignal(
            kind="nasdaq_buy",
            market="cn",
            code=code,
            name=name,
            title=f"主仓·纳指价格偏低 · {name}",
            headline=(
                f"{name}({code}) 距一年高 **{dd_txt}**，达到价格回撤门槛。"
                f"溢价 {prem:+.2f}% 介于历史低、高两档（{base.cheap_pct:+.2f}% 至 {base.p90_pct:+.2f}%）。"
            ),
            summary_head=f"价 {dd_txt}｜溢价 {prem:+.1f}%（常态）",
            extra=quote.markdown_line(),
            severity=abs(year_dd or 0.0),
            band_pct=year_dd,
            state_key=f"sleeve:nasdaq:cn:{code}",
        )

    # 4) Not cheap on price + rich premium → avoid chasing
    if prem_rich:
        gap = prem - base.p90_pct
        return SleeveSignal(
            kind="premium_rich",
            market="cn",
            code=code,
            name=name,
            title=f"主仓·纳指溢价偏高 · {name}",
            headline=(
                f"{name}({code}) 溢价 **{prem:+.2f}%**，达到历史高位，触发原策略「缓加」条件。"
                f"场内价距一年高 {dd_txt}，回撤门槛 -{price_cheap_dd:g}%。"
            ),
            summary_head=f"溢价 {prem:+.1f}% 偏高｜价 {dd_txt}",
            extra=quote.markdown_line(),
            severity=max(0.0, gap),
            band_pct=prem,
            state_key=f"sleeve:nasdaq:cn:{code}",
        )

    # 5) Premium alone is cheap → fine for scheduled DCA, not a special dip
    if prem_cheap:
        cushion = base.cheap_pct - prem
        return SleeveSignal(
            kind="premium_cheap",
            market="cn",
            code=code,
            name=name,
            title=f"主仓·纳指溢价偏低 · {name}",
            headline=(
                f"{name}({code}) 溢价 **{prem:+.2f}%**，达到历史偏低区间，供定投参考。"
                f"场内价距一年高 {dd_txt}，回撤门槛 -{price_cheap_dd:g}%。"
            ),
            summary_head=f"溢价 {prem:+.1f}% 偏低｜价 {dd_txt}",
            extra=quote.markdown_line(),
            severity=max(0.0, cushion),
            band_pct=prem,
            state_key=f"sleeve:nasdaq:cn:{code}",
        )

    return None


def prefer_cheaper_note(quotes: Iterable[tuple[str, str, PremiumQuote]]) -> str:
    """When several Nasdaq ETFs are watched, say which wastes less premium."""
    rows: list[tuple[str, str, float, float]] = []
    for code, name, quote in quotes:
        if quote.baseline is None or quote.baseline.samples < 60:
            continue
        # Distance above own median, in percentage points — comparable across funds.
        rich_vs_median = quote.premium_pct - quote.baseline.median_pct
        rows.append((code, name, quote.premium_pct, rich_vs_median))
    if len(rows) < 2:
        return ""
    rows.sort(key=lambda r: r[3])  # least rich vs own median first
    best_code, best_name, _, best_gap = rows[0]
    worst_code, worst_name, _, worst_gap = rows[-1]
    if abs(best_gap - worst_gap) < 1.0:
        return ""
    return (
        f"**与各自历史中位数的差距**\n"
        f"{best_name}({best_code}) {best_gap:+.2f} 个百分点，"
        f"{worst_name}({worst_code}) {worst_gap:+.2f} 个百分点。"
        f"两只基金跟踪的指数不同。"
    )


def evaluate_gold_add(
    *,
    code: str,
    name: str,
    price: float,
    hist: pd.DataFrame,
    levels: tuple[float, ...],
    already_fired: Iterable[float],
    reset_pct: float,
) -> tuple[list[SleeveSignal], bool]:
    """Shallow pullback-from-20d-high bands for the gold sleeve.

    Returns (signals, clear_episode). clear_episode is True when price has
    recovered inside -reset_pct of the 20d high so fired bands should reset.
    """
    code = str(code).zfill(6)
    high = high_n(hist, 20)
    dd = drawdown_from_high(price, high)
    if dd is None:
        return [], False
    if dd > -abs(reset_pct):
        return [], True

    fired = {abs(float(x)) for x in already_fired}
    out: list[SleeveSignal] = []
    for level in sorted({abs(float(x)) for x in levels}):
        if abs(dd) + 1e-9 < level:
            continue
        if level in fired:
            continue
        out.append(
            SleeveSignal(
                kind="gold_add",
                market="cn",
                code=code,
                name=name,
                title=f"主仓·黄金加仓窗 · 近20日回撤{level:g}%",
                headline=(
                    f"{name}({code}) 距近 20 日高 **{dd:+.2f}%**，"
                    f"跨过 -{level:g}% 档。"
                    f"\n黄金 ETF 溢价常年≈0，加仓看价格回撤即可；"
                    f"浅档适合定投加一笔，不必等一年深坑。"
                    f"\n近 20 日高 {high:.3f}｜现价 {price:.3f}。"
                ),
                summary_head=f"距20日高 {dd:+.2f}%（跨过 -{level:g}%）",
                severity=abs(dd),
                band_pct=level,
                state_key=f"sleeve:gold_add:cn:{code}",
                level=level,
            )
        )
    return out, False
