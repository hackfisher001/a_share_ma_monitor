"""Public index feeds, aligned to New York sessions. Never cache a live tick as a close."""
from __future__ import annotations

import csv
import io
import logging
import math
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

from src.market_days import read_snapshot, write_snapshot
from src.us_session import is_session, latest_close, local_time, session_close

ET = ZoneInfo("America/New_York")
SYMBOLS = ("NDX", "IXIC", "INX", "VIX", "VXN")
VOL = ("VIX", "VXN")
log = logging.getLogger("ma_monitor")
TIMEOUT = (3, 8)
# The first of 60 chart points needs its own 250-session moving average.
_NDX_REQUIRED = 250 + 60 - 1
_NDX_RETENTION = 320


def price(raw):
    try:
        n = float(str(raw).replace(",", ""))
        return n if math.isfinite(n) and n > 0 else None
    except (TypeError, ValueError):
        return None


def sessions_through(day: date, n=255) -> list[str]:
    days = []
    while len(days) < n:
        if is_session(day):
            days.append(day.isoformat())
        day -= timedelta(days=1)
    return days[::-1]


def history(symbol: str) -> dict[str, float]:
    if symbol in VOL:
        response = requests.get(
            f"https://cdn.cboe.com/api/global/us_indices/daily_prices/{symbol}_History.csv",
            timeout=TIMEOUT,
        )
        response.raise_for_status()
        rows = list(csv.DictReader(io.StringIO(response.text.lstrip("\ufeff"))))[-420:]
    else:
        name = "us." + symbol
        response = requests.get(
            "https://web.ifzq.gtimg.cn/appstock/app/usfqkline/get?param=" + name + ",day,,,330,qfq",
            timeout=TIMEOUT,
        )
        response.raise_for_status()
        block = response.json()["data"][name]
        rows = block.get("day") or block.get("qfqday") or []
    result = {}
    for row in rows:
        try:
            if symbol in VOL:
                day = datetime.strptime(row["DATE"], "%m/%d/%Y").date()
                value = price(row["CLOSE"])
            else:
                day = date.fromisoformat(row[0])
                value = price(row[2])
            if value is not None:
                result[day.isoformat()] = value
        except (TypeError, ValueError, IndexError, KeyError):
            continue
    return result


def _valid_tick(stamp: datetime, now: datetime) -> bool:
    return (stamp.date() == now.date() and is_session(now.date())
            and 570 <= stamp.hour * 60 + stamp.minute and stamp <= session_close(stamp.date())
            and -60 <= (now - stamp).total_seconds() <= 25 * 60)


def tx_live(now: datetime) -> dict:
    response = requests.get("https://qt.gtimg.cn/q=usNDX,usIXIC,usINX", timeout=TIMEOUT)
    response.raise_for_status()
    ticks = {}
    for line in response.content.decode("gbk", errors="replace").split(";"):
        try:
            fields = line.split('"')[1].split("~")
            symbol = fields[2].lstrip(".")
            stamp = datetime.strptime(fields[30], "%Y-%m-%d %H:%M:%S").replace(tzinfo=ET)
            value = price(fields[3])
            if symbol in SYMBOLS[:3] and value and _valid_tick(stamp, now):
                ticks[symbol] = (stamp, value)
        except (IndexError, ValueError):
            continue
    return ticks


def _cnbc_stamp(row: dict) -> datetime | None:
    # A date-only last_time must not hide a precise last_timedate. Wall times
    # with no date are only usable when the same quote supplies a separate date.
    texts = []
    for field in ("last_timedate", "last_time"):
        text = str(row.get(field) or "").strip().upper()
        text = re.sub(r"\s*(?:EDT|EST|ET)$", "", text)
        text = re.sub(r"\s*(?:GMT|UTC|Z)$", "+0000", text)
        text = re.sub(r"\s*([AP])\.?M\.?", r" \1M", text)
        text = re.sub(r"(?<=\d),\s*", " ", text)
        text = re.sub(r"(\d+:\d+:\d+)\.\d+", r"\1", text)
        texts.append(text.strip())
    day_only, clock = None, None
    for text in texts:
        if ":" not in text:
            for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%m/%d/%y"):
                try:
                    day_only = datetime.strptime(text, fmt).replace(tzinfo=ET)
                    break
                except ValueError:
                    continue
            continue
        stamp_text = re.sub(r"(?<=\d)T(?=\d)", " ", text)
        time_fmt = "%I:%M" if re.search(r" [AP]M", text) else "%H:%M"
        if re.search(r"\d+:\d+:\d+", text):
            time_fmt += ":%S"
        if time_fmt.startswith("%I"):
            time_fmt += " %p"
        if re.search(r"[+-]\d{2}:?\d{2}$", text):
            stamp_text = re.sub(r"\s+([+-]\d{2}:?\d{2})$", r"\1", stamp_text)
            time_fmt += "%z"
        for day_fmt in ("%Y-%m-%d ", "%m/%d/%Y ", "%m/%d/%y ", ""):
            try:
                stamp = datetime.strptime(stamp_text, day_fmt + time_fmt)
            except ValueError:
                continue
            if day_fmt:
                return stamp.astimezone(ET) if stamp.tzinfo else stamp.replace(tzinfo=ET)
            clock = stamp.timetz()
    if day_only and clock:
        stamp = datetime.combine(day_only.date(), clock)
        return stamp.astimezone(ET) if stamp.tzinfo else stamp.replace(tzinfo=ET)
    return day_only if not any(":" in text for text in texts) else None


def cnbc(now: datetime, *, live: bool) -> dict:
    url = ("https://quote.cnbc.com/quote-html-webservice/restQuote/symbolType/symbol?"
           "symbols=.VIX%7C.VXN%7C.NDX&requestMethod=itv&noCache=1&partnerId=2&fund=1&exthrs=0&output=json")
    response = requests.get(url, headers={"User-Agent": "Mozilla/5.0",
                                         "Referer": "https://www.cnbc.com/"}, timeout=TIMEOUT)
    response.raise_for_status()
    ticks = {}
    for row in response.json()["FormattedQuoteResult"]["FormattedQuote"]:
        if not isinstance(row, dict):
            continue
        symbol = str(row.get("symbol")).lstrip(".")
        stamp, value = _cnbc_stamp(row), price(row.get("last"))
        if symbol not in ("VXN", "VIX", "NDX") or not stamp or not value or str(row.get("code")) != "0":
            continue
        if live and _valid_tick(stamp, now):
            ticks[symbol] = (stamp, value)
        elif not live and stamp.date() == now.date() and is_session(now.date()):
            close = session_close(now.date())
            # Require the full equity and volatility session to have finished.
            date_only = all(":" not in str(row.get(k)) for k in ("last_time", "last_timedate"))
            if now >= close + timedelta(minutes=25) and (date_only or close <= stamp <= now):
                ticks[symbol] = (stamp, value)
    return ticks


def _quiet(loader, *args, **kwargs):
    try:
        return loader(*args, **kwargs)
    except Exception as exc:
        log.warning("纳指数据 %s %s 暂不可用 (%s)", getattr(loader, "__name__", "source"),
                    args[0] if args and isinstance(args[0], str) else "", type(exc).__name__)
        return {}


def load_market(folder: Path, now: datetime, session: date, *, live=False, save=True):
    """Return series, tick labels. Only closed observations are persisted."""
    now = local_time(now)
    days = sessions_through(session, _NDX_RETENTION)
    target = session.isoformat()
    if days[-1] != target or session > now.date() or (live and session != now.date()):
        raise ValueError("目标交易日无效")
    # Daily k-lines can already contain a provisional bar before the close.
    closed = session < now.date() or now >= session_close(session) + timedelta(minutes=25)
    end = None if closed and not live else -1
    completed = days[:end]
    # During the session today's tick supplies the last of the 309 observations.
    required_ndx = days[-_NDX_REQUIRED:end]
    regular_days = days[-260:end]
    path = folder / "nasdaq_history.json"
    cache = read_snapshot(path)
    out, labels = {}, {}
    av = {k: cache.get(k) if isinstance(cache.get(k), dict) else {} for k in SYMBOLS}
    # Cboe and Nasdaq update at different times. Refresh only the missing series.
    with ThreadPoolExecutor(max_workers=7) as pool:
        work = {}
        for symbol in SYMBOLS:
            required = required_ndx if symbol == "NDX" else regular_days[-252:]
            if any(price(av[symbol].get(d)) is None for d in required):
                work[symbol] = pool.submit(_quiet, history, symbol)
        if live:
            tx = pool.submit(_quiet, tx_live, now)
            backup = pool.submit(_quiet, cnbc, now, live=True)
        for symbol in SYMBOLS:
            fresh = work[symbol].result() if symbol in work else {}
            out[symbol] = {}
            for day in (completed if symbol == "NDX" else regular_days):
                value = price(fresh.get(day)) or price(av[symbol].get(day))
                if value is not None:
                    out[symbol][day] = value
        if save and work and session >= latest_close(now):
            try:
                write_snapshot(path, out)
            except OSError as exc:
                log.warning("纳指历史缓存写入失败 (%s)", type(exc).__name__)
        if live:
            ticks = {}
            for source in (tx.result(), backup.result()):
                for symbol, (stamp, value) in source.items():
                    if (_valid_tick(stamp, now) and price(value) is not None
                            and (symbol not in ticks or stamp > ticks[symbol][0])):
                        ticks[symbol] = (stamp, value)
        elif closed and session == now.date() and any(target not in out[s] for s in ("NDX","VIX","VXN")):
            ticks = _quiet(cnbc, now, live=False)
        else:
            ticks = {}
    for symbol, (stamp, value) in ticks.items():
        if target not in out[symbol] and stamp.date() == session:
            out[symbol][target] = value
            labels[symbol] = stamp.strftime("%H:%M") if live else "CNBC 收盘参考"
    # Mark calendar holes explicitly. A missing close must not shift lookback windows.
    out["NDX"] = {day:out["NDX"].get(day) for day in days}
    return out, labels
