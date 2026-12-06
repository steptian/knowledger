"""graph_html.py — build/graph.html: a single-file, dependency-free view over graph.json.

Purpose is narrow: help a human SEE the graph and COPY a command for an Agent to run.
Editing happens in the CLI (knowledger approve ...), not by dragging on the canvas.

The five-station banner is rendered here as static HTML from numbers computed in
compile._stations() (carried inside graph.json) — zero JS, zero fetch on the page.
"""
from __future__ import annotations

import json
from html import escape
from pathlib import Path

from .config import Config

TEMPLATE = Path(__file__).parent / "templates" / "graph.html"


def stations_html(st: dict | None) -> str:
    """五工位横幅 → 静态 HTML。you = 「你在这」的工位下标（琥珀 + ▲），None 不标。"""
    if not st:
        return ""
    cells = []
    for i, s in enumerate(st.get("stations") or []):
        here = i == st.get("you")
        mark = '<span class="st-mark">▲ 你在这</span>' if here else ""
        cells.append(f'<div class="st-cell{" here" if here else ""}">'
                     f'<div class="st-name">{escape(str(s["name"]))}{mark}</div>'
                     f'<div class="st-big">{escape(str(s["big"]))}</div>'
                     f'<div class="st-sub">{escape(str(s["sub"]))}</div>'
                     f'<div class="st-who">{escape(str(s["who"]))}</div></div>')
    return '<div class="stations">' + "".join(cells) + "</div>"


def write_html(cfg: Config) -> Path:
    data = (cfg.build / "graph.json").read_text(encoding="utf-8")
    try:
        st = json.loads(data).get("stations")
    except json.JSONDecodeError:
        st = None
    html = TEMPLATE.read_text(encoding="utf-8")
    # "</" inside a <script> block would close the script; escape it for the JSON payload
    html = html.replace("__NAME__", cfg.name).replace("__DATA__", data.replace("</", "<\\/"))
    html = html.replace("<!-- five-stations -->", stations_html(st))
    out = cfg.build / "graph.html"
    out.write_text(html, encoding="utf-8")
    return out
