"""S3' 测试：待归位 + 人工改挂 + 核心变更波及 + 版本取值约定。

规格：docs/align-pipeline-design-v2.md §4 S3'、§3 J7、§7 未决 3（本轮不做 core-manifest/core-diff）。
验收点编号对应任务书 ①–⑥。
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
from test_s1 import _row, make_xlsx

from knowledger import align, fm


def run(*args, cwd: Path):
    return subprocess.run([sys.executable, "-m", "knowledger.cli", *args], cwd=cwd, capture_output=True, text=True)


# ---------- 夹具 ----------

VERSIONS_ENUM_LINE = "versions_enum: [2020, 2024, 2026-未生效]\n"
XLSX = "S2P功能点数据导出_20261124-测试.xlsx"

ROWS1 = [
    _row("100", "0", "1", "系统A", ov="系统A概述"),
    _row("200", "100", "2", "客户档案", ov="客户档案概述"),
    _row("500", "200", "3", "拜访签到", ov="签到概述"),
    _row("600", "0", "1", "流向管理", ov="流向概述"),   # ③ 里删掉这行 → F-600 deprecated
]


def make_kb(tmp_path: Path, versions_enum: bool = False, name: str = "kb") -> Path:
    """init + core 两类型（core: true）+ market 块 + Article 外围类型 + relations 加 about。"""
    root = tmp_path / name
    r = run("init", str(root), "--name", "t", cwd=tmp_path)
    assert r.returncode == 0, r.stderr
    y = root / "knowledger.yaml"
    t = y.read_text(encoding="utf-8")
    t = t.replace("  marketing: { owners: null, hints: [文章, 关键字, 案例], default_type: Article }\n",
                  "  market:  { owners: [Rita], hints: [文章, 案例, 官网], default_type: Article }\n")
    t = t.replace("  Article: { block: marketing,   required: [title, owner, status, sources, reviewer] }",
                  "  BigFeature: { block: product, core: true, required: [name, owner, status, sources, version] }\n"
                  "  SubFeature: { block: product, core: true, required: [name, owner, status, sources, version] }\n"
                  "  Article:    { block: market,    required: [title, owner, status, sources, reviewer] }")
    t = t.replace("relations: [contains, applies_to, verified_by, cites, supersedes]",
                  "relations: [contains, applies_to, about]")
    if versions_enum:
        t += VERSIONS_ENUM_LINE
    else:   # 模板现在自带 versions_enum（Sol#3）：本夹具默认维持「无枚举」口径，显式传 True 才配
        t = t.replace("\nversions_enum: [2020, 2024, 2026-未生效]", "")
    y.write_text(t, encoding="utf-8")
    return root


@pytest.fixture()
def kb(tmp_path: Path) -> Path:
    return make_kb(tmp_path)


def import_core(kb: Path, tmp_path: Path, rows=ROWS1, approve: bool = True, extra_args=()) -> str:
    x = tmp_path / XLSX
    make_xlsx(x, rows)
    r = run("import-table", str(x), "--block", "product", "--owner", "张三", *extra_args, cwd=kb)
    assert r.returncode == 0, r.stdout + r.stderr
    if approve:
        r = run("approve", "--block", "product", "--all", "--by", "张三", "--xlsx", str(x), cwd=kb)
        assert r.returncode == 0, r.stdout + r.stderr
    return r.stdout


def make_material(tmp_path: Path, with_liuxiang: bool = False) -> Path:
    """真实外围素材的形状：01 文章目录。with_liuxiang 供 ③ 用（→ F-600 的 ok 边）。"""
    m = tmp_path / "material"
    d = m / "01_已发文章主稿"
    d.mkdir(parents=True)
    (d / "拜访签到怎么防作弊：五个卡点.md").write_text("拜访签到是药企销售管理的关键环节。", encoding="utf-8")
    (d / "行业展会观察记录.md").write_text("行业动态。", encoding="utf-8")
    (d / "客户档案管理实践.md").write_text("客户档案是主数据的底座。", encoding="utf-8")
    (d / "拜访签到防作弊操作指南.md").write_text("防作弊操作要点。", encoding="utf-8")
    if with_liuxiang:
        (d / "流向管理数据清洗实操.md").write_text("流向管理是数据底座。", encoding="utf-8")
    return m


def card_id_of(kb: Path, name: str) -> str:
    for p in sorted((kb / "blocks").rglob("*.md")):
        if fm.read_card(p)[0].get("name") == name:
            return str(fm.read_card(p)[0]["id"])
    raise AssertionError(f"没找到名为 {name} 的卡")


def card_path(kb: Path, cid: str) -> Path:
    hits = sorted((kb / "blocks").rglob(f"{cid}.md"))
    assert hits, f"没找到卡文件 {cid}"
    return hits[0]


def proposals(kb: Path) -> dict:
    return json.loads((kb / "ontology" / "align-proposals.json").read_text(encoding="utf-8"))


# ---------- ① 待归位清单 ----------

def test_unplaced_lists_no_ok_edge_cards_and_writes_md(kb: Path, tmp_path: Path):
    """① 无 ok 边指向核心卡的外围卡全列（active/draft 都算）+ unplaced.md 覆盖写 + 分类建议。"""
    import_core(kb, tmp_path)
    m = make_material(tmp_path)
    assert run("align", "--material", str(m), cwd=kb).returncode == 0
    assert run("align", cwd=kb).returncode == 0
    m1 = card_id_of(kb, "拜访签到怎么防作弊：五个卡点")
    m3 = card_id_of(kb, "客户档案管理实践")
    m4 = card_id_of(kb, "拜访签到防作弊操作指南")
    # m4：落边 + ok → 已归位，不应出现在清单
    assert run("align", "--apply", m4, "--to", "F-500", "--by", "Rita", cwd=kb).returncode == 0
    assert run("approve", m4, "about", "F-500", "ok", "--by", "Rita", cwd=kb).returncode == 0
    # m3：落边 + wrong → 被人 wrong 类
    assert run("align", "--apply", m3, "--to", "F-200", "--by", "Rita", cwd=kb).returncode == 0
    assert run("approve", m3, "about", "F-200", "wrong", "--by", "Rita", cwd=kb).returncode == 0
    r = run("unplaced", cwd=kb)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "3 张待归位" in r.stdout
    md = (kb / "ontology" / "unplaced.md").read_text(encoding="utf-8")
    assert m1 in md and "有强提议但未落边" in md                     # 有强提议但未落边
    assert "无提议" in md and "等核心扩" in md                        # m2 行业展会观察记录
    assert m3 in md and "被人 wrong" in md and "人工改挂" in md        # 被人 wrong
    assert m4 not in md                                              # ok 边 → 已归位
    # 重跑覆盖：归位 m1 后清单只剩 2 张
    assert run("align", "--apply", m1, "--to", "F-500", "--by", "Rita", cwd=kb).returncode == 0
    assert run("approve", m1, "about", "F-500", "ok", "--by", "Rita", cwd=kb).returncode == 0
    r = run("unplaced", cwd=kb)
    assert "2 张待归位" in r.stdout
    assert m1 not in (kb / "ontology" / "unplaced.md").read_text(encoding="utf-8")


def test_unplaced_note_weak_branch():
    """weak-only 提议的摘要 / 建议（合成 weak 提议难，直接测派生函数）。"""
    assert align._unplaced_note([{"to": "F-1", "weak": True, "score": 0.5}], []) == (
        "只有 weak 提议（bigram 兜底，不可信）", "人工改挂，或本轮就归待归位")
    assert align._unplaced_note([], []) == ("无提议", "等核心扩（本轮先归待归位）")


# ---------- ② 人工改挂（无提议卡 --apply --to） ----------

def test_manual_apply_writes_pending_edge_and_manual_decision(kb: Path, tmp_path: Path):
    """② 无提议卡 --apply --to <核心id>：当场算指纹、落待审边、decisions 记 manual；有提议卡行为不变。"""
    import_core(kb, tmp_path)
    m = make_material(tmp_path)
    assert run("align", "--material", str(m), cwd=kb).returncode == 0
    assert run("align", cwd=kb).returncode == 0
    m1 = card_id_of(kb, "拜访签到怎么防作弊：五个卡点")
    m2 = card_id_of(kb, "行业展会观察记录")
    assert m2 not in proposals(kb)["proposals"] or proposals(kb)["proposals"][m2] == []
    r = run("align", "--apply", m2, "--to", "F-500", "--by", "Rita", cwd=kb)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "待审" in r.stdout and "人工改挂" in r.stdout
    f, _ = fm.read_card(card_path(kb, m2))
    assert {"rel": "about", "to": "F-500"} in f["relates_to"]        # 待审边（无 review 戳）
    dec = proposals(kb)["decisions"][m2]["F-500"]
    assert dec["method"] == "manual" and dec["state"] == "CONFIRMED" and dec["dep_sha"]
    # 有提议的卡行为不变：--to 不在提议里 → 拒绝
    r = run("align", "--apply", m1, "--to", "F-600", "--by", "Rita", cwd=kb)
    assert r.returncode != 0 and "提议里没有" in r.stdout
    # 人工改挂的目标必须是存在的核心卡
    r = run("align", "--apply", m2, "--to", "F-999", "--by", "Rita", cwd=kb)
    assert r.returncode != 0 and "不是存在的核心卡" in r.stdout
    # 人工边照常人审 → check 全绿
    assert run("approve", m2, "about", "F-500", "ok", "--by", "Rita", cwd=kb).returncode == 0
    assert run("check", cwd=kb).returncode == 0


# ---------- ③ 核心变更波及：removed → deprecated + realign.md ----------

def test_removed_core_row_deprecates_card_and_writes_realign(kb: Path, tmp_path: Path):
    """③ 删行重导：该卡 deprecated（文件还在）、指向它的 ok 边进 realign.md、check/build 报指向已废弃不报悬空。"""
    import_core(kb, tmp_path)
    m = make_material(tmp_path, with_liuxiang=True)
    assert run("align", "--material", str(m), cwd=kb).returncode == 0
    assert run("align", cwd=kb).returncode == 0
    m5 = card_id_of(kb, "流向管理数据清洗实操")
    assert run("align", "--apply", m5, "--to", "F-600", "--by", "Rita", cwd=kb).returncode == 0
    assert run("approve", m5, "about", "F-600", "ok", "--by", "Rita", cwd=kb).returncode == 0
    # 删 600 行重导
    out = import_core(kb, tmp_path, rows=ROWS1[:3], approve=False)
    assert "1 张核心卡不在新表" in out and "deprecated" in out
    f600_path = kb / "blocks" / "product" / "bigfeature" / "F-600.md"
    assert f600_path.exists()                                        # 文件还在
    f600, _ = fm.read_card(f600_path)
    assert f600["status"] == "deprecated"
    realign = (kb / "ontology" / "realign.md").read_text(encoding="utf-8")
    assert m5 in realign and "F-600" in realign and "about" in realign
    b = run("build", cwd=kb)
    assert b.returncode == 0, b.stdout + b.stderr
    assert "[指向已废弃] 1 条" in b.stdout
    assert "悬空" not in b.stdout                                    # 不误报已废弃
    # 重导同一张表：F-600 仍不在表里，m5 的 ok 边还没改挂 → realign 清单照实重列（待办不丢）；不再重复标 deprecated
    out = import_core(kb, tmp_path, rows=ROWS1[:3], approve=False)
    assert "不在新表" not in out   # 已 deprecated 的不重复标
    assert m5 in (kb / "ontology" / "realign.md").read_text(encoding="utf-8")
    # 600 行回归新表：removed 0 → 旧 realign 清单清空（F-600 的 deprecated 不会复活，合并写保留 status）
    out = import_core(kb, tmp_path, rows=ROWS1, approve=False)
    assert "旧 realign 清单已清" in out
    assert "（无：没有 ok 边指向 removed / reparented 卡）" in (kb / "ontology" / "realign.md").read_text(encoding="utf-8")
    f600, _ = fm.read_card(f600_path)
    assert f600["status"] == "deprecated"


# ---------- ④ 版本取值约定 ----------

def test_versions_enum_gate_blocks_and_import_uses_last(tmp_path: Path):
    """④ 配了枚举：新卡 versions 取枚举最后一个，不在枚举被关 1 拦；没配枚举不拦（旧库兼容）。"""
    kbv = make_kb(tmp_path, versions_enum=True)
    import_core(kbv, tmp_path)
    f100_path = kbv / "blocks" / "product" / "bigfeature" / "F-100.md"
    f100, body = fm.read_card(f100_path)
    assert f100["versions"] == ["2026-未生效"]                        # 枚举最后一个，不是修订号 2026-11
    assert run("check", cwd=kbv).returncode == 0
    f100["versions"] = ["2023"]
    f100_path.write_text(fm.dump(f100, body), encoding="utf-8")
    r = run("check", cwd=kbv)
    assert r.returncode != 0 and "关1 versions 不在枚举" in r.stdout
    # 没配枚举：不拦，沿用旧值
    kb2 = make_kb(tmp_path, name="kb2")
    import_core(kb2, tmp_path)
    assert run("check", cwd=kb2).returncode == 0
    f100b, _ = fm.read_card(kb2 / "blocks" / "product" / "bigfeature" / "F-100.md")
    assert f100b["versions"] == ["2026-11"]


# ---------- ⑤ 核心扩了自动重试 ----------

def test_core_expansion_flags_new_proposal(kb: Path, tmp_path: Path):
    """⑤ 先 unplaced；核心表加一行使待归位卡获得提议 → 重跑 align 标新提议（json new + 清单 ★ + 清单行）。"""
    import_core(kb, tmp_path)
    m = make_material(tmp_path)
    assert run("align", "--material", str(m), cwd=kb).returncode == 0
    assert run("align", cwd=kb).returncode == 0                       # run1：首跑，不标 new
    m2 = card_id_of(kb, "行业展会观察记录")
    assert run("unplaced", cwd=kb).returncode == 0
    md1 = (kb / "ontology" / "unplaced.md").read_text(encoding="utf-8")
    assert m2 in md1 and "新提议" not in md1
    # 核心表加一行（行业展会）→ m2 获得强提议
    import_core(kb, tmp_path, rows=ROWS1 + [_row("700", "0", "1", "行业展会", ov="展会概述")], approve=False)
    r = run("align", cwd=kb)
    assert r.returncode == 0
    assert "1 张待归位出现新提议" in r.stdout
    plist = proposals(kb)["proposals"][m2]
    assert plist and plist[0]["to"] == "F-700" and plist[0]["new"] is True
    # 其它卡（上一版已有提议）不误标
    m1 = card_id_of(kb, "拜访签到怎么防作弊：五个卡点")
    assert all(not pr.get("new") for pr in proposals(kb)["proposals"][m1])
    # 清单里标「新提议」
    assert run("unplaced", cwd=kb).returncode == 0
    md2_lines = (kb / "ontology" / "unplaced.md").read_text(encoding="utf-8").splitlines()
    line = next(ln for ln in md2_lines if m2 in ln)
    assert "新提议" in line and "无提议" not in line


# ---------- ⑥ 根行改内容可见（复核 #6）+ 换父提示 ----------

def test_root_row_sha_change_warns_without_contains_edge(kb: Path, tmp_path: Path):
    """⑥ 改根行概述重导：row_sha 变但无 contains 边 → import 结尾提示；定义不被静默覆盖。"""
    import_core(kb, tmp_path)
    rows2 = [_row("100", "0", "1", "系统A", ov="系统A年度综述")] + ROWS1[1:]
    out = import_core(kb, tmp_path, rows=rows2, approve=False)
    assert "1 张卡 row_sha 变了但无 contains 边（根行）" in out
    f100, body = fm.read_card(kb / "blocks" / "product" / "bigfeature" / "F-100.md")
    assert "系统A概述" in body and "年度综述" not in body              # 未传 --refresh-definitions：定义不动
    # 显式 --refresh-definitions 时提示与覆盖各司其职
    out = import_core(kb, tmp_path, rows=rows2, approve=False,
                      extra_args=("--refresh-definitions",))
    assert "row_sha 变了但无 contains 边（根行）" not in out            # row_sha 已跟上一次，无变化
    _, body2 = fm.read_card(kb / "blocks" / "product" / "bigfeature" / "F-100.md")
    assert "年度综述" in body2


def test_reparented_core_row_prints_and_marks_edges(kb: Path, tmp_path: Path):
    """核心变更波及另一半：换父 → import 打印 N 张卡换父，旧边 wrong / 新边待审。"""
    import_core(kb, tmp_path)
    rows2 = ROWS1[:2] + [_row("500", "600", "3", "拜访签到", ov="签到概述"), ROWS1[3]]
    out = import_core(kb, tmp_path, rows=rows2, approve=False)
    assert "1 张卡换父" in out and "待重对齐" in out
    f500, _ = fm.read_card(kb / "blocks" / "product" / "subfeature" / "F-500.md")
    contains = [r for r in f500["relates_to"] if r.get("rel") == "contains"]
    old = next(r for r in contains if r.get("from") == "F-200")
    new = next(r for r in contains if r.get("from") == "F-600")
    assert old["review"] == "wrong" and "review_note" in old
    assert "review" not in new                                        # 新边待审


def test_reimport_does_not_deprecate_handmade_core_card(kb: Path, tmp_path: Path):
    """手工核心卡（knowledger add 建的，无 row_sha）不归表管：任何一次重导不得误标 deprecated。
    复审实测：BF-001/SF-001 两次复现误伤。"""
    import_core(kb, tmp_path)
    p = kb / "blocks" / "product" / "bigfeature" / "BF-001.md"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(fm.dump({"id": "BF-001", "type": "BigFeature", "name": "手工核心", "owner": "张三",
                          "block": "product", "status": "active", "valid_from": "2026-01-01",
                          "version": 1, "sources": [{"doc": "EXAMPLE-DOC", "version": 1}],
                          "relates_to": []}, "## 定义\n人手写的核心卡。\n"), encoding="utf-8")
    import_core(kb, tmp_path, approve=True)   # 原表原样重导
    f, _ = fm.read_card(p)
    assert f["status"] == "active", "手工核心卡被重导误标 deprecated"


def test_realign_includes_reparented_ok_edges(kb: Path, tmp_path: Path):
    """换父（reparented）的卡：指向它的 ok 边也进 realign.md（规格：removed ∪ reparented）。"""
    import_core(kb, tmp_path)
    m = make_material(tmp_path, with_liuxiang=True)
    run("align", "--material", str(m), cwd=kb)
    run("align", cwd=kb)
    m5 = card_id_of(kb, "流向管理数据清洗实操")
    assert run("align", "--apply", m5, "--to", "F-600", "--by", "Rita", cwd=kb).returncode == 0
    assert run("approve", m5, "about", "F-600", "ok", "--by", "Rita", cwd=kb).returncode == 0
    # 600 换父：父从 100 改到 200
    rows = [list(r) for r in ROWS1]
    rows[3][1] = "200"   # 600 行的父级ID
    import_core(kb, tmp_path, rows=rows, approve=True)
    realign = (kb / "ontology" / "realign.md").read_text(encoding="utf-8")
    assert m5 in realign and "F-600" in realign and "换父" in realign
