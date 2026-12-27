"""每次运行抓取一次。发帖时间统一用 UTC，只有推送时展示北京时间。"""
import argparse
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sqlite3
import sys
from feeds import collect
from matcher import classify
from notify import card, message, send


def init(db, now):
    db.executescript("""
       CREATE TABLE IF NOT EXISTS info (key TEXT PRIMARY KEY, value TEXT NOT NULL);
       CREATE TABLE IF NOT EXISTS queue (
           id TEXT PRIMARY KEY, body TEXT NOT NULL, created INTEGER NOT NULL,
           sent INTEGER, retry_at INTEGER NOT NULL DEFAULT 0, failures INTEGER NOT NULL DEFAULT 0
       );
    """)
    with db:
        db.execute("INSERT OR IGNORE INTO info VALUES ('start',?)", (now.isoformat(),))
    return datetime.fromisoformat(db.execute("SELECT value FROM info WHERE key='start'").fetchone()[0])


def candidates(results, start, now):
    posts, deadlines = {}, {}
    for name in ("status", "events", "posts"):
        rows, error = results.get(name, ([], None))
        if error:
            continue
        for p in rows:
            if p.deadline:
                deadlines[p.id] = p.deadline
            # 优先订阅中的原帖正文，预告的截止时间保留为启动筛选条件。
            posts[p.id] = p
    for p in sorted(posts.values(), key=lambda x: x.published):
        if p.published > now + timedelta(minutes=3):
            continue
        end = deadlines.get(p.id)
        pending = end and now < end and p.published > now - timedelta(days=14)
        if p.published < start and not pending:
            continue
        if p.published < now - timedelta(hours=24) and not pending:
            continue
        signal = classify(p.text, p.published)
        if not signal:
            if pending:
                print(f"scheduled id={p.id} skipped=unmatched", flush=True)
            continue
        yield p, message(p, signal)


def check(db, results, now, start, deliver=send):
    ts = int(now.timestamp())
    summary = {}
    for name, (rows, err) in results.items():
        summary[name] = err or len(rows)
        if not err:
            db.execute("INSERT OR REPLACE INTO info VALUES (?,?)", ("last_ok_" + name, now.isoformat()))
    with db:
        for p, msg in candidates(results, start, now):
            db.execute("INSERT OR IGNORE INTO queue (id,body,created) VALUES (?,?,?)",
                       (p.id, json.dumps(msg, ensure_ascii=False), ts))
    sent = failed = 0
    for pid, body, failures in db.execute(
            "SELECT id,body,failures FROM queue WHERE sent IS NULL AND retry_at<=? ORDER BY created,id LIMIT 4",
            (ts,)).fetchall():
        try:
            ok, code = deliver(json.loads(body))
        except Exception as e:
            ok, code = False, type(e).__name__  # 不在日志里附带网址或请求头
        with db:
            if ok:
                db.execute("UPDATE queue SET sent=? WHERE id=?", (ts, pid))
                sent += 1
            else:
                delay = min(1800, 120 * 2**min(failures, 4))
                db.execute("UPDATE queue SET failures=failures+1,retry_at=? WHERE id=?", (ts+delay, pid))
                failed += 1
        print(f"feishu id={pid} accepted={ok} result={code}", flush=True)
    print(f"feeds={summary} sent={sent} failed={failed}", flush=True)
    return int(failed > 0 or not any(err is None for rows, err in results.values()))


def main():
    parser = argparse.ArgumentParser(description="Tibo 额度重置通知")
    parser.add_argument("--preview", action="store_true", help="仅预览启动时会发送的有效预告")
    args = parser.parse_args()
    now = datetime.now(timezone.utc)
    if args.preview:
        result = collect()
        print({key: err or len(rows) for key, (rows, err) in result.items()})
        for p, msg in candidates(result, now, now):
            print(p.id, json.dumps(card(msg), ensure_ascii=False))
        return int(all(err for rows, err in result.values()))
    db = sqlite3.connect(Path(os.environ["STATE_DIRECTORY"]) / "watch.db")
    try:
        start = init(db, now)
        return check(db, collect(), now, start)
    finally:
        db.close()


if __name__ == "__main__":
    sys.exit(main())
