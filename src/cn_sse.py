"""Shanghai watchlist supplements. Trading balances and dated issuer replies only."""
from __future__ import annotations

import calendar
import logging
import re
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, replace
from datetime import date
from pathlib import Path

import requests
from bs4 import BeautifulSoup

from src.market_days import read_snapshot, write_snapshot

log = logging.getLogger("ma_monitor")
QA = "https://sns.sseinfo.com/"
TIMEOUT = (3, 7)


@dataclass(frozen=True)
class Balance:
    day: str
    yuan: int
    daily: int | None
    five: int | None


def _balances(day, codes):
    raw = day.replace("-", "")
    out = {}
    for page in range(1, 5):
        p = {"isPagination": "true", "tabType": "mxtype", "detailsDate": raw,
             "stockCode": "", "beginDate": "", "endDate": "", "pageHelp.pageSize": "2000",
             "pageHelp.pageNo": page, "pageHelp.beginPage": page, "pageHelp.endPage": page,
             "pageHelp.cacheSize": 1}
        resp = requests.get("https://query.sse.com.cn/marketdata/tradedata/queryMargin.do",
                            params=p, headers={"Referer": "https://www.sse.com.cn/",
                                               "User-Agent": "Mozilla/5.0"}, timeout=TIMEOUT)
        resp.raise_for_status()
        data = resp.json()
        for row in data.get("result") or []:
            code, value = row.get("stockCode"), str(row.get("rzye"))
            if code in codes and str(row.get("opDate")) == raw and value.isdigit():
                out[code] = int(value)
        if codes.issubset(out) or page >= int((data.get("pageHelp") or {}).get("pageCount") or 1):
            break
    return out


def _balance(days, history, code):
    # Use only the latest session or its immediate predecessor, with exact baselines.
    for i in (-1, -2):
        day = days[i]
        current = history.get(day, {}).get(code)
        if current is not None:
            def delta(n):
                previous = history.get(days[i - n], {}).get(code)
                return None if previous is None else current - previous
            return Balance(day, current, delta(1), delta(5))
    return None


@dataclass(frozen=True)
class Disclosure:
    day: str
    scope: str
    count: int
    reply: str
    item: str


# Require the actual record date in the answer. No date from a question or page timestamp.
_DATE = re.compile(r"(?P<y>20\d{2})[年./-](?P<m>\d{1,2})(?:月(?P<cn>\d{1,2}日?|末|底)|[./-](?P<d>\d{1,2}))")
_COUNT = re.compile(
    r"(?P<scope>A股|人民币普通股|普通股|全体|公司|本行|本公司|境内)?"
    r"股东(?:总户数|户数|总数|人数|数量|总人数)?(?:共计|合计|共有|为|是|共|达|:|有|计)*"
    r"(?P<n>\d{1,3}(?:,\d{3})+|\d+)(?:户|名|位|人)"
)


def _parse_answer(text, reply, item):
    text = re.sub(r"\s+", "", unicodedata.normalize("NFKC", text)).upper()
    matches = list(_DATE.finditer(text))
    results = []
    for i, match in enumerate(matches):
        y, m = int(match["y"]), int(match["m"])
        raw = match["cn"] or match["d"]
        try:
            d = calendar.monthrange(y, m)[1] if raw in ("末", "底") else int(raw.rstrip("日"))
            day = date(y, m, d).isoformat()
        except ValueError:
            continue
        if day > reply:
            continue
        end = matches[i+1].start() if i+1 < len(matches) else len(text)
        clause = re.split(r"[。！？;]", text[match.end():end], 1)[0][:170]
        for hit in _COUNT.finditer(clause):
            before = clause[:hit.start()]
            # Reject subgroups, approximate numbers and ambiguous references to prior periods.
            if before and not re.search(r"(?:^|[,:、)]|其中|其中的|的|日|止|末|公司|本行|为|底)$", before):
                continue
            if re.search(r"(?:上期|上年同期|去年|较上|预计|前十|前10|无限售股东|其他公司)", before):
                continue
            if clause[hit.end():].startswith(("左右", "以上", "以下", "股东")):
                continue
            n = int(hit["n"].replace(",", ""))
            if n:
                scope = "A股股东" if hit["scope"] in ("A股", "人民币普通股") else "总股东"
                results.append(Disclosure(day, scope, n, reply, item))
    return results


def _answers(html, code, uid, as_of):
    soup = BeautifulSoup(html, "html.parser")
    if any("暂无回复" in x.get_text() for x in soup.select(".m_feed_note")):
        return [], 0
    found = []
    items = soup.select(".m_feed_item[id^=item-]")
    if not items:
        raise ValueError("未识别的问答页面")
    for node in items:
        q = node.select_one(".m_feed_txt a")
        answer = node.select_one(".m_feed_detail.m_qa")
        if answer is None:
            continue
        face = answer.select_one(".ansface")
        if not q or f"({code})" not in q.get_text(strip=True) or not face or face.get("uid") != uid:
            raise ValueError("问答公司不一致")
        stamp, content = answer.select_one(".m_feed_from span"), answer.select_one(".m_feed_txt")
        if not stamp or not content:
            raise ValueError("问答缺少正文或回复时间")
        match = _DATE.search(stamp.get_text(strip=True))
        if match:
            reply = date(int(match["y"]), int(match["m"]), int((match["cn"] or match["d"]).rstrip("日")))
            if reply.isoformat() <= as_of:
                found.extend(_parse_answer(content.get_text(strip=True), reply.isoformat(), node["id"]))
    return found, len(items)


def _query_replies(code, as_of):
    headers = {"Referer": QA + "qa.do", "User-Agent": "Mozilla/5.0"}
    r = requests.post(QA + "ajax/getCompany.do", data={"data": code}, headers=headers, timeout=TIMEOUT)
    r.raise_for_status()
    uid = r.text.strip()
    if not uid.isdigit() or uid == "0":
        raise ValueError("公司编号无效")
    results = []
    for page in range(1, 4):
        r = requests.get(QA + "ajax/userfeeds.do", headers=headers, timeout=TIMEOUT,
                         params={"typeCode": "company", "type": 11, "page": page,
                                 "pageSize": 50, "uid": uid})
        r.raise_for_status()
        rows, size = _answers(r.content.decode("utf-8"), code, uid, as_of)
        results.extend(rows)
        if size < 50:
            break
    return results


def _disclosures(code, as_of, folder, save):
    path = folder / f"{code}.json"
    # An answer can leave the recent-feed window before the next quarterly filing.
    stored = read_snapshot(path)
    records = {}
    for raw in stored.get("items", []) if isinstance(stored.get("items"), list) else []:
        try:
            item = Disclosure(**raw)
            if (0 < item.count and item.scope in ("A股股东", "总股东")
                    and date.fromisoformat(item.day) <= date.fromisoformat(item.reply)
                    and item.reply <= as_of):
                records[item.day, item.scope] = item
        except (ValueError, TypeError):
            continue
    ok = False
    try:
        fresh = _query_replies(code, as_of)
        ok = True
        for item in sorted(fresh, key=lambda x: x.reply):
            old = records.get((item.day, item.scope))
            if old is None or item.reply > old.reply:
                records[item.day, item.scope] = item
    except Exception as exc:
        log.warning("上证e互动查询失败 %s (%s)", code, type(exc).__name__)
    items = sorted(records.values(), key=lambda x: x.day)[-12:]
    if save and ok and items:
        try:
            write_snapshot(path, {"items": [asdict(i) for i in items]})
        except OSError:
            log.warning("上证e互动缓存写入失败 %s", code)
    return items, ok


def merge_holders(snap, items):
    """Prefer filings on ties. Do not compare an A-share count with A+H totals."""
    if not snap or not items:
        return snap, None
    latest = max(items, key=lambda x: (x.day, x.scope == "A股股东"))
    if latest.day <= (snap.holders_as_of or "")[:10]:
        return snap, None
    points = {x.day: x.count for x in items if x.scope == latest.scope}
    if snap.holder_scope == latest.scope:
        points.update(snap.holder_history)
        if snap.holders_as_of and snap.holders:
            points[snap.holders_as_of[:10]] = snap.holders
    ordered = sorted(points.items())[-3:]
    change = (latest.count / ordered[-2][1] - 1) * 100 if len(ordered) > 1 else None
    return replace(snap, holders=latest.count, holders_as_of=latest.day, holder_scope=latest.scope,
                   holder_history=tuple(ordered), holders_change_pct=change), latest


def collect(codes, days, folder: Path, save=True):
    codes = {c for c in codes if re.fullmatch(r"6\d{5}", c)}
    if not codes or len(days) < 7 or days != sorted(set(days)):
        return {}, {}
    balances, replies = {}, {}
    with ThreadPoolExecutor(max_workers=3) as pool:
        queries = {days[i]: pool.submit(_balances, days[i], codes) for i in (-1, -2, -3, -6, -7)}
        tasks = {c: pool.submit(_disclosures, c, days[-1], folder, save) for c in sorted(codes)}
        for day, job in queries.items():
            try:
                balances[day] = job.result()
            except Exception as exc:
                log.warning("融资余额查询失败 %s (%s)", day, type(exc).__name__)
        for code, task in tasks.items():
            try:
                replies[code] = task.result()
            except Exception as exc:
                log.warning("上证e互动不可用 %s (%s)", code, type(exc).__name__)
                replies[code] = ([], False)
    return {c: _balance(days, balances, c) for c in codes}, replies
