"""公开订阅只提供线索。只接受作者、时间和原帖链接能对应的公开正文。"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
import json
import re
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET

SOURCES = {
    "posts": "https://fxtwitter.com/thsottiaux/feed.xml?with_replies=1&count=30",
    "status": "https://codex-resets.com/api/v1/status",
    "events": "https://tibo.watch/api/signals",
}
LINK = re.compile(r"https://(?:www\.)?(?:x|twitter)\.com/thsottiaux/status/(\d{18,20})/?(?:\?[^\s]*)?", re.I)


@dataclass(frozen=True)
class Post:
    id: str
    published: datetime
    text: str
    deadline: datetime | None = None

    @property
    def url(self):
        return f"https://x.com/thsottiaux/status/{self.id}"


class Body(HTMLParser):
    """FxEmbed 的嵌套引文不是当前帖的内容。"""
    def __init__(self):
        super().__init__()
        self.parts = []
        self.level = 0

    def handle_starttag(self, tag, attrs):
        if tag == "blockquote":
            self.level += 1
        elif tag in ("br", "p") and not self.level:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag == "blockquote":
            self.level = max(self.level - 1, 0)

    def handle_data(self, data):
        if not self.level:
            self.parts.append(data)


def _timestamp(value: str) -> datetime:
    # Python 3.9 的 fromisoformat 需要显式偏移量。
    if value.endswith("Z"):
        value = value[:-1] + "+00:00"
    return datetime.fromisoformat(value)


def parse_post(url, text, published, expires=None, ident=None):
    match = LINK.fullmatch(url or "")
    if not match or not isinstance(text, str):
        return None
    pid = match[1]
    if ident is not None and str(ident) != pid:
        return None
    text = re.sub(r"https?://\S+", "", text).strip()
    if not text or len(text) > 25000 or re.match(r"^(RT|Reposted)\s+@", text, re.I):
        return None
    try:
        posted = _timestamp(published) if isinstance(published, str) else published
        if posted is None or posted.utcoffset() is None:
            return None
        # X 的帖子编号带有发布时间，避免转载日期被当成发帖日期。
        if abs(((int(pid) >> 22) + 1288834974657) / 1000 - posted.timestamp()) > 180:
            return None
        deadline = _timestamp(expires) if expires else None
        if deadline and deadline.utcoffset() is None:
            deadline = None
    except (ValueError, TypeError, OverflowError, AttributeError):
        return None
    return Post(pid, posted.astimezone(timezone.utc), text, deadline)


def rss(payload):
    if b"<!DOCTYPE" in payload.upper() or b"<!ENTITY" in payload.upper():
        raise ValueError("unexpected XML")
    root = ET.fromstring(payload)
    if not root.findall("./channel/item") or "@thsottiaux" not in root.findtext("./channel/title", "").lower():
        raise ValueError("unexpected feed")
    for item in root.findall("./channel/item"):
        url = item.findtext("guid") or item.findtext("link")
        if not LINK.fullmatch(url or ""):
            continue
        body = Body()
        body.feed(item.findtext("description") or "")
        body.close()
        try:
            ts = parsedate_to_datetime(item.findtext("pubDate", ""))
        except (TypeError, ValueError, OverflowError):
            continue
        yield parse_post(url, "".join(body.parts), ts)


def status(payload):
    data = json.loads(payload)["data"]
    if "scheduled_reset" not in data or "latest_reset" not in data:
        raise ValueError("unexpected status")
    # 不把 active_watch 中的概率预测当作 Tibo 的公告。
    for key in ("scheduled_reset", "latest_reset"):
        row = data.get(key) or {}
        src = row.get("source") or {}
        if src.get("type") != "x_post" or src.get("author") != "thsottiaux":
            continue
        expiry = row.get("scheduled_for") if key == "scheduled_reset" else None
        yield parse_post(src.get("url"), row.get("text"), row.get("announced_at"), expiry, row.get("id"))


def events(payload):
    rows = json.loads(payload)["events"]
    if not isinstance(rows, list):
        raise ValueError("unexpected events")
    for row in rows:
        if (row.get("origin") == "thsottiaux-public-relayed" and row.get("textType") == "relayed-quote"
                and not row.get("seeded")):
            yield parse_post(row.get("originalUrl"), row.get("quote"), row.get("publishedAt"))


PARSERS = {"posts": rss, "status": status, "events": events}


def _fetch(name, url):
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "TiboReminder/1.0"})
        with urllib.request.urlopen(req, timeout=12) as resp:
            data = resp.read(1_000_001)
        if len(data) > 1_000_000:
            raise ValueError("response size")
        rows = [p for p in PARSERS[name](data) if p]
        return rows, None
    except urllib.error.HTTPError as e:
        return [], f"HTTP-{e.code}"
    except Exception as e:
        return [], type(e).__name__


def fetch(name):
    rows, error = _fetch(name, SOURCES[name])
    if name == "posts" and (error or not rows):
        # 带回复的订阅偶尔不可用，此时至少还能查到他的主动发帖。
        basic, basic_error = _fetch(name, SOURCES[name].split("?")[0])
        if not basic_error:
            print(f"posts: original posts only (replies={error or 'empty'})", flush=True)
            return basic, None
    return rows, error


def collect():
    with ThreadPoolExecutor(max_workers=len(SOURCES)) as pool:
        return dict(zip(SOURCES, pool.map(fetch, SOURCES)))
