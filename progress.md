# knowledger 开发进度

## 2026-12-14 · 本地与真实实例隔离复验通过，尚未发布

- 来源复审保留 Doc 卡号，负责人可在 `/tasks/` 查看候选增删摘要并对照正文，确认后按卡片实际状态给出恢复提示并重建。离线候选裁决按指纹和基线合并，支持撤销和冲突提示。
- **待复审知识局部隔离落地**：源文/旁车变更或历史缺指纹卡仅隔离受影响卡片（退出 `/search/`、`/tree`、`/map/` 与离线快照及邻居边行，卡片详情返回 409 并指引负责人），其余未变卡照常服务；原件缺失、门禁失败或快照篡改仍阻断整库。
- 页面支持多实例品牌名（去硬编码），`/map/` 卡片抽屉补齐发布时间、来源复核与一键复制纠错信息，`/tasks/` 支持三态发布展示与回流脚本停滞时长提示。
- **2026-12-14 14:32 已完成首次线上部署**：push codeup + GitHub（`0e0cc41`）→ `scripts/deploy_remote.sh`（工具+实例 rsync、pip 重装、服务器 check/build 783 卡 0 阻断发布、supervisor 重启）→ nginx 补 `/tasks/` location（nginx -t 后 reload）→ 验证全绿：`/health` ok、`/tasks/` 200（API 登录正常、待复核 0）、`/search/` 命中 F-485、`/map/` 品牌名「销讯通统一知识库」、`/mcp` initialize 成功；`published_at=2026-12-14T14:32:58+08:00`、`excluded_pending=[]`。本机 `~/.local/bin/knowledger/` 两脚本已同步仓库新版并经 launchd 实跑验证。真人三角色计时试点尚未开始。
