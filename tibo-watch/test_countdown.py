"""在本地拦截飞书请求，校验倒计时从推送算起，重试不会沿用旧值。"""
from datetime import datetime, timedelta, timezone
import json
import sqlite3
import unittest
from unittest.mock import patch

from feeds import Post
from matcher import classify
from notify import card, message, remaining
from test_watch import POST, NOW
from watch import check, init


def headline(msg, now):
    return card(msg, now=now)["card"]["elements"][0]["text"]["content"]


class CountdownTests(unittest.TestCase):
    def test_midnight(self):
        msg = message(POST, classify(POST.text, POST.published))
        now = NOW + timedelta(minutes=30)
        self.assertIn("距原帖所说的最晚时间还有约 9 小时 30 分钟", headline(msg, now))
        note = card(msg, now)["card"]["elements"][-2]["elements"][0]["content"]
        self.assertIn("发帖 12月26日 06:49", note)
        self.assertIn("推送 12月26日 22:30", note)
        self.assertNotIn("小时", msg["when"])

    def test_relative_time(self):
        now = datetime(2026, 12, 26, 14, 0, tzinfo=timezone.utc)
        post = Post("1", now-timedelta(minutes=45), "We will reset usage limits in 2 hours.")
        msg = message(post, classify(post.text, post.published))
        self.assertIn("原帖预计时间还有约 1 小时 15 分钟", headline(msg, now))

    def test_bounds(self):
        target = datetime(2027, 1, 1, 0, 0, tzinfo=timezone.utc)
        msg = {"target_at":target.isoformat(), "timing":"at"}
        self.assertIn("1 天 2 小时 3 分钟", remaining(msg, target-timedelta(hours=26, minutes=3)))
        self.assertIn("不足 1 分钟", remaining(msg, target-timedelta(seconds=26)))
        self.assertIn("还有约 1 分钟", remaining(msg, target-timedelta(seconds=60)))
        self.assertIn("还有约 1 小时", remaining(msg, target-timedelta(seconds=3598)))
        self.assertNotIn("还有", remaining(msg, target))
        self.assertIn("以账户状态为准", remaining(msg, target+timedelta(minutes=12)))
        msg["timing"] = "after"
        self.assertIn("最早", remaining(msg, target-timedelta(hours=1)))

    def test_unknown_and_done(self):
        for text in ["Tomorrow we reset.", "Reset tomorrow at 8am", "Reset lands by 8pm PST."]:
            with self.subTest(text=text):
                msg = message(POST, classify(text, POST.published))
                self.assertIn("无法计算", headline(msg, NOW))
                self.assertNotIn("还有约", headline(msg, NOW))

    def test_no_time_shows_original_and_link_without_countdown(self):
        post = Post(POST.id, POST.published, "Reset landed.")
        msg = message(post, classify(post.text, post.published))
        rendered = card(msg, NOW)
        elements = rendered["card"]["elements"]
        self.assertEqual([e["tag"] for e in elements], ["div", "note", "action"])
        self.assertEqual(elements[0]["text"]["content"], post.text)
        self.assertEqual(elements[-1]["actions"][0]["url"], post.url)
        self.assertNotIn("倒计时", json.dumps(rendered, ensure_ascii=False))

    def test_keyword_is_not_confirmation(self):
        for text in ("No reset tomorrow at 4pm PST.", "Reset at 4 PM?", "Banked reset tomorrow"):
            msg = message(POST, classify(text, POST.published))
            self.assertIn("关键词提醒", msg["title"])
            self.assertNotIn("已重置", msg["title"])
            self.assertNotIn("距重置", headline(msg, NOW))

    def test_retry_recalculates_at_send_time(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        start = init(db, NOW)
        results = {"status": ([POST],None)}
        with patch.dict("os.environ", {"CREDENTIALS_DIRECTORY":"unused"}), \
             patch("notify.Path.read_text", return_value="https://open.feishu.cn/open-apis/bot/v2/hook/placeholder-not-real"), \
             patch("notify.urllib.request.build_opener") as build, patch("notify.datetime", wraps=datetime) as clock:
            request = build.return_value.open
            request.return_value.__enter__.return_value.read.side_effect = [b'{"code":100}', b'{"code":0}']
            # 将检查时间和推送时间故意错开，不能用入队时间计算。
            clock.now.side_effect = [NOW+timedelta(minutes=5), NOW+timedelta(hours=1, minutes=10)]
            self.assertEqual(check(db, results, NOW, start), 1)
            self.assertEqual(check(db, results, NOW+timedelta(hours=1), start), 0)
            self.assertEqual(check(db, results, NOW+timedelta(hours=2), start), 0)
            self.assertEqual(request.call_count, 2)
            payloads = [json.loads(c.args[0].data)["card"]["elements"][0]["text"]["content"]
                        for c in request.call_args_list]
            self.assertIn("9 小时 55 分钟", payloads[0])
            self.assertIn("8 小时 50 分钟", payloads[1])


if __name__ == "__main__":
    unittest.main()
