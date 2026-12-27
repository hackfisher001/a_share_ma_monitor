"""Compare a live indicative premium with the same fund's prior trading-day closes."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

from src.market_days import read_snapshot
from src.market_rank import WINDOWS, band, percentile

RANK_NOTE = "分位按各自过去 20 / 40 个交易日的收盘参考溢价计算"


def session_window(folder: Path, prior: date | None, count: int = max(WINDOWS)) -> list[str]:
    """Newest first. Stop at an unknown weekday instead of guessing or widening the window."""
    sessions = []
    month = None
    day = prior
    while day and len(sessions) < count:
        if day.weekday() < 5:
            if month != day.strftime("%Y-%m"):
                month = day.strftime("%Y-%m")
                days = read_snapshot(folder / "calendar" / f"{month}.json").get("days")
            key = day.isoformat()
            if not isinstance(days, dict) or days.get(key) not in ("1", "0"):
                break
            if days[key] == "1":
                sessions.append(key)
        day -= timedelta(days=1)
    return sessions


def rank_labels(current: float, history: dict[str, float], sessions: list[str]) -> dict[str, str]:
    """Half weight for ties. Round away floating-point noise, not to display precision."""
    result = {}
    for size in WINDOWS:
        key = f"rank{size}"
        sample = [history[d] for d in sessions[:size] if d in history]
        if len(sample) < size:
            result[key] = f"样本不足 {len(sample)}/{size}"
            continue
        rank = percentile(current, sample)
        label = band(rank, low="偏低", middle="适中", high="偏高")
        result[key] = f"第{rank:g}分位 · {label}"
    return result
