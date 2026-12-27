#!/usr/bin/env bash
# 供 cron / systemd 调用：交易时段巡检一次
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

if [[ -f .venv/bin/activate ]]; then
  # shellcheck disable=SC1091
  source .venv/bin/activate
elif [[ -f venv/bin/activate ]]; then
  # shellcheck disable=SC1091
  source venv/bin/activate
fi

# Serialise cron jobs that share the same deduplication state.
if command -v flock >/dev/null 2>&1; then
  mkdir -p data
  lock=data/.monitor.lock
  # 纳指日报使用独立状态，避免同时启动的常规巡检延误报价。
  for arg in "$@"; do
    case "$arg" in
      --nasdaq-morning) lock=data/.nasdaq_morning.lock ;;
    esac
  done
  exec 9>"$lock"
  flock -w 180 9 || { echo "监控任务等待锁超时" >&2; exit 1; }
fi
export PYTHONUNBUFFERED=1
exec python -m src.main "$@"
