"""US close review. All dates refer to New York trading sessions."""

from __future__ import annotations

from datetime import date, timedelta
from math import fsum, isfinite
from typing import Optional

from src.market_rank import WINDOWS, band, percentile
from src.nasdaq_feeds import sessions_through

_SYMBOLS = ("NDX", "IXIC", "INX", "VXN", "VIX")
_PERIODS = {"day_pct": 1, "week_pct": 5, "month_pct": 20}
_MA_PERIODS = (20, 60, 200, 250)
_YEAR = 252
Series = dict[str, dict[str, float]]
Snapshot = dict[str, Optional[float]]


def _price(value: object) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        price = float(value)
    except (ValueError, TypeError, OverflowError):
        return None
    return price if isfinite(price) and price > 0 else None


def _valid_date(day: str) -> bool:
    try:
        return date.fromisoformat(day).isoformat() == day
    except (ValueError, TypeError):
        return False


def metrics(series: Series, session: str) -> dict[str, Snapshot]:
    """Use NDX session dates, never the last N available values of a sparse feed.

    Changes need both endpoints. A missing value inside a mean, high or
    percentile window invalidates that window without shifting it backwards.
    """
    if not _valid_date(session):
        raise ValueError("美东交易日应为 YYYY-MM-DD")
    ndx = series.get("NDX") or {}
    days = sorted(d for d in ndx if _valid_date(d) and d <= session)[-_YEAR:]
    aligned = _price(ndx.get(session)) is not None
    # A live tick or the target close is the question, never part of the comparison set.
    prior_days = sessions_through(date.fromisoformat(session) - timedelta(days=1), max(WINDOWS))
    result: dict[str, Snapshot] = {}
    for symbol in _SYMBOLS:
        data = series.get(symbol) or {}
        price = _price(data.get(session))
        row: Snapshot = {
            "price": price, **dict.fromkeys(_PERIODS), "drawdown": None,
            **dict.fromkeys(f"ma{n}" for n in _MA_PERIODS), "percentile": None,
            **dict.fromkeys(f"rank{n}" for n in WINDOWS),
        }
        result[symbol] = row
        if price is None or not aligned:
            continue
        prior = [_price(data.get(d)) for d in prior_days]
        for size in WINDOWS:
            sample = prior[-size:]
            if None not in sample:
                row[f"rank{size}"] = percentile(price, sample)
        history = [_price(data.get(d)) for d in days]
        for field, offset in _PERIODS.items():
            prior = history[-offset - 1] if len(history) > offset else None
            if prior is not None:
                row[field] = (price / prior - 1) * 100
        for n in _MA_PERIODS:
            window = history[-n:]
            if len(window) == n and None not in window:
                row[f"ma{n}"] = fsum(window) / n
        if len(history) == _YEAR and None not in history:
            row["drawdown"] = (price / max(history) - 1) * 100
            row["percentile"] = sum(x <= price for x in history) * 100 / _YEAR
    return result


def _close_move(day: float | None) -> str:
    if day is None:
        return "涨跌未更新"
    if day == 0:
        return "持平"
    if abs(day) < 0.005:
        return ("涨" if day > 0 else "跌") + "不足0.01%"
    return f"{day:+.2f}%"


def recent_position(row: Snapshot) -> str:
    parts = []
    for n in WINDOWS:
        rank = row[f"rank{n}"]
        if rank is None:
            parts.append(f"{n}日历史不足")
            continue
        level = band(rank, low="低位", middle="中段", high="高位")
        parts.append(f"{n}日{level}（第{rank:g}分位）")
    return "｜".join(parts)


def _annual_gap(row: Snapshot) -> str:
    if row["ma250"] is None:
        return "年线历史不足"
    gap = (row["price"] / row["ma250"] - 1) * 100
    if abs(gap) < 0.005:
        return "与年线持平" if gap == 0 else "接近年线"
    return f"{'高于' if gap > 0 else '低于'}年线 {abs(gap):.2f}%"


def _vol_band(row: Snapshot) -> str:
    if row["price"] is None:
        return "未更新"
    rank = row["percentile"]
    if rank is None:
        return "历史不足"
    return "高位" if rank >= 80 else "低位" if rank <= 20 else "中段"


def _vol_line(rows: dict[str, Snapshot]) -> str:
    vix, vxn = (_vol_band(rows[s]) for s in ("VIX", "VXN"))
    if vix == vxn:
        if vix in ("未更新", "历史不足"):
            return f"VIX、VXN 均{vix}"
        return f"VIX、VXN 均处近一年{vix}"
    return f"VIX {vix}，VXN {vxn}"


def daily_summary(
    series: Series, session: str, *, holiday: bool = False, labels: dict | None = None
) -> str:
    """Use at most three short lines, including holiday and reference-quote notes."""
    rows = metrics(series, session)
    ndx = rows["NDX"]
    stamp = ("休市｜" if holiday else "") + session[5:].replace("-", "/")
    if ndx["price"] is None:
        return f"{stamp} 纳指100收盘未更新"
    move = f"{stamp} 纳指100收盘 {ndx['price']:,.2f}（{_close_move(ndx['day_pct'])}）"
    vol = _vol_line(rows)
    refs = {s for s, label in (labels or {}).items() if label == "CNBC 收盘参考"}
    if "NDX" in refs:
        move += "（参考）"
    if refs.intersection(("VIX", "VXN")):
        vol += "（含参考值）"
    return "\n".join((move, recent_position(ndx), f"{_annual_gap(ndx)}｜{vol}"))
