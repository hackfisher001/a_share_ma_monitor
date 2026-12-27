import json
from datetime import datetime, timezone, timedelta
import sqlite3
import unittest
from unittest.mock import Mock, patch
from feeds import parse_post, rss, status, events, fetch
from notify import card, message, send
from watch import init, candidates, check


ID = '2136595292728484104'
LINK = 'https://x.com/thsottiaux/status/' + ID
WHEN = '2026-12-25T22:49:48.000Z'
END = '2026-12-27T00:00:00.000Z'
TEXT = 'Mostly propagated. Second reset landing tomorrow by 4pm PST. Enjoy the holidays.'
NOW = datetime(2026, 12, 26, 14, 0, tzinfo=timezone.utc)
POST = parse_post(LINK, TEXT, WHEN, END)
ROW = dict(id=ID, text=TEXT, reset_type='regular', announced_at=WHEN, scheduled_for=END,
           source=dict(type='x_post', author='thsottiaux', url=LINK))


def feed(body, link=LINK):
    data = f"""<rss><channel><title>Tibo (@thsottiaux)</title>
        <item><guid>{link}</guid><pubDate>Fri, 25 Dec 2026 22:49:48 GMT</pubDate>
        <description><![CDATA[{body}]]></description></item></channel></rss>"""
    return [p for p in rss(data.encode()) if p]


class WatchTests(unittest.TestCase):
    def test_split_announcement_delivered_once_with_correct_deadline(self):
        now = datetime(2026, 12, 27, 4, tzinfo=timezone.utc)
        post = parse_post(
            "https://x.com/thsottiaux/status/2136995950824673692",
            "Plus reset got a bit stuck, but done now. Tomorrow there is another one "
            "to celebrate the holidays. Lands by 4pm PST.",
            "2026-12-27T01:21:52Z", "2026-12-28T00:00:00Z")
        results = {k: ([post], None) for k in ("posts", "status", "events")}
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        start = init(db, NOW)
        deliver = Mock(return_value=(True, "code-0"))
        for stamp in (now, now + timedelta(hours=1)):
            self.assertEqual(check(db, results, stamp, start, deliver), 0)
        deliver.assert_called_once()
        msg = deliver.call_args.args[0]
        self.assertEqual(msg["url"], post.url)
        self.assertEqual(msg["target_at"], "2026-12-28T08:00:00+08:00")
        self.assertIn("距原帖所说的最晚时间还有约 20 小时", json.dumps(card(msg, now), ensure_ascii=False))

    def test_authorship(self):
        self.assertEqual(feed(f'<p>Hi!</p><blockquote><p>{TEXT}</p></blockquote>')[0].text, 'Hi!')
        self.assertFalse(feed(TEXT, LINK.replace('thsottiaux', 'other')))
        self.assertFalse(feed(TEXT, LINK.replace('x.com', 'x.com.invalid')))
        self.assertFalse(feed('RT @other: ' + TEXT))
        self.assertIsNone(parse_post(LINK, TEXT, '2026-12-26T22:49:48Z'))
        self.assertIsNone(parse_post(LINK, TEXT, WHEN, ident='bad'))
        self.assertEqual(list(events(json.dumps({'events':[dict(originalUrl=LINK, quote=TEXT, publishedAt=WHEN,
            origin='openai-status', textType='relayed-quote')]}))), [])

    def test_fallback(self):
        with patch("feeds._fetch", side_effect=[([], "HTTP-500"), ([POST], None)]) as calls:
            self.assertEqual(fetch("posts"), ([POST], None))
            self.assertEqual(calls.call_args[0][1], "https://fxtwitter.com/thsottiaux/feed.xml")

    def test_no_predictions(self):
        for row in [None, {**ROW, 'source':{'type':'observed'}}, {**ROW,'source':{**ROW['source'],'author':'other'}}]:
            payload = {'data':dict(latest_reset=row, scheduled_reset=row, active_watch=ROW)}
            self.assertFalse(list(status(json.dumps(payload))))

    def test_verified_source_category_does_not_filter_keywords(self):
        row = {**ROW, 'reset_type':'banked', 'text':'Banked reset tomorrow'}
        state = {'data':dict(latest_reset=None, scheduled_reset=row)}
        relay = dict(originalUrl=LINK, quote=row['text'], publishedAt=WHEN, kind='banked',
                     origin='thsottiaux-public-relayed', textType='relayed-quote', seeded=False)
        for name, rows in [('status', list(status(json.dumps(state)))),
                           ('events', list(events(json.dumps({'events':[relay]}))))]:
            with self.subTest(name=name):
                self.assertEqual(len(list(candidates({name:(rows,None)}, POST.published,NOW))), 1)

    def test_never_mix_two_posts_or_quoted_text(self):
        from dataclasses import replace
        one = feed('<p>Reset</p><blockquote>Tomorrow 4pm PT</blockquote>')[0]
        two = replace(POST, id='2', text='Tomorrow 4pm PT')
        hits = list(candidates({'posts': ([one,two],None)},POST.published,NOW))
        self.assertEqual(len(hits), 1)
        post, msg = hits[0]
        self.assertEqual(post, one)
        self.assertEqual(msg["quote"], "Reset")
        self.assertEqual(msg["when"], "")
        self.assertNotIn("target_at", msg)

    def test_no_time_delivered_once_across_sources_and_polls(self):
        post = feed("<p>@user RESET!</p>")[0]
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        start = init(db, post.published)
        deliver = Mock(return_value=(True, "code-0"))
        feeds = {name: ([post], None) for name in ("posts", "events", "status")}
        for stamp in (NOW, NOW + timedelta(hours=1)):
            self.assertEqual(check(db, feeds, stamp, start, deliver), 0)
        deliver.assert_called_once()
        self.assertEqual(deliver.call_args.args[0]["quote"], "@user RESET!")

    def test_startup(self):
        payload = {'data':dict(latest_reset=ROW, scheduled_reset=ROW)}
        results = {'status': (list(status(json.dumps(payload))), None),
                   'posts': (feed(f'<p>{TEXT}</p>'), None), 'events': ([POST], None)}
        values = list(candidates(results, NOW, NOW))
        self.assertEqual(len(values), 1)
        p, msg = values[0]
        self.assertIn("12月27日 08:00 前", msg['when'])
        self.assertEqual(card(msg)['card']['elements'][-1]['actions'][0]['url'], LINK)
        self.assertEqual(list(candidates(results, NOW, NOW+timedelta(days=1))), [])
        self.assertEqual(list(candidates({'posts': (feed(TEXT),None)},NOW,NOW)), [])
        self.assertEqual(len(list(candidates({'posts':(feed(TEXT), None)},POST.published, NOW))),1)

    def test_dedup_and_retry_across_outage(self):
        db = sqlite3.connect(':memory:')
        start = init(db,NOW)
        deliver = Mock(side_effect=[(False,'offline'), (True,'code-0')])
        results = {'status': ([POST,POST],None), 'events': ([POST],None)}
        self.assertEqual(check(db,results,NOW,start,deliver),1)
        self.assertEqual(init(db,NOW+timedelta(hours=1)),start)
        check(db,results,NOW+timedelta(seconds=10),start,deliver)
        self.assertEqual(deliver.call_count,1)
        check(db,{'status':([], 'network')},NOW+timedelta(minutes=3),start,deliver)
        check(db,results,NOW+timedelta(minutes=6),start,deliver)
        self.assertEqual(deliver.call_count,2)
        self.assertEqual(db.execute('SELECT COUNT(*) FROM queue WHERE sent IS NOT NULL').fetchone()[0],1)
        db.close()

    def test_feishu_business_error(self):
        msg=message(POST,{'kind':'预告','when':'test'})
        with patch.dict('os.environ',{'CREDENTIALS_DIRECTORY':'unused'}), \
             patch('notify.Path.read_text',return_value='https://open.feishu.cn/open-apis/bot/v2/hook/placeholder-not-real'), \
             patch('notify.urllib.request.build_opener') as build:
            reader=build.return_value.open.return_value.__enter__.return_value.read
            reader.return_value=b'{"code":100,"StatusCode":0}'
            self.assertFalse(send(msg)[0])
            reader.return_value=b'{"code":0}'
            self.assertTrue(send(msg)[0])
            reader.return_value=b'{}'
            self.assertFalse(send(msg)[0])


if __name__=='__main__':
    unittest.main()
