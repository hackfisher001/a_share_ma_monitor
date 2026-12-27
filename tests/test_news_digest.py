"""Topic matching / clustering for news digest."""

import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd

from src import news_digest
from src.fetch_quotes import QuoteBundle
from src.news_digest import (
    TopicHit,
    build_news_markdown,
    cluster_items,
    item_matches_topic,
    jaccard,
    match_topics,
    prepare_news_digest,
    run_news_digest,
)
from src.news_fetch import NewsItem, _parse_date
from src.news_topics import NewsSource, NewsTopic, NewsTopicsConfig, load_news_topics


def _item(title: str, summary: str = "") -> NewsItem:
    return NewsItem(
        title=title,
        summary=summary,
        link="https://example.com",
        published=datetime.now(timezone.utc),
        source="test",
    )


def test_load_news_topics_from_repo_yaml():
    cfg = load_news_topics(Path("news_topics.yaml"))
    assert cfg.enabled
    assert cfg.max_topics >= 1
    assert any(t.id == "spcx_corp" for t in cfg.topics)
    assert any(t.id == "memory_cycle" for t in cfg.topics)
    fed = next(t for t in cfg.topics if t.id == "fed_rates")
    assert "加息" in fed.bias or "利率" in fed.bias
    assert cfg.sources


def test_keyword_match_is_case_insensitive():
    topic = NewsTopic(
        id="fed",
        title="美联储",
        keywords=("Federal Reserve", "加息"),
        codes=("GC=F",),
        bias="加息预期往上 → 金价常跌",
    )
    assert item_matches_topic(_item("Federal Reserve signals path"), topic)
    assert item_matches_topic(_item("央行意外加息"), topic)
    assert not item_matches_topic(_item("unrelated sports news"), topic)


def test_exclude_keywords_block_match():
    topic = NewsTopic(
        id="aapl",
        title="苹果",
        keywords=("Apple",),
        codes=("AAPL",),
        exclude=("Apple sauce",),
    )
    assert not item_matches_topic(_item("Best Apple sauce recipes"), topic)
    assert item_matches_topic(_item("Apple unveils iPhone"), topic)


def test_jaccard_and_cluster_near_duplicate_titles():
    assert jaccard("Fed cuts rates again", "Fed cuts interest rates again") > 0.5
    items = [
        _item("Fed cuts rates again amid cooling inflation"),
        _item("Fed cuts interest rates again as inflation cools"),
        _item("Completely different gold story"),
    ]
    clusters = cluster_items(items, threshold=0.45)
    assert len(clusters) == 2
    assert len(clusters[0]) == 2 or len(clusters[1]) == 2


def test_match_topics_ranks_and_caps():
    cfg = NewsTopicsConfig(
        enabled=True,
        max_topics=1,
        lookback_hours=36,
        cluster_jaccard=0.5,
        sources=(NewsSource("x", "https://example.com/rss"),),
        topics=(
            NewsTopic("fed", "美联储", ("FOMC",), ("GC=F",)),
            NewsTopic("gold", "黄金", ("gold price",), ("518880",)),
        ),
    )
    items = [
        _item("FOMC holds rates"),
        _item("FOMC minutes released"),
        _item("Gold price jumps overnight"),
    ]
    hits = match_topics(items, cfg)
    assert len(hits) == 1
    assert hits[0].topic.id == "fed"
    assert len(hits[0].items) >= 1


def test_build_news_markdown_links_source_without_market_commentary():
    dates = pd.date_range("2025-01-01", periods=5, freq="B")
    hist = pd.DataFrame({"date": dates, "close": [100, 101, 102, 103, 100]})
    bundle = QuoteBundle(
        code="518880",
        name="黄金ETF华安",
        market="cn",
        price=100.0,
        ma30=101.0,
        high_252=110.0,
        as_of="2025-01-07",
        hist=hist,
        theme="macro",
    )
    hit = TopicHit(
        topic=NewsTopic(
            "gold",
            "黄金涨跌逻辑",
            ("gold",),
            ("518880",),
            bias="金价跌 → 黄金ETF常同向",
        ),
        items=[_item("Gold price drops sharply")],
        fact="金价显著回落",
    )
    md = build_news_markdown([hit], [bundle])
    assert md is not None
    assert "金价显著回落" in md
    assert "[test · " in md and "](https://example.com)" in md
    assert "常识" not in md and "今日涨跌" not in md


def _bundle(code, name, market="cn"):
    return QuoteBundle(
        code=code, name=name, market=market, price=1, ma30=1, high_252=1,
        as_of="2026-01-08", hist=pd.DataFrame(),
    )


def _mock_sources(monkeypatch, tmp_path, articles):
    path = tmp_path / "state" / "news_sent.json"
    monkeypatch.setattr(news_digest, "_HISTORY", path)
    monkeypatch.setattr(news_digest, "fetch_all_sources", lambda *a, **kw: articles)
    return path


def test_no_saved_headlines_before_delivery_and_no_report_replay(monkeypatch, tmp_path):
    items = [_item("Fed cuts interest rates by 25 basis points")]
    path = _mock_sources(monkeypatch, tmp_path, items)
    us = [_bundle("NVDA", "英伟达", "us")]
    cn = [_bundle("518880", "黄金ETF华安")]
    md, sent = prepare_news_digest(us)
    assert md and items[0].title in md
    assert run_news_digest(cn, use_llm=False) == md
    assert not path.exists()  # dry-run / failed delivery
    sent()
    sent()
    assert len(json.loads(path.read_text())) == 1
    assert prepare_news_digest(cn)[0] is None
    items[:] = [replace(_item("美联储宣布降息25个基点"), link="https://example.cn/1")]
    assert prepare_news_digest(cn)[0] is None
    items[:] = [replace(_item("美联储宣布加息25个基点"), link="https://example.cn/2")]
    assert prepare_news_digest(cn)[0]
    assert prepare_news_digest(cn, kind="weekly")[0] is None
    assert prepare_news_digest(cn, kind="monthly")[0] is None


def test_daily_excludes_generic_topic_matches_and_invalid_sources(monkeypatch, tmp_path):
    title = "招商银行宣布新回购计划"
    items = [
        _item("SK Hynix invests $10 billion in memory chips"),
        _item("旅游企业净利增长，假期出行通行费上涨"),
        _item("Micron shares soar as chip stocks jump"),
        _item("Apple beats earnings expectations but shares fall"),
        _item("金融企业公布分红", "招商银行"),
        _item("招商银行业绩前瞻"),
        _item("Micron could cut earnings guidance"),
        _item("美联储降息预期升温"),
        _item("Museum reports earnings"),
        replace(_item(title), published=None),
        replace(_item(title), published=datetime.now(timezone.utc) - timedelta(hours=37)),
        replace(_item(title), published=datetime.now(timezone.utc) + timedelta(hours=1)),
        replace(_item(title), link="javascript:alert(1)"),
        replace(_item(title), link="https://example.com/a)[spoof](https://bad.example)"),
    ]
    path = _mock_sources(monkeypatch, tmp_path, items)
    bs = [
        _bundle("MU", "美光", "us"), _bundle("600377", "宁沪高速"),
        _bundle("600036", "招商银行"), _bundle("518880", "黄金ETF华安"),
    ]
    md, sent = prepare_news_digest(bs)
    assert md is None
    sent()
    assert not path.exists()


def test_daily_near_duplicate_titles_and_tracking_links(monkeypatch, tmp_path):
    item = replace(
        _item("招商银行发布股份回购方案每股价格1.02元"),
        link="https://www.example.com/a?id=2&utm_source=feed",
        source="chinanews_finance",
    )
    items = [item]
    path = _mock_sources(monkeypatch, tmp_path, items)
    bs = [_bundle("600036", "招商银行")]
    md, sent = prepare_news_digest(bs)
    assert "[中新网 · " in md and item.title in md
    sent()
    items[:] = [
        replace(item, title="招商银行公布股份回购方案每股价格1.02元", link="https://example.net/b"),
        replace(item, title="招行半年报净利润增加", link="https://example.com/a?utm_medium=rss&id=2#ticker"),
    ]
    assert prepare_news_digest(bs)[0] is None
    items.append(replace(item, title=item.title.replace("1.02", "1.05"), link="https://example.com/a?id=3"))
    md, sent = prepare_news_digest(bs)
    assert "1.05元" in md and "1.02元" not in md
    sent()
    assert len(json.loads(path.read_text())) == 2


def test_limited_to_two_distinct_events_with_newest_first(monkeypatch, tmp_path):
    now = datetime.now(timezone.utc)
    titles = ["Nvidia unveils new processor", "Tesla recalls 200 cars", "Tesla recalls 200 cars today",
              "Micron reports quarterly earnings"]
    items = [
        replace(_item(t), published=now - timedelta(hours=i), link=f"https://example.org/{i}")
        for i, t in enumerate(titles)
    ]
    path = _mock_sources(monkeypatch, tmp_path, items[::-1])
    bs = [_bundle("NVDA", "英伟达"), _bundle("TSLA", "特斯拉"), _bundle("MU", "美光")]
    md, sent = prepare_news_digest(bs)
    assert md.index("Nvidia") < md.index("Tesla")
    assert md.count("Tesla") == 1 and "Micron" not in md
    sent()
    assert len(json.loads(path.read_text())) == 2


def test_atom_utc_offset_and_fraction_not_lost():
    expected = datetime(2026, 12, 24, 16, 3, 1, 523000, tzinfo=timezone.utc)
    assert _parse_date("2026-12-25T00:03:01.523+08:00") == expected
    assert _parse_date("2026-12-24T16:03:01.523Z") == expected


def test_results_versus_speculation(monkeypatch, tmp_path):
    items = [
        replace(_item("分析师上调英伟达目标价"), link="https://example.org/1"),
        replace(_item("Analysts raise Nvidia price target before earnings"), link="https://example.org/2"),
        _item("英伟达公布财报，季度营收超预期"),
    ]
    _mock_sources(monkeypatch, tmp_path, items)
    md, _ = prepare_news_digest([_bundle("NVDA", "英伟达", "us")])
    assert "营收超预期" in md and "目标价" not in md and "Analysts" not in md


def test_removed_notices_are_not_reintroduced_by_daily_news(monkeypatch, tmp_path):
    titles = ["招商银行上调派息金额", "招商银行中期分红方案获批", "Apple raises dividend",
              "招商银行上调QDII投资额度", "招商银行恢复申购并上调单日限额", "招商银行宣布回购股票"]
    items = [replace(_item(t), link=f"https://example.org/{i}") for i, t in enumerate(titles)]
    _mock_sources(monkeypatch, tmp_path, items)
    md, _ = prepare_news_digest([_bundle("600036", "招商银行"), _bundle("AAPL", "苹果", "us")])
    assert titles[-1] in md and not any(t in md for t in titles[:-1])
