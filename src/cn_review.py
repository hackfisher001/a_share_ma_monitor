"""Short, date-aligned observations shared by the A-share chart and text fallback."""
from __future__ import annotations

from itertools import accumulate
from math import isfinite

from src import cn_chart
from src.cn_flow import _fmt_amt, _fmt_shares
from src.perf import change_by_trading_days


def pct(n):
    return f"{n:+.2f}%" if n is not None and isfinite(n) else "—"


def amount(n):
    return _fmt_amt(n) if n is not None else "—"


def _holder_line(snap):
    if not snap or not snap.holders:
        return "股东户数暂无披露数据"
    label = snap.holder_scope or "股东"
    points = snap.holder_history or [(snap.holders_as_of, snap.holders)]
    def households(n):
        return f"{n / 10000:.2f}万" if n >= 10000 else str(n)
    trail = " → ".join(f"{d[2:10].replace('-', '/')}  {households(v)}户" for d, v in points)
    change = f"    较上期 {pct(snap.holders_change_pct)}" if snap.holders_change_pct is not None else ""
    return f"{label}    {trail}{change}"


def _share_line(shares):
    if not shares:
        return "交易所份额待更新，暂不估算净申赎"
    def delta(v):
        if v is None:
            return "—"
        if not v:
            return "持平"
        return ("+" if v > 0 else "−") + _fmt_shares(abs(v))
    return (f"{shares.day[5:].replace('-', '/')}  份额 {_fmt_shares(shares.units)}"
            f"    估算净申赎    当日 {delta(shares.day_delta)}    5日 {delta(shares.five_delta)}")


def _compact_holders(snap):
    if not snap or not snap.holders:
        return "股东户数待披露"
    day = snap.holders_as_of[5:10].replace("-", "/")
    label = snap.holder_scope or "股东"
    counts = [n for _, n in snap.holder_history] or [snap.holders]
    trail = "→".join(f"{n / 10000:.2f}" for n in counts)
    delta = f" ({snap.holders_change_pct:+.1f}%)" if snap.holders_change_pct is not None else ""
    return f"{day} {label} {trail}万户{delta}"


def _compact_shares(shares):
    if not shares:
        return []
    def delta(n):
        if n is None:
            return "—"
        return amount(n) + "份" if n else "持平"
    day = shares.day[5:].replace("-", "/")
    return [f"{day} 份额 {_fmt_shares(shares.units)}",
            f"估算净申赎  日 {delta(shares.day_delta)}  5日 {delta(shares.five_delta)}"]


def _signal(trend, five):
    if not trend:
        return "资金历史不足"
    if trend.outflow_rank is not None and trend.outflow_rank >= 95:
        return "今日异常流出"
    if five is not None and five > 0 and trend.five < 0 and trend.out_days >= 4:
        return "5日价涨 · 主力流出"
    if five is not None and five < 0 and trend.five > 0 and sum(x > 0 for x in trend.main[-5:]) >= 4:
        return "5日价跌 · 主力流入"
    if trend.main[-1] > 0 and trend.five < 0:
        return "今日流入 · 5日流出"
    if trend.main[-1] < 0 and trend.five > 0:
        return "今日流出 · 5日流入"
    if trend.five == 0:
        return "5日主力持平"
    return "5日主力净流入" if trend.five > 0 else "5日主力净流出"


def enrich(row, bundle, snap, is_etf, shares):
    t = snap.trend if snap else None
    day, five, twenty = [change_by_trading_days(bundle.hist, bundle.price, n) for n in (1, 5, 20)]
    main = t.main if t else ()
    small = t.small if t else ()
    today = snap.main_net_amt if snap and not snap.flow_issue else None
    rank = t.outflow_rank if t else None
    strength = ""
    if today is not None and today < 0:
        strength = f"流出强度 第{rank:.1f}分位" if rank is not None else "流出分位样本不足"
    volume = snap.volume_label if snap else "量能未取得"
    if snap and snap.volume_ratio is not None:
        volume += f" {snap.volume_ratio:.2f}倍"
        if snap.volume_label in ("放量上涨", "放量下跌", "缩量上涨", "缩量下跌"):
            row["recent"] += "\n" + snap.volume_label
    ownership = _share_line(shares) if is_etf else _holder_line(snap)
    disclosure = ""
    if is_etf and snap and snap.fund_as_of:
        fields = [f"{name} {value:.1f}%" for name, value in
                  (("个人", snap.fund_retail_pct), ("机构", snap.fund_inst_pct))
                  if value is not None and 0 <= value <= 100]
        if fields:
            disclosure = f"{snap.fund_as_of[:10]} 持有人披露    " + "    ".join(fields)
    five_main = amount(t.five) if t else "—"
    count = f"近5日流出 {t.out_days} 天" if t else "—"
    five_small = amount(sum(small[-5:])) if small else "—"
    m20 = amount(sum(main)) if len(main) == 20 else "—"
    s20 = amount(sum(small)) if len(small) == 20 else "—"
    prices = row["spark"]["values"][-21:]
    signal = _signal(t, five)
    row.update(code=bundle.code, detail={
        "holders": _compact_holders(snap) if not is_etf else "",
        "shares": _compact_shares(shares) if is_etf else "",
        "disclosure": disclosure, "net_out": bool(t and t.five < 0),
        "date": bundle.as_of, "signal": signal, "volume": volume, "day": pct(day),
        "five": [pct(five), five_main, five_small], "count": count,
        "twenty": [pct(twenty), m20, s20], "today": amount(today), "rank": strength,
        "history": [prices if len(prices) == 21 and all(isfinite(x) and x > 0 for x in prices) else [],
                    [0, *accumulate(main)] if len(main) == 20 else [],
                    [0, *accumulate(small)] if len(small) == 20 else []],
        "ownership": ownership, "out_days": t.out_days if t else None,
        "issue": snap.flow_issue if snap else "暂无资金数据",
    })
    row["flow"] = "\n".join(cn_chart.rows(row["detail"]))


def add_sse(row, balance, source, checked):
    detail = row["detail"]
    if balance is not None:
        stamp = balance.day[5:].replace("-", "/")
        total = amount(balance.yuan).lstrip("+")
        line = f"{stamp} 融资余额 {total}  日 {amount(balance.daily)}  5日 {amount(balance.five)}"
    else:
        line = "融资余额待更新"
    detail.update(financing=line, qa_checked=checked, qa_source=bool(source))
    if balance and balance.five is not None:
        prior = balance.yuan - balance.five
        if prior > 0:
            detail["financing_pct"] = balance.five / prior * 100
            detail["financing_day"] = stamp
    if source:
        detail["holders"] = "e互动 " + detail["holders"]
        detail["qa_latest"] = f"{source.day[5:].replace('-', '/')} {source.scope} {source.count:,}户"


# Keep routine financing and filing data out of the two-row stock comparison.
FINANCING_MOVE_PCT = 10


def _supplement_summary(tables):
    updates, moves, failed = [], [], []
    for table in tables:
        if table.get("kind") != "cn_trends" or table["etf"]:
            continue
        for row in table["rows"]:
            d = row["detail"]
            name = row["name"].strip("*")
            if d.get("qa_latest"):
                updates.append(f"{name} {d['qa_latest']}")
            if d.get("qa_checked") is False:
                failed.append(name)
            change = d.get("financing_pct")
            if change is not None and abs(change) >= FINANCING_MOVE_PCT:
                moves.append((abs(change), f"{name} {change:+.1f}%（{d['financing_day']}）"))
    lines = []
    if updates:
        lines.append("上证e互动 · " + "、".join(updates))
    if moves:
        lines.append("融资余额近5日变动 · " + "、".join(v for _, v in sorted(moves, reverse=True)))
    if failed:
        lines.append("上证e互动暂未查到 · " + "、".join(failed))
    return "\n".join(lines)


def highlights(tables):
    rows = [r for table in tables if table.get("kind") == "cn_trends" and not table["etf"]
            for r in table["rows"] if r["detail"]["out_days"] is not None]
    extra = _supplement_summary(tables)
    if not rows:
        return extra
    def names(matches):
        return "、".join(r["name"].strip("*") for r in matches[:3]) + ("等" if len(matches) > 3 else "")
    lines = [f"个股近5日主力净流出　{sum(r['detail']['net_out'] for r in rows)}/{len(rows)} 只"]
    extreme = [r for r in rows if r["detail"]["signal"] == "今日异常流出"]
    if extreme:
        lines.append(f"今日主力流出强度达到近120日第95分位　{names(extreme)}")
    persistent = [r for r in rows if r["detail"]["out_days"] == 5]
    if persistent:
        lines.append(f"主力连续5日净流出　{names(persistent)}")
    if extra:
        lines.append(extra)
    return "\n".join(lines)
