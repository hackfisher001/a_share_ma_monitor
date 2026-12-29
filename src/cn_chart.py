"""Compact 20-session comparisons inside the last column of the daily table."""
from __future__ import annotations


def rows(detail):
    """Shared by individual stocks and ETFs, including the text-only fallback."""
    if detail["issue"]:
        return [detail["issue"]]
    return [f"{label}  近5日 {detail['five'][i]}  近20日 {detail['twenty'][i]}"
            for i, label in enumerate(("主力", "小单"), 1)]


def draw_net_flow(draw, detail, box, scale, font):
    """The same right edges for both time windows in the header and every stock."""
    x, top, right, bottom = box
    mid = (top + bottom) / 2
    ends = (x + (right - x) * 0.575, right)
    muted = "#53657A"
    if detail is None:
        draw.text((x, mid), "净流入额", fill=muted, font=font(14 * scale), anchor="lm")
        for end, title in zip(ends, ("近5日", "近20日")):
            draw.text((end, mid), title, fill=muted, font=font(14 * scale), anchor="rm")
        return
    if detail["issue"]:
        draw.text((x, mid), "资金数据待更新", fill=muted, font=font(14 * scale), anchor="lm")
        return
    for i, (label, offset) in enumerate((("主力", -14), ("小单", 14)), 1):
        y = mid + offset * scale
        draw.text((x, y), label, font=font(15 * scale), fill="#263B54", anchor="lm")
        for end, key in zip(ends, ("five", "twenty")):
            value = detail[key][i]
            color = "#BF3F30" if value.startswith("+") else "#007863" if value.startswith("-") else muted
            size = 15 * scale
            while size > 10 * scale and draw.textlength(value, font=font(size)) > 89 * scale:
                size -= 1
            draw.text((end, y), value, fill=color, font=font(size), anchor="rm")
