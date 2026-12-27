"""Nasdaq-100 and volatility on the same 60-session axis, rendered as one mobile image."""

from __future__ import annotations

from datetime import date
from io import BytesIO
from math import ceil, floor, fsum, hypot, log10

from PIL import Image, ImageDraw

from src.nasdaq_feeds import price, sessions_through
from src.table_image import _load_font

PERIOD = 60
YEAR = 250
AVERAGES = {20: "#00847B", 60: "#CC6C12", 200: "#8651A8", YEAR: "#CE304C"}
VOLATILITY = {"VIX": ("标普500", "#B75C0A"), "VXN": ("纳指100", "#007B75")}
BLUE, INK, MUTED = "#1D57C8", "#102847", "#50647C"


def _data(ndx: dict, session: str):
    """Keep gaps in their time slots. Never substitute an older closing price."""
    days = sessions_through(date.fromisoformat(session), PERIOD + max(AVERAGES) - 1)
    values = [price(ndx.get(d)) for d in days]
    closes = values[-PERIOD:]
    if days[-1] != session or None in closes:
        return None
    lines = {}
    for period in AVERAGES:
        line = []
        for i in range(len(values) - PERIOD + 1, len(values) + 1):
            window = values[i - period : i]
            line.append(fsum(window) / period if None not in window else None)
        if line[-1] is not None:
            lines[period] = line
    year = values[-252:]
    peak = max(year) if None not in year else None
    return days[-PERIOD:], closes, lines, peak


def _axis(values):
    lo, hi = min(values), max(values)
    span = max(hi - lo, hi * 0.01)
    middle = (hi + lo) / 2
    target = span / 4
    base = 10 ** floor(log10(target))
    step = next(n * base for n in (1, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10) if n * base >= target)
    start, end = floor((middle - span * 0.54) / step), ceil((middle + span * 0.54) / step)
    return [k * step for k in range(start, end + 1)]


def _volatility(series, days, live, labels):
    """Use the price chart's dates even when an exchange prints an extra session."""
    result = {}
    for symbol in VOLATILITY:
        quotes = series.get(symbol) or {}
        values = [price(quotes.get(day)) for day in days]
        if live and not labels.get(symbol):
            values[-1] = None
        result[symbol] = values
    return result


def render_chart(
    ndx: dict,
    session: str,
    *,
    live: bool,
    label: str = "",
    volatility: dict | None = None,
    labels: dict | None = None,
    include_sp500: bool = False,
) -> bytes | None:
    """The final price is the actual quoted tick for a live alert, never a projected close."""
    data = _data(ndx, session)
    if not data or (live and not label):
        return None
    days, closes, averages, peak = data
    labels = labels or {}
    vols = _volatility(volatility, days, live, labels) if volatility is not None else {}
    show_sp500 = include_sp500 and not live and bool(vols)
    width, height, scale = 1080, (1400 if vols else 820) + (100 if show_sp500 else 0), 2
    image = Image.new("RGB", (width * scale, height * scale), "white")
    draw = ImageDraw.Draw(image)

    panel_shift = 0

    def xy(x, y):
        return round(x * scale), round((y + panel_shift) * scale)

    def text(x, y, value, size, color=INK, anchor="lm", bold=False):
        draw.text(
            xy(x, y),
            value,
            fill=color,
            font=_load_font(size * scale),
            anchor=anchor,
            stroke_width=scale if bold else 0,
            stroke_fill=color,
        )

    def stroke(points, color, thickness):
        draw.line([xy(x, y) for x, y in points], fill=color, width=thickness * scale, joint="curve")

    def dashed(points, color, thickness, dash=16, gap=9):
        # Advance over segment boundaries so the annual average is clearly dashed
        # even when the horizontal spacing between trading days is short.
        cycle, offset = dash + gap, 0
        for idx in range(1, len(points)):
            (x, y), (xx, yy) = points[idx - 1], points[idx]
            length = hypot(xx - x, yy - y)
            if not length:
                continue
            dx, dy = (xx - x) / length, (yy - y) / length
            for i in range(floor(offset / cycle), ceil((offset + length) / cycle)):
                start, end = max(0, i * cycle - offset), min(length, i * cycle + dash - offset)
                if start < end:
                    stroke(
                        [(x + start * dx, y + start * dy), (x + end * dx, y + end * dy)],
                        color,
                        thickness,
                    )
            offset += length

    def dot(x, y, r, color):
        draw.ellipse([xy(x - r, y - r), xy(x + r, y + r)], fill=color)

    def rect(x1, y1, x2, y2, r, fill):
        draw.rounded_rectangle([xy(x1, y1), xy(x2, y2)], radius=r * scale, fill=fill)

    # Header and change are measured from exactly the same two sessions as the text.
    rect(26, 21, 36, 60, 5, BLUE)
    text(54, 41, "纳指100", 41, bold=True)
    text(239, 44, "近60个交易日", 32, MUTED)
    status = f"{label} 盘中" if live else ("收盘参考" if label else "收盘")
    text(width - 30, 44, f"美东 {session.replace('-', '/')}  {status}", 31, MUTED, "rm")
    latest = closes[-1]
    daily = 100 * (latest / closes[-2] - 1)
    text(28, 122, f"{latest:,.2f}", 69, BLUE, bold=True)
    fg, bg = (
        ("#AE3C2B", "#FFF0EC")
        if daily > 0
        else (("#007466", "#E3F7F2") if daily < 0 else (MUTED, "#EEF2F8"))
    )
    rect(397, 89, 605, 152, 15, bg)
    text(501, 121, f"{daily:+.2f}%", 39, fg, "mm", True)
    annual = averages[YEAR][-1] if YEAR in averages else None
    gap = f"距年线  {100 * (latest / annual - 1):+.2f}%" if annual else "年线数据不足"
    text(width - 30, 99 if peak else 121, gap, 35, INK, "rm")
    if peak:
        below_peak = 100 * (1 - latest / peak)
        distance = (
            "处于一年高点"
            if latest == peak
            else ("接近一年高点" if below_peak < 0.005 else f"距一年高点  {below_peak:.2f}%")
        )
        text(width - 30, 146, distance, 32, MUTED, "rm")

    left, right, top, bottom = 146, width - 60, 201, 574
    ticks = _axis(closes + [v for line in averages.values() for v in line if v is not None])

    def xpos(i):
        return left + (right - left) * i / (PERIOD - 1)

    def axis_y(domain, y1, y2):
        return lambda value: y2 - (value - domain[0]) * (y2 - y1) / (domain[-1] - domain[0])

    def grid(domain, y1, y2, ycoord):
        for value in domain:
            y = ycoord(value)
            stroke([(left, y), (right, y)], "#DAE3F0", 2)
            text(left - 18, y, f"{value:,.0f}", 32, MUTED, "rm")
        for k in range(5):
            i = round((PERIOD - 1) * k / 4)
            x = xpos(i)
            if 0 < k < 4:
                dashed([(x, y1), (x, y2)], "#CAD8E8", 2, 6, 8)
            text(x, y2 + 40, days[i][5:].replace("-", "/"), 31, MUTED, "mm")

    def draw_series(values, ycoord, color, weight, *, annual=False):
        # A missing quote breaks the line. Do not interpolate through it.
        segment = []
        for i, v in enumerate(values + [None]):
            if v is not None:
                segment.append((xpos(i), ycoord(v)))
            else:
                if len(segment) > 1:
                    (dashed if annual else stroke)(segment, color, weight)
                segment = []

    def endpoint(value, ycoord, color):
        if value is None:
            return
        x, y = right, ycoord(value)
        dot(x, y, 14, "white")
        dot(x, y, 10, color)
        if live:
            dot(x, y, 5, "white")

    ypos = axis_y(ticks, top, bottom)

    points = [(xpos(i), ypos(v)) for i, v in enumerate(closes)]
    # The gradient is clipped to the index curve, leaving the moving averages unfilled.
    mask = Image.new("L", image.size)
    ImageDraw.Draw(mask).polygon(
        [xy(x, y) for x, y in points] + [xy(right, bottom), xy(left, bottom)], 255
    )
    gradient = Image.new("RGB", (1, (bottom - top) * scale))
    gradient.putdata(
        [
            (255 - round(32 * t), 255 - round(20 * t), 255 - round(3 * t))
            for i in range(gradient.height)
            for t in [1 - i / gradient.height]
        ]
    )
    image.paste(
        gradient.resize((image.width, gradient.height)),
        (0, top * scale),
        mask.crop((0, top * scale, image.width, bottom * scale)),
    )
    grid(ticks, top, bottom, ypos)
    for period, line in averages.items():
        draw_series(line, ypos, AVERAGES[period], 6 if period == YEAR else 4, annual=period == YEAR)
    stroke(points, BLUE, 7)
    endpoint(latest, ypos, BLUE)
    rect(20, 650, width - 20, 789, 20, "#F3F6FB")
    for i, (period, color) in enumerate(AVERAGES.items()):
        cx = 150 + i * 260
        if i:
            stroke([(cx - 130, 675), (cx - 130, 765)], "#D8E1EE", 2)
        annual_line = period == YEAR
        (dashed if annual_line else stroke)([(cx - 110, 690), (cx - 68, 690)], color, 7)
        text(
            cx + 24,
            690,
            f"{period}日" + ("年线" if annual_line else "均线"),
            31,
            color if annual_line else MUTED,
            "mm",
            annual_line,
        )
        last_average = f"{averages[period][-1]:,.2f}" if period in averages else "—"
        text(cx, 747, last_average, 38, color if annual_line else INK, "mm", True)

    if show_sp500:
        # Same two US trading dates as NDX. Never substitute a prior session or an ETF quote.
        benchmark = volatility.get("INX") or {}
        close, prev = price(benchmark.get(days[-1])), price(benchmark.get(days[-2]))
        rect(20, 808, width - 20, 898, 16, "#F3F6FB")
        text(46, 853, "标普500", 38, bold=True)
        text(232, 853, f"美东 {session[5:].replace('-', '/')} 收盘", 30, MUTED)
        text(808, 853, f"{close:,.2f}" if close else "未更新", 42, INK, "rm", True)
        move = 100 * (close / prev - 1) if close and prev else None
        tint = MUTED if not move else ("#AE3C2B" if move > 0 else "#007466")
        text(1034, 853, f"{move:+.2f}%" if move is not None else "—", 38, tint, "rm", True)
        panel_shift = 100

    if vols:
        rect(26, 831, 36, 870, 5, VOLATILITY["VXN"][1])
        text(54, 852, "波动率对比", 40, bold=True)
        text(width - 30, 852, "与上图交易日对齐", 30, MUTED, "rm")
        for i, (sym, values) in enumerate(vols.items()):
            name, color = VOLATILITY[sym]
            x = 43 + i * 535
            stroke([(x, 919), (x + 52, 919)], color, 8)
            text(x + 72, 919, f"{sym} · {name}", 34, INK, bold=True)
            stamp = labels.get(sym, "")
            if values[-1] is not None:
                quote_label = stamp if live else ("收盘参考" if stamp else "收盘")
                text(x + 448, 919, quote_label, 28, MUTED, "rm")
            value, prev = values[-1], values[-2]
            text(
                x + 2, 979, f"{value:.2f}" if value else "未更新", 49 if value else 36, color, bold=True
            )
            if value and prev:
                text(x + 202, 979, f"{100 * (value / prev - 1):+.2f}%", 36, color)
        stroke([(535, 905), (535, 1002)], "#DAE3F0", 2)
        valid = [v for values in vols.values() for v in values if v is not None]
        if valid:
            domain = _axis(valid)
            vtop, vbottom = 1050, 1320
            vol_y = axis_y(domain, vtop, vbottom)
            grid(domain, vtop, vbottom, vol_y)
            for symbol, values in vols.items():
                color = VOLATILITY[symbol][1]
                draw_series(values, vol_y, color, 6)
                endpoint(values[-1], vol_y, color)
        else:
            text(width / 2, 1170, "波动率历史数据暂不可用", 36, MUTED, "mm")

    output = BytesIO()
    image.resize((width, height), Image.Resampling.LANCZOS).save(output, format="PNG")
    return output.getvalue()
