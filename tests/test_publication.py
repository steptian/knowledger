"""发布标记、快照完整性、读者视图与待复审局部隔离。"""
import json

from knowledger import compile as C, config


def test_verify_needs_complete_release(kb):
    cfg = config.load(kb)
    assert not C.publication(cfg, {})["ready"]
    assert C.build(cfg) == 0
    onto = json.loads((cfg.build / "ontology.json").read_text())
    state = C.publication(cfg, onto)
    assert state["ready"] and state["published_at"].endswith("+08:00")
    (cfg.build / "snapshot" / "_misc.md").write_text("残缺")
    assert not C.publication(cfg, onto)["ready"]
    assert C.check_cmd(cfg) == 1
    assert C.build(cfg) == 0
    (cfg.build / "SNAPSHOT.md").unlink()
    assert C.check_cmd(cfg) == 1


def test_pending_card_isolated_not_blocking(kb, monkeypatch):
    """待复审卡走局部隔离：不阻断发布，但 verify（快照同步口径）在重编前拦下。"""
    from knowledger import source_review
    cfg = config.load(kb)
    assert C.build(cfg) == 0
    onto = json.loads((cfg.build / "ontology.json").read_text())
    monkeypatch.setattr(source_review, "pending",
                        lambda cfg: [{"id": "EXAMPLE-001", "src": "raw/x.md", "reason": "原件已变"}])
    state = C.publication(cfg, onto, require_snapshot_sync=True)
    assert not state["ready"] and state["snapshot_stale"]
    assert state["isolated_ids"] == ["EXAMPLE-001"] and state["pending_count"] == 1
    result = C.recall_materials(cfg, onto, "", card_id="EXAMPLE-001")
    assert result["hits"][0]["status"] == "待复审" and not result["hits"][0]["published"]
    assert C.check_cmd(cfg) == 1
    assert C.build(cfg) == 0
    snap = (cfg.build / "SNAPSHOT.md").read_text()
    assert "待复审 1" in snap and "EXAMPLE-001" not in snap
    state = C.publication(cfg, json.loads((cfg.build / "ontology.json").read_text()))
    assert state["ready"] and state["pending_count"] == 1 and not state["snapshot_stale"]


def test_reader_sees_only_published_cards_and_failed_rebuild_closes_web(kb, tmp_path):
    from starlette.testclient import TestClient
    from knowledger.remote import admin_app, TokenStore
    cfg = config.load(kb)
    source = next(cfg.blocks_dir.rglob("EXAMPLE-001.md"))
    draft = source.with_name("DRAFT-001.md")
    draft.write_text(source.read_text().replace("EXAMPLE-001", "DRAFT-001")
                     .replace("active", "draft").replace("示例功能", "草稿内容"))
    assert C.build(cfg) == 0
    onto = json.loads((cfg.build / "ontology.json").read_text())
    assert C.recall_materials(cfg, onto, "草稿内容")["hits"][0]["published"] is False
    client = TestClient(admin_app(TokenStore(tmp_path / "tokens.json"), "adm", kb_root=str(kb)))
    assert client.post("/search/api/login", json={"token": "adm"}).status_code == 200
    assert client.get("/search/api/tree").json()["total"] == 1
    assert client.get("/search/api/card?id=DRAFT-001").status_code == 404
    assert client.post("/search/api/query", json={"q": "草稿内容"}).json()["hits"] == []
    assert "草稿内容" not in client.get("/map/").text
    source.write_text(source.read_text().replace("owner: 张三", "owner: 无此人"))
    assert C.build(cfg) == 1   # 关 3 失败 → 整库阻断：删快照、清发布标记
    onto = json.loads((cfg.build / "ontology.json").read_text())
    result = C.recall_materials(cfg, onto, "示例功能")
    assert result["hits"] and not result["publication"]["ready"]
    for endpoint in ("/search/api/tree", "/search/api/card?id=EXAMPLE-001", "/map/"):
        assert client.get(endpoint).status_code == 503
    assert client.post("/search/api/query", json={"q": "示例功能"}).status_code == 503


def test_single_card_change_isolated_end_to_end(kb):
    """单卡源变更：不重编 → 该卡实时隔离、其余照常（Web 200）；重编 → 隔离进快照；
    负责人确认 → 恢复展示且只见新版。原件缺失等门禁仍整库阻断（见上与 test_source_review）。"""
    from starlette.testclient import TestClient

    from conftest import run
    from knowledger.remote import TokenStore, admin_app

    src = kb.parent / "docs" / "engineering" / "rules.md"
    src.write_text("### 虚构样例甲版\n")

    def ok(*args):
        r = run(*args, cwd=kb)
        assert r.returncode == 0, r.stdout + r.stderr
        return r.stdout

    ok("scan", str(src.parent))
    ok("cards")
    cid = next((kb / "staging").glob("D-*.md")).stem
    ok("claim", cid, "--by", "李四")
    # 邻居边（Doc 卡 cites EXAMPLE-001，人审 ok）：验证隔离卡的 id 不从邻居卡快照行泄露
    card_path = next((kb / "blocks").rglob(cid + ".md"))
    card_path.write_text(card_path.read_text().replace(
        "relates_to: []", "relates_to:\n  - rel: cites\n    to: EXAMPLE-001"))
    ok("approve", cid, "cites", "EXAMPLE-001", "ok", "--by", "李四")
    ok("activate", cid, "--by", "李四")
    cfg = config.load(kb)
    assert C.build(cfg) == 0

    store = TokenStore(kb.parent / "tokens.json")
    client = TestClient(admin_app(store, "adm", kb_root=str(kb)))
    assert client.post("/search/api/login", json={"token": "adm"}).status_code == 200
    assert client.post("/search/api/query", json={"q": "虚构"}).json()["hits"][0]["id"] == cid

    # 源变更、未重跑 build → 该卡实时隔离，Web 全部 200，其余未变卡照常
    src.write_text("### 虚构样例乙版\n")
    ok("scan", str(src.parent))
    q = client.post("/search/api/query", json={"q": "虚构"}).json()
    assert q["hits"] == [] and q["publication"]["pending_count"] == 1
    tree = client.get("/search/api/tree").json()
    assert tree["total"] == 1 and tree["roots"][0]["id"] == "EXAMPLE-001"
    map_html = client.get("/map/")
    assert map_html.status_code == 200 and "示例功能" in map_html.text and cid not in map_html.text
    r = client.get("/search/api/card", params={"id": cid})
    assert r.status_code == 409 and r.json()["isolated"] is True and "复审" in r.json()["error"]

    # 读者材料口径：变动卡 待复审/未发布，其余 active 卡 published
    onto = json.loads((cfg.build / "ontology.json").read_text())
    result = C.recall_materials(cfg, onto, "示例功能")
    assert result["hits"][0]["published"] is True and result["publication"]["snapshot_stale"]
    assert run("verify", cwd=kb).returncode == 1   # 快照尚未同步隔离 → verify 拦下

    # 连续两次 cards + build：隔离进快照，drift 与 /tasks/ 待办不消失
    for _ in range(2):
        ok("cards")
        assert run("build", cwd=kb).returncode == 0
    snap = (cfg.build / "SNAPSHOT.md").read_text()
    misc = (cfg.build / "snapshot" / "_misc.md").read_text()
    assert "待复审 1" in snap
    assert cid not in snap and cid not in misc   # 隔离卡不进快照，邻居边行也不泄露其 id
    assert "EXAMPLE-001" in misc
    assert cid in ok("drift")
    tasks = client.get("/tasks/api/list").json()
    assert tasks["publication"]["ready"] and tasks["publication"]["pending_count"] == 1
    assert any(t["id"] == cid for t in tasks["tasks"])

    # 负责人确认乙版 → 恢复展示；只见乙版不见甲版
    preview = json.loads(ok("refresh", cid))
    assert "虚构样例甲版" in preview["before"] and "虚构样例乙版" in preview["after"]
    out = ok("refresh", cid, "--by", "李四", "--revision", preview["revision"])
    assert "已重新发布并恢复展示" in out and "草稿" not in out
    q = client.post("/search/api/query", json={"q": "虚构"}).json()
    assert q["hits"][0]["id"] == cid and "虚构样例乙版" in q["hits"][0]["candidates"]
    assert "虚构样例甲版" not in str(q)
    assert cid in (cfg.build / "snapshot" / "_misc.md").read_text()


def test_reverted_source_flags_stale_snapshot_and_restores_web(kb):
    """误改→build 隔离→原件被直接回退还原（未重编）：verify 必须检出离线快照缺卡，Web 实时恢复。"""
    from starlette.testclient import TestClient

    from conftest import run
    from knowledger.remote import TokenStore, admin_app

    src = kb.parent / "docs" / "engineering" / "rules.md"
    src.write_text("### 虚构样例甲版\n")
    for cmd in (("scan", str(src.parent)), ("cards",)):
        assert run(*cmd, cwd=kb).returncode == 0
    cid = next((kb / "staging").glob("D-*.md")).stem
    for cmd in (("claim", cid, "--by", "李四"), ("activate", cid, "--by", "李四"), ("build",)):
        assert run(*cmd, cwd=kb).returncode == 0
    # 误改并 build 局部隔离
    (kb / "raw/engineering/rules.md").write_text("### 误改内容\n")
    assert run("build", cwd=kb).returncode == 0
    assert cid not in (kb / "build/snapshot/_misc.md").read_text()
    # 直接把原件改回旧版（不重跑 build）
    (kb / "raw/engineering/rules.md").write_text("### 虚构样例甲版\n")
    cfg = config.load(kb)
    onto = json.loads((cfg.build / "ontology.json").read_text())
    st = C.publication(cfg, onto, require_snapshot_sync=True)
    assert not st["ready"] and st["snapshot_stale"] and "重新并入" in st["reason"]
    assert run("verify", cwd=kb).returncode == 1
    client = TestClient(admin_app(TokenStore(kb.parent / "tokens.json"), "adm", kb_root=str(kb)))
    assert client.post("/search/api/login", json={"token": "adm"}).status_code == 200
    assert cid in client.get("/map/").text
    assert client.post("/search/api/query", json={"q": "虚构样例甲版"}).json()["hits"][0]["id"] == cid
    # 重编后彻底同步
    assert run("build", cwd=kb).returncode == 0
    assert run("verify", cwd=kb).returncode == 0
    assert cid in (kb / "build/snapshot/_misc.md").read_text()
