"""map_html.py — build/map.html: 旭日图 + 可折叠树（给人看结构）。

为什么不是力导向图：783 张卡铺在画布上是一团毛线，读不出结构；
层级（contains）本身就是知识库的主结构，旭日看分布、树看细节，都比力导向清楚。

零依赖：自绘 SVG + 原生 DOM（不拼 HTML 字符串，不引外部库）。
"""
from __future__ import annotations

import json
from pathlib import Path

from .config import Config

TPL = Path(__file__).parent / "templates"
TEMPLATE = TPL / "map.html"
DEF_MAX = 600


def payload(onto: dict) -> dict:
    """把本体抽成页面要的两样：节点（带定义/来源）+ contains 边。"""
    nodes = []
    for e in onto.get("entities", []):
        defn = (e.get("definition") or "").strip()
        ev = e.get("evidence") or {}
        nodes.append({
            "id": e.get("id"),
            "name": e.get("name") or e.get("id"),
            "type": e.get("type") or "",
            "owner": e.get("owner") or "",
            "block": e.get("block") or "",
            "def": defn[:DEF_MAX],
            "src": ev.get("src") or "",
        })
    edges = [{"from": ed.get("from"), "other": ed.get("other")}
             for ed in onto.get("edges", []) if ed.get("rel") == "contains"]
    return {"nodes": nodes, "edges": edges}


def render_html(cfg: Config, onto: dict, *, pending_count: int = 0) -> str:
    """模板 → 完整 HTML。isolated note：有待复审隔离卡时副标题里提一句（给读者的可见性）。"""
    data = json.dumps(payload(onto), ensure_ascii=False)
    from html import escape
    html = TEMPLATE.read_text(encoding="utf-8")
    from .remote import favicon_data_uri
    html = html.replace("__CSS__", (TPL / "base.css").read_text(encoding="utf-8"))
    html = html.replace("__NAV__", (TPL / "nav.html").read_text(encoding="utf-8"))   # 先插导航（内含 __BRAND__）
    html = html.replace("__COMMON_JS__", (TPL / "common.js").read_text(encoding="utf-8"))
    html = html.replace("__FAVICON__", favicon_data_uri())
    html = html.replace("__NAME__", escape(cfg.name))
    html = html.replace("__BRAND__", escape(cfg.name))
    html = html.replace("__COUNT__", str(len(onto.get("entities", []))))
    note = f" · 另有 {pending_count} 份文档待复核（已暂时隔离）" if pending_count else ""
    html = html.replace("__ISOLATED_NOTE__", note)
    # "</" inside a <script> block would close the script; escape it for the JSON payload
    html = html.replace("__DATA__", data.replace("</", "<\\/"))
    return html


def write_html(cfg: Config, onto: dict | None = None, *, pending_count: int = 0) -> Path:
    ont: dict = onto if onto is not None else {}
    if not ont:
        try:
            ont = json.loads((cfg.build / "ontology.json").read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            ont = {"entities": [], "edges": []}
    out = cfg.build / "map.html"
    out.write_text(render_html(cfg, ont, pending_count=pending_count), encoding="utf-8")
    return out
