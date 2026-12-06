#!/bin/bash
# 把服务器上的远程改动回流到 Mac 本地仓并推上 codeup。
# 方向：服务器 /data/knowledger/kb → 本地 kbase-s2p（codeup 的 feilian/feilian/kbase.git 是线上真源）
# 语义：自动攒批；本地有未提交改动或 push 冲突 → 停下等人，不硬来。
set -uo pipefail

KB="${KB:-/Users/steptian/Documents/企业数字化/正也/会议/统一知识库落地清单/kbase-s2p}"
HOST="${KB_HOST:-root@121.41.39.12}"
KEY="${KB_SSH_KEY:-$HOME/.ssh/_zuochuan.pem}"
LOG="${KB_SYNC_LOG:-/tmp/knowledger-sync.log}"
RSYNC=(rsync -e "ssh -i $KEY")

log() { printf '[%s] %s\n' "$(date '+%F %T')" "$*" >> "$LOG"; }

cd "$KB" || { log "✗ 本地仓不存在：$KB"; exit 1; }

# 1) 本地有未提交改动 → 停（等人处理）
if [ -n "$(git status --porcelain)" ]; then
  log "✗ 本地有未提交改动，跳过回流（先 commit 或 stash）"
  exit 0
fi

# 2) 拉服务器上的改动（只拉内容，不碰 .git / build / tool 副本）
"${RSYNC[@]}" -a --exclude .git --exclude build --exclude tool --exclude __pycache__ \
  --exclude '*.egg-info' "$HOST:/data/knowledger/kb/" "$KB/" >>"$LOG" 2>&1 || {
  log "✗ rsync 失败（服务器连不上？）"; exit 1; }

# 3) 有没有变化 → commit
if [ -z "$(git status --porcelain)" ]; then
  exit 0
fi
git add -A || { log "✗ git add 失败"; exit 1; }
git commit -q -m "远程改动回流（knowledger MCP · $(date '+%F %T')）" || { log "✗ commit 失败"; exit 1; }

# 4) 推 codeup；冲突 → 停下等人
if git push origin main >>"$LOG" 2>&1; then
  log "✓ 已推 codeup：$(git rev-parse --short HEAD)"
else
  log "✗ push 失败（远端有新提交？）——停下等人处理：git pull --rebase origin main && git push origin main"
fi
