"""md_render.py — 极简 Markdown 渲染（只为了让人看得懂原文）。

为什么不用现成的库：knowledger 核心零第三方依赖，这一条不能破。
范围就够用：围栏代码块、GFM 表格、标题、列表、粗斜体、行内代码、链接。

安全：先 html.escape 全文，再在转义后的文本上做结构化 → 输出里不会出现任何
未经转义的原始字符；链接只放行 http/https/mailto，其余降级成纯文本。
"""
from __future__ import annotations

import html
import re
from html.parser import HTMLParser

_FENCE = re.compile(r"^\s*```")
_HEADING = re.compile(r"^(#{1,6})\s+(.*)$")
_UL = re.compile(r"^\s*[-*+]\s+(.*)$")
_OL = re.compile(r"^\s*\d+[.)]\s+(.*)$")
_TABLE_SEP = re.compile(r"^\s*\|?[\s:\-|]+\|[\s:\-|]*$")
_TABLE_ROW = re.compile(r"^\s*\|.*\|\s*$")
_INLINE_CODE = re.compile(r"`([^`]+)`")
_BOLD = re.compile(r"\*\*([^*]+)\*\*")
_ITALIC = re.compile(r"(?<!\*)\*([^*\n]+)\*(?!\*)")
_LINK = re.compile(r"\[([^\]]+)\]\(([^)\s]+)\)")


def _inline(text: str) -> str:
    """行内标记（在已转义的文本上做）。"""
    # 逐段处理：先抽出行内代码，再处理其它
    pieces = re.split(r"(`[^`]+`)", text)
    res = []
    for piece in pieces:
        if piece.startswith("`") and piece.endswith("`") and len(piece) > 1:
            res.append("<code>" + piece[1:-1] + "</code>")
            continue
        piece = _BOLD.sub(r"<strong>\1</strong>", piece)
        piece = _ITALIC.sub(r"<em>\1</em>", piece)
        piece = _LINK.sub(_link, piece)
        res.append(piece)
    return "".join(res)


def _link(m: re.Match) -> str:
    label, href = m.group(1), m.group(2)
    if href.startswith(("http://", "https://", "mailto:")):
        return f'<a href="{href}" target="_blank" rel="noopener">{label}</a>'
    return label


def _split_row(line: str) -> list[str]:
    return [c.strip() for c in line.strip().strip("|").split("|")]


_COMMENT = re.compile(r"<!--.*?-->", re.S)


def render(text: str) -> str:
    """Markdown → HTML 片段（已转义，安全）。"""
    text = _COMMENT.sub("", text)      # 去掉 HTML 注释（旁车头部的生成说明等）
    esc = html.escape(text)
    lines = esc.split("\n")
    out: list[str] = []
    i = 0
    in_code = False
    code_buf: list[str] = []
    list_kind = None  # 'ul' | 'ol' | None

    def close_list():
        nonlocal list_kind
        if list_kind:
            out.append(f"</{list_kind}>")
            list_kind = None

    while i < len(lines):
        line = lines[i]
        if _FENCE.match(line):
            if in_code:
                out.append("<pre><code>" + "\n".join(code_buf) + "</code></pre>")
                code_buf = []
                in_code = False
            else:
                close_list()
                in_code = True
            i += 1
            continue
        if in_code:
            code_buf.append(line)
            i += 1
            continue
        # 表格：当前行是 |...| 且下一行是分隔行
        if _TABLE_ROW.match(line) and i + 1 < len(lines) and _TABLE_SEP.match(lines[i + 1]) \
                and "|" in lines[i + 1]:
            close_list()
            head = _split_row(line)
            i += 2
            body = []
            while i < len(lines) and _TABLE_ROW.match(lines[i]):
                body.append(_split_row(lines[i]))
                i += 1
            out.append("<table><thead><tr>"
                       + "".join(f"<th>{_inline(c)}</th>" for c in head)
                       + "</tr></thead><tbody>")
            for row in body:
                out.append("<tr>" + "".join(f"<td>{_inline(c)}</td>" for c in row) + "</tr>")
            out.append("</tbody></table>")
            continue
        m = _HEADING.match(line)
        if m:
            close_list()
            lvl = min(len(m.group(1)), 4)
            out.append(f"<h{lvl}>{_inline(m.group(2).strip())}</h{lvl}>")
            i += 1
            continue
        m = _UL.match(line)
        if m:
            if list_kind != "ul":
                close_list()
                out.append("<ul>")
                list_kind = "ul"
            out.append(f"<li>{_inline(m.group(1))}</li>")
            i += 1
            continue
        m = _OL.match(line)
        if m:
            if list_kind != "ol":
                close_list()
                out.append("<ol>")
                list_kind = "ol"
            out.append(f"<li>{_inline(m.group(1))}</li>")
            i += 1
            continue
        if not line.strip():
            close_list()
            i += 1
            continue
        close_list()
        out.append(f"<p>{_inline(line)}</p>")
        i += 1
    if in_code and code_buf:
        out.append("<pre><code>" + "\n".join(code_buf) + "</code></pre>")
    close_list()
    return "\n".join(out)


# ---------- HTML（Word 另存为 .doc/.xls 常常其实是 HTML）→ Markdown ----------
class _HtmlToMd(HTMLParser):
    """极简 HTML → Markdown：表格转 Markdown 表，其余按块取文本。"""

    def __init__(self):
        self.parts: list[str] = []
        self.row: list[str] | None = None
        self.cell: list[str] | None = None
        self.in_table = False
        self.in_cell = False
        self.skip_depth = 0
        super().__init__()

    def handle_starttag(self, tag, attrs):
        if tag in ("style", "script", "head"):
            self.skip_depth += 1
            return
        if self.skip_depth:
            return
        if tag == "table":
            self.in_table = True
            self.parts.append("\n\n")
        elif tag == "tr":
            self.row = []
        elif tag in ("td", "th"):
            self.in_cell = True
            self.cell = []
        elif tag in ("p", "div", "br", "li", "tr"):
            self.parts.append("\n")
        elif tag == "li":
            self.parts.append("- ")

    def handle_endtag(self, tag):
        if tag in ("style", "script", "head"):
            self.skip_depth = max(0, self.skip_depth - 1)
            return
        if self.skip_depth:
            return
        if tag in ("td", "th") and self.in_cell:
            txt = " ".join("".join(self.cell).split())
            self.row.append(txt)
            self.in_cell = False
        elif tag == "tr" and self.row is not None:
            cells = self.row
            self.row = None
            if self.in_table and cells:
                self.parts.append("| " + " | ".join(cells) + " |")
                if len(self.parts) > 1 and not self.parts[-2].endswith("|"):
                    self.parts.append("|" + "---|" * len(cells))
        elif tag == "table":
            self.in_table = False
            self.parts.append("\n\n")

    def handle_data(self, data):
        if self.skip_depth:
            return
        if self.in_cell and self.cell is not None:
            self.cell.append(data)
        elif not self.in_table:
            self.parts.append(data)

    def result(self) -> str:
        txt = "".join(self.parts)
        lines = [" ".join(l.split()) if not l.startswith("|") else l for l in txt.split("\n")]
        out = []
        for l in lines:
            if not l.strip():
                if out and out[-1] != "":
                    out.append("")
                continue
            out.append(l)
        return "\n".join(out).strip()


def html_to_md(html: str) -> str:
    p = _HtmlToMd()
    p.feed(html)
    return p.result()


def looks_like_html(text: str) -> bool:
    head = text.lstrip("﻿ \t\r\n")[:200].lower()
    return head.startswith(("<!doctype html", "<html", "<?xml")) or ("<html" in head and "<body" in head)
