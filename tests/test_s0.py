"""S0' 验收测试（docs/align-pipeline-design-v2.md §4 S0'）：ingest/cards 三修 + 机制三修 + 资产台账。
每条测试的 docstring 标注验收清单编号（①–⑦）。"""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from test_cli import run

from knowledger.config import load
from knowledger.ingest import extract_candidates


@pytest.fixture()
def kb(tmp_path: Path) -> Path:
    root = tmp_path / "kb"
    (tmp_path / "docs" / "engineering").mkdir(parents=True)
    r = run("init", str(root), "--name", "t", cwd=tmp_path)
    assert r.returncode == 0, r.stderr
    return root


def _scan_one(kb: Path, tmp_path: Path, text: str, name: str = "api.md") -> None:
    src = tmp_path / "docs" / "engineering"
    (src / name).write_text(text, encoding="utf-8")
    run("scan", str(src), cwd=kb)


def _doc_card(kb: Path, card_id: str, relates: str) -> Path:
    """在 blocks/engineering/ 放一张李四的 active Doc 卡（形状照抄 test_cli 的写法）。"""
    ex = next((kb / "blocks").rglob("EXAMPLE-001.md"))
    doc = kb / "blocks" / "engineering" / "doc" / f"{card_id}.md"
    doc.parent.mkdir(parents=True)
    doc.write_text(ex.read_text(encoding="utf-8")
                   .replace("id: EXAMPLE-001", f"id: {card_id}")
                   .replace("block: product", "block: engineering")
                   .replace("owner: 张三", "owner: 李四").replace("type: Feature", "type: Doc")
                   .replace("valid_from: 2026-01-01", "valid_from: 2026-01-01\nversion: 1")
                   .replace("relates_to: []", relates), encoding="utf-8")
    return doc


# ---------- ① H3 放宽 ----------

def test_h3_matches_any_prefix_but_not_h4(kb: Path):
    """① 数字/字母/中文开头的三级标题都能切出（产出标题剥枚举前缀）；#### 不切；section_noise 过滤保留。"""
    text = ("### 1.1 数字开头\n\n### Alpha-9 导出\n\n### 中文标题查询\n\n"
            "#### 四级盲点不切\n\n### 概述\n")
    sections = [c["title"] for c in extract_candidates(load(kb), text) if c["kind"] == "section"]
    assert sections == ["数字开头", "Alpha-9 导出", "中文标题查询"], "枚举前缀剥掉；Alpha/中文/噪声前缀不动"


# ---------- ② cards 跳过点文件与 raw/material/ ----------

def test_cards_skip_dotfiles_and_material(kb: Path, tmp_path: Path):
    """② .DS_Store 一类点文件与 raw/material/ 不建卡、不进 manifest。"""
    _scan_one(kb, tmp_path, "### 1.1 订单创建\n")
    (kb / "raw" / ".DS_Store").write_bytes(b"\x00\x01")
    (kb / "raw" / "material").mkdir()
    (kb / "raw" / "material" / "secret.md").write_text("### 素材标题\n", encoding="utf-8")
    r = run("cards", cwd=kb)
    assert r.returncode == 0 and "1 张" in r.stdout, r.stdout + r.stderr
    assert len(list((kb / "staging").glob("*.md"))) == 1
    paths = [it["path"] for it in json.loads((kb / "ontology" / "raw_manifest.json").read_text(encoding="utf-8"))["items"]]
    assert paths == ["engineering/api.md"], "点文件与素材区不得进盘点"


# ---------- ③ 认领后重跑不产生孤儿 staging 卡 ----------

def test_cards_after_claim_writes_no_orphan_staging(kb: Path, tmp_path: Path):
    """③ blocks/ 已有同 id → 跳过写 staging；manifest 仍记录（drift 不失明）。"""
    _scan_one(kb, tmp_path, "### 1.1 订单创建\n")
    run("cards", cwd=kb)
    cid = next((kb / "staging").glob("*.md")).stem
    assert run("claim", cid, "--by", "李四", cwd=kb).returncode == 0
    r = run("cards", cwd=kb)
    assert r.returncode == 0 and "已认领" in r.stdout, r.stdout
    assert not list((kb / "staging").glob("*.md")), "认领后重跑不得产生孤儿 staging 卡"
    assert (kb / "blocks" / "engineering" / "doc" / f"{cid}.md").exists()
    paths = [it["path"] for it in json.loads((kb / "ontology" / "raw_manifest.json").read_text(encoding="utf-8"))["items"]]
    assert paths == ["engineering/api.md"], "manifest 仍记录已认领文档"


# ---------- ④ 关 6 拦下「staging 有主卡 + 未审边」 ----------

def test_gate6_blocks_owned_staging_card_with_unreviewed_edge(kb: Path, tmp_path: Path):
    """④ staging 卡有 owner（未 claim）+ 未审边 → check 与 build 都必须非零（上一轮实测 rc=0 的洞）。"""
    _scan_one(kb, tmp_path, "### 1.1 订单创建\n")
    run("cards", cwd=kb)
    st = next((kb / "staging").glob("*.md"))
    st.write_text(st.read_text(encoding="utf-8")
                  .replace("owner: 待审", "owner: 李四")
                  .replace("relates_to: []", "relates_to:\n  - rel: contains\n    from: EXAMPLE-001"),
                  encoding="utf-8")
    r = run("check", cwd=kb)
    assert r.returncode == 1 and "关6" in r.stdout, r.stdout
    r = run("build", cwd=kb)
    assert r.returncode == 1 and "关6" in r.stdout, r.stdout


# ---------- ⑤ 悬空边关：真缺失报错，指向已废弃不报 ----------

def test_dangling_edge_fails_but_deprecated_target_passes(kb: Path):
    """⑤ 边指向不存在的卡 → [悬空] 报错拦 build；指向 deprecated 卡 → 不报（那是待重对齐不是缺失）。"""
    ex = next((kb / "blocks").rglob("EXAMPLE-001.md"))
    doc = _doc_card(kb, "D-X", "relates_to:\n  - rel: applies_to\n    to: GONE-1")
    assert run("approve", "D-X", "applies_to", "GONE-1", "ok", "--by", "李四", cwd=kb).returncode == 0
    r = run("build", cwd=kb)
    assert r.returncode == 1 and "[悬空]" in r.stdout, r.stdout
    # 改指向真实卡并批准，再把目标卡废弃 → 不误报
    doc.write_text(doc.read_text(encoding="utf-8").replace("to: GONE-1", "to: EXAMPLE-001"), encoding="utf-8")
    assert run("approve", "D-X", "applies_to", "EXAMPLE-001", "ok", "--by", "李四", cwd=kb).returncode == 0
    ex.write_text(ex.read_text(encoding="utf-8").replace("status: active", "status: deprecated"), encoding="utf-8")
    r = run("build", cwd=kb)
    assert r.returncode == 0 and "[悬空]" not in r.stdout, r.stdout
    # 复审 F6：指向已废弃的边必须可见（build 与 verify 都输出，rc 不变）
    assert "[指向已废弃]" in r.stdout, r.stdout
    r = run("verify", cwd=kb)
    assert r.returncode == 0 and "[指向已废弃]" in r.stdout, r.stdout + r.stderr


# ---------- ⑥ review tree 输出与改动前一致 ----------

def test_review_tree_output_unchanged(kb: Path):
    """⑥ 预计算重构（13.2s→0.08s）不得改变任何一行输出：未审 ⏳ 标记、缩进、排序全同。"""
    doc = _doc_card(kb, "D-X", "relates_to:\n  - rel: contains\n    from: EXAMPLE-001")
    dy = doc.with_name("D-Y.md")
    dy.write_text(doc.read_text(encoding="utf-8")
                  .replace("id: D-X", "id: D-Y")
                  .replace("    from: EXAMPLE-001", "    from: EXAMPLE-001\n    review: ok\n    review_by: 李四"),
                  encoding="utf-8")
    dz = doc.with_name("D-Z.md")
    dz.write_text(doc.read_text(encoding="utf-8")
                  .replace("id: D-X", "id: D-Z")
                  .replace("relates_to:\n  - rel: contains\n    from: EXAMPLE-001", "relates_to: []"),
                  encoding="utf-8")
    r = run("review", "tree", cwd=kb)
    assert r.returncode == 0, r.stderr
    assert r.stdout == (
        "层级树（contains 边）\n"
        "\n"
        "示例功能  (Doc, D-Z)\n"
        "示例功能  (Feature, EXAMPLE-001)\n"
        "  示例功能  (Doc, D-X)  ⏳ contains 未经审\n"
        "  示例功能  (Doc, D-Y)\n"
        "\n"
        "换父节点 = 改子卡 relates_to 里那条 contains 的 from；改完 `knowledger approve` 这条边\n"
    )


# ---------- ⑦ 台账 ----------

def test_assets_capture_rate_independent_denominator_and_zero_candidates(kb: Path, tmp_path: Path):
    """⑦ 捕获率用独立分母（分子 4 / 分母 5：`### ` 空标题正则不切而行计数切）、全标题分布、
    有候选文档比、0 候选清单可定位源文件、无 core 标记时矩阵不渲染（复审 F4/F5）。"""
    _scan_one(kb, tmp_path,
              "### 1.1 订单创建\n\n### Alpha 导出\n\n### 中文查询\n\n### 概述\n\n### \n\n#### 四级盲点\n\n"
              "| 方法 | 路由 | 说明 |\n|---|---|---|\n| POST | `/orders` | 创建订单 |\n")
    _scan_one(kb, tmp_path, "纯文本无结构。\n", name="empty.md")
    run("cards", cwd=kb)
    r = run("assets", cwd=kb)
    assert r.returncode == 0 and str(kb / "build" / "ASSETS.md") in r.stdout, r.stdout + r.stderr
    t = (kb / "build" / "ASSETS.md").read_text(encoding="utf-8")
    assert "章节捕获率 = **4/5（80%）**" in t, "分子=H3 正则命中（4，含 noise 标题），分母=独立行计数（5，多一行空标题）"
    assert "受影响文件" not in t, "死指标已删（复审 F4）"
    assert "全标题分布：H1 0 · H2 0 · H3 5 · H4 1（合计 6，H3 占 83%）" in t
    assert "≈100% 也该怀疑" in t, "提示保留"
    assert "有候选文档 / 文档总数：1/2" in t
    assert "盘点基线 generated_at：20" in t, "manifest 时间戳上台账（复审 F3）"
    listed = [ln for ln in t.splitlines() if ln.startswith("- `raw/")]
    assert len(listed) == 1 and "empty.md" in listed[0], "0 候选清单逐条列出且指向源文件"
    assert "无 `###` 标题（extractor 盲区" in listed[0], "非 OCR 类 0 候选标注盲区原因"
    assert (kb / listed[0].split("`")[1]).exists(), "清单里的源文件必须真实存在"
    assert "核心类型未标记（core: true）" in t and "| 核心节点" not in t, "无 core 标记不渲染矩阵（复审 F5）"


def test_assets_glossary_pending_open_questions_unowned_blocks(kb: Path):
    """⑦ 补充：术语表待确认数（状态列）、open-questions 条数与链接、无主块。"""
    g = kb / "ontology" / "glossary.csv"
    g.write_text(g.read_text(encoding="utf-8").replace("v0,已确认", "v0,待确认", 1), encoding="utf-8")
    (kb / "ontology" / "open-questions.md").write_text(
        "# 现在答不了的问题\n\n- 版本取值约定是什么？\n2. 素材区何时建索引？\n", encoding="utf-8")
    assert run("assets", cwd=kb).returncode == 0
    t = (kb / "build" / "ASSETS.md").read_text(encoding="utf-8")
    assert "待确认 **1** 条 / 共 3 条" in t
    assert "待答问题：**2** 条" in t and "../ontology/open-questions.md" in t
    assert "- marketing" in t, "模板里 marketing owners: null → 无主块清单"


def test_assets_matrix_renders_only_with_peripheral_edges(kb: Path):
    """⑦ 补充：有指向核心的 ok 边但无 core 标记 → 仍不渲染矩阵、只给替代计数（防「有边就渲染」回归）。"""
    _doc_card(kb, "D-X", "relates_to:\n  - rel: applies_to\n    to: EXAMPLE-001")
    assert run("approve", "D-X", "applies_to", "EXAMPLE-001", "ok", "--by", "李四", cwd=kb).returncode == 0
    assert run("assets", cwd=kb).returncode == 0
    t = (kb / "build" / "ASSETS.md").read_text(encoding="utf-8")
    assert "核心类型未标记（core: true）" in t and "| 核心节点" not in t
    assert "- Doc --applies_to--> Feature：1" in t
def test_assets_matrix_renders_only_with_core_types_and_peripheral_edges(kb: Path):
    """⑦ 补充（复审 F5）：无 core 标记 → 不渲染矩阵 + 替代计数；标记 core: true 后照原设计渲染。"""
    _doc_card(kb, "D-X", "relates_to:\n  - rel: applies_to\n    to: EXAMPLE-001")
    assert run("approve", "D-X", "applies_to", "EXAMPLE-001", "ok", "--by", "李四", cwd=kb).returncode == 0
    assert run("assets", cwd=kb).returncode == 0
    t = (kb / "build" / "ASSETS.md").read_text(encoding="utf-8")
    assert "核心类型未标记（core: true）" in t and "| 核心节点" not in t
    assert "- Doc --applies_to--> Feature：1" in t, "替代信息：ok 边按（源类型, 关系, 目标类型）计数"
    y = kb / "knowledger.yaml"
    y.write_text(y.read_text(encoding="utf-8")
                 .replace("required: [name, owner, status, sources] }",
                          "required: [name, owner, status, sources], core: true }"), encoding="utf-8")
    assert run("assets", cwd=kb).returncode == 0
    t = (kb / "build" / "ASSETS.md").read_text(encoding="utf-8")
    assert "| 核心节点 \\ 类型 | Doc |" in t, "Feature 标记 core 后，外围 Doc 的 ok 边照原设计渲染"
    assert "| `EXAMPLE-001` 示例功能 | ✓ |" in t
    assert "✓ 1 格 / ok 边 1 条" in t
    assert "核心类型未标记" not in t


# ---------- 复审二轮必修项 F1–F10 ----------


def test_edge_to_unowned_deprecated_staging_card_not_dangling(kb: Path, tmp_path: Path):
    """F1+F6+⑦：入边指向「无主且已废弃」的 staging 卡不误报 [悬空]；[指向已废弃] 可见且 rc 不变。"""
    _scan_one(kb, tmp_path, "### 1.1 订单创建\n")
    run("cards", cwd=kb)
    dep = next((kb / "staging").glob("*.md"))
    dep_id = dep.stem
    dep.write_text(dep.read_text(encoding="utf-8").replace("status: draft", "status: deprecated"),
                   encoding="utf-8")   # owner 保持 待审——这正是 iter_cards 滤掉、dead 集合漏掉的那种卡
    _doc_card(kb, "D-X", f"relates_to:\n  - rel: applies_to\n    to: {dep_id}")
    assert run("approve", "D-X", "applies_to", dep_id, "ok", "--by", "李四", cwd=kb).returncode == 0
    r = run("build", cwd=kb)
    assert r.returncode == 0 and "[悬空]" not in r.stdout, r.stdout
    assert "[指向已废弃] 1 条 → 待重对齐" in r.stdout, r.stdout


def test_dangling_gate_checks_both_ends_when_from_and_to_written(kb: Path):
    """F7：同时写 from 和 to 的边，to 端也要被悬空关校验。"""
    _doc_card(kb, "D-X", "relates_to:\n  - rel: applies_to\n    from: EXAMPLE-001\n    to: GONE-9")
    # approve 按 to 优先匹配（to: GONE-9）；build 后 extract 携带两端的边，GONE-9 必须报 [悬空]
    assert run("approve", "D-X", "applies_to", "GONE-9", "ok", "--by", "李四", cwd=kb).returncode == 0
    r = run("build", cwd=kb)
    assert r.returncode == 1 and "端点 GONE-9 不存在" in r.stdout, r.stdout


def test_cards_reports_stale_staging_cards_without_deleting(kb: Path, tmp_path: Path):
    """F2：源变了 → 旧 doc_id 的 staging 卡保留，cards 输出报「过期」，不删文件。"""
    _scan_one(kb, tmp_path, "### 1.1 订单创建\n")
    run("cards", cwd=kb)
    old = next((kb / "staging").glob("*.md"))
    before = old.read_text(encoding="utf-8")
    (tmp_path / "docs" / "engineering" / "api.md").write_text("### 1.1 订单创建（改）\n", encoding="utf-8")
    assert run("scan", str(tmp_path / "docs" / "engineering"), cwd=kb).returncode == 0
    r = run("cards", cwd=kb)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "过期（源已变或已消失）" in r.stdout and old.stem in r.stdout, r.stdout
    assert old.read_text(encoding="utf-8") == before, "stale 卡不得被删或重写（可能是人改过的）"
    assert len(list((kb / "staging").glob("*.md"))) == 2


def test_assets_ledger_reports_unclaimed_and_unowned_share(kb: Path, tmp_path: Path):
    """F3：未认领数 + 候选数 + 按块分布（不经 iter_cards）；无主块文档占比；needs_ocr 打标。"""
    _scan_one(kb, tmp_path, "### 1.1 订单创建\n\n## 二级\n\n# 一级\n\n#### 四级\n")
    (tmp_path / "docs" / "engineering" / "scan.doc").write_bytes(b"\x00\x01binary")
    run("scan", str(tmp_path / "docs" / "engineering"), cwd=kb)
    run("cards", cwd=kb)
    assert run("assets", cwd=kb).returncode == 0
    t = (kb / "build" / "ASSETS.md").read_text(encoding="utf-8")
    assert "未认领 **2** 张 · 1 条候选待人审（按块：engineering 1，product 1）" in t, \
        "两张 staging 卡直读（owner 待审被 iter_cards 滤掉）；无正文 .doc 落首个块 product"
    assert "份文档落在无主块" in t and "**0/2** 份文档落在无主块" in t, "两份都在有主块，占比 0/2 也要明说"
    assert "⚠ 需 OCR（抽取失败，补旁车/OCR 后重跑 cards 可修）" in t, "0 候选清单按 needs_ocr 打标"
    g = kb / "knowledger.yaml"
    g.write_text(g.read_text(encoding="utf-8").replace("owners: [张三]", "owners: null"), encoding="utf-8")
    assert run("assets", cwd=kb).returncode == 0
    t = (kb / "build" / "ASSETS.md").read_text(encoding="utf-8")
    assert "**1/2** 份文档落在无主块" in t, "product 变无主后，落在其中的文档计入占比"


def test_activate_owner_gate_and_status_transition(kb: Path):
    """F8：draft→active 成功；非 owner 拒（ReviewDenied → rc=2）；active→active 报错；未审边给下一步提示。"""
    assert run("add", "--type", "Feature", "--id", "F-1", "--name", "示例", "--owner", "张三",
               "--block", "product", cwd=kb).returncode == 0
    r = run("activate", "F-1", "--by", "李四", cwd=kb)
    assert r.returncode == 2 and "owner" in (r.stdout + r.stderr), r.stdout + r.stderr
    card = next((kb / "blocks" / "product" / "feature").rglob("F-1.md"))
    assert "status: draft" in card.read_text(encoding="utf-8"), "被拒后 status 不得变"
    r = run("activate", "F-1", "--by", "张三", cwd=kb)
    assert r.returncode == 0 and "F-1 → active" in r.stdout, r.stdout + r.stderr
    assert "status: active" in card.read_text(encoding="utf-8")
    r = run("activate", "F-1", "--by", "张三", cwd=kb)
    assert r.returncode == 1 and "只允许 draft → active" in r.stdout, r.stdout


def test_activate_hints_unreviewed_edges(kb: Path):
    """F8：激活带未审边的卡 → 提示先 approve 或 check。"""
    assert run("add", "--type", "Module", "--id", "M-1", "--name", "模块", "--owner", "李四",
               "--block", "engineering", cwd=kb).returncode == 0
    card = next((kb / "blocks" / "engineering" / "module").rglob("M-1.md"))
    card.write_text(card.read_text(encoding="utf-8")
                    .replace("relates_to: []", "relates_to:\n  - rel: applies_to\n    to: EXAMPLE-001"),
                    encoding="utf-8")
    r = run("activate", "M-1", "--by", "李四", cwd=kb)
    assert r.returncode == 0 and "1 条未审边" in r.stdout and "approve" in r.stdout, r.stdout + r.stderr


def test_review_defs_and_edges_type_filter(kb: Path):
    """F9：--type 过滤 defs / edges；可多次传取并集；不传则不过滤。"""
    doc = _doc_card(kb, "D-X", "relates_to:\n  - rel: applies_to\n    to: EXAMPLE-001")
    doc.write_text(doc.read_text(encoding="utf-8").replace("status: active", "status: draft"), encoding="utf-8")
    ex = next((kb / "blocks").rglob("EXAMPLE-001.md"))
    f9 = kb / "blocks" / "product" / "feature" / "F-9.md"
    f9.parent.mkdir(parents=True, exist_ok=True)
    f9.write_text(ex.read_text(encoding="utf-8").replace("id: EXAMPLE-001", "id: F-9")
                  .replace("status: active", "status: draft"), encoding="utf-8")
    r = run("review", "defs", "--type", "Doc", cwd=kb)
    assert "D-X" in r.stdout and "F-9" not in r.stdout, r.stdout
    r = run("review", "defs", "--type", "Doc", "--type", "Feature", cwd=kb)
    assert "D-X" in r.stdout and "F-9" in r.stdout, "多次传取并集：" + r.stdout
    r = run("review", "edges", "--type", "Doc", cwd=kb)
    assert "D-X --applies_to--> EXAMPLE-001" in r.stdout, r.stdout
    r = run("review", "edges", "--type", "Feature", cwd=kb)
    assert "待审 0 条" in r.stdout, r.stdout
    r = run("review", "edges", cwd=kb)
    assert "待审 1 条" in r.stdout, "不传 --type 不过滤：" + r.stdout


def test_enum_prefix_stripped_but_dedup_keeps_original_titles(kb: Path):
    """F10：产出标题剥枚举前缀；去重按原文（同名不同号不丢候选）；非枚举数字开头不剥。"""
    text = "### 3.1 核心方法\n\n### 5.2 核心方法\n\n### 06-系统框架\n\n### 2024 年规划\n\n### 3D 模型\n\n### (1) 括号编号\n"
    cands = [c for c in extract_candidates(load(kb), text) if c["kind"] == "section"]
    assert [c["title"] for c in cands] == [
        "核心方法", "核心方法", "06-系统框架", "2024 年规划", "3D 模型", "括号编号"], \
        "6 条候选全保留（去重 key=原文）；产出剥前缀；06-/2024/3D 不剥"


_INSTANCE = Path("/Users/steptian/Documents/企业数字化/正也/会议/统一知识库落地清单/kbase-s2p")


@pytest.mark.skipif(not _INSTANCE.exists(), reason="实例仓不在本机")
def test_enum_prefix_zero_false_positives_on_instance_titles():
    """F10 验收（只读）：实例仓 raw/ 的 283 个真实 H3 标题——剥 230、误伤 0；
    「数字-章节码 / 年份开头 / 单位数字」类按构造不剥。2026-12-05 补字母枚举形态（A.2.1）后
    由 193 → 230，新增 37 条全为字母枚举（人工逐条看过，形态异常 0）。
    实例仓若更新，数字会大声失败提醒重新验证。"""
    import re
    h3 = re.compile(r"^###\s+(.+)$")
    from knowledger.ingest import ENUM_PREFIX
    titles = []
    for p in sorted((_INSTANCE / "raw").rglob("*")):
        if not p.is_file() or p.suffix not in {".md", ".txt", ".html", ".csv", ".json"}:
            continue
        if p.name.endswith((".docx.md", ".xlsx.md", ".doc.md", ".pdf.md")):
            continue
        if p.relative_to(_INSTANCE / "raw").parts[0] == "material":
            continue   # 素材区不进分母（与 cards/doc_files 同口径；S2' 落素材后 283→343 的差全在这里，2026-12-05 补）
        titles += [m.group(1).strip() for ln in p.read_text(encoding="utf-8", errors="ignore").splitlines()
                   if (m := h3.match(ln))]
    stripped = [ENUM_PREFIX.sub("", t, count=1) for t in titles]
    assert len(titles) == 283, f"基线漂移：现在 {len(titles)} 个标题，重新人工核验后更新数字"
    assert sum(1 for a, b in zip(titles, stripped, strict=True) if a != b) == 230, "剥离数变化需重新核验 0 误伤"
    assert all(stripped), "剥完不得为空"
    for t in titles:
        if re.match(r"^\d+-", t) or re.match(r"^\d{4}[ 年]", t) or re.match(r"^\d+(?:\.\d+)?[A-Za-z\u4e00-\u9fa5]", t):
            assert ENUM_PREFIX.sub("", t, count=1) == t, f"误伤：{t!r}"
