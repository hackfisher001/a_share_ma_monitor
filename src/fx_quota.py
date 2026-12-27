"""外汇 / QDII 额度信号：复用本机美股小助手 API，有明确变动才推飞书。

两类数据分开标注来源：
1) 外管局《QDII 投资额度审批情况表》相对上期的总额/机构扩容
2) 基金产品申购状态或上限放宽（销售渠道数据，并非公告原文）

媒体报道不推。按 --fx-quota 任务频率检查，盘中扫描仅按配置读取缓存。
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urljoin

import requests

log = logging.getLogger(__name__)

DEFAULT_API_BASE = "http://127.0.0.1:3080"
DEFAULT_DASHBOARD = "http://127.0.0.1:3088/fx-quota.html"
DEFAULT_COOLDOWN_DAYS = 7
FUND_MARKETS = ("nasdaq", "spx")
BEIJING_TZ = timezone(timedelta(hours=8))
# 该渠道把部分开放申购产品标为 1000 亿元，不能按真实上限展示。
LIMIT_PLACEHOLDER = 100_000_000_000
NOT_BUYABLE = ("暂停申购", "封闭期")
KIND_LABELS = {
    "maxsg": "基金申购放宽",
    "safe_table": "外管局额度变动",
}


@dataclass(frozen=True)
class FxQuotaConfig:
    enabled: bool = True
    api_base: str = DEFAULT_API_BASE
    dashboard_url: str = DEFAULT_DASHBOARD
    refresh: bool = True
    cooldown_days: int = DEFAULT_COOLDOWN_DAYS
    # 盘中巡检默认不查，走独立定时任务
    with_scan: bool = False

    @classmethod
    def from_dict(cls, raw: dict | None) -> "FxQuotaConfig":
        raw = raw or {}
        return cls(
            enabled=bool(raw.get("enabled", True)),
            api_base=str(raw.get("api_base") or DEFAULT_API_BASE).rstrip("/"),
            dashboard_url=str(raw.get("dashboard_url") or DEFAULT_DASHBOARD),
            refresh=bool(raw.get("refresh", True)),
            cooldown_days=max(0, int(raw.get("cooldown_days", DEFAULT_COOLDOWN_DAYS))),
            with_scan=bool(raw.get("with_scan", False)),
        )


@dataclass(frozen=True)
class FxSignal:
    kind: str
    fingerprint: str
    title: str
    detail: str
    date: str = ""
    url: str | None = None
    fund_code: str = ""


def _get_json(url: str, *, timeout: float = 25.0) -> dict[str, Any]:
    resp = requests.get(url, timeout=timeout)
    resp.raise_for_status()
    data = resp.json()
    if not isinstance(data, dict):
        raise RuntimeError(f"unexpected fx-quota payload: {type(data)}")
    return data


def _post(url: str, *, timeout: float = 15.0) -> None:
    resp = requests.post(url, timeout=timeout)
    resp.raise_for_status()


def _market_data(cfg: FxQuotaConfig, market: str, refresh: bool) -> dict[str, Any]:
    """等待对应市场的快照，刷新失败或过期时不把旧缓存当作新变动。"""
    api = cfg.api_base + "/"
    endpoint = "api/fx-quota" if market == "fx" else f"api/quota?market={market}"
    deadline = time.monotonic() + 25
    if refresh:
        _post(urljoin(api, f"api/refresh?market={market}"), timeout=10.0)
    while time.monotonic() < deadline:
        timeout = min(6.0, max(0.1, deadline - time.monotonic()))
        payload = _get_json(urljoin(api, endpoint), timeout=timeout)
        if payload.get("refreshing"):
            if not refresh:
                raise RuntimeError(f"{market} 刷新未完成")
            time.sleep(0.8)
            continue
        if payload.get("error"):
            raise RuntimeError(f"{market} 上游报告异常")
        updated = datetime.fromisoformat(str(payload.get("updatedAt") or "").replace("Z", "+00:00"))
        if updated.tzinfo is None:
            raise ValueError(f"{market} 更新时间缺少时区")
        age = time.time() - updated.timestamp()
        if not -300 <= age <= (300 if refresh else 86400):
            raise ValueError(f"{market} 更新时间异常或快照已过期")
        # Normalize all timestamps before comparing snapshots across runs.
        payload["updatedAt"] = updated.astimezone(timezone.utc).isoformat(timespec="milliseconds")
        return payload
    raise TimeoutError(f"{market} 刷新未完成")


def fetch_fx_quota(
    cfg: FxQuotaConfig,
    *,
    do_refresh: bool | None = None,
) -> dict[str, Any]:
    refresh = cfg.refresh if do_refresh is None else do_refresh
    payload = _market_data(cfg, "fx", refresh)
    if not (payload.get("safe") or {}).get("asOf"):
        raise ValueError("审批表缺少日期")
    return payload


def _fp(*parts: str) -> str:
    raw = "|".join(str(p or "") for p in parts)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def _number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        n = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return n if math.isfinite(n) else None


def _fund_record(row: dict, updated_at: str) -> dict | None:
    """停购、开放和缺失分开。仅信任交易状态与渠道可买标记相符的场外基金。"""
    code = str(row.get("code") or "").strip()
    if not (code.isascii() and code.isdigit() and len(code) == 6) or row.get("exchange"):
        return None
    currency = str(row.get("currency") or "").upper()
    if currency not in {"CNY", "USD"}:
        return None
    status = row.get("status")
    label = row.get("sgzt")
    limit = _number(row.get("maxsg"))
    if label in NOT_BUYABLE and status == "paused" and row.get("buyable") is False:
        limit = None  # 停购时接口也可能残留 0.01 等非零上限。
    elif row.get("buyable") is True and status in ("limited", "open"):
        if row.get("maxsg") is not None and (limit is None or limit <= 0):
            return None
        if label != "开放申购" and not (label == "限大额" and status == "limited"):
            return None
        # 限大额但未公开数字时，仍有明确的可申购状态。
        if limit is not None and limit >= LIMIT_PLACEHOLDER:
            limit = None
    else:
        return None
    return {
        "code": code, "name": str(row.get("name") or code), "label": label,
        "currency": currency, "limit": limit, "updatedAt": updated_at,
    }


def _fund_signal(old: dict, new: dict) -> FxSignal | None:
    if not old or old.get("currency") != new["currency"] or new["label"] in NOT_BUYABLE:
        return None
    prev, cur = old.get("limit") or old.get("last_limit"), new["limit"]
    unit = "元" if new["currency"] == "CNY" else "美元"
    amount = "限额请核实" if cur is None else f"上限 {cur:,.2f} {unit}"
    if old["label"] in NOT_BUYABLE:
        action = "封闭期结束，可申购" if old["label"] == "封闭期" else "恢复申购"
        change = f"{action}（{new['label']}，{amount}）"
    elif prev is not None and cur is not None and round(cur, 2) > round(prev, 2):
        basis = "上次已知申购上限" if old.get("limit") is None else "申购上限"
        change = f"{basis} {prev:,.2f} → {cur:,.2f} {unit}"
    elif old["label"] == "限大额" and new["label"] == "开放申购" and (prev is None or cur is None):
        change = f"限大额 → 开放申购，{amount}"
    else:
        return None
    code = new["code"]
    checked = datetime.fromisoformat(new["updatedAt"]).astimezone(BEIJING_TZ)
    return FxSignal(
        kind="maxsg",
        fingerprint=_fp("quota", code, old["updatedAt"], change),
        title=f"{new['name']}（{code}）{change}",
        detail="",
        date=f"查询时间 {checked:%m-%d %H:%M}",
        url=f"https://fund.eastmoney.com/{code}.html",
        fund_code=code,
    )


def _read_baseline(path: Path) -> dict:
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def _save_baseline(path: Path, records: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(records, ensure_ascii=False), encoding="utf-8")
    temp.replace(path)


def _fund_market(cfg: FxQuotaConfig, market: str, refresh: bool) -> dict[str, dict]:
    payload = _market_data(cfg, market, refresh)
    market_ref = payload.get("market")
    actual_market = market_ref.get("id") if isinstance(market_ref, dict) else market_ref
    if actual_market != market:
        raise ValueError(f"{market} 申购市场不匹配")
    records = {}
    for row in payload.get("funds") or []:
        if isinstance(row, dict):
            record = _fund_record(row, payload["updatedAt"])
            if record:
                records[record["code"]] = record
    if not records:
        raise ValueError(f"{market} 缺少有效场外基金申购数据")
    return records


def seed_fund_baseline(cfg: FxQuotaConfig, state: Any, *, do_refresh: bool = True) -> dict[str, int]:
    """只填补尚无基线的产品，绝不发消息或覆盖已记录的状态。"""
    path = Path(state.path).with_name("fx_quota_snapshot.json")
    records = _read_baseline(path)
    counts = {}
    for market in FUND_MARKETS:
        rows = _fund_market(cfg, market, do_refresh)
        counts[market] = len(rows)
        for code, row in rows.items():
            records.setdefault(code, row)
    _save_baseline(path, records)
    return counts


def extract_signals(payload: dict[str, Any], *, include_legacy: bool = True) -> list[FxSignal]:
    """只提取可核对的变动；忽略媒体新闻。"""
    out: list[FxSignal] = []
    safe = payload.get("safe") or {}

    # 1) 外管局存量表：总额增加
    delta_f = _number(safe.get("totalDeltaUsd"))
    total = _number((safe.get("totals") or {}).get("total"))
    as_of = str(safe.get("asOf") or "").strip()
    prev = str(safe.get("prevAsOf") or "").strip()
    if (
        delta_f is not None and total is not None and 0.01 <= delta_f < total
        and as_of and prev and prev != as_of
    ):
        out.append(
            FxSignal(
                kind="safe_table",
                fingerprint=_fp("safe_total", as_of, prev, f"{delta_f:.2f}"),
                title=f"外管局 QDII 总额 +{delta_f:.2f} 亿美元（{prev} → {as_of}）",
                detail=(
                    f"来源：外管局《投资额度审批情况表》｜"
                    f"合计现为 {total:.2f} 亿美元"
                ),
                date="",
                url=safe.get("pdfUrl") or safe.get("pageUrl"),
            )
        )

    # 2) 外管局存量表：机构明确「扩容」且 ≥1 亿美元（过滤 PDF 解析噪点「新进」）
    for row in payload.get("changes") or []:
        if not isinstance(row, dict) or row.get("action") != "扩容":
            continue
        d = _number(row.get("deltaUsd"))
        quota = _number(row.get("quotaUsd"))
        name = str(row.get("name") or "").strip()
        if not name or d is None or quota is None or not 1.0 <= d <= quota:
            continue
        previous = _number(row.get("prevQuotaUsd"))
        if previous is not None and abs(quota - previous - d) > 0.01:
            continue
        out.append(
            FxSignal(
                kind="safe_table",
                fingerprint=_fp("safe_inst", name, str(row.get("quotaUsd")), f"{d:.2f}"),
                title=f"{name} 获批扩容 +{d:.2f} 亿美元",
                detail=(
                    f"来源：外管局审批情况表｜累计 {row.get('quotaUsd')} 亿美元｜"
                    f"批准日 {row.get('approveDate') or '—'}"
                ),
                date=str(row.get("approveDate") or ""),
                url=safe.get("pdfUrl") or safe.get("pageUrl"),
            )
        )

    # 兼容旧版数据分析。线上只比较下方实时产品快照，不依赖上游 maxsgRaises：
    # 它既可能把暂停申购产品的数字上调当成放开，也可能遗漏从暂停恢复的产品。
    raises = (payload.get("maxsgRaises") or []) if include_legacy else []
    for row in raises:
        if not isinstance(row, dict):
            continue
        code = str(row.get("code") or "").strip()
        if not (code.isascii() and code.isdigit() and len(code) == 6):
            continue
        prev_v, cur_v = _number(row.get("prevMaxsg")), _number(row.get("maxsg"))
        if prev_v is None or cur_v is None or not 0 < prev_v < cur_v < LIMIT_PLACEHOLDER:
            continue
        name = str(row.get("name") or code)
        out.append(FxSignal(
            kind="maxsg",
            fingerprint=_fp("maxsg", code, f"{prev_v:g}", f"{cur_v:g}"),
            title=f"{name}（{code}）申购上限 {prev_v:g} → {cur_v:g}",
            detail="",
            url=f"https://fund.eastmoney.com/{code}.html",
        ))

    seen: set[str] = set()
    uniq: list[FxSignal] = []
    for s in out:
        if s.fingerprint in seen:
            continue
        seen.add(s.fingerprint)
        uniq.append(s)
    return uniq


def status_markdown(payload: dict[str, Any], *, dashboard_url: str) -> str:
    """Diagnostic summary only. Report cards omit the unchanged quota table."""
    safe = payload.get("safe") or {}
    totals = safe.get("totals") or {}
    total = totals.get("total")
    sec = totals.get("securities")
    as_of = safe.get("asOf") or "—"
    delta = _number(safe.get("totalDeltaUsd"))
    delta_txt = ""
    if delta is not None:
        delta_txt = f"（较上期 {delta:+.2f}）" if abs(delta) >= 0.01 else "（较上期持平）"
    signals = extract_signals(payload, include_legacy=False)
    lines = [
        f"**外汇额度（QDII）** · 表截至 {as_of}",
        f"总额 **{total if total is not None else '—'}** 亿美元{delta_txt}"
        f"　｜　证券基金类 {sec if sec is not None else '—'}",
    ]
    if signals:
        lines.append(f"本期审批表扩容 {len(signals)} 条（含已通知项目）")
    else:
        lines.append("未识别到审批表扩容（媒体消息不推送）")
    lines.append(f"[打开外汇额度看板]({dashboard_url})")
    return "\n".join(lines)


def alert_markdown(
    signals: list[FxSignal],
    payload: dict[str, Any],
    *,
    dashboard_url: str,
) -> str:
    safe = payload.get("safe") or {}
    totals = safe.get("totals") or {}
    lines = [f"**QDII 额度变动 {len(signals)} 条**"]
    if any(s.kind == "safe_table" for s in signals):
        lines.append(f"外管局表截至 {safe.get('asOf') or '—'}　总额 {totals.get('total', '—')} 亿美元")
    lines.append("")
    for s in signals:
        label = KIND_LABELS.get(s.kind, s.kind)
        head = f"**{label}**"
        if s.date:
            head += f" · {s.date}"
        lines.append(head)
        if s.url:
            lines.append(f"[{s.title}]({s.url})")
        else:
            lines.append(s.title)
        if s.detail:
            lines.append(s.detail)
        lines.append("")
    if any(s.kind == "maxsg" for s in signals):
        lines.append("申购限制以基金公司公告和下单页面为准。")
    lines.append(f"[打开外汇额度看板]({dashboard_url})")
    return "\n".join(lines).strip()


def _days_since(iso: str) -> int | None:
    text = str(iso or "").strip()[:10]
    if not text:
        return None
    try:
        then = date.fromisoformat(text)
    except ValueError:
        return None
    return (date.today() - then).days


def filter_new_signals(
    signals: list[FxSignal],
    state: Any,
    *,
    cooldown_days: int,
    force: bool = False,
) -> list[FxSignal]:
    if force:
        return list(signals)
    out: list[FxSignal] = []
    for s in signals:
        key = f"fx:{s.fingerprint}"
        mark = state.pullback_mark(key) if state is not None else {}
        elapsed = _days_since(str(mark.get("date") or ""))
        # 一期审批表通常连续展示数周，跨过冷却期也不重复通知。
        if elapsed is not None and (s.kind == "safe_table" or elapsed < max(0, cooldown_days)):
            continue
        out.append(s)
    return out


def mark_signals(state: Any, signals: list[FxSignal]) -> None:
    """Reuse pullback_marks store for cooldown (date + dummy price)."""
    for s in signals:
        state.mark_pullback(f"fx:{s.fingerprint}", 0.0)


def already_checked_today(state: Any) -> bool:
    mark = state.pullback_mark("fx:daily_check")
    return str(mark.get("date") or "")[:10] == date.today().isoformat()


def mark_checked_today(state: Any) -> None:
    state.mark_pullback("fx:daily_check", 0.0)


def run_fx_quota_check(
    cfg: FxQuotaConfig,
    state: Any,
    *,
    dry_run: bool = False,
    force: bool = False,
    do_refresh: bool | None = None,
    send: bool = True,
) -> tuple[int, str | None]:
    """Return (event count, diagnostic); errors return -1, quiet checks (0, None)."""
    if not cfg.enabled:
        return 0, None
    refresh = (cfg.refresh and not dry_run) if do_refresh is None else do_refresh
    save = send and not dry_run
    payload = {}
    fresh = []
    problems = []
    try:
        payload = fetch_fx_quota(cfg, do_refresh=refresh)
        fresh = filter_new_signals(
            extract_signals(payload, include_legacy=False), state,
            cooldown_days=cfg.cooldown_days, force=force,
        )
    except Exception as exc:
        log.warning("审批表拉取失败: %s", exc)
        payload = {}
        problems.append("外管局审批表")

    # 明细包含币种、停购状态、可买标志。缺失数据保留上一笔有效记录，首次看到时不推。
    path = Path(state.path).with_name("fx_quota_snapshot.json")
    try:
        baseline = _read_baseline(path)
        if not isinstance(baseline, dict):
            raise ValueError("申购基线格式不正确")
    except (OSError, ValueError) as exc:
        log.warning("原申购基线读取失败，保留原文件: %s", exc)
        baseline = None
        problems.append("申购基线")
    updates = {}
    for market in (FUND_MARKETS if baseline is not None else ()):
        try:
            updates.update(_fund_market(cfg, market, refresh))
        except Exception as exc:
            log.warning("%s 申购明细拉取失败: %s", market, exc)
            problems.append(market)
    pending = {}
    for code, row in updates.items():
        old = baseline.get(code) or {}
        if old and old["updatedAt"] >= row["updatedAt"]:
            continue
        # 同一币种且状态未变时保留最后确认的限额，仅用于下次比较，不展示为当前值。
        if (row["limit"] is None and row["label"] not in NOT_BUYABLE
                and old.get("currency") == row["currency"] and old.get("label") == row["label"]):
            row["last_limit"] = old.get("limit") or old.get("last_limit")
        signal = _fund_signal(old, row)
        if signal:
            fresh.append(signal)
            pending[code] = row
        else:
            baseline[code] = row

    # 分批发送后逐批记账，未送达的变化下次继续比较。
    if save and updates:
        _save_baseline(path, baseline)
    for start in range(0, len(fresh), 12):
        batch = fresh[start:start + 12]
        md = alert_markdown(batch, payload, dashboard_url=cfg.dashboard_url)
        title = f"外汇额度 · {len(batch)} 条信号"
        if not save:
            log.info("[dry-run] %s\n%s", title, md)
        else:
            from src.notify import send_alert

            channel = send_alert(title=title, markdown=md, prefer_images=False)
            log.info("已通过 %s 发送 %s", channel, title)
            mark_signals(state, [s for s in batch if not s.fund_code])
            for signal in batch:
                if signal.fund_code:
                    baseline[signal.fund_code] = pending[signal.fund_code]
            if pending:
                _save_baseline(path, baseline)

    log.info(
        "额度检查：有效场外产品 %d 只，变动 %d 条，缺失来源 %d 个",
        len(updates), len(fresh), len(problems),
    )
    if problems:
        return -1, f"**外汇额度** {'、'.join(problems)} 数据不完整，暂无法判断该部分变动。"
    return len(fresh), (f"本次额度变动 {len(fresh)} 条" if fresh else None)
