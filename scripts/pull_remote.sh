#!/bin/bash
# 服务器 → 本机同步副本 → codeup。launchd 无法访问「文稿」，副本放在家目录。
# 0 成功（含无变化），1 运行失败，2 需人工处理。只在本机写状态。
set -uo pipefail
export TZ=Asia/Shanghai
KB="${KB:-$HOME/knowledger/kb-sync}"
HOST="${KB_HOST:-root@121.41.39.12}"
KEY="${KB_SSH_KEY:-$HOME/.ssh/_zuochuan.pem}"
LOG="${KB_SYNC_LOG:-/tmp/knowledger-sync.log}"

finish() {
  local code=$1 state=$2 message=$3
  printf '[%s] %s %s\n' "$(date '+%F %T')" "$state" "$message" >&2
  printf '[%s] %s %s\n' "$(date '+%F %T')" "$state" "$message" >> "$LOG" || code=1
  python3 - "$state" "$message" <<'PY' || exit 1
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile

state, message = sys.argv[1:]
path = Path("build/sync-status.json")
path.parent.mkdir(exist_ok=True)
now = datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds")
try:
    last = json.loads(path.read_text(encoding="utf-8")).get("last_success")
except FileNotFoundError:
    last = None
except (ValueError, AttributeError) as exc:
    print(f"旧回流状态不可读，无法恢复上次成功时间：{exc}", file=sys.stderr)
    last = None
with NamedTemporaryFile(mode="w", dir=path.parent, encoding="utf-8", delete=False) as f:
    json.dump(dict(state=state, message=message, checked_at=now,
                   last_success=now if state == "ok" else last), f, ensure_ascii=False)
Path(f.name).replace(path)
PY
  exit "$code"
}

cd "$KB" || { echo "同步副本不存在：$KB" >&2; exit 1; }
KB="$PWD"
# 即使旧副本没有忽略 build/，本机状态也不能影响工作区检查或进入提交。
paths=(. ':(exclude)build/sync-status.json')
changes=$(git status --porcelain -- "${paths[@]}" 2>>"$LOG") || finish 1 error "git status 失败"
[ -z "$changes" ] || finish 2 blocked "同步副本有未提交改动，先检查 git status"
git pull --rebase origin main >>"$LOG" 2>&1 || finish 2 blocked "拉取失败，检查网络与 git status，处理 rebase 冲突"
# 上一次 push 失败后工作区可能干净。不能将尚未推送的提交误报为「无变化」。
pending=$(git rev-list --count FETCH_HEAD..HEAD 2>>"$LOG") || finish 1 error "无法核对本地提交"
[ "$pending" = 0 ] || finish 2 blocked "有 $pending 个未推送提交，核对 git log 后手动推送"

rsync -e "ssh -i $KEY" -a --exclude .git --exclude build --exclude tool --exclude __pycache__ \
  --exclude '*.egg-info' "$HOST:/data/knowledger/kb/" "$KB/" >>"$LOG" 2>&1 ||
  finish 1 error "rsync 失败，检查连接和本地是否有部分改动"

changes=$(git status --porcelain -- "${paths[@]}" 2>>"$LOG") || finish 1 error "同步后 git status 失败"
if [ -n "$changes" ]; then
  git add -A -- "${paths[@]}" >>"$LOG" 2>&1 || finish 1 error "git add 失败"
  git commit -q -m "远程改动回流（knowledger MCP · $(date '+%F %T')）" >>"$LOG" 2>&1 ||
    finish 1 error "git commit 失败"
  git push origin main >>"$LOG" 2>&1 || finish 2 blocked "推送失败，检查网络、远端差异和未推送提交"
  result="已推送"
else
  result="无变化"
fi
rev=$(git rev-parse --short HEAD 2>>"$LOG") || finish 1 error "无法获取当前版本"
finish 0 ok "$result · $rev"
