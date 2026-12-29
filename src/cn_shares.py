"""Exchange-published ETF units, separate from secondary-market order flow."""
from __future__ import annotations

import logging
import math
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

import requests

log = logging.getLogger("ma_monitor")


@dataclass(frozen=True)
class ShareChange:
    day: str
    units: float
    day_delta: float | None
    five_delta: float | None


def _units(raw):
    try:
        n = float(str(raw).replace(",", "")) * 10000  # Both exchanges report 万份
        return round(n) if math.isfinite(n) and n > 0 else None
    except (TypeError, ValueError):
        return None


def _sh(day: str) -> dict:
    res = requests.get(
        "https://query.sse.com.cn/commonQuery.do",
        params={"sqlId": "COMMON_SSE_ZQPZ_ETFZL_XXPL_ETFGM_SEARCH_L", "STAT_DATE": day,
                "isPagination": "true", "pageHelp.pageSize": "10000", "pageHelp.pageNo": "1",
                "pageHelp.beginPage": "1", "pageHelp.endPage": "1", "pageHelp.cacheSize": "1"},
        headers={"Referer": "https://www.sse.com.cn/", "User-Agent": "Mozilla/5.0"}, timeout=8,
    )
    res.raise_for_status()
    return {r["SEC_CODE"]: _units(r["TOT_VOL"]) for r in res.json().get("result") or []
            if r.get("STAT_DATE") == day}


def _sz(code: str, first: str, last: str) -> dict:
    res = requests.get(
        "https://fund.szse.cn/api/report/ShowReport/data",
        params={"SHOWTYPE": "JSON", "CATALOGID": "fund_jjgm", "TABKEY": "tab1",
                "txtStart": first, "txtEnd": last, "txtDm": code},
        headers={"Referer": "https://fund.szse.cn/marketdata/fundslist/index.html",
                 "User-Agent": "Mozilla/5.0"}, timeout=8,
    )
    res.raise_for_status()
    return {r["size_date"]: _units(r["current_size"]) for r in res.json()[0]["data"]
            if r.get("fund_code") == code}


def _change(history: dict, days: list[str]) -> ShareChange | None:
    # Only compare exact sessions. Never move a missing baseline to a nearby date.
    if len(days) < 7 or days != sorted(set(days)):
        return None
    for i in (-1, -2):
        current = history.get(days[i])
        if current:
            def delta(n):
                base = history.get(days[i - n])
                # A split or consolidation can dwarf the usual creation/redemption.
                if base and 0.5 < current / base < 2:
                    return current - base
                return None
            return ShareChange(days[i], current, delta(1), delta(5))
    return None


def exchange_shares(codes: list[str], days: list[str]) -> dict:
    if not codes or len(days) < 7:
        return {}
    days = days[-7:]
    jobs = {}
    with ThreadPoolExecutor(max_workers=3) as pool:
        if any(c.startswith("5") for c in codes):
            for i in (-1, -2, -3, -6, -7):
                jobs[days[i]] = pool.submit(_sh, days[i])
        for c in codes:
            if c.startswith("1"):
                jobs[c] = pool.submit(_sz, c, days[0], days[-1])
        data = {}
        for key, job in jobs.items():
            try:
                data[key] = job.result()
            except Exception as exc:
                log.warning("ETF 份额缺失 %s (%s)", key, type(exc).__name__)
    result = {}
    for code in codes:
        hist = (data.get(code, {}) if code.startswith("1")
                else {d: data.get(d, {}).get(code) for d in days})
        result[code] = _change(hist, days)
    return result
