"""只用合成快照、内存数据库、临时导出目录和假的飞书收件箱。"""
from contextlib import ExitStack, redirect_stdout
from datetime import datetime, timedelta, timezone
import io
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import archive


NOW = datetime(2026, 12, 8, 16, 10, tzinfo=timezone.utc)
BASE = "https://test.invalid/terry/"
SECRET = "not_a_real_credential_TEST_ONLY"


def post(mid, text="好呀", *, seconds=None, session="session3", **fields):
    when = NOW - timedelta(minutes=20) + timedelta(seconds=mid if seconds is None else seconds)
    return {"id": mid, "text": text, "date": when.isoformat(), "session": session,
            "sender_id": 1801190829, "deleted": False, **fields}


def feed(*rows, ago=30):
    return {"display_name": "Terry", "target_user_id": 1801190829, "count": len(rows),
            "posts": list(rows), "updated_at": (NOW - timedelta(seconds=ago)).isoformat()}


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(redirect_stdout(io.StringIO()))
        stack.enter_context(patch("socket.socket.connect", side_effect=AssertionError("禁止联网")))
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        archive.setup(self.db)
        self.history = [post(100, "早上好"), post(90, "我买了 QQQ", session="session2")]
        self.deliver = Mock(return_value=(True, "ok"))
        self.pause = Mock()

    def save(self, *new, ago=30):
        archive.store(self.db, feed(*self.history, *new, ago=ago), NOW)

    def flush(self, after=0):
        return archive.flush(self.db, BASE, deliver=self.deliver, pause=self.pause,
                             clock=lambda: NOW + timedelta(seconds=after))

    def attempts(self):
        for call in self.deliver.call_args_list:
            self.assertEqual(call.args[1], BASE)
            self.assertEqual(len(call.args[0]), 1, "每条发言各发一条")
        return [call.args[0][0]["id"] for call in self.deliver.call_args_list]

    def test_first_sync_and_restart_are_silent(self):
        self.save(ago=90)
        archive.setup(self.db)
        self.save()
        self.assertTrue(self.flush())
        self.deliver.assert_not_called()
        self.assertEqual([p["id"] for p in archive.visible(self.db)], [100, 90])

    def test_every_new_post_in_order_including_chat_and_album(self):
        self.save(ago=90)
        album = [post(i, "", seconds=900, grouped_id=9001, session="session2",
                      media_type="photo", media=f"data/session2/media/{i}.jpg")
                 for i in (104, 103)]
        self.save(*album, post(101, "我买了 NVDA", seconds=850),
                  post(102, "午饭吃什么？", seconds=700))
        self.assertTrue(self.flush())
        self.assertEqual(self.attempts(), [102, 101, 103, 104])
        payloads = [c.args[0][0] for c in self.deliver.call_args_list]
        self.assertEqual(payloads[0]["text"], "午饭吃什么？")
        self.assertEqual(payloads[0]["kind"], "other")
        self.assertEqual(payloads[-1]["media"], "data/session2/media/104.jpg")
        self.assertEqual(payloads[-1]["date_local"], "2026-12-09T00:05:00+08:00")
        self.assertEqual([p["id"] for p in archive.visible(self.db)][:4], [104, 103, 101, 102])
        self.assertTrue(self.flush())
        self.assertEqual(self.deliver.call_count, 4)

    def test_backfill_edits_and_duplicate_snapshots_are_not_resent(self):
        self.save(ago=110)
        self.save(post(101), post(95, "补录"), ago=90)
        self.save(post(101, "发出前更新"), post(95, "补录"), ago=60)
        self.assertTrue(self.flush())
        self.assertEqual(self.deliver.call_args.args[0][0]["text"], "发出前更新")
        self.history[0]["text"] = "更新历史正文"
        for _ in range(2):
            self.save(post(101, "发出后更新"), post(95, "补录"), post(102))
            self.assertTrue(self.flush())
        self.assertEqual(self.attempts(), [101, 102])
        visible = {p["id"]: p["text"] for p in archive.visible(self.db)}
        self.assertEqual((visible[101], visible[100], visible[95]),
                         ("发出后更新", "更新历史正文", "补录"))

    def test_album_grows_between_polls_and_only_new_photo_is_sent(self):
        self.save(ago=90)
        first, second = [post(i, "", media_type="photo", grouped_id=42,
                              media=f"data/session3/media/{i}.jpg") for i in (101, 102)]
        self.save(first, ago=60)
        self.assertTrue(self.flush())
        self.save(second, first)
        self.assertTrue(self.flush())
        self.assertEqual(self.attempts(), [101, 102])
        self.assertEqual([p["media"] for p in archive.visible(self.db)[:2]],
                         [second["media"], first["media"]])

    def test_withdrawn_post_is_not_sent_when_invisible(self):
        self.history.extend(post(i) for i in range(81, 89))
        self.save(ago=90)
        self.save(post(101), post(102), ago=60)
        self.save(post(102))
        self.assertTrue(self.flush())
        self.assertEqual(self.attempts(), [102])
        self.assertNotIn(101, [p["id"] for p in archive.visible(self.db)])

    def test_offline_retry_preserves_order_and_sent_state(self):
        self.save(ago=90)
        self.save(post(103), post(101), post(102))
        self.deliver.side_effect = [(True, "ok"), TimeoutError(), (False, "busy"),
                                    (True, "ok"), (True, "ok")]
        self.assertFalse(self.flush())
        self.assertEqual(self.attempts(), [101, 102])
        archive.setup(self.db)
        self.save(post(103), post(101), post(102))
        self.flush(after=59)
        self.assertEqual(self.attempts(), [101, 102], "未到重试时间，后面的发言不能插队")
        self.assertFalse(self.flush(after=60))
        self.flush(after=179)
        self.assertEqual(self.attempts(), [101, 102, 102])
        self.assertTrue(self.flush(after=180))
        self.assertEqual(self.attempts(), [101, 102, 102, 102, 103])

    def test_bad_or_older_snapshot_rolls_back(self):
        self.save(ago=90)
        self.save(post(101))
        before = archive.visible(self.db)
        stamp = archive.get(self.db, "updated")
        good = feed(*self.history, post(101), ago=15)
        for bad in [
            feed(*self.history, post(101, "旧内容"), ago=100),
            feed(self.history[0], ago=10),
            {**good, "target_user_id": 992}, {**good, "count": 50},
            {**good, "updated_at": "2026-12-08T16:10:00"},
            feed(*self.history, post(101), ago=-3600),
            feed(*self.history, post(101, seconds=3000), ago=10),
            feed(*self.history, post(101, date="2026-12-08T16:00:00"), ago=10),
            feed(*self.history, post(101, session="session4"), ago=10),
            feed(*self.history, post(101), post(101), ago=10),
        ]:
            with self.subTest(snapshot=bad):
                with self.assertRaises(ValueError):
                    archive.store(self.db, bad, NOW)
                self.assertEqual(archive.visible(self.db), before)
                self.assertEqual(archive.get(self.db, "updated"), stamp)
        self.assertTrue(self.flush())
        self.assertEqual(self.attempts(), [101])

    def test_deleted_and_other_authors_never_enter_the_queue(self):
        self.save(ago=90)
        self.save(post(101, sender_id=999), post(102, deleted=True), post(103))
        self.assertEqual([p["id"] for p in archive.visible(self.db)], [103, 100, 90])
        self.assertTrue(self.flush())
        self.assertEqual(self.attempts(), [103])

    def test_source_outage_keeps_old_posts_then_recovers(self):
        self.save(ago=100)
        before = archive.visible(self.db)
        with patch("archive.from_site", side_effect=TimeoutError()), \
             patch("backup_source.fetch_fallback", side_effect=TimeoutError()):
            self.assertFalse(archive.refresh(self.db, NOW))
        self.assertEqual(archive.visible(self.db), before)
        with patch("archive.from_site", return_value=(feed(*self.history, post(101)), "tag")):
            self.assertTrue(archive.refresh(self.db, NOW))
        self.assertTrue(self.flush())
        self.assertEqual(self.attempts(), [101])

    def test_stale_site_uses_newer_backup_and_suppresses_duplicate(self):
        self.history = [post(100, seconds=-4_000), post(90, seconds=-4_100)]
        self.save(ago=5_000)
        newer = feed(*self.history, post(101, "打个招呼"))
        with patch("archive.from_site", return_value=(None, "tag")), \
             patch("backup_source.fetch_fallback", return_value=newer) as backup:
            self.assertTrue(archive.refresh(self.db, NOW))
            backup.assert_called_once()
        self.assertTrue(self.flush())
        with patch("archive.from_site", return_value=(newer, "fresh")):
            self.assertTrue(archive.refresh(self.db, NOW))
        self.assertTrue(self.flush())
        self.assertEqual(self.attempts(), [101])

    def test_export_only_public_content(self):
        with TemporaryDirectory() as folder, patch.dict("os.environ", {"FEISHU_WEBHOOK": SECRET}):
            path = Path(folder) / "public.json"
            archive.export(self.db, path)
            self.assertFalse(path.exists())
            ctx = {"msg_id": 9, "sender": SECRET, "sender_id": 999, "is_self": False,
                   "text": "公开引用", "quote": None}
            raw = feed(post(100, sender=SECRET, token=SECRET, reply_context=ctx,
                            media=f"https://invalid.test/{SECRET}"))
            archive.store(self.db, raw, NOW, etag=SECRET)
            archive.export(self.db, path)
            self.assertEqual([path], list(path.parent.iterdir()))
            data = path.read_text(encoding="utf-8")
            self.assertNotIn(SECRET, data)
            self.assertNotIn("sender_id", data)
            exported = json.loads(data)
            self.assertEqual(exported["posts"], archive.visible(self.db))
            self.assertEqual(exported["count"], 1)
            p = exported["posts"][0]
            self.assertIsNone(p["media"])
            self.assertEqual(p["reply_context"]["text"], "公开引用")

    def test_nested_identity_data_in_reply_is_not_exported(self):
        for key in ("text", "quote", "msg_id", "is_self", "media_type", "missing"):
            with self.subTest(key=key):
                try:
                    self.save(post(101, reply_context={key: {"sender": SECRET}}))
                except ValueError:
                    continue
                self.assertNotIn(SECRET, json.dumps(archive.visible(self.db)))


if __name__ == "__main__":
    unittest.main()
