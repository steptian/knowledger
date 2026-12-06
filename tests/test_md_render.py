"""极简 Markdown 渲染的自检（表格/代码块/转义）。"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from knowledger.md_render import render  # noqa: E402


def test_table_and_heading():
    html = render("# 标题\n\n| a | b |\n|---|---|\n| 1 | 2 |\n")
    assert "<h1>标题</h1>" in html
    assert "<table>" in html and "<th>a</th>" in html and "<td>1</td>" in html


def test_code_fence_is_escaped():
    html = render("```\n<script>alert(1)</script>\n```")
    assert "<pre><code>" in html
    assert "<script>" not in html
    assert "&lt;script&gt;" in html


def test_inline_marks_and_lists():
    html = render("有 `代码` 和 **粗体**\n\n- 项一\n- 项二\n")
    assert "<code>代码</code>" in html
    assert "<strong>粗体</strong>" in html
    assert "<ul>" in html and "<li>项一</li>" in html


def test_links_only_allow_safe_schemes():
    assert "<a href=\"https://x.test\"" in render("[链接](https://x.test)")
    assert "<a " not in render("[链接](javascript:alert(1))")
