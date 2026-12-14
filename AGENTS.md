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
status: 运营中（v0.4.0 + S0'–S6 + S5 远程；正也实例 783 卡全量过审；本地完成来源复审、待复审局部隔离、多实例品牌与三角色可用性改造，146 测试及双真实实例隔离复验通过，未部署）
next: 核对线上 kb.zuochuan.vip nginx 的 /tasks/ 反代路由与本机 ~/.local/bin/knowledger/pull_remote.sh 差异，确认后部署升级并跑三角色计时试点（docs/HANDOVER.md）；原待办：线上管理端 https://kb.zuochuan.vip/admin/（可签发/撤销 token + 一键复制 MCP 安装文本；admin token 在 ~/.pi/agent/knowledger-admin.token）→ 待办：Mac 本机 DNS 负缓存需 flush（kb.zuochuan.vip 解析不到）→ 给同事发只读 token（一人一枚）→ 可选：管理端加 IP 白名单 → PyPI 发布 → 清 2 张垃圾 staging 卡 → 实例根目录 snapshot/ 旧格式遗留 → 外围卡 reviewer 字段仍是「待补」；细节 docs/align-pipeline-design-v2.md 与 docs/HANDOVER.md（本地，不入仓）
updated: 2026-12-14
