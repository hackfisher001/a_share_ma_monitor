"""Beijing time, SZSE trading days and small atomic JSON snapshots."""
from __future__ import annotations

import calendar
import json
import logging
import os
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile

import requests

BJ = timezone(timedelta(hours=8))
log = logging.getLogger("ma_monitor")


def beijing_now() -> datetime:
    return datetime.now(BJ).replace(tzinfo=None)


def read_snapshot(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def write_snapshot(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile("w", dir=path.parent, encoding="utf-8", delete=False) as handle:
        tmp = Path(handle.name)
        try:
            json.dump(value, handle, ensure_ascii=False, allow_nan=False)
            handle.close()
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)


def trading_day(day: date, data_dir: Path) -> bool:
    if day.weekday() >= 5:
        return False
    month = day.strftime("%Y-%m")
    path = data_dir / "calendar" / (month + ".json")
    cached = read_snapshot(path)
    now = datetime.now(BJ).timestamp()
    days = cached.get("days") or {}
    if cached.get("refresh_at", 0) <= now:
        try:
            resp = requests.get(
                "https://www.szse.cn/api/report/exchange/onepersistenthour/monthList",
                params={"month": month}, timeout=(2, 4),
            )
            resp.raise_for_status()
            rows = {r["jyrq"]: str(r["jybz"]) for r in resp.json()["data"]}
            expected = {f"{month}-{i:02}" for i in range(1, calendar.monthrange(day.year, day.month)[1]+1)}
            if not expected.issubset(rows) or any(rows[k] not in {"0","1"} for k in expected):
                raise ValueError("交易日历数据不完整")
            days = rows
            ttl = 86400
        except Exception as exc:
            log.warning("深交所日历暂不可用，沿用缓存或工作日规则 %s", type(exc).__name__)
            ttl = 1800
        try:
            write_snapshot(path, {"days": days, "refresh_at": now + ttl})
        except OSError:
            log.warning("交易日历未能写入缓存")
    return days.get(day.isoformat(), "1") == "1"


def latest_session(now: datetime, data_dir: Path) -> date:
    day = now.date()
    if (now.hour, now.minute) < (9, 30):
        day -= timedelta(days=1)
    for _ in range(20):
        if trading_day(day, data_dir):
            return day
        day -= timedelta(days=1)
    raise ValueError("交易日历异常")


def premium_scan_time(now: datetime, data_dir: Path) -> bool:
    hm = now.hour * 100 + now.minute
    return (930 <= hm <= 1130 or 1300 <= hm <= 1508) and trading_day(now.date(), data_dir)
