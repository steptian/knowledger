"""候选审核页（review_data / _candidates_with_ctx / review.html / open review）的回归测试。

来源：glm-5.3:high 复审报告 /tmp/kn-review2/review-glm.md 的 E 节最小测试集 + G1-G6 修复锁定。
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from knowledger.compile import _candidates_with_ctx, review_data
from knowledger.config import load
from knowledger.ingest import parse_candidates
from knowledger.review_html import write_review_html

from test_cli import API_DOC, run


def _stage_one_card(kb: Path) -> None:
    """fixture 库里放一张源文档并建卡，后续断言用。"""
    src = kb.parent / "docs" / "engineering" / "api.md"
    src.write_text(API_DOC, encoding="utf-8")
    run("scan", str(src.parent), cwd=kb)
    run("cards", cwd=kb)


def test_candidates_with_ctx_parses_and_bounds():
    """E1：候选区解析边界——区外不误收、闭合正确、行号 1-based 可反解、api 行不丢（G6）。"""
    body = [
        "---", "id: T-1", "---", "",
        "## 候选条目（3 条；人审后决定哪些升为实例）",
        "",
        "1. • 甲要点",
        "2. § 小节标题",
        "3. `GET /x` 接口行",
        "",
        "## 待验证 / 争议",
        "9. • 区外干扰行",
        "结束",
    ]
    cands = _candidates_with_ctx(body)
    assert [c["n"] for c in cands] == [1, 2, 3], "区外 9. 不得误收；api 行不得丢（G6）"
    assert [c["mark"] for c in cands] == ["•", "§", None]
    for c in cands:
        assert body[c["line"] - 1].endswith(c["text"]), "line 必须是 1-based 且可反解"
        assert any(c["text"] in x for x in c["ctx"]), "ctx 必须含候选行本身"
        assert len(c["ctx"]) <= 4
    # 前缀过宽回归（S6）：「候选条目附录」不得误开解析区
    assert _candidates_with_ctx(["## 候选条目附录", "1. • 假候选", "## 其他"]) == []


def test_candidates_with_ctx_matches_ingest_writer(kb: Path):
    """E2：双解析器同步——_candidates_with_ctx 计数 == 卡头声明的 N == parse_candidates。"""
    _stage_one_card(kb)
    checked = 0
    for f in (kb / "staging").glob("*.md"):
        text = f.read_text(encoding="utf-8")
        body = text.splitlines()
        mine = len(_candidates_with_ctx(body))
        header = next((int(m.group(1)) for line in body if (m := re.search(r"候选条目（(\d+) 条", line))), None)
        theirs = len(parse_candidates(text))
        assert mine == header == theirs, f"{f.name}: ctx={mine} header={header} parse={theirs}"
        checked += 1
    assert checked >= 1


def test_review_data_reads_decisions_and_tolerates_broken_json(kb: Path):
    """E3：decisions 读取 + 坏 JSON 容错（静默降级为空，不炸页面数据）。"""
    _stage_one_card(kb)
    cid = next((kb / "staging").glob("D-*.md")).stem
    dp = kb / "ontology" / "review-decisions.json"
    dp.write_text(json.dumps({"version": 1, "decisions": {cid: {"1": {"verdict": "skip", "reason": "r", "by": "t", "at": "now"}}}}, ensure_ascii=False), encoding="utf-8")
    assert review_data(load(kb))["decisions"][cid]["1"]["verdict"] == "skip"
    dp.write_text("{broken", encoding="utf-8")
    assert review_data(load(kb))["decisions"] == {}


def test_write_review_html_self_contained(kb: Path):
    """E4：自包含卖点——无占位残留、DATA 可解析、数据里的 </ 已转义、无外部 script src。"""
    _stage_one_card(kb)
    html = write_review_html(load(kb)).read_text(encoding="utf-8")
    assert "__DATA__" not in html and "__NAME__" not in html
    m = re.search(r"const DATA = (\{.*?\});\n", html, re.S)
    assert m, "DATA 内嵌缺失"
    payload = json.loads(m.group(1).replace("<\\/", "</"))
    assert payload["meta"]["candidates"] >= 1
    assert not re.search(r"<script[^>]*src=", html)


def test_open_review_generates_html_graph_requires_build(kb: Path):
    """E5：CLI 三分支——open review 现场生成不需要 build；open graph 无产物报错；open bogus 被 argparse 拒。"""
    _stage_one_card(kb)
    r = run("open", "review", cwd=kb)
    assert r.returncode == 0 and (kb / "build" / "review.html").exists()
    r = run("open", "graph", cwd=kb)
    assert r.returncode == 1 and "先 `knowledger build`" in r.stdout
    assert run("open", cwd=kb).returncode == 1
    assert run("open", "bogus", cwd=kb).returncode == 2


def test_review_html_undo_wiring_static():
    """E6：G1/G2 静态回归线——撤销必须是真删除 + 全局函数（两条低级 bug 各留一条静态防线）。"""
    tpl = (Path(__file__).resolve().parent.parent / "src/knowledger/templates/review.html").read_text(encoding="utf-8")
    assert "delete (local[" not in tpl, "G1：no-op 删除不得回流"
    assert "delete local[card][n]" in tpl, "G1 修复形态"
    assert "javascript:decide(" not in tpl, "G2：javascript:URI 不得引用局部变量"
    assert "function undoCur()" in tpl, "G2 修复形态：全局撤销函数"


def test_review_html_filter_ui_static():
    """状态过滤器回归：五态过滤按钮组 + f 键循环；单开关 ftoggle 不得回流。"""
    tpl = (Path(__file__).resolve().parent.parent / "src/knowledger/templates/review.html").read_text(encoding="utf-8")
    assert 'const FILTERS' in tpl and '"promote"' in tpl and '"skip"' in tpl and '"pending"' in tpl
    assert "ftoggle" not in tpl and "onlyOpen" not in tpl


def test_review_import_three_states(kb: Path, tmp_path: Path, monkeypatch):
    """review import 三态：合法导入落地并统计 / 坏 JSON 明确报错 / 无文件明确报错（NameError 回归）。"""
    from knowledger.review import import_review
    good = tmp_path / "good.json"
    good.write_text(json.dumps({"version": 1, "decisions": {"D-1": {"1": {"verdict": "promote", "by": "t", "at": "n"}}}}), encoding="utf-8")
    assert import_review(load(kb), str(good)) == 0
    landed = json.loads((kb / "ontology" / "review-decisions.json").read_text(encoding="utf-8"))
    assert landed["decisions"]["D-1"]["1"]["verdict"] == "promote"

    bad = tmp_path / "bad.json"
    bad.write_text("{broken", encoding="utf-8")
    assert import_review(load(kb), str(bad)) == 1
    missing = tmp_path / "nope.json"
    assert import_review(load(kb), str(missing)) == 1

    # Downloads 无文件的引导文案（monkeypatch home 到空目录，不碰真实 Downloads）
    monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path / "empty-home")
    (tmp_path / "empty-home").mkdir()
    (tmp_path / "kb" / "ontology").mkdir(parents=True, exist_ok=True)
    assert import_review(load(kb), None) == 1
