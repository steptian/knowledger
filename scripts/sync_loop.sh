#!/bin/bash
# 常驻回流循环：每 60 秒把服务器上的远程改动拉回本地仓并推 codeup。
# 为什么不用 launchd：macOS 的隐私保护会拦掉 launchd 起的进程访问「文稿」目录
# （Operation not permitted）。从终端起的进程继承终端权限，所以用这个循环。
# 启动：nohup bash scripts/sync_loop.sh >/dev/null 2>&1 &
# 停止：pkill -f sync_loop.sh
set -uo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
while true; do
  bash "$HERE/pull_remote.sh" || true
  sleep "${KB_SYNC_INTERVAL:-60}"
done
