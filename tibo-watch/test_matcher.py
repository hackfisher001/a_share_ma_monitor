import unittest
from datetime import datetime, timezone

from matcher import classify


class MatcherTests(unittest.TestCase):
    posted = datetime(2026, 12, 25, 22, 49, 48, tzinfo=timezone.utc)

    def test_time(self):
        samples = [
            ("Mostly propagated. Second reset landing tomorrow by 4pm PST. Enjoy the holidays.",
             "12月27日 08:00 前"),
            ("Reset landed. Another reset tomorrow around 4pm PST.", "12月27日 08:00 左右"),
            ("Reset tomorrow, around 4pm PST", "12月27日 08:00 左右"),
            ("Reset lands before 1pm PST today.", "12月26日 05:00 前"),
            ("Reset lands by 8pm PST.", "北京时间 12:00 前"),
            ("Reset in 2 hours", "12月26日 08:49 左右"),
            ("Reset at 9am PT tomorrow", "12月27日 01:00"),
            ("Reset landing tomorrow by 4pm PST.", "12月27日 08:00 前"),
            ("Reset by 4pm PT", "08:00 前"),
            ("Codex usage will be reset on Jan. 2 at noon ET.", "01月03日 01:00"),
            ("We will reset the quota. Tomorrow at 02:00 UTC.", "12月26日 10:00"),
            ("Limits reset Friday, December 25 at 11:30 p.m. PST.", "12月26日 15:30"),
            ("Resetting Codex rate limits within an hour", "12月26日 07:49 前"),
            ("Codex limits reset on 2027-01-02 at 8AM EST", "01月02日 21:00"),
            ("Reset at midnight UTC tomorrow.", "12月26日 08:00"),
            ("no more issues, resetting limits today.", "今天"),
            ("Reset for all paid subscriptions tomorrow by noon PT.", "12月27日 04:00 前"),
            ("Resetting daily and weekly usage limits tomorrow by noon PT.", "12月27日 04:00 前"),
        ]
        for text, expected in samples:
            with self.subTest(text=text):
                result = classify(text, self.posted)
                self.assertIsNotNone(result)
                self.assertEqual(result['kind'], '关键词')
                self.assertIn(expected, result['when'])

    def test_summer_and_posting_day(self):
        published = datetime(2026, 7, 2, 4, 10, tzinfo=timezone.utc)
        for zone in ('PT', 'Pacific time', 'PDT'):
            self.assertIn("07月03日 07:00", classify(f'Reset tomorrow at 4pm {zone}', published)['when'])
        self.assertIn("07月04日 04:00", classify('Reset tomorrow at 4pm ET', published)['when'])

    def test_time_spans_sentences(self):
        posted = datetime(2026, 12, 27, 1, 21, 52, tzinfo=timezone.utc)
        for text in (
            "Plus reset got a bit stuck, but done now. Tomorrow there is another one "
            "to celebrate the holidays. Lands by 4pm PST.",
            "Codex usage limits have been reset!\n\nAnother one tomorrow.\nIt lands by 4pm PT.",
            "Reset tomorrow. Lands by 4pm PST.",
        ):
            with self.subTest(text=text):
                result = classify(text, posted)
                self.assertEqual(result['kind'], '关键词')
                self.assertEqual(result['target_at'], "2026-12-28T08:00:00+08:00")
                self.assertEqual(result['timing'], 'by')

    def test_full_post_keyword_without_semantic_filters(self):
        for text in (
            "Banked reset activated. Another one tomorrow. Lands by 4pm PST.",
            "Reset your password at 11am PT", "No more resets today.",
            "Plus reset got stuck. Another one tomorrow? Lands by 4pm PST.",
            "Codex reset got stuck. Tomorrow another one of our features ships. Lands by 4pm PST.",
            "Plus reset got stuck. A new model launches. Another one tomorrow. Lands by 4pm PST.",
            "4PM PST? Three sentences. Still looking. RESET!", "Friday\n\n#reset",
            "Will Codex limits reset tomorrow?", "Maybe a reset tomorrow", "We won't reset limits today",
            "If we reset usage limits today, many people will be happy.", "Banked reset tomorrow",
            "You'll get a banked reset to use at any time today", "Resetting my alarm tomorrow.",
            "I am thinking about a reset tomorrow", "The server resets tomorrow",
            "You can manually reset the cap tomorrow", "You can reset your usage limits today.",
            "Your usage resets every Monday at 8 am PST.", "Reset now? 12/28", "RESET due 28 Dec.",
            "Reset. 30 mins from now", "Reset by EOD", "Reset delayed until tomorrow at noon PT.",
            "Reset landed. Tomorrow is Christmas.", "Reset by 16:00", "Resetting in three hours",
        ):
            with self.subTest(text=text):
                self.assertEqual(classify(text, self.posted)['kind'], "关键词")

    def test_unconfirmed_times(self):
        for text, hint in [
            ("Tomorrow, we reset again. Will just say that it will by by EOD "
             "and not a specific time to give a little more flexibility.", "明天结束前"),
            ("We reset tomorrow.", "明天"),
            ("Reset scheduled for tomorrow.", "明天"),
            ("Another reset by 4pm tmro", "明天"),
            ("Codex usage will reset on Wednesday.", "周三"),
            ("Limits reset tomorrow at 4 PT", "未明确上午或下午"),
            ("The reset is tomorrow at 9am UTC+5", "明天"),
            ("Limits reset tomorrow at 25:00 UTC", "核对"),
            ("Global reset at 8 pm", "8 pm"),
        ]:
            with self.subTest(text=text):
                result = classify(text, self.posted)
                self.assertIsNotNone(result)
                self.assertNotIn('北京时间', result['when'])
                self.assertIn(hint, result['when'])

    def test_reset_without_time(self):
        for text in (
            "reset", "RESET!", "#Reset", "@user No more resets", "RESET https://example.com/tomorrow",
            "Reset landed.", "Resets all propagated.", "Resetting now", "Reset soon", "Reset later",
            "Reset next week", "Reset in a few hours", "We’re resetting usage limits",
            "All usage limits have been reset!", "We are not resetting rate limits this week.",
            "Limits are reset every 5 hours", "Codex quota reset", "The reset is at 10%",
            "I have reset usage limits for Codex and ChatGPT Work", "Your Codex rate limits were just reset.",
            "We'll be resetting usage limits", "A global reset of the usage for all paid subscriptions",
        ):
            with self.subTest(text=text):
                self.assertEqual(classify(text, self.posted), {"kind": "关键词", "when": ""})

    def test_missing_keyword(self):
        for text in (
            "Tomorrow there is another one. Lands by 4pm PST.", "We're doubling Codex limits tomorrow",
            "https://example.com/reset-tomorrow", "https://example.com/reset Friday",
            "@reset Friday", "Presets at 11am", "hello world", "",
        ):
            with self.subTest(text=text):
                self.assertIsNone(classify(text, self.posted))

    def test_naive_timestamp(self):
        with self.assertRaises(ValueError):
            classify("Reset tomorrow", datetime(2026, 12, 25))

    def test_target_time_and_qualifier(self):
        for text, timing, target in [
            ("Mostly propagated. Second reset landing tomorrow by 4pm PST. Enjoy the holidays.",
             "by", "2026-12-27T08:00:00+08:00"),
            ("Reset tomorrow 4pm PT", "at", "2026-12-27T08:00:00+08:00"),
            ("Reset landed. Reset tomorrow around 4pm PT", "around", "2026-12-27T08:00:00+08:00"),
            ("Reset after 4pm PT tomorrow", "after", "2026-12-27T08:00:00+08:00"),
            ("Reset in 2 hours", "around", "2026-12-26T08:49:48+08:00"),
            ("Reset within 15 minutes", "by", "2026-12-26T07:04:48+08:00"),
            ("Reset on Jan 1 at midnight UTC", "at", "2027-01-01T08:00:00+08:00"),
            ("Reset on Thursday, December 31 at 11pm PT", "at", "2027-01-01T15:00:00+08:00"),
            ("Reset delayed until tomorrow at 5pm PST", "at", "2026-12-27T09:00:00+08:00"),
            ("Reset landed today at 3pm PST.", "at", "2026-12-26T07:00:00+08:00"),
            ("Reset today at 1pm PST", "at", "2026-12-26T05:00:00+08:00"),
        ]:
            with self.subTest(text=text):
                result = classify(text, self.posted)
                self.assertEqual(result['timing'], timing)
                self.assertEqual(result['target_at'], target)

    def test_transition(self):
        published = datetime(2026, 3, 8, 6, 30, tzinfo=timezone.utc)
        result = classify("Reset tomorrow at 4pm PT", published)
        self.assertEqual(result['target_at'], "2026-03-09T07:00:00+08:00")
        for day, clock in [('2026-03-08', '2:30am'), ('2026-11-01', '1:30am')]:
            result = classify(f"Reset on {day} at {clock} PT", published)
            self.assertNotIn('target_at', result)
            self.assertNotIn('timing', result)

    def test_no_target(self):
        for text in [
            "We reset tomorrow.", "Reset by 4pm PT", "Reset tomorrow by 4pm",
            "Reset tomorrow at 4 PT", "Reset for all paid subscriptions tomorrow by EOD",
            "Reset tomorrow at 4pm PT or 5pm PT", "Reset tomorrow at 4pm or 5pm PT",
            "Reset today or tomorrow at 3pm PT", "Reset in 1 hour and 30 minutes",
            "Reset in 1 hour or in 2 hours", "Reset in 2 hours or tomorrow by 4pm PT",
            "Reset tomorrow at noon PT. Next reset Friday at midnight ET.",
            "Reset on Jan 1 or Jan 2 by 3pm PT",
        ]:
            with self.subTest(text=text):
                result = classify(text, self.posted)
                self.assertIsNotNone(result)
                self.assertNotIn('target_at', result)
                self.assertNotIn('timing', result)


if __name__ == '__main__':
    unittest.main()
