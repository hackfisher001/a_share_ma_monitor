"""A 股量能（放量/缩量）+ 资金结构（主力/大单/小单）+ 持有人信息。

数据：
- 量能：日线成交量 vs 近 20 日中位
- 资金：东方财富资金流向（按成交单大小展示，不推断交易者身份）
- 个股：股东户数（监管披露的户数）
- ETF/基金：持有人结构（个人/机构占比 + 总份额）。基金一般不披「户数」，
  公开口径是结构占比，不是拿不到。
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from math import isfinite
from typing import Any

import pandas as pd
import requests

from src.cn_volume import matched_volume
from src.market_rank import percentile

log = logging.getLogger(__name__)

VOLUME_LOOKBACK = 20
VOLUME_HIGH = 1.3
VOLUME_LOW = 0.7
# 涨跌幅绝对值低于此视为「平盘」，不标放量/缩量涨跌
FLAT_PCT = 0.15


@dataclass(frozen=True)
class FlowTrend:
    main: tuple[float, ...]
    small: tuple[float, ...]
    outflow_rank: float | None

    @property
    def five(self):
        return sum(self.main[-5:])

    @property
    def out_days(self):
        return sum(x < 0 for x in self.main[-5:])


def _trend(df, hist, include_small=True):
    if df is None or "主力净流入-净额" not in df:
        return None

    def series(column, count):
        days = _days(hist, "date", count)
        if column not in df or not days or days != _days(df, "日期", count):
            return ()
        values = tuple(_num(v) for v in df[column].tail(count))
        return values if None not in values else ()

    key = "主力净流入-净额"
    values = series(key, 121)
    main = values[-20:] or series(key, 20) or series(key, 5)
    if not main:
        return None
    # Larger net outflows have higher ranks. Exclude today from the reference set.
    rank = percentile(-main[-1], [-v for v in values[:-1]]) if values and main[-1] < 0 else None
    small = ()
    if include_small:
        small = series("小单净流入-净额", len(main)) or series("小单净流入-净额", 5)
    return FlowTrend(main, small, rank)


@dataclass(frozen=True)
class CnFlowSnapshot:
    volume_label: str
    volume_ratio: float | None
    change_pct: float | None
    main_net_pct: float | None
    big_net_pct: float | None
    retail_net_pct: float | None
    main_net_amt: float | None
    holders: int | None
    holders_change_pct: float | None
    flow_as_of: str = ""
    holders_as_of: str = ""
    # 基金持有人结构（ETF）；与股东户数二选一展示
    fund_retail_pct: float | None = None  # 个人持有比例
    fund_inst_pct: float | None = None  # 机构持有比例
    fund_shares: float | None = None  # 总份额（份）
    fund_as_of: str = ""
    # 近 N 日小单净流入占比。保留 retail_ 字段以兼容已有配置。
    retail_stance: str = ""  # dump / sellish / neutral / buyish
    retail_stance_label: str = ""
    retail_week_mean: float | None = None
    retail_outflow_days: int | None = None
    flow_issue: str = ""
    trend: FlowTrend | None = None
    holder_scope: str = ""
    holder_history: tuple[tuple[str, int], ...] = ()

    def cell_text(self) -> str:
        lines = [self.volume_label]
        if self.volume_ratio is not None:
            lines[0] = f"{self.volume_label}(量比{self.volume_ratio:.1f})"

        money_parts: list[str] = []
        if self.main_net_pct is not None:
            money_parts.append(f"主力{_fmt_signed_pct(self.main_net_pct)}")
        if self.big_net_pct is not None:
            money_parts.append(f"大单{_fmt_signed_pct(self.big_net_pct)}")
        if self.retail_net_pct is not None:
            money_parts.append(f"小单{_fmt_signed_pct(self.retail_net_pct)}")
        stamp = f"（{self.flow_as_of}）" if self.flow_as_of else ""
        if self.flow_issue:
            lines.append(self.flow_issue)
        elif money_parts:
            lines.append("净流入占比" + stamp)
            lines.append("　".join(money_parts))
        elif self.main_net_amt is not None:
            lines.append(f"主力净额 {_fmt_amt(self.main_net_amt)}{stamp}")
        else:
            lines.append("资金流向未取得")

        if self.retail_stance_label and not self.flow_issue:
            extra = ""
            if self.retail_week_mean is not None:
                extra = f" · 均{_fmt_signed_pct(self.retail_week_mean)}"
            if (
                self.retail_outflow_days is not None
                and self.retail_stance in ("dump", "sellish")
            ):
                extra += f"（{self.retail_outflow_days}日净流出）"
            lines.append(f"{self.retail_stance_label}{extra}")

        if self.holders is not None:
            hc = ""
            if self.holders_change_pct is not None:
                hc = f"({_fmt_signed_pct(self.holders_change_pct)})"
            period = f"（{self.holders_as_of[:10]}）" if self.holders_as_of else ""
            lines.append(f"{self.holder_scope or '股东'}{_fmt_holders(self.holders)}{hc}{period}")
        elif self.fund_retail_pct is not None or self.fund_inst_pct is not None:
            parts: list[str] = []
            if self.fund_retail_pct is not None:
                parts.append(f"个人{self.fund_retail_pct:.1f}%")
            if self.fund_inst_pct is not None:
                parts.append(f"机构{self.fund_inst_pct:.1f}%")
            line = "持有人 " + "　".join(parts)
            if self.fund_shares is not None and self.fund_shares > 0:
                line += f"　份额{_fmt_shares(self.fund_shares)}"
            if self.fund_as_of:
                line += f"（{self.fund_as_of[:10]}）"
            lines.append(line)
        return "\n".join(lines)


def _fmt_signed_pct(v: float) -> str:
    return f"{v:+.1f}%"


def _fmt_amt(v: float) -> str:
    av = abs(v)
    sign = "+" if v > 0 else ("-" if v < 0 else "")
    if av >= 1e8:
        return f"{sign}{av / 1e8:.2f}亿"
    if av >= 1e4:
        return f"{sign}{av / 1e4:.0f}万"
    return f"{v:.0f}"


def _fmt_holders(n: int) -> str:
    if n >= 10000:
        return f"{n / 10000:.1f}万户"
    return f"{n}户"


def _fmt_shares(n: float) -> str:
    """总份额（份）→ 亿份。"""
    if n >= 1e8:
        return f"{n / 1e8:.2f}亿份"
    if n >= 1e4:
        return f"{n / 1e4:.0f}万份"
    return f"{n:.0f}份"


def _num(v: Any) -> float | None:
    try:
        value = float(v)
        return value if isfinite(value) else None
    except (TypeError, ValueError):
        return None


def _day(value: Any) -> str:
    if value is None or pd.isna(value):
        return ""
    try:
        day = pd.Timestamp(str(value))
        return "" if pd.isna(day) else day.date().isoformat()
    except (TypeError, ValueError, OverflowError):
        return ""


def _days(frame: pd.DataFrame | None, column: str, count: int) -> list[str]:
    if frame is None or column not in frame or len(frame) < count:
        return []
    days = [_day(v) for v in frame[column].tail(count)]
    return days if all(days) and days == sorted(set(days)) else []


def cn_market_tag(code: str) -> str:
    c = str(code).strip().zfill(6)
    if c.startswith(("5", "6", "9")):
        return "sh"
    return "sz"


def day_change_pct(hist: pd.DataFrame, price: float) -> float | None:
    if hist is None or hist.empty or "close" not in hist.columns:
        return None
    if len(hist) < 2:
        return None
    prev = _num(hist["close"].iloc[-2])
    last = _num(price)
    if prev is None or prev <= 0 or last is None or last <= 0:
        return None
    return (last / prev - 1.0) * 100.0


def classify_volume_move(
    hist: pd.DataFrame,
    change_pct: float | None,
    *,
    lookback: int = VOLUME_LOOKBACK,
    high: float = VOLUME_HIGH,
    low: float = VOLUME_LOW,
) -> tuple[str, float | None]:
    """Return (label, volume_ratio vs prior lookback median)."""
    if hist is None or hist.empty or "volume" not in hist.columns:
        return "量能未取得", None
    # Do not drop the final missing observation and call yesterday's volume today's.
    today = _num(hist["volume"].iloc[-1])
    chg = _num(change_pct)
    if today is None or today <= 0 or chg is None:
        return "量能未取得", None
    base = pd.to_numeric(hist["volume"].iloc[-(lookback + 1) : -1], errors="coerce")
    if len(base) < lookback or not all((_num(v) or 0) > 0 for v in base):
        return "量能历史不足", None
    ratio = today / float(base.median())

    if abs(chg) < FLAT_PCT:
        if ratio >= high:
            label = "放量平盘"
        elif ratio <= low:
            label = "缩量平盘"
        else:
            label = "平量平盘"
        return label, ratio

    down = chg < 0
    if ratio >= high:
        label = "放量下跌" if down else "放量上涨"
    elif ratio <= low:
        label = "缩量下跌" if down else "缩量上涨"
    else:
        label = "平量下跌" if down else "平量上涨"
    return label, ratio


def _retry(fn, *, attempts: int = 2, delay: float = 1.0):
    last: Exception | None = None
    for i in range(attempts):
        try:
            return fn()
        except Exception as exc:
            last = exc
            if i < attempts - 1:
                time.sleep(delay * (i + 1))
    assert last is not None
    raise last


@dataclass(frozen=True)
class RetailDumpConfig:
    """近一周小单净流入占比，仅用于报告。"""

    enabled: bool = True
    lookback_days: int = 5
    # 近 N 日小单净占比均值 ≤ 此值，且流出天数够 → 在卖
    mean_dump_pct: float = -2.0
    min_outflow_days: int = 3
    mean_strong_dump_pct: float = -3.0
    min_strong_outflow_days: int = 4
    # 在买：均值 ≥ 此值
    mean_buyish_pct: float = 1.5

    @classmethod
    def from_dict(cls, raw: dict | None) -> "RetailDumpConfig":
        raw = raw or {}
        return cls(
            enabled=bool(raw.get("enabled", True)),
            lookback_days=max(3, int(raw.get("lookback_days", 5))),
            mean_dump_pct=float(raw.get("mean_dump_pct", -2.0)),
            min_outflow_days=max(1, int(raw.get("min_outflow_days", 3))),
            mean_strong_dump_pct=float(raw.get("mean_strong_dump_pct", -3.0)),
            min_strong_outflow_days=max(1, int(raw.get("min_strong_outflow_days", 4))),
            mean_buyish_pct=float(raw.get("mean_buyish_pct", 1.5)),
        )


def fetch_fund_flow_df(code: str) -> pd.DataFrame | None:
    """Full fund-flow history frame (oldest→newest)."""
    import akshare as ak

    code = str(code).strip().zfill(6)
    market = cn_market_tag(code)

    def _load():
        df = ak.stock_individual_fund_flow(stock=code, market=market)
        if df is None or df.empty:
            raise ValueError("empty fund flow")
        return df

    try:
        df = _retry(_load)
    except Exception as exc:
        log.warning("资金流向失败 %s: %s", code, exc)
        return None
    return df


def fetch_fund_flow_row(code: str) -> dict[str, Any] | None:
    """Latest daily fund-flow row from Eastmoney via akshare."""
    df = fetch_fund_flow_df(code)
    if df is None or df.empty:
        return None
    row = df.iloc[-1]
    main_pct = _num(row.get("主力净流入-净占比"))
    big_pct = _num(row.get("大单净流入-净占比"))
    retail_pct = _num(row.get("小单净流入-净占比"))
    return {
        "as_of": _day(row.get("日期")),
        "main_net_pct": main_pct,
        "big_net_pct": big_pct,
        "retail_net_pct": retail_pct,
        "main_net_amt": _num(row.get("主力净流入-净额")),
        "_df": df,
    }


def retail_series_from_df(df: pd.DataFrame, lookback: int = 5) -> list[float]:
    if df is None or df.empty:
        return []
    col = "小单净流入-净占比"
    if col not in df.columns:
        return []
    vals: list[float] = []
    for v in df[col].tail(lookback).tolist():
        n = _num(v)
        if n is not None:
            vals.append(n)
    return vals


def week_price_change_pct(hist: pd.DataFrame, price: float, lookback: int = 5) -> float | None:
    if hist is None or hist.empty or "close" not in hist.columns:
        return None
    closes = hist["close"].astype(float)
    if len(closes) < lookback + 1:
        if len(closes) < 2:
            return None
        prev = float(closes.iloc[0])
    else:
        prev = float(closes.iloc[-(lookback + 1)])
    if prev <= 0:
        return None
    last = float(price) if price and price > 0 else float(closes.iloc[-1])
    return (last / prev - 1.0) * 100.0


def classify_retail_stance(
    retail_pcts: list[float],
    *,
    week_change_pct: float | None = None,
    cfg: RetailDumpConfig | None = None,
) -> tuple[str, str, float | None, int]:
    """Describe order sizes only, with a complete window of observations."""
    cfg = cfg or RetailDumpConfig()
    n = cfg.lookback_days
    if not cfg.enabled:
        return "", "", None, 0
    labels = {
        "dump": f"近{n}日小单净流出较多",
        "sellish": f"近{n}日小单偏净流出",
        "neutral": f"近{n}日小单净占比",
        "buyish": f"近{n}日小单净流入较多",
    }
    recent = [_num(v) for v in retail_pcts[-n:]]
    if len(recent) < n or None in recent:
        return "insufficient", f"近{n}日小单历史不足", None, 0
    mean = sum(recent) / n
    outflow_days = sum(1 for x in recent if x < 0)

    if mean <= cfg.mean_dump_pct and outflow_days >= cfg.min_outflow_days:
        return "dump", labels["dump"], mean, outflow_days
    if mean <= -1.0 and outflow_days >= max(2, cfg.min_outflow_days - 1):
        return "sellish", labels["sellish"], mean, outflow_days
    if mean >= cfg.mean_buyish_pct:
        return "buyish", labels["buyish"], mean, outflow_days
    return "neutral", labels["neutral"], mean, outflow_days


def looks_like_cn_etf(code: str) -> bool:
    """场内基金代码：走基金持有人结构，而不是个股股东户数。"""
    c = str(code).strip().zfill(6)
    # 常见场内基金：15/16/18 深市，50–59 沪市 ETF/LOF
    return c.startswith(("15", "16", "18", "50", "51", "52", "56", "58", "59"))


def fetch_holder_count(code: str) -> dict[str, Any] | None:
    """个股股东户数（监管披露）。

    优先走东财 ``RPT_F10_EH_HOLDERNUM``（覆盖面更全）。
    akshare 的 ``RPT_HOLDERNUM_DET`` 对部分股票（如 601899 紫金）会返回空，
    再对 None 下标取值就炸——不是公司没披露。
    """
    code = str(code).strip().zfill(6)
    via_f10 = _fetch_holder_count_f10(code)
    if via_f10 is not None:
        return via_f10
    return _fetch_holder_count_akshare(code)


def _fetch_holder_count_f10(code: str) -> dict[str, Any] | None:
    url = "https://datacenter-web.eastmoney.com/api/data/v1/get"
    params = {
        "reportName": "RPT_F10_EH_HOLDERNUM",
        "columns": "ALL",
        "filter": f'(SECURITY_CODE="{code}")',
        "pageNumber": "1",
        "pageSize": "5",
        "sortTypes": "-1",
        "sortColumns": "END_DATE",
        "source": "WEB",
        "client": "WEB",
    }

    def _load():
        resp = requests.get(
            url,
            params=params,
            headers={
                "User-Agent": "Mozilla/5.0",
                "Referer": "https://data.eastmoney.com/",
            },
            timeout=12,
        )
        resp.raise_for_status()
        payload = resp.json()
        rows = ((payload.get("result") or {}).get("data")) or []
        if not rows:
            raise ValueError("empty holder num")
        return rows

    try:
        rows = _retry(_load)
    except Exception as exc:
        log.debug("F10 股东户数跳过 %s: %s", code, exc)
        return None
    return _holder_trend(rows)


def _holder_trend(rows):
    # Adjacent periods must use the same population, particularly for A+H shares.
    rows = sorted((r for r in rows if _day(r.get("END_DATE"))),
                  key=lambda r: _day(r["END_DATE"]), reverse=True)
    if not rows:
        return None
    a_only = (_num(rows[0].get("HOLDER_A_NUM")) or 0) > 0
    field = "HOLDER_A_NUM" if a_only else "HOLDER_TOTAL_NUM"
    points = []
    for r in rows:
        day = _day(r["END_DATE"])
        value = _num(r.get(field))
        if points and points[-1][0] == day:
            continue
        if not value or value < 1:
            break
        points.append((day, int(value)))
        if len(points) == 3:
            break
    if not points:
        return None
    return {
        "holders": points[0][1], "as_of": points[0][0],
        "scope": "A股股东" if a_only else "总股东",
        "history": tuple(reversed(points)),
        "holders_change_pct": (points[0][1] / points[1][1] - 1) * 100 if len(points) > 1 else None,
    }


def _fetch_holder_count_akshare(code: str) -> dict[str, Any] | None:
    """旧接口兜底；部分股票 result 为空时 akshare 会 TypeError。"""
    import akshare as ak

    def _load():
        df = ak.stock_zh_a_gdhs_detail_em(symbol=code)
        if df is None or getattr(df, "empty", True):
            return None
        return df

    try:
        df = _retry(_load)
    except TypeError:
        log.debug("akshare 股东户数无数据 %s", code)
        return None
    except Exception as exc:
        log.debug("akshare 股东户数跳过 %s: %s", code, exc)
        return None
    if df is None or df.empty:
        return None
    # 该接口多为时间升序，取最后一行
    row = df.iloc[-1]
    holders = _num(row.get("股东户数-本次"))
    chg = _num(row.get("股东户数-增减比例"))
    if holders is None:
        return None
    return {
        "holders": int(holders),
        "holders_change_pct": chg,
        "scope": "总股东",
        "as_of": str(row.get("股东户数统计截止日") or ""),
    }


def fetch_fund_holder_structure(code: str) -> dict[str, Any] | None:
    """ETF/基金持有人结构：个人/机构占比 + 总份额（季报口径）。

    基金通常不披露「持有人户数」；公开字段是结构占比，不是接口缺失。
    """
    code = str(code).strip().zfill(6)
    url = (
        "https://fundmobapi.eastmoney.com/FundMNewApi/FundMNHolderStructure"
        f"?FCODE={code}&deviceid=Wap&plat=Wap&product=EFund&version=2.0.0"
    )

    def _load():
        resp = requests.get(
            url,
            headers={
                "User-Agent": "Mozilla/5.0",
                "Referer": "https://fund.eastmoney.com/",
            },
            timeout=12,
        )
        resp.raise_for_status()
        payload = resp.json()
        rows = payload.get("Datas") or []
        if not rows:
            raise ValueError("empty fund holder structure")
        return rows

    try:
        rows = _retry(_load)
    except Exception as exc:
        log.debug("基金持有人结构跳过 %s: %s", code, exc)
        return None
    row = rows[0]
    retail = _num(row.get("GRBL"))
    inst = _num(row.get("JGBL"))
    shares = _num(row.get("ZFE"))
    if retail is None and inst is None and shares is None:
        return None
    return {
        "fund_retail_pct": retail,
        "fund_inst_pct": inst,
        "fund_shares": shares,
        "as_of": str(row.get("FSRQ") or ""),
    }


def build_cn_flow(
    code: str,
    hist: pd.DataFrame,
    price: float,
    *,
    include_holders: bool = True,
    retail_cfg: RetailDumpConfig | None = None,
    expected_day: str = "",
) -> CnFlowSnapshot:
    retail_cfg = retail_cfg or RetailDumpConfig()
    change = day_change_pct(hist, price)
    label, ratio = classify_volume_move(hist, change)
    history_days = _days(hist, "date", 1)
    history_day = history_days[-1] if history_days else ""
    if not history_day or (expected_day and history_day != expected_day):
        label, ratio = "量能未取得（日期不符）", None
    elif ratio is not None and looks_like_cn_etf(code):
        try:
            days = _days(hist, "date", VOLUME_LOOKBACK + 1)
            symbol = cn_market_tag(code) + str(code).zfill(6)
            label, ratio = classify_volume_move(matched_volume(symbol, days, hist), change)
        except Exception as exc:
            log.warning("ETF 分时量未核实 %s: %s", code, type(exc).__name__)
            label, ratio = "量能未取得（分时未核实）", None
    try:
        flow = fetch_fund_flow_row(code) or {}
    except Exception as exc:
        log.warning("资金流向未取得 %s: %s", code, type(exc).__name__)
        flow = {}
    flow_day = _day(flow.get("as_of"))
    issue = ""
    if not flow or not flow_day or not history_day:
        issue = "资金流向未取得"
    elif flow_day != history_day or (expected_day and history_day != expected_day):
        issue = f"资金流向未取得（日期不符，资金 {flow_day}）"
    elif not any(flow.get(k) is not None for k in (
        "main_net_pct", "big_net_pct", "retail_net_pct", "main_net_amt"
    )):
        issue = "资金流向未取得"
    if issue:
        log.info("%s %s", code, issue)
        flow = {}
    holders: dict[str, Any] = {}
    fund: dict[str, Any] = {}
    if include_holders:
        code6 = str(code).strip().zfill(6)
        if looks_like_cn_etf(code6):
            fund = fetch_fund_holder_structure(code6) or {}
        else:
            holders = fetch_holder_count(code6) or {}

    stance, stance_label, week_mean, outflow_days = "", "", None, None
    if flow and retail_cfg.enabled:
        n = retail_cfg.lookback_days
        df = flow.get("_df")
        # A missing session in the middle must not silently extend a 5-day window.
        days = _days(hist, "date", n)
        aligned = days and days == _days(df, "日期", n)
        retail_pcts = retail_series_from_df(df, lookback=n) if aligned else []
        stance, stance_label, week_mean, outflow_days = classify_retail_stance(
            retail_pcts, cfg=retail_cfg
        )

    return CnFlowSnapshot(
        volume_label=label,
        volume_ratio=ratio,
        change_pct=change,
        main_net_pct=flow.get("main_net_pct"),
        big_net_pct=flow.get("big_net_pct"),
        retail_net_pct=flow.get("retail_net_pct"),
        main_net_amt=flow.get("main_net_amt"),
        holders=holders.get("holders"),
        holders_change_pct=holders.get("holders_change_pct"),
        flow_as_of=flow_day,
        flow_issue=issue,
        trend=_trend(flow.get("_df"), hist, retail_cfg.enabled),
        holder_scope=holders.get("scope", ""),
        holder_history=holders.get("history", ()),
        holders_as_of=str(holders.get("as_of") or ""),
        fund_retail_pct=fund.get("fund_retail_pct"),
        fund_inst_pct=fund.get("fund_inst_pct"),
        fund_shares=fund.get("fund_shares"),
        fund_as_of=str(fund.get("as_of") or ""),
        retail_stance=stance,
        retail_stance_label=stance_label,
        retail_week_mean=week_mean,
        retail_outflow_days=outflow_days,
    )


def collect_cn_flows(
    bundles: list[Any],
    *,
    include_holders: bool = True,
    retail_cfg: RetailDumpConfig | None = None,
    sleep_s: float = 0.15,
) -> dict[str, CnFlowSnapshot]:
    """Fetch flow snapshots for CN bundles; keyed by zero-padded code."""
    out: dict[str, CnFlowSnapshot] = {}
    # Use the freshest CN session already in this report, including weekend
    # reports whose latest valid bars are from Friday. No calendar request.
    expected_day = max(
        (_day(getattr(b, "as_of", None)) for b in bundles
         if str(getattr(b, "market", "")).lower() == "cn"),
        default="",
    )
    for b in bundles:
        if str(getattr(b, "market", "") or "").lower() != "cn":
            continue
        code = str(b.code).zfill(6)
        try:
            out[code] = build_cn_flow(
                code,
                b.hist,
                float(b.price),
                include_holders=include_holders,
                retail_cfg=retail_cfg,
                expected_day=expected_day,
            )
        except Exception as exc:
            log.warning("量能资金跳过 %s: %s", code, exc)
        if sleep_s:
            time.sleep(sleep_s)
    return out
