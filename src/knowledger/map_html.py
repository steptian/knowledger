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


def write_html(cfg: Config, onto: dict | None = None) -> Path:
    ont: dict = onto if onto is not None else {}
    if not ont:
        try:
            ont = json.loads((cfg.build / "ontology.json").read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            ont = {"entities": [], "edges": []}
    data = json.dumps(payload(ont), ensure_ascii=False)
    html = TEMPLATE.read_text(encoding="utf-8")
    html = html.replace("__NAME__", cfg.name)
    html = html.replace("__COUNT__", str(len(ont.get("entities", []))))
    from .remote import favicon_data_uri
    html = html.replace("__CSS__", (TPL / "base.css").read_text(encoding="utf-8"))
    html = html.replace("__NAV__", (TPL / "nav.html").read_text(encoding="utf-8"))
    html = html.replace("__COMMON_JS__", (TPL / "common.js").read_text(encoding="utf-8"))
    html = html.replace("__FAVICON__", favicon_data_uri())
    # "</" inside a <script> block would close the script; escape it for the JSON payload
    html = html.replace("__DATA__", data.replace("</", "<\\/"))
    out = cfg.build / "map.html"
    out.write_text(html, encoding="utf-8")
    return out
