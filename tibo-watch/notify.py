"""飞书自定义机器人。私密地址由 systemd 在启动时提供，无需读取其他项目的配置。"""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import urllib.error
import urllib.request
from zoneinfo import ZoneInfo

BJ = ZoneInfo("Asia/Shanghai")
HOOK = re.compile(r"https://open\.feishu\.cn/open-apis/bot/v2/hook/[a-zA-Z0-9_-]{12,128}")


def message(post, signal):
    kind, when = signal["kind"], signal["when"]
    title = "Tibo · Reset 关键词提醒"
    posted = post.published.astimezone(BJ).strftime("发帖 %m月%d日 %H:%M")
    quote = " ".join(post.text.split())
    if len(quote) > 240:
        m = re.search(r"\breset", quote, re.I)
        start = max(0, m.start() - 70) if m else 0
        quote = ("…" if start else "") + quote[start:start+240] + ("…" if len(quote)>start+240 else "")
    msg = {"title": title, "kind": kind, "when": when, "posted": posted, "quote": quote,
           "url": post.url, "color": "blue"}
    # 入队时只保存重置时间。飞书发送失败后，重试时再计算间隔。
    if signal.get("target_at"):
        msg.update(target_at=signal["target_at"], timing=signal["timing"])
    return msg


def remaining(msg, now):
    if not msg.get("target_at"):
        return "时间信息不完整或有多个时间，无法计算倒计时。"
    target = datetime.fromisoformat(msg["target_at"])
    seconds = (target.astimezone(timezone.utc) - now.astimezone(timezone.utc)).total_seconds()
    if seconds <= 0:
        return "已到原帖提到的时间，是否重置请以账户状态为准。"
    label = {"by": "距原帖所说的最晚时间", "at": "距原帖提到的时间", "around": "距原帖预计时间",
             "after": "距原帖所说的最早时间"}[msg["timing"]]
    if seconds < 60:
        return f"推送时{label}不足 1 分钟"
    minutes = int((seconds + 30) // 60)
    days, rest = divmod(minutes, 24 * 60)
    hours, minutes = divmod(rest, 60)
    duration = " ".join(f"{n} {unit}" for n, unit in
                        ((days, "天"), (hours, "小时"), (minutes, "分钟")) if n)
    return f"推送时{label}还有约 {duration}"


def card(msg, now=None):
    now = now or datetime.now(timezone.utc)
    left = remaining(msg, now) if msg["when"] else ""
    headline = msg["when"] + ("\n" + left if left else "")
    sent = now.astimezone(BJ).strftime("推送 %m月%d日 %H:%M:%S")
    stamps = f'{msg["posted"]}  ·  {sent}（北京时间）'

    def plain(s):
        return {"tag": "plain_text", "content": s}
    timing = [{"tag": "div", "text": plain(headline)}, {"tag": "hr"}] if headline else []
    return {
        "msg_type": "interactive",
        "card": {
            "config": {"wide_screen_mode": True},
            "header": {"template": msg["color"], "title": plain(msg["title"])},
            "elements": [
                *timing,
                {"tag": "div", "text": plain(msg["quote"])},
                {"tag": "note", "elements": [plain(stamps)]},
                {"tag": "action", "actions": [
                    {"tag": "button", "type": "primary", "text": plain("查看 Tibo 的 X 原帖"), "url": msg["url"]}
                ]}
            ]}}


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def send(msg):
    hook = (Path(os.environ["CREDENTIALS_DIRECTORY"]) / "feishu").read_text().strip()
    if not HOOK.fullmatch(hook):
        raise ValueError("invalid webhook")
    opener = urllib.request.build_opener(NoRedirect)
    data = json.dumps(card(msg), ensure_ascii=False).encode()
    req = urllib.request.Request(hook, data=data, headers={"Content-Type": "application/json; charset=utf-8"})
    with opener.open(req, timeout=12) as resp:
        result = json.loads(resp.read(8192))
    codes = [str(result[k]) for k in ("code", "StatusCode") if k in result]
    if not codes or any(code != "0" for code in codes):
        return False, "code-" + ",".join(x if x.isdecimal() else "unknown" for x in codes)
    return True, "code-0"
