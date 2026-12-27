"""One percentile convention for index levels and fund premiums."""

from __future__ import annotations

WINDOWS = (20, 40)


def percentile(current: float, prior: list[float]) -> float:
    """Count prior observations below the quote, giving ties half weight."""
    value = round(current, 6)
    sample = [round(p, 6) for p in prior]
    return 100 * (sum(p < value for p in sample) + sample.count(value) / 2) / len(sample)


def band(rank: float, *, low: str, middle: str, high: str) -> str:
    return low if rank <= 20 else high if rank >= 80 else middle
