"""remote.py — 远程 MCP 的 token 管理与角色门禁（S5）。

两件事：
1. **token 存储**：tokens.json（名字 / 角色 / 令牌），支持签发、列出、撤销。
2. **角色门禁**：readonly 令牌只能调只读工具；写工具（approve/claim/activate/…）直接拦掉。

另附一个**只监听 127.0.0.1** 的管理界面（签发 / 列出 / 撤销），走 SSH 隧道访问，不出公网。

ponytail: 没用 OAuth/JWT——单租户自用场景，一个随机串 + 角色字段够了；
要对接企业 SSO 再换（届时只需替换 TokenStore.find 的鉴权逻辑）。
"""
from __future__ import annotations

import json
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


def favicon_data_uri() -> str:
    from urllib.parse import quote
    return "data:image/svg+xml," + quote(FAVICON_SVG, safe="")


ADMIN_HTML = """<!doctype html><html lang="zh"><head><meta charset="utf-8">
<title>knowledger token 管理</title>
<link rel="icon" type="image/svg+xml" href="{FAVICON}">
<script>
// 独立的小脚本：万一主脚本没加载成功（缓存旧版/语法错），按钮也能给个明确提示，而不是“点了没反应”
function klFallback(name){
  alert('页面版本过旧或脚本加载失败（'+name+'）。\\n请按 Cmd+Shift+R 强刷，或打开：'
        + location.pathname + '?v=' + Date.now());
}
</script><style>
body{font:14px/1.6 -apple-system,sans-serif;margin:2rem auto;max-width:920px;color:#222}
h1{font-size:18px}h2{font-size:15px}
table{border-collapse:collapse;width:100%;margin:1rem 0}
th,td{border-bottom:1px solid #ddd;padding:.4rem .6rem;text-align:left;vertical-align:top}
input,select,button{font:inherit;padding:.3rem .5rem;margin-right:.4rem}
.badge{padding:.1rem .4rem;border-radius:3px;background:#eee;font-size:12px}
.full{background:#d7e9d7}.readonly{background:#e8e2f3}
.err{color:#b00}.ok{color:#070}
code,pre{background:#f6f6f6;padding:.1rem .3rem;border-radius:3px;font-size:12px}
pre{padding:.7rem;overflow:auto;white-space:pre-wrap}
.tip{color:#666;font-size:12px}
.hide{display:none}
#login{max-width:420px;padding:1.2rem;border:1px solid #ddd;border-radius:6px;margin-top:3rem}
</style></head><body>
<h1>knowledger token 管理</h1>
<p class="tip">端点 <code id="url">(加载中)</code> · 登录后：签发/撤销 token、一键复制 MCP 安装文本</p>

<div id="login">
  <h2>登录</h2>
  <p class="err" id="loginerr"></p>
  <input id="pwd" placeholder="admin token" size="34" type="password" onkeydown="if(event.key==='Enter')login()">
  <button onclick="typeof login==='function'?login():klFallback('进入')">进入</button>
  <button onclick="document.getElementById('pwd').type=(document.getElementById('pwd').type==='password'?'text':'password')">显示/隐藏</button>
  <p class="tip">admin token 在服务器 <code>/data/knowledger/admin_token</code>；本机副本 <code>~/.pi/agent/knowledger-admin.token</code></p>
</div>

<div id="panel" class="hide">
  <p>已登录 · <button onclick="typeof logout==='function'?logout():klFallback('退出')">退出</button></p>
  <p class="err" id="err"></p>
  <h2>签发新 token</h2>
  <p><input id="name" placeholder="名字（如 张三）" size="20">
  <select id="role"><option value="readonly">只读</option><option value="full">全权</option></select>
  <button onclick="typeof create==='function'?create():klFallback('签发')">签发</button></p>
  <p id="newtok" class="ok"></p>
  <h2>现有 token</h2>
  <table><tr><th>名字</th><th>角色</th><th>令牌</th><th>签发时间</th><th>操作</th></tr>
  <tbody id="rows"></tbody></table>
  <h2>安装文本模板（占位版）</h2>
  <pre id="tpl"></pre>
</div>

<script>
const $ = id => document.getElementById(id);
function err(m){ $('err').textContent = m; $('loginerr').textContent = ''; }
function ok(m){ $('err').textContent = ''; $('newtok').textContent = m || ''; }
async function api(path, opt={}){
  const r = await fetch(path, {credentials:'same-origin', ...opt,
    headers: {'Content-Type':'application/json', ...(opt.headers||{})}});
  const d = await r.json().catch(()=>({error:'bad json'}));
  if(!r.ok) throw new Error(d.error || ('HTTP '+r.status));
  return d;
}
async function login(){
  const raw = $('pwd').value.trim();
  if(!raw){ $('loginerr').textContent = '先粘 admin token（服务器 /data/knowledger/admin_token）'; return; }
  try{
    await api('/admin/api/login', {method:'POST', body: JSON.stringify({token: raw})});
    $('pwd').value='';
    show();
  }catch(e){
    $('loginerr').textContent = '登录失败：'+e.message+'（检查是否多粘了换行/空格，或用错了 token——要的是 admin token，不是列表里的 MCP token）';
  }
}
async function logout(){
  await api('/admin/api/logout', {method:'POST'});
  $('panel').classList.add('hide'); $('login').classList.remove('hide');
}
async function show(){
  try{
    const d = await api('/admin/api/tokens');
    $('login').classList.add('hide'); $('panel').classList.remove('hide');
    $('rows').innerHTML = d.tokens.map(t=>`<tr><td>${t.name}</td>
      <td><span class="badge ${t.role}">${t.role==='full'?'全权':'只读'}</span></td>
      <td><code>${t.token}</code></td><td>${t.created}</td>
      <td><button onclick="copyToken('${t.token}')">复制 token</button>
          <button onclick="copyCfg('${t.token}')">复制 MCP 配置</button>
          <button onclick="revoke('${t.token}')">撤销</button></td></tr>`).join('');
    if(d.template) $('tpl').textContent = d.template;
    if(d.url) $('url').textContent = d.url;
    err('');
  }catch(e){
    $('login').classList.remove('hide'); $('panel').classList.add('hide');
    err('未登录或加载失败：'+e.message);
  }
}
async function copy(text, label){
  try{ await navigator.clipboard.writeText(text); ok('已复制'+label); }
  catch(e){ ok('复制失败，请手动选中：'+text.slice(0,80)); }
}
async function copyToken(t){
  const d = await api('/admin/api/tokens/'+encodeURIComponent(t));
  await copy(d.token, ' token');
}
async function copyCfg(t){
  const d = await api('/admin/api/tokens/'+encodeURIComponent(t));
  await copy(d.config, ' MCP 配置');
}
async function create(){
  try{
    const d = await api('/admin/api/tokens', {method:'POST', body: JSON.stringify({name:$('name').value, role:$('role').value})});
    ok('已签发：'+d.name+'（'+(d.role==='full'?'全权':'只读')+'）\\nBearer '+d.token);
    $('name').value=''; show();
  }catch(e){ err('签发失败：'+e.message); }
}
async function revoke(t){
  try{ await api('/admin/api/tokens/'+encodeURIComponent(t), {method:'DELETE'}); show(); }
  catch(e){ err('撤销失败：'+e.message); }
}
show();
</script></body></html>"""

SESSION_COOKIE = "kl_admin_session"
SESSION_TTL = 1800   # 30 分钟


def _sign(secret: str, expiry: int) -> str:
    import hashlib
    import hmac
    return hmac.new(secret.encode(), str(expiry).encode(), hashlib.sha256).hexdigest()[:32]


def _make_session(secret: str, ttl: int = SESSION_TTL) -> str:
    import time
    exp = int(time.time()) + ttl
    return f"{exp}.{_sign(secret, exp)}"


def _check_session(secret: str, value: str) -> bool:
    import hmac
    import time
    try:
        exp_s, sig = value.split(".", 1)
        exp = int(exp_s)
    except (ValueError, AttributeError):
        return False
    if exp < time.time():
        return False
    return hmac.compare_digest(sig, _sign(secret, exp))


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


def admin_app(store: TokenStore, admin_token: str, public_url: str = "", secure_cookie: bool = False):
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
        ver = hashlib.sha256(ADMIN_HTML.encode("utf-8")).hexdigest()[:8]
        if request.query_params.get("v") != ver:
            from starlette.responses import RedirectResponse
            return RedirectResponse(f"/admin/?v={ver}", status_code=302)
        return HTMLResponse(ADMIN_HTML.replace("{FAVICON}", favicon_data_uri()))

    async def api_login(request):
        try:
            body = await request.json()
        except Exception:
            body = {}
        if str(body.get("token") or "") != admin_token:
            return JSONResponse({"error": "token 不对"}, status_code=401)
        resp = JSONResponse({"ok": True})
        resp.set_cookie(SESSION_COOKIE, _make_session(admin_token), max_age=SESSION_TTL,
                        httponly=True, samesite="strict", secure=secure_cookie, path="/admin")
        return resp

    async def api_logout(request):
        resp = JSONResponse({"ok": True})
        resp.delete_cookie(SESSION_COOKIE, path="/admin")
        return resp

    async def api_list(request):
        if not _guard(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        tpl = _client_config(public_url, "<把这一行换成对方的 token>") if public_url else ""
        return JSONResponse({"tokens": [t.public() for t in store.list()], "template": tpl,
                             "url": public_url})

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

    return Starlette(routes=[
        Route("/admin", endpoint=index),
        Route("/admin/", endpoint=index),
        Route("/admin/api/login", endpoint=api_login, methods=["POST"]),
        Route("/admin/api/logout", endpoint=api_logout, methods=["POST"]),
        Route("/admin/api/tokens", endpoint=api_list),
        Route("/admin/api/tokens", endpoint=api_create, methods=["POST"]),
        Route("/admin/api/tokens/{token}", endpoint=api_detail),
        Route("/admin/api/tokens/{token}", endpoint=api_revoke, methods=["DELETE"]),
    ])
