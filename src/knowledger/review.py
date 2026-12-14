"""review.py — the three human-review actions, each at its smallest unit.

edges  : one edge A --rel--> B  → ok | wrong         (gate 6; build refuses unreviewed edges)
defs   : one card's ## 定义    → edit against source  (no CLI action; opens the card)
tree   : contains edges        → indented tree        (reparent = edit the edge's from)

claim  : staging card → owner + blocks/<块>/     (gate 3 table; step zero — unclaimed cards never compile)
Design rule (Palantir Proposal / HITL literature): review at the smallest independently
judgeable unit, with evidence next to the verdict. Nobody "approves an ontology".
"""
from __future__ import annotations

import json
import re
from datetime import date, datetime
from pathlib import Path

from . import fm
from .config import Config
from .ingest import iter_cards, iter_xlsx_rows


def _edges(cfg: Config) -> list[dict]:
    """All edges from blocks/ (+ reviewed staging), with card refs."""
    out = []
    for p, f, body in iter_cards(cfg, include_staging=True):
        for i, r in enumerate(f.get("relates_to", []) or []):
            if not isinstance(r, dict):
                continue
            rvw = {"verdict": r.get("review"), "by": r.get("review_by"), "note": r.get("review_note")}
            out.append({"card": f.get("id"), "path": p, "idx": i, "rel": r.get("rel"),
                        "from": r.get("from"), "to": r.get("to"), "review": rvw,
                        "block": f.get("block"), "status": f.get("status"), "type": f.get("type")})
    return out


def _definition(body: str) -> str:
    m = re.search(r"## 定义\s*\n(.*?)(?=\n## |\Z)", body, re.S)
    return m.group(1).strip() if m else "（无 ## 定义 段）"


def _by_id(cfg: Config) -> dict[str, tuple[dict, str]]:
    return {str(f.get("id")): (f, b) for _, f, b in iter_cards(cfg, include_staging=True) if f.get("id")}


def _source_lines(cfg: Config, body: str, names: list[str]) -> list[str]:
    """Lines in the source doc where any of `names` appears. List all, don't guess."""
    m = re.search(r"`(raw/[^`]+)`", body)
    if not m:
        return []
    src = cfg.root / m.group(1)
    if not src.exists() or src.suffix.lower() not in {".md", ".txt", ".html", ".csv", ".json"}:
        return []
    hits = []
    for i, line in enumerate(src.read_text(encoding="utf-8", errors="ignore").splitlines(), 1):
        if any(n and n in line for n in names):
            hits.append(f"  L{i}: {line.strip()[:160]}")
    return hits[:12]


def run(cfg: Config, what: str, block: str | None, file: str | None = None, types: list[str] | None = None) -> int:
    if types:
        unknown = [t for t in types if t not in cfg.types]
        if unknown:   # 拼错的类型名不能静默变成「待审 0 条」（复审：agent 会以为没有待办）
            print(f"✗ 未知类型: {', '.join(unknown)}（可用：{', '.join(cfg.types)}）")
            return 1
    if what == "import":
        return import_review(cfg, file)
    if what == "cards":
        from .ingest import review as _r
        return _r(cfg, block)
    if what == "edges":
        return _review_edges(cfg, block, types)
    if what == "defs":
        return _review_defs(cfg, block, types)
    return _review_tree(cfg, block)


def _review_edges(cfg: Config, block: str | None, types: list[str] | None = None) -> int:
    edges = _edges(cfg)
    if block:
        edges = [e for e in edges if e["block"] == block]
    if types:
        edges = [e for e in edges if e.get("type") in types]
    pending = [e for e in edges if e["review"].get("verdict") not in ("ok", "wrong")]
    cards = _by_id(cfg)
    print(f"边：共 {len(edges)} 条，待审 {len(pending)} 条\n")
    for e in pending:
        # 子卡 e["card"] 声明这条边；from 边 = 「我(card) 属于 from」，to 边 = 「我 指向 to」
        if e["from"]:
            left_id, right_id = e["from"], e["card"]
        else:
            left_id, right_id = e["card"], e["to"]
        a, b = cards.get(left_id), cards.get(right_id)
        fa, fb = (a[0] if a else {}), (b[0] if b else {})
        src_card = cards.get(e["card"])
        arrow = f'{left_id} --{e["rel"]}--> {right_id}'
        print(f"◆ {arrow}")
        print(f"  左: {fa.get('name', '?')} ｜ {fa.get('type', '')} ｜ {fa.get('block', '')}")
        print(f"  右: {fb.get('name', '?')} ｜ {fb.get('type', '')} ｜ {fb.get('block', '')}")
        if src_card:
            hits = _source_lines(cfg, src_card[1], [fa.get("name", ""), fb.get("name", "")])
            if hits:
                print("  源文出现处:")
                print("\n".join(hits))
        print(f"  → knowledger approve {e['card']} {e['rel']} {e['to'] or e['from']} ok|wrong --by <你> [备注]\n")
    print("审完 → `knowledger check`（关 6：非 deprecated 实例的边未经审则不过）→ `knowledger build`")
    return 0


def _review_defs(cfg: Config, block: str | None, types: list[str] | None = None) -> int:
    pending = []
    for p, f, body in iter_cards(cfg, include_staging=False):
        if block and f.get("block") != block:
            continue
        if types and f.get("type") not in types:
            continue
        d = _definition(body)
        if not d or d.startswith("（一句话") or "待确认" in d or f.get("status") == "draft":
            pending.append((p, f, d))
    print(f"定义待审：{len(pending)} 张\n")
    for p, f, d in pending:
        print(f"◆ {f.get('id')} {f.get('name')} ｜ {f.get('block')} ｜ status={f.get('status')}")
        print(f"  定义: {d[:140]}{'…' if len(d) > 140 else ''}")
        print(f"  → 编辑 {p.relative_to(cfg.root)} 的 ## 定义 段；对照 ## 来源 里的 raw/ 文件\n")
    return 0


def _review_tree(cfg: Config, block: str | None) -> int:
    """contains edges → tree. Reassigning a parent = editing the child's contains.from."""
    cards = _by_id(cfg)
    edges = _edges(cfg)   # 预计算一次：原来每个节点重读整库，719 卡实测 13.2s
    reviewed_contains = {e["card"] for e in edges
                         if e["rel"] == "contains" and e["review"].get("verdict") in ("ok", "wrong")}
    children: dict[str, list[str]] = {}
    has_parent = set()
    for e in edges:
        if e["rel"] != "contains":
            continue
        parent, child = e["from"], e["card"]   # child card declares `contains from: parent`
        if parent and child:
            children.setdefault(parent, []).append(child)
            has_parent.add(child)
    roots = [cid for cid in cards if cid not in has_parent and cards[cid][0].get("type") in cfg.types
             and (not block or cards[cid][0].get("block") == block)]
    roots.sort(key=lambda c: (cards[c][0].get("block", ""), c))

    def walk(cid: str, depth: int):
        f = cards[cid][0]
        mark = "" if cid in reviewed_contains or cid in roots else "  ⏳ contains 未经审"
        print("  " * depth + f"{f.get('name', cid)}  ({f.get('type')}, {cid}){mark}")
        for ch in sorted(children.get(cid, []), key=lambda c: cards[c][0].get("name", "")):
            walk(ch, depth + 1)

    print("层级树（contains 边）\n")
    for r in roots:
        walk(r, 0)
    print("\n换父节点 = 改子卡 relates_to 里那条 contains 的 from；改完 `knowledger approve` 这条边")
    return 0


def open_html(cfg: Config, what: str = "graph") -> int:
    import webbrowser
    if what == "review":
        from .review_html import write_review_html
        p = write_review_html(cfg)
        print(f"{p}\n  键盘流：1 升实例 / 0 跳过 / ? 待定 / j k 上下 / u 撤销；裁完「下载 decisions.json」放回 ontology/，再把「复制 Agent 指令」交给 Agent")
    else:
        p = cfg.build / "graph.html"
        if not p.exists():
            print("先 `knowledger build`")
            return 1
        print(f"{p}\n  图是看的，改是 CLI：选中节点 → 右侧「交给 Agent」→ 复制 → 贴给 WorkBuddy / 豆包")
    webbrowser.open(p.resolve().as_uri())
    return 0


def mermaid_cmd(cfg: Config) -> int:
    p = cfg.build / "graph.mmd"
    if not p.exists():
        print("先 `knowledger build`")
        return 1
    print(p.read_text(encoding="utf-8"))
    return 0


class ReviewDenied(Exception):
    """审核人不是该块 owner —— 关 6 的权限面。"""


def approve(cfg: Config, card: str, rel: str, other: str, verdict: str, note: str, by: str) -> int:
    if verdict not in ("ok", "wrong"):
        print("✗ verdict 只能是 ok 或 wrong")
        return 1
    for p, f, body in iter_cards(cfg, include_staging=True):
        if f.get("id") != card:
            continue
        # 审核权限 = 该块的写权限（和关 3 同一张表）。Agent 不能自编 by 绕过关 6。
        blk = cfg.blocks.get(f.get("block", ""))
        owners = (blk.owners if blk else None) or []
        if by not in owners:
            raise ReviewDenied(f"{by} 不是 {f.get('block')} 块的 owner，无权审边（该块 owners: {owners}）。by 必须是真人口述的 owner 名字。")
        rels = f.get("relates_to", []) or []
        hit = False
        for r in rels:
            if not isinstance(r, dict) or r.get("rel") != rel:
                continue
            if (r.get("to") or r.get("from")) == other:
                r["review"] = verdict
                r["review_by"] = by
                r["review_at"] = datetime.now().isoformat(timespec="seconds")
                if note:
                    r["review_note"] = note
                hit = True
        if not hit:
            print(f"✗ {card} 上没有边 {rel} → {other}")
            return 1
        p.write_text(fm.dump(f, body), encoding="utf-8")
        print(f"✓ {card} --{rel}--> {other}  {verdict}" + (f"  （{note}）" if note else ""))
        return 0
    print(f"✗ 找不到卡 {card}")
    return 1


# ---------- S1'：核心表导入 + 批量背书 ----------

# versions 取值约定（v2 §3 J7）：本轮落一个固定枚举写死在此；要变改这一行（未来可娜进 knowledger.yaml）。
TABLE_VERSION = "2026-11"
REQUIRED_COLS = ("功能ID", "父级ID", "层级", "功能名称")
SENTINEL_PARENTS = ("", "0")   # 父级哨兵：不建边（实测恰 15 行，全部是 '0'）


def _default_versions(cfg: Config) -> list[str]:
    """versions 取值约定（v2 §3 J7）：yaml 配了 versions_enum 用最后一个；没配沿用旧值（旧库兼容）。"""
    return [(cfg.versions_enum or [TABLE_VERSION])[-1]]


def _cur_parent(f: dict) -> str | None:
    """重导前的现状父：最后一条非 wrong 的 contains（口径同 _merge_contains 选现状边）。"""
    par = None
    for r in f.get("relates_to", []) or []:
        if isinstance(r, dict) and r.get("rel") == "contains" and r.get("review") != "wrong":
            par = str(r.get("from") or "") or None
    return par


def _row_sha8(row: dict) -> str:
    """一行 13 格的指纹。**带 `r` 前缀**：`fm._scalar` 会把全数字标量 int 化（真实表 719 行里 14 行），
    回读成 int 后与新算的 str 比不相等 → 同一张表原样重导也会剥掉这 14 条戳（复审实测）。"""
    import hashlib
    return "r" + hashlib.sha256("\x1f".join(row.values()).encode("utf-8")).hexdigest()[:8]


def _norm_sha8(v) -> str:
    """row_sha 比较前归一化：去掉可选的 `r` 前缀并转 str。
    `fm._scalar` 会把全数字标量 int 化（真实表 719 行里 14 行），而前缀是后加的——
    两侧都归一化，老格式（无前缀）与新格式（有前缀）才能对上，否则首次重导会把全部戳剥掉。"""
    s = str(v or "")
    return s[1:] if s.startswith("r") else s


def _table_definition(row: dict) -> str:
    """定义 = 功能概述 + 重点逻辑；两者皆空 → 占位并标「源表未填」。"""
    o, lg = (row.get("功能概述") or "").strip(), (row.get("重点逻辑") or "").strip()
    if not o and not lg:
        return "（源表未填）"
    return "\n\n".join(p for p in (o, f"重点逻辑：{lg}" if lg else "") if p)


def _strip_stamp(edge: dict) -> None:
    for k in ("review", "review_by", "review_at", "review_note"):
        edge.pop(k, None)


def _merge_contains(rels: list[dict], parent: str | None, row8: str, owner: str, now: str,
                     prev_row8: str | None = None) -> int:
    """合并 contains 边，返回重导后仍待审的边数。
    规则（v2 §4 S1'）：非 contains 边不动；现状边 = 最后一条非 wrong 的 contains；
    父不变且**卡上记录的 row_sha == 当前行 sha** → 保留戳，否则剥戳回到待审；
    父节点变化照 move 的做法：旧边标 wrong，新边待审。哨兵父不建边。
    有效性看卡上的 row_sha，不看 note 形状——否则人工逐条审的戳（非 batch 形状）会在重导时被误剥。"""
    contains = [r for r in rels if r.get("rel") == "contains"]
    cur = None
    for r in contains:
        if r.get("review") != "wrong":
            cur = r   # 取最后一条非 wrong 的当现状
    for r in contains:
        if r is not cur and r.get("review") != "wrong":   # 重复的现状边（异常态）：归并掉
            r["review"], r["review_by"], r["review_at"], r["review_note"] = "wrong", owner, now, "import-table 重导：一张卡只保留一条有效 contains"
    if cur is None:
        # 人已判 wrong 且表里父节点没变 → 不再追加待审边；否则「重导 + --all」会把人否定的边翻回 ok
        if parent and any(r.get("review") == "wrong" and str(r.get("from") or "") == parent for r in contains):
            return 0
        if parent:
            rels.append({"rel": "contains", "from": parent})
            return 1
        return 0
    old_from = str(cur.get("from") or "")
    if old_from == parent:
        if cur.get("review") in ("ok", "wrong") and prev_row8 and _norm_sha8(prev_row8) == _norm_sha8(row8):
            return 0   # 戳仍有效：父没变且该行内容没变（口径 = 卡上的 row_sha，与 note 形状无关）
        _strip_stamp(cur)
        return 1
    cur["review"], cur["review_by"], cur["review_at"] = "wrong", owner, now
    cur["review_note"] = f"import-table 重导：父节点 {old_from or '（无）'} → {parent or '（根）'}"
    if parent:
        rels.append({"rel": "contains", "from": parent})
        return 1
    return 0


def _realign_removed(cfg: Config, block: str, prev_scan: dict, new_cids: set[str], now: str,
                     reparented_ids: list[str] | None = None) -> int:
    """S3' 核心变更波及：不在新表的核心卡 → status deprecated（不删文件，保留人写的定义与边）。
    指向 removed ∪ reparented 卡的 ok 边 → ontology/realign.md（重跑覆盖；0 条且无旧文件则不写）。
    返回新标 deprecated 张数。"""
    removed = sorted(cid for cid, (_, f) in prev_scan.items()
                     if cid not in new_cids and f.get("type") in ("BigFeature", "SubFeature")
                     and f.get("block") == block and f.get("row_sha"))   # 只动表导入过的卡：手工核心卡（无 row_sha）不归表管，重导不得误标废弃
    n_new = 0
    for cid in removed:
        p = prev_scan[cid][0]
        f2, body2 = fm.read_card(p)
        if f2.get("status") in ("deprecated", "已废弃"):
            continue
        f2["status"] = "deprecated"
        p.write_text(fm.dump(f2, body2), encoding="utf-8")
        n_new += 1
    realign_p = cfg.ontology / "realign.md"
    watch = set(removed) | set(reparented_ids or [])   # 规格：removed ∪ reparented
    rows: list[str] = []
    for _, f2, _ in iter_cards(cfg, include_staging=False):
        for r in f2.get("relates_to", []) or []:
            if not isinstance(r, dict) or r.get("review") != "ok" or str(r.get("to") or "") not in watch:
                continue
            old_name = str(prev_scan[str(r["to"])][1].get("name") or "") if str(r["to"]) in prev_scan else ""
            why = "已 deprecated" if str(r["to"]) in removed else "已换父（归属层级变了）"
            rows.append(f"- `{f2.get('id')}` 「{f2.get('name')}」 --{r.get('rel')}--> `{r['to']}` 「{old_name}」（{why}）"
                        f" ｜ 建议：改挂（align --apply {f2.get('id')} --to <新核心id> --by <owner>）或确认仍成立")
    if rows or realign_p.exists():
        realign_p.parent.mkdir(exist_ok=True)
        realign_p.write_text("\n".join([
            f"# 重对齐清单 · {cfg.name}", "",
            f"> 生成 {now} · 以下 ok 边指向本次导入后 removed（已 deprecated）或 reparented（换父）的核心卡，",
            "> 悬空由关拦下不算缺失，但「已背书」的边需逐条改挂或确认仍成立。重跑 import-table 覆盖本文件。", "",
            *(rows or ["（无：没有 ok 边指向 removed / reparented 卡）"]), ""]), encoding="utf-8")
    if not rows and realign_p.exists():
        print("  removed 0 张：旧 realign 清单已清")
    return n_new


def import_table(cfg: Config, xlsx: str, block: str, owner: str, refresh_definitions: bool = False) -> int:
    """S1'：核心表 xlsx 每行 → 一张核心卡（id=F-<功能ID>，status=active，层级 1–2 BigFeature / 3–4 SubFeature）。
    合并写：重导保留 owner / status / versions / 非 contains 边 / 仍有效的 review 戳；定义一律不碰，除非 --refresh-definitions。"""
    import zipfile
    if block not in cfg.blocks:
        print(f"✗ 未定义的块: {block}（可用：{', '.join(cfg.blocks)}）")
        return 1
    if owner not in (cfg.blocks[block].owners or []):
        print(f"✗ 关3 {owner} 无 {block} 块写权（owners: {cfg.blocks[block].owners}）")
        return 1
    for t in ("BigFeature", "SubFeature"):
        spec = cfg.types.get(t)
        if spec is None or spec.block != block:
            print(f"✗ 类型 {t} 未在 knowledger.yaml 定义或不在 {block} 块——import-table 需要这两个 core 类型")
            return 1
    try:
        rows = iter_xlsx_rows(Path(xlsx))
    except (ValueError, KeyError, OSError, zipfile.BadZipFile) as e:
        print(f"✗ 读不了表 {xlsx}: {e}")
        return 1
    if rows:
        missing = [c for c in REQUIRED_COLS if c not in rows[0]]
        if missing:   # 单一来源单一格式：缺列就报错退出，不做 --map 映射（v2 §4 S1'）
            print(f"✗ 缺必填列: {'、'.join(missing)}（表头只有：{'、'.join(rows[0])}）")
            return 1
    # 校验先行：任何一行不合法就不写任何卡（写一半的表比不写更糟）
    errs: list[str] = []
    ids: dict[str, dict] = {}   # 功能ID → 行
    for no, row in enumerate(rows, 2):   # 表头是第 1 行
        fid = (row.get("功能ID") or "").strip()
        if not fid:
            errs.append(f"第{no}行 功能ID 为空")
            continue
        if fid in ids:
            errs.append(f"第{no}行 功能ID 重复: {fid}")
        ids[fid] = row
        if not (row.get("功能名称") or "").strip():
            errs.append(f"第{no}行（{fid}）功能名称为空")
        try:
            lvl = int(str(row.get("层级") or "").strip())
            if lvl not in (1, 2, 3, 4):
                raise ValueError
        except ValueError:
            errs.append(f"第{no}行（{fid}）层级不是 1–4 的整数: {row.get('层级')!r}")
    for fid, row in ids.items():
        pid = (row.get("父级ID") or "").strip()
        if pid not in SENTINEL_PARENTS and pid not in ids:
            errs.append(f"行 {fid} 父级ID {pid} 在表里不存在（悬空父）")
    if errs:
        for e in errs[:20]:
            print(f"✗ {e}")
        print(f"✗ 表校验失败：{len(errs)} 个问题，未写任何卡")
        return 1
    if not ids:
        print("✗ 表里没有数据行")
        return 1

    sources = [{"doc": Path(xlsx).name, "version": TABLE_VERSION}]
    now = datetime.now().isoformat(timespec="seconds")
    # 重导前的快照：id → (路径, frontmatter)。换父/removed/根行提示都从这里比对（S3'，不建行级 manifest）
    prev_scan = {str(f.get("id")): (p, f) for p, f, _ in iter_cards(cfg, include_staging=False) if f.get("id")}
    existing = {cid: p for cid, (p, _) in prev_scan.items()}
    old_parent = {cid: _cur_parent(f) for cid, (_, f) in prev_scan.items()}
    made = merged = pending = reparented = stale_root = 0
    reparented_ids: list[str] = []
    for fid, row in ids.items():
        cid = f"F-{fid}"
        t = "BigFeature" if int(str(row.get("层级")).strip()) <= 2 else "SubFeature"
        row8 = _row_sha8(row)
        pid = (row.get("父级ID") or "").strip()
        parent = None if pid in SENTINEL_PARENTS else f"F-{pid}"
        old = existing.get(cid)
        if old:
            prev, body = fm.read_card(old)
            merged += 1
        else:
            prev, body = {}, ""
            made += 1
        rels = [r for r in (prev.get("relates_to") or []) if isinstance(r, dict)]
        # 换父：重导前的现状父 ≠ 本行的父（含变根与根→子，双向都算；None = 旧根）。旧边 wrong / 新边待审由 _merge_contains 处理
        if old and old_parent.get(cid) != parent:
            reparented += 1
            reparented_ids.append(cid)   # 指向它的 ok 边也要进 realign（规格：removed ∪ reparented）
        pending += _merge_contains(rels, parent, row8, owner, now, prev.get("row_sha"))
        f = {
            "id": cid, "type": t, "name": (row.get("功能名称") or "").strip(),
            "owner": prev.get("owner") or owner,   # 保留 owner（合并写）；新卡用 --owner
            "block": block, "status": prev.get("status") or "active",   # 保留 status：deprecated 卡重导不得复活
            "valid_from": prev.get("valid_from") or date.today().isoformat(),
            "version": TABLE_VERSION, "versions": prev.get("versions") or _default_versions(cfg),
            "sources": sources, "row_sha": row8,
            "relates_to": rels,
        }
        if refresh_definitions or not body:
            body = f"## 定义\n{_table_definition(row)}\n\n## 待验证 / 争议\n无\n"
        elif "## 定义" not in body:
            body = body.rstrip() + f"\n\n## 定义\n{_table_definition(row)}\n"
        dst = cfg.blocks_dir / block / t.lower() / f"{cid}.md"
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_text(fm.dump(f, body), encoding="utf-8")
        if old and old.resolve() != dst.resolve():
            old.unlink()   # 类型变了（层级 2↔3 跨界）或手挪过目录：按 claim 的做法归位，不留双份
        print(f"{'+' if not old else '·'} {cid} {f['name']} [{t}] ← {parent or '（根）'}{'' if not old else '（合并）'}")
        # 根行改内容对关 6 不可见（复核 #6）：没有 contains 边可剥戳，重导不会产生任何待审信号——只能在这里说出来
        if old and _norm_sha8(prev.get("row_sha")) != _norm_sha8(row8) \
                and not any(r.get("rel") == "contains" for r in rels):
            stale_root += 1
    n_dep_new = _realign_removed(cfg, block, prev_scan, {f"F-{fid}" for fid in ids}, now, reparented_ids)
    print(f"\nimport-table：新增 {made} · 合并 {merged} · 待审边 {pending} → blocks/{block}/")
    if reparented:
        print(f"⚠ {reparented} 张卡换父 → 待重对齐（旧边 wrong / 新边待审）")
    if n_dep_new:
        print(f"⚠ {n_dep_new} 张核心卡不在新表 → status deprecated（保留文件与边；指向它们的 ok 边 → ontology/realign.md）")
    if stale_root:
        print(f"⚠ {stale_root} 张卡 row_sha 变了但无 contains 边（根行）→ 定义可能过期，核对后 --refresh-definitions")
    if pending:
        print(f"下一步：knowledger approve --block {block} --all --by {owner} --xlsx {xlsx}")
    else:
        print("下一步：knowledger check → knowledger build")
    return 0


def approve_all(cfg: Config, block: str, by: str, xlsx: str, exported: str | None, extra: str = "",
                rel: str = "contains") -> int:
    """S1' 批量背书：把**本块**指定关系（默认 contains）的待审边签成 ok（--all 只作用于本块，不越界）。
    每条边照常落 review: ok / review_by / review_at / review_note（门禁代码零改动），
    note 自动写证据指针 batch:<源表 sha8>:<该卡 row_sha>:<导出日期>。
    默认只签 contains：S2' 的对齐边（covers / about / applies_to）必须人逐条审，不能被 --all 顺带签掉。"""
    import hashlib
    if block not in cfg.blocks:
        print(f"✗ 未定义的块: {block}（可用：{', '.join(cfg.blocks)}）")
        return 1
    if rel not in cfg.relations:
        print(f"✗ 未知关系: {rel}（可用：{', '.join(cfg.relations)}）")
        return 1
    if by not in (cfg.blocks[block].owners or []):
        raise ReviewDenied(f"{by} 不是 {block} 块的 owner，无权批量背书（该块 owners: {cfg.blocks[block].owners}）。by 必须是真人口述的 owner 名字。")
    xp = Path(xlsx)
    if not xp.exists():
        print(f"✗ 源表不存在: {xp}")
        return 1
    src8 = hashlib.sha256(xp.read_bytes()).hexdigest()[:8]
    m = re.search(r"(20\d{2})-?(\d{2})-?(\d{2})", xp.name)
    if exported:
        exp = exported
    elif m:
        exp = "-".join(m.groups())
    else:
        print("✗ 导出日期认不出：用 --exported 传入，或让文件名带上 20261124 形式的日期")
        return 1
    ok = 0
    skipped = 0   # 没有 row_sha 的手写卡：签了会写出 batch:<sha8>:-:<日期> 这种伪证据指针
    for p, f, body in iter_cards(cfg, include_staging=True):
        if f.get("block") != block:
            continue
        if not f.get("row_sha"):
            skipped += 1
            continue
        stamp = f"batch:{src8}:{f.get('row_sha')}:{exp}"
        note = stamp + (f" {extra}" if extra else "")
        changed = False
        for r in f.get("relates_to", []) or []:
            if not isinstance(r, dict) or r.get("review") in ("ok", "wrong") or r.get("rel") != rel:
                continue   # 已审过的边不重签；非目标关系的边不碰（对齐边要人逐条审）
            r["review"], r["review_by"] = "ok", by
            r["review_at"] = datetime.now().isoformat(timespec="seconds")
            r["review_note"] = note
            changed = True
            ok += 1
            print(f"✓ {f.get('id')} --{r.get('rel')}--> {r.get('to') or r.get('from')}  ok  （{stamp}）")
        if changed:
            p.write_text(fm.dump(f, body), encoding="utf-8")
    print(f"\n批量背书 [{block} · {rel}]：{ok} 条 → ok（by {by}，源表 sha8 {src8}，导出 {exp}）")
    if skipped:
        print(f"  跳过 {skipped} 张没有 row_sha 的卡（非导入卡，逐条 approve）")
    if ok:
        print("下一步：knowledger check → knowledger build")
    return 0


# ---------- claim ----------
def claim(cfg: Config, card: str, block: str | None, owner: str | None, by: str) -> int:
    """认领一张 staging 卡：写 owner（可纠正 block），文件归位 blocks/<块>/。status 保持 draft。
    权限与关 3 / approve 同一张表：by 必须是目标块的 owner。没人认的卡进不了编译产物。"""
    if not cfg.staging.exists():
        print("staging/ 为空，先 `knowledger cards`")
        return 1
    for p in sorted(cfg.staging.glob("*.md")):
        f, body = fm.read_card(p)
        if f.get("id") != card:
            continue
        blk = block or f.get("block", "")
        if blk not in cfg.blocks:
            print(f"✗ 未定义的块: {blk}（可用：{', '.join(cfg.blocks)}）")
            return 1
        owners = cfg.blocks[blk].owners or []
        if not owners:
            print(f"✗ {blk} 块还没有 owners（knowledger.yaml 里是 null）——先定责任人再认领")
            return 1
        if by not in owners:
            raise ReviewDenied(f"{by} 不是 {blk} 块的 owner，无权认领（该块 owners: {owners}）。by 必须是真人口述的 owner 名字。")
        owner = owner or by
        if owner not in owners:
            print(f"✗ owner {owner} 不在 {blk} 块的 owners 里: {owners}")
            return 1
        f["owner"], f["block"] = owner, blk
        dst = cfg.blocks_dir / blk / str(f.get("type") or "doc").lower() / f"{card}.md"
        if dst.exists():
            print(f"✗ 已存在: {dst.relative_to(cfg.root)}")
            return 1
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_text(fm.dump(f, body), encoding="utf-8")
        p.unlink()
        print(f"✓ {card} 认领：owner {owner} @ {blk} → {dst.relative_to(cfg.root)}（status 仍为 draft）")
        print(f"  下一步：核对定义与关系 → knowledger activate {card} --by {owner} → knowledger check → knowledger build → knowledger verify")
        return 0
    print(f"✗ staging/ 里找不到卡 {card}")
    return 1


def activate(cfg: Config, card: str, by: str) -> int:
    """把卡 status 从 draft 置为 active（v2 §2 信任边界 1：外围卡的显式背书路径）。
    权限与 approve / claim 同一张表：by 必须是该块 owner。只允许 draft → active。"""
    for p, f, body in iter_cards(cfg, include_staging=True):
        if f.get("id") != card:
            continue
        blk = cfg.blocks.get(f.get("block", ""))
        owners = (blk.owners if blk else None) or []
        if by not in owners:
            raise ReviewDenied(f"{by} 不是 {f.get('block')} 块的 owner，无权置 active（该块 owners: {owners}）。by 必须是真人口述的 owner 名字。")
        if f.get("status") != "draft":
            print(f"✗ {card} status 是 {f.get('status')}，activate 只允许 draft → active")
            return 1
        # 外围卡（align.ALIGN_REL 里的类型）必须有指向**核心卡**的 ok 边才算「已对齐 + 已背书」——
        # 实测踩过：批量 activate 把 11 张无对齐边的卡也激活了；指向非核心/废弃目标的 ok 边同样不算对齐。
        from .align import ALIGN_REL, CoreIndex   # align 依赖 review，只能延迟 import
        core_ids = set(CoreIndex(cfg).by_id)
        if f.get("type") in ALIGN_REL and not any(
                isinstance(r, dict) and r.get("review") == "ok" and str(r.get("to") or "") in core_ids
                for r in f.get("relates_to", []) or []):
            print(f"✗ {card} 是外围卡但没有指向核心卡的 ok 边（未对齐）→ 先 `knowledger align --apply` + `approve`，再 activate")
            return 1
        f["status"] = "active"
        p.write_text(fm.dump(f, body), encoding="utf-8")
        pending = [r for r in f.get("relates_to", []) or []
                   if isinstance(r, dict) and r.get("review") not in ("ok", "wrong")]
        print(f"✓ {card} → active")
        if pending:
            print(f"  下一步：该卡还有 {len(pending)} 条未审边 → 先 `knowledger approve` 或 `knowledger check`")
        else:
            print("  下一步：`knowledger check` → `knowledger build`")
        return 0
    print(f"✗ 找不到卡 {card}")
    return 1


def import_review(cfg: Config, file: str | None) -> int:
    """逐条比较导出基线，整批校验后原子合并。旧版无库标识，仅允许显式指定。"""
    import fcntl
    import os
    import tempfile
    from .review_html import review_payload

    dst = cfg.ontology / "review-decisions.json"
    counts = {"promote": 0, "skip": 0, "pending": 0}

    def read(path):
        doc = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(doc, dict) or doc.get("version", 1) not in (1, 2):
            raise ValueError(f"{path.name} 版本无法识别")
        slots = doc.get("decisions")
        if not isinstance(slots, dict):
            raise ValueError(f"{path.name} 缺 decisions 字段")
        for card, slot in slots.items():
            if not isinstance(slot, dict):
                raise ValueError(f"{card} 裁决格式错误")
            for n, x in slot.items():
                if not isinstance(x, dict) or x.get("verdict") not in tuple(counts):
                    raise ValueError(f"{card} #{n} 裁决无效")
        return doc

    def merge():
        if file:
            cand = Path(file).expanduser()
        else:
            cand = max((Path.home() / "Downloads").glob("review-decisions*.json"),
                       key=lambda p: p.stat().st_mtime, default=None)
            if not cand:
                raise ValueError("Downloads 里没有 review-decisions*.json，请先在审核页下载")
        incoming = read(cand)
        legacy = incoming.get("version", 1) == 1
        if legacy and not file:
            raise ValueError("旧版无法识别所属知识库，请确认来源后用 --file 显式指定")
        current = read(dst) if dst.exists() else {"decisions": {}}
        data = review_payload(cfg)
        if not legacy and incoming.get("library") != data["library"]:
            raise ValueError("裁决来自其他知识库，请在本库重新导出")
        candidates = {(c["id"], str(q["n"])): q for c in data["cards"] for q in c["candidates"]}
        for card, slot in incoming["decisions"].items():
            target = current["decisions"].setdefault(card, {})
            for n, record in slot.items():
                q = candidates.get((card, n))
                label = f"{card} #{n}"
                x = record.copy()
                base = x.pop("base", None)
                if not legacy:
                    if not q or x.get("fingerprint") != q["fingerprint"] or x.get("text") != q["text"]:
                        raise ValueError(f"{label} 候选已变化或不存在，请重新审核")
                    if not isinstance(x.get("by"), str) or not x["by"].strip() or not x.get("at"):
                        raise ValueError(f"{label} 缺审核人或审核时间")
                elif q and x.get("text") and x["text"] != q["text"]:
                    raise ValueError(f"{label} 旧版候选已变化，请重新审核")
                if target.get(n) == x:
                    continue  # 重复导入同一条，无需重写
                if (legacy and n in target) or (not legacy and base != q["base"]):
                    raise ValueError(f"{label} 裁决冲突，请重新打开审核页核对")
                if n in target:
                    current.setdefault("history", []).append({"card": card, "n": n, "record": target[n]})
                target[n] = x
                counts[x["verdict"]] += 1
        if legacy:
            print("⚠ 旧版裁决无法验证所属库；缺少匹配正文的记录只保留，不计入页面已裁")
        if not sum(counts.values()):
            return
        current.update(version=2, library=data["library"])
        with tempfile.NamedTemporaryFile(mode="w", dir=dst.parent, encoding="utf-8", delete=False) as tmp:
            tmp_path = Path(tmp.name)
        try:
            tmp_path.write_text(json.dumps(current, ensure_ascii=False, indent=1), encoding="utf-8")
            tmp_path.replace(dst)
        finally:
            tmp_path.unlink(missing_ok=True)

    try:
        dst.parent.mkdir(exist_ok=True)
        fd = os.open(dst.parent, os.O_RDONLY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            merge()
        finally:
            os.close(fd)
    except (OSError, ValueError) as exc:
        print(f"✗ 未导入，原记录不变：{exc}")
        return 1
    print(f"✓ 合并 {sum(counts.values())} 条 → {dst.relative_to(cfg.root)}")
    print(f"  升实例 {counts['promote']} · 跳过 {counts['skip']} · 待定 {counts['pending']}")
    print("  下一步：重新打开审核页核对，再让 Agent 按升实例清单建卡")
    return 0
