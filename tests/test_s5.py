"""S6 测试：待办总览页的五工位横幅（build/graph.html 顶部静态横幅）。

规格：docs/align-pipeline-design-v2.md §4 S6 + 任务书。验收点：横幅存在且五格齐全、
数字与夹具一致、「你在这」= 第一个未完成工位（有待归位→③，全清不标）、
无 manifest / 无快照容错不崩、graph.json 注入不被破坏、无外部资源引用。
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

import pytest
from test_s3 import import_core, make_kb

from knowledger import compile as C
from knowledger import fm, graph_html
from knowledger.config import load as load_cfg


def run(*args, cwd: Path):
    return subprocess.run([sys.executable, "-m", "knowledger.cli", *args], cwd=cwd, capture_output=True, text=True)


def article(kb: Path, cid: str, name: str, status: str, to: str | None = None) -> Path:
    """blocks/market/article/ 下一张外围卡：无 ok 边 → 待归位；给 to 则带一条待审 about 边（可 approve）。"""
    p = kb / "blocks" / "market" / "article" / f"{cid}.md"
    p.parent.mkdir(parents=True, exist_ok=True)
    f = {"id": cid, "type": "Article", "name": name, "owner": "Rita", "block": "market",
         "status": status, "title": name, "reviewer": "Rita", "valid_from": "2026-01-01",
         "sources": [{"doc": f"material/{name}.md", "version": "2026-01"}],
         "relates_to": [{"rel": "about", "to": to}] if to else []}
    p.write_text(fm.dump(f, f"## 定义\n{name} 的定义。\n\n## 待验证 / 争议\n无\n"), encoding="utf-8")
    return p


def build(kb: Path) -> str:
    r = run("build", cwd=kb)
    assert r.returncode == 0, r.stdout + r.stderr
    return (kb / "build" / "graph.html").read_text(encoding="utf-8")


def cells(html: str) -> list[str]:
    return re.split(r'<div class="st-cell', html)[1:]


def here(html: str) -> str:
    hits = [c for c in cells(html) if "▲ 你在这" in c]
    assert len(hits) == 1, f"「你在这」应恰好标一格，得到 {len(hits)}"
    return hits[0]


@pytest.fixture()
def kb(tmp_path: Path) -> Path:
    """init + 导入 4 张核心卡（contains 已批量背书）+ 1 active 外围 + 1 draft 外围（均无 ok 边）。"""
    root = make_kb(tmp_path)
    import_core(root, tmp_path)
    article(root, "A-ACT", "拜访签到防作弊五卡点", "active")
    article(root, "A-DRF", "行业展会观察记录", "draft")
    return root


def test_banner_five_cells_numbers_you_here(kb: Path):
    """横幅存在、五格齐全、数字与夹具一致；有待归位 → 「你在这」标 ③；无外部资源引用。"""
    html = build(kb)
    assert '<div class="stations">' in html and len(cells(html)) == 5
    for name in ("① 汇集", "② 切片+提议", "③ 对齐", "④ 编译", "⑤ 开放"):
        assert name in html
    # 没跑过 cards（无 manifest）→ ①② 的 manifest 数字显示「—」，不崩
    assert "raw —" in html and "上次 scan —" in html and "候选 —" in html
    assert "待审边 0" in html                                  # contains 已批量背书
    assert "已对齐 0 · 待归位 2" in html                        # 2 张外围（active+draft）全无 ok 边
    assert "待审对齐 0" in html
    assert "快照 6 张" in html and "build ✓" in html            # 5 核心（4 导入+样例卡）+ 1 active 外围；draft 不进快照
    assert "MCP 本地 ✓" in html and "远程 ✗" in html
    assert "③ 对齐" in here(html)
    assert 'src="http' not in html and 'href="http' not in html   # 零外部资源


def test_banner_all_clear_no_marker(kb: Path):
    """外围全部归位（ok 边）→ 已对齐 2 · 待归位 0，已编译且不 stale → 不标「你在这」。"""
    for cid, name, status, to in (("A-ACT", "拜访签到防作弊五卡点", "active", "F-500"),
                                  ("A-DRF", "行业展会观察记录", "draft", "F-200")):
        article(kb, cid, name, status, to=to)
        r = run("approve", cid, "about", to, "ok", "--by", "Rita", cwd=kb)
        assert r.returncode == 0, r.stdout + r.stderr
    html = build(kb)
    assert "已对齐 2 · 待归位 0" in html and "待审对齐 0" in html
    assert "▲ 你在这" not in html


def test_banner_manifest_numbers_and_stale(kb: Path, tmp_path: Path):
    """scan+cards 后 ①② 出真数字；待认领>0 = stale → 「你在这」移到 ④。"""
    for cid, name, status, to in (("A-ACT", "拜访签到防作弊五卡点", "active", "F-500"),
                                  ("A-DRF", "行业展会观察记录", "draft", "F-200")):
        article(kb, cid, name, status, to=to)
        r = run("approve", cid, "about", to, "ok", "--by", "Rita", cwd=kb)
        assert r.returncode == 0, r.stdout + r.stderr
    docs = tmp_path / "feed"
    docs.mkdir()
    (docs / "a.md").write_text("## 定义段\n### 卡点一\n- **卡点一**：说明\n### 卡点二\n- **卡点二**：说明\n", encoding="utf-8")
    (docs / "b.md").write_text("## 定义段\n### 话术一\n- **话术一**：说明\n", encoding="utf-8")
    assert run("scan", str(docs), cwd=kb).returncode == 0
    assert run("cards", cwd=kb).returncode == 0
    mp = json.loads((kb / "ontology" / "raw_manifest.json").read_text(encoding="utf-8"))
    html = build(kb)
    assert f"raw {mp['docs']} 份" in html and mp["docs"] == 2
    assert f"候选 {mp['candidates']} 条" in html
    assert re.search(r"上次 scan \d{4}-\d{2}-\d{2}", html)
    assert "待认领 2" in html                                   # staging 2 张无主 = stale
    assert "④ 编译" in here(html)


def test_banner_fallbacks_no_manifest_no_snapshot(tmp_path: Path):
    """没跑过 cards（无 manifest）且没 build 过（无 SNAPSHOT）：①②「—」、④「未编译」，你在这=④，不崩。"""
    root = make_kb(tmp_path, name="kb2")
    (root / "build").mkdir()
    cfg = load_cfg(root)
    C.write_graph(cfg, C.extract(cfg))
    graph_html.write_html(cfg)
    html = (cfg.build / "graph.html").read_text(encoding="utf-8")
    assert len(cells(html)) == 5
    assert "raw —" in html and "候选 —" in html and "上次 scan —" in html
    assert "未编译" in html and "已对齐 0 · 待归位 0" in html
    assert "④ 编译" in here(html)


def test_graph_json_payload_intact(kb: Path):
    """加横幅不破坏原有注入：graph.json 节点/边/待认领不变，页面 JSON payload 仍可解析。"""
    html = build(kb)
    g = json.loads((kb / "build" / "graph.json").read_text(encoding="utf-8"))
    assert len(g["nodes"]) == 7 and len(g["edges"]) == 2 and g["unclaimed"] == []
    assert len(g["stations"]["stations"]) == 5 and g["stations"]["you"] == 2
    m = re.search(r'<script id="data" type="application/json">(.*?)</script>', html, re.S)
    assert m, "JSON payload 注入丢失"
    data = json.loads(m.group(1))
    assert len(data["nodes"]) == 7 and data["stations"]["you"] == 2


def test_banner_snapshot_count_matches_header_with_deprecated(kb: Path):
    """④ 的快照数与 SNAPSHOT 头部一致——有 deprecated 卡时不得多扣一次（复审：曾 5→4）。"""
    import re
    p = next((kb / "blocks" / "product").rglob("F-200.md"))
    f, body = fm.read_card(p)
    f["status"] = "deprecated"
    p.write_text(fm.dump(f, body), encoding="utf-8")
    assert run("build", cwd=kb).returncode == 0
    idx = (kb / "build" / "SNAPSHOT.md").read_text(encoding="utf-8")
    m = re.search(r"快照 (\d+) 张（排除 draft \d+ / deprecated (\d+)）", idx)
    assert m and int(m.group(2)) == 1
    g = (kb / "build" / "graph.json").read_text(encoding="utf-8")
    st = [s for s in json.loads(g)["stations"]["stations"] if s["name"].startswith("④")]
    assert st[0]["big"] == f"快照 {m.group(1)} 张", f"横幅 {st[0]['big']} ≠ 快照头部 {m.group(1)}"


def test_build_does_not_rewrite_unplaced_md(kb: Path):
    """build 不得改写入库的 ontology/unplaced.md（复审：MCP build 也会触发，入库文件被刷时间戳）。"""
    up = kb / "ontology" / "unplaced.md"
    assert run("unplaced", cwd=kb).returncode == 0
    before = up.stat().st_mtime_ns
    import time
    time.sleep(0.01)
    assert run("build", cwd=kb).returncode == 0
    assert up.stat().st_mtime_ns == before, "build 改写了 ontology/unplaced.md"
