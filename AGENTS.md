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
status: 运营中（v0.4.0 + S0'–S6 + S5 远程；正也实例 783 卡全量过审；pi MCP 已接入；114 测试）
next: S5 远程端点已上线 https://kb.zuochuan.vip/mcp（佐川新机 121.41.39.12，supervisor + nginx + acme.sh，Bearer token 门禁）→ 待办：Mac 本机 DNS 负缓存需 flush（kb.zuochuan.vip 解析不到）→ PyPI 发布 → 清 2 张垃圾 staging 卡 → 实例根目录 snapshot/ 旧格式遗留 → 外围卡 reviewer 字段仍是「待补」；细节 docs/align-pipeline-design-v2.md 与 docs/HANDOVER.md（本地，不入仓）
updated: 2026-12-06
