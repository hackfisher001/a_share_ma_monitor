"""One Beijing morning card: last US close plus current onshore Nasdaq ETF quotes."""

from __future__ import annotations

import logging
import math
import time
from datetime import date, datetime, timedelta
from pathlib import Path

from src.etf_premium import PremiumQuote, closing_premiums, fetch_spot_premiums
from src.market_days import beijing_now, read_snapshot, trading_day, write_snapshot
from src.market_rank import WINDOWS
from src.nasdaq_watch import make_daily_card
from src.premium_curve import load_curves
from src.premium_rank import rank_labels, session_window

log = logging.getLogger("ma_monitor")
START = (11, 0)
MAX_WAIT_SECONDS = 90


def _session_status(folder: Path, day: date) -> bool | None:
    """Never mistake the calendar's unverified weekday fallback for an open exchange."""
    if day.weekday() >= 5:
        return False
    trading_day(day, folder)  # Refresh the existing exchange calendar if necessary.
    calendar = read_snapshot(folder / "calendar" / f"{day:%Y-%m}.json")
    raw = (calendar.get("days") or {}).get(day.isoformat())
    return {"1": True, "0": False}.get(raw)


def _prior_session(folder: Path, today: date) -> date | None:
    for offset in range(1, 21):
        day = today - timedelta(days=offset)
        status = _session_status(folder, day)
        if status is None:
            return None
        if status:
            return day
    return None


def _funds(stocks: list[dict]) -> dict[str, str]:
    funds = {}
    for item in stocks:
        if str(item.get("market") or "cn").lower() != "cn" or item.get("theme") != "nasdaq_cn":
            continue
        code = str(item.get("code") or "").strip()
        if len(code) == 6 and code.isdigit():
            funds[code] = str(item.get("name") or code)
    return funds


def _usable(q: PremiumQuote, now: datetime) -> bool:
    # A quote timestamp can advance during a halt. Require positive turnover too.
    try:
        stamp = datetime.fromisoformat(q.as_of)
        return (
            stamp.date() == now.date()
            and (stamp.hour, stamp.minute) >= START
            and -10 <= (now - stamp).total_seconds() <= 120
            and q.amount is not None
            and all(not isinstance(v, bool) and math.isfinite(v) and v > 0
                    for v in (q.amount, q.price, q.iopv))
            and math.isfinite(q.premium_pct)
            and abs((q.price / q.iopv - 1) * 100 - q.premium_pct) < 0.01
        )
    except (ValueError, TypeError, OverflowError):
        return False


def _wait_for_quotes(codes: set[str], *, dry_run: bool) -> dict[str, PremiumQuote]:
    """Get the 11:00 reference premiums, retrying only missing or invalid quotes."""
    deadline = time.monotonic() + (0 if dry_run else MAX_WAIT_SECONDS)
    quotes = {}
    while missing := codes.difference(quotes):
        now = beijing_now()
        batch = fetch_spot_premiums(
            missing, now, now.date(), accept=lambda q, stamp=now: _usable(q, stamp)
        )
        seen = beijing_now()
        for code, q in batch.items():
            if code in missing and q.code == code and _usable(q, seen):
                quotes[code] = q
        if len(quotes) == len(codes):
            break
        left = deadline - time.monotonic()
        if left <= 0 or dry_run:
            break
        time.sleep(min(10, left))
    return quotes


def _signed(pct: float) -> str:
    return "0.00%" if abs(pct) < 0.005 else f"{pct:+.2f}%"


def quote_table(
    folder: Path,
    funds: dict[str, str],
    quotes: dict[str, PremiumQuote],
    now: datetime,
    prior: date | None,
    *,
    curves: list | None = None,
) -> dict:
    rows = []
    sessions = session_window(folder, prior)
    for code, name in funds.items():
        q = quotes.get(code)
        if q is None or q.code != code or not _usable(q, now):
            rows.append(
                {
                    "name": f"{name}\n{code}",
                    "premium": "待更新",
                    **{f"rank{n}": "待更新" for n in WINDOWS},
                }
            )
            continue
        history = closing_premiums(folder, code)
        rows.append(
            {
                "name": f"{name}\n{code} · {q.as_of[11:16]}",
                "premium": _signed(q.premium_pct),
                **rank_labels(q.premium_pct, history, sessions),
            }
        )
    if curves is None:
        curves = load_curves(folder, list(funds), prior)
    return {
        "kind": "nasdaq_morning",
        "title": f"{now:%m/%d} 场内 ETF · 参考溢价",
        "curves": curves or None,
        "columns": [
            {"name": "name", "display_name": "基金 · 北京时间"},
            {"name": "premium", "display_name": "参考溢价"},
            *[{"name": f"rank{n}", "display_name": f"近{n}日溢价"} for n in WINDOWS],
        ],
        "rows": rows,
    }


def split_tables(table: dict) -> list[dict]:
    """Keep each fund's intraday ranks and matching history together on one phone-sized image."""
    rows = table["rows"]
    if len(rows) <= 2:
        return [table]
    curves = table["curves"]
    pages = []
    for start in range(0, len(rows), 2):
        pages.append(
            {
                **table,
                "title": f"{table['title']}  {start // 2 + 1}/{(len(rows) + 1) // 2}",
                "rows": rows[start : start + 2],
                "curves": curves[start : start + 2] if curves else None,
            }
        )
    return pages


def run_morning(
    folder: Path, stocks: list[dict], *, send, dry_run: bool = False, funds: dict[str, str] | None = None
) -> int:
    """Called under run_once.sh's process lock. Skip weekends and duplicate deliveries."""
    now = beijing_now()
    day = now.date()
    if not (START <= (now.hour, now.minute) < (11, 10)):
        log.info("非纳指早报时段，跳过")
        return 0
    path = folder / "nasdaq_morning.json"
    if not dry_run and read_snapshot(path).get("sent_day") == day.isoformat():
        log.info("本交易日已发纳指日报，跳过")
        return 0
    status = _session_status(folder, day)
    if status is False:
        log.info("A股休市，跳过纳指日报")
        return 0
    funds = funds or _funds(stocks)
    # Take the 11:00 observation before slower chart and history requests.
    quotes = _wait_for_quotes(set(funds), dry_run=dry_run)
    observed = beijing_now()
    if status is None and not quotes:
        log.warning("无法确认A股开市，也没有当日成交，跳过纳指日报")
        return 1
    prior = _prior_session(folder, day)
    body, png = make_daily_card(folder, now=now, dry_run=dry_run, include_sp500="513650" in funds)
    # On Monday morning in Beijing the US may still be on Sunday. Name the actual
    # US session instead of implying that the onshore market is closed.
    body = "美东 " + body.removeprefix("休市｜")
    curves = load_curves(folder, list(funds), prior, refresh=True, save=not dry_run)
    table = quote_table(folder, funds, quotes, observed, prior, curves=curves) if funds else None
    if dry_run:
        log.info(
            "[dry-run] 纳指日报 图=%d 溢价图=%d\n%s\n%s",
            len(png or b""),
            sum(map(bool, curves)),
            body,
            table and table["rows"],
        )
        return 0
    channel = send(
        title="纳指日报",
        markdown=body,
        chart_png=png,
        tables=split_tables(table) if table else None,
        chart_after_tables=False,
    )
    write_snapshot(
        path, {"sent_day": day.isoformat(), "time": beijing_now().isoformat(timespec="seconds")}
    )
    log.info("已通过 %s 发送纳指日报，境内ETF有效报价 %d/%d", channel, len(quotes), len(funds))
    return 0
