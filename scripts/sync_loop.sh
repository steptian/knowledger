#!/bin/bash
# 手动跑的回流循环（每 60 秒）。
# 日常不需要它：macOS 已用 launchd agent（com.knowledger.sync）自动跑
# ~/Library/LaunchAgents/com.knowledger.sync.plist → ~/.local/bin/knowledger/pull_remote.sh
# 什么时候才需要这个：launchd 被系统禁用、或你想临时提高频率。
# 启动：nohup bash scripts/sync_loop.sh >/dev/null 2>&1 &   停止：pkill -f sync_loop.sh
set -uo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
while true; do
  bash ~/.local/bin/knowledger/pull_remote.sh || true
  sleep "${KB_SYNC_INTERVAL:-60}"
done
