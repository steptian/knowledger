"""review_html.py — build/review.html: single-file keyboard-driven triage over candidate entries.

Same philosophy as graph.html: the page helps a human SEE and DECIDE (localStorage),
the file it downloads (review-decisions.json) is the hand-off to CLI / Agent. It never
writes the library itself.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from .compile import review_data
from .config import Config

TEMPLATE = Path(__file__).parent / "templates" / "review.html"


def _digest(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def review_payload(cfg: Config) -> dict:
    """离线页和导入共用候选指纹及逐条基线。库绑定本地实例，迁移后重新导出。"""
    data = review_data(cfg)
    data["library"] = _digest([cfg.name, str(cfg.root.resolve())])
    for card in data["cards"]:
        records = data["decisions"].get(card["id"], {})
        for q in card["candidates"]:
            q["fingerprint"] = _digest([card["id"], q["mark"], q.get("section"), q["text"]])
            q["base"] = _digest(records.get(str(q["n"])))
    return data


def write_review_html(cfg: Config) -> Path:
    data = json.dumps(review_payload(cfg), ensure_ascii=False)
    html = (TEMPLATE.read_text(encoding="utf-8")
            .replace("__NAME__", cfg.name)
            .replace("__DATA__", data.replace("</", "<\\/")))
    cfg.build.mkdir(exist_ok=True)
    out = cfg.build / "review.html"
    out.write_text(html, encoding="utf-8")
    return out
