"""S2' 测试：外围实例化 + 规则提议 + 落边（待审）+ 覆盖度矩阵。

规格：docs/align-pipeline-design-v2.md §4 S2'、§3 J1/J3/J5、§2 诚实性 2。验收点编号对应任务书 ①–⑨。
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from knowledger import align, config, fm

from test_s1 import make_xlsx, _row

def run(*args, cwd: Path):
    return subprocess.run([sys.executable, "-m", "knowledger.cli", *args], cwd=cwd, capture_output=True, text=True)


# ---------- 夹具 ----------

# 实例 yaml 的 types 段（按真实实例抄；core 标记 + 外围类型的 required/enum 与实例一致）
S2_PERIPH_TYPES = (
    "  TestCase:     { block: test,    required: [title, owner, status, sources] }\n"
    "  Keyword:      { block: market,  required: [term, state, owner], enum: { state: [已发, 待发, 未发] } }\n"
    "  Article:      { block: market,  required: [title, owner, status, sources, reviewer] }\n"
    "  CustomerCase: { block: market,  required: [customer, owner, status, authorized, sources] }\n"
    "  Competitor:   { block: market,  required: [name, owner, authorized, source_url, captured_at] }\n\n")
S2_MARKET_BLOCK = ("  market:  { owners: [Rita], hints: [文章, 关键字, 案例, 官网, SEO], default_type: Article }\n"
                   "  test:    { owners: [牛文涛], hints: [测试用例, 用例, 验收], default_type: TestCase }\n")
S2_RELATIONS = "relations: [contains, applies_to, verified_by, covers, about, cites, documents, supports, supersedes]"

CORE_ROWS = [
    _row("100", "0", "1", "系统A"),
    _row("200", "100", "2", "客户档案", ov="主数据档案维护概述。"),
    _row("300", "200", "3", "列表查询", lg="列表分页与导出逻辑。"),
    _row("310", "600", "3", "列表查询", ov="流向侧列表。"),   # 与 300 重名、父不同 → 路径段消歧
    _row("400", "200", "3", "拜访", lg="签到防作弊逻辑。"),    # 2 字名 → 不进第 2 级
    _row("500", "200", "3", "拜访签到", ov="签到概述。"),
    _row("600", "100", "2", "流向管理", ov="流向采集概述。"),
    _row("700", "0", "1", "彩蝶", ov="彩蝶流向产品。"),           # 2 字根：第 2 级豁免 3 字下限
]


def make_xlsx_table(tmp_path: Path, rows=CORE_ROWS) -> Path:
    return make_xlsx(tmp_path / "S2P功能点数据导出_20261124-测试.xlsx", rows)


def import_core(kb: Path, tmp_path: Path, approve: bool = True) -> Path:
    x = make_xlsx_table(tmp_path)
    r = run("import-table", str(x), "--block", "product", "--owner", "张三", cwd=kb)
    assert r.returncode == 0, r.stdout + r.stderr
    if approve:
        r = run("approve", "--block", "product", "--all", "--by", "张三", "--xlsx", str(x), cwd=kb)
        assert r.returncode == 0, r.stdout + r.stderr
    return x


def make_material(tmp_path: Path) -> Path:
    """真实外围素材的形状：01 文章 / 02 竞品 / 04 案例 / 06 口径（不建卡）+ 根目录索引。"""
    m = tmp_path / "material"
    for d in ("01_已发文章主稿", "02_竞品观察", "04_客户案例_内部", "06_资料使用口径"):
        (m / d).mkdir(parents=True)
    (m / "01_已发文章主稿" / "拜访签到怎么防作弊：五个卡点，而不是五条规则.md").write_text(
        "拜访签到是药企销售管理的关键环节，本文讲五个卡点。", encoding="utf-8")
    (m / "01_已发文章主稿" / "医药代表新规落地：真正被改的不是话术.md").write_text(
        "新规落地后考核方式变了。", encoding="utf-8")
    (m / "01_已发文章主稿" / "系统A的两个列表查询.md").write_text("同一个系统里有两个列表查询。", encoding="utf-8")
    (m / "02_竞品观察" / "竞品选型稿精选参考.md").write_text("竞品动态。", encoding="utf-8")
    (m / "04_客户案例_内部" / "某百年药企的客户档案落地案例.md").write_text("客户案例。", encoding="utf-8")
    (m / "06_资料使用口径" / "01_公司对外标准数字与禁用口径清单.md").write_text("禁用词红线。", encoding="utf-8")
    (m / "市场部资料清单.md").write_text("交接索引。", encoding="utf-8")
    return m


@pytest.fixture()
def kb(tmp_path: Path) -> Path:
    """init + S2' 类型（core 两个 + 外围五个，形状照实例 yaml）+ market 块 + 关系白名单。"""
    root = tmp_path / "kb"
    r = run("init", str(root), "--name", "t", cwd=tmp_path)
    assert r.returncode == 0, r.stderr
    y = root / "knowledger.yaml"
    t = y.read_text(encoding="utf-8")
    t = t.replace("  engineering: { owners: [李四], hints: [API, 路由, Service, 部署, 数据库], default_type: Module }\n",
                  "  engineering: { owners: [李四], hints: [API, 路由, Service, 部署, 数据库], default_type: Module }\n"
                  + S2_MARKET_BLOCK)
    t = t.replace("  Article: { block: marketing,   required: [title, owner, status, sources, reviewer] }\n",
                  S2_PERIPH_TYPES)
    t = t.replace("# 关系名白名单",
                  "  BigFeature: { block: product, core: true, required: [name, owner, status, sources, version] }\n"
                  "  SubFeature: { block: product, core: true, required: [name, owner, status, sources, version] }\n\n"
                  "# 关系名白名单")
    t = t.replace("relations: [contains, applies_to, verified_by, cites, supersedes]", S2_RELATIONS)
    y.write_text(t, encoding="utf-8")
    # 术语表加一条别名（第 4 级用）：流向系统 → 流向管理
    g = root / "ontology" / "glossary.csv"
    g.write_text(g.read_text(encoding="utf-8") + "流向管理,流向系统,流向的采集与清洗,功能,—,张三,v0,已确认\n",
                 encoding="utf-8")
    return root


def proposals(kb: Path) -> dict:
    return json.loads((kb / "ontology" / "align-proposals.json").read_text(encoding="utf-8"))


def card_id_of(kb: Path, name: str) -> str:
    for p in (kb / "blocks" / "market").rglob("*.md"):
        if fm.read_card(p)[0].get("name") == name:
            return str(fm.read_card(p)[0]["id"])
    raise AssertionError(f"没找到名为 {name} 的外围卡")


# ---------- ① 匹配器五级优先级 ----------

def test_matcher_tier_order_id_name_path_alias_bigram(kb: Path, tmp_path: Path):
    """① ID 精确 > 全名子串（≥3 字；2 字名不进本级）> 路径段消歧（重名）> 别名表 > bigram 兜底。"""
    import_core(kb, tmp_path)
    idx = align.CoreIndex(config.load(kb))
    alias = {"流向系统": "流向管理"}
    # 第 1 级：ID 精确，压过全名命中
    p = idx.propose("[F-400] 客户档案介绍", alias)
    assert [(x["to"], x["method"]) for x in p] == [("F-400", "id")]
    # 第 2 级：全名子串（唯一命中）；2 字名「拜访」不进本级 → 不会撞 F-400
    p = idx.propose("拜访签到怎么防作弊：五个卡点", alias)
    assert [(x["to"], x["method"], x["score"]) for x in p] == [("F-500", "name", 0.9)]
    assert all(x["to"] != "F-400" for x in p), "2 字名不得经第 2 级命中"
    # 2 字名 + 无其他线索 → 整体无提议（第 5 级也要求 ≥2 个 bigram 或 ≥3 字词）
    assert idx.propose("拜访审批流程", alias) == []
    # 第 3 级：重名（300/310 同名「列表查询」）靠路径段消歧
    p = idx.propose("客户档案的列表查询功能介绍", alias)
    assert [(x["to"], x["method"], x["score"]) for x in p] == [("F-300", "path", 0.8)]
    # 无路径上下文 → 不假装确定：平局按命中数诚实给分（0.6）；两张都列，且**不丢根**（F-100 是根，无祖先、路径分永远 0）
    p = idx.propose("系统A里的两个列表查询", alias)
    assert [(x["to"], x["method"], x["score"]) for x in p] == [("F-300", "path", 0.6), ("F-310", "path", 0.6), ("F-100", "name", 0.5)]
    # 根节点豁免 3 字下限：2 字根（产品名）可达；非根 2 字名仍不可达
    assert [x["to"] for x in idx.propose("彩蝶流向系统介绍", alias)] == ["F-700"], "2 字根必须命中"
    # 第 4 级：glossary 别名 → 标准术语
    p = idx.propose("流向系统怎么选", alias)
    assert [(x["to"], x["method"], x["score"]) for x in p] == [("F-600", "alias", 0.4)]
    # 第 5 级：bigram 兜底（IDF；不含全名、不含别名仍能命中）
    p = idx.propose("流向数据的清洗与管理规则", alias)
    assert [(x["to"], x["method"]) for x in p] == [("F-600", "bigram")]
    assert p[0]["score"] > 0


def test_matcher_path_def_and_topk3(kb: Path, tmp_path: Path):
    """① 补充：提案带层级路径与一句定义；最多 3 个提议。"""
    import_core(kb, tmp_path)
    run("align", "--material", str(make_material(tmp_path)), cwd=kb)
    run("align", cwd=kb)
    d = proposals(kb)
    cid = card_id_of(kb, "拜访签到怎么防作弊：五个卡点，而不是五条规则")
    (to, m, sc, path, definition) = (d["proposals"][cid][0][k] for k in ("to", "method", "score", "path", "def"))
    assert (to, m, sc) == ("F-500", "name", 0.9)
    assert path == "系统A / 客户档案 / 拜访签到", "层级路径沿 contains 链向上到根"
    assert definition.startswith("签到概述"), "定义 = 核心卡 ## 定义 首句"


# ---------- ⑦ 实例化：06 不建卡、幂等、诚实占位 ----------

def test_instantiate_maps_dirs_skips_06_and_is_idempotent(kb: Path, tmp_path: Path):
    """⑦ 06_资料使用口径 是合规约束不是知识 → 不建卡；每份 md 一张卡、status=draft、重跑不覆盖。"""
    m = make_material(tmp_path)
    r = run("align", "--material", str(m), cwd=kb)
    assert r.returncode == 0, r.stdout + r.stderr
    cards = {fm.read_card(p)[0]["name"]: fm.read_card(p)[0] for p in (kb / "blocks" / "market").rglob("*.md")}
    assert len(cards) == 5, f"01×3 + 02×1 + 04×1 = 5 张，得到 {len(cards)}"
    assert "01_公司对外标准数字与禁用口径清单" not in cards
    assert not list((kb / "blocks").rglob("*禁用*")), "06 的内容一张卡都不能有"
    assert "市场部资料清单" not in cards, "根目录索引不是知识"
    art = next(f for f in cards.values() if f["type"] == "Article")
    comp = next(f for f in cards.values() if f["type"] == "Competitor")
    case = next(f for f in cards.values() if f["type"] == "CustomerCase")
    assert art["status"] == "draft" and art["owner"] == "Rita" and art["block"] == "market"
    assert art["reviewer"] == "待补" and art["title"] == art["name"]
    assert comp["authorized"] == "待确认" and case["customer"] == "待补"
    body = next(p.read_text(encoding="utf-8") for p in (kb / "blocks" / "market" / "article").rglob("*.md")
                if fm.read_card(p)[0]["type"] == "Article")
    assert "待补" in body, "空值字段必须在正文标注待补，不编造"
    r2 = run("align", "--material", str(m), cwd=kb)
    assert r2.returncode == 0 and "新建 0" in r2.stdout and "已存在跳过 5" in r2.stdout, r2.stdout
    assert len(list((kb / "blocks" / "market").rglob("*.md"))) == 5, "重跑幂等，不产生重复卡"


# ---------- ②③ 提议：可重跑保留已裁决；无提议 = 空数组 ----------

def test_proposals_rerun_preserves_decisions_and_empty_array(kb: Path, tmp_path: Path):
    """② apply→approve→重跑 align：decisions 保留，同卡另一提案不假陈旧（不用整卡 sha）；③ 无提议 = []。"""
    import_core(kb, tmp_path)
    m = make_material(tmp_path)
    run("align", "--material", str(m), cwd=kb)
    assert run("align", cwd=kb).returncode == 0
    d = proposals(kb)
    amb = card_id_of(kb, "系统A的两个列表查询")           # 平局 → 2 个 path + 1 个根补位 = 3
    noprop = card_id_of(kb, "医药代表新规落地：真正被改的不是话术")
    assert d["proposals"][noprop] == [], "③ 无提议 = 空数组，不设低置信档"
    assert len(d["proposals"][amb]) == 3
    targets = sorted(x["to"] for x in d["proposals"][amb])
    r = run("align", "--apply", amb, "--to", targets[0], "--by", "Rita", cwd=kb)
    assert r.returncode == 0, r.stdout + r.stderr
    r = run("approve", amb, "about", targets[0], "ok", "--by", "Rita", cwd=kb)
    assert r.returncode == 0, r.stdout + r.stderr
    assert run("align", cwd=kb).returncode == 0            # 重跑
    d2 = proposals(kb)
    assert d2["decisions"][amb][targets[0]]["state"] == "CONFIRMED", "② 已裁决保留"
    assert d2["decisions"][amb][targets[0]]["by"] == "Rita"
    # 同卡另一提案不因 approve（整卡重写）而假陈旧 → 仍能落边
    r = run("align", "--apply", amb, "--to", targets[1], "--by", "Rita", cwd=kb)
    assert r.returncode == 0, f"approve 后同卡其它提案不得假陈旧：{r.stdout}{r.stderr}"


# ---------- ④⑨ 落边：待审而非 ok；关系按外围类型选 ----------

def test_apply_writes_pending_edge_and_rel_by_type(kb: Path, tmp_path: Path):
    """④ --apply 落待审边（无 review 戳），不自动签 ok，approve 前关 6 拦；⑨ 关系按外围类型选。"""
    import_core(kb, tmp_path)
    m = make_material(tmp_path)
    run("align", "--material", str(m), cwd=kb)
    run("align", cwd=kb)
    art = card_id_of(kb, "拜访签到怎么防作弊：五个卡点，而不是五条规则")
    r = run("align", "--apply", art, "--to", "F-500", "--by", "Rita", cwd=kb)
    assert r.returncode == 0, r.stdout + r.stderr
    p = next(kb.glob("blocks/market/article/*.md"))
    edge = fm.read_card(p)[0]["relates_to"][0]
    assert edge == {"rel": "about", "to": "F-500"}, "⑨ Article → about"
    assert "review" not in edge, "④ 待审边：无 review 戳（--apply 不得签 ok）"
    c = run("check", cwd=kb)
    assert c.returncode == 1 and "关6" in c.stdout, "④ approve 前关 6 必须拦"
    r = run("approve", art, "about", "F-500", "ok", "--by", "Rita", cwd=kb)
    assert r.returncode == 0, r.stdout + r.stderr
    edge = fm.read_card(p)[0]["relates_to"][0]
    assert edge["review"] == "ok" and edge["review_by"] == "Rita"
    assert run("check", cwd=kb).returncode == 0
    # 重复落同一条边要拒绝
    r = run("align", "--apply", art, "--to", "F-500", "--by", "Rita", cwd=kb)
    assert r.returncode == 1 and "不重复落" in r.stdout, r.stdout


def test_apply_rel_for_case_test_and_competitor_refused(kb: Path, tmp_path: Path):
    """⑨ CustomerCase→applies_to、TestCase→covers；Competitor 本轮不对齐。"""
    import_core(kb, tmp_path)
    m = make_material(tmp_path)
    run("align", "--material", str(m), cwd=kb)
    # 手写一张 TestCase 卡（用例块的卡不来自素材目录）
    tc = kb / "blocks" / "test" / "testcase" / "TC-1.md"
    tc.parent.mkdir(parents=True)
    tc.write_text(fm.dump({"id": "TC-1", "type": "TestCase", "name": "拜访签到用例", "title": "[F-500] 拜访签到验证",
                           "owner": "牛文涛", "block": "test", "status": "draft", "valid_from": "2026-01-01",
                           "sources": [{"doc": "x", "version": 1}], "relates_to": []}, "## 定义\nx\n"), encoding="utf-8")
    assert run("align", cwd=kb).returncode == 0
    case = card_id_of(kb, "某百年药企的客户档案落地案例")
    r = run("align", "--apply", case, "--to", "F-200", "--by", "Rita", cwd=kb)
    assert r.returncode == 0, r.stdout + r.stderr
    p = next(kb.glob("blocks/market/customercase/*.md"))
    assert fm.read_card(p)[0]["relates_to"][0]["rel"] == "applies_to", "⑨ CustomerCase → applies_to"
    r = run("align", "--apply", "TC-1", "--to", "F-500", "--by", "牛文涛", cwd=kb)
    assert r.returncode == 0, r.stdout + r.stderr
    assert fm.read_card(tc)[0]["relates_to"][0]["rel"] == "covers", "⑨ TestCase → covers（by 用 test 块 owner）"
    comp = card_id_of(kb, "竞品选型稿精选参考")
    r = run("align", "--apply", comp, "--to", "F-100", "--by", "Rita", cwd=kb)
    assert r.returncode == 1 and "本轮不对齐" in r.stdout, "Competitor 不建对齐边"
    assert fm.read_card(next(kb.glob("blocks/market/competitor/*.md")))[0]["relates_to"] in ([], "[]", None)


# ---------- ⑤ 陈旧拒绝 ----------

def test_apply_rejects_stale_dep_fields(kb: Path, tmp_path: Path):
    """⑤ 依赖字段（name/title/term + 核心卡 name）变了 → --apply 拒绝，提示重跑；重跑后恢复。"""
    import_core(kb, tmp_path)
    m = make_material(tmp_path)
    run("align", "--material", str(m), cwd=kb)
    run("align", cwd=kb)
    art = card_id_of(kb, "拜访签到怎么防作弊：五个卡点，而不是五条规则")
    p = next(kb.glob("blocks/market/article/*.md"))
    f, body = fm.read_card(p)
    f["title"] = "改过的标题"                                # 提案依赖的字段变了
    p.write_text(fm.dump(f, body), encoding="utf-8")
    r = run("align", "--apply", art, "--to", "F-500", "--by", "Rita", cwd=kb)
    assert r.returncode == 1 and "陈旧" in r.stdout, r.stdout
    assert fm.read_card(p)[0]["relates_to"] in ([], "[]", None), "拒绝时不得写边"
    assert run("align", cwd=kb).returncode == 0              # 重跑 → 新 dep_sha
    r = run("align", "--apply", art, "--to", "F-500", "--by", "Rita", cwd=kb)
    assert r.returncode == 0, r.stdout + r.stderr


# ---------- ⑥ 权限 ----------

def test_apply_requires_block_owner(kb: Path, tmp_path: Path):
    """⑥ --by 必须是外围卡所在块（market）的 owner，与 approve 同表。"""
    import_core(kb, tmp_path)
    m = make_material(tmp_path)
    run("align", "--material", str(m), cwd=kb)
    run("align", cwd=kb)
    art = card_id_of(kb, "拜访签到怎么防作弊：五个卡点，而不是五条规则")
    r = run("align", "--apply", art, "--to", "F-500", "--by", "李四", cwd=kb)
    assert r.returncode == 2 and "无权落边" in r.stderr, r.stderr + r.stdout
    assert not list(kb.glob("blocks/market/article/*.md")) or \
        fm.read_card(next(kb.glob("blocks/market/article/*.md")))[0]["relates_to"] in ([], "[]", None)


# ---------- ⑧ 矩阵：格子数 == ok 边数；外围 0 → 矩阵无意义 ----------

def test_matrix_cells_equal_ok_edges_and_zero_case(kb: Path, tmp_path: Path):
    """⑧ 外围 0 张 → 矩阵无意义；两条不同类型 ok 边 → ✓ 2 格 / ok 边 2 条；外围互指不进矩阵。"""
    import_core(kb, tmp_path)
    ex = kb / "blocks" / "product" / "examples" / "EXAMPLE-001.md"
    if ex.exists():
        ex.unlink()   # init 样例是 Feature（非 core），会被算成外围卡；测「外围 0 张」分支先移走
    assert run("build", cwd=kb).returncode == 0
    run("assets", cwd=kb)
    t = (kb / "build" / "ASSETS.md").read_text(encoding="utf-8")
    assert "外围 0 张 · 矩阵无意义" in t and "| 核心节点" not in t
    m = make_material(tmp_path)
    run("align", "--material", str(m), cwd=kb)
    run("align", cwd=kb)
    art = card_id_of(kb, "拜访签到怎么防作弊：五个卡点，而不是五条规则")
    case = card_id_of(kb, "某百年药企的客户档案落地案例")
    comp = card_id_of(kb, "竞品选型稿精选参考")
    assert run("align", "--apply", art, "--to", "F-500", "--by", "Rita", cwd=kb).returncode == 0
    assert run("align", "--apply", case, "--to", "F-200", "--by", "Rita", cwd=kb).returncode == 0
    for cid, rel, other in ((art, "about", "F-500"), (case, "applies_to", "F-200")):
        assert run("approve", cid, rel, other, "ok", "--by", "Rita", cwd=kb).returncode == 0
        assert run("activate", cid, "--by", "Rita", cwd=kb).returncode == 0
    # 外围互指（Article --about--> Competitor）：ok 也不算覆盖度
    p = next(kb.glob("blocks/market/article/*.md"))
    f, body = fm.read_card(p)
    f["relates_to"].append({"rel": "about", "to": comp})
    p.write_text(fm.dump(f, body), encoding="utf-8")
    assert run("approve", art, "about", comp, "ok", "--by", "Rita", cwd=kb).returncode == 0
    assert run("check", cwd=kb).returncode == 0
    assert run("build", cwd=kb).returncode == 0
    assert run("assets", cwd=kb).returncode == 0
    t = (kb / "build" / "ASSETS.md").read_text(encoding="utf-8")
    assert "✓ 2 格 / ok 边 2 条" in t, f"格子数必须 == 指向核心卡的 ok 边数（外围互指不计）：{t[t.index('覆盖度矩阵'):][:400]}"
    assert "| `F-500`" in t and "| `F-200`" in t, "行 = 核心节点带 id"
    assert "| Article |" in t and "| CustomerCase |" in t, "列 = 外围类型"


def test_align_cli_lists_pending_and_no_proposal(kb: Path, tmp_path: Path):
    """align（人读清单）：列外围卡 + 提议（method/score/path/def）+ 无提议单列。"""
    import_core(kb, tmp_path)
    m = make_material(tmp_path)
    run("align", "--material", str(m), cwd=kb)
    r = run("align", cwd=kb)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "外围 4 张" in r.stdout and "无提议" in r.stdout and "name 0.9" in r.stdout, r.stdout
    assert "竞品选型稿" not in r.stdout, "Competitor 本轮不对齐，不进提议清单（避免误守它有提议）"
    assert "align --apply" in r.stdout, "清单尾部给落边指引"


def test_activate_refuses_peripheral_card_without_ok_edge(kb: Path, tmp_path: Path):
    """外围卡没有 ok 边不得 activate——实测踩过：批量 activate 把 11 张无对齐边的卡激活了，
    等于绕过信任边界 1 进快照。有 ok 边的照常放行。"""
    import_core(kb, tmp_path)
    m = make_material(tmp_path)
    assert run("align", "--material", str(m), cwd=kb).returncode == 0
    assert run("align", cwd=kb).returncode == 0
    noprop = card_id_of(kb, "医药代表新规落地：真正被改的不是话术")      # 无提议卡
    r = run("activate", noprop, "--by", "Rita", cwd=kb)
    assert r.returncode == 1 and "没有指向核心卡的 ok 边" in r.stdout, r.stdout
    amb = card_id_of(kb, "系统A的两个列表查询")
    to = sorted(x["to"] for x in proposals(kb)["proposals"][amb])[0]
    assert run("align", "--apply", amb, "--to", to, "--by", "Rita", cwd=kb).returncode == 0
    assert run("activate", amb, "--by", "Rita", cwd=kb).returncode == 1, "待审边 ≠ 已背书"
    assert run("approve", amb, "about", to, "ok", "--by", "Rita", cwd=kb).returncode == 0
    assert run("activate", amb, "--by", "Rita", cwd=kb).returncode == 0
