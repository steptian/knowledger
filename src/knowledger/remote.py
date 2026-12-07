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


BASE_CSS = """
:root{
  --bg:#FAF8F4; --surface:#FFFFFF; --ink:#23201C; --muted:#7A726A; --line:#E7E0D4;
  --accent:#E8A33D; --accent-soft:#FBEED8; --danger:#B3402A; --radius:12px;
}
*{box-sizing:border-box}
html,body{margin:0;padding:0}
body{
  background:var(--bg); color:var(--ink);
  font:15px/1.7 -apple-system,BlinkMacSystemFont,"PingFang SC","Hiragino Sans GB","Microsoft YaHei",sans-serif;
  -webkit-font-smoothing:antialiased;
}
.wrap{max-width:1280px;margin:0 auto;padding:1.6rem 1.6rem 3rem}
header.top{display:flex;align-items:flex-end;justify-content:space-between;gap:1rem;margin-bottom:1.4rem}
h1{font-size:23px;line-height:1.25;margin:0;letter-spacing:.2px}
h2{font-size:14px;margin:1.8rem 0 .6rem;color:var(--muted);font-weight:600;letter-spacing:.6px;text-transform:uppercase}
.sub{color:var(--muted);font-size:13px;margin:.35rem 0 0}
.chip{display:inline-flex;align-items:center;gap:.35rem;background:var(--surface);border:1px solid var(--line);border-radius:9px;
  padding:.3rem .7rem;font-size:12px;color:var(--muted);white-space:nowrap}
.chip b{color:var(--ink);font-weight:600}
.card{background:var(--surface);border:1px solid var(--line);border-radius:var(--radius);
  padding:.9rem 1rem;box-shadow:0 1px 2px rgba(35,32,28,.04)}
.card+.card{margin-top:.7rem}
label.field{display:block;font-size:13px;color:var(--muted);margin-bottom:.35rem}
input[type=text],input[type=password],input:not([type]){
  width:100%;font:inherit;color:var(--ink);background:var(--surface);
  border:1px solid var(--line);border-radius:10px;padding:.6rem .8rem;transition:border-color .15s, box-shadow .15s;
}
input:focus,button:focus,summary:focus,a:focus{outline:none}
input:focus{border-color:var(--accent);box-shadow:0 0 0 3px rgba(232,163,61,.18)}
button:focus-visible,a:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
input::placeholder{color:#B3ABA1}
.row{display:flex;gap:.55rem;align-items:center;flex-wrap:wrap}
.grow{flex:1 1 240px}
button{font:inherit;font-weight:600;color:var(--ink);background:var(--accent);border:1px solid transparent;
  border-radius:10px;padding:.55rem 1rem;cursor:pointer;transition:filter .15s, transform .05s}
button:hover{filter:brightness(1.04)}
button:active{transform:translateY(1px)}
button.ghost{background:var(--surface);border-color:var(--line);color:var(--ink);font-weight:500}
button.ghost:hover{border-color:var(--accent);background:var(--accent-soft)}
button.danger{background:transparent;color:var(--danger);border-color:transparent;font-weight:500;padding:.35rem .5rem}
button.danger:hover{background:#FBEEEB}
button.mini{font-size:13px;padding:.35rem .7rem;border-radius:8px}
table{width:100%;border-collapse:collapse;background:var(--surface);border:1px solid var(--line);
  border-radius:var(--radius);overflow:hidden}
th,td{text-align:left;padding:.65rem .8rem;border-bottom:1px solid var(--line);font-size:14px;vertical-align:top}
th{background:#F6F2EA;color:var(--muted);font-weight:600;font-size:12.5px;letter-spacing:.4px}
tr:last-child td{border-bottom:none}
tr:hover td{background:#FBF8F2}
code{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:12.5px;background:#F4F1EA;
  padding:.15rem .38rem;border-radius:5px;color:#4A443C}
pre{white-space:pre-wrap;background:#F4F1EA;border:1px solid var(--line);border-radius:10px;
  padding:.85rem 1rem;font-size:12.5px;line-height:1.6;overflow:auto;max-height:340px}
.badge{display:inline-block;padding:.12rem .5rem;border-radius:999px;font-size:12px;border:1px solid transparent}
.badge.full{background:#E4F0E4;color:#2F6B37;border-color:#CDE3CE}
.badge.readonly{background:#EFEBFA;color:#5A4B9B;border-color:#DED6F2}
.badge.type{background:var(--accent-soft);color:#8A5D12;border-color:#F0DCB6}
.err{color:var(--danger)}
.ok{color:#2F6B37}
.muted{color:var(--muted)}
.hide{display:none!important}
.hint{font-size:12.5px;color:var(--muted);margin:.45rem 0 0}
.hit h3{margin:0 0 .15rem;font-size:16.5px;font-weight:650}
.hit .meta{color:#5E564E;font-size:12.5px;display:flex;gap:.55rem;flex-wrap:wrap;align-items:center}
.hit .def{margin:.5rem 0 0;color:#3C3730}
.rawbox{margin:.6rem 0 0;border:1px solid var(--line);border-radius:10px;background:#FBF9F5;overflow:hidden}
.rawhead{padding:.45rem .7rem;font-size:12.5px;color:var(--muted);border-bottom:1px solid var(--line);
  background:#F4F1EA;word-break:break-all}
.rawcontent{padding:.55rem .7rem;max-height:340px;overflow:auto}
.rawcontent table{border-collapse:collapse;width:100%;font-size:12.5px;margin:.45rem 0}
.rawcontent th,.rawcontent td{border:1px solid var(--line);padding:.3rem .45rem;text-align:left;vertical-align:top}
.rawcontent th{background:#F4F1EA;color:var(--muted);font-weight:600}
.rawcontent pre{background:#F1EEE8;border:1px solid var(--line);border-radius:8px;padding:.5rem .6rem;overflow:auto;font-size:12px;line-height:1.5}
.rawcontent code{background:#F1EEE8;padding:.05rem .3rem;border-radius:4px;font-size:12px}
.rawcontent pre code{background:transparent;padding:0}
.rawcontent h1,.rawcontent h2,.rawcontent h3,.rawcontent h4{margin:.7rem 0 .3rem;font-size:14px}
.rawcontent p{margin:.3rem 0}
.rawcontent ul,.rawcontent ol{margin:.3rem 0 .4rem 1.1rem;padding:0}
.rawcontent a{word-break:break-all}
.rawbox button{margin:.5rem .7rem .7rem}
.login{max-width:400px;margin:5vh auto}
#box{display:grid;grid-template-columns:repeat(auto-fill,minmax(470px,1fr));gap:.8rem;align-items:start}
#box>.card{margin:0}
dialog{border:none;border-radius:14px;padding:0;max-width:760px;width:92vw;background:var(--surface);
  box-shadow:0 18px 50px rgba(35,32,28,.22)}
dialog::backdrop{background:rgba(35,32,28,.34)}
.xbtn{border:none;background:transparent;font-size:19px;line-height:1;padding:.1rem .45rem;color:var(--muted);border-radius:7px}
.xbtn:hover{background:#F1EDE5;color:var(--ink)}
a{color:#9A5F0C;font-weight:600;text-decoration:underline;text-underline-offset:3px;text-decoration-thickness:1px}
a:hover{color:#6E4A0E}
.dlg-head{display:flex;align-items:center;justify-content:space-between;gap:1rem;
  padding:.7rem 1rem;border-bottom:1px solid var(--line);background:#FBF8F2;border-radius:14px 14px 0 0}
dialog #modalBody{padding:1rem 1.1rem 1.2rem;max-height:74vh;overflow:auto}
.hit{cursor:pointer;transition:border-color .15s,box-shadow .15s}
.hit:hover{border-color:var(--accent);box-shadow:0 2px 10px rgba(35,32,28,.07)}
#toast{position:fixed;right:1rem;bottom:1rem;background:var(--ink);color:#F7F4EF;padding:.6rem .9rem;
  border-radius:10px;font-size:13px;opacity:0;pointer-events:none;transition:opacity .25s;z-index:9}
#toast.show{opacity:.95}
footer.foot{margin-top:1.8rem;padding-top:1rem;border-top:1px solid var(--line);color:#A79E92;font-size:12px;text-align:center}
.browse{display:grid;grid-template-columns:minmax(300px,380px) 1fr;gap:1rem;align-items:start}
.browse .tree{max-height:72vh;overflow:auto;padding:.7rem}
.browse .detail{max-height:72vh;overflow:auto}
.browse details{margin-left:.95rem;border-left:1px solid var(--line);padding-left:.55rem}
.browse summary{cursor:pointer;padding:.35rem 0;list-style:none;border-radius:8px}
.browse summary.sel{color:#8A5D12;font-weight:650;background:var(--accent-soft);padding-left:.45rem;border-radius:7px}
.browse summary:hover{background:#F7F3EC}
.browse .detail .crumb{display:flex;align-items:center;gap:.5rem;margin:0 0 .5rem}
.browse summary::-webkit-details-marker{display:none}
.browse summary::before{content:"▸";color:#B3ABA1;margin-right:.35rem;display:inline-block;transition:transform .15s}
.browse details[open]>summary::before{transform:rotate(90deg)}
.browse summary:hover{color:var(--accent)}
.browse .node{display:inline-flex;gap:.45rem;align-items:baseline;flex-wrap:wrap}
.browse .node .t{font-size:12px;color:#A79E92}
.kv{display:grid;grid-template-columns:76px 1fr;gap:.28rem .8rem;font-size:13px;margin:.7rem 0 0;padding-top:.6rem;border-top:1px solid var(--line)}
.kv dt{color:var(--muted)}
.kv dd{margin:0;color:#3C3730}
.defbox{white-space:pre-wrap;background:#F8F5EF;border:1px solid var(--line);border-radius:10px;
  padding:.7rem .8rem;margin:.6rem 0 0;font-size:13.5px;max-height:320px;overflow:auto}
@media (max-width:820px){
  .browse{grid-template-columns:1fr}
  .browse .tree{max-height:40vh}
}
@media (max-width:640px){
  .wrap{padding:1.4rem .9rem 3rem}
  #box{grid-template-columns:1fr}
  header.top{flex-direction:column;align-items:flex-start}
}
"""

ADMIN_HTML = """<!doctype html><html lang="zh"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>knowledger token 管理</title>
<link rel="icon" type="image/svg+xml" href="{FAVICON}">
<style>{CSS}</style>
</head><body><div class="wrap">
<header class="top">
  <div>
    <h1>knowledger token 管理</h1>
    <p class="sub">签发 / 撤销访问令牌，一键复制 MCP 安装文本</p>
  </div>
  <span class="chip">端点 <b id="url">…</b></span>
</header>

<div id="login" class="card login">
  <h2 style="margin-top:0">登录</h2>
  <p class="hint">admin token：服务器 <code>/data/knowledger/admin_token</code> · 本机 <code>~/.pi/agent/knowledger-admin.token</code></p>
  <div class="row" style="margin-top:.8rem">
    <input class="grow" id="pwd" type="password" placeholder="粘贴 admin token" onkeydown="if(event.key==='Enter')login()">
    <button onclick="login()">进入</button>
    <button class="ghost" onclick="togglePwd()">显示</button>
  </div>
  <p class="err" id="loginerr" style="margin:.6rem 0 0"></p>
</div>

<div id="panel" class="hide">
  <div class="card">
    <div class="row" style="justify-content:space-between">
      <div><b>已登录</b> <span class="muted" id="who"></span></div>
      <button class="ghost mini" onclick="logout()">退出</button>
    </div>
  </div>

  <h2>签发新 token</h2>
  <div class="card">
    <div class="row">
      <input class="grow" id="name" placeholder="持有人名字（如 张三）">
      <select id="role" style="font:inherit;padding:.55rem .7rem;border-radius:10px;border:1px solid var(--line);background:var(--surface)">
        <option value="readonly">只读</option><option value="full">全权</option>
      </select>
      <button onclick="create()">签发</button>
    </div>
    <p class="hint">只读 = 只能查知识库；全权 = 也能改（改动会回流到 codeup）。一人一枚，可随时撤销。</p>
    <div id="newtok" class="card hide" style="margin:.8rem 0 0;background:var(--accent-soft);border-color:#F0DCB6"></div>
  </div>

  <h2>现有 token</h2>
  <table><thead><tr><th>名字</th><th>角色</th><th>令牌</th><th>签发时间</th><th></th></tr></thead>
  <tbody id="rows"></tbody></table>

  <h2>安装文本模板</h2>
  <pre id="tpl"></pre>
</div>
<div id="toast"></div>
</div>
<script>
const $ = id => document.getElementById(id);
function toast(msg){
  const t = $('toast'); t.textContent = msg; t.classList.add('show');
  clearTimeout(t._h); t._h = setTimeout(()=>t.classList.remove('show'), 2200);
}
function togglePwd(){ const p=$('pwd'); p.type = (p.type==='password'?'text':'password'); }
async function api(path, opt={}){
  const r = await fetch(path, {credentials:'same-origin', ...opt,
    headers:{'Content-Type':'application/json', ...(opt.headers||{})}});
  const d = await r.json().catch(()=>({error:'bad json'}));
  if(!r.ok) throw new Error(d.error || ('HTTP '+r.status));
  return d;
}
async function login(){
  const raw = $('pwd').value.trim();
  if(!raw){ $('loginerr').textContent='先粘贴 admin token'; return; }
  try{
    await api('/admin/api/login', {method:'POST', body: JSON.stringify({token: raw})});
    $('pwd').value=''; show();
  }catch(e){
    $('loginerr').textContent = '登录失败：'+e.message+'（检查是否多粘了换行，或用错了 token——要的是 admin token，不是列表里的 MCP token）';
  }
}
async function logout(){
  try{ await api('/admin/api/logout', {method:'POST'}); }catch(e){}
  $('panel').classList.add('hide'); $('login').classList.remove('hide');
}
async function show(){
  try{
    const d = await api('/admin/api/tokens');
    $('login').classList.add('hide'); $('panel').classList.remove('hide');
    $('rows').innerHTML = d.tokens.map(t=>'<tr><td><b>'+esc(t.name)+'</b></td>'
      + '<td><span class="badge '+t.role+'">'+(t.role==='full'?'全权':'只读')+'</span></td>'
      + '<td><code>'+esc(t.token)+'</code></td><td class="muted">'+esc(t.created)+'</td>'
      + '<td style="white-space:nowrap">'
      + '<button class="ghost mini" onclick="copyToken(`'+t.token+'`)">复制 token</button> '
      + '<button class="mini" onclick="copyCfg(`'+t.token+'`)">复制 MCP 配置</button> '
      + '<button class="danger mini" onclick="revoke(`'+t.token+'`)">撤销</button></td></tr>').join('')
      || '<tr><td colspan="5" class="muted">还没有 token</td></tr>';
    if(d.template) $('tpl').textContent = d.template;
    if(d.url) $('url').textContent = d.url;
  }catch(e){
    $('login').classList.remove('hide'); $('panel').classList.add('hide');
    $('loginerr').textContent = '未登录或加载失败：'+e.message;
  }
}
function esc(s){ return String(s==null?'':s).replace(/[&<>"]/g, c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c])); }
async function copy(text, label){
  try{ await navigator.clipboard.writeText(text); toast('已复制'+label); }
  catch(e){
    const ta=document.createElement('textarea'); ta.value=text; document.body.appendChild(ta); ta.select();
    try{ document.execCommand('copy'); toast('已复制'+label); }catch(e2){ toast('复制失败，请手动选中'); }
    ta.remove();
  }
}
async function copyToken(t){ const d = await api('/admin/api/tokens/'+encodeURIComponent(t)); await copy(d.token, ' token'); }
async function copyCfg(t){ const d = await api('/admin/api/tokens/'+encodeURIComponent(t)); await copy(d.config, ' MCP 配置'); }
async function create(){
  try{
    const d = await api('/admin/api/tokens', {method:'POST', body: JSON.stringify({name:$('name').value, role:$('role').value})});
    const box=$('newtok'); box.classList.remove('hide');
    box.innerHTML = '<b>已签发：'+esc(d.name)+'（'+(d.role==='full'?'全权':'只读')+'）</b><br><code>'+esc(d.token)+'</code>';
    $('name').value=''; show(); toast('已签发');
  }catch(e){ toast('签发失败：'+e.message); }
}
async function revoke(t){
  try{ await api('/admin/api/tokens/'+encodeURIComponent(t), {method:'DELETE'}); show(); toast('已撤销'); }
  catch(e){ toast('撤销失败：'+e.message); }
}
show();
</script></body></html>"""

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
        ver = hashlib.sha256(ADMIN_HTML.encode("utf-8")).hexdigest()[:8]
        if request.query_params.get("v") != ver:
            from starlette.responses import RedirectResponse
            return RedirectResponse(f"/admin/?v={ver}", status_code=302)
        return HTMLResponse(ADMIN_HTML.replace("{FAVICON}", favicon_data_uri()).replace("{CSS}", BASE_CSS))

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

SEARCH_HTML = """<!doctype html><html lang="zh"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>正也知识库 · 检索</title>
<link rel="icon" type="image/svg+xml" href="{FAVICON}">
<style>{CSS}</style>
</head><body><div class="wrap">
<header class="top">
  <div>
    <h1>正也 / 销讯通 知识库</h1>
    <p class="sub">产品功能、业务场景、市场素材 —— 只读检索</p>
  </div>
</header>

<div id="login" class="card login">
  <h2 style="margin-top:0">登录</h2>
  <p class="hint">用管理员发给你的 token 登录（只读的也行）。</p>
  <div class="row" style="margin-top:.8rem">
    <input class="grow" id="pwd" type="password" placeholder="粘贴你的 token" onkeydown="if(event.key==='Enter')login()">
    <button onclick="login()">进入</button>
    <button class="ghost" onclick="togglePwd()">显示</button>
  </div>
  <p class="err" id="loginerr" style="margin:.6rem 0 0"></p>
</div>

<div id="main" class="hide">
  <div class="row" style="margin-bottom:.9rem">
    <button class="ghost mini" id="tabSearch" onclick="switchTab('search')">检索</button>
    <button class="ghost mini" id="tabBrowse" onclick="switchTab('browse')">浏览全库</button>
    <button class="ghost mini" onclick="openMap()">结构图</button>
    <span class="grow"></span>
    <span class="chip" style="padding:.2rem .6rem">只读 · <b id="whoTop"></b></span>
    <button class="ghost mini" onclick="logout()">退出</button>
  </div>

  <div id="viewSearch">
    <div class="card">
      <div class="row">
        <input class="grow" id="q" placeholder="功能名、业务场景、市场素材…" onkeydown="if(event.key==='Enter')go()">
        <button onclick="go()">搜索</button>
      </div>
      <p class="hint" style="margin:.35rem 0 0">搜不到？切到「浏览全库」按系统翻。</p>
    </div>
    <div id="summary" class="hint" style="margin:1.1rem 0 .3rem"></div>
    <div id="box"></div>
  </div>

  <div id="viewBrowse" class="hide">
    <div class="card">
      <p class="hint" style="margin:0" id="treeHint">加载中…</p>
    </div>
    <div class="browse">
      <div class="card tree" id="tree"></div>
      <div class="card detail" id="detail">
        <p class="muted" style="margin:0 0 .3rem">卡片详情</p>
        <p class="hint" style="margin:0">点左边的条目，这里会显示完整定义、来源、下级和相关关系。</p>
      </div>
    </div>
  </div>
</div>
<dialog id="cardModal">
  <div class="dlg-head"><span class="hint" style="margin:0">卡片详情</span>
    <button class="xbtn" title="关闭" onclick="document.getElementById('cardModal').close()">×</button></div>
  <div id="modalBody"></div>
</dialog>
<footer class="foot">结果来自知识库快照（材料，非硬规则）· 有疑问找对应 owner</footer>
</div>
<script>
const $ = id => document.getElementById(id);
function esc(s){ return String(s==null?'':s).replace(/[&<>"]/g, c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c])); }
function togglePwd(){ const p=$('pwd'); p.type = (p.type==='password'?'text':'password'); }
async function api(path, opt={}){
  const r = await fetch(path, {credentials:'same-origin', ...opt,
    headers:{'Content-Type':'application/json', ...(opt.headers||{})}});
  const d = await r.json().catch(()=>({error:'bad json'}));
  if(!r.ok) throw new Error(d.error || ('HTTP '+r.status));
  return d;
}
async function login(){
  const t = $('pwd').value.trim();
  if(!t){ $('loginerr').textContent='先粘贴你的 token'; return; }
  try{
    const d = await api('/search/api/login', {method:'POST', body: JSON.stringify({token:t})});
    $('pwd').value=''; show(d.name);
  }catch(e){ $('loginerr').textContent='登录失败：'+e.message; }
}
async function logout(){
  try{ await api('/search/api/logout', {method:'POST'}); }catch(e){}
  $('main').classList.add('hide'); $('login').classList.remove('hide'); $('box').innerHTML='';
}
function show(name){
  $('login').classList.add('hide'); $('main').classList.remove('hide');
  $('who').textContent = name ? ('已登录：'+name+' · 只读检索，搜不到可以换个说法') : '';
  $('whoTop').textContent = name || '';
}
async function go(){
  const q = $('q').value.trim();
  if(!q) return;
  $('box').innerHTML = '<div class="card muted">搜索中…</div>';
  $('summary').textContent = '';
  try{
    const d = await api('/search/api/query', {method:'POST', body: JSON.stringify({q})});
    const hits = d.hits || [];
    if(!hits.length){
      $('box').innerHTML = '<div class="card muted">没命中。换个说法试试，比如直接输功能名（费控系统 / 市场活动 / 拜访签到）。</div>';
      return;
    }
    $('summary').textContent = '共 '+hits.length+' 条结果（关键词：'+esc(d.query)+'）';
    $('box').innerHTML = hits.map(h=>'<div class="card hit" data-goto="'+h.id+'" title="点击看详情">'
      + '<h3>'+esc(h.name||h.id)+'</h3>'
      + '<div class="meta"><span class="badge type">'+esc(h.type||'')+'</span>'
      + '<span>'+esc(h.path||h.id)+'</span>'
      + '<span>owner '+esc(h.owner||'')+'</span>'
      + '<span>'+esc(h.id)+'</span>'
      + (h.versions&&h.versions.length?('<span>版本 '+esc(h.versions.join('/'))+'</span>'):'')
      + '</div>'
      + (h.definition?('<div class="def">'+esc(String(h.definition))+'</div>'):'')
      + (h.src?('<div class="meta" style="margin-top:.5rem">来源 '+esc(h.src)+'</div>'):'')
      + '</div>').join('');
  }catch(e){
    $('box').innerHTML = '<div class="card err">'+esc(e.message)+'</div>';
  }
}
function openMap(){
  const w = window.open('/map/', '_blank');
  if(!w) location.href = '/map/';
}
function switchTab(t){
  $('viewSearch').classList.toggle('hide', t!=='search');
  $('viewBrowse').classList.toggle('hide', t!=='browse');
  $('tabSearch').className = 'ghost mini' + (t==='search' ? ' ' : '');
  $('tabBrowse').className = 'ghost mini' + (t==='browse' ? ' ' : '');
  if(t==='browse') loadTree();
}
function nodeHtml(n){
  const kids = (n.children||[]).map(nodeHtml).join('');
  return '<details><summary data-id="'+n.id+'"><span class="node"><b>'+esc(n.name||n.id)+'</b>'
    + '<span class="t">'+esc(n.type||'')+'</span></span></summary>'
    + (kids || '<div class="hint" style="margin:.2rem 0 .4rem 1rem">（无下级）</div>')+'</details>';
}
let treeLoaded = false;
async function loadTree(){
  if(treeLoaded) return;
  try{
    const d = await api('/search/api/tree');
    $('tree').innerHTML = d.roots.map(nodeHtml).join('') || '<p class="muted">空</p>';
    $('treeHint').textContent = '共 '+d.total+' 张卡 · 点标题展开下级，再点条目看详情';
    treeLoaded = true;
  }catch(e){ $('treeHint').textContent = '加载失败：'+e.message; }
}
function cardHtml(d){
  const c = d.card;
  const src = (c.sources||[]).map(x=>x.doc||'').join('、');
  const ev = c.evidence||{};
  const rels = (d.edges||[]).map(r=>'<div>· '+esc(r.rel)+' → <b>'+esc(r.other_name||r.other)+'</b>'
    + '<span class="t"> '+(r.by?('（'+esc(r.by)+' 审）'):'')+'</span></div>').join('') || '<span class="muted">无</span>';
  const kids = (d.children||[]).map(x=>'<a href="#" data-goto="'+x.id+'">'+esc(x.name)+'</a>').join('、') || '<span class="muted">无</span>';
  return '<div class="crumb"><span class="badge type">'+esc(c.type||'')+'</span>'
    + '<span class="hint" style="margin:0">'+esc(c.id)+' · owner '+esc(c.owner||'')
    + ' · '+esc(c.block||'')+' · '+esc(c.status||'')+'</span></div>'
    + '<h3 style="margin:0 0 .55rem">'+esc(c.name)+'</h3>'
    + (d.parent?('<p class="hint" style="margin:.2rem 0">上级：<a href="#" data-goto="'+d.parent.id+'">'+esc(d.parent.name)+'</a></p>'):'')
    + (c.definition?('<div class="defbox">'+esc(c.definition)+'</div>'):'')
    + ''
    + '<dl class="kv">'
    + '<dt>来源</dt><dd>'+esc(src||'—')+(ev.src?('<br><span class="hint">'+esc(ev.src)+'</span>'):'')+'</dd>'
    + '<dt>术语</dt><dd>'+esc((c.candidates||[]).join('、')||'—')+'</dd>'
    + '<dt>下级</dt><dd>'+kids+'</dd>'
    + '<dt>关系</dt><dd>'+rels+'</dd>'
    + '</dl>';
}
function el(tag, opts, kids){
  const n = document.createElement(tag);
  if(opts) Object.keys(opts).forEach(k => {
    if(k === 'text') n.textContent = opts[k];
    else if(k === 'cls') n.className = opts[k];
    else if(k === 'onclick') n.addEventListener('click', opts[k]);
    else if(k === 'style') n.style.cssText = opts[k];
    else n.setAttribute(k, opts[k]);
  });
  (kids||[]).forEach(c => n.appendChild(c));
  return n;
}
function putHtml(el, html){
  const doc = new DOMParser().parseFromString(html, 'text/html');
  el.replaceChildren(...doc.body.childNodes);
}
async function loadRaw(src, cid){
  const box = document.getElementById('rawbox-'+cid);
  if(!box) return;
  const target = box.querySelector('.rawcontent');
  try{
    const r = await fetch('/search/api/raw?path='+encodeURIComponent(src), {credentials:'same-origin'});
    if(!r.ok) throw new Error('HTTP '+r.status);
    const d = await r.json();
    putHtml(target, d.html || '');
    const btn = box.querySelector('button');
    if(btn) btn.remove();
  }catch(e){ target.textContent = '读不了原文：'+e.message; }
}
function fillRaw(container, d){
  const c = d.card || {};
  if(!c.raw_preview && !c.raw_note) return;
  const box = el('div', {cls:'rawbox'});
  box.appendChild(el('div', {cls:'rawhead', text:'原文（源文件：' + (c.src||'') + '）'}));
  if(c.raw_preview){
    const content = el('div', {cls:'rawcontent'});
    putHtml(content, c.raw_preview);
    box.appendChild(content);
    const row = el('div', {cls:'row'});
    row.style.padding = '0 .7rem .6rem';
    const btn = el('button', {cls:'ghost mini', text:'展开全文'});
    btn.addEventListener('click', async () => {
      try{
        const rr = await fetch('/search/api/raw?path=' + encodeURIComponent(c.src||''), {credentials:'same-origin'});
        if(!rr.ok) throw new Error('HTTP ' + rr.status);
        const dd = await rr.json();
        putHtml(content, dd.html || '');
        btn.remove();
      }catch(e){ content.textContent = '读不了原文：' + e.message; }
    });
    const dl = el('button', {cls:'ghost mini', text:'下载原件'});
    dl.addEventListener('click', () => {
      window.open('/search/api/raw?path=' + encodeURIComponent(c.src||'') + '&download=1', '_blank');
    });
    row.appendChild(btn);
    row.appendChild(dl);
    box.appendChild(row);
  }else{
    box.appendChild(el('p', {cls:'hint', text: c.raw_note}));
  }
  container.appendChild(box);
}
async function openCard(id, modal){
  if(!modal){
    document.querySelectorAll('#tree summary.sel').forEach(e=>e.classList.remove('sel'));
    const cur = document.querySelector('#tree summary[data-id="'+id+'"]');
    if(cur) cur.classList.add('sel');
  }
  try{
    const d = await api('/search/api/card?id='+encodeURIComponent(id));
    if(modal){
      const box = $('modalBody');
      box.innerHTML = cardHtml(d);
      fillRaw(box, d);
      $('cardModal').showModal();
    }else{
      const box = $('detail');
      box.innerHTML = cardHtml(d);
      fillRaw(box, d);
    }
  }catch(e){
    const msg = '<p class="err">'+esc(e.message)+'</p>';
    if(modal){ $('modalBody').innerHTML = msg; $('cardModal').showModal(); }
    else $('detail').innerHTML = msg;
  }
}
document.addEventListener('click', e => {
  const dl = e.target.closest('[data-dl-src]');
  if(dl){ e.preventDefault(); window.open('/search/api/raw?path=' + encodeURIComponent(dl.getAttribute('data-dl-src')) + '&download=1', '_blank'); return; }
  const rawBtn = e.target.closest('button[data-raw-src]');
  if(rawBtn){ e.preventDefault(); loadRaw(rawBtn.getAttribute('data-raw-src'), rawBtn.getAttribute('data-raw-id')); return; }
  const link = e.target.closest('a[data-goto]');
  if(link){
    e.preventDefault();
    const inModal = !!e.target.closest('#cardModal');
    openCard(link.dataset.goto, inModal);
    return;
  }
  const hit = e.target.closest('.hit[data-goto]');
  if(hit){ openCard(hit.dataset.goto, true); return; }
  const sum = e.target.closest('#tree summary[data-id]');
  if(sum){ openCard(sum.dataset.id, false); }
});
(async () => { try{ const d = await api('/search/api/me'); show(d.name); }catch(e){} })();
</script></body></html>"""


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
    onto_cache: dict = {"mtime": 0.0, "data": None}

    def _onto():
        """读 build/ontology.json（按 mtime 缓存；编译产物不在就直接说没编译）。"""
        import json
        p = root / "build" / "ontology.json"
        if not p.exists():
            return None
        mtime = p.stat().st_mtime
        if onto_cache["data"] is None or onto_cache["mtime"] != mtime:
            onto_cache["mtime"] = mtime
            try:
                onto_cache["data"] = json.loads(p.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                onto_cache["data"] = None
        return onto_cache["data"]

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
        return HTMLResponse(SEARCH_HTML.replace("{FAVICON}", favicon_data_uri()).replace("{CSS}", BASE_CSS))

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
        """结构图（旭日 + 树）：登录后看，产物是 build/map.html（build 时生成）。"""
        if not _token_of(request):
            return JSONResponse({"error": "未登录或 token 已被撤销"}, status_code=401)
        p = root / "build" / "map.html"
        if not p.exists():
            return HTMLResponse("<p style='font:15px/1.6 -apple-system,sans-serif;padding:2rem'>"
                                "结构图还没生成：服务器上跑一次 <code>knowledger build</code>。</p>",
                                status_code=503)
        return HTMLResponse(p.read_text(encoding="utf-8"))

    async def api_tree(request):
        if not _token_of(request):
            return JSONResponse({"error": "未登录或 token 已被撤销"}, status_code=401)
        onto = _onto()
        if onto is None:
            return JSONResponse({"error": "知识库还没编译快照"}, status_code=503)
        return JSONResponse(_tree(onto))

    async def api_card(request):
        if not _token_of(request):
            return JSONResponse({"error": "未登录或 token 已被撤销"}, status_code=401)
        onto = _onto()
        if onto is None:
            return JSONResponse({"error": "知识库还没编译快照"}, status_code=503)
        cid = request.query_params.get("id", "")
        ents = {e["id"]: e for e in onto["entities"]}
        e = ents.get(cid)
        if e is None:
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
        return JSONResponse({"card": card, "parent": parent, "children": children, "edges": rels})

    async def api_raw(request):
        """原文全文：按相对路径读 raw/ 下的文件（登录后）。

        ?download=1 → 返回原件字节（原件一直保留在 raw/，这里只是给个下载口）。
        """
        if not _token_of(request):
            return JSONResponse({"error": "未登录或 token 已被撤销"}, status_code=401)
        rel = request.query_params.get("path", "")
        if request.query_params.get("download") == "1":
            p = _raw_path(rel)
            if not p:
                return JSONResponse({"error": "找不到这个源文件"}, status_code=404)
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
        onto = _onto()
        if onto is None:
            return JSONResponse({"error": "知识库还没编译快照（服务器上跑一次 knowledger build）"}, status_code=503)
        from . import compile as C
        res = C.recall(onto, q, limit=int(body.get("limit") or 12))
        import json as _json
        from starlette.responses import Response
        return Response(_json.dumps(res, ensure_ascii=False), media_type="application/json")

    return Starlette(routes=[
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
