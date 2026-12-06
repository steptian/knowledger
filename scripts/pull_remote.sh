#!/bin/bash
# 远程改动回流：服务器 → 本机同步副本 → codeup。
# 落脚点在 ~/knowledger/kb-sync（不在「文稿」目录里）——
# macOS 的隐私保护会拒绝 launchd 起的进程访问 ~/Documents，放家里才跑得起来。
# 语义：自动攒批；本地有未提交改动或 push 冲突 → 停下等人，不硬来。
set -uo pipefail

KB="${KB:-$HOME/knowledger/kb-sync}"   # 同步副本（不在「文稿」目录里，launchd 才跑得动）
HOST="${KB_HOST:-root@121.41.39.12}"
KEY="${KB_SSH_KEY:-$HOME/.ssh/_zuochuan.pem}"
LOG="${KB_SYNC_LOG:-/tmp/knowledger-sync.log}"
RSYNC=(rsync -e "ssh -i $KEY")

log() { printf '[%s] %s\n' "$(date '+%F %T')" "$*" >> "$LOG"; }

cd "$KB" || { log "✗ 同步副本不存在：$KB"; exit 1; }

# 1) 本地有未提交改动 → 停（等人处理）
if [ -n "$(git status --porcelain)" ]; then
  log "✗ 同步副本有未提交改动，跳过回流（先处理）"
  exit 0
fi

# 2) 先跟远端对齐（别人推了东西就 rebase；冲突 → 停下等人）
if ! git pull --rebase origin main >>"$LOG" 2>&1; then
  log "✗ git pull --rebase 失败（远端有冲突？）——停下等人处理：cd $KB && git status"
  exit 0
fi

# 3) 拉服务器上的改动（只拉内容，不碰 .git / build / tool 副本）
"${RSYNC[@]}" -a --exclude .git --exclude build --exclude tool --exclude __pycache__ \
  --exclude '*.egg-info' "$HOST:/data/knowledger/kb/" "$KB/" >>"$LOG" 2>&1 || {
  log "✗ rsync 失败（服务器连不上？）"; exit 1; }

# 4) 有变化 → commit
[ -z "$(git status --porcelain)" ] && exit 0
git add -A || { log "✗ git add 失败"; exit 1; }
git commit -q -m "远程改动回流（knowledger MCP · $(date '+%F %T')）" || { log "✗ commit 失败"; exit 1; }

# 5) 推 codeup；冲突 → 停下等人
if git push origin main >>"$LOG" 2>&1; then
  log "✓ 已推 codeup：$(git rev-parse --short HEAD)"
else
  log "✗ push 失败（远端有新提交？）——停下等人处理：cd $KB && git pull --rebase origin main && git push origin main"
fi
