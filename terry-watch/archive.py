"""更新本地 Terry 时间线，初始数据只归档，新发言逐条进入持久发送队列。"""
from __future__ import annotations
import argparse
from contextlib import closing
from datetime import datetime, timedelta, timezone
import fcntl
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

from feishu import send
from signals import analyse

AUTHOR = 1801190829
URL = "https://terry.ronyu.me/data/posts.json"
SOURCE_ALIAS = "https://oxkrypton.github.io/OnlyTerry/data/posts.json"
BJ = ZoneInfo("Asia/Shanghai")
TOPICS = {"session2", "session3"}


def timestamp(s):
    dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    if dt.utcoffset() is None:
        raise ValueError("时间缺少时区")
    return dt.astimezone(timezone.utc)


def canonical(raw, now):
    """只接收已核实的作者和频道，不展示群友账号。"""
    if raw["target_user_id"] != AUTHOR or not isinstance(raw["posts"], list):
        raise ValueError("作者不匹配")
    if not raw["posts"] or len(raw["posts"]) != raw["count"]:
        raise ValueError("归档不完整")
    updated = timestamp(raw["updated_at"])
    if updated > now + timedelta(minutes=10):
        raise ValueError("归档时间异常")
    rows = {}
    for p in raw["posts"]:
        ident = p["id"]
        if type(ident) is not int or ident <= 0 or p["session"] not in TOPICS:
            raise ValueError("无效的消息编号或话题")
        if p.get("sender_id") != AUTHOR or p.get("deleted"):
            continue
        posted = timestamp(p["date"])
        if posted > now + timedelta(minutes=10) or ident in rows:
            raise ValueError("时间异常或重复消息")
        body = p.get("text") or ""
        if not isinstance(body, str) or len(body) > 24000:
            raise ValueError("无效的正文")
        media = f"data/{p['session']}/media/{ident}.jpg"
        row = {"id": ident, "date": posted.isoformat(), "session": p["session"],
               "date_local": posted.astimezone(BJ).isoformat(), "text": body,
               "media": media if p.get("media") == media else None,
               "media_type": p.get("media_type") if p.get("media_type") in ("photo","video","document") else None}
        ctx = p.get("reply_context")
        if isinstance(ctx, dict):
            fields = {"msg_id": int, "text": str, "quote": str,
                      "missing": bool, "media_type": str, "is_self": bool}
            row["reply_context"] = {k: ctx[k] for k, attr in fields.items()
                                    if type(ctx.get(k)) is attr}
        row.update(analyse(body))
        rows[ident] = row
    if not rows:
        raise ValueError("没有有效记录")
    return sorted(rows.values(), key=lambda p: (p["date"],p["id"]), reverse=True)


def from_site(url, etag):
    headers = {"User-Agent": "TerryArchive/1.0", "Accept": "application/json"}
    if etag:
        headers["If-None-Match"] = etag
    try:
        with urlopen(Request(url,headers=headers), timeout=12) as f:
            data = f.read(15_000_001)
            if len(data) > 15_000_000:
                raise ValueError("归档超过上限")
            return json.loads(data), f.headers.get("ETag", "")
    except HTTPError as exc:
        if exc.code == 304 and etag:
            return None, etag
        raise


def get(db, key, default=""):
    row = db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return row[0] if row else default


def put(db, key, value):
    db.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (key, str(value)))


def setup(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS entries (id INTEGER PRIMARY KEY, published TEXT, body TEXT NOT NULL,
           state TEXT NOT NULL CHECK(state IN ('baseline','queued','sent','discarded')),
           failures INTEGER NOT NULL DEFAULT 0, retry_at INTEGER NOT NULL DEFAULT 0,
           sent_at TEXT, visible INTEGER NOT NULL DEFAULT 1);
    """)


def store(db, raw, now, etag="", source="OnlyTerry"):
    previous = get(db,"updated")
    if previous and timestamp(raw["updated_at"]) < timestamp(previous):
        raise ValueError("上游返回旧版")
    rows = canonical(raw, now)
    total = db.execute("SELECT count(*) FROM entries WHERE visible=1").fetchone()[0]
    if total and len(rows) < total * .85:
        raise ValueError("归档异常缩小")
    # 首次启动先建立基线。旧帖补录、修改或重新出现都不触发重复推送。
    baseline = int(get(db, "baseline", "0"))
    if not previous:
        baseline = max(p["id"] for p in rows)
    with db:
        put(db,"baseline",baseline)
        put(db,"updated",raw["updated_at"])
        put(db,"source",source)
        put(db,"etag",etag)
        db.execute("UPDATE entries SET visible=0")
        for row in rows:
            status = "queued" if row["id"] > baseline else "baseline"
            db.execute("""INSERT INTO entries(id,published,body,state) VALUES (?,?,?,?)
                          ON CONFLICT(id) DO UPDATE SET body=excluded.body, visible=1""",
                       (row["id"],row["date"],json.dumps(row,ensure_ascii=False),status))
        db.execute("UPDATE entries SET state='discarded' WHERE visible=0 AND state='queued'")
    print(f"source={source} total={len(rows)} updated={raw['updated_at']} baseline={baseline}",flush=True)


def visible(db):
    return [json.loads(row[0]) for row in db.execute(
        "SELECT body FROM entries WHERE visible=1 ORDER BY published DESC,id DESC")]


def previous_archive(db):
    rows = visible(db)
    for row in rows:
        row.update(sender_id=AUTHOR,month=row["date_local"][:7],deleted=False)
    return dict(display_name="Terry",target_user_id=AUTHOR,updated_at=get(db,"updated"),
                count=len(rows),posts=rows)


def refresh(db, now):
    ok = False
    for url in (URL, SOURCE_ALIAS):
        try:
            raw, tag = from_site(url, get(db,"etag"))
            if raw is not None:
                store(db, raw, now, tag)
            ok = True
            break
        except Exception as e:
            print("archive fetch:", type(e).__name__,flush=True)
    # 备用归档按状态更新时间取增量，避免在无消息的时段反复读取月文件。
    old = get(db,"updated")
    due = now.timestamp() >= float(get(db,"fallback_after","0"))
    if old and (not ok or now-timestamp(old) > timedelta(minutes=75)) and due:
        from backup_source import fetch_fallback
        with db:
            put(db, "fallback_after", int(now.timestamp()) + 600)
        try:
            raw = fetch_fallback(previous_archive(db), now)
            if timestamp(raw["updated_at"]) > timestamp(old):
                store(db,raw,now,source="OnlyTerry · GitHub")
            ok = True
        except Exception as e:
            print("backup fetch:",type(e).__name__,flush=True)
    if ok:
        with db:
            put(db,"checked",now.isoformat())
    return ok


def export(db, path):
    if not get(db,"updated"):
        return
    rows = visible(db)
    obj = {"updated_at":get(db,"updated"),"checked_at":get(db,"checked"),
           "count":len(rows),"posts":rows}
    path = Path(path)
    with tempfile.NamedTemporaryFile(mode="w",encoding="utf-8",dir=path.parent,delete=False) as f:
        json.dump(obj,f,ensure_ascii=False,separators=(",",":"))
        f.flush()
        os.fchmod(f.fileno(),0o644)
    os.replace(f.name,path)


def flush(db, base, deliver=send, pause=time.sleep, clock=lambda:datetime.now(timezone.utc)):
    todo = db.execute("""SELECT id,body,failures,retry_at FROM entries
        WHERE state='queued' AND visible=1
        ORDER BY published,id LIMIT 40""").fetchall()
    failed = False
    sent = 0
    for i,(pid,body,attempt,retry_at) in enumerate(todo):
        if retry_at > clock().timestamp():
            break
        if i:
            pause(1.1)
        try:
            accepted,code = deliver([json.loads(body)],base)
        except Exception as e:
            accepted, code = False, type(e).__name__
        now = clock()
        with db:
            if accepted:
                db.execute("UPDATE entries SET state='sent',sent_at=? WHERE id=?", (now.isoformat(),pid))
                sent += 1
            else:
                failed = True
                delay = min(1800,60 * 2 ** min(attempt,5))
                db.execute("UPDATE entries SET retry_at=?,failures=failures+1 WHERE id=?",
                           (int(now.timestamp())+delay,pid))
        print(f"feishu id={pid} accepted={accepted} result={code}",flush=True)
        if not accepted:
            break
    queued = db.execute("SELECT count(*) FROM entries WHERE state='queued'").fetchone()[0]
    print(f"sent={sent} queued={queued}",flush=True)
    return not failed


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--seed",type=Path,help="首次部署仅建立历史基线，不发送消息")
    opts = p.parse_args()
    folder = Path(os.environ["STATE_DIRECTORY"])
    target = Path(os.environ["ARCHIVE_PATH"])
    with (folder/"sync.lock").open("a") as lock, closing(sqlite3.connect(folder/"archive.db")) as db:
        fcntl.flock(lock,fcntl.LOCK_EX)
        setup(db)
        now = datetime.now(timezone.utc)
        if opts.seed:
            if get(db,"updated"):
                raise SystemExit("已有归档，禁止重复初始化")
            store(db,json.loads(opts.seed.read_bytes()),now)
            with db:
                put(db,"checked",now.isoformat())
            export(db,target)
            return 0
        fresh = refresh(db,now)
        export(db,target)
        delivered = flush(db,os.environ["BASE_URL"])
        return int(not (fresh and delivered))


if __name__ == "__main__":
    sys.exit(main())
