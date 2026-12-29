"""Daily Feishu reports."""

from __future__ import annotations

import logging
from math import isfinite
from pathlib import Path
from typing import Any

from src.action_digest import positions_markdown
from src import cn_sse
from src.cn_review import enrich, highlights, add_sse
from src.cn_shares import exchange_shares
from src.digest import MARKET_TITLE, collect_bundles
from src.cn_flow import CnFlowSnapshot, RetailDumpConfig, collect_cn_flows
from src.etf_premium import PremiumQuote
from src.fetch_quotes import QuoteBundle
from src.news_digest import prepare_news_digest
from src.notify import send_alert
from src.trades import TradeLedger
from src.perf import (
    PeriodChange,
    change_by_calendar_days,
    change_by_trading_days,
    compute_period_changes,
)

log = logging.getLogger("ma_monitor")

REPORT_TITLES = {
    "daily": "持仓日报",
}

THEME_LABELS = {
    "stock": "个股",
    "etf": "ETF",
    "tech_etf": "科技ETF",
    "sector_etf": "行业ETF",
    "nasdaq_cn": "跨境纳指ETF",
    "nasdaq_us": "美股指数",
    "macro": "大宗/宏观",
}

CN_STOCK_THEME = "stock"
CN_ETF_TITLE = "A股ETF"
CN_STOCK_TITLE = "A股个股"


def _drawdown_line(bundle: QuoteBundle) -> str:
    if bundle.high_252 <= 0:
        return "距一年高点: —"
    dd = (bundle.price / bundle.high_252 - 1.0) * 100.0
    return f"距一年高点: {dd:+.1f}%"


def _short_term_moves(bundle: QuoteBundle) -> dict[str, float | None]:
    """Recent moves used for '急跌' observation (trading-day based where possible)."""
    return {
        "1日": change_by_trading_days(bundle.hist, bundle.price, 1),
        "3日": change_by_trading_days(bundle.hist, bundle.price, 3),
        "1周": change_by_calendar_days(bundle.hist, bundle.price, 7),
    }


def _fmt_pct(v: float | None) -> str:
    return "—" if v is None else f"{v:+.2f}%"


def _year_position(bundle: QuoteBundle) -> tuple[float | None, float | None]:
    """Return percentile within the one-year range and drawdown from its high."""
    if bundle.hist is None or bundle.hist.empty:
        return None, None
    closes = bundle.hist["close"].tail(252)
    if closes.empty:
        return None, None
    low = float(min(closes.min(), bundle.price))
    high = float(max(closes.max(), bundle.price))
    if high <= 0:
        return None, None
    drawdown = (bundle.price / high - 1.0) * 100
    percentile = 100.0 if high == low else (bundle.price - low) / (high - low) * 100
    return percentile, drawdown


def _fmt_position(v: float | None) -> str:
    return "—" if v is None else f"{v:.0f}%"


def _sparkline(bundle: QuoteBundle) -> dict[str, Any]:
    """One-year close series for the PNG renderer."""
    hist = bundle.hist.tail(252)
    if hist.empty:
        return {"values": [], "years": [], "change": None}
    values = [float(v) for v in hist["close"]]
    years = [int(v) for v in hist["date"].dt.year]
    if values and bundle.price != values[-1]:
        values.append(float(bundle.price))
        years.append(years[-1])
    return {
        "values": values,
        "years": years,
        "change": change_by_calendar_days(bundle.hist, bundle.price, 365),
    }


def _fmt_changes(changes: list[PeriodChange]) -> str:
    return "　".join(c.fmt() for c in changes)


def _stock_block_daily(bundle: QuoteBundle) -> str:
    st = _short_term_moves(bundle)
    changes = compute_period_changes(bundle.hist, bundle.price)
    ma_dev = (bundle.price - bundle.ma30) / bundle.ma30 * 100
    return (
        f"**{bundle.name}({bundle.code})**  {bundle.price:.2f}\n"
        f"近1日 {_fmt_pct(st['1日'])}｜近3日 {_fmt_pct(st['3日'])}｜近1周 {_fmt_pct(st['1周'])}\n"
        f"MA30 {bundle.ma30:.2f}（{ma_dev:+.2f}%）｜{_drawdown_line(bundle)}｜截至 {bundle.as_of}\n"
        f"{_fmt_changes(changes)}"
    )


def _row_daily(bundle: QuoteBundle) -> dict[str, Any]:
    st = _short_term_moves(bundle)
    ma_dev = (bundle.price - bundle.ma30) / bundle.ma30 * 100
    m1 = change_by_calendar_days(bundle.hist, bundle.price, 30)
    y1 = change_by_calendar_days(bundle.hist, bundle.price, 365)
    position, dd = _year_position(bundle)
    return {
        "name": f"**{bundle.name}**",
        "price": f"{bundle.price:.2f}",
        "spark": _sparkline(bundle),
        "recent": f"日 {_fmt_pct(st['1日'])}　周 {_fmt_pct(st['1周'])}\n月 {_fmt_pct(m1)}",
        "position": (
            f"MA30 {_fmt_pct(ma_dev)}　年位 {_fmt_position(position)}\n"
            f"一年 {_fmt_pct(y1)}　距高 {_fmt_pct(dd)}"
        ),
    }


def _columns_for(kind: str, *, with_flow: bool = False) -> list[dict[str, str]]:
    recent_label = {
        "daily": "近期（日/周/月）",
    }.get(kind, "近期")
    cols = [
        {"name": "name", "display_name": "名称", "width": "120px", "data_type": "lark_md"},
        {"name": "price", "display_name": "现价", "width": "80px"},
        {
            "name": "spark",
            "display_name": "近一年走势（高/今）",
            "width": "220px" if with_flow else "240px",
            "data_type": "sparkline",
        },
        {"name": "recent", "display_name": recent_label, "width": "160px" if with_flow else "175px"},
        {"name": "position", "display_name": "位置", "width": "180px" if with_flow else "200px"},
    ]
    if with_flow:
        cols.append(
            {
                "name": "flow",
                "display_name": "量能/资金/股东",
                "width": "210px",
            }
        )
    return cols


def _row_for(
    kind: str,
    bundle: QuoteBundle,
    premiums: dict[str, PremiumQuote] | None = None,
    flows: dict[str, CnFlowSnapshot] | None = None,
) -> dict[str, Any]:
    row = _row_daily(bundle)
    if bundle.market == "cn" and bundle.theme != CN_STOCK_THEME:
        row["price"] = f"{bundle.price:.3f}"
        quote = (premiums or {}).get(str(bundle.code).zfill(6))
        # Avoid pairing a closing price with a premium from a different snapshot.
        if quote and (not quote.as_of or quote.as_of[:10] == bundle.as_of) and (
            abs(quote.price - bundle.price) < 0.0005
        ):
            row["price"] += f"\n{quote.short_label()}"
    if flows is not None:
        row["code"] = bundle.code
        snap = flows.get(str(bundle.code).zfill(6))
        row["flow"] = snap.cell_text() if snap else "—"
    return row


def _split_cn_bundles(bundles: list[QuoteBundle]) -> tuple[list[QuoteBundle], list[QuoteBundle]]:
    stocks = [b for b in bundles if b.theme == CN_STOCK_THEME]
    etfs = [b for b in bundles if b.theme != CN_STOCK_THEME]
    return stocks, etfs


def _rank_bundles(kind: str, items: list[QuoteBundle]) -> list[QuoteBundle]:
    rank_days = 30
    rank_values = {
        id(b): change_by_calendar_days(b.hist, b.price, rank_days) for b in items
    }
    return sorted(
        items,
        key=lambda b: (
            rank_values[id(b)] is not None,
            rank_values[id(b)] if rank_values[id(b)] is not None else float("-inf"),
        ),
        reverse=True,
    )


def _build_tables(
    kind: str,
    bundles: list[QuoteBundle],
    *,
    group_label: str | None = None,
    premiums: dict[str, PremiumQuote] | None = None,
    flows: dict[str, CnFlowSnapshot] | None = None,
) -> list[dict]:
    """Build image tables; optionally keep one merged group instead of per-theme splits."""
    with_flow = bool(flows)
    columns = _columns_for(kind, with_flow=with_flow)
    tables: list[dict] = []
    horizon = "近1月"

    if group_label:
        items = _rank_bundles(kind, bundles)
        rows = [_row_for(kind, b, premiums, flows) for b in items]
        for i in range(0, len(rows), 10):
            chunk = rows[i : i + 10]
            title = (
                f"{group_label}｜按{horizon}强→弱"
                if i == 0
                else f"{group_label}（续）｜按{horizon}强→弱"
            )
            tables.append(
                {
                    "title": title,
                    "columns": columns,
                    "rows": chunk,
                    "page_size": len(chunk),
                }
            )
        return tables

    order = ("tech_etf", "nasdaq_cn", "sector_etf", "stock", "nasdaq_us", "macro", "")
    grouped: dict[str, list[QuoteBundle]] = {}
    for b in bundles:
        grouped.setdefault(b.theme or "", []).append(b)

    themes = [t for t in order if grouped.get(t)] + [
        t for t in grouped if t not in order
    ]
    for theme in themes:
        items = _rank_bundles(kind, grouped[theme])
        label = THEME_LABELS.get(theme, theme or "其他")
        rows = [_row_for(kind, b, premiums, flows) for b in items]
        for i in range(0, len(rows), 10):
            chunk = rows[i : i + 10]
            title = (
                f"{label}｜按{horizon}强→弱"
                if i == 0
                else f"{label}（续）｜按{horizon}强→弱"
            )
            tables.append(
                {
                    "title": title,
                    "columns": columns,
                    "rows": chunk,
                    "page_size": len(chunk),
                }
            )
    return tables


def _market_header(kind: str, label: str, bundles: list[QuoteBundle]) -> str:
    """Compare only like-dated quotes. Crypto, stocks and futures can differ."""
    horizon = "近1日"
    by_date: dict[str, list[QuoteBundle]] = {}
    for b in bundles:
        by_date.setdefault(b.as_of, []).append(b)
    lines = []
    for as_of, group in sorted(by_date.items(), reverse=True):
        changes = []
        for b in group:
            pct = change_by_trading_days(b.hist, b.price, 1)
            if pct is not None and isfinite(pct):
                changes.append((pct, b.name))
        lines.append(f"**{label} · {horizon}**　截至 {as_of}")
        up = sum(pct > 0 for pct, _ in changes)
        down = sum(pct < 0 for pct, _ in changes)
        counts = f"{up} 涨 · {down} 跌 · {len(changes) - up - down} 平"
        if len(changes) < len(group):
            counts += f" · {len(group) - len(changes)} 只缺历史数据"
        lines.append(counts)
        extremes = []
        if up:
            pct, name = max(changes)
            extremes.append(f"领涨 {name} {_fmt_pct(pct)}")
        if down:
            pct, name = min(changes)
            extremes.append(f"领跌 {name} {_fmt_pct(pct)}")
        if extremes:
            lines.append("　".join(extremes))
    return "\n".join(lines)


def _premium_summary(
    codes: set[str], premiums: dict[str, PremiumQuote], bundles: list[QuoteBundle],
) -> str:
    if not codes:
        return ""
    quotes = {b.code: b for b in bundles}
    lines = [f"**ETF 溢价**　已获取 {len(codes.intersection(premiums))}/{len(codes)}"]
    for code in sorted(codes):
        q = premiums.get(code)
        if q is None:
            lines.append(f"⚠️ {code} 溢价数据缺失")
            continue
        b = quotes.get(code)
        name = b.name if b else q.name
        lines.append(f"**{name} {code}　{q.premium_pct:+.2f}%**")
        if q.prev_premium_pct is not None and q.prev_day:
            delta = q.premium_pct - q.prev_premium_pct
            lines.append(f"较 {q.prev_day[5:]} {delta:+.2f} 个百分点")
        price = f"成交价 {q.price:.3f} / 参考净值 {q.iopv:.4f}"
        if q.amount is not None:
            price += f"　成交额 {q.amount / 1e8:.1f} 亿"
        lines.append(price)
        if q.baseline is None or q.baseline.samples < 60:
            lines.append("历史比较不可用")
        else:
            lines.append(f"近 {q.baseline.samples} 日溢价中位数 {q.baseline.median_pct:+.2f}%（按公布净值）")
        stamp = " · ".join(v for v in (q.source, q.as_of) if v)
        if stamp:
            lines.append(stamp)
        if b and q.as_of and q.as_of[:10] != b.as_of:
            lines.append(f"⚠️ 溢价与行情日期不同，行情截至 {b.as_of}")
        elif b and abs(q.price - b.price) >= 0.0005:
            lines.append(f"⚠️ 溢价所用成交价与行情价 {b.price:.3f} 不同")
    return "\n".join(lines)


def _market_tables(
    kind: str,
    market: str,
    bundles: list[QuoteBundle],
    premiums: dict[str, PremiumQuote] | None,
    retail_cfg: RetailDumpConfig | None,
    *,
    sse_folder: Path | None = None,
    save: bool = True,
) -> list[dict]:
    if market != "cn":
        return _build_tables(kind, bundles)
    flows = None
    if kind == "daily":
        try:
            flows = collect_cn_flows(bundles, include_holders=True, retail_cfg=retail_cfg)
        except Exception as exc:
            log.warning("量能资金批量拉取失败: %s", exc)
    tables = []
    cn_stocks, cn_etfs = _split_cn_bundles(bundles)
    balances, replies = {}, {}
    if flows and (sse_folder is not None or any(s.trend for s in flows.values())):
        latest = max(b.as_of for b in bundles)
        recent = [b for b in bundles if b.as_of == latest]
        # The union protects against a single suspended security shifting the window.
        days = sorted({day for b in recent for day in b.hist["date"].tail(7).dt.strftime("%Y-%m-%d")})[-7:]
        shares = exchange_shares([b.code for b in cn_etfs if b.as_of == latest], days)
        if sse_folder is not None:
            balances, replies = cn_sse.collect([b.code for b in cn_stocks], days, sse_folder, save)
    else:
        latest, shares = "", {}
    for label, group in ((CN_STOCK_TITLE, cn_stocks), (CN_ETF_TITLE, cn_etfs)):
        if not group:
            continue
        pages = _build_tables(kind, group, group_label=label, premiums=premiums, flows=flows)
        if latest:
            is_etf = label == CN_ETF_TITLE
            by_code = {b.code: b for b in group}
            for page in pages:
                page.update(kind="cn_trends", etf=is_etf, date=latest)
                page["title"] += f"    {latest}"
                page["columns"][-1]["display_name"] = "净流入额"
                for row in page["rows"]:
                    b = by_code[row["code"]]
                    snap = flows.get(b.code)
                    items, checked = replies.get(b.code, ([], False))
                    snap, source = cn_sse.merge_holders(snap, items)
                    enrich(row, b, snap, is_etf, shares.get(b.code))
                    if not is_etf and b.code in replies:
                        add_sse(row, balances.get(b.code), source, checked)
        tables.extend(pages)
    return tables


def run_report(
    stocks: list[dict],
    kind: str = "daily",
    *,
    dry_run: bool = False,
    markets: list[str] | None = None,
    action_markdown: str | None = None,
    ledger: TradeLedger | None = None,
    premiums: dict[str, PremiumQuote] | None = None,
    premium_codes: set[str] | None = None,
    news_topics_path: Path | None = None,
    retail_cfg: RetailDumpConfig | None = None,
) -> int:
    """Send one daily watchlist card per requested market."""
    kind = (kind or "daily").strip().lower()
    if kind not in REPORT_TITLES:
        raise ValueError(f"未知报告类型: {kind}")
    present = {str(s.get("market") or "cn").lower() for s in stocks}
    targets = list(dict.fromkeys(markets or [m for m in ("cn", "hk", "us") if m in present]))
    if premium_codes is None:
        premium_codes = {
            str(s["code"]).zfill(6) for s in stocks
            if s.get("premium") and s.get("market", "cn") == "cn"
        } or set(premiums or {})
    cards = [[m] for m in targets]
    fail_markets = sent = 0
    for card in cards:
        sections: list[str] = []
        tables: list[dict] = []
        all_bundles: list[QuoteBundle] = []
        labels = []
        if "cn" in card and action_markdown and action_markdown.strip():
            sections.append(action_markdown.strip())
        for market in card:
            bundles, errors = collect_bundles(stocks, market_filter=market)
            if not bundles and not errors:
                continue
            label = MARKET_TITLE.get(market, market.upper()).removesuffix("日报")
            if market == "us" and any(b.theme == "macro" for b in bundles):
                label += "及其他"
            labels.append(label)
            if bundles:
                all_bundles.extend(bundles)
                sections.append(_market_header(kind, label, bundles))
                market_tables = _market_tables(
                    kind, market, bundles, premiums, retail_cfg,
                    sse_folder=Path(__file__).resolve().parents[1] / "data" / "cache" / "sse",
                    save=not dry_run,
                )
                tables.extend(market_tables)
                if market == "cn":
                    sections.append(highlights(market_tables))
            else:
                fail_markets += 1
            if errors:
                sections.append(f"⚠️ {label}行情缺失　{'、'.join(errors)}")
            if market == "cn":
                sections.append(_premium_summary(premium_codes, premiums or {}, bundles))
            if ledger is not None and bundles:
                prices = {f"{b.market}:{b.code.upper()}": b.price for b in bundles}
                sections.append(positions_markdown(ledger, prices))
        markdown = "\n\n".join(s for s in sections if s)
        if not markdown:
            continue
        title = REPORT_TITLES[kind] + " · " + (" / ".join(labels) or "待确认")
        news_md = mark_sent = None
        if kind == "daily" and all_bundles:
            try:
                news_md, mark_sent = prepare_news_digest(
                    all_bundles, kind=kind,
                    topics_path=news_topics_path or Path("news_topics.yaml"),
                )
            except Exception as exc:
                log.warning("相关要闻生成失败: %s", exc)
        if dry_run:
            log.info("[dry-run] %s tables=%d\n%s\n%s", title, len(tables), markdown, news_md or "")
            continue
        channel = send_alert(
            title=title, markdown=markdown, tables=tables, footer_markdown=news_md,
        )
        sent += 1
        log.info("已通过 %s 发送 %s（%d 只 / %d 表）", channel, title, len(all_bundles), len(tables))
        if news_md and mark_sent:
            try:
                mark_sent()
            except Exception as exc:
                log.warning("日报已发送，记录要闻去重状态失败: %s", exc)
    log.info("%s完成：发送 %d 组，全失败市场 %d", REPORT_TITLES[kind], sent, fail_markets)
    return 1 if fail_markets else 0
