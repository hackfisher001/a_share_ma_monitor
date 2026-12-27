"""离线回归样例。正文是唯一可归因给作者的输入，不推断原帖没有指明的标的或成交。"""
import unittest

from signals import analyse


class SignalTests(unittest.TestCase):
    def assert_kind(self, expected, phrases):
        for phrase in phrases:
            with self.subTest(phrase=phrase):
                item = analyse(phrase)
                self.assertEqual(item["kind"], expected)
                self.assertIn(item["evidence"], phrase)
                self.assertEqual(set(item), {"kind", "label", "evidence", "symbols"})

    def test_buys(self):
        self.assert_kind("buy", [
            "昨天晚上加倉了 NVDA", "買入 QQQ VOO", "買入 TSM @410", "added NVDA @ $215",
            "Added BTC @ $75,700  - 持續買入 BTC", "我剛剛買入了 10 股特斯拉",
            "加倉 Meta@530", "買入台積電", "我有補 NVDA，$205 的時候。",
            "刚买了 $ABCD", "I just bought AAPL", "我又開始 DCA BTC 建倉了",
        ])

    def test_sales(self):
        self.assert_kind("sell", [
            "我賣掉了", "I sold all my shares in TSLA", "我剛減倉了 NVDA",
            "昨天卖掉了500股", "已清倉 $META", "卖出了半仓 QQQ", "Trimmed NVDA at 180",
        ])

    def test_options_and_multiple(self):
        self.assert_kind("trade", [
            "今天開始賣一些 call", "昨天晚上除了 PLTR, 還賣了 META 跟 NVDA call",
            "剛剛賣了一單 PLTR 的 CC", "剛剛又賣了一個TSLA put", "Closed TSLA 06/18/2026 525C",
            "买入QQQ，卖出 TSLA", "我做空了 BTC", "今天開了TSLA空單",
            "今天買了一點QQQI, 賣了 TSLA, PLTR 看空期權（如果有跌到就大力操底）",
        ])
        self.assertEqual(analyse("賣了點 PLTR covered call")["label"], "卖出期权")

    def test_intent_is_not_execution(self):
        self.assert_kind("plan", [
            "我打算在 NVDA $120 加倉", "特斯拉往上漲的話我會慢慢減倉",
            "下一個 QQQ 加倉點位：$600", "我今天要加倉 NVDA",
            "我掛了一單 NVDA 在 $123", "如果跌破 80 我就会买入 BTC",
            "Meta跌破$600之後我會開始加倉", "I plan to buy AAPL", "準備繼續加倉 QQQ 跟 VOO",
        ])
        self.assertEqual(analyse("NVDA 我掛了一單在 $123 其他暫時沒什麼計劃")["label"], "挂单待确认")

    def test_hold_and_opinion(self):
        self.assert_kind("view", [
            "暫時不會加倉，觀望基本面", "昨天晚上賣NVDA call限價單沒成交",
            "BTC 一直都有在 DCA", "我一直以來都在 DCA", "目前沒有賣掉打算",
            "我對特斯拉還是非常非常看好，雖然說沒有再繼續加倉，但是也絕對不會賣掉任何一股",
            "目前最主要持倉還是 TSLA, PLTR, NVDA", "底部有加倉的話均價也是往下拉",
        ])

    def test_not_trade(self):
        for phrase in [
            "你買入了 NVDA 嗎？", "恭喜有買到 META 的朋友", "如果我昨天買了 NVDA 就好了",
            "昨天加倉了 NVDA？我没说。", "巴菲特昨天買了 AAPL", "John bought NVDA",
            "昨天 NVDA CEO 賣出了 200 股", "他今天买了 BTC", "我没买入NVDA",
            "我沒有買 NVDA", "如果你有 100 股的話，可以賣 CC", "我不打算加仓特斯拉",
            "Strategy 果然是買了更多 BTC", "我不會賣任何一股", "I haven't sold any TSLA",
            "新聞：昨天買了100股 NVDA", "如果明天涨了，或许可以买点 NVDA",
            "只要你賣了就會漲", "这周有 100 美元开户福利，我买了 TSLA", "買了咖啡",
            "歡迎加入，註冊有優惠，我昨天買了 BTC", "「昨天買了 TSLA」", "> 我加仓了 NVDA",
        ]:
            with self.subTest(phrase=phrase):
                self.assertIn(analyse(phrase)["kind"], ("view", "other"))

    def test_symbols(self):
        for phrase, symbols in [
            ("買入 $TSLA 和 Meta、英偉達、台積電、比特幣", ["TSLA", "META", "NVDA", "TSM", "BTC"]),
            ("買入 QQQ VOO $QQQ，$120.3，500 USD", ["QQQ", "VOO"]),
            ('Added"\nMU @ 900, SNDK @ 1600,  ICHR @ 89', ["MU", "SNDK", "ICHR"]),
            ("我賣掉了", []), ("$120 太欠買了，我沒忍住", []),
            ("DCA ETF KYC $123 USD CC https://example.com/BTC", []),
            ("昨天拉 Google Sheet 出來算了一下現金倉位", []),
        ]:
            with self.subTest(phrase=phrase):
                self.assertEqual(analyse(phrase)["symbols"], symbols)

    def test_blank_media(self):
        for text in ("", "  ", None):
            self.assertEqual(analyse(text), {"kind":"other", "label":"其他发言", "symbols":[], "evidence":""})


if __name__ == "__main__":
    unittest.main()
