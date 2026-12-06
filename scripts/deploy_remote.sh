#!/bin/bash
# 同步正也知识库 + knowledger 到佐川服务器并重启远程 MCP 服务。
# 用法：scripts/deploy_remote.sh          （默认同步实例仓 + 本仓）
#      KB=/path/to/kbase-s2p scripts/deploy_remote.sh
set -euo pipefail

HOST="${KB_HOST:-root@121.41.39.12}"
KEY="${KB_SSH_KEY:-$HOME/.ssh/_zuochuan.pem}"
KB="${KB:-/Users/steptian/Documents/企业数字化/正也/会议/统一知识库落地清单/kbase-s2p}"
TOOL="$(cd "$(dirname "$0")/.." && pwd)"
SSH="ssh -i $KEY"
RSYNC=(rsync -e "ssh -i $KEY")

echo "▸ 工具仓 → /data/knowledger/tool"
"${RSYNC[@]}" -a --delete --exclude .git --exclude __pycache__ --exclude .pytest_cache --exclude .pi \
  --exclude TASKS.json --exclude TASKS.md --exclude '*.egg-info' --exclude .DS_Store \
  --exclude .mypy_cache --exclude .ruff_cache --exclude design-demos --exclude build \
  --exclude 'docs/HANDOVER.md' --exclude 'docs/align-pipeline-design.md' \
  "$TOOL/" "$HOST:/data/knowledger/tool/"

echo "▸ 知识库实例 → /data/knowledger/kb"
"${RSYNC[@]}" -a --exclude .git --exclude build --exclude tool --exclude __pycache__ \
  "$KB/" "$HOST:/data/knowledger/kb/"

echo "▸ 服务器端：装包 + 重编译 + 重启"
$SSH $HOST 'set -e
  /data/knowledger/venv/bin/pip -q install --force-reinstall --no-deps /data/knowledger/tool
  cd /data/knowledger/kb
  /data/knowledger/venv/bin/knowledger check | tail -1
  /data/knowledger/venv/bin/knowledger build | tail -1
  supervisorctl restart knowledger-mcp
  sleep 3
  supervisorctl status knowledger-mcp'

echo "✓ 完成：https://kb.zuochuan.vip/mcp"
