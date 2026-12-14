"""远程 token 管理与角色门禁的最小自检（无框架，pytest 兼容）。"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from knowledger import compile as C, config, remote  # noqa: E402
from knowledger.remote import READONLY_ROLE, RoleGate, TokenStore, WRITE_TOOLS  # noqa: E402


def _status(gate: RoleGate, token: str | None, body: dict) -> int:
    """跑一次 ASGI 调用，返回 HTTP 状态码。"""
    seen: dict = {}

    async def app(scope, receive, send):
        seen["body"] = await receive()
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"{}"})

    gate.app = app

    async def receive():
        return {
            "type": "http.request",
            "body": json.dumps(body).encode(),
            "more_body": False,
        }

    async def send(message):
        if message["type"] == "http.response.start":
            seen["status"] = message["status"]

    headers = [(b"authorization", f"Bearer {token}".encode())] if token else []
    scope = {"type": "http", "method": "POST", "headers": headers, "path": "/mcp"}
    asyncio.run(gate(scope, receive, send))
    return seen.get("status", 0)


def _store(tmp_path) -> TokenStore:
    return TokenStore(tmp_path / "tokens.json")


def test_create_list_revoke(tmp_path):
    store = _store(tmp_path)
    t = store.create("张三", READONLY_ROLE)
    found = store.find(t.token)
    assert found is not None and found.name == "张三" and found.role == READONLY_ROLE
    assert len(store.list()) == 1
    # 落盘重载还在
    assert TokenStore(tmp_path / "tokens.json").find(t.token) is not None
    assert store.revoke(t.token) is True
    assert store.find(t.token) is None


def test_role_gate_blocks_write_for_readonly(tmp_path):
    store = _store(tmp_path)
    gate = RoleGate(app=None, store=store)
    ro = store.create("只读的人", READONLY_ROLE)
    full = store.create("有权限的人", "full")

    assert (
        _status(
            gate,
            ro.token,
            {"method": "tools/call", "params": {"name": "knowledger_approve"}},
        )
        == 403
    )
    assert (
        _status(
            gate,
            ro.token,
            {"method": "tools/call", "params": {"name": "knowledger_recall"}},
        )
        == 200
    )
    assert (
        _status(
            gate,
            full.token,
            {"method": "tools/call", "params": {"name": "knowledger_approve"}},
        )
        == 200
    )


def test_role_gate_rejects_unknown_token(tmp_path):
    store = _store(tmp_path)
    store.create("有人", READONLY_ROLE)
    gate = RoleGate(app=None, store=store)
    assert _status(gate, "not-a-real-token", {"method": "tools/list"}) == 401


def _js_of(html: str) -> str:
    import re

    return "\n".join(re.findall(r"<script>(.*?)</script>", html, re.S))


def test_all_pages_js_have_no_syntax_error(tmp_path):
    """每个内嵌脚本都要能解析——页面脚本坏掉时按钮全部失灵且不报错（2026-12-07 踩过两次）。"""
    import shutil
    import subprocess

    if not shutil.which("node"):
        import pytest

        pytest.skip("没装 node，跳过 JS 语法检查")
    tpl = Path(__file__).resolve().parents[1] / "src" / "knowledger" / "templates"
    pages = {
        name: _js_of((tpl / name).read_text(encoding="utf-8"))
        for name in ("admin.html", "search.html", "map.html", "tasks.html")
    }
    pages["common"] = _js_of((tpl / "common.js").read_text(encoding="utf-8"))
    for name, js in pages.items():
        f = tmp_path / f"{name}.js"
        f.write_text(js, encoding="utf-8")
        r = subprocess.run(["node", "--check", str(f)], capture_output=True, text=True)
        assert r.returncode == 0, f"{name}.js 语法错：{r.stderr[:400]}"


def test_admin_detail_accepts_truncated_token(tmp_path):
    """管理页列表只给截断值（ORupIDnq…npD0），点「复制」传回来的就是它——服务端要能认出来。"""
    from urllib.parse import quote

    from starlette.testclient import TestClient

    from knowledger.remote import admin_app

    store = _store(tmp_path)
    store.create("某人", READONLY_ROLE)
    client = TestClient(admin_app(store, "adm-secret"))
    client.post("/admin/api/login", json={"token": "adm-secret"})

    shown = client.get("/admin/api/tokens").json()["tokens"][0]["token"]
    assert "…" in shown, f"列表应该给截断值，实际 {shown!r}"

    r = client.get(f"/admin/api/tokens/{quote(shown)}")
    assert r.status_code == 200, r.text
    assert r.json()["token"] == store.list()[0].token


def test_brand_and_trust_fields_on_pages(tmp_path, kb):
    """多实例品牌名渲染（页面含 cfg.name，不含硬编码「正也知识库」）；
    map.html 自带与检索页对齐的可信查证字段（纠错信息、发布时间）。"""
    from starlette.testclient import TestClient

    from knowledger.remote import admin_app

    cfg = config.load(kb)
    assert C.build(cfg) == 0
    store = _store(tmp_path)
    client = TestClient(admin_app(store, "adm", kb_root=str(kb)))
    assert client.post("/search/api/login", json={"token": "adm"}).status_code == 200
    for path in ("/search/", "/tasks/", "/admin/", "/map/"):
        html = client.get(path).text
        assert "正也知识库" not in html
        assert f'<span class="dot">K</span>{cfg.name}</div>' in html
    map_html = client.get("/map/").text
    assert "复制纠错信息" in map_html and "发布时间" in map_html


def test_tampered_snapshot_blocks_web(tmp_path, kb):
    """快照被篡改仍是整库阻断：Web 503（局部隔离只豁免待复审，不豁免完整性）。"""
    from starlette.testclient import TestClient

    from knowledger.remote import admin_app

    cfg = config.load(kb)
    assert C.build(cfg) == 0
    store = _store(tmp_path)
    client = TestClient(admin_app(store, "adm", kb_root=str(kb)))
    assert client.post("/search/api/login", json={"token": "adm"}).status_code == 200
    assert client.get("/search/api/tree").status_code == 200
    (cfg.build / "snapshot" / "_misc.md").write_text("篡改")
    for endpoint in ("/search/api/tree", "/search/api/card?id=EXAMPLE-001", "/map/"):
        assert client.get(endpoint).status_code == 503
    assert client.post("/search/api/query", json={"q": "x"}).status_code == 503


def test_search_login_and_query(tmp_path, kb):
    """网页检索：用自己的 token 登录 → 搜到东西；错 token 不给进。"""
    from starlette.testclient import TestClient

    from knowledger.remote import admin_app

    store = _store(tmp_path)
    t = store.create("查知识的人", READONLY_ROLE)

    ex = next((kb / "blocks").rglob("EXAMPLE-001.md"))
    ex.write_text(ex.read_text().replace("示例功能", "费控系统"))
    assert C.build(config.load(kb)) == 0
    client = TestClient(admin_app(store, "adm-secret", kb_root=str(kb)))

    assert client.get("/search/").status_code == 200
    assert client.post("/search/api/query", json={"q": "费控"}).status_code == 401

    assert client.post("/search/api/login", json={"token": "wrong"}).status_code == 401
    r = client.post("/search/api/login", json={"token": t.token})
    assert r.status_code == 200, r.text

    r = client.post("/search/api/query", json={"q": "费控"})
    assert r.status_code == 200, r.text
    hits = r.json()["hits"]
    assert hits and hits[0]["name"] == "费控系统"

    # 撤销 token → 立刻不能用了
    store.revoke(t.token)
    assert client.post("/search/api/query", json={"q": "费控"}).status_code == 401


def test_search_accepts_admin_token(tmp_path, kb):
    """管理员自己也要能进检索页（admin token 不是 tokens.json 里的一枚）。"""
    from starlette.testclient import TestClient

    from knowledger.remote import admin_app

    store = _store(tmp_path)
    assert C.build(config.load(kb)) == 0
    client = TestClient(admin_app(store, "adm-secret", kb_root=str(kb)))

    assert (
        client.post("/search/api/login", json={"token": "adm-secret"}).status_code
        == 200
    )
    assert client.post("/search/api/query", json={"q": "x"}).status_code == 200
    assert client.get("/search/api/me").json()["name"] == "管理员"


def test_write_tools_list_is_stable():
    assert "knowledger_approve" in WRITE_TOOLS
    assert "knowledger_recall" not in WRITE_TOOLS


def test_session_cookie_roundtrip():
    secret = "admin-secret"
    sess = remote._make_session(secret)
    assert remote._check_session(secret, sess) is True
    assert remote._check_session("other-secret", sess) is False
    assert remote._check_session(secret, "garbage") is False


def test_admin_login_sets_cookie_and_api_uses_it(tmp_path):
    from starlette.testclient import TestClient

    from knowledger.remote import admin_app

    store = _store(tmp_path)
    app = admin_app(store, "adm-secret", public_url="https://kb.example.com/mcp")
    client = TestClient(app)

    assert client.get("/admin/api/tokens").status_code == 401
    assert client.post("/admin/api/login", json={"token": "wrong"}).status_code == 401

    r = client.post("/admin/api/login", json={"token": "adm-secret"})
    assert r.status_code == 200
    assert remote.SESSION_COOKIE in client.cookies

    r = client.get("/admin/api/tokens")
    assert r.status_code == 200
    assert r.json()["url"] == "https://kb.example.com/mcp"

    client.post("/admin/api/logout")
    assert client.get("/admin/api/tokens").status_code == 401


def test_admin_session_also_opens_search(tmp_path, kb):
    """在 /admin/ 登录一次，/search/ 与 /map/ 不用再登（同一套 cookie，路径全站）。"""
    from starlette.testclient import TestClient

    from knowledger.remote import admin_app

    store = _store(tmp_path)
    assert C.build(config.load(kb)) == 0
    client = TestClient(admin_app(store, "adm-secret", kb_root=str(kb)))

    assert (
        client.post("/admin/api/login", json={"token": "adm-secret"}).status_code == 200
    )
    # 管理端 cookie 直接可用于检索端
    me = client.get("/search/api/me")
    assert me.status_code == 200, me.text
    assert me.json()["name"] == "管理员"
    assert client.post("/search/api/query", json={"q": "x"}).status_code == 200
