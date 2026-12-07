/* eslint-disable */
/* 共享脚本：DOM 小工具、toast、当前用户、导航高亮、快捷键
   （这是被各页面内联注入的公共片段，单文件里「未使用」的函数在页面中才有意义） */
const $ = id => document.getElementById(id);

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
function svgEl(tag, attrs, text){
  const n = document.createElementNS('http://www.w3.org/2000/svg', tag);
  Object.keys(attrs||{}).forEach(k => n.setAttribute(k, attrs[k]));
  if(text !== undefined) n.textContent = text;
  return n;
}
function putHtml(target, html){
  const doc = new DOMParser().parseFromString(String(html == null ? '' : html), 'text/html');
  const nodes = [...doc.body.childNodes];
  target.replaceChildren(...nodes);
}
function toast(msg){
  let t = $('toast');
  if(!t){ t = el('div', {id:'toast'}); document.body.appendChild(t); }
  t.textContent = msg;
  t.classList.add('show');
  clearTimeout(t._h);
  t._h = setTimeout(()=>t.classList.remove('show'), 2400);
}
function esc(s){ return String(s==null?'':s).replace(/[&<>"]/g, c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c])); }
async function api(path, opt={}){
  const r = await fetch(path, {credentials:'same-origin', ...opt,
    headers:{'Content-Type':'application/json', ...(opt.headers||{})}});
  const d = await r.json().catch(()=>({error:'bad json'}));
  if(!r.ok) throw new Error(d.error || ('HTTP ' + r.status));
  return d;
}
async function copyText(text, label){
  try{ await navigator.clipboard.writeText(text); toast('已复制' + (label||'')); }
  catch{
    const ta = el('textarea'); ta.value = text;
    document.body.appendChild(ta); ta.select();
    try{ document.execCommand('copy'); toast('已复制' + (label||'')); }
    catch{ toast('复制失败，请手动选中'); }
    ta.remove();
  }
}
function markNav(){
  const cur = document.body.dataset.nav;
  document.querySelectorAll('.nav a').forEach(a => a.classList.toggle('on', a.dataset.nav === cur));
}
async function loadWho(){
  try{
    const d = await api('/search/api/me');
    if($('whoName')) $('whoName').textContent = d.name || '（未命名）';
    if($('whoRole')) $('whoRole').textContent = d.role === 'admin' ? '管理员' : (d.role === 'full' ? '全权' : '只读');
    if($('whoBox')) $('whoBox').classList.remove('hide');
    return d;
  }catch{
    if($('whoBox')) $('whoBox').classList.add('hide');
    return null;
  }
}
function bindLogout(){
  const b = $('btnLogout');
  if(b) b.addEventListener('click', async () => {
    try{ await api('/search/api/logout', {method:'POST'}); }catch{}
    try{ await api('/admin/api/logout', {method:'POST'}); }catch{}
    window.location.assign('/search/');
  });
}
document.addEventListener('keydown', e => {
  if(e.key === 'Escape'){
    const dlg = document.querySelector('dialog[open]');
    if(dlg){ dlg.close(); return; }
    const dr = document.querySelector('#drawer.open');
    if(dr){ dr.classList.remove('open'); const sc = $('scrim'); if(sc) sc.style.display='none'; }
  }
});
async function restoreSession(){
  const d = await loadWho();
  if(d && $('login')) $('login').classList.add('hide');
  if(d && $('main')) $('main').classList.remove('hide');
  return d;
}
markNav();
bindLogout();
