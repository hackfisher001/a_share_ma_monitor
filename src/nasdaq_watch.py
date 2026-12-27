"""US daily context and threshold alerts. No orders or changes to the ETF rules."""
from __future__ import annotations

import logging
from datetime import datetime, timedelta
from pathlib import Path

from src.market_days import read_snapshot, write_snapshot
from src.nasdaq_feeds import load_market
from src.nasdaq_review import daily_summary, metrics, recent_position
from src.us_session import in_session, is_session, latest_close, local_time, session_close

log = logging.getLogger("ma_monitor")
MOVES = (3, 5)
DRAWDOWNS = (10, 15, 20, 30)
VOLATILITY = ("VXN", "VIX")


def _fallback(labels: dict) -> str:
    symbols = [key for key, value in labels.items() if value == "CNBC 收盘参考"]
    return ("\n" + "、".join(symbols) + " 使用 CNBC 收盘参考值。") if symbols else ""


def _chart(series: dict, session: str, labels: dict, *, live: bool, include_sp500=False) -> bytes | None:
    try:
        from src.nasdaq_chart import render_chart

        return render_chart(
            series.get("NDX", {}), session, live=live, label=labels.get("NDX", ""),
            volatility=series, labels=labels, include_sp500=include_sp500,
        )
    except Exception as exc:
        log.warning("纳指100走势图生成失败，保留文字提醒 (%s)", type(exc).__name__)
        return None


def make_daily_card(
    folder: Path, *, now: datetime | None = None, dry_run=False, include_sp500=False
) -> tuple[str, bytes | None]:
    """Use one market snapshot for the review and its chart, even across a refresh."""
    local = local_time(now)
    day = latest_close(local)
    try:
        series, labels = load_market(folder, local, day, save=not dry_run)
        body = daily_summary(
            series, day.isoformat(), holiday=not is_session(local.date()), labels=labels
        )
        return body, _chart(series, day.isoformat(), labels, live=False, include_sp500=include_sp500)
    except Exception as exc:
        # The rest of the existing report should still be delivered.
        log.warning("纳指评估暂不可用 (%s)", type(exc).__name__)
        return f"{day:%m/%d} 纳指100收盘数据暂不可用", None


def make_daily(folder: Path, *, now: datetime | None = None, dry_run=False) -> str:
    """Compatibility entry point for text-only report previews."""
    return make_daily_card(folder, now=now, dry_run=dry_run)[0]


def _levels(rows, active):
    """Latch each drawdown and the joint volatility episode until a clear recovery."""
    active = set(active)
    crossed = {}
    dd = rows["NDX"]["drawdown"]
    if dd is not None:
        depth = round(-dd, 8)
        for threshold in DRAWDOWNS:
            key = f"dd{threshold}"
            if depth >= threshold and key not in active:
                active.add(key)
                crossed[key] = f"纳指100距近252个交易日高点的跌幅达到 {threshold}%"
            elif depth <= threshold - 2:
                active.discard(key)

    ranks = {s: rows[s]["percentile"] for s in VOLATILITY}
    hot = [s for s, rank in ranks.items() if rank is not None and rank >= 90]
    if hot and "vol" not in active:
        active.add("vol")
        crossed["vol"] = "、".join(hot) + " 进入近252个交易日最高的 10%"
    elif all(rank is not None and rank < 80 for rank in ranks.values()):
        active.discard("vol")
    return active, crossed


def evaluate(series: dict, session: str, old: dict):
    """Return reasons, state to save after delivery, and the aligned snapshot."""
    rows = metrics(series, session)
    last = old.get("session", "")
    if last > session or rows["NDX"]["price"] is None:
        return [], old, rows
    sent = set(old.get("sent", [])) if last == session else set()
    active = set(old.get("active", []))
    prev = max((d for d in series["NDX"] if d < session), default="")
    if prev and prev > last:
        # A fresh installation or gap should not broadcast a historical crossing.
        active, _ = _levels(metrics(series, prev), active)
    active, crossed = _levels(rows, active)
    reasons = []
    pct = rows["NDX"]["day_pct"]
    if pct is not None:
        direction = "涨" if pct > 0 else "跌"
        reached = [x for x in MOVES if round(abs(pct), 8) >= x and direction + str(x) not in sent]
        if reached:
            reasons.append(f"纳指100单日{direction}幅达到 {max(reached)}%")
            sent.update(direction + str(x) for x in reached)
    fresh = {k: msg for k, msg in crossed.items() if k not in sent}
    # Jumping across several bands in a single poll warrants one reason.
    dd = [msg for k, msg in fresh.items() if k.startswith("dd")]
    if dd:
        reasons.append(dd[-1])
    if "vol" in fresh:
        reasons.append(fresh["vol"])
    sent.update(fresh)
    return reasons, dict(session=session, sent=sorted(sent), active=sorted(active)), rows


def _message(session, rows, labels, live, reasons):
    lines = [f"**{reason}**" for reason in reasons]
    lines.append(f"美东 {session} " + ("盘中" if live else "收盘"))
    for sym, name in (("NDX", "纳指100"), ("VXN", "纳指波动率 VXN"), ("VIX", "标普波动率 VIX")):
        r = rows[sym]
        if r["price"] is None:
            lines.append(name + " 未更新")
            continue
        line = f"{name} {r['price']:,.2f}"
        if r["day_pct"] is not None:
            line += f"（{r['day_pct']:+.2f}%）"
        if sym == "NDX" and r["drawdown"] is not None:
            line += f"　距252日高点 {r['drawdown']:+.2f}%"
        if live and sym in labels:
            line += "　美东 " + labels[sym]
        lines.append(line)
        if sym == "NDX":
            lines.append(recent_position(r))
        if sym == "NDX" and r.get("ma250"):
            delta = 100 * (r["price"] / r["ma250"] - 1)
            lines.append(f"年线（250日） {r['ma250']:,.2f}　距年线 {delta:+.2f}%")
    return "\n".join(lines) + _fallback(labels)


def watch(folder: Path, *, send, now: datetime | None = None, dry_run=False) -> int:
    local = local_time(now)
    day = local.date()
    session = day.isoformat()
    live = in_session(local)
    if not is_session(day) or (not live and not (
        timedelta(minutes=25) <= local - session_close(day) <= timedelta(hours=2)
    )):
        if dry_run:
            log.info("[dry-run] 美股休市或不在检查时段")
        return 0
    path = folder / "nasdaq_alerts.json"
    old = read_snapshot(path)
    series, labels = load_market(folder, local, day, live=live, save=not dry_run)
    reasons, updated, rows = evaluate(series, session, old)
    if rows["NDX"]["price"] is None:
        log.warning("美东 %s 缺少有效纳指100报价，跳过本次检查", session)
        return 0
    if any(rows[s]["percentile"] is None for s in VOLATILITY):
        log.warning("波动率报价或历史未齐，仅检查可用指标")
    if reasons:
        body = _message(session, rows, labels, live, reasons)
        if dry_run:
            log.info("[dry-run] 纳指重要变化\n%s", body)
        else:
            chart = _chart(series, session, labels, live=live)
            send(title="纳指重要变化", markdown=body, prefer_images=False, chart_png=chart)
            log.info("纳指重要变化已合并发送，共 %d 项", len(reasons))
    elif dry_run:
        log.info("[dry-run] %s 纳指无新增重要变化", session)
    if not dry_run and updated != old:
        write_snapshot(path, updated)
    return 0
