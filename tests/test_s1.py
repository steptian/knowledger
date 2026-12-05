"""S1' 测试：核心表导入（import-table）+ 批量背书（approve --all）。

规格：docs/align-pipeline-design-v2.md §4 S1'、§3 J6/J8。验收点编号对应任务书 ①–⑨。
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from knowledger import fm
from knowledger.ingest import iter_xlsx_rows


def run(*args, cwd: Path):
    return subprocess.run([sys.executable, "-m", "knowledger.cli", *args], cwd=cwd, capture_output=True, text=True)


# 实例 yaml 要有这两个 core 类型（S0' 的 TypeSpec.core；required 带 version/sources 是 v2 §4 S1' 的要求）
CORE_TYPES = ("  BigFeature: { block: product, core: true, required: [name, owner, status, sources, version] }\n"
              "  SubFeature: { block: product, core: true, required: [name, owner, status, sources, version] }\n\n")


@pytest.fixture()
def kb(tmp_path: Path) -> Path:
    root = tmp_path / "kb"
    r = run("init", str(root), "--name", "t", cwd=tmp_path)
    assert r.returncode == 0, r.stderr
    y = root / "knowledger.yaml"
    y.write_text(y.read_text(encoding="utf-8").replace("# 关系名白名单", CORE_TYPES + "# 关系名白名单"),
                 encoding="utf-8")
    return root


HEADERS = ["功能ID", "父级ID", "层级", "功能编号", "一级系统", "二级模块", "三级功能", "四级功能",
           "功能名称", "性质（定制/通用）", "功能概述", "重点逻辑", "完整功能路径"]


def make_xlsx(path: Path, rows: list[list[str]], sheet: str = "S2P-PC端功能", headers=HEADERS) -> Path:
    """最小 xlsx 生成器（sharedStrings 方式，同 test_formats.make_xlsx 的形状）。"""
    import zipfile
    strings, idx, grid = [], {}, []
    for ri, row in enumerate([headers] + rows, 1):
        cells = []
        for ci, v in enumerate(row, 1):
            if v == "":
                continue   # 空格不产生 <c>，和真实导出一致
            if v not in idx:
                idx[v] = len(strings)
                strings.append(v)
            cells.append(f'<c r="{chr(64 + ci)}{ri}" t="s"><v>{idx[v]}</v></c>')
        grid.append(f'<row r="{ri}">{"".join(cells)}</row>')
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("xl/workbook.xml",
                   '<?xml version="1.0"?><workbook '
                   'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
                   'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets>'
                   f'<sheet name="{sheet}" sheetId="1" r:id="rId1"/></sheets></workbook>')
        z.writestr("xl/_rels/workbook.xml.rels",
                   '<?xml version="1.0"?><Relationships '
                   'xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                   '<Relationship Id="rId1" Target="worksheets/sheet1.xml"/></Relationships>')
        z.writestr("xl/sharedStrings.xml",
                   '<?xml version="1.0"?><sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                   + "".join(f"<si><t>{s}</t></si>" for s in strings) + "</sst>")
        z.writestr("xl/worksheets/sheet1.xml",
                   '<?xml version="1.0"?><worksheet '
                   'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                   f'<sheetData>{"".join(grid)}</sheetData></worksheet>')
    return path


def _row(fid, pid, lvl, name, ov="", lg=""):
    return [fid, pid, lvl, f"NO{fid}", "系统A", "模块B", "功能C", "功能D", name, "", ov, lg, "系统A / 模块B"]


# 5 行小表：L1 哨兵根 + L2/L3/L4 + 空概述 + 空逻辑 + 一组重名（400/500 同名「列表查询」）
TABLE_ROWS = [
    _row("100", "0", "1", "系统A"),
    _row("200", "100", "2", "模块B", ov="概述B", lg="逻辑B"),
    _row("300", "200", "3", "功能C"),                      # 概述/逻辑皆空 → 占位
    _row("400", "300", "4", "列表查询", lg="逻辑D"),        # 空概述
    _row("500", "100", "2", "列表查询", ov="概述E"),        # 空逻辑；与 400 重名
]


def _table(tmp_path: Path, rows=TABLE_ROWS, name="S2P功能点数据导出_20261124-测试.xlsx") -> Path:
    return make_xlsx(tmp_path / name, rows)


def _import(kb: Path, xlsx: Path, *extra):
    return run("import-table", str(xlsx), "--block", "product", "--owner", "张三", *extra, cwd=kb)


def _card(kb: Path, cid: str, t: str):
    return fm.read_card(kb / "blocks" / "product" / t.lower() / f"{cid}.md")


def _full_cycle(kb: Path, tmp_path: Path, rows=TABLE_ROWS) -> Path:
    """导入 → 批量背书 → check 全绿；返回 xlsx 路径。"""
    x = _table(tmp_path, rows)
    assert _import(kb, x).returncode == 0
    r = run("approve", "--block", "product", "--all", "--by", "张三", "--xlsx", str(x), cwd=kb)
    assert r.returncode == 0, r.stdout + r.stderr
    assert run("check", cwd=kb).returncode == 0
    return x


# ---------- ① 结构化读行：含 | 的单元格不串列 ----------

def test_iter_xlsx_rows_pipe_cell_does_not_break_columns(tmp_path: Path):
    """① 单元格含 `|`：dict 行按表头键控原样取出；管道表文本解析会错位，这里不经过它。"""
    x = _table(tmp_path, [_row("100", "0", "1", "名称|带竖线", ov="a|b|c")])
    rows = iter_xlsx_rows(x)
    assert rows[0]["功能名称"] == "名称|带竖线"
    assert rows[0]["功能概述"] == "a|b|c"
    assert len(rows[0]) == 13 and rows[0]["层级"] == "1" and rows[0]["父级ID"] == "0"


def test_iter_xlsx_rows_by_sheet_name_and_index(tmp_path: Path):
    """真实表有两张 sheet、表头不同——按序号或名字选；不存在的 sheet 要报错，不能静默给错表头。"""
    x = _table(tmp_path)
    assert iter_xlsx_rows(x, "S2P-PC端功能")[0]["功能ID"] == "100"
    with pytest.raises(ValueError):
        iter_xlsx_rows(x, "销讯通移动端功能")
    with pytest.raises(ValueError):
        iter_xlsx_rows(x, 2)


# ---------- ②③ 关 1：缺 version/sources 拦；纯数字 id 拦 ----------

def test_gate1_rejects_core_card_missing_version_or_sources(kb: Path):
    """② BigFeature required 里有 version 与 sources——漏写当天撞关 1。"""
    d = kb / "blocks" / "product" / "bigfeature"
    d.mkdir(parents=True)
    f = {"id": "F-9", "type": "BigFeature", "name": "缺字段的卡", "owner": "张三", "block": "product",
         "status": "active", "valid_from": "2026-01-01", "relates_to": []}
    (d / "F-9.md").write_text(fm.dump(dict(f, sources=[{"doc": "EXAMPLE-DOC", "version": 1}]), "## 定义\nx\n"), encoding="utf-8")
    (d / "F-8.md").write_text(fm.dump(dict(f, id="F-8", name="缺sources"), "## 定义\nx\n"), encoding="utf-8")   # 漏 sources 整个键
    r = run("check", cwd=kb)
    assert r.returncode == 1 and "缺 version" in r.stdout and "缺 sources" in r.stdout, r.stdout


def test_gate1_rejects_numeric_id(kb: Path):
    """③ 纯数字 id（含已 int 化的历史卡）被关 1 形状校验拦下。"""
    d = kb / "blocks" / "product" / "feature"
    d.mkdir(parents=True)
    f = {"id": 12345, "type": "Feature", "name": "数字id", "owner": "张三", "block": "product",
         "status": "active", "valid_from": "2026-01-01",
         "sources": [{"doc": "EXAMPLE-DOC", "version": 1}], "relates_to": []}
    (d / "12345.md").write_text(fm.dump(f, "## 定义\nx\n"), encoding="utf-8")
    r = run("check", cwd=kb)
    assert r.returncode == 1 and "id 形状非法: 12345" in r.stdout, r.stdout


# ---------- ④⑤ 导入：哨兵根无边；id 保持字符串且能被 approve/get/tree 命中 ----------

def test_import_sentinel_roots_and_green_pipeline(kb: Path, tmp_path: Path):
    """④ 哨兵父（'0'）不建边 → 无悬空，check/build 全绿；⑤ F-<id> 不被 int 化，approve/tree/get 都能命中。"""
    _full_cycle(kb, tmp_path)
    f100, body100 = _card(kb, "F-100", "bigfeature")
    assert f100.get("relates_to") in ([], "[]", None), "哨兵根不得有 contains 边"   # fm 对 `k: []` 回读是 "[]" 字符串，两者都算空
    assert f100["id"] == "F-100" and isinstance(f100["id"], str)   # ⑤：无 int 化
    assert f100["status"] == "active" and f100["row_sha"] and f100["version"] and f100["sources"]
    assert "主数据" not in body100   # 定义只来自概述/逻辑列，不掺路径列
    f300, body300 = _card(kb, "F-300", "subfeature")
    assert f300["type"] == "SubFeature" and "（源表未填）" in body300   # 概述+逻辑皆空 → 占位
    f200, _ = _card(kb, "F-200", "bigfeature")
    e = f200["relates_to"][0]
    assert e["from"] == "F-100" and e["review"] == "ok" and e["review_by"] == "张三"
    assert e["review_note"].startswith("batch:"), "批量背书 note 必须是证据指针"
    # ⑤：单条 approve 用 F-id 命中（已审边重签也照常落戳）；tree 输出 F-id
    r = run("approve", "F-500", "contains", "F-100", "ok", "--by", "张三", cwd=kb)
    assert r.returncode == 0, r.stdout + r.stderr
    t = run("review", "tree", "--block", "product", cwd=kb)
    assert t.returncode == 0 and "F-400" in t.stdout and "F-100" in t.stdout, t.stdout
    # ⑤：MCP get 命中 F-id（cfg 按 cwd 解析，测试进程里先清缓存）
    pytest.importorskip("mcp")
    from knowledger import mcp_server
    mp = pytest.MonkeyPatch()
    mp.setattr(mcp_server, "_cfg", None)
    mp.chdir(kb)
    try:
        out = json.loads(mcp_server.knowledger_get("F-400"))
    finally:
        mp.undo()
    assert out["ok"] and out["frontmatter"]["id"] == "F-400", out
    # build 也绿、无悬空
    b = run("build", cwd=kb)
    assert b.returncode == 0 and "[悬空]" not in b.stdout, b.stdout + b.stderr
    assert run("check", cwd=kb).returncode == 0


# ---------- ⑥⑦ 合并写：戳与定义的保留语义 ----------

def test_reimport_preserves_stamps_and_definitions(kb: Path, tmp_path: Path):
    """⑥ 重导保留 review 戳、不碰 ## 定义；--refresh-definitions 才覆盖。"""
    x = _full_cycle(kb, tmp_path)
    c300 = kb / "blocks" / "product" / "subfeature" / "F-300.md"
    c300.write_text(c300.read_text(encoding="utf-8").replace("（源表未填）", "人写的定义"), encoding="utf-8")
    r = _import(kb, x)
    assert r.returncode == 0 and "合并 5" in r.stdout and "待审边 0" in r.stdout, r.stdout
    f200, _ = _card(kb, "F-200", "bigfeature")
    e = f200["relates_to"][0]
    assert e["review"] == "ok" and e["review_by"] == "张三" and e["review_note"].startswith("batch:"), e
    _, body300 = _card(kb, "F-300", "subfeature")
    assert "人写的定义" in body300, "重导一律不碰 ## 定义"
    # --refresh-definitions：显式才覆盖
    assert _import(kb, x, "--refresh-definitions").returncode == 0
    _, body300 = _card(kb, "F-300", "subfeature")
    assert "人写的定义" not in body300 and "（源表未填）" in body300
    assert run("check", cwd=kb).returncode == 0, "全程戳有效，check 保持全绿"


def test_one_changed_row_reports_exactly_one_gate6(kb: Path, tmp_path: Path):
    """⑦ 只改一行重导 → 恰好 1 条关 6（靠边戳里的行 sha 判「仍有效」）；重背书后 note 带新行 sha。"""
    _full_cycle(kb, tmp_path)
    rows = [list(r) for r in TABLE_ROWS]
    rows[3][11] = "逻辑D改"   # 只改 F-400 的重点逻辑 → 行 sha 变
    x2 = make_xlsx(tmp_path / "S2P功能点数据导出_20261201-测试.xlsx", rows)   # 文件名带日期，证据指针能解析
    r = _import(kb, x2)
    assert r.returncode == 0 and "合并 5" in r.stdout and "待审边 1" in r.stdout, r.stdout
    f400, _ = _card(kb, "F-400", "subfeature")
    assert "review" not in f400["relates_to"][0], "行 sha 变了 → 旧戳剥掉，回到待审"
    assert f400["row_sha"] != _card(kb, "F-300", "subfeature")[0]["row_sha"]
    c = run("check", cwd=kb)
    assert c.returncode == 1 and c.stdout.count("关6") == 1, c.stdout
    # 重背书：note 带新行 sha，check 回绿
    a = run("approve", "--block", "product", "--all", "--by", "张三", "--xlsx", str(x2), cwd=kb)
    assert a.returncode == 0, a.stdout + a.stderr
    f400, _ = _card(kb, "F-400", "subfeature")
    assert f400["relates_to"][0]["review_note"].split(":")[2] == f400["row_sha"], "证据指针带该卡行 sha"
    assert run("check", cwd=kb).returncode == 0


# ---------- ⑧⑨ 批量不越界；换父 = 旧 wrong 新待审 ----------

def test_approve_all_scoped_to_block(kb: Path, tmp_path: Path):
    """⑧ --all 只签本块：engineering 块的待审边不被连带签掉。"""
    doc = kb / "blocks" / "engineering" / "doc" / "D-X.md"
    doc.parent.mkdir(parents=True)
    doc.write_text(fm.dump(
        {"id": "D-X", "type": "Doc", "name": "工程侧文档", "owner": "李四", "block": "engineering",
         "status": "active", "valid_from": "2026-01-01", "version": 1,
         "sources": [{"doc": "EXAMPLE-DOC", "version": 1}],
         "relates_to": [{"rel": "contains", "from": "EXAMPLE-001"}]}, "## 定义\nx\n"), encoding="utf-8")
    x = _table(tmp_path)
    assert _import(kb, x).returncode == 0
    assert run("approve", "--block", "product", "--all", "--by", "张三", "--xlsx", str(x), cwd=kb).returncode == 0
    fdx, _ = fm.read_card(doc)
    assert "review" not in fdx["relates_to"][0], "--all 不得越到别的块"
    r = run("review", "edges", "--block", "engineering", cwd=kb)
    assert "待审 1 条" in r.stdout, r.stdout


def test_reparent_marks_old_wrong_and_new_pending(kb: Path, tmp_path: Path):
    """⑨ 父节点变化：旧 contains 标 wrong（照 move 的做法），新 contains 待审；审完回绿。"""
    _full_cycle(kb, tmp_path)
    rows = [list(r) for r in TABLE_ROWS]
    rows[2][1] = "100"   # F-300 的父从 F-200 改到 F-100
    x2 = make_xlsx(tmp_path / "S2P功能点数据导出_20261201-测试.xlsx", rows)   # 文件名带日期，证据指针能解析
    r = _import(kb, x2)
    assert r.returncode == 0 and "待审边 1" in r.stdout, r.stdout
    f300, _ = _card(kb, "F-300", "subfeature")
    wrongs = [e for e in f300["relates_to"] if e.get("review") == "wrong"]
    pending = [e for e in f300["relates_to"] if "review" not in e]
    assert len(wrongs) == 1 and wrongs[0]["from"] == "F-200", f300["relates_to"]
    assert len(pending) == 1 and pending[0] == {"rel": "contains", "from": "F-100"}, f300["relates_to"]
    assert run("check", cwd=kb).returncode == 1, "换父后必须等背书，不能假绿"
    assert run("approve", "--block", "product", "--all", "--by", "张三", "--xlsx", str(x2), cwd=kb).returncode == 0
    assert run("check", cwd=kb).returncode == 0
    b = run("build", cwd=kb)
    assert b.returncode == 0, b.stdout + b.stderr


# ---------- 导入的护栏：缺列 / 非法行 / 未知类型 / 关 3 ----------

def test_import_missing_column_fails_without_writing(kb: Path, tmp_path: Path):
    """表头缺必填列 → 报错退出，一张卡都不写（单一来源单一格式，不做 --map）。"""
    hdr = [h for h in HEADERS if h != "功能名称"]
    rows = [r[:8] + [r[11]] for r in TABLE_ROWS]   # 9 列：掐掉 功能名称
    x = make_xlsx(tmp_path / "bad.xlsx", rows, headers=hdr)
    r = _import(kb, x)
    assert r.returncode == 1 and "缺必填列" in r.stdout and "功能名称" in r.stdout, r.stdout
    assert not list((kb / "blocks" / "product").rglob("F-*.md")), "校验失败不得写任何卡"


def test_import_rejects_bad_rows_and_unknown_type(kb: Path, tmp_path: Path):
    """空功能名 / 层级越界 / 悬空父 → 全量校验报错不写；实例没配 core 类型 → 指路。"""
    x = make_xlsx(tmp_path / "bad.xlsx", [_row("100", "0", "5", "层级5"), _row("200", "999", "2", "悬空父"),
                                          _row("300", "0", "1", "")])
    r = _import(kb, x)
    assert r.returncode == 1 and "层级不是 1–4" in r.stdout and "悬空父" in r.stdout and "功能名称为空" in r.stdout, r.stdout
    assert not list((kb / "blocks" / "product").rglob("F-*.md"))
    y = kb / "knowledger.yaml"
    y.write_text(y.read_text(encoding="utf-8").replace(CORE_TYPES, ""), encoding="utf-8")
    r2 = _import(kb, _table(tmp_path))
    assert r2.returncode == 1 and "BigFeature" in r2.stdout, r2.stdout


def test_gate3_blocks_non_owner_for_import_and_batch(kb: Path, tmp_path: Path):
    """关 3 同表：import --owner 与 approve --all --by 都必须是块 owner。"""
    x = _table(tmp_path)
    r = run("import-table", str(x), "--block", "product", "--owner", "李四", cwd=kb)
    assert r.returncode == 1 and "无 product 块写权" in r.stdout, r.stdout
    assert _import(kb, x).returncode == 0
    r2 = run("approve", "--block", "product", "--all", "--by", "李四", "--xlsx", str(x), cwd=kb)
    assert r2.returncode == 2 and "无权批量背书" in r2.stderr, r2.stderr
    assert run("approve", "--block", "product", "--all", "--by", "张三", "--xlsx", str(x), cwd=kb).returncode == 0


def test_batch_is_idempotent_and_note_matches_spec(kb: Path, tmp_path: Path):
    """重复 --all 不重签已审边；note 形状 = batch:<源表 sha8>:<行 sha>:<导出日期>（日期从文件名解析）。"""
    import hashlib
    x = _full_cycle(kb, tmp_path)
    f400, _ = _card(kb, "F-400", "subfeature")
    parts = f400["relates_to"][0]["review_note"].split(":")
    src8 = hashlib.sha256(x.read_bytes()).hexdigest()[:8]
    assert parts[0] == "batch" and parts[1] == src8 and parts[2] == f400["row_sha"] and parts[3] == "2026-11-24"
    r = run("approve", "--block", "product", "--all", "--by", "张三", "--xlsx", str(x), cwd=kb)
    assert r.returncode == 0 and "0 条 → ok" in r.stdout, r.stdout   # 幂等：0 条重签
    assert run("check", cwd=kb).returncode == 0


def test_reimport_keeps_human_stamp_when_row_unchanged(kb: Path, tmp_path: Path):
    """人工逐条审的戳（非 batch 形状）在行内容未变时重导不得被剥回待审——有效性口径看卡上的 row_sha。"""
    x = _full_cycle(kb, tmp_path)
    p = kb / "blocks" / "product" / "subfeature" / "F-400.md"
    f, body = fm.read_card(p)
    f["relates_to"][0]["review_note"] = "人工复核：父节点正确"
    p.write_text(fm.dump(f, body), encoding="utf-8")
    assert _import(kb, x).returncode == 0
    f2, _ = fm.read_card(p)
    assert f2["relates_to"][0]["review"] == "ok", "人工戳被重导剥掉了"
    assert f2["relates_to"][0]["review_note"] == "人工复核：父节点正确"


def test_batch_approve_only_signs_contains(kb: Path, tmp_path: Path):
    """--all 默认只签 contains：非 contains 的待审边（未来的对齐边）不得被顺带签掉。"""
    x = _full_cycle(kb, tmp_path)
    p = kb / "blocks" / "product" / "subfeature" / "F-400.md"
    f, body = fm.read_card(p)
    f["relates_to"].append({"rel": "applies_to", "to": "F-300"})
    p.write_text(fm.dump(f, body), encoding="utf-8")
    r = run("approve", "--block", "product", "--all", "--by", "张三", "--xlsx", str(x), cwd=kb)
    assert r.returncode == 0 and "0 条 → ok" in r.stdout, r.stdout
    f2, _ = fm.read_card(p)
    edge = [e for e in f2["relates_to"] if e.get("rel") == "applies_to"][0]
    assert edge.get("review") is None, "非 contains 边被 --all 签掉了"


def test_reimport_does_not_resurrect_human_wrong(kb: Path, tmp_path: Path):
    """人已判 wrong 的 contains 边：父节点未变时重导不得追加待审边（否则 --all 会把它翻回 ok）。"""
    x = _full_cycle(kb, tmp_path)
    p = kb / "blocks" / "product" / "subfeature" / "F-400.md"
    f, body = fm.read_card(p)
    f["relates_to"][0]["review"] = "wrong"
    f["relates_to"][0]["review_note"] = "人工否定：这个父节点不对"
    p.write_text(fm.dump(f, body), encoding="utf-8")
    assert _import(kb, x).returncode == 0
    f2, _ = fm.read_card(p)
    assert all(r.get("review") == "wrong" for r in f2["relates_to"] if r.get("rel") == "contains"), "wrong 被复活成待审"
    r = run("approve", "--block", "product", "--all", "--by", "张三", "--xlsx", str(x), cwd=kb)
    assert "0 条 → ok" in r.stdout, r.stdout
