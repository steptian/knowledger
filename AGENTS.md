# knowledger

> 🤖 Agent 规则：收工时更新下方状态区三行（status/next/updated）。规格见 ~/.agents/AGENTS-SPEC.md

what: 文档优先的团队知识库——文档进→索引卡出→人审→编译成 AI 只读快照；六道机械关；CLI + MCP 双入口，零第三方依赖
where: /Users/steptian/Documents/iLike/Python/feilian/knowledger
agents: pi
domain: asset
related: 数据实例仓（本地，不入公开仓）
env: local
links: 
wiki: 

## 状态区
status: 运营中（v0.4.0 + S0'–S6 + S5 远程；2026-12-14 已首次线上部署待复审局部隔离版：codeup/GitHub 0e0cc41、nginx /tasks/ 路由、supervisor 重启、四项验证全绿；146 测试及双真实实例隔离复验通过）
next: 三角色真人计时试点（读者 2 分钟查证 / 负责人 5 分钟复审 / 替班人独立定位同步停滞，docs/HANDOVER.md 接手顺序 3）→ 可选 bump 0.5.0 → 原待办：给同事发只读 token（一人一枚，https://kb.zuochuan.vip/admin/）→ Mac 本机 DNS 负缓存需 flush（kb.zuochuan.vip 解析不到）→ 可选：管理端加 IP 白名单 → PyPI 发布 → 清 2 张垃圾 staging 卡 → 实例根目录 snapshot/ 旧格式遗留 → 外围卡 reviewer 字段仍是「待补」；细节 docs/align-pipeline-design-v2.md 与 docs/HANDOVER.md（本地，不入仓）
updated: 2026-12-14
