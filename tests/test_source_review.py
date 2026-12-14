import json

import pytest

from conftest import run


@pytest.fixture
def changed(kb):
    src = kb.parent / "docs/engineering/rules.md"
    src.write_text("### 虚构样例甲版\n")

    def ok(*args):
        r = run(*args, cwd=kb)
        assert r.returncode == 0, r.stdout + r.stderr
        return r.stdout

    ok("scan", str(src.parent))
    ok("cards")
    cid = next((kb / "staging").glob("D-*.md")).stem
    ok("claim", cid, "--by", "李四")
    ok("activate", cid, "--by", "李四")
    ok("build")
    src.write_text("### 虚构样例乙版\n")
    ok("scan", str(src.parent))
    return kb, cid, ok


def test_reindex_never_clears_review(changed):
    kb, cid, ok = changed
    for _ in range(2):
        ok("cards")
        assert cid in ok("drift")
        assert not list((kb / "staging").glob("D-*.md"))
        assert (
            run("build", cwd=kb).returncode == 0
        )  # 待复审不阻断整库：局部隔离后照常发布
        snap = (kb / "build/SNAPSHOT.md").read_text()
        assert "待复审 1" in snap and cid not in snap
        assert run("verify", cwd=kb).returncode == 0
    preview = json.loads(ok("refresh", cid))
    assert "虚构样例甲版" in preview["before"] and "虚构样例乙版" in preview["after"]
    assert run(
        "refresh", cid, "--by", "张三", "--revision", preview["revision"], cwd=kb
    ).returncode
    out = ok("refresh", cid, "--by", "李四", "--revision", preview["revision"])
    assert (
        "已重新发布并恢复展示" in out and "草稿" not in out
    )  # active 卡不再误说「草稿仍需激活」
    assert "变化 0" in ok("drift")
    ok("verify")
    assert "虚构样例乙版" in str(json.loads(ok("recall", "虚构样例乙版"))["hits"])
    assert "虚构样例甲版" not in str(json.loads(ok("recall", "虚构样例甲版"))["hits"])
    assert cid in (kb / "build/snapshot/_misc.md").read_text()


def test_web_review_guards_and_stale_preview(changed):
    pytest.importorskip("starlette")
    from starlette.testclient import TestClient

    from knowledger.remote import TokenStore, search_app

    kb, cid, ok = changed
    ok("cards")
    store = TokenStore(kb.parent / "tokens.json")
    client = TestClient(search_app(store, "test-only", kb))
    url = "/tasks/api/"
    assert client.get(url + "list").status_code == 401

    def login(name, role):
        t = store.create(name, role)
        assert client.post("/search/api/login", json={"token": t.token}).is_success

    login("李四", "readonly")
    assert client.get(url + "list").json()["tasks"] == []
    assert client.post(url + "confirm", json={}).status_code == 403
    login("张三", "full")
    assert client.get(url + "preview", params={"id": cid}).status_code == 409
    login("李四", "full")
    data = client.get(url + "list").json()
    assert data["tasks"][0]["can_review"]
    assert data["publication"]["ready"] and data["publication"]["snapshot_stale"]
    assert data["publication"]["pending_count"] == 1

    def preview():
        return client.get(url + "preview", params={"id": cid}).json()["revision"]

    old = preview()
    (kb / "raw/engineering/rules.md").write_text("### 虚构样例丙版\n")
    assert (
        client.post(url + "confirm", json={"id": cid, "revision": old}).status_code
        == 409
    )
    ok("cards")
    res = client.post(url + "confirm", json={"id": cid, "revision": preview()})
    assert res.json()["publication"]["ready"], res.text
    assert "已重新发布并恢复展示" in res.json()["message"]
    assert client.get(url + "list").json()["tasks"] == []
    hits = client.post("/search/api/query", json={"q": "虚构样例丙版"}).json()["hits"]
    assert hits[0]["id"] == cid and "虚构样例丙版" in hits[0]["candidates"]


def test_review_without_rescan_and_sidecar(changed):
    kb, cid, ok = changed
    preview = json.loads(ok("refresh", cid))
    ok("refresh", cid, "--by", "李四", "--revision", preview["revision"])
    assert "变化 0" in ok("drift")
    (kb / "raw/engineering/rules.md.md").write_text("### 虚构样例旁车修订\n")
    assert cid in ok("drift")
    preview = json.loads(ok("refresh", cid))
    assert "旁车修订" in preview["after"]
    ok("refresh", cid, "--by", "李四", "--revision", preview["revision"])
    from knowledger.fm import read_card

    f, _ = read_card(next((kb / "blocks").rglob(cid + ".md")))
    assert len(f["source_reviews"]) == 2
    assert f["source_reviews"][1]["by"] == "李四"
    assert "变化 0" in ok("drift")


def test_legacy_source_marker_and_missing_source(changed):
    kb, cid, ok = changed
    path = next((kb / "blocks").rglob(cid + ".md"))
    path.write_text(
        "".join(
            line
            for line in path.read_text().splitlines(True)
            if not line.startswith(("source_sha:", "sidecar_sha:"))
        )
    )
    ok("cards")
    assert cid in ok("drift")
    data = json.loads(ok("refresh", cid))
    ok("refresh", cid, "--by", "李四", "--revision", data["revision"])
    (kb / "raw/engineering/rules.md").unlink()
    ok("cards")
    assert "消失 1" in ok("drift")
    assert run("build", cwd=kb).returncode == 1
    assert "原件缺失" in run("refresh", cid, cwd=kb).stderr
