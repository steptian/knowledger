"""assets.py — 资产台账：把「厘清知识资产」变成一份人可读的 build/ASSETS.md。

只读盘点（raw/、staging/、blocks/、ontology/、config），唯一写动作是产物本身。
诚实性要求（v2 §2）：盘点指标用独立分母；空矩阵不渲染；台账只引用手写问题清单，不生成它。
"""
from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path

from . import fm
from .config import Config
from .core import load_glossary
from .ingest import BINARY_EXT, DOCX_EXT, H3, _body_text, doc_files, iter_cards

# 独立分母：不走 H3/extract_candidates，直接数行首 `#`。与生产正则不再共享前缀
# （旧 `^###\s` 与 `^###\s+(.+)$` 只差空标题，比率发现不了任何真实盲区）——复审 F4
H_GREP = {1: re.compile(r"^#(?!#)"), 2: re.compile(r"^##(?!#)"),
          3: re.compile(r"^###(?!\#)"), 4: re.compile(r"^####(?!\#)")}


def _heading_counts(text: str) -> tuple[dict[int, int], int]:
    """(H1–H4 独立行计数, H3 生产正则命中数)。逐行 match，与 extract_candidates 同用法。
    代码围栏（``` / ~~~）内的行不算标题——否则 shell 注释 `# Step A:` 会把 H1 虚高（复审：H1 81 里 39 条是围栏注释）。"""
    counts = dict.fromkeys(H_GREP, 0)
    prod = 0
    in_fence = False
    for line in text.splitlines():
        stripped = line.lstrip()
        if stripped.startswith(("```", "~~~")):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        for lvl, pat in H_GREP.items():
            if pat.match(line):
                counts[lvl] += 1
        if H3.match(line):
            prod += 1
    return counts, prod


def _read_doc_text(cfg: Config, p: Path) -> str:
    """只读地拿正文：旁车优先，office/binary 无旁车则放弃（不现场抽取——台账不得有写副作用）。"""
    sidecar = p.with_name(p.name + ".md")
    if p.suffix.lower() in DOCX_EXT | BINARY_EXT and not sidecar.exists():
        return ""
    return _body_text(cfg, p, sidecar, "")


def _core_types(cfg: Config) -> set[str]:
    return {n for n, t in cfg.types.items() if t.core}


def _matrix_section(cfg: Config) -> list[str]:
    """覆盖度矩阵（核心节点 × 外围类型 → 有/无）。只在配置显式标记了 core: true 时渲染：
    没有核心定义时「核心 = ok 边目标」是派生口径，核心↔核心的层级边会被误读成覆盖度（复审 F5）。
    外围卡为 0 时不渲染空表（v2 §2 诚实性 2）。"""
    cards = iter_cards(cfg, include_staging=True)
    core_t = _core_types(cfg)
    type_of = {str(f.get("id")): str(f.get("type") or "?") for _, f, _ in cards if f.get("id")}
    if not core_t:
        alt: dict[tuple[str, str, str], int] = {}
        for _, f, _ in cards:
            for r in f.get("relates_to", []) or []:
                if not (isinstance(r, dict) and r.get("review") == "ok"):
                    continue
                tgt = r.get("to") or r.get("from")
                if not tgt:
                    continue
                key = (str(f.get("type") or "?"), str(r.get("rel")), type_of.get(str(tgt), "?"))
                alt[key] = alt.get(key, 0) + 1
        lines = ["核心类型未标记（core: true）→ 覆盖度矩阵暂不可用，S1' 落地后启用", ""]
        if alt:
            lines.append("ok 边按（源类型, 关系, 目标类型）计数：")
            lines += [f"- {s} --{rel}--> {t}：{n}" for (s, rel, t), n in sorted(alt.items())]
        else:
            lines.append("（暂无 ok 边）")
        lines.append("")
        return lines
    ok, touched = [], set()
    for _, f, _ in cards:
        if f.get("type") in core_t or not f.get("id"):
            continue   # 外围 = 源卡类型非核心；核心之间的层级边不是覆盖度
        touched.add(str(f.get("id")))
        for r in f.get("relates_to", []) or []:
            if not isinstance(r, dict):
                continue
            tgt = r.get("to") or r.get("from")
            # 只认指向核心卡的 ok 边：外围互指（cites/about）不是覆盖度（S2' 后外围卡有了自己的边）
            if not tgt or type_of.get(str(tgt)) not in core_t:
                continue
            if r.get("review") == "ok":
                ok.append((str(f.get("id")), str(tgt)))
    if not touched:
        return ["外围 0 张 · 矩阵无意义", ""]
    if not ok:
        return [f"外围 {len(touched)} 张 · 核心节点 0 个（无 ok 边）· 矩阵无意义", ""]
    cores = sorted({t for _, t in ok})
    ptypes = sorted({type_of[s] for s, _ in ok})
    cells = {(t, type_of[s]) for s, t in ok}
    lines = [f"列 = 外围卡类型（外围 {len(touched)} 张）· 格 = 存在指向该核心节点的 ok 边 · "
             f"✓ {len(cells)} 格 / ok 边 {len(ok)} 条", ""]
    head = "| 核心节点 \\ 类型 | " + " | ".join(ptypes) + " |"
    lines += [head, "|---" + "|---" * len(ptypes) + "|"]
    name_of = {str(f.get("id")): f.get("name", "") for _, f, _ in cards if f.get("id")}
    for cid in cores:
        row = [f"`{cid}` {name_of.get(cid, '')}"] + ["✓" if (cid, t) in cells else "·" for t in ptypes]
        lines.append("| " + " | ".join(row) + " |")
    lines.append("")
    return lines


def run(cfg: Config) -> int:
    cards = iter_cards(cfg, include_staging=True)
    today = datetime.now().isoformat(timespec="seconds")

    # 1) 块 × 类型 × owner × 状态 × 日期 聚合
    agg: dict[tuple, int] = {}
    for _, f, _ in cards:
        k = (f.get("block", "?"), f.get("type", "?"), f.get("owner") or "待审",
             f.get("status", "?"), str(f.get("valid_from", "?")))
        agg[k] = agg.get(k, 0) + 1
    lines = [f"# {cfg.name} · 资产台账", "", f"> 生成 {today} · {len(cards)} 张卡（blocks/ + 有主 staging/）· `knowledger assets` 生成", "",
             "## 资产聚合（块 × 类型 × owner × 状态 × 日期）", ""]
    if agg:
        lines += ["| 块 | 类型 | owner | 状态 | 最新 valid_from | 张数 |", "|---|---|---|---|---|---|"]
        for (blk, typ, own, st, dt), n in sorted(agg.items()):
            lines.append(f"| {blk} | {typ} | {own} | {st} | {dt} | {n} |")
    else:
        lines.append("（还没有卡）")
    lines.append("")

    # 2) 盘点完整性（独立分母；v2 §2 诚实性 1；全标题分布代替「受影响文件数」死指标——复审 F4）
    hcount = dict.fromkeys(H_GREP, 0)
    h3_hits = 0
    for p, _rel in doc_files(cfg):
        text = _read_doc_text(cfg, p)
        if not text:
            continue
        c, prod = _heading_counts(text)
        for k in hcount:
            hcount[k] += c[k]
        h3_hits += prod
    den = hcount[3]
    pct = f"{h3_hits / den:.0%}" if den else "—（无三级标题）"
    total = sum(hcount.values())
    h3_share = f"{hcount[3] / total:.0%}" if total else "—"
    lines += ["## 盘点完整性（独立分母）", "",
              f"- 章节捕获率 = **{h3_hits}/{den}（{pct}）**（口径：H3 正则命中 / 独立行计数 `^###(?!\\#)`；≈100% 也该怀疑，看下行全标题分布）",
              f"- 全标题分布：H1 {hcount[1]} · H2 {hcount[2]} · H3 {hcount[3]} · H4 {hcount[4]}（合计 {total}，H3 占 {h3_share}）——占比反常低的一档是下一个盲点探针"]
    mp = cfg.ontology / "raw_manifest.json"
    items: list[dict] = []
    generated_at = ""
    if mp.exists():
        try:
            _m = json.loads(mp.read_text(encoding="utf-8"))
            items = _m.get("items", [])
            generated_at = str(_m.get("generated_at", ""))
        except (json.JSONDecodeError, OSError):
            items = []
    if items:
        with_c = sum(1 for it in items if it.get("candidates"))
        office = [it for it in items if Path(it["path"]).suffix.lower() in DOCX_EXT | BINARY_EXT]
        sided = [it for it in office if (cfg.raw / (it["path"] + ".md")).exists()]
        sc = f"{len(sided)}/{len(office)}" if office else "—"
        tail = "（office/binary 源中有 .md 旁车的比例）" if office else "（无 office/binary 源）"
        lines.append(f"- 有候选文档 / 文档总数：{with_c}/{len(items)}")
        lines.append(f"- 旁车覆盖率：{sc}{tail}")
        lines.append(f"- 盘点基线 generated_at：{generated_at or '（缺失）'}（台账不重跑 cards，先 cards 再看台账防拿旧基线）")
        # 未认领卡：iter_cards 会滤掉 owner 待审，这里直读 staging/——漏报就是台账失明（复审 F3）
        unclaimed = []
        for q in sorted(cfg.staging.glob("*.md")):
            if q.name.startswith("_"):
                continue
            uf = fm.read_card(q)[0]
            if (uf.get("owner") or "待审") == "待审":
                unclaimed.append(uf)
        if unclaimed:
            dist: dict[str, int] = {}
            for uf in unclaimed:
                b = str(uf.get("block") or "?")
                dist[b] = dist.get(b, 0) + 1
            by_id = {str(it.get("doc_id")): it for it in items}
            cands = sum(by_id.get(str(uf.get("id")), {}).get("candidates", 0) for uf in unclaimed)
            stale = sum(1 for uf in unclaimed if str(uf.get("id")) not in by_id)
            stale_note = f"（含 {stale} 张过期卡，其候选不在本次基线，见 `knowledger cards`）" if stale else ""
            lines.append(f"- 未认领 **{len(unclaimed)}** 张 · {cands} 条候选待人审（按块："
                         + "，".join(f"{b} {n}" for b, n in sorted(dist.items())) + "）" + stale_note)
    else:
        lines.append("- raw_manifest.json 缺失或不可读 → 先 `knowledger cards`")
    lines.append("")

    # 3) 0 候选文档清单（每条定位到源文件；按 needs_ocr 区分「可修」与「extractor 盲区」——复审 F3）
    zero = [it for it in items if it.get("candidates") == 0]
    lines += [f"## 0 候选文档清单（{len(zero)} 份）", ""]
    if zero:
        for it in zero:
            mark = "" if (cfg.raw / it["path"]).exists() else "⚠ 文件已不在"
            why = (" · ⚠ 需 OCR（抽取失败，补旁车/OCR 后重跑 cards 可修）" if it.get("needs_ocr")
                   else " · 无 `###` 标题（extractor 盲区，人读后手工补）")
            lines.append(f"- `raw/{it['path']}`　{it.get('doc_id', '?')} · 块 {it.get('block', '?')}{why}{mark}")
    else:
        lines.append("（无）")
    lines.append("")

    # 4) 无主块（把「无主块」和文档分布连起来：压在无主块上的文档比例是人侧最该看到的数字——复审 F3）
    unowned = [name for name, b in cfg.blocks.items() if b.owners is None]
    lines += ["## 无主块（owners: null，关 3 拒绝所有人写入）", ""]
    lines += [f"- {name}" for name in unowned] if unowned else ["（无）"]
    if items and unowned:
        in_unowned = sum(1 for it in items if it.get("block") in unowned)
        lines.append(f"- **{in_unowned}/{len(items)}** 份文档落在无主块 → 这些内容目前无人有写权认领")
    lines.append("")

    # 5) 术语表待确认（表头以 glossary.csv 实际为准：状态列）
    rows, _aliases = load_glossary(cfg)
    pending = sum(1 for r in rows if r.get("状态") == "待确认")
    lines += ["## 术语表", "", f"- 待确认 **{pending}** 条 / 共 {len(rows)} 条（`ontology/glossary.csv`）", ""]

    # 6) 覆盖度矩阵
    lines += ["## 覆盖度矩阵"] + _matrix_section(cfg) + [""]

    # 7) 待答问题：只引用手写清单的条数与链接，不生成内容（v2 §2 诚实性 3）
    oq = cfg.ontology / "open-questions.md"
    n = 0
    if oq.exists():
        n = sum(1 for ln in oq.read_text(encoding="utf-8", errors="ignore").splitlines()
                if re.match(r"\s*(?:[-*]|\d+\.)\s+\S", ln))
    note = f"- 待答问题：**{n}** 条 → [ontology/open-questions.md](../ontology/open-questions.md)"
    if not oq.exists():
        note += "（文件尚未建，人补）"
    lines += ["## 待答问题", "", note, ""]

    cfg.build.mkdir(exist_ok=True)
    out = cfg.build / "ASSETS.md"
    out.write_text("\n".join(lines), encoding="utf-8")
    print(out)
    return 0
