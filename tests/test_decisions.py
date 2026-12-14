"""离线审核导出与增量导入。"""
import json
import shutil
import subprocess

import pytest

from knowledger.config import load
from knowledger.review import import_review
from knowledger.review_html import review_payload, write_review_html


@pytest.fixture
def review_cfg(kb):
    (kb / "staging" / "D-test.md").write_text(
        "---\nid: D-test\n---\n## 候选条目（2 条）\n1. • 甲\n2. • 乙\n", encoding="utf-8")
    return load(kb)


def test_merge_and_reject_conflicts(review_cfg, tmp_path):
    cfg = review_cfg
    data = review_payload(cfg)
    q1, q2 = data["cards"][0]["candidates"]
    path = tmp_path / "export.json"
    dst = cfg.ontology / "review-decisions.json"

    def submit(*items, by="小王", library=data["library"]):
        changes = {str(q["n"]): {k: q[k] for k in ("text", "fingerprint", "base")} |
                   {"by": by, "at": "2026-12-14", "verdict": "skip"} for q in items}
        path.write_text(json.dumps({"version": 2, "library": library,
                                   "decisions": {"D-test": changes}}), encoding="utf-8")
        return import_review(cfg, str(path))

    assert submit(q1, by=" ") == 1
    assert submit(q1, library="another") == 1
    assert submit(q1 | {"fingerprint": "changed"}) == 1
    assert not dst.exists()
    assert submit(q1) == submit(q1) == 0
    original = dst.read_bytes()
    assert submit(q2, q1, by="小张") == 1
    assert dst.read_bytes() == original
    assert submit(q2, by="小张") == 0
    records = json.loads(dst.read_bytes())["decisions"]["D-test"]
    assert records["1"]["by"] == "小王"
    assert records["2"]["by"] == "小张"
    refreshed = review_payload(cfg)["cards"][0]["candidates"][0]
    assert submit(refreshed, by="小李") == 0
    assert json.loads(dst.read_bytes())["history"][0]["record"]["by"] == "小王"
    dst.write_text("{broken", encoding="utf-8")
    assert submit(q2) == 1
    assert dst.read_text(encoding="utf-8") == "{broken"


@pytest.mark.skipif(not shutil.which("node"), reason="需要 Node 执行离线页脚本")
def test_page_undo_stale_and_export(review_cfg, tmp_path):
    cfg = review_cfg
    (cfg.ontology / "review-decisions.json").write_text(json.dumps(
        {"decisions": {"D-test": {"1": {"text": "不同内容", "verdict": "skip"}}}}), encoding="utf-8")
    js = write_review_html(cfg).read_text(encoding="utf-8").split("<script>")[1].split("</script>")[0]
    script = """
const assert=require("node:assert/strict");
const localStorage={getItem(){return null},setItem(){}}, confirm=()=>true;
const document={addEventListener(t,h){this.h=h},getElementById(){return {value:"甲方"}}};
""" + js.rstrip().removesuffix("render();") + """
render=()=>{};
assert.equal(filtered().length,2);
const press=key=>document.h({target:{},key});
press("1"); press("u");
assert.equal(filtered().length,2);
press("A");
assert.equal(filtered().length,0);
press("u");
assert.equal(filtered().length,2);
press("0");
document.createElement=()=>({click(){}});
URL.createObjectURL=b=>{b.text().then(t=>console.log(t));return "blob:test"};
download.call({});
"""
    result = subprocess.run(["node"], input=script, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    path = tmp_path / "export.json"
    path.write_text(result.stdout, encoding="utf-8")
    assert json.loads(result.stdout)["decisions"]["D-test"]["1"]["by"] == "甲方"
    assert import_review(cfg, str(path)) == 0
