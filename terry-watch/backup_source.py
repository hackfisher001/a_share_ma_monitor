"""主站更新中断时，只从 OnlyTerry 的两个公开话题补齐缺失的本人发言。"""
from datetime import datetime, timedelta, timezone
import json
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo


_ROOT = "https://api.github.com/repos/oxkrypton/OnlyTerry/contents/data/"
_AUTHOR = 1801190829
_TOPICS = {"session2": 2, "session3": 3}
_BJ = ZoneInfo("Asia/Shanghai")
_MAX_MONTHS = 3
_MAX_BYTES = 12_000_000


def _read(path):
    req = Request(_ROOT + path, headers={
        "Accept": "application/vnd.github.raw+json",
        "User-Agent": "TerryArchive/1.0",
    })
    with urlopen(req, timeout=10) as response:
        payload = response.read(_MAX_BYTES + 1)
    if len(payload) > _MAX_BYTES:
        raise ValueError("备用文件过大")
    return json.loads(payload)


def _time(value):
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.utcoffset() is None:
        raise ValueError("时间缺少时区")
    return dt.astimezone(timezone.utc)


def _month(dt):
    local = dt.astimezone(_BJ)
    return local.year * 12 + local.month - 1


def _valid_id(value):
    return type(value) is int and 0 < value < 2**63


def _batch(session, month, state, cutoff, index, merged):
    items = _read(f"{session}/raw/{month}.json")
    if not isinstance(items, list):
        raise ValueError("月归档格式异常")
    for item in items:
        mid = item["id"]
        if (not _valid_id(mid) or mid > state["last_msg_id"]
                or type(item["sender_id"]) is not int or type(item["deleted"]) is not bool
                or item.get("session", session) != session
                or item.get("topic_id", _TOPICS[session]) != _TOPICS[session]):
            raise ValueError("消息与话题状态不符")
        when = _time(item["date"])
        local = when.astimezone(_BJ)
        if (when > cutoff or item["month"] != month or local.strftime("%Y-%m") != month
                or ("date_local" in item and _time(item["date_local"]) != when)):
            raise ValueError("消息时间与归档月份不符")
        own = item["sender_id"] == _AUTHOR
        if mid in merged and (not own or merged[mid]["session"] != session
                              or _time(merged[mid]["date"]) != when):
            raise ValueError("已知消息的来源发生冲突")
        if mid in index:
            raise ValueError("月归档消息编号重复")
        # 回复查找表不存其他人的原文、账号或附件路径。
        media_type = item.get("media_type")
        if media_type not in ("photo", "video", "document", "sticker"):
            media_type = None
        index[mid] = (session, own, item["deleted"], when.isoformat(), media_type)
        if not own or item["deleted"] or mid in merged:
            continue
        text = item["text"]
        reply = item.get("reply_to_msg_id")
        grouped = item.get("grouped_id")
        if (not isinstance(text, str) or len(text) > 24_000
                or (reply is not None and (not _valid_id(reply) or reply >= mid))
                or (grouped is not None and type(grouped) is not int)):
            raise ValueError("消息字段异常")
        media = item.get("media")
        if media is not None and media != f"data/{session}/media/{mid}.jpg":
            raise ValueError("图片路径不属于本条消息")
        merged[mid] = dict(id=mid, sender_id=_AUTHOR, session=session, deleted=False,
                           date=when.isoformat(), date_local=local.isoformat(), month=month,
                           text=text, media=media, media_type=media_type, grouped_id=grouped,
                           reply_to_msg_id=reply, reply_quote=None)


def fetch_fallback(previous: dict, now: datetime) -> dict:
    """返回合并后的新快照。两份状态均未更新时原样返回，任何读取失败都不改旧快照。"""
    if (now.utcoffset() is None or previous.get("target_user_id") != _AUTHOR
            or not isinstance(previous.get("posts"), list) or not previous["posts"]
            or previous["count"] != len(previous["posts"])):
        raise ValueError("缺少有效主站基线或当前时间")
    old = _time(previous["updated_at"])
    merged = {}
    for row in previous["posts"]:
        mid = row["id"]
        if (not _valid_id(mid) or mid in merged or row["session"] not in _TOPICS
                or row["sender_id"] != _AUTHOR or row.get("deleted")):
            raise ValueError("主站基线包含无效消息")
        merged[mid] = row

    states = {}
    for session, topic in _TOPICS.items():
        state = _read(f"{session}/state.json")
        updated = _time(state["updated_at"])
        if (state["topic_id"] != topic or state["target_user_id"] != _AUTHOR
                or not _valid_id(state["last_msg_id"]) or updated > now + timedelta(minutes=10)):
            raise ValueError("备用话题、作者或更新时间异常")
        states[session] = (updated, state)
    newest = max(t for t, _ in states.values())
    if newest <= old:
        return previous
    start = _month(old)
    if _month(newest) - start >= _MAX_MONTHS:
        raise ValueError("补档跨度太长，需等待主站完整快照")

    # 两个话题的更新时间可以不同。跨月时读完旧月尾部，不能跳过凌晨零点前的记录。
    prior_ids = set(merged)
    index = {}
    for session, (updated, state) in states.items():
        for n in range(start, _month(updated) + 1):
            month = f"{n // 12:04}-{n % 12 + 1:02}"
            _batch(session, month, state, updated, index, merged)
    for mid in merged.keys() - prior_ids:
        row = merged[mid]
        reply = row["reply_to_msg_id"]
        if reply is None:
            continue
        target = merged.get(reply)
        if target and target["session"] == row["session"] and not (reply in index and index[reply][2]):
            row["reply_context"] = dict(msg_id=reply, date=target["date"], is_self=True,
                                        text=target["text"], media_type=target.get("media_type"),
                                        sender=None, quote=None)
        else:
            ctx = {"msg_id": reply, "missing": True}
            if reply in index:
                session, own, deleted, date, media_type = index[reply]
                if session == row["session"] and not deleted and not own:
                    ctx.update(date=date, is_self=False, media_type=media_type, sender=None)
            row["reply_context"] = ctx
    posts = sorted(merged.values(), key=lambda row: (_time(row["date"]), row["id"]), reverse=True)
    return {**previous, "updated_at": newest.isoformat(), "count": len(posts), "posts": posts}
