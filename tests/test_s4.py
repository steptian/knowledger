"""S4' 验收测试（docs/align-pipeline-design-v2.md §2 两条信任边界 + §4 S4'；设计依据 /tmp/knowledger-review2-glm54.md §2 Q5）。

验收点编号对应任务书 ①–④：
① recall --id 精确反查（卡 + 定义 + 层级路径 + 一跳邻居边）
② SNAPSHOT 重做：索引 + 按一级系统分片，draft 不进，build 输出排除数
③ 先判门禁再写快照：不过关不写新快照、旧快照被删、MCP 不返回 snapshot 路径
④ 素材区 raw/material/ 不进台账分母
"""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import pytest

from knowledger import compile as C
from knowledger import fm

from test_cli import run
from test_s1 import _row, make_xlsx

# 实例 yaml 要有这两个 core 类型 + market 块要有 owner（外围卡要能被 Rita 审边）
CORE_TYPES = ("  BigFeature: { block: product, core: true, required: [name, owner, status, sources, version] }\n"
              "  SubFeature: { block: product, core: true, required: [name, owner, status, sources, version] }\n\n")
MARKET_OWNED = "  marketing: { owners: [Rita], hints: [文章, 关键字, 案例], default_type: Article }"
RELATIONS = "relations: [contains, applies_to, verified_by, covers, cites, supersedes]"


@pytest.fixture()
def kb(tmp_path: Path) -> Path:
    root = tmp_path / "kb"
    r = run("init", str(root), "--name", "t", cwd=tmp_path)
    assert r.returncode == 0, r.stderr
    y = root / "knowledger.yaml"
    t = y.read_text(encoding="utf-8").replace("# 关系名白名单", CORE_TYPES + "# 关系名白名单")
    t = t.replace("  marketing: { owners: null, hints: [文章, 关键字, 案例], default_type: Article }", MARKET_OWNED)
    t = t.replace("relations: [contains, applies_to, verified_by, cites, supersedes]", RELATIONS)
    y.write_text(t, encoding="utf-8")
    return root


# 3 行核心表：根 100（哨兵父）→ 200 → 300；300 的定义含「绑定次数」——名字接不住、定义接得住
CORE_ROWS = [
    _row("100", "0", "1", "系统A", ov="系统A概述"),
    _row("200", "100", "2", "模块B", ov="模块B概述"),
    _row("300", "200", "3", "功能C", ov="绑定次数配置的概述。"),
]


def _peripheral(kb: Path, cid: str, name: str, status: str, other: str) -> Path:
    """外围 Article 卡：covers 边指向核心卡（先待审，由 approve 签）。"""
    p = kb / "blocks" / "marketing" / "article" / f"{cid}.md"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(
        "---\n"
        f"id: {cid}\ntype: Article\ntitle: {name}\nname: {name}\nowner: Rita\nblock: marketing\nstatus: {status}\n"
        "reviewer: Rita\nvalid_from: 2026-01-01\nsources:\n  - doc: 手工\n    version: 1\n"
        "relates_to:\n  - rel: covers\n    to: " + other + "\n---\n\n"
        f"## 定义\n{name}的定义。\n", encoding="utf-8")
    return p


@pytest.fixture()
def kbb(kb: Path, tmp_path: Path) -> Path:
    """init + 核心类型 + 导入小核心表 + 批量背书 + 1 draft 外围卡 + 1 active 外围卡（边已审）→ build 全绿。"""
    x = make_xlsx(tmp_path / "S2P功能点数据导出_20261124-测试.xlsx", CORE_ROWS)
    r = run("import-table", str(x), "--block", "product", "--owner", "张三", cwd=kb)
    assert r.returncode == 0, r.stdout + r.stderr
    r = run("approve", "--block", "product", "--all", "--by", "张三", "--xlsx", str(x), cwd=kb)
    assert r.returncode == 0, r.stdout + r.stderr
    _peripheral(kb, "P-DRAFT", "草稿外围", "draft", "F-100")
    _peripheral(kb, "P-ACTIVE", "在册外围", "active", "F-200")
    r = run("approve", "P-DRAFT", "covers", "F-100", "ok", "--by", "Rita", cwd=kb)
    assert r.returncode == 0, r.stdout + r.stderr
    r = run("approve", "P-ACTIVE", "covers", "F-200", "ok", "--by", "Rita", cwd=kb)
    assert r.returncode == 0, r.stdout + r.stderr
    r = run("build", cwd=kb)
    assert r.returncode == 0, r.stdout + r.stderr
    return kb


# ---------- extract / recall 打分 ----------

def test_extract_carries_definition_and_valid_from(kbb: Path):
    """S4'：实体带 definition（## 定义 全文，不截）与 valid_from；deprecated 计数进 meta。"""
    onto = json.loads((kbb / "build" / "ontology.json").read_text(encoding="utf-8"))
    by_id = {e["id"]: e for e in onto["entities"]}
    assert by_id["F-300"]["definition"] == "绑定次数配置的概述。"
    assert by_id["F-300"]["valid_from"]  # 导入卡的 valid_from 进产物
    assert onto["meta"]["deprecated"] == 0


def test_recall_weighted_definition_cannot_outbid_name_tie():
    """加权不拼接（复审 Q5）：定义 bigram 不得挤掉名字命中的卡。
    A/B 同分时按 id 排序——拼接旧实现 B（定义含查询词）会与 A 打平并靠 id 抢走 top-1；
    现实现定义只补名字没接住的词，A 的名分恒高于 B 的定义分。"""
    base = {"type": "BigFeature", "owner": "x", "block": "product", "status": "active", "sources": [],
            "evidence": {"src": None}, "candidates": [], "glossary_hits": []}
    onto = {"meta": {"generated_at": ""}, "glossary": [], "rewrite": {}, "edges": [],
            "entities": [{"id": "F-9", "name": "系统设置", **base},
                         {"id": "F-1", "name": "审批记录", "definition": "系统设置入口。系统设置页面配置系统设置。",
                          **base}]}
    r = C.recall(onto, "系统设置")
    assert r["hits"][0]["id"] == "F-9"   # 名字命中 ×3 恒压过纯定义命中


def test_recall_definition_fills_terms_name_missed():
    """定义的正收益：名字接不住的查询词由定义接住（查询「绑定次数」找到名字不含它的卡）。"""
    base = {"type": "BigFeature", "owner": "x", "block": "product", "status": "active", "sources": [],
            "evidence": {"src": None}, "candidates": [], "glossary_hits": []}
    onto = {"meta": {"generated_at": ""}, "glossary": [], "rewrite": {}, "edges": [],
            "entities": [{"id": "F-300", "name": "功能C", "definition": "绑定次数配置的概述。", **base},
                         {"id": "F-999", "name": "无关卡", "definition": "完全无关的描述。", **base}]}
    r = C.recall(onto, "绑定次数")
    assert [h["id"] for h in r["hits"]] == ["F-300"]


def test_recall_hits_carry_definition_truncated_and_path(kbb: Path):
    """hits 带 definition（截 200 字）与 path（contains 链倒序、自己在尾）。"""
    onto = json.loads((kbb / "build" / "ontology.json").read_text(encoding="utf-8"))
    next(e for e in onto["entities"] if e["id"] == "F-300")["definition"] = "绑定次数的配置说明。" + "长" * 500
    r = C.recall(onto, "绑定次数")   # F-300 的名字接不住这个词，靠定义进 hits
    hit = next(h for h in r["hits"] if h["id"] == "F-300")
    assert len(hit["definition"]) == 200   # 截 200 字（原文 510 字）
    assert hit["path"] == "系统A / 模块B / 功能C"


def test_contains_path_handles_cycle():
    """move 可造环（A from B、B from A，复审 Q5）：向上走必须终止，不炸不 hang。"""
    onto = {"entities": [{"id": f"F-{i}", "name": f"卡{i}", "status": "active"} for i in (1, 2)],
            "edges": [{"rel": "contains", "from": "F-1", "other": "F-2", "direction": "in", "review": {}},
                      {"rel": "contains", "from": "F-2", "other": "F-1", "direction": "in", "review": {}}]}
    assert C.contains_path(onto, "F-1") == "卡1"


# ---------- ① recall --id ----------

def test_recall_by_id_returns_card_definition_path_and_one_hop_edges(kbb: Path):
    """① `recall --id F-100`：该卡 + 定义 + 一跳邻居边；CLI 与 query 二选一，都没传/都传报错。"""
    r = run("recall", "--id", "F-100", cwd=kbb)
    assert r.returncode == 0, r.stdout + r.stderr
    d = json.loads(r.stdout)
    assert [h["id"] for h in d["hits"]] == ["F-100"]
    assert d["hits"][0]["definition"] == "系统A概述"
    assert d["hits"][0]["path"] == "系统A"
    # 一跳：F-200 的 contains（指向 F-100）+ P-DRAFT 的 covers（指向 F-100）
    assert {(e["from"], e["other"], e["rel"]) for e in d["edges"]} == {("F-200", "F-100", "contains"),
                                                                       ("P-DRAFT", "F-100", "covers")}
    # 找不到：hits 空 + note 明示
    r = run("recall", "--id", "F-404", cwd=kbb)
    d = json.loads(r.stdout)
    assert d["hits"] == [] and "F-404" in d["note"]
    # 二选一：都没传 / 都传 → 报错
    assert run("recall", cwd=kbb).returncode == 1
    assert run("recall", "查询", "--id", "F-100", cwd=kbb).returncode == 1


# ---------- ② SNAPSHOT 索引 + 分片 + draft 不进 ----------

def test_snapshot_index_and_shards_exclude_draft(kbb: Path):
    """② build 后索引 + 分片都在；draft 卡不在任何分片里；build 输出写明排除数；ok 边按端点翻转箭头。"""
    idx = (kbb / "build" / "SNAPSHOT.md").read_text(encoding="utf-8")
    assert "快照 5 张（排除 draft 1 / deprecated 0）" in idx   # 6 实体（含 init 样例卡）− 1 draft
    assert "| `F-100` | 系统A |" in idx and "snapshot/F-100.md" in idx
    shard = (kbb / "build" / "snapshot" / "F-100.md").read_text(encoding="utf-8")
    assert "F-300" in shard and "绑定次数配置的概述。" in shard            # 定义全文进分片
    assert "covers ← P-ACTIVE 在册外围" in shard                          # ok 边进分片；另一端上箭头翻转
    misc = (kbb / "build" / "snapshot" / "_misc.md").read_text(encoding="utf-8")
    assert "P-ACTIVE" in misc and "covers → F-200 模块B" in misc          # 声明方上是 →；孤儿卡进 _misc
    all_shards = "".join(p.read_text(encoding="utf-8") for p in (kbb / "build" / "snapshot").glob("*.md"))
    assert "- `P-DRAFT`" not in all_shards, "draft 卡本体漏进「已背书」区（v2 §2 信任边界 1）"
    assert "草稿外围的定义。" not in all_shards, "draft 卡的定义漏进快照"
    # 它那条已被人审 ok 的 covers 边仍在（规格：边只带 ok 的；边是背书过的，卡不是）
    assert "covers ← P-DRAFT" in shard
    out = run("build", cwd=kbb)
    assert out.returncode == 0 and "排除 draft 1 / deprecated 0" in out.stdout


def _add_unreviewed_edge(kb: Path, cid: str, rel: str, to: str) -> None:
    """给卡追加一条未审边（门禁不过的造法）。走 read_card/dump，不碰既有边的 review 戳。"""
    p = next(p for p in (kb / "blocks").rglob(f"{cid}.md"))
    f, body = fm.read_card(p)
    f["relates_to"] = (f.get("relates_to") or []) + [{"rel": rel, "to": to}]
    p.write_text(fm.dump(f, body), encoding="utf-8")


# ---------- ③ 先判门禁再写快照 ----------

def test_gate_fail_writes_no_snapshot_and_removes_old_one(kbb: Path):
    """③ 门禁不过（造一条未审边）→ rc=1、不写新快照、旧快照（索引+分片）被删。"""
    assert (kbb / "build" / "SNAPSHOT.md").exists()   # 上一关的快照在
    _add_unreviewed_edge(kbb, "F-300", "applies_to", "F-100")
    r = run("build", cwd=kbb)
    assert r.returncode == 1 and "关6" in r.stdout and "快照未写" in r.stdout and "旧快照已删" in r.stdout
    assert not (kbb / "build" / "SNAPSHOT.md").exists()
    assert not (kbb / "build" / "snapshot").exists()
    assert (kbb / "build" / "graph.json").exists()   # 其余产物照常写出（图要能看待审项）
    # 修好（approve）后重 build → 快照回来
    r = run("approve", "F-300", "applies_to", "F-100", "ok", "--by", "张三", cwd=kbb)
    assert r.returncode == 0, r.stdout + r.stderr
    assert run("build", cwd=kbb).returncode == 0
    assert (kbb / "build" / "SNAPSHOT.md").exists()


def test_mcp_build_returns_no_snapshot_path_when_gate_fails(kbb: Path):
    """③（MCP）：不过关 → snapshot=None；过关 → snapshot 以 SNAPSHOT.md 结尾；recall 支持 card_id。"""
    pytest.importorskip("mcp")
    import os

    from mcp import ClientSession, StdioServerParameters  # noqa: E402
    from mcp.client.stdio import stdio_client  # noqa: E402

    async def main():
        params = StdioServerParameters(command=sys.executable, args=["-m", "knowledger.cli", "serve"],
                                       env={"PYTHONIOENCODING": "utf-8", "PATH": os.environ.get("PATH", "")},
                                       cwd=str(kbb))
        async with stdio_client(params) as (r_, w), ClientSession(r_, w) as s:
            await s.initialize()

            async def call(name, **kw):
                res = await s.call_tool(name, kw)
                return json.loads(res.content[0].text)  # type: ignore[attr-defined]

            # 造一条未审边 → 门禁不过
            p = next(p for p in (kbb / "blocks").rglob("F-300.md"))
            f, body = fm.read_card(p)
            f["relates_to"] = (f.get("relates_to") or []) + [{"rel": "applies_to", "to": "F-100"}]
            p.write_text(fm.dump(f, body), encoding="utf-8")
            b0 = await call("knowledger_build")
            assert not b0["passed"] and b0["snapshot"] is None, b0
            assert "快照未写" in b0["report"]
            # 修好 → passed 且返回索引路径
            await call("knowledger_approve", card="F-300", rel="applies_to", other="F-100",
                       verdict="ok", by="张三")
            b1 = await call("knowledger_build")
            assert b1["passed"] and b1["snapshot"].endswith("SNAPSHOT.md")
            # recall 的 card_id 参数（MCP 侧）
            rr = await call("knowledger_recall", query="", card_id="F-200")
            assert rr["hits"] and rr["hits"][0]["id"] == "F-200" and rr["hits"][0]["path"] == "系统A / 模块B"

    asyncio.run(main())


# ---------- ④ 素材区不进分母 ----------

def test_material_dir_not_in_assets_denominators(kb: Path, tmp_path: Path):
    """④ raw/material/ 不进台账分母：「有候选文档 / 文档总数」「全标题分布」都走 doc_files / manifest。"""
    src = tmp_path / "docs" / "engineering"
    src.mkdir(parents=True, exist_ok=True)
    (src / "api.md").write_text("### 1.1 订单创建\n", encoding="utf-8")
    run("scan", str(src), cwd=kb)
    (kb / "raw" / "material").mkdir()
    (kb / "raw" / "material" / "素材-内部.md").write_text("### 素材独有标题ZZ\n", encoding="utf-8")
    r = run("cards", cwd=kb)
    assert r.returncode == 0 and "1 张" in r.stdout, r.stdout + r.stderr
    manifest = json.loads((kb / "ontology" / "raw_manifest.json").read_text(encoding="utf-8"))
    assert [it["path"] for it in manifest["items"]] == ["engineering/api.md"]
    assert "素材独有标题ZZ" not in json.dumps(manifest, ensure_ascii=False)
    r = run("assets", cwd=kb)
    assert r.returncode == 0, r.stdout + r.stderr
    t = (kb / "build" / "ASSETS.md").read_text(encoding="utf-8")
    assert "素材独有标题ZZ" not in t
    assert "有候选文档 / 文档总数：1/1" in t   # 分母 = manifest 条数（素材不计入）


def test_weighted_recall_rule_locked_by_same_name_cards(kb: Path):
    """加权口径的锁（突变 M8）：三张同名卡，F-484 定义含查询 bigram——纯加法会把 top-1 从
    id 较小的同名卡翻成带定义那张。此断言红了 = 有人把口径改回纯加法。"""
    import json
    from knowledger import compile as C
    # 直接写卡（add 不写顶层 version，BigFeature required 会拦——残留项）
    for cid, extra_def in (("F-127", ""), ("F-295", ""), ("F-484", "系统配置与系统参数的初始化说明。")):
        p = kb / "blocks" / "product" / "bigfeature" / f"{cid}.md"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(fm.dump({"id": cid, "type": "BigFeature", "name": "系统设置", "owner": "张三",
                              "block": "product", "status": "active", "valid_from": "2026-01-01",
                              "version": 1, "sources": [{"doc": "EXAMPLE-DOC", "version": 1}],
                              "relates_to": []}, f"## 定义\n{extra_def or '（一句话说清）'}\n"), encoding="utf-8")
    p = next((kb / "blocks").rglob("F-484.md"))
    f, body = fm.read_card(p)
    p.write_text(fm.dump(f, body.replace("## 定义\n（一句话说清）", "## 定义\n系统配置与系统参数的初始化说明。")), encoding="utf-8")
    assert run("build", cwd=kb).returncode == 0
    onto = json.loads((kb / "build" / "ontology.json").read_text(encoding="utf-8"))
    r = C.recall(onto, "系统设置", limit=3)
    assert r["hits"][0]["id"] == "F-127", "同名卡 top-1 应按 id 平局取小，不得被定义挤翻"


def test_latin_tail_name_is_recallable(kb: Path):
    """「｜」分隔符修法（复审）：拉丁/数字结尾的名字（智远BI）必须能召回——空格拼接会被
    bigrams 去空白粘成 bibigfeature。"""
    import json
    from knowledger import compile as C
    p = kb / "blocks" / "product" / "bigfeature" / "F-1164.md"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(fm.dump({"id": "F-1164", "type": "BigFeature", "name": "智远BI", "owner": "张三",
                          "block": "product", "status": "active", "valid_from": "2026-01-01",
                          "version": 1, "sources": [{"doc": "EXAMPLE-DOC", "version": 1}],
                          "relates_to": []}, "## 定义\n智远 BI 模块。\n"), encoding="utf-8")
    assert run("build", cwd=kb).returncode == 0
    onto = json.loads((kb / "build" / "ontology.json").read_text(encoding="utf-8"))
    assert {h["id"] for h in C.recall(onto, "BI", limit=5)["hits"]} == {"F-1164"}
