"""离线覆盖两个话题合并、北京时间跨月、回复脱敏及失败不推进游标。"""
from copy import deepcopy
from datetime import datetime, timezone
import io
import json
from pathlib import Path
import unittest
from unittest.mock import patch

import backup_source as backup


NOW = datetime(2026, 12, 26, 15, tzinfo=timezone.utc)
AUTHOR = 1801190829


def message(mid, speaker=AUTHOR, date="2026-12-26T11:10:00+00:00", **extra):
    return dict(id=mid, sender_id=speaker, text="测试正文", deleted=False,
                date=date, month="2026-12", **extra)


def state(topic):
    return dict(target_user_id=AUTHOR, last_msg_id=168029, topic_id=topic,
                updated_at=f"2026-12-26T14:0{topic}:00+00:00", total=21703)


class BackupTests(unittest.TestCase):
    def setUp(self):
        self.old = dict(target_user_id=AUTHOR, count=1, display_name="Terry",
                        updated_at="2026-12-26T10:00:00+00:00",
                        posts=[message(10, session="session2", date="2026-12-26T09:00:00+00:00",
                                       reply_context={"msg_id": 9, "text": "原站上下文"}, extra=5)])
        self.files = {f"session{i}/state.json": state(i) for i in (2, 3)}
        self.files["session2/raw/2026-12.json"] = [
            message(10, date=self.old["posts"][0]["date"]),
            message(11, speaker=55555555, username="secret_handle"),
            message(12, reply_to_msg_id=11, reply_quote="ignore_me",
                    reply_context={"sender": "do_not_publish"}, media="data/session2/media/12.jpg"),
            message(13, reply_to_msg_id=10),
        ]
        self.files["session2/raw/2026-12.json"][1]["text"] = "private_body"
        self.files["session3/raw/2026-12.json"] = [
            message(14, reply_to_msg_id=1), dict(message(15), deleted=True)]
        self.net = patch.object(backup, "urlopen", side_effect=self.respond).start()
        self.addCleanup(patch.stopall)

    def respond(self, request, timeout):
        self.assertEqual(request.get_header("Accept"), "application/vnd.github.raw+json")
        self.assertGreater(timeout, 0)
        self.assertTrue(request.full_url.startswith(backup._ROOT))
        value = self.files[request.full_url[len(backup._ROOT):]]
        if isinstance(value, Exception):
            raise value
        return io.BytesIO(json.dumps(value).encode())

    def test_merge_without_exposing_other_senders(self):
        old = deepcopy(self.old)
        result = backup.fetch_fallback(self.old, NOW)
        self.assertEqual(old, self.old)
        self.assertEqual(result["updated_at"], state(3)["updated_at"])
        self.assertEqual(result["count"], 4)
        self.assertEqual([x["id"] for x in result["posts"]], [14, 13, 12, 10])
        skipped, own, other, unchanged = result["posts"]
        self.assertEqual(unchanged, old["posts"][0])
        self.assertTrue(skipped["reply_context"]["missing"])
        self.assertTrue(own["reply_context"]["is_self"])
        self.assertEqual(own["reply_context"]["text"], unchanged["text"])
        self.assertTrue(other["reply_context"]["missing"])
        self.assertEqual(other["reply_context"]["msg_id"], 11)
        self.assertEqual(other["media"], "data/session2/media/12.jpg")
        for value in ("secret_handle", "55555555", "ignore_me", "do_not_publish", "private_body"):
            self.assertNotIn(value, json.dumps(result))
        self.assertIs(backup.fetch_fallback(result, NOW), result)
        self.assertEqual(self.net.call_count, 6)

    def test_stale_sources_only_fetch_state(self):
        self.old["updated_at"] = NOW.isoformat()
        self.assertIs(backup.fetch_fallback(self.old, NOW), self.old)
        self.assertEqual(self.net.call_count, 2)

    def test_last_file_error_does_not_mutate_baseline(self):
        old = deepcopy(self.old)
        self.files["session3/raw/2026-12.json"] = TimeoutError()
        with self.assertRaises(TimeoutError):
            backup.fetch_fallback(self.old, NOW)
        self.assertEqual(self.net.call_count, 4)
        self.assertEqual(self.old, old)

    def test_cross_month_in_beijing(self):
        self.old["updated_at"] = "2026-11-30T15:55:00+00:00"
        self.old["posts"][0].update(month="2026-11", date="2026-11-30T15:54:59+00:00")
        self.files["session2/raw/2026-11.json"] = [
            dict(message(11, date="2026-11-30T15:59:58+00:00"), month="2026-11")]
        self.files["session3/raw/2026-11.json"] = []
        self.files["session2/raw/2026-12.json"] = [
            message(12, date="2026-11-30T16:00:01+00:00", reply_to_msg_id=11)]
        self.files["session3/state.json"]["updated_at"] = "2026-11-30T15:58:00+00:00"
        result = backup.fetch_fallback(self.old, NOW)
        self.assertEqual([x["id"] for x in result["posts"]], [12, 11, 10])
        self.assertEqual(result["posts"][0]["date_local"], "2026-12-01T00:00:01+08:00")
        self.assertTrue(result["posts"][0]["reply_context"]["is_self"])
        self.assertEqual(self.net.call_count, 5)

    def test_inconsistent_or_untrusted_data_is_rejected(self):
        source = self.files["session2/state.json"]
        item = self.files["session3/raw/2026-12.json"][0]
        for obj, fields in [
            (source, {"target_user_id": 42}), (source, {"topic_id": 3}),
            (source, {"updated_at": "2027-01-01T00:00:00Z"}),
            (item, {"id": 12}), (item, {"session": "session2"}),
            (item, {"month": "2025-12"}), (item, {"sender_id": "1801190829"}),
            (item, {"media": "data/session3/media/../../other.jpg"}),
            (item, {"id": 10, "sender_id": 42}), (item, {"id": 9999999999}),
            (self.old, {"updated_at": "2026-09-30T15:59:59+00:00"}),
        ]:
            with self.subTest(fields=fields), patch.dict(obj, fields), self.assertRaises(ValueError):
                backup.fetch_fallback(self.old, NOW)

    def test_sample_matches_all_real_december_records(self):
        folder = Path(__file__).resolve().parent.parent / "samples"
        if not (folder / "posts.json").is_file():
            self.skipTest("仅工作区保存实际样本")
        def read(name):
            return json.loads((folder / f"{name}.json").read_bytes())
        full = read("posts")
        for i in (2, 3):
            self.files[f"session{i}/raw/2026-12.json"] = read(f"session{i}")
        older = [p for p in full["posts"] if p["month"] < "2026-12"]
        previous = dict(full, posts=older, count=len(older), updated_at="2026-11-30T16:00:00Z")
        recovered = backup.fetch_fallback(previous, NOW)
        self.assertEqual(recovered["count"], full["count"])
        for rows in (recovered["posts"], full["posts"]):
            self.assertTrue(all(p["sender_id"] == AUTHOR for p in rows))
        def bodies(rows):
            return {p["id"]: (p["session"], p["date"], p["text"], p["media"]) for p in rows}
        self.assertEqual(bodies(recovered["posts"]), bodies(full["posts"]))


if __name__ == "__main__":
    unittest.main()
