"""Targeted ETF indicative premiums with a per-symbol fallback and session checks."""
from __future__ import annotations

import logging
import time
import math
from datetime import date, datetime, timedelta
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Callable

import requests
from src.market_days import BJ, beijing_now, latest_session, read_snapshot, write_snapshot

import akshare as ak
import pandas as pd

log = logging.getLogger("ma_monitor")

# Historical (price vs published NAV) baseline — slow, refresh rarely.
_HIST_TTL_SEC = 6 * 3600.0
_hist_at: dict[str, float] = {}
_hist_rows: dict[str, "PremiumBaseline"] = {}

HIST_WINDOW = 250
# Warn only when current premium is in this symbol's own top decile.
UNUSUAL_PERCENTILE = 90.0


@dataclass(frozen=True)
class PremiumBaseline:
    """Trailing distribution of (收盘价 / 单位净值 - 1), in percent."""

    median_pct: float
    p90_pct: float
    samples: int
    # Buy-window ranks. Older callers that only pass median/p90 still work —
    # cheap checks then fall back to median.
    p10_pct: float | None = None
    p25_pct: float | None = None

    @property
    def cheap_pct(self) -> float:
        """Upper edge of the '相对便宜' band: prefer P25, else median."""
        if self.p25_pct is not None:
            return self.p25_pct
        return self.median_pct


@dataclass(frozen=True)
class PremiumQuote:
    code: str
    name: str
    price: float
    iopv: float
    # (price - iopv) / iopv * 100. Positive = trading above NAV.
    premium_pct: float
    baseline: PremiumBaseline | None = None
    source: str = ""
    as_of: str = ""
    amount: float | None = None
    prev_premium_pct: float | None = None
    prev_day: str = ""
    prev_close: float | None = None

    @property
    def unusual(self) -> bool:
        """True when rich vs this ETF's own recent history, not a global cutoff."""
        if self.baseline is None or self.baseline.samples < 60:
            return False
        return self.premium_pct >= self.baseline.p90_pct

    @property
    def cheap(self) -> bool:
        """True when premium is in this ETF's own cheapest quartile."""
        if self.baseline is None or self.baseline.samples < 60:
            return False
        return self.premium_pct <= self.baseline.cheap_pct

    def markdown_line(self) -> str:
        line = (
            f"**溢价：** {self.premium_pct:+.1f}%　"
            f"现价 {self.price:.3f} / 参考净值 {self.iopv:.4f}"
        )
        if self.as_of:
            line += f"　{self.source} {self.as_of[5:16]}"
        if self.prev_premium_pct is not None:
            line += f"\n较 {self.prev_day[5:]} 收盘 {self.premium_pct - self.prev_premium_pct:+.2f} 个百分点"
        if self.baseline is not None and self.baseline.samples >= 60:
            line += f"　近一年中位 {self.baseline.median_pct:+.1f}%（按公布净值）"
            if self.baseline.p25_pct is not None:
                line += f"　较低四分位 {self.baseline.p25_pct:+.1f}%"
        if self.unusual:
            line += (
                "\n**注意：** 相对自身历史偏高"
                f"（≥近一年 {UNUSUAL_PERCENTILE:.0f} 分位 "
                f"{self.baseline.p90_pct:+.1f}%）"
            )
        elif self.cheap:
            line += (
                "\n**窗口：** 相对自身历史偏低"
                f"（≤近一年 25 分位 {self.baseline.cheap_pct:+.1f}%）"
            )
        return line

    def short_label(self) -> str:
        return f"溢价 {self.premium_pct:+.1f}%"

def _to_float(raw, *, allow_percent: bool = True) -> float | None:
    if raw is None:
        return None
    try:
        text = str(raw).strip()
        if allow_percent:
            text = text.replace("%", "")
        if text in {"", "-", "--", "None", "nan"}:
            return None
        value = float(text)
        return value if math.isfinite(value) else None
    except (TypeError, ValueError):
        return None


def parse_eastmoney_etf_row(
    row: dict,
    *,
    baseline: PremiumBaseline | None = None,
) -> PremiumQuote | None:
    """Build a PremiumQuote from one fund_etf_spot_em row (dict-like)."""
    code = str(row.get("代码") or "").strip().zfill(6)
    price = _to_float(row.get("最新价"))
    iopv = _to_float(row.get("IOPV实时估值"))
    if not code.isdigit() or len(code) != 6 or code == "000000" or price is None or iopv is None or iopv <= 0 or price <= 0:
        return None
    # Prefer computing from price/IOPV so the sign is unambiguous.
    premium = (price / iopv - 1.0) * 100.0
    if not math.isfinite(premium):
        return None
    # Cross-check against 基金折价率 when present: ours should ≈ -折价率.
    listed = _to_float(row.get("基金折价率"))
    if listed is not None and abs(premium + listed) > 0.2:
        log.warning(
            "ETF %s 溢价口径异常: 现价/IOPV=%+.2f%% 与 -折价率=%+.2f%% 不一致",
            code,
            premium,
            -listed,
        )
        return None
    prev_close = _to_float(row.get("昨收"), allow_percent=False)
    return PremiumQuote(
        code=code,
        name=str(row.get("名称") or "").strip(),
        price=price,
        iopv=iopv,
        premium_pct=premium,
        baseline=baseline,
        prev_close=prev_close if prev_close is not None and prev_close > 0 else None,
    )


def load_premium_baseline(code: str, *, force: bool = False) -> PremiumBaseline | None:
    """Trailing-year premium distribution from 收盘价 / 公布单位净值.

    QDII NAV is often a day behind the share price, so the level is approximate;
    the *rank* of today's premium within that series is still the right question
    ("is this rich for *this* fund?").
    """
    code = str(code).strip().zfill(6)
    now = time.monotonic()
    if (
        not force
        and code in _hist_rows
        and (now - _hist_at.get(code, 0.0)) < _HIST_TTL_SEC
    ):
        return _hist_rows[code]

    try:
        from src.fetch_quotes import fetch_history

        px = fetch_history(code, "cn").copy()
        px["date"] = pd.to_datetime(px["date"]).dt.normalize()
        price = px.set_index("date")["close"].astype(float)

        nav = ak.fund_open_fund_info_em(symbol=code, indicator="单位净值走势")
        nav["净值日期"] = pd.to_datetime(nav["净值日期"]).dt.normalize()
        unit = nav.set_index("净值日期")["单位净值"].astype(float)

        joined = pd.DataFrame({"price": price, "nav": unit}).dropna().sort_index()
        joined = joined[(joined.price > 0) & (joined.nav > 0)].tail(HIST_WINDOW)
        if len(joined) < 60 or not 0 <= (beijing_now().date() - joined.index[-1].date()).days <= 14:
            return None
        prem = (joined["price"] / joined["nav"] - 1.0) * 100.0
        baseline = PremiumBaseline(
            median_pct=float(prem.median()),
            p90_pct=float(prem.quantile(UNUSUAL_PERCENTILE / 100.0)),
            samples=int(len(prem)),
            p10_pct=float(prem.quantile(0.10)),
            p25_pct=float(prem.quantile(0.25)),
        )
    except Exception as exc:
        log.warning("拉取 %s 历史溢价失败: %s", code, exc)
        return None

    _hist_rows[code] = baseline
    _hist_at[code] = now
    return baseline


def _eastmoney(codes: set[str]) -> dict[str, PremiumQuote]:
    ids = ",".join(("1." if c.startswith("5") else "0.") + c for c in sorted(codes))
    resp = requests.get(
        "https://push2.eastmoney.com/api/qt/ulist.np/get",
        params={"secids": ids, "fields": "f12,f14,f2,f402,f441,f124,f297,f31,f32,f6,f18",
                "fltt": 2, "invt": 2},
        headers={"Referer": "https://quote.eastmoney.com/", "User-Agent": "Mozilla/5.0"},
        timeout=(2.5, 5),
    )
    resp.raise_for_status()
    rows = resp.json()["data"]["diff"]
    out = {}
    for row in rows:
        try:
            code = str(row["f12"])
            if code not in codes:
                continue
            stamp = datetime.fromtimestamp(int(row["f124"]), BJ)
            if stamp.strftime("%Y%m%d") != str(row["f297"]):
                continue
            quote = parse_eastmoney_etf_row({
                "代码": code, "名称": row.get("f14"), "最新价": row["f2"], "昨收": row.get("f18"),
                "IOPV实时估值": row["f441"], "基金折价率": row.get("f402"),
            })
            if quote is not None:
                out[code] = replace(quote, source="东方财富", as_of=stamp.strftime("%Y-%m-%d %H:%M:%S"),
                                    amount=_to_float(row.get("f6")))
        except (TypeError, KeyError, ValueError, OverflowError, OSError):
            continue
    return out


def _tencent(codes: set[str]) -> dict[str, PremiumQuote]:
    ids = ",".join(("sh" if c.startswith("5") else "sz") + c for c in sorted(codes))
    resp = requests.get("https://qt.gtimg.cn/q=" + ids, timeout=(2.5, 5))
    resp.raise_for_status()
    out = {}
    for raw in resp.content.decode("gbk", errors="replace").split(";"):
        try:
            fields = raw.split('"')[1].split("~")
            code = fields[2]
            if code not in codes or fields[61] != "ETF":
                continue
            stamp = datetime.strptime(fields[30], "%Y%m%d%H%M%S")
            # TX field 77 is a premium, opposite in sign to EM f402. Field 81
            # is a published NAV and must never substitute for field 78.
            listed = _to_float(fields[77])
            if listed is None:
                continue
            quote = parse_eastmoney_etf_row({
                "代码": code, "名称": fields[1], "最新价": fields[3], "昨收": fields[4],
                "IOPV实时估值": fields[78], "基金折价率": -listed,
            })
            if quote is not None:
                amount = _to_float(fields[37])  # 万元
                out[code] = replace(quote, source="腾讯行情", as_of=stamp.isoformat(" "),
                                    amount=amount * 10000 if amount is not None else None)
        except (IndexError, ValueError):
            continue
    return out


def _fresh(quote: PremiumQuote, now: datetime, session: date) -> bool:
    try:
        stamp = datetime.fromisoformat(quote.as_of)
    except ValueError:
        return False
    if stamp.date() != session or stamp > now + timedelta(seconds=60):
        return False
    hm = stamp.hour * 100 + stamp.minute
    if hm < 925:
        return False
    current = now.hour * 100 + now.minute
    if now.date() > session or current >= 1500:
        return hm >= 1500
    if 1130 <= current < 1300:
        return hm >= 1129
    return (now - stamp).total_seconds() <= 300


def fetch_spot_premiums(
    codes: set[str], now: datetime, session: date, *,
    accept: Callable[[PremiumQuote], bool] | None = None,
) -> dict[str, PremiumQuote]:
    """One batch per feed. Retry only missing symbols, never reuse an old price."""
    result = {}
    for loader in (_tencent, _eastmoney):
        missing = codes.difference(result)
        if not missing:
            break
        try:
            batch = loader(missing)
            for code, q in batch.items():
                if (code in missing and q.code == code and _fresh(q, now, session)
                        and (accept is None or accept(q))):
                    result[code] = q
                else:
                    log.warning("ETF %s %s 行情过期或日期不符 %s", code, q.source, q.as_of)
        except Exception as exc:
            log.warning("ETF 批量行情 %s 暂不可用 (%s)", loader.__name__, type(exc).__name__)
    return result


def _baseline(code: str, path: Path, now: datetime, force: bool = False) -> PremiumBaseline | None:
    # Cron starts a new process every five minutes. Cache *statistics* on disk,
    # not an intraday indicative value. At most three days of outage are tolerated.
    saved = read_snapshot(path)
    cached = None
    try:
        age = (now - datetime.fromisoformat(saved["at"])).total_seconds()
        if 0 <= age < 3 * 86400:
            cached = PremiumBaseline(**saved["baseline"])
            if not force and age < _HIST_TTL_SEC:
                return cached
    except (ValueError, TypeError, KeyError):
        pass
    baseline = load_premium_baseline(code, force=force)
    if baseline is None:
        if cached:
            log.warning("%s 暂用历史溢价统计，更新于 %s", code, saved["at"])
        return cached
    try:
        write_snapshot(path, {"at": now.isoformat(), "baseline": asdict(baseline)})
    except OSError as exc:
        log.warning("历史统计缓存写入失败 %s", exc)
    return baseline


def closing_premiums(data_dir: Path, code: str) -> dict[str, float]:
    """Price vs closing IOPV, keyed by trading date. Never substitute published NAV."""
    if len(code) != 6 or not code.isascii() or not code.isdigit():
        return {}
    history = read_snapshot(data_dir / "etf" / f"{code}-closes.json")
    result = {}
    for day, raw in history.items():
        value = _to_float(raw, allow_percent=False)
        if value is not None and value > -100:
            result[day] = value
    return result


def previous_premium(data_dir: Path, code: str, session: date) -> float | None:
    """Read the closing premium for exactly the requested trading date."""
    return closing_premiums(data_dir, code).get(session.isoformat())


def collect_premiums(codes: set[str], data_dir: Path, *, now: datetime | None = None,
                     save: bool = True, force: bool = False,
                     archive_codes: set[str] | None = None) -> dict[str, PremiumQuote]:
    """Save extra morning closes without passing those funds to trading alerts."""
    codes = {str(c).zfill(6) for c in codes if str(c).isdigit() and len(str(c)) <= 6}
    now = now or beijing_now()
    archive = set()
    if save and 15 <= now.hour < 17:
        archive = {c for c in (archive_codes or ()) if len(c) == 6 and c.isascii() and c.isdigit()} - codes
    if not codes and not archive:
        return {}
    try:
        session = latest_session(now, data_dir)
        if session != now.date():
            archive.clear()
        quotes = fetch_spot_premiums(codes | archive, now, session)
    except Exception as exc:
        log.warning("ETF 行情不可用 %s", type(exc).__name__)
        return {}
    directory = data_dir / "etf"
    for code, quote in list(quotes.items()):
        if code in archive:
            del quotes[code]
            if not quote.amount or not math.isfinite(quote.amount) or quote.amount <= 0:
                continue
        path = directory / (code + "-closes.json")
        history = read_snapshot(path)
        today = quote.as_of[:10]
        previous = max((day for day in history if day < today), default="")
        prior = _to_float(history.get(previous))
        baseline = None
        try:
            if save and quote.as_of[11:16] >= "15:00" and (quote.amount is None or quote.amount > 0):
                history[today] = quote.premium_pct
                # 120 plotted closes plus enough earlier history for each 250-day average.
                write_snapshot(path, {k: history[k] for k in sorted(history)[-480:]})
        except (OSError, ValueError, TypeError) as exc:
            log.warning("ETF %s 收盘溢价保存失败 %s", code, type(exc).__name__)
        if code in archive:
            continue
        try:
            baseline = _baseline(code, directory / (code + "-baseline.json"), now, force)
        except Exception as exc:
            log.warning("ETF %s 历史数据不可用 %s", code, type(exc).__name__)
        quotes[code] = replace(quote, baseline=baseline, prev_premium_pct=prior, prev_day=previous)
        log.info("ETF %s %s %s 参考溢价 %+.2f%% 历史样本 %d", code, quote.source, quote.as_of,
                 quote.premium_pct, baseline.samples if baseline else 0)
    log.info("ETF 溢价覆盖 %d/%d，缺失 %s", len(quotes), len(codes),
             ",".join(sorted(codes.difference(quotes))) or "无")
    return quotes


def lookup_premium(code: str, *, force: bool = False) -> PremiumQuote | None:
    code = str(code).strip().zfill(6)
    return collect_premiums({code}, Path("data"), force=force).get(code)


def clear_premium_cache() -> None:
    _hist_rows.clear()
    _hist_at.clear()
