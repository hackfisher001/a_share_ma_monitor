"""Phone-size close premium plots. All series arrive in percentage units."""

from __future__ import annotations

from math import ceil, floor, log10

from PIL import ImageDraw

from src.premium_curve import LINE_NAMES, gap_label, plot_data

__all__ = ["EMPTY_HEIGHT", "HEIGHT", "draw_plot", "plot_data"]

HEIGHT = 542
EMPTY_HEIGHT = 66
INK, MUTED, BLUE = "#102847", "#50647C", "#1D57C8"
COLORS = {"ma20": "#007B75", "ma60": "#B75C0A", "ma250": "#CE304C"}


def _ticks(lines):
    data = [v for series in lines.values() for v in series if v is not None]
    lo, hi = min(data), max(data)
    # Keep flat histories readable and leave a little room around the extrema.
    margin = max((hi - lo) * 0.04, 0.1)
    lo, hi = lo - margin, hi + margin
    target = (hi - lo) / 4
    unit = 10 ** floor(log10(target))
    step = next(n * unit for n in (1, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10) if n * unit >= target)
    return [i * step for i in range(floor(lo / step), ceil(hi / step) + 1)]


def _percent(value):
    if value is None:
        return "—"
    return "0.00%" if abs(value) < 0.005 else f"{value:+.2f}%"


def draw_plot(draw: ImageDraw.ImageDraw, y: int, scale: int, label, data):
    """Draw below the intraday ranks, without referencing an intraday quote."""
    if data is None:
        label("收盘溢价历史不足", (36, 1044), y + 24, 32, MUTED)
        return
    days, lines, basis = data
    count = len(days)
    left, right, top, bottom = 148, 1018, y + 134, y + 342
    ticks = _ticks(lines)

    def xy(x, h):
        return round(x * scale), round(h * scale)

    def xpos(i):
        return left + (right - left) * i / (count - 1)

    def ypos(v):
        return bottom - (bottom - top) * (v - ticks[0]) / (ticks[-1] - ticks[0])

    def stroke(x, h, xx, hh, tone, weight, dashed=False):
        if not dashed:
            draw.line([xy(x, h), xy(xx, hh)], fill=tone, width=weight * scale)
            return
        # A shared horizontal dash phase across all sessions avoids short solid strokes.
        for i in range(floor(x / 24), ceil(xx / 24)):
            a, b = max(x, i * 24), min(xx, i * 24 + 15)
            if b > a:
                slope = (hh - h) / (xx - x)
                draw.line([xy(a, h + slope * (a - x)), xy(b, h + slope * (b - x))],
                          fill=tone, width=weight * scale)

    def dot(x, h, radius, tone):
        draw.ellipse([xy(x - radius, h - radius), xy(x + radius, h + radius)], fill=tone)

    close = lines["values"][-1]
    label(f"收盘溢价 · 按{basis}", (36, 590), y + 27, 36, INK, bold=True)
    label(f"近{count}个交易日　截至 {days[-1]:%m/%d}", (36, 595), y + 80, 31, MUTED)
    stroke(663, y + 54, 727, y + 54, BLUE, 6)
    label(_percent(close), (748, 1044), y + 54, 52, BLUE, bold=True, right=True)

    for tick in ticks:
        h = ypos(tick)
        stroke(left, h, right, h, "#B4C4D8" if tick == 0 else "#DCE5F0", 2)
        text = f"{tick:.3f}".rstrip("0").rstrip(".") + "%"
        label(text, (24, left - 16), h, 28, MUTED, right=True)
    for j in range(min(5, count)):
        i = round(j * (count - 1) / min(4, count - 1))
        x = xpos(i)
        if 0 < i < count - 1:
            stroke(x, top, x, bottom, "#E4EBF4", 2)
        label(days[i].strftime("%m/%d"), (x - 54, x + 54), bottom + 36, 28, MUTED, centered=True)

    for key, tone in (*COLORS.items(), ("values", BLUE)):
        segment = []
        for index, value in enumerate([*lines[key], None]):
            if value is not None:
                segment.append((xpos(index), ypos(value)))
                continue
            if len(segment) == 1:
                dot(*segment[0], 3, tone)
            elif segment and key == "ma250":
                for i in range(1, len(segment)):
                    stroke(*segment[i - 1], *segment[i], tone, 5, dashed=True)
            elif segment:
                weight = 6 if key == "values" else 5
                draw.line([xy(*p) for p in segment], fill=tone, width=weight * scale, joint="curve")
            segment = []
    end_y = ypos(close)
    dot(right, end_y, 12, "white")
    dot(right, end_y, 9, BLUE)

    draw.rounded_rectangle([xy(36, y + 411), xy(1044, y + 522)], radius=16 * scale, fill="#F3F6FB")
    for i, (key, name) in enumerate(LINE_NAMES.items()):
        center = 204 + i * 336
        tone = COLORS[key]
        if i:
            stroke(center - 168, y + 427, center - 168, y + 506, "#DCE5F0", 2)
        x = center - (126 if key == "ma250" else 102)
        stroke(x, y + 441, x + 52, y + 441, tone, 5, key == "ma250")
        label(f"较{name}", (x + 64, center + 150), y + 441, 32, tone, bold=True)
        mean = lines[key][-1]
        label(gap_label(close, mean), (center - 156, center + 156), y + 493,
              35, INK if mean is not None else MUTED, centered=True, bold=mean is not None)
