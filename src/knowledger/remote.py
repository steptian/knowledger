"""remote.py — 远程 MCP 的 token 管理与角色门禁（S5）。

两件事：
1. **token 存储**：tokens.json（名字 / 角色 / 令牌），支持签发、列出、撤销。
2. **角色门禁**：readonly 令牌只能调只读工具；写工具（approve/claim/activate/…）直接拦掉。

另附一个**只监听 127.0.0.1** 的管理界面（签发 / 列出 / 撤销），走 SSH 隧道访问，不出公网。

ponytail: 没用 OAuth/JWT——单租户自用场景，一个随机串 + 角色字段够了；
要对接企业 SSO 再换（届时只需替换 TokenStore.find 的鉴权逻辑）。
"""
from __future__ import annotations

import hashlib
import json
import re
import secrets
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path

# 写工具 = 会改知识库或产物。readonly 令牌一律拒绝。
WRITE_TOOLS = frozenset({
    "knowledger_approve", "knowledger_claim", "knowledger_move",
    "knowledger_set_definition", "knowledger_add_card",
    "knowledger_activate", "knowledger_build",
})

READONLY_ROLE = "readonly"
FULL_ROLE = "full"
ROLES = (READONLY_ROLE, FULL_ROLE)


@dataclass
class Token:
    token: str
    name: str
    role: str
    created: str

    def public(self) -> dict:
        """给管理界面看：只露前缀，不给全串。"""
        d = asdict(self)
        d["token"] = self.token[:8] + "…" + self.token[-4:]
        return d


class TokenStore:
    """tokens.json 的读写。文件权限 600（只有属主能读）。"""

    def __init__(self, path: Path | str):
        self.path = Path(path)
        self._tokens: dict[str, Token] = {}
        self._mtime = 0.0
        self.load()

    def load(self) -> None:
        self._tokens = {}
        try:
            self._mtime = self.path.stat().st_mtime
        except OSError:
            self._mtime = 0.0
        if not self.path.exists():
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return
        for row in data.get("tokens", []):
            try:
                t = Token(str(row["token"]), str(row.get("name", "")), str(row.get("role", READONLY_ROLE)),
                          str(row.get("created", "")))
            except KeyError:
                continue
            self._tokens[t.token] = t

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(
            {"tokens": [asdict(t) for t in self._tokens.values()]},
            ensure_ascii=False, indent=1), encoding="utf-8")
        self.path.chmod(0o600)

    def create(self, name: str, role: str = READONLY_ROLE) -> Token:
        if role not in ROLES:
            raise ValueError(f"role 只能是 {'/'.join(ROLES)}")
        t = Token(secrets.token_urlsafe(32), name, role, datetime.now().isoformat(timespec="seconds"))
        self._tokens[t.token] = t
        self.save()
        return t

    def revoke(self, token: str) -> bool:
        if token in self._tokens:
            del self._tokens[token]
            self.save()
            return True
        return False

    def find(self, token: str) -> Token | None:
        self._reload_if_changed()
        return self._tokens.get(token)

    def _reload_if_changed(self) -> None:
        """文件被管理界面/CLI 改了 → 重新读（否则新签发的 token 要重启服务才生效）。"""
        try:
            mtime = self.path.stat().st_mtime
        except OSError:
            return
        if mtime != self._mtime:
            self.load()

    def list(self) -> list[Token]:
        self._reload_if_changed()
        return list(self._tokens.values())


def bearer(scope) -> str:
    hdrs = {k.lower(): v for k, v in (scope.get("headers") or [])}
    auth = hdrs.get(b"authorization", b"").decode()
    return auth[7:].strip() if auth.startswith("Bearer ") else ""


class RoleGate:
    """ASGI 中间件：验 token → 定角色 → readonly 拦写工具。

    ponytail: 直接读 POST body 判 tools/call，不去改 SDK 的工具注册表——
    注册表是全局的，按请求过滤得自己实现一遍分发，收益不大。
    """

    def __init__(self, app, store: TokenStore):
        self.app, self.store = app, store

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        tok = self.store.find(bearer(scope))
        if not tok:
            return await self._deny(send, 401, "unauthorized")
        body = b""
        if scope.get("method") == "POST":
            chunks, more = [], True
            while more:
                msg = await receive()
                chunks.append(msg.get("body", b""))
                more = msg.get("more_body", False)
            body = b"".join(chunks)
        if tok.role == READONLY_ROLE:
            try:
                data = json.loads(body) if body else None
            except json.JSONDecodeError:
                data = None
            if isinstance(data, dict) and data.get("method") == "tools/call":
                name = (data.get("params") or {}).get("name")
                if name in WRITE_TOOLS:
                    return await self._deny(send, 403, f"只读令牌不能调用写工具 {name}")
        sent = False

        async def replay():
            nonlocal sent
            if not sent:
                sent = True
                return {"type": "http.request", "body": body, "more_body": False}
            return await receive()

        return await self.app(scope, replay, send)

    @staticmethod
    async def _deny(send, status: int, msg: str):
        payload = json.dumps({"jsonrpc": "2.0", "error": {"code": -32001, "message": msg}},
                             ensure_ascii=False).encode()
        await send({"type": "http.response.start", "status": status,
                    "headers": [(b"content-type", b"application/json")]})
        await send({"type": "http.response.body", "body": payload})


# ---------------- 管理界面（只绑 127.0.0.1） ----------------

# favicon：内联 SVG data URI（零文件、零路由；现代浏览器都认）
FAVICON_SVG = (
    "<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'>"
    "<rect width='32' height='32' rx='7' fill='#23201C'/>"
    "<rect x='7' y='9' width='18' height='3.2' rx='1.6' fill='#E8A33D'/>"
    "<rect x='7' y='14.4' width='13' height='3.2' rx='1.6' fill='#F0E6D2'/>"
    "<rect x='7' y='19.8' width='8' height='3.2' rx='1.6' fill='#F0E6D2' opacity='.7'/>"
    "</svg>"
)


TPL = Path(__file__).parent / "templates"


def _tpl(name: str) -> str:
    """读模板（带缓存）：页面 HTML 放独立文件，避免在 Python 字符串里拼 JS（引号地狱）。"""
    return (TPL / name).read_text(encoding="utf-8")


def page(name: str, **kw) -> str:
    """渲染页面模板：__CSS__ / __NAV__ / __COMMON_JS__ / __FAVICON__ / __BRAND__ 等占位。"""
    from html import escape
    html = _tpl(name)
    html = html.replace("__CSS__", _tpl("base.css"))
    html = html.replace("__NAV__", _tpl("nav.html"))
    html = html.replace("__COMMON_JS__", _tpl("common.js"))
    html = html.replace("__FAVICON__", favicon_data_uri())
    kw.setdefault("BRAND", "knowledger")
    for k, v in kw.items():
        html = html.replace("__" + k + "__", escape(str(v)) if k == "BRAND" else v)
    return html


def _brand(root) -> str:
    """多实例品牌名：库配置里的 name；读不到回落 knowledger（不能让一个坏配置挡住页面）。"""
    if not root:
        return "knowledger"
    try:
        from .config import load
        return load(Path(root)).name
    except Exception:
        return "knowledger"


def favicon_data_uri() -> str:
    from urllib.parse import quote
    return "data:image/svg+xml," + quote(FAVICON_SVG, safe="")


SESSION_COOKIE = "kl_admin_session"
SESSION_TTL = 1800   # 30 分钟


def _sign(secret: str, payload: str) -> str:
    import hashlib
    import hmac
    return hmac.new(secret.encode(), str(payload).encode(), hashlib.sha256).hexdigest()[:32]


def _make_session(secret: str, ttl: int = SESSION_TTL) -> str:
    """管理端会话：格式与检索端一致（前缀.过期.签名），这样一套 _token_of 能同时认两种 cookie。"""
    import time
    exp = int(time.time()) + ttl
    payload = f"{secret[:8]}.{exp}"
    return f"{payload}.{_sign(secret, payload)}"


def _check_session(secret: str, value: str) -> bool:
    import hmac
    import time
    try:
        _prefix, exp_s, sig = value.split(".", 2)
        exp = int(exp_s)
    except (ValueError, AttributeError):
        return False
    if exp < time.time():
        return False
    return hmac.compare_digest(sig, _sign(secret, f"{_prefix}.{exp_s}"))


def _client_config(public_url: str, token: str) -> str:
    """给同事的 MCP 安装文本（pi / Claude Code / Cursor 同格式，只差文件路径）。"""
    import json
    cfg = {"mcpServers": {"knowledger": {
        "url": public_url,
        "headers": {"Authorization": f"Bearer {token}"}}}}
    paths = {
        "pi（pi coding agent）": "~/.pi/agent/mcp.json",
        "Claude Code": ".mcp.json（项目根目录）或 ~/.claude.json",
        "Cursor": "~/.cursor/mcp.json",
        "WorkBuddy / 豆包": "客户端 MCP 配置界面：URL + 请求头",
    }
    lines = [f"端点：{public_url}", f"Token：Bearer {token}", ""]
    for name, path in paths.items():
        lines.append(f"【{name}】写入 {path}：")
        lines.append(json.dumps(cfg, ensure_ascii=False, indent=2))
        lines.append("")
    return "\n".join(lines).strip()


def admin_app(store: TokenStore, admin_token: str, public_url: str = "", secure_cookie: bool = False,
              kb_root: str | None = None):
    """Starlette app：管理界面 + 管理 API。

    登录：POST /admin/api/login {token} → 校验通过发 30 分钟 session cookie（httponly）。
    之后所有接口认 cookie；Bearer admin token 仍然可用（给 curl / CLI）。

    ponytail: cookie 默认不设 Secure——走 SSH 隧道（http）时也要能用；
    公网访问时 nginx 强制 301 到 https，密码本身是走 https 进来的。
    """
    from starlette.applications import Starlette
    from starlette.responses import HTMLResponse, JSONResponse
    from starlette.routing import Route

    def _guard(request) -> bool:
        if request.headers.get("authorization", "") == f"Bearer {admin_token}":
            return True
        ck = request.cookies.get(SESSION_COOKIE)
        return bool(ck) and _check_session(admin_token, ck)

    async def index(request):
        # 每次内容变更 → 版本号变 → 浏览器一定拿到新页面（绕开旧缓存）
        import hashlib
        html = page("admin.html", BRAND=_brand(kb_root))
        ver = hashlib.sha256(html.encode("utf-8")).hexdigest()[:8]
        if request.query_params.get("v") != ver:
            from starlette.responses import RedirectResponse
            return RedirectResponse(f"/admin/?v={ver}", status_code=302)
        return HTMLResponse(html)

    async def api_login(request):
        try:
            body = await request.json()
        except Exception:
            body = {}
        if str(body.get("token") or "") != admin_token:
            return JSONResponse({"error": "token 不对"}, status_code=401)
        resp = JSONResponse({"ok": True})
        resp.set_cookie(SESSION_COOKIE, _make_session(admin_token), max_age=SESSION_TTL,
                        httponly=True, samesite="strict", secure=secure_cookie, path="/")
        return resp

    async def api_logout(request):
        resp = JSONResponse({"ok": True})
        resp.delete_cookie(SESSION_COOKIE, path="/")
        return resp

    async def api_list(request):
        if not _guard(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        tpl = _client_config(public_url, "<把这一行换成对方的 token>") if public_url else ""
        full = request.query_params.get("full") == "1"
        tokens = [t.public() for t in store.list()]
        if full:
            for row, t in zip(tokens, store.list()):
                row["token"] = t.token
        return JSONResponse({"tokens": tokens, "template": tpl, "url": public_url})

    async def api_create(request):
        if not _guard(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        try:
            body = await request.json()
        except Exception:
            body = {}
        name = str(body.get("name") or "").strip()
        role = str(body.get("role") or READONLY_ROLE)
        if not name:
            return JSONResponse({"error": "名字必填"}, status_code=400)
        if role not in ROLES:
            return JSONResponse({"error": f"role 只能是 {'/'.join(ROLES)}"}, status_code=400)
        t = store.create(name, role)
        return JSONResponse({"token": t.token, "name": t.name, "role": t.role, "created": t.created,
                             "config": _client_config(public_url, t.token) if public_url else ""})

    def _resolve(raw: str):
        """把列表里那个截断值（ORupIDnq…npD0）解析成真 token。

        管理页为了不泄露全串，列表只给截断值；点「复制」时传回来的就是截断值。
        """
        if not raw:
            return None
        prefix = raw.split("…")[0].strip()
        hits = [t for t in store.list() if t.token == prefix or t.token.startswith(prefix)]
        return hits[0] if len(hits) == 1 else None

    async def api_detail(request):
        """完整 token + 可直接粘贴的 MCP 安装文本（仅 admin）。"""
        if not _guard(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        tok = _resolve(request.path_params["token"])
        if tok is None:
            return JSONResponse({"error": "没找到这个 token"}, status_code=404)
        return JSONResponse({"token": tok.token, "name": tok.name, "role": tok.role,
                             "config": _client_config(public_url, tok.token) if public_url else ""})

    async def api_revoke(request):
        if not _guard(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        tok = _resolve(request.path_params["token"])
        if tok is None:
            return JSONResponse({"error": "没找到这个 token"}, status_code=404)
        store.revoke(tok.token)
        return JSONResponse({"revoked": True})

    routes = [
        Route("/admin", endpoint=index),
        Route("/admin/", endpoint=index),
        Route("/admin/api/login", endpoint=api_login, methods=["POST"]),
        Route("/admin/api/logout", endpoint=api_logout, methods=["POST"]),
        Route("/admin/api/tokens", endpoint=api_list),
        Route("/admin/api/tokens", endpoint=api_create, methods=["POST"]),
        Route("/admin/api/tokens/{token}", endpoint=api_detail),
        Route("/admin/api/tokens/{token}", endpoint=api_revoke, methods=["DELETE"]),
    ]
    if kb_root:
        # 网页检索（给人用）跟管理端同进程同端口
        routes += search_app(store, admin_token, kb_root, public_url).routes
    return Starlette(routes=routes)


# ---------------- 网页检索（给人用） ----------------

KB_COOKIE = "kl_kb_session"

def _issue_kb_session(secret: str, token: str, ttl: int = SESSION_TTL) -> str:
    import time
    exp = int(time.time()) + ttl
    payload = f"{token[:8]}.{exp}"
    return f"{payload}.{_sign(secret, payload)}"


def _verify_kb_session(secret: str, value: str) -> str | None:
    """校验 cookie → 返回 token 前缀（拿它去 store 里找那枚 token）。

    兼容旧格式（exp.sig 两段）：老会话不该因为格式变了就突然掉登录。
    """
    import hmac
    import time
    parts = value.split(".")
    try:
        if len(parts) == 3:
            prefix, exp_s, sig = parts
            exp = int(exp_s)
            if exp < time.time():
                return None
            if not hmac.compare_digest(sig, _sign(secret, f"{prefix}.{exp_s}")):
                return None
            return prefix
        if len(parts) == 2:
            exp_s, sig = parts
            exp = int(exp_s)
            if exp < time.time():
                return None
            if not hmac.compare_digest(sig, _sign(secret, str(exp))):
                return None
            return secret[:8]   # 旧格式是管理端会话（用 admin secret 签的）
    except (ValueError, AttributeError):
        return None
    return None


def search_app(store: TokenStore, admin_token: str, kb_root, public_url: str = ""):
    """给人用的网页检索：用自己的知识库 token 登录 → 搜索（只读）。"""
    from pathlib import Path

    from starlette.applications import Starlette
    from starlette.responses import HTMLResponse, JSONResponse
    from starlette.routing import Route

    root = Path(kb_root)
    brand = _brand(root)
    onto_cache: dict = {"mtime": 0.0, "data": None}

    def _onto():
        """本体按版本缓存（缓存原始 ontology.json，读者视图每次现算）：
        待复审卡实时隔离（published_view 排除），快照不同步不拦 Web（只在 verify 时拦）。"""
        import json
        from . import compile as C
        from . import source_review
        from .config import ConfigError, load
        p = root / "build" / "ontology.json"
        try:
            st = p.stat()
            key = (st.st_ino, st.st_mtime_ns)
            if onto_cache["mtime"] != key:
                onto_cache.update(mtime=key, data=json.loads(p.read_text(encoding="utf-8")))
            raw = onto_cache["data"]
            cfg = load(root)
            pending = source_review.pending(cfg)
            state = C.publication(cfg, raw, pending=pending, require_snapshot_sync=False)
            if not state["ready"]:
                return None, state
            pending_map = {str(r["id"]): r for r in pending if r.get("id")}
            return {**C.published_view(raw, exclude_ids=set(pending_map)),
                    "publication": state, "_pending_map": pending_map, "_cfg": cfg}, None
        except (OSError, ValueError, KeyError, TypeError, ConfigError, C.GateError) as exc:
            import logging
            logging.getLogger(__name__).warning("无法读取发布状态：%s", exc)
            return None, {"ready": False, "reason": "无法读取发布版本，请联系维护者检查并重新编译", "published_at": ""}

    def _raw_path(rel: str):
        """raw 相对路径 → 绝对路径；越界（../）一律拒绝。"""
        if not rel or not rel.startswith("raw/"):
            return None
        p = (root / rel).resolve()
        try:
            p.relative_to(root.resolve())
        except ValueError:
            return None
        return p if p.exists() and p.is_file() else None

    BINARY_EXT = {".doc", ".docx", ".xlsx", ".xls", ".ppt", ".pptx", ".pdf",
                  ".jpg", ".jpeg", ".png", ".gif", ".zip", ".gz"}

    def _card_raw(card_file: str) -> str:
        """卡片文件里的「## 原文」段（ingest 时拷进去的原文）——没有 evidence.src 时的回落。"""
        if not card_file:
            return ""
        p = (root / card_file).resolve()
        try:
            p.relative_to(root.resolve())
            txt = p.read_text(encoding="utf-8", errors="replace")
        except (OSError, ValueError):
            return ""
        m = re.search(r"^##\s*原文\s*$(.*?)(?=^##\s|\Z)", txt, re.S | re.M)
        return m.group(1).strip() if m else ""

    def _raw_text(rel: str) -> tuple[str, str]:
        """读源文件 → (正文, 说明)。二进制/未抽正文的给说明，别给人看乱码。"""
        p = _raw_path(rel)
        if not p:
            return "", "找不到源文件"
        side = None
        if p.suffix.lower() in (".docx", ".doc", ".pdf", ".xlsx"):
            cand = p.with_suffix(p.suffix + ".md")     # 旁车：xxx.docx.md
            if cand.exists():
                side = cand
        target = side or p
        try:
            data = target.read_bytes()
        except OSError as e:
            return "", f"读不了：{e}"
        if b"\x00" in data[:4096]:
            return "", f"「{target.name}」是二进制内容，没有正文可展示"
        txt = data.decode("utf-8", errors="replace")
        if txt and txt.count("\ufffd") > len(txt) * 0.05:
            return "", f"「{target.name}」不是文本（编码或格式问题），没有正文可展示"
        # Word/Excel「另存为」的 .doc/.xls 常常其实是 HTML → 转 Markdown 再给人看
        from .md_render import html_to_md, looks_like_html
        if looks_like_html(txt):
            txt = html_to_md(txt)
        elif target.suffix.lower() in BINARY_EXT:
            return "", f"「{target.name}」是二进制格式，没有正文可展示（需先 OCR/转 Markdown）"
        return txt, ""

    def _raw_preview(rel: str, limit: int = 1200) -> str:
        txt, _note = _raw_text(rel)
        if not txt:
            return ""
        from .md_render import render
        return render(txt[:limit])

    def _token_of(request) -> str | None:
        """cookie → token 全串。

        两种 cookie 都认：检索端登录发的（KB_COOKIE）、管理端登录发的（SESSION_COOKIE）。
        所以在 /admin/ 登录一次，/search/ 与 /map/ 不用再登；反过来用知识库 token 登录检索端，
        管理端仍要 admin token（管理面不因只读 token 放开）。
        """
        for name in (KB_COOKIE, SESSION_COOKIE):
            ck = request.cookies.get(name)
            if not ck:
                continue
            prefix = _verify_kb_session(admin_token, ck)
            if not prefix:
                continue
            hits = [t for t in store.list() if t.token.startswith(prefix)]
            if len(hits) == 1:
                return hits[0].token
            if admin_token.startswith(prefix):
                return admin_token
        return None

    async def index(request):
        html = page("search.html", BRAND=brand)
        ver = hashlib.sha256(html.encode("utf-8")).hexdigest()[:8]
        if request.query_params.get("v") != ver:
            from starlette.responses import RedirectResponse
            return RedirectResponse(f"/search/?v={ver}", status_code=302)
        return HTMLResponse(html)

    async def api_login(request):
        try:
            body = await request.json()
        except Exception:
            body = {}
        tok = str(body.get("token") or "").strip()
        hit = store.find(tok)
        if hit is not None:
            name, role, used = hit.name, hit.role, hit.token
        elif tok == admin_token:
            name, role, used = "管理员", "admin", admin_token
        else:
            return JSONResponse({"error": "token 不对或已被撤销"}, status_code=401)
        resp = JSONResponse({"ok": True, "name": name, "role": role})
        resp.set_cookie(KB_COOKIE, _issue_kb_session(admin_token, used),
                        max_age=SESSION_TTL, httponly=True, samesite="strict", path="/")
        return resp

    async def api_logout(request):
        resp = JSONResponse({"ok": True})
        resp.delete_cookie(KB_COOKIE, path="/")
        return resp

    async def api_me(request):
        tok = _token_of(request)
        if not tok:
            return JSONResponse({"error": "未登录"}, status_code=401)
        hit = store.find(tok)
        if hit is not None:
            return JSONResponse({"name": hit.name, "role": hit.role})
        if tok == admin_token:
            return JSONResponse({"name": "管理员", "role": "admin"})
        return JSONResponse({"name": "", "role": ""})

    def _tree(onto):
        """按 contains 边把 783 张卡组织成树（父 = other，子 = from）。"""
        ents = {e["id"]: e for e in onto["entities"]}
        kids: dict = {}
        parent: dict = {}
        for ed in onto.get("edges", []):
            if ed.get("rel") != "contains":
                continue
            f, o = ed.get("from"), ed.get("other")
            if f in ents and o in ents:
                kids.setdefault(o, []).append(f)
                parent.setdefault(f, o)
        def node(cid):
            e = ents[cid]
            return {"id": cid, "name": e.get("name"), "type": e.get("type"),
                    "owner": e.get("owner"), "block": e.get("block"),
                    "children": [node(c) for c in sorted(kids.get(cid, []),
                                                         key=lambda x: (ents[x].get("name") or ""))]}
        order = {"BigFeature": 0, "SubFeature": 1, "Scenario": 2, "Doc": 3,
                 "Article": 4, "CustomerCase": 5, "Competitor": 6}
        roots = [cid for cid in ents if cid not in parent]
        roots.sort(key=lambda x: (order.get(ents[x].get("type") or "", 9),
                                  ents[x].get("name") or ""))
        return {"roots": [node(r) for r in roots], "total": len(ents)}

    async def map_page(request):
        """结构图（旭日 + 树）：登录后看。快照与发布同步时读产物 build/map.html；
        有待复审卡尚未隔离进快照（或产物缺失）→ 现渲染实时隔离版，读者永远看不到待隔离卡。"""
        if not _token_of(request):
            return JSONResponse({"error": "未登录或 token 已被撤销"}, status_code=401)
        onto, error = _onto()
        if error:
            from html import escape
            reason = escape(error["reason"])
            return HTMLResponse(f"<p>结构图暂不可用。{reason}。</p><a href='/search/'>回到检索</a>",
                                status_code=503)
        p = root / "build" / "map.html"
        if onto["publication"]["snapshot_stale"] or not p.exists():
            from . import map_html
            return HTMLResponse(map_html.render_html(onto["_cfg"], onto,
                                                     pending_count=onto["publication"]["pending_count"]))
        return HTMLResponse(p.read_text(encoding="utf-8"))

    async def api_tree(request):
        if not _token_of(request):
            return JSONResponse({"error": "未登录或 token 已被撤销"}, status_code=401)
        onto, error = _onto()
        if error:
            return JSONResponse({"error": error["reason"], "publication": error}, status_code=503)
        return JSONResponse({**_tree(onto), "publication": onto["publication"]})

    async def api_card(request):
        if not _token_of(request):
            return JSONResponse({"error": "未登录或 token 已被撤销"}, status_code=401)
        onto, error = _onto()
        if error:
            return JSONResponse({"error": error["reason"], "publication": error}, status_code=503)
        cid = request.query_params.get("id", "")
        ents = {e["id"]: e for e in onto["entities"]}
        e = ents.get(cid)
        if e is None:
            row = onto.get("_pending_map", {}).get(cid)
            if row:
                return JSONResponse({
                    "error": f"该卡（{cid}）因{row['reason']}正在复审中，已暂时隔离，暂不作为可信依据展示。"
                             f"请联系负责人 {row.get('owner') or '维护者'} 前往「维护待办」处理。",
                    "isolated": True, "card_id": cid, "reason": row["reason"],
                    "owner": row.get("owner") or "", "publication": onto["publication"]}, status_code=409)
            return JSONResponse({"error": "没找到这张卡"}, status_code=404)
        parent, children, rels = None, [], []
        for ed in onto.get("edges", []):
            if ed.get("rel") == "contains":
                if ed.get("from") == cid and ed.get("other") in ents:
                    parent = {"id": ed["other"], "name": ents[ed["other"]].get("name")}
                if ed.get("other") == cid and ed.get("from") in ents:
                    children.append({"id": ed["from"], "name": ents[ed["from"]].get("name")})
            elif cid in (ed.get("from"), ed.get("other")):
                other = ed.get("other") if ed.get("from") == cid else ed.get("from")
                rels.append({"rel": ed.get("rel"), "other": other,
                             "other_name": (ents.get(other) or {}).get("name"),
                             "verdict": (ed.get("review") or {}).get("verdict"),
                             "by": (ed.get("review") or {}).get("by"),
                             "at": (ed.get("review") or {}).get("at")})
        card = dict(e)
        card["candidates"] = [c.get("title") for c in (e.get("candidates") or [])][:12]
        src = (e.get("evidence") or {}).get("src") or ""
        card["src"] = src
        _txt, note = _raw_text(src)
        card["raw_note"] = note
        card["raw_preview"] = _raw_preview(src) if not note else ""
        card["raw_from"] = "file" if src else "none"
        if not src:
            # 核心表导入的卡没有单一源文档 → 回落读卡片里内嵌的「## 原文」段
            embedded = _card_raw((e.get("evidence") or {}).get("file") or "")
            if embedded:
                from .md_render import render
                card["raw_preview"] = render(embedded[:4000])
                card["raw_note"] = ""
                card["raw_from"] = "card"
            else:
                card["raw_preview"] = ""
                card["raw_from"] = "none"
                card["raw_note"] = ("这张卡来自核心表导入，没有单一源文档"
                                    " —— 内容以「定义」与「术语」为准。")
        return JSONResponse({"publication": onto["publication"], "card": card, "parent": parent, "children": children, "edges": rels})

    async def api_raw(request):
        """原文全文：按相对路径读 raw/ 下的文件（登录后）。

        ?download=1 → 返回原件字节（原件一直保留在 raw/，这里只是给个下载口）。
        """
        if not _token_of(request):
            return JSONResponse({"error": "未登录或 token 已被撤销"}, status_code=401)
        rel = request.query_params.get("path", "")
        if request.query_params.get("download") == "1":
            if not rel:
                return JSONResponse({"error": "这张卡没有独立的源文件（内容来自核心表导入），"
                                               "没有原件可下载"}, status_code=404)
            p = _raw_path(rel)
            if not p:
                return JSONResponse({"error": f"找不到这个源文件：{rel}"}, status_code=404)
            from starlette.responses import FileResponse
            return FileResponse(p, filename=p.name)
        p = _raw_path(rel)
        if not p:
            return JSONResponse({"error": "找不到这个源文件"}, status_code=404)
        txt, note = _raw_text(rel)
        if note:
            return JSONResponse({"error": note}, status_code=404)
        from .md_render import render
        return JSONResponse({"html": render(txt)})

    async def api_query(request):
        if not _token_of(request):
            return JSONResponse({"error": "未登录或 token 已被撤销"}, status_code=401)
        try:
            body = await request.json()
        except Exception:
            body = {}
        q = str(body.get("q") or "").strip()
        if not q:
            return JSONResponse({"error": "搜什么？"}, status_code=400)
        onto, error = _onto()
        if error:
            return JSONResponse({"error": error["reason"], "publication": error}, status_code=503)
        from . import compile as C
        res = C.recall(onto, q, limit=int(body.get("limit") or 12))
        res["publication"] = onto["publication"]
        import json as _json
        from starlette.responses import Response
        return Response(_json.dumps(res, ensure_ascii=False), media_type="application/json")

    async def tasks_page(request):
        return HTMLResponse(page("tasks.html", BRAND=brand), headers={"Cache-Control": "no-store"})

    async def task_api(request):
        import logging

        from starlette.concurrency import run_in_threadpool

        from . import source_review
        from .config import ConfigError, load
        from .core import GateError

        tok = _token_of(request)
        if not tok:
            return JSONResponse({"error": "未登录"}, status_code=401)
        hit = store.find(tok)
        name, role = (hit.name, hit.role) if hit else ("管理员", "admin")
        action = request.url.path.rsplit("/", 1)[-1]
        if action != "list" and role != FULL_ROLE:
            return JSONResponse({"error": "请使用负责人的具名可写令牌"}, status_code=403)
        try:
            cfg = load(root)
            if action == "list":
                result = await run_in_threadpool(source_review.dashboard, cfg, name, role)
            elif action == "preview":
                result = await run_in_threadpool(source_review.preview, cfg, request.query_params.get("id"), name)
            else:
                if request.headers.get("content-type", "").split(";")[0] != "application/json":
                    return JSONResponse({"error": "请提交 JSON"}, status_code=415)
                body = await request.json()
                if not isinstance(body, dict) or not body.get("id") or not body.get("revision"):
                    return JSONResponse({"error": "缺少卡号或预览版本"}, status_code=400)
                rc = await run_in_threadpool(source_review.confirm, cfg, body["id"], name, body["revision"])
                state = (await run_in_threadpool(source_review.dashboard, cfg, name, role))["publication"]
                status = await run_in_threadpool(source_review.status_of, cfg, str(body["id"]))
                if rc or not state["ready"]:
                    note = "来源已确认。本轮尚未发布，请查看待办与构建日志。"
                elif status == "draft":
                    note = "来源已确认。构建完成，当前仍为草稿，需激活后才会对读者展示。"
                else:
                    extra = f"（另有 {state['pending_count']} 张卡待复审已隔离）" if state.get("pending_count") else ""
                    note = "来源已确认。已重新发布并恢复展示。" + extra
                result = {"publication": state, "message": note}
        except GateError as exc:
            return JSONResponse({"error": str(exc)}, status_code=409)
        except (OSError, ValueError, ConfigError):
            logging.getLogger(__name__).exception("读取或更新复审任务失败")
            return JSONResponse({"error": "无法完成操作，请刷新待办并请维护者检查日志"}, status_code=500)
        return JSONResponse(result, headers={"Cache-Control": "no-store"})

    return Starlette(routes=[
        Route("/tasks/", endpoint=tasks_page),
        Route("/tasks/api/list", endpoint=task_api),
        Route("/tasks/api/preview", endpoint=task_api),
        Route("/tasks/api/confirm", endpoint=task_api, methods=["POST"]),
        Route("/search", endpoint=index),
        Route("/search/", endpoint=index),
        Route("/search/api/login", endpoint=api_login, methods=["POST"]),
        Route("/search/api/logout", endpoint=api_logout, methods=["POST"]),
        Route("/search/api/me", endpoint=api_me),
        Route("/search/api/query", endpoint=api_query, methods=["POST"]),
        Route("/search/api/tree", endpoint=api_tree),
        Route("/map", endpoint=map_page),
        Route("/map/", endpoint=map_page),
        Route("/search/api/card", endpoint=api_card),
        Route("/search/api/raw", endpoint=api_raw),
    ])
