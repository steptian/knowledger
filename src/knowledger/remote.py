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

ADMIN_HTML = """<!doctype html><html lang="zh"><head><meta charset="utf-8">
<title>knowledger token 管理</title><style>
body{font:14px/1.6 -apple-system,sans-serif;margin:2rem auto;max-width:760px;color:#222}
h1{font-size:18px}table{border-collapse:collapse;width:100%;margin:1rem 0}
th,td{border-bottom:1px solid #ddd;padding:.4rem .6rem;text-align:left}
input,select,button{font:inherit;padding:.3rem .5rem;margin-right:.4rem}
.badge{padding:.1rem .4rem;border-radius:3px;background:#eee;font-size:12px}
.full{background:#d7e9d7}.readonly{background:#e8e2f3}
.err{color:#b00}.ok{color:#070}
</style></head><body>
<h1>knowledger token 管理</h1>
<p class="err" id="err"></p>
<p><input id="adm" placeholder="admin token（服务器 KNOWLEDGER_ADMIN_TOKEN）" size="40">
<button onclick="save()">保存</button></p>
<h3>签发新 token</h3>
<p><input id="name" placeholder="名字（如 张三）" size="20">
<select id="role"><option value="readonly">只读</option><option value="full">全权</option></select>
<button onclick="create()">签发</button></p>
<p id="newtok" class="ok"></p>
<h3>现有 token</h3>
<table><tr><th>名字</th><th>角色</th><th>令牌</th><th>签发时间</th><th></th></tr>
<tbody id="rows"></tbody></table>
<script>
const $ = id => document.getElementById(id);
let ADM = localStorage.getItem('kl_admin') || '';
$('adm').value = ADM;
function save(){ ADM = $('adm').value.trim(); localStorage.setItem('kl_admin', ADM); load(); }
function err(m){ $('err').textContent = m; }
async function api(path, opt={}){
  const r = await fetch(path, {...opt, headers: {'Authorization':'Bearer '+ADM, 'Content-Type':'application/json', ...(opt.headers||{})}});
  const d = await r.json().catch(()=>({error:'bad json'}));
  if(!r.ok) throw new Error(d.error || r.status);
  return d;
}
async function load(){
  try{
    const d = await api('/admin/api/tokens');
    $('rows').innerHTML = d.tokens.map(t=>`<tr><td>${t.name}</td>
      <td><span class="badge ${t.role}">${t.role==='full'?'全权':'只读'}</span></td>
      <td><code>${t.token}</code></td><td>${t.created}</td>
      <td><button onclick="revoke('${t.token}')">撤销</button></td></tr>`).join('');
    err('');
  }catch(e){ err('加载失败：'+e.message); }
}
async function create(){
  try{
    const d = await api('/admin/api/tokens', {method:'POST', body: JSON.stringify({name:$('name').value, role:$('role').value})});
    $('newtok').textContent = '已签发（只显示这一次）：Bearer ' + d.token;
    $('name').value=''; load();
  }catch(e){ err('签发失败：'+e.message); }
}
async function revoke(t){
  try{ await api('/admin/api/tokens/'+encodeURIComponent(t), {method:'DELETE'}); load(); }
  catch(e){ err('撤销失败：'+e.message); }
}
load();
</script></body></html>"""


def admin_app(store: TokenStore, admin_token: str):
    """Starlette app：管理界面 + 管理 API（admin token 保护）。"""
    from starlette.applications import Starlette
    from starlette.responses import HTMLResponse, JSONResponse
    from starlette.routing import Route

    def _guard(request) -> bool:
        return request.headers.get("authorization", "") == f"Bearer {admin_token}"

    async def index(request):
        return HTMLResponse(ADMIN_HTML)

    async def api_list(request):
        if not _guard(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        return JSONResponse({"tokens": [t.public() for t in store.list()]})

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
        return JSONResponse({"token": t.token, "name": t.name, "role": t.role, "created": t.created})

    async def api_revoke(request):
        if not _guard(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        tok = request.path_params["token"]
        ok = store.revoke(tok)
        return JSONResponse({"revoked": ok})

    return Starlette(routes=[
        Route("/", endpoint=index),
        Route("/admin/api/tokens", endpoint=api_list),
        Route("/admin/api/tokens", endpoint=api_create, methods=["POST"]),
        Route("/admin/api/tokens/{token}", endpoint=api_revoke, methods=["DELETE"]),
    ])
