"""Brief, sourced, deduplicated headlines for daily market reports."""

from __future__ import annotations

import json
import logging
import os
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Callable
from urllib.parse import parse_qsl, urlencode, urlsplit

import requests

from src.fetch_quotes import QuoteBundle
from src.news_fetch import NewsItem, fetch_all_sources
from src.news_topics import NewsTopic, NewsTopicsConfig, load_news_topics

log = logging.getLogger("ma_monitor")

_TOKEN_RE = re.compile(r"[a-z0-9]+|[\u4e00-\u9fff]+", re.IGNORECASE)


@dataclass
class TopicHit:
    topic: NewsTopic
    items: list[NewsItem] = field(default_factory=list)
    fact: str = ""
    matched_keywords: list[str] = field(default_factory=list)


def _normalize(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip().lower())


def _tokens(text: str) -> set[str]:
    # A full Chinese clause used to form a single token. Adjacent character
    # pairs still overlap when two outlets add different lead-ins.
    result = set()
    for token in _TOKEN_RE.findall(_normalize(text)):
        if not token.isascii():
            result.update(token[i:i + 2] for i in range(len(token) - 1))
        elif len(token) > 1:
            result.add(token)
    return result


def jaccard(a: str, b: str) -> float:
    ta, tb = _tokens(a), _tokens(b)
    if not ta or not tb:
        return 0.0
    inter = len(ta & tb)
    union = len(ta | tb)
    return inter / union if union else 0.0


def item_matches_topic(item: NewsItem, topic: NewsTopic) -> list[str]:
    blob = f"{item.title} {item.summary}"
    blob_l = blob.lower()
    for ex in topic.exclude:
        if ex.lower() in blob_l:
            return []
    hits: list[str] = []
    for kw in topic.keywords:
        if kw.lower() in blob_l:
            hits.append(kw)
    return hits


def cluster_items(items: list[NewsItem], threshold: float) -> list[list[NewsItem]]:
    """Greedy clustering by title Jaccard; first item is the cluster head."""
    clusters: list[list[NewsItem]] = []
    for item in items:
        placed = False
        for cluster in clusters:
            if jaccard(item.title, cluster[0].title) >= threshold:
                cluster.append(item)
                placed = True
                break
        if not placed:
            clusters.append([item])
    # Prefer larger clusters first, then longer titles as proxy for substance.
    clusters.sort(key=lambda c: (-len(c), -len(c[0].title)))
    return clusters


def match_topics(
    items: list[NewsItem],
    config: NewsTopicsConfig,
) -> list[TopicHit]:
    by_id: dict[str, TopicHit] = {}
    for item in items:
        for topic in config.topics:
            kws = item_matches_topic(item, topic)
            if not kws:
                continue
            hit = by_id.get(topic.id)
            if hit is None:
                hit = TopicHit(topic=topic, matched_keywords=[])
                by_id[topic.id] = hit
            hit.items.append(item)
            for kw in kws:
                if kw not in hit.matched_keywords:
                    hit.matched_keywords.append(kw)

    ranked: list[TopicHit] = []
    for hit in by_id.values():
        clusters = cluster_items(hit.items, config.cluster_jaccard)
        # Keep one representative per cluster, capped.
        reps = [c[0] for c in clusters[:8]]
        hit.items = reps
        hit.fact = _default_fact(hit)
        ranked.append(hit)

    ranked.sort(key=lambda h: (-len(h.items), h.topic.title))
    return ranked[: config.max_topics]


def _default_fact(hit: TopicHit) -> str:
    if not hit.items:
        return hit.topic.title
    head = hit.items[0].title.strip()
    extra = len(hit.items) - 1
    if extra > 0:
        return f"{head}（另有 {extra} 条相近报道）"
    return head


def polish_facts_with_deepseek(hits: list[TopicHit]) -> None:
    """Optional: rewrite each topic fact into one Chinese sentence. Mutates hits."""
    api_key = (os.getenv("DEEPSEEK_API_KEY") or "").strip()
    if not api_key or not hits:
        return
    base = (os.getenv("DEEPSEEK_BASE_URL") or "https://api.deepseek.com").rstrip("/")
    model = (os.getenv("DEEPSEEK_MODEL") or "deepseek-flash").strip()
    # Keep prompt small: titles only.
    lines = []
    for i, hit in enumerate(hits, 1):
        titles = " | ".join(it.title for it in hit.items[:3])
        lines.append(f"{i}. 话题={hit.topic.title}; 标题={titles}")
    user = (
        "你是投资助理。根据下列已按话题归类的新闻标题，为每个话题写一句中文事实摘要"
        "（不超过40字，不要投资建议，不要表情）。\n"
        "只输出 JSON 数组，元素形如 "
        '{"id":"话题序号从1开始","fact":"..."}\n\n'
        + "\n".join(lines)
    )
    try:
        resp = requests.post(
            f"{base}/chat/completions",
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
            json={
                "model": model,
                "messages": [
                    {
                        "role": "system",
                        "content": "只输出合法 JSON 数组，不要 Markdown。",
                    },
                    {"role": "user", "content": user},
                ],
                "temperature": 0.2,
                # Non-thinking flash is enough for daily digest.
            },
            timeout=45,
        )
        resp.raise_for_status()
        content = resp.json()["choices"][0]["message"]["content"]
        text = content.strip()
        if text.startswith("```"):
            text = re.sub(r"^```(?:json)?\s*", "", text)
            text = re.sub(r"\s*```$", "", text)
        rows = json.loads(text)
        if not isinstance(rows, list):
            return
        for row in rows:
            try:
                idx = int(row.get("id")) - 1
                fact = str(row.get("fact") or "").strip()
            except (TypeError, ValueError):
                continue
            if 0 <= idx < len(hits) and fact:
                hits[idx].fact = fact
        log.info("DeepSeek 已润色 %d 条话题摘要（model=%s）", len(hits), model)
    except Exception as exc:
        log.warning("DeepSeek 摘要失败，回退标题原文: %s", exc)


# Require a named watchlist security in the headline. Generic topic links
# (e.g. highway tolls, all chip suppliers or all AI spending) are too broad.
_ALIASES = {
    "NVDA": ("Nvidia",), "AAPL": ("Apple", "苹果公司"), "TSLA": ("Tesla",),
    "GOOGL": ("Alphabet", "Google"), "MU": ("Micron",), "SNDK": ("SanDisk",),
    "AMD": ("Advanced Micro Devices", "超威半导体"), "BTC-USD": ("Bitcoin", "BTC"),
    "600036": ("招行",), "600941": ("中移动", "China Mobile"),
    "601899": ("Zijin Mining",), "SPCX": ("SpaceX", "星链", "Starlink"),
}
# Apply the exclusions before broad event words like 上调 or 获批.
_MUTED_NEWS = re.compile(
    r"分红|派息|派现|派发.{0,8}(?:现金|股息|红利)|利润分配|权益分派|除权|除息|"
    r"股息(?:调整|上调|下调|方案|派发)|(?:提高|上调|下调|削减|发放|宣派).{0,8}股息|每\s*\d+\s*股?派|"
    r"申购|限购|(?:QDII|外汇|基金).{0,18}额度|"
    r"\b(?:dividends?|ex[- ]dividend|(?:QDII|subscription|fund purchase)\s+(?:quotas?|limits?|caps?))\b",
    re.I,
)
_EVENT = re.compile(
    r"财报|净利|营收|业绩(预[告增减亏]|快报|指引)|回购|增发|并购|收购|"
    r"重组|停牌|复牌|召回|获批|立案|处罚|制裁|禁令|出口管制|下调|上调|"
    r"签署|签订|中标|减持|增持|交付量|投产|停产|"
    r"\b(earnings|revenue|profit[s]?|quarterly results|buybacks?|"
    r"raises|cuts|lowers|beats|misses|acquires|acquisition|merger|invests?|"
    r"fined|recalls?|sues|sued|probe|approves?|approval|ban[s]?|sanctions|"
    r"export (controls?|restrictions?)|deliveries|unveils|launches|signs)\b", re.I
)
_PREVIEW = re.compile(
    r"[?？]|或将|有望|预计|(?:降息|加息)预期|传闻|怎么看|值得买|前瞻|传言|猜测|有可能|目标价|"
    r"\b(could|might|would|should|may|rumou?rs?|preview|ahead of|to expect|"
    r"expected to|price target|forecast for|will|if)\b|^analysts?\b", re.I
)
_RATE_DECISION = re.compile(
    r"(?:美联储|FOMC)(?:宣布|决定|如期|再次|意外|正式|连续第.次)*"
    r"(?:加息|降息|维持(?:基准)?利率|利率不变)|"
    r"\b(?:Fed|Federal Reserve|FOMC)\s+(?:cuts|raises|hikes|holds|keeps|leaves) "
    r"(?:its |key |benchmark |interest )*rates?\b", re.I
)
_SOURCES = {
    "cnbc": "CNBC", "wsj": "WSJ", "marketwatch": "MarketWatch",
    "chinanews": "中新网", "people": "人民网",
}
_CST = timezone(timedelta(hours=8))
_HISTORY = Path("data/news_sent.json")


def _mentions(title: str, term: str) -> bool:
    if not term:
        return False
    if term.isascii():
        return bool(re.search(r"(?<![a-z0-9])" + re.escape(term) + r"(?![a-z0-9])", title, re.I))
    return term in title


def _relevant_topic(item: NewsItem, bundles: list[QuoteBundle], cfg: NewsTopicsConfig) -> NewsTopic | None:
    title = item.title
    if _MUTED_NEWS.search(title) or _PREVIEW.search(title):
        return None
    if _RATE_DECISION.search(title):
        codes = {b.code for b in bundles}
        return next((t for t in cfg.topics if t.id == "fed_rates" and codes.intersection(t.codes)), None)
    if not _EVENT.search(title):
        return None
    for b in bundles:
        names = (b.code, b.name, *_ALIASES.get(b.code, ()))
        if not any(_mentions(title, name) for name in names):
            continue
        topics = [t for t in cfg.topics if b.code in t.codes]
        if any(_mentions(title, ex) for t in topics for ex in t.exclude):
            continue
        # A named company's earnings can matter even if the original
        # topic list only contains macro and sector-wide phrases.
        return NewsTopic(b.code, b.name, names, (b.code,))
    return None


def _article_key(url: str) -> str:
    """Allow only regular HTTP(S) links. Ignore trackers, keep article IDs."""
    if not url or len(url) > 600 or re.search(r"[\s<>\[\]\\]", url):
        return ""
    try:
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.hostname or parts.username:
            return ""
        query = sorted(
            (k, v) for k, v in parse_qsl(parts.query)
            if not k.lower().startswith("utm_")
            and k.lower() not in {"fbclid", "gclid", "mod", "ref_src"}
        )
        return parts.hostname.removeprefix("www.") + parts.path.rstrip("/") + "?" + urlencode(query)
    except ValueError:
        return ""


def _decision(title: str) -> str:
    if re.search(r"\bcuts\b|降息", title, re.I):
        return "cut"
    if re.search(r"\b(?:raises|hikes)\b|加息", title, re.I):
        return "hike"
    return "hold"


def _already_seen(candidate: dict, rows: list[dict], threshold: float) -> bool:
    title = candidate["title"]
    for row in rows:
        other = row["title"]
        if candidate["key"] == row["key"] or _normalize(title) == _normalize(other):
            return True
        if candidate["topic"] == row.get("topic") == "fed_rates":
            # A single policy decision is often reported in both languages.
            if (candidate["sent"] - float(row["sent"]) < 2 * 86400
                    and _decision(title) == _decision(other)):
                return True
            continue
        if candidate["topic"] != row.get("topic"):
            continue
        # Revised numbers may be a material update. Don't suppress these just
        # because two otherwise identical headlines use the same wording.
        if re.findall(r"\d+(?:\.\d+)?", title) != re.findall(r"\d+(?:\.\d+)?", other):
            continue
        if jaccard(title, other) >= threshold or SequenceMatcher(
            None, _normalize(title), _normalize(other)
        ).ratio() >= 0.83:
            return True
    return False


def _read_recent(path: Path, now: datetime) -> list[dict]:
    cutoff = (now - timedelta(days=14)).timestamp()
    try:
        rows = json.loads(path.read_text(encoding="utf-8"))
        return [r for r in rows if isinstance(r, dict) and isinstance(r.get("title"), str)
                and isinstance(r.get("key"), str) and float(r.get("sent", 0)) >= cutoff]
    except FileNotFoundError:
        return []
    except (OSError, ValueError, TypeError) as exc:
        log.warning("读取新闻去重记录失败: %s", exc)
        return []


def _plain(text: str) -> str:
    # Feed text must not inject mentions or arbitrary Markdown links.
    return re.sub(r"[\[\]<>*_`\\]", "", " ".join(text.split()))


def build_news_markdown(
    hits: list[TopicHit],
    bundles: list[QuoteBundle],
    *,
    heading: str = "相关要闻",
) -> str | None:
    lines = []
    for hit in hits:
        if not hit.items:
            continue
        article = hit.items[0]
        if not article.published or not _article_key(article.link):
            continue
        fact = _plain(hit.fact or article.title)
        if len(fact) > 140:
            fact = fact[:139] + "…"
        source = _SOURCES.get(article.source.split("_")[0], _plain(article.source) or "原文")
        link = article.link.replace("(", "%28").replace(")", "%29")
        stamp = article.published.astimezone(_CST).strftime("%m-%d %H:%M")
        lines.append(f"- {fact}　[{source} · {stamp}]({link})")
    return f"**{heading}**\n" + "\n".join(lines) if lines else None


def _noop() -> None:
    pass


def prepare_news_digest(
    bundles: list[QuoteBundle],
    *,
    kind: str = "daily",
    topics_path: Path | None = None,
    use_llm: bool = False,
) -> tuple[str | None, Callable[[], None]]:
    """Return daily headlines and a callback to persist only after successful delivery."""
    if kind != "daily" or not bundles:
        return None, _noop
    cfg = load_news_topics(topics_path or Path("news_topics.yaml"))
    if not cfg.enabled or not cfg.topics or not cfg.sources:
        return None, _noop
    hours = min(cfg.lookback_hours, 36)
    items = fetch_all_sources(cfg.sources, lookback_hours=hours)
    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(hours=hours)
    recent = _read_recent(_HISTORY, now)
    fresh = [i for i in items if i.published and i.published.tzinfo and cutoff <= i.published <= now]
    hits: list[TopicHit] = []
    additions: list[dict] = []
    for item in sorted(fresh, key=lambda i: i.published, reverse=True):
        key = _article_key(item.link)
        topic = _relevant_topic(item, bundles, cfg)
        if not key or not topic:
            continue
        candidate = {
            "key": key, "title": item.title, "topic": topic.id, "sent": now.timestamp(),
        }
        if _already_seen(candidate, recent + additions, cfg.cluster_jaccard):
            continue
        additions.append(candidate)
        hits.append(TopicHit(topic, [item], fact=item.title))
        if len(hits) >= min(cfg.max_topics, 2):
            break
    if not hits:
        return None, _noop
    if use_llm:
        polish_facts_with_deepseek(hits)

    def mark_sent() -> None:
        try:
            rows = _read_recent(_HISTORY, now)
            rows.extend(r for r in additions if r not in rows)
            _HISTORY.parent.mkdir(parents=True, exist_ok=True)
            with NamedTemporaryFile("w", dir=_HISTORY.parent, encoding="utf-8", delete=False) as f:
                json.dump(rows[-128:], f, ensure_ascii=False)
            Path(f.name).replace(_HISTORY)
        except OSError as exc:
            # News persistence must not make the caller resend the whole report.
            log.warning("新闻去重记录写入失败: %s", exc)

    return build_news_markdown(hits, bundles), mark_sent


def run_news_digest(
    bundles: list[QuoteBundle],
    *,
    kind: str = "daily",
    topics_path: Path | None = None,
    use_llm: bool = True,
) -> str | None:
    """Compatibility renderer. Only the caller can confirm actual delivery."""
    return prepare_news_digest(bundles, kind=kind, topics_path=topics_path, use_llm=use_llm)[0]
