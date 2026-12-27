"""Keep backups, alert only when an incident opens or recovers."""

from __future__ import annotations

import shutil
from datetime import date, datetime, timedelta
from pathlib import Path

from src.state import AlertState
from src.market_days import beijing_now, read_snapshot, write_snapshot

SNAPSHOT_KEEP_DAYS = 30
STALE_SCAN_HOURS = 24
# A stray fetch failure is normal noise. Only escalate when a scan was mostly
# blind, otherwise the heartbeat becomes the alert fatigue it exists to prevent.
ERROR_RATIO_ALARM = 0.3


def snapshot_state(paths: list[Path], backup_root: Path, *, keep_days: int = SNAPSHOT_KEEP_DAYS) -> list[Path]:
    """Copy today's state files aside and prune old days."""
    target = backup_root / date.today().isoformat()
    target.mkdir(parents=True, exist_ok=True)
    copied: list[Path] = []
    for path in paths:
        if not path.exists():
            continue
        dest = target / path.name
        shutil.copy2(path, dest)
        copied.append(dest)

    cutoff = date.today() - timedelta(days=max(1, keep_days))
    for child in backup_root.iterdir() if backup_root.exists() else []:
        if not child.is_dir():
            continue
        try:
            if date.fromisoformat(child.name) < cutoff:
                shutil.rmtree(child, ignore_errors=True)
        except ValueError:
            continue
    return copied


def heartbeat_markdown(
    state: AlertState,
    *,
    pending_count: int,
    now: datetime | None = None,
    stale_hours: int = STALE_SCAN_HOURS,
) -> tuple[str, bool]:
    """Daily liveness note. Returns (markdown, healthy)."""
    now = now or datetime.now()
    health = state.scan_health()
    raw_at = health.get("last_scan_at")
    last_at: datetime | None = None
    if raw_at:
        try:
            last_at = datetime.fromisoformat(str(raw_at))
        except ValueError:
            last_at = None

    if last_at is None:
        return (
            "**⚠️ 巡检心跳异常**\n从未记录过成功巡检，请检查服务器 cron 与 .env。",
            False,
        )

    age_h = (now - last_at).total_seconds() / 3600.0
    errors = int(health.get("errors") or 0)
    checked = int(health.get("checked") or 0)
    mostly_blind = errors > 0 and (checked <= 0 or errors / checked >= ERROR_RATIO_ALARM)
    # Last Saturday scan runs at 03:30. Next scan is Monday morning.
    if now.weekday() == 6 and last_at.date() == now.date() - timedelta(days=1):
        stale_hours += 24
    healthy = age_h <= stale_hours and not mostly_blind

    if age_h > stale_hours:
        head = f"**⚠️ 巡检已停摆 {age_h:.0f} 小时**"
    elif mostly_blind:
        head = f"**⚠️ 巡检大面积失败：{errors}/{checked} 只**"
    elif errors:
        head = f"**✅ 巡检正常**（{errors} 只偶发失败，可忽略）"
    else:
        head = "**✅ 巡检正常**"

    return (
        f"{head}\n"
        f"最近一次：{last_at:%Y-%m-%d %H:%M}（{age_h:.1f} 小时前）\n"
        f"覆盖 {checked} 只，失败 {errors} 只，当次提醒 {int(health.get('alerts') or 0)} 条\n"
        f"待确认动作 {pending_count} 条",
        healthy,
    )


def notify_transition(data_dir: Path, key: str, label: str, *, healthy: bool, detail: str,
                      send, threshold: int = 1, dry_run: bool = False) -> bool:
    """Send one incident and one recovery. Retry any unacknowledged transition."""
    if dry_run:
        return False
    path = data_dir / ("health_" + key + ".json")
    old = read_snapshot(path)
    count = 0 if healthy else int(old.get("failures", 0)) + 1
    open_alert = old.get("notified", False)
    new = {"checked_at": beijing_now().isoformat(timespec="seconds"), "failures": count,
           "detail": detail, "notified": open_alert}
    write_snapshot(path, new)
    if (healthy and open_alert) or (not healthy and count >= threshold and not open_alert):
        title = label + ("已恢复" if healthy else "异常")
        prefix = "" if healthy or threshold == 1 else f"连续 {count} 次检查未通过。\n"
        send(title=title, markdown=prefix + detail, prefer_images=False)
        new["notified"] = not healthy
        write_snapshot(path, new)
        return True
    return False
