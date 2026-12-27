from contextlib import ExitStack
import json
from pathlib import Path
import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError

from feishu import MAX_BYTES, NoRedirect, card, send


BASE = "http://example.invalid/terry/"
POST = {
    "id": 123, "date": "2026-12-25T17:09:00Z", "session": "session3",
    "text": "昨天觀望。\n\n今天我買了兩股。  還會繼續觀察。", "evidence": "今天我買了兩股。",
    "reply_context": {"text": "我賣了所有股票。", "is_self": False}, "media": "data/session3/media/123.jpg",
    "kind": "buy", "label": "买入", "symbols": ["NVDA", "NVDA"],
}
PLAN = dict(POST, id=124, date="2026-12-26T01:12:00+08:00", session="session2",
            text="如果再跌才考慮加倉。", evidence="如果再跌才考慮加倉。",
            kind="plan", label="考虑加仓", symbols=["BTC"], media=None)


def rendered(payload):
    return json.dumps(payload, ensure_ascii=False)


def buttons(payload):
    return [a["url"] for el in payload["card"]["elements"] if el["tag"] == "action" for a in el["actions"]]


def body(payload):
    contents = [el["text"] for el in payload["card"]["elements"] if el["tag"] == "div"]
    assert len(contents) == 1 and contents[0]["tag"] == "plain_text"
    return contents[0]["content"]


class CardTests(unittest.TestCase):
    def test_full_original_beijing_and_links(self):
        payload = card([POST], BASE)
        self.assertEqual(payload["msg_type"], "interactive")
        self.assertEqual(payload["card"]["header"]["title"]["content"], "Terry · 买入 · NVDA")
        self.assertEqual(body(payload), POST["text"])
        text = rendered(payload)
        self.assertIn("2026-12-26 01:09 北京时间 · 美股", text)
        self.assertEqual(text.count("今天我買了兩股。"), 1)
        self.assertIn("引用群友 · 我賣了所有股票。", text)
        self.assertNotIn(POST["media"], text)
        self.assertNotIn("近期回顾", text)
        self.assertEqual(buttons(payload), [BASE + "#post-123", "https://terry.ronyu.me/media/123.jpg"])

    def test_plan_and_view_are_distinct_from_trades(self):
        plan = card([PLAN], BASE.rstrip("/"))
        view = card([dict(PLAN, kind="view", label="行情观察")], BASE)
        self.assertIn("计划 · 考虑加仓 · BTC", rendered(plan))
        self.assertIn("观点 · 行情观察 · BTC", rendered(view))
        self.assertIn("01:12 北京时间 · 加密资产", rendered(plan))
        self.assertEqual(buttons(plan), [BASE + "#post-124"])

    def test_reply_separate_and_attributed(self):
        for ctx, expected in [({"is_self": True, "text": "原先買的"}, "引用Terry · 原先買的"),
                              ({"is_self": False, "media_type": "photo"}, "引用群友 · ［图片］"),
                              ({"is_self": False, "text": "請問" * 200}, "引用群友 · 請問")]:
            payload = card([dict(POST, reply_context=ctx)], BASE)
            self.assertIn(expected, rendered(payload))
            self.assertNotIn("請問" * 80, rendered(payload))
            self.assertEqual(body(payload), POST["text"])
        for ctx in (None, {"missing": True}, {"text": "作者未知"}):
            self.assertNotIn("引用", rendered(card([dict(POST, reply_context=ctx)], BASE)))

    def test_no_active_mentions_or_markup(self):
        original = '<at id=all></at>@所有人 [点我](https://example.invalid/) BTC < 50000\n第二行'
        post = dict(PLAN, text=original, evidence="不能代替原文")
        payload = card([post], BASE)
        self.assertEqual(body(payload), original)
        for forbidden in ("lark_md", '"markdown"', post["evidence"]):
            self.assertNotIn(forbidden, rendered(payload))

    def test_image_only_and_untrusted_media(self):
        image = card([dict(POST, text="")], BASE)
        self.assertEqual(body(image), "图片消息")
        self.assertIn("查看原图", rendered(image))
        for media in ("data/session3/media/123.jpg?x", "data/session2/media/123.jpg",
                      "data/session3/media/124.jpg", "data/session3/media/../123.jpg",
                      "https://example.invalid/123.jpg", None):
            payload = card([dict(POST, media=media, media_url="http://127.0.0.1/x")], BASE)
            self.assertEqual(buttons(payload), [BASE + "#post-123"])
            self.assertNotIn("查看原图", rendered(payload))

    def test_long_original_and_utf8_byte_limit(self):
        original = "繁體\n圖" * 1024
        self.assertEqual(body(card([dict(POST, text=original)], BASE)), original)
        for text in ("漲" * 10000, "😃" * 10000, "\n" * 12000, "\x01" * 4096):
            payload = card([dict(POST, text=text)], BASE)
            self.assertTrue(body(payload).startswith(text[:100]))
            self.assertIn("查看全文", body(payload))
            self.assertLessEqual(len(rendered(payload).encode()), MAX_BYTES)
            self.assertEqual(buttons(payload)[0], BASE + "#post-123")

    def test_input_checks(self):
        for batch in ([], [POST, PLAN], [dict(POST, id="bad")], [dict(POST, date="2026-12-26")]):
            with self.assertRaises(ValueError):
                card(batch, BASE)
        for bad in ("javascript:alert(1)", BASE + "#wrong", "http://u:p@example.invalid/"):
            with self.assertRaises(ValueError):
                card([POST], bad)


class SendTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.build = stack.enter_context(patch("feishu.urllib.request.build_opener"))
        self.open = self.build.return_value.open
        self.read = self.open.return_value.__enter__.return_value.read
        self.env = stack.enter_context(patch("feishu.os.environ", {"CREDENTIALS_DIRECTORY": "/unused"}))
        self.fake_url = "https://open.feishu.cn/open-apis/bot/v2/hook/not-a-real-hook"
        self.file = stack.enter_context(patch("feishu.Path.read_text", autospec=True,
                                           return_value=self.fake_url + "\n"))

    def test_reject_batch_before_accessing_credentials(self):
        with self.assertRaises(ValueError):
            send([POST, PLAN], BASE)
        self.file.assert_not_called()
        self.build.assert_not_called()

    def test_send_single(self):
        self.read.return_value = b'{"code":0,"StatusCode":"0"}'
        self.assertEqual(send([POST], BASE), (True, "code-0"))
        self.file.assert_called_once_with(Path("/unused/feishu"), encoding="utf-8")
        self.build.assert_called_once_with(NoRedirect)
        self.open.assert_called_once()
        req = self.open.call_args.args[0]
        self.assertEqual(req.get_method(), "POST")
        self.assertEqual(json.loads(req.data), card([POST], BASE))

    def test_errors_redacted_and_business_codes_checked(self):
        for body, code in [(b'{"code":100,"StatusCode":0}', "code-100"),
                           (b'{"code":0,"StatusCode":"9499"}', "code-9499"),
                           (b'{}', "invalid-response"), (b'not json', "invalid-response"),
                           (b'[]', "invalid-response"),
                           (json.dumps({"code": self.fake_url}).encode(), "invalid-response")]:
            self.read.return_value = body
            self.assertEqual(send([POST], BASE), (False, code))
        self.open.side_effect = URLError(self.fake_url)
        self.assertEqual(send([POST], BASE), (False, "network-error"))
        self.open.side_effect = HTTPError(self.fake_url, 302, "redirect", {}, None)
        self.assertEqual(send([POST], BASE), (False, "http-302"))

    def test_no_fallback_to_untrusted_url(self):
        self.file.return_value = self.fake_url + "?bad=1"
        self.assertEqual(send([POST], BASE), (False, "credential-invalid"))
        self.file.side_effect = FileNotFoundError(self.fake_url)
        self.assertEqual(send([POST], BASE), (False, "credential-unreadable"))
        self.env.clear()
        self.assertEqual(send([POST], BASE), (False, "credential-missing"))
        self.build.assert_not_called()


if __name__ == "__main__":
    unittest.main()
