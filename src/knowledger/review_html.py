"""review_html.py — build/review.html: single-file keyboard-driven triage over candidate entries.

Same philosophy as graph.html: the page helps a human SEE and DECIDE (localStorage),
the file it downloads (review-decisions.json) is the hand-off to CLI / Agent. It never
writes the library itself.
"""
from __future__ import annotations

import json
from pathlib import Path

from .compile import review_data
from .config import Config

TEMPLATE = Path(__file__).parent / "templates" / "review.html"


def write_review_html(cfg: Config) -> Path:
    data = json.dumps(review_data(cfg), ensure_ascii=False)
    html = (TEMPLATE.read_text(encoding="utf-8")
            .replace("__NAME__", cfg.name)
            .replace("__DATA__", data.replace("</", "<\\/")))
    cfg.build.mkdir(exist_ok=True)
    out = cfg.build / "review.html"
    out.write_text(html, encoding="utf-8")
    return out
