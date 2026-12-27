"""Terry 的飞书提醒。每条发言单独发送，调用方负责归档和去重。"""
from datetime import datetime
from http.client import HTTPException
import json
import os
from pathlib import Path
import re
import urllib.error
import urllib.request
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo


BJ = ZoneInfo("Asia/Shanghai")
HOOK = re.compile(r"https://open\.feishu\.cn/open-apis/bot/v2/hook/[A-Za-z0-9_-]{12,128}")
LABELS = {"buy": "买入", "sell": "卖出", "trade": "交易", "plan": "计划",
          "view": "观点", "other": "发言"}
COLORS = {"buy": "blue", "sell": "orange", "trade": "indigo", "plan": "purple",
          "view": "turquoise", "other": "grey"}
SESSIONS = {"session2": "加密资产", "session3": "美股"}
MAX_BYTES = 19_000


def _plain(text):
    # 用户原文始终走纯文本，不让群提醒、标签或 Markdown 变成卡片指令。
    return {"tag": "plain_text", "content": text}


def _short(text, limit):
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def _heading(post):
    kind = post["kind"]
    label = " ".join((post.get("label") or LABELS[kind]).split())
    if kind in ("plan", "view") and LABELS[kind] not in label:
        label = f"{LABELS[kind]} · {label}"
    symbols = " / ".join(dict.fromkeys(" ".join(s.split()) for s in post.get("symbols", []) if s.strip()))
    return _short(label, 16) + (" · " + _short(symbols, 26) if symbols else "")


def _reply(post):
    ctx = post.get("reply_context")
    if not ctx or ctx.get("missing") or type(ctx.get("is_self")) is not bool:
        return ""
    author = "Terry" if ctx["is_self"] else "群友"
    quote = " ".join((ctx.get("text") or ctx.get("quote") or "").split())
    if not quote and ctx.get("media_type") == "photo":
        quote = "［图片］"
    return f"引用{author} · {_short(quote, 100)}" if quote else ""


def _encode(payload):
    return json.dumps(payload, ensure_ascii=False).encode("utf-8")


def _fit(payload, body):
    # 按整张卡片序列化后的字节数计，正常长度的原文和换行一律保留。
    if len(_encode(payload)) <= MAX_BYTES:
        return
    source = body["content"]
    note = "…\n篇幅较长，请点下方按钮查看全文。"
    low, high = 0, min(len(source), MAX_BYTES)
    while low < high:
        mid = (low + high + 1) // 2
        body["content"] = source[:mid] + note
        if len(_encode(payload)) <= MAX_BYTES:
            low = mid
        else:
            high = mid - 1
    body["content"] = source[:low] + note
    if len(_encode(payload)) > MAX_BYTES:
        raise ValueError("卡片附加信息超长")


def card(posts: list[dict], base_url: str) -> dict:
    if len(posts) != 1:
        raise ValueError("每张卡片只能包含一条发言")
    url = urlsplit(base_url)
    if (url.scheme not in ("http", "https") or not url.hostname or url.username is not None
            or url.query or url.fragment or any(c.isspace() for c in base_url)):
        raise ValueError("无效的归档地址")
    post = posts[0]
    ident = post["id"]
    when = datetime.fromisoformat(post["date"].replace("Z", "+00:00"))
    if type(ident) is not int or ident <= 0 or when.tzinfo is None:
        raise ValueError("发言编号或时间无效")
    stamp = when.astimezone(BJ).strftime("%Y-%m-%d %H:%M")
    session = post["session"]
    meta = f"{stamp} 北京时间 · {SESSIONS.get(session, '其他')}"
    buttons = [{
        "tag": "button", "type": "primary", "text": _plain("查看原文和上下文"),
        "url": f"{base_url.rstrip('/')}/#post-{ident}",
    }]
    # 只接受本条消息对应的图片，链接由已校验的数字编号构造。
    has_photo = session in SESSIONS and post.get("media") == f"data/{session}/media/{ident}.jpg"
    if has_photo:
        buttons.append({"tag": "button", "type": "default", "text": _plain("查看原图"),
                        "url": f"https://terry.ronyu.me/media/{ident}.jpg"})
    fallback = {"video": "视频消息", "document": "文件消息"}.get(post.get("media_type"), "点开查看原帖。")
    body = _plain(post.get("text") or ("图片消息" if has_photo else fallback))
    elements = [{"tag": "note", "elements": [_plain(meta)]},
                {"tag": "div", "text": body}]
    reply = _reply(post)
    if reply:
        elements.append({"tag": "note", "elements": [_plain(reply)]})
    elements.extend([
        {"tag": "action", "actions": buttons},
        {"tag": "note", "elements": [_plain("发言记录，未核实成交，不构成投资建议。")]},
    ])
    payload = {"msg_type": "interactive", "card": {
        "config": {"wide_screen_mode": True},
        "header": {"template": COLORS[post["kind"]], "title": _plain("Terry · " + _heading(post))},
        "elements": elements,
    }}
    _fit(payload, body)
    return payload


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def send(posts: list[dict], base_url: str) -> tuple[bool, str]:
    """只返回固定状态或数字错误码，避免把带密钥的请求或异常写进日志。"""
    data = _encode(card(posts, base_url))
    directory = os.environ.get("CREDENTIALS_DIRECTORY")
    if not directory:
        return False, "credential-missing"
    try:
        hook = (Path(directory) / "feishu").read_text(encoding="utf-8").strip()
    except (OSError, ValueError):
        return False, "credential-unreadable"
    if not HOOK.fullmatch(hook):
        return False, "credential-invalid"
    try:
        req = urllib.request.Request(hook, data=data, headers={"Content-Type": "application/json; charset=utf-8"})
        with urllib.request.build_opener(NoRedirect).open(req, timeout=12) as response:
            result = json.loads(response.read(8192))
    except urllib.error.HTTPError as exc:
        return False, f"http-{exc.code}"
    except (HTTPException, OSError):
        return False, "network-error"
    except (ValueError, RecursionError):
        return False, "invalid-response"
    if not isinstance(result, dict):
        return False, "invalid-response"
    codes = [str(result[key]) for key in ("code", "StatusCode") if key in result]
    if not codes or not all(re.fullmatch(r"-?[0-9]{1,9}", code) for code in codes):
        return False, "invalid-response"
    for code in codes:
        if code != "0":
            return False, f"code-{code}"
    return True, "code-0"
