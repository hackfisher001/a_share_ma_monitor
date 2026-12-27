"""Daily ETF premium charts. Keep market IOPV and published NAV strictly separate."""

from __future__ import annotations

import json
import logging
import math
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from pathlib import Path

import requests

from src.market_days import BJ, read_snapshot, write_snapshot
from src.premium_rank import session_window

log = logging.getLogger("ma_monitor")
PERIODS = (20, 60, 250)
LINE_NAMES = {"ma20": "20日线", "ma60": "60日线", "ma250": "250日年线"}
YEAR = 250
DISPLAY = 120
REQUIRED = YEAR + DISPLAY - 1
# Cross-border funds publish final NAV after the local close. Always show the valuation date.
MAX_LAG = 5
TIMEOUT = (2.5, 5)
DATA_ERRORS = (
    requests.RequestException,
    OSError,
    ValueError,
    TypeError,
    KeyError,
    IndexError,
    OverflowError,
)


def _positive(value) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        n = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return n if n > 0 and math.isfinite(n) else None


def _prices(code: str) -> dict[str, float]:
    """Unadjusted ETF closes. Using a dividend-adjusted price would distort prior premiums."""
    symbol = ("sh" if code.startswith("5") else "sz") + code
    r = requests.get(
        "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get",
        params={"param": f"{symbol},day,,,480,"},
        timeout=TIMEOUT,
    )
    r.raise_for_status()
    rows = r.json()["data"][symbol]["day"]
    result = {}
    for row in rows:
        if isinstance(row, list) and len(row) >= 6 and _positive(row[5]):
            close = _positive(row[2])
            if close is not None:
                result[row[0]] = close
    return result


def _units(code: str) -> dict[str, float]:
    """Only decode the unit-NAV JSON array, never execute the provider's script."""
    r = requests.get(
        f"https://fund.eastmoney.com/pingzhongdata/{code}.js",
        headers={"Referer": "https://fund.eastmoney.com/"},
        timeout=TIMEOUT,
    )
    r.raise_for_status()
    text = r.content.decode("utf-8")
    identity = re.search(r"""var\s+fS_code\s*=\s*["'](\d+)["']""", text)
    marker = re.search(r"\bvar\s+Data_netWorthTrend\s*=\s*", text)
    if not marker or not identity or identity[1] != code:
        raise ValueError("基金代码或单位净值字段不符")
    data, _ = json.JSONDecoder().raw_decode(text, marker.end())
    result = {}
    for row in data[-550:]:
        if not isinstance(row, dict):
            continue
        value = _positive(row.get("y"))
        stamp = _positive(row.get("x"))
        if value is not None and stamp is not None:
            day = datetime.fromtimestamp(stamp / 1000, BJ).date().isoformat()
            result[day] = value
    return result


def make_curve(history: dict[str, float], sessions: list[str], basis: str) -> dict | None:
    """Sessions are newest first. Each trailing window ends on the plotted date."""
    start = next((i for i, d in enumerate(sessions[: MAX_LAG + 1]) if d in history), None)
    if start is None:
        return None
    dates = sessions[start : start + REQUIRED][::-1]
    values = [history.get(day) for day in dates]
    if len(values) < YEAR or sum(v is not None for v in values[-DISPLAY:]) < 2:
        return None
    lines = {}
    for period in PERIODS:
        line = []
        for end in range(len(values) - DISPLAY + 1, len(values) + 1):
            window = values[max(0, end - period) : end]
            line.append(
                math.fsum(window) / period if len(window) == period and None not in window else None
            )
        lines[f"ma{period}"] = line
    return dict(
        dates=dates[-DISPLAY:],
        values=values[-DISPLAY:],
        **lines,
        basis=basis,
    )


def _published(folder: Path, code: str, sessions: list[str], refresh: bool, save: bool) -> dict | None:
    path = folder / "etf" / f"{code}-nav-pairs.json"
    saved = read_snapshot(path)
    pairs = saved.get("pairs") if saved.get("code") == code else None
    pairs = pairs if isinstance(pairs, dict) else {}
    fresh = {}
    if refresh and any(day not in pairs for day in sessions[:REQUIRED]):
        try:
            prices, units = _prices(code), _units(code)
            # Use only complete pairs for the same valuation date. Do not forward-fill NAV.
            fresh = {
                day: [prices[day], units[day]] for day in sessions if day in prices and day in units
            }
        except DATA_ERRORS as exc:
            log.warning("ETF %s 公布净值溢价更新失败，检查本地记录 (%s)", code, type(exc).__name__)
    valid = {}
    history = {}
    for day in sessions:
        pair = fresh.get(day, pairs.get(day))
        if not isinstance(pair, list) or len(pair) != 2:
            continue
        close, nav = map(_positive, pair)
        if close is None or nav is None:
            continue
        premium = (close / nav - 1) * 100
        if math.isfinite(premium):
            valid[day] = [close, nav]
            history[day] = premium
    if save and fresh and valid != pairs:
        try:
            write_snapshot(path, {"code": code, "pairs": valid})
        except OSError:
            log.warning("ETF %s 收盘价和公布净值缓存写入失败", code)
    return make_curve(history, sessions, "公布净值")


def load_curves(
    folder: Path, codes: list[str], prior: date | None, *, refresh: bool = False, save: bool = False
) -> list:
    """Refresh history only on a scheduled run, after the live premium sample."""
    from src.etf_premium import closing_premiums

    sessions = session_window(folder, prior, REQUIRED + MAX_LAG)
    if not codes or len(sessions) < YEAR:
        return []
    # Switch both charts together only once every visible day has its own full IOPV year.
    if len(sessions) >= REQUIRED:
        observed = [closing_premiums(folder, code) for code in codes]
        if all(all(day in h for day in sessions[:REQUIRED]) for h in observed):
            return [make_curve(h, sessions, "参考净值") for h in observed]

    def load(code):
        if not re.fullmatch(r"[0-9]{6}", code):
            return None
        try:
            return _published(folder, code, sessions, refresh, save)
        except DATA_ERRORS as exc:
            log.warning("ETF %s 溢价图不可用 (%s)", code, type(exc).__name__)
            return None

    if not refresh:
        return [load(code) for code in codes]
    with ThreadPoolExecutor(max_workers=3) as pool:
        return list(pool.map(load, codes))


def _point(value):
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (ValueError, TypeError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def plot_data(curve):
    """Preserve the trading-day slots, stopping at the last actual close."""
    if not isinstance(curve, dict) or curve.get("basis") not in ("公布净值", "参考净值"):
        return None
    dates, values = curve.get("dates"), curve.get("values")
    if not dates or not values or len(dates) != len(values):
        return None
    end = next((i + 1 for i in reversed(range(len(values))) if _point(values[i]) is not None), 0)
    if end < 2:
        return None
    start = max(0, end - DISPLAY)
    try:
        days = [date.fromisoformat(d) for d in dates[start:end]]
    except (TypeError, ValueError):
        return None
    if any(days[i - 1] >= days[i] for i in range(1, len(days))):
        return None
    lines = {"values": [_point(v) for v in values[start:end]]}
    if sum(v is not None for v in lines["values"]) < 2:
        return None
    for key in LINE_NAMES:
        raw = curve.get(key) or []
        # Never shift a shorter moving average to make its endpoint look current.
        lines[key] = ([_point(v) for v in raw[start:end]] if len(raw) == len(values)
                      else [None] * len(days))
    return days, lines, curve["basis"]


def gap_label(value: float, mean: float | None) -> str:
    """Both inputs are premiums in percent. Subtract before rounding, even for discounts."""
    if mean is None:
        return "数据不足"
    delta = value - mean
    if abs(delta) < 0.005:
        return "持平 0.00"
    return f"{'高' if delta > 0 else '低'} {abs(delta):.2f} 个百分点"


def curve_summary(curve: dict | None) -> str:
    data = plot_data(curve)
    if data is None:
        return "收盘溢价历史不足"
    days, lines, basis = data
    value = lines["values"][-1]
    text = f"{days[-1]:%m/%d} 收盘溢价（按{basis}）{value:.2f}%"
    comparisons = []
    for key, name in LINE_NAMES.items():
        mean = lines[key][-1]
        comparisons.append(f"{name}数据不足" if mean is None else f"较{name}{gap_label(value, mean)}")
    return text + "\n" + "｜".join(comparisons)
