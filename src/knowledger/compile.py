"""compile.py — extract / check (three gates) / recall / drift.

Ported from personal-growth/scripts/ontology.py. Source there was SQL in code;
here it's reviewed cards. Same three moves: extract with fingerprints and anchors,
check format / drift / traceability, recall materials (advisory, never rules).
"""
from __future__ import annotations

import hashlib
import json
import re
import shutil
from datetime import datetime
from pathlib import Path

from . import fm
from .config import Config
from .core import GateError, check_instance, load_glossary
from .ingest import iter_cards, parse_candidates, source_of


def _read_json(p: Path, root: Path) -> dict:
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as e:
        raise GateError(f"{p.relative_to(root)} 读不了: {e}") from e


# ---------- terms ----------
def bigrams(s: str) -> set[str]:
    s = re.sub(r"\s+", "", s)
    out: set[str] = set()
    for run in re.findall(r"[\u4e00-\u9fa5]+", s):
        out.update(run[i:i + 2] for i in range(len(run) - 1))
        if len(run) == 1:
            out.add(run)
    out.update(re.findall(r"[A-Za-z0-9_]+", s.lower()))
    return out


def terms(s: str) -> set[str]:
    return bigrams(s) | set(re.findall(r"[\u4e00-\u9fa5]{2,6}", s))


# ---------- extract ----------
def _opt(key: str, val) -> dict:
    """有值才带进产物（老卡没标 versions 就不写这个 key，不污染老产物）。"""
    return {key: val} if val else {}


def extract(cfg: Config) -> dict:
    grow, aliases = load_glossary(cfg)
    entities, edges = [], []
    n_dep = 0   # deprecated 张数：extract 把它们剔出实体集，快照的「排除 N 张」从这里拿数
    for p, f, body in iter_cards(cfg, include_staging=True):
        if f.get("status") in ("deprecated", "已废弃"):
            n_dep += 1
            continue
        src_rel, src_path = source_of(body, cfg)
        cands = parse_candidates(body) if f.get("type") == "Doc" else []
        m_def = re.search(r"## 定义\s*\n(.*?)(?=\n## |\Z)", body, re.S)
        definition = m_def.group(1).strip() if m_def else ""
        if definition in ("（源表未填）", "（一句话说清）"):   # 占位不足以为据：不入词空间，否则 q=源表 一次召 404 张（复审）
            definition = ""
        entities.append({
            "id": f.get("id"), "type": f.get("type"), "name": f.get("name"), "owner": f.get("owner"),
            "block": f.get("block"), "status": f.get("status"), "sources": f.get("sources", []),
            **_opt("valid_from", f.get("valid_from")),
            **_opt("versions", [str(v) for v in f["versions"]] if f.get("versions") else None),
            **_opt("definition", definition or None),
            **_opt("source_review", f["source_reviews"][-1] if f.get("source_reviews") else None),
            "evidence": {"file": str(p.relative_to(cfg.root)), "symbol": f"{f.get('type')}:{f.get('id')}",
                         "src": src_rel,
                         "src_sha": hashlib.sha256(src_path.read_bytes()).hexdigest()[:12] if src_path else None},
            "candidates": cands,
            "glossary_hits": sorted({a for a in aliases if a in (f.get("name") or "")}),
        })
        for r in f.get("relates_to", []) or []:
            if not isinstance(r, dict) or r.get("rel") not in cfg.relations:
                continue
            rvw = {"verdict": r.get("review"), "by": r.get("review_by"), "at": r.get("review_at"), "note": r.get("review_note")}
            if rvw["verdict"] == "wrong":
                continue  # 人审判错的边不进产物
            other = r.get("from") or r.get("to")
            if other:
                edges.append({"rel": r["rel"], "from": f.get("id"), "other": other,
                              "direction": "in" if r.get("from") else "out",
                              "review": rvw,
                              "evidence": {"file": str(p.relative_to(cfg.root)), "symbol": f"{f.get('id')}#{r['rel']}"},
                              # 同时写了 from 和 to 的边：把另一端也带上，否则悬空关校不到它（复审 F7）
                              **({"to": r["to"]} if r.get("from") and r.get("to") else {})})
    rewrite: dict[str, str] = {}
    for r in grow:
        std = r["标准术语"]
        rewrite[std] = std
        for a in re.split(r"[;；,，/]", r.get("别名", "")):
            if a.strip():
                rewrite[a.strip()] = std
    return {
        "meta": {"name": cfg.name, "generated_at": datetime.now().isoformat(timespec="seconds"),
                 "method": "extract/check/recall, ported from personal-growth ontology.py",
                 "cards": len(entities), "edges": len(edges), "rewrite_terms": len(rewrite),
                 "deprecated": n_dep},
        "entities": entities, "edges": edges, "glossary": grow, "rewrite": rewrite,
        "types": {n: {"block": t.block} for n, t in cfg.types.items()},
        "relations": cfg.relations,
    }


# ---------- check ----------
def _deprecated_ids(cfg: Config) -> set[str]:
    """直读 blocks/ 与 staging/ 的 deprecated 卡 id。不走 iter_cards：它滤掉 owner 待审 的 staging 卡，
    「无主且已废弃」会漏 → 指向它的边被误报 [悬空] 拦 build（复审 F1）。跳过 _ 开头（非卡文件）。"""
    out: set[str] = set()
    for base in (cfg.blocks_dir, cfg.staging):
        if not base.exists():
            continue
        for p in base.rglob("*.md"):
            if p.name.startswith("_"):
                continue
            f = fm.read_card(p)[0]
            if f.get("status") in ("deprecated", "已废弃"):
                out.add(str(f.get("id")))
    return out


def _edge_ends(ed: dict) -> tuple:
    """from 卡 + other 端 + to 端（同时写了 from 和 to 的边另一端也要校验，复审 F7）。"""
    return (ed["from"], ed["other"], ed.get("to"))


def check(onto: dict, cfg: Config, fresh: dict | None = None) -> list[str]:
    problems: list[str] = []
    seen: set[str] = set()
    for e in onto["entities"]:
        for k in ("id", "type", "name", "owner", "block", "status"):
            if not str(e.get(k, "")).strip():
                problems.append(f"[格式] {e.get('id')} 缺字段 {k}")
        if e["id"] in seen:
            problems.append(f"[格式] 重复 id {e['id']}")
        seen.add(e["id"])
        if not e["evidence"].get("symbol"):
            problems.append(f"[格式] {e['id']} 缺锚点")
        if e["type"] not in cfg.types:
            problems.append(f"[格式] {e['id']} type 非法: {e['type']}")
        if not e.get("sources"):
            problems.append(f"[格式] {e['id']} sources 为空")
    for ed in onto["edges"]:
        if ed["rel"] not in cfg.relations:
            problems.append(f"[格式] 边 {ed['evidence']['symbol']} 关系非法 {ed['rel']}")
    # 悬空边关：任一端不在实体集合 → 报错；但指向 deprecated 卡的边不报（那是「待重对齐」不是缺失，v2 §4 S0'）
    live = {str(e["id"]) for e in onto["entities"]}
    dead = _deprecated_ids(cfg)
    for ed in onto["edges"]:
        for end in _edge_ends(ed):
            if end and str(end) not in live and str(end) not in dead:
                problems.append(f"[悬空] 边 {ed['evidence']['symbol']} 端点 {end} 不存在")
    # 指向已废弃的边：不阻断 rc，但必须可见（边仍在 ontology.json 里且指向非实体，S3' realign 要从这里接手）
    dep = [ed for ed in onto["edges"] if any(str(x) in dead and str(x) not in live for x in _edge_ends(ed) if x)]
    if dep:
        print(f"  [指向已废弃] {len(dep)} 条 → 待重对齐")
        for ed in dep[:5]:
            print(f"    {ed['evidence']['symbol']} → {ed.get('to') or ed['other']}")
    if not onto["entities"]:
        problems.append("[格式] 一张卡都没编进去")
    if not onto["rewrite"]:
        problems.append("[格式] rewrite 表为空 —— glossary.csv 坏了")

    if fresh is not None:
        fmap = {e["id"]: e["evidence"].get("src_sha") for e in fresh["entities"]}
        for e in onto["entities"]:
            if e["id"] not in fmap:
                problems.append(f"[指纹] {e['id']} 在源里已找不到")
                continue
            old_sha, got = e["evidence"].get("src_sha"), fmap[e["id"]]
            if old_sha is None and got is None:
                continue  # hand-written instance without a raw source: gates 1 & 3 only
            if got is None:
                problems.append(f"[指纹] {e['id']} 的源文档已消失")
            elif old_sha != got:
                problems.append(f"[指纹] {e['id']} 源漂移 {old_sha} → {got}")

    for e in onto["entities"]:
        ev = e["evidence"]
        if not (cfg.root / ev["file"]).exists():
            problems.append(f"[回溯] {e['id']} 卡文件不存在: {ev['file']}")
        if ev.get("src") and not (cfg.root / ev["src"]).exists():
            problems.append(f"[回溯] {e['id']} 源文档不存在: {ev['src']}")
    return problems


# ---------- recall ----------
def contains_path(onto: dict, card_id: str) -> str:
    """卡 → 根的层级路径：沿 contains 边向上走，倒序用 " / " 连（根在前、自己在后）。
    放 compile 不 import align（避免循环依赖）；口径与 align.CoreIndex.path 一致。"""
    by_id = {str(e["id"]): e for e in onto["entities"]}
    cid = str(card_id)
    parent: dict[str, str] = {}
    for ed in onto["edges"]:
        if ed["rel"] == "contains" and ed["direction"] == "in":
            parent[str(ed["from"])] = str(ed["other"])
    own = str(by_id.get(cid, {}).get("name", ""))
    chain, seen, cur = [], {cid}, parent.get(cid)
    while cur and cur in by_id and cur not in seen:
        seen.add(cur)
        chain.append(str(by_id[cur].get("name", "")))
        cur = parent.get(cur)
    if cur and cur in seen:
        chain = []   # 走进了环（move 造环，复审 Q5）：链条不成立，只回自己
    chain = [a for a in dict.fromkeys(chain) if a != own]   # 父子同名在真实表存在（复审实测），去掉退化段
    return " / ".join([*reversed(chain), own])


def recall(onto: dict, query: str, limit: int = 8, version: str | None = None,
           card_id: str | None = None) -> dict:
    """version 给了就只回「标了且含该版本」的卡；没标 versions 的卡照常回（没标 ≠ 不适用）。
    card_id 给了就精确反查该卡（跳过打分；找不到则 hits 空、note 明示），与 query 二选一（CLI 强制）。
    打分 = 名分 ×3 + 定义分，两块分别求交再加权——定义不拼进 blob：实测拼接会让同名卡被定义 bigram 挤掉 top-1（复审 Q5）。"""
    q = query
    for alias in sorted(onto["rewrite"], key=len, reverse=True):
        if alias in q:
            q = q.replace(alias, onto["rewrite"][alias])
    qt = terms(q)
    pinned = next((e for e in onto["entities"] if str(e["id"]) == str(card_id)), None) if card_id else None
    if card_id and pinned is None:
        return {"query": query, "rewritten": q if q != query else None, **_opt("version", version),
                "note": f"card_id {card_id} 不在实体集（不存在或已 deprecated）。",
                "hits": [], "edges": []}
    if pinned is not None:
        hits = [pinned]
    else:
        scored = []
        for e in onto["entities"]:
            if e["status"] in ("deprecated", "已废弃"):
                continue
            if version and e.get("versions") and version not in e["versions"]:
                continue
            # 分隔符用非空白（「｜」）：bigrams() 先去空白再滑窗，空格拼接会让「智远BI BigFeature」粘成
            # bibigfeature，拉丁/数字结尾的名字（实例 4 张）永远召不回（复审）
            name_blob = "｜".join([e["name"] or "", e["type"] or "", " ".join(e["glossary_hits"]),
                                  " ".join(c["title"] for c in e["candidates"])])
            nt = qt & terms(name_blob)
            # 定义只补名字没接住的查询词，不与名字竞争排序。为什么不用纯加法（名分×3 + 定义分）：
            # 同名卡名分打平时，任何正的定义分都会被其中一张的真定义挤翻 id 平局——实例实测
            # 「系统设置」top-1 由 F-127 翻成 F-484（其定义含「系统配置」等查询 bigram），硬验收 6/6 不变被破
            dt = (qt & terms(e.get("definition") or "")) - nt
            s = 3 * len(nt) + len(dt)
            if s:
                scored.append((s, e["id"], e))
        scored.sort(key=lambda x: (-x[0], x[1]))
        hits = [e for _, _, e in scored[:limit]]
    ids = {e["id"] for e in hits}
    nbrs = [ed for ed in onto["edges"] if ed["from"] in ids or ed["other"] in ids]
    return {
        "query": query, "rewritten": q if q != query else None, **_opt("version", version),
        "note": "以下是材料（advisory），不是硬规则；用不用怎么用交给模型判断。",
        "hits": [{"id": e["id"], "type": e["type"], "name": e["name"], "owner": e["owner"], "block": e["block"],
                  "status": e["status"],   # agent 要分得清 draft（未背书）与 active（复审）
                  "src": e["evidence"]["src"], "candidates": [c["title"] for c in e["candidates"][:12]],
                  "path": contains_path(onto, e["id"]),
                  **_opt("definition", (e.get("definition") or "")[:200] or None),
                  **_opt("versions", e.get("versions"))} for e in hits],
        "edges": nbrs,
    }


# ---------- snapshot ----------
def _drop_snapshot(cfg: Config) -> None:
    """门禁不过 → 删旧快照（索引 + 分片）：否则 agent 会拿上一关的快照当现状（复审 Q5 ②）。"""
    (cfg.build / "SNAPSHOT.md").unlink(missing_ok=True)
    shutil.rmtree(cfg.build / "snapshot", ignore_errors=True)


def _drop_banner_snapshot(cfg: Config) -> None:
    """门禁不过 → 横幅 ④ 同步为「未编译」：graph.json 里 baking 的快照数字随旧快照一起作废。"""
    p = cfg.build / "graph.json"
    g = json.loads(p.read_text(encoding="utf-8"))
    st = g.get("stations")
    if st:
        st["stations"][3]["big"] = "未编译"
        st["stations"][3]["sub"] = f"待认领 {len(g['unclaimed'])}" if g["unclaimed"] else "—"
        if st.get("you") != 2:
            st["you"] = 3
        p.write_text(json.dumps(g, ensure_ascii=False, indent=1), encoding="utf-8")


def _snap_card_lines(e: dict, depth: int, ok_edges: dict[str, list[dict]], by_name: dict[str, str],
                     exclude_ids: set[str] | None = None) -> list[str]:
    """一张卡的快照行：嵌套列表项 + 定义 + ok 边。contains 父边不重写——树本身就是它。
    边箭头按「我在哪端」翻转：声明卡上 out 是 →，另一端上同一个 out 边是 ←。"""
    cid = str(e["id"])
    exclude = exclude_ids or set()
    ind = "  " * depth
    meta = f"{e['type']} · {e['status']} · owner {e['owner']}"
    if e.get("versions"):
        meta += f" · versions {'/'.join(e['versions'])}"
    lines = [f"{ind}- `{e['id']}` **{e['name']}** — {meta}"]
    dl = [ln.strip() for ln in (e.get("definition") or "").splitlines() if ln.strip()]
    if dl:
        lines.append(f"{ind}  - 定义：{dl[0]}")
        lines += [f"{ind}    {ln}" for ln in dl[1:]]
    eds = ok_edges.get(cid, [])
    if eds:
        parts = []
        for ed in eds:
            if str(ed["from"]) == cid:   # 我是声明方：in = 我属于对方，out = 我指向对方
                other, arrow = str(ed.get("to") or ed["other"]), ("←" if ed["direction"] == "in" else "→")
            else:                         # 我在另一端
                other, arrow = str(ed["from"]), ("→" if ed["direction"] == "in" else "←")
            # 边指向 deprecated/不存在目标的 → 不进快照（无名字裸 id 会被误读；复审）。
            # 只看边的目标端（to），不看显示的另一端——draft 源卡已审 ok 的边标签照留（卡本体不进，S4' 已锁行为）。
            # 待复审隔离卡同理：邻居卡上的边行不能露出被隔离卡的裸 id。
            target = str(ed.get("to") or ed["other"])
            if target not in by_name or other in exclude:
                continue
            parts.append(f"{ed['rel']} {arrow} {other}{by_name.get(other, '')}")
        if parts:
            lines.append(f"{ind}  - 边：{' · '.join(parts)}")
    return lines


def write_snapshot(cfg: Config, onto: dict, exclude_ids: set[str] | None = None) -> Path:
    """AI 只读快照（v2 §2 信任边界 1：draft / deprecated 不进「已背书」区）。
    exclude_ids：待复审隔离卡（局部隔离，v2 §4）——不进快照本体，也不在邻居卡边行里露 id。
    SNAPSHOT.md 只留索引（每根一行），分片 build/snapshot/<根id>.md 按 contains 树一片；
    无 contains 边的孤儿卡与成环卡归 _misc.md。定义全文进分片（≈250 KB，agent 按需取）。"""
    exclude = {str(x) for x in (exclude_ids or ())}
    cfg.build.mkdir(exist_ok=True)
    ents = [e for e in onto["entities"] if e["status"] not in ("draft", "deprecated", "已废弃")
            and str(e["id"]) not in exclude]
    n_draft = sum(1 for e in onto["entities"] if e["status"] == "draft")
    n_pending = sum(1 for e in onto["entities"] if e["status"] not in ("draft", "deprecated", "已废弃")
                    and str(e["id"]) in exclude)
    n_dep = int(onto["meta"].get("deprecated", 0))
    by_id = {str(e["id"]): e for e in ents}
    by_name = {cid: f" {e['name']}" for cid, e in by_id.items()}
    ok_edges: dict[str, list[dict]] = {}
    for ed in onto["edges"]:
        if (ed.get("review") or {}).get("verdict") != "ok" or ed["rel"] == "contains":
            continue   # contains 由树本身表达，不重写一遍；非 ok 边不进已背书区
        ok_edges.setdefault(str(ed["from"]), []).append(ed)
        ok_edges.setdefault(str(ed["other"]), []).append(ed)
    children: dict[str, list[str]] = {}
    child_of: dict[str, str] = {}
    for ed in onto["edges"]:
        if ed["rel"] == "contains" and ed["direction"] == "in" \
                and str(ed["other"]) in by_id and str(ed["from"]) in by_id and ed["other"] != ed["from"]:
            children.setdefault(str(ed["other"]), []).append(str(ed["from"]))
            child_of[str(ed["from"])] = str(ed["other"])
    ts = onto["meta"]["generated_at"]
    walked: set[str] = set()

    def _emit(root: str) -> tuple[list[str], int]:
        out: list[str] = []
        count = 0

        def walk(cid: str, depth: int) -> None:
            nonlocal count
            if cid in walked:
                return   # 双 contains 边 / move 造环时只算一次（复审 Q5：需 visited 集）
            walked.add(cid)
            count += 1
            out.extend(_snap_card_lines(by_id[cid], depth, ok_edges, by_name, exclude))
            for ch in sorted(set(children.get(cid, [])), key=lambda c: (by_id[c]["name"], c)):
                walk(ch, depth + 1)

        walk(root, 0)
        return out, count

    roots = sorted((cid for cid in by_id if cid not in child_of), key=lambda c: c)
    shards = []
    for root in roots:
        if not children.get(root):
            continue   # 无子节点的根 = 孤儿卡，归 _misc
        lines, n = _emit(root)
        rel = f"snapshot/{root}.md"
        (cfg.build / "snapshot").mkdir(exist_ok=True)
        (cfg.build / rel).write_text("\n".join([
            f"# 快照分片 · {root} {by_id[root]['name']}（{n} 卡）", "",
            f"> 生成 {ts} · 门禁全过 · draft/deprecated 已排除 · 边只带人审 ok 的 · 别把这文件当规则", "",
            *lines, ""]), encoding="utf-8")
        shards.append((root, by_id[root]["name"], by_id[root]["type"], rel))
    misc = sorted((cid for cid in by_id if cid not in walked),
                  key=lambda c: (by_id[c]["block"], by_id[c]["type"], c))   # 孤儿卡 + 环上卡
    misc_lines: list[str] = []
    for cid in misc:
        misc_lines.extend(_snap_card_lines(by_id[cid], 0, ok_edges, by_name, exclude))
        misc_lines.append("")
    (cfg.build / "snapshot").mkdir(exist_ok=True)
    (cfg.build / "snapshot" / "_misc.md").write_text("\n".join([
        f"# 快照分片 · 无 contains 边的卡（{len(misc)} 张）", "",
        f"> 生成 {ts} · 门禁全过 · draft/deprecated 已排除 · 别把这文件当规则", "",
        *misc_lines]), encoding="utf-8")
    excl = f" / 待复审 {n_pending}" if n_pending else ""
    idx = [f"# {cfg.name} · AI 只读快照", "",
           f"> 生成 {ts} · 快照 {len(ents)} 张（排除 draft {n_draft}{excl} / deprecated {n_dep}）"
           f" · 每个一级系统一片，整库太大别整读 · 别把这文件当规则", "",
           "| 根 | 名称 | 类型 | 分片 |", "|---|---|---|---|"]
    idx += [f"| `{r}` | {n} | {t} | [{rel}]({rel}) |" for r, n, t, rel in shards]
    if misc:
        idx += ["", f"无 contains 边 / 成环的卡 {len(misc)} 张 → [snapshot/_misc.md](snapshot/_misc.md)"]
    out = cfg.build / "SNAPSHOT.md"
    out.write_text("\n".join(idx) + "\n", encoding="utf-8")
    files = ["SNAPSHOT.md", "snapshot/_misc.md", *(row[3] for row in shards)]
    onto["meta"]["snapshot_files"] = {rel: hashlib.sha256((cfg.build / rel).read_bytes()).hexdigest()
                                       for rel in files}
    return out


# ---------- 五工位横幅（S6 · UI）：数字在这里算好，graph_html 渲染成静态 HTML（零 JS 零 fetch） ----------
def _stations(cfg: Config, n_unclaimed: int, onto: dict, building: bool = False,
              exclude_ids: set[str] | None = None) -> dict:
    """五工位数据全部读现成产物 / 调现成函数，不新造口径：
    ① manifest（cards 写的 raw_manifest.json）+ doc_files 计数；② 候选=manifest 汇总、待审边=review._edges 无 verdict；
    ③ 待归位=align.unplaced_rows（纯读——build 不得改写入库的 unplaced.md，复审），已对齐=外围总数−待归位；
    ④ 快照数：building=True（本轮 build）从 onto 现算（extract 已剔 deprecated，不再另扣）；
      building=False（单跑 write_graph）读 build/SNAPSHOT.md 头部那行，读不到（没 build 过）=「未编译」；
      stale 简化为待认领>0；⑤ 硬编码文案，无检测。
    「你在这」= 第一个未完成工位：有待归位→③；否则 ④ 没编译或 stale→④；全清不标（①② 的欠账已在各自格子里显示）。"""
    from . import align
    from .ingest import doc_files
    from .review import _edges

    manifest: dict = {}
    mp = cfg.ontology / "raw_manifest.json"
    if mp.exists():
        try:
            manifest = json.loads(mp.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            manifest = {}
    scan = str(manifest.get("generated_at", "")).replace("T", " ")[:16]
    raw = len(doc_files(cfg)) if manifest else None      # 没跑过 cards → 「—」不崩
    cands = manifest.get("candidates") if manifest else None
    edges = _edges(cfg)
    pend = sum(1 for e in edges if e["review"].get("verdict") not in ("ok", "wrong"))
    arels = set(align.ALIGN_REL.values())                # covers / about / applies_to
    apend = sum(1 for e in edges if e["rel"] in arels and e["review"].get("verdict") not in ("ok", "wrong"))
    unplaced = len(align.unplaced_rows(cfg))   # 纯读：build 不得改写入库的 ontology/unplaced.md（复审）
    periph = sum(1 for _, f, _b in iter_cards(cfg, include_staging=False)
                 if f.get("type") in align.ALIGN_REL and f.get("id")
                 and f.get("status") not in ("deprecated", "已废弃"))   # 与 unplaced 的分母同一条滤子
    snap = ""
    if building:
        exclude = {str(x) for x in (exclude_ids or ())}
        n_snap = sum(1 for e in onto["entities"]
                     if e["status"] != "draft" and str(e["id"]) not in exclude)   # 与 SNAPSHOT.md 头部同口径
        snap = f"快照 {n_snap} 张"
    else:
        sp = cfg.build / "SNAPSHOT.md"
        if sp.exists():
            m = re.search(r"快照 (\d+) 张", sp.read_text(encoding="utf-8", errors="ignore")[:2000])
            snap = f"快照 {m.group(1)} 张" if m else ""
    return {
        "you": 2 if unplaced else (3 if (not snap or n_unclaimed) else None),
        "stations": [
            {"name": "① 汇集", "big": "raw —" if raw is None else f"raw {raw} 份",
             "sub": f"上次 scan {scan or '—'}", "who": "人 scan · 机器 cards"},
            {"name": "② 切片+提议", "big": "候选 —" if cands is None else f"候选 {cands} 条",
             "sub": f"待审边 {pend}", "who": "机器切 · 人审候选"},
            {"name": "③ 对齐", "big": f"已对齐 {periph - unplaced} · 待归位 {unplaced}",
             "sub": f"待审对齐 {apend}", "who": "人 approve"},
            {"name": "④ 编译", "big": snap or "未编译",
             "sub": ("build ✓" if snap else "—") + (f" · 待认领 {n_unclaimed}" if n_unclaimed else ""),
             "who": "机器 build"},
            {"name": "⑤ 开放", "big": "MCP 本地 ✓", "sub": "远程 ✗", "who": "机器 serve"},
        ],
    }


def write_graph(cfg: Config, onto: dict, building: bool = False, exclude_ids: set[str] | None = None) -> Path:
    """nodes + edges for graph.html / Mermaid. Deprecated excluded."""
    # 自包含：定义 + 候选条目 + 源文片段都带上，html / Agent 读这一个文件就够
    def _def(src):
        if not src:
            return ""
        try:
            t = (cfg.root / src).read_text(encoding="utf-8", errors="ignore")
        except OSError:
            return ""
        m = re.search(r"## 定义\s*\n(.*?)(?=\n## |\Z)", t, re.S)
        return m.group(1).strip()[:200] if m else ""
    nodes = [{"id": e["id"], "name": e["name"], "type": e["type"], "block": e["block"],
              "status": e["status"], "owner": e["owner"], "src": e["evidence"]["src"],
              "candidates": [c["title"] for c in e["candidates"][:20]],
              "card": e["evidence"]["file"]} for e in onto["entities"]]
    by_id = {e["id"]: e for e in onto["entities"]}
    for n in nodes:
        ent = by_id[n["id"]]
        body = ""
        try:
            body = (cfg.root / ent["evidence"]["file"]).read_text(encoding="utf-8")
        except OSError:
            pass
        m = re.search(r"## 定义\s*\n(.*?)(?=\n## |\Z)", body, re.S)
        n["definition"] = m.group(1).strip()[:240] if m else ""
    edges = [{"from": ed["from"], "to": ed["other"], "rel": ed["rel"], "direction": ed["direction"],
              "reviewed": bool((ed.get("review") or {}).get("verdict")),
              "review": ed.get("review") or {}, "card": ed["from"]} for ed in onto["edges"]]
    # 待认领 = staging 里还没填 owner 的卡。不进 nodes / AI 产物（没人认的内容不算知识），页面靠它显示真实待办
    unclaimed = []
    for p in sorted(cfg.staging.glob("*.md")) if cfg.staging.exists() else []:
        f, body = fm.read_card(p)
        if f.get("owner", "待审") == "待审":
            src = re.search(r"`(raw/[^`]+)`", body)
            unclaimed.append({"id": f.get("id"), "name": f.get("name"), "block": f.get("block"),
                              "card": str(p.relative_to(cfg.root)), "src": src.group(1) if src else "",
                              "needs_ocr": "需 OCR" in body})
    out = cfg.build / "graph.json"
    out.write_text(json.dumps({"name": cfg.name, "nodes": nodes, "edges": edges, "unclaimed": unclaimed,
                               "relations": cfg.relations,
                               "stations": _stations(cfg, len(unclaimed), onto, building, exclude_ids)},
                              ensure_ascii=False, indent=1), encoding="utf-8")
    return out


def mermaid(cfg: Config, onto: dict) -> str:
    by_id = {e["id"]: e for e in onto["entities"]}
    lines = ["graph LR"]
    for e in onto["entities"]:
        shape = f'{e["id"]}["{e["name"]}<br/><small>{e["type"]} · {e["block"]}</small>"]'
        lines.append(f"  {shape}")
    for ed in onto["edges"]:
        if ed["other"] not in by_id:
            continue
        tag = ed["rel"] + ("" if (ed.get("review") or {}).get("verdict") else " ⏳")
        lines.append(f'  {ed["from"]} -->|{tag}| {ed["other"]}')
    return "\n".join(lines) + "\n"


def publication(cfg: Config, onto: dict | None, *, pending: list[dict] | None = None,
                require_snapshot_sync: bool = True) -> dict:
    """发布状态：整库门禁（发布标记 + 快照完整性）不过 → ready False（Web 503）。
    待复审卡走局部隔离：不阻断整库，但 require_snapshot_sync=True（verify）时要求
    离线快照已同步隔离（meta.excluded_pending 覆盖全部待复审 id），否则提示重跑 build。"""
    from . import source_review
    meta = (onto or {}).get("meta", {})
    if pending is None:
        pending = source_review.pending(cfg)
    pending_ids = sorted({str(r["id"]) for r in pending if r.get("id")})
    def _fail(reason: str, stale: bool = False) -> dict:
        return {"ready": False, "reason": reason, "published_at": "",
                "pending_count": len(pending_ids), "isolated_ids": pending_ids, "snapshot_stale": stale}
    if not meta.get("published_at") or not meta.get("snapshot_files"):
        return _fail("尚无成功发布的版本，请维护者检查并重新运行 knowledger build")
    try:
        for rel, digest in meta["snapshot_files"].items():
            if hashlib.sha256((cfg.build / rel).read_bytes()).hexdigest() != digest:
                return _fail("快照内容已变化，请重新编译")
    except OSError:
        return _fail("快照文件不完整，请重新编译")
    excluded = {str(x) for x in (meta.get("excluded_pending") or [])}
    unisolated = [cid for cid in pending_ids if cid not in excluded]
    restored = sorted(excluded - set(pending_ids))
    stale = bool(unisolated or restored)
    if require_snapshot_sync and stale:
        msg = (f"{len(unisolated)} 张待复审卡尚未从离线快照隔离，请运行 knowledger build"
               if unisolated else f"{len(restored)} 张卡已恢复正常但尚未重新并入离线快照，请运行 knowledger build")
        return _fail(msg, stale=True)
    if pending_ids:
        return {"ready": True, "reason": f"已发布（局部隔离 {len(pending_ids)} 张待复审卡）",
                "published_at": meta["published_at"], "pending_count": len(pending_ids),
                "isolated_ids": pending_ids, "snapshot_stale": stale}
    return {"ready": True, "reason": "已发布", "published_at": meta["published_at"],
            "pending_count": 0, "isolated_ids": [], "snapshot_stale": stale}


def published_view(onto: dict, exclude_ids: set[str] | None = None) -> dict:
    """给普通读者展示已发布卡及两端均可见的已审关系；待复审隔离卡同样不进读者视图。"""
    exclude = {str(x) for x in (exclude_ids or ())}
    entities = [e for e in onto["entities"] if e["status"] == "active" and str(e["id"]) not in exclude]
    ids = {e["id"] for e in entities}
    edges = [ed for ed in onto["edges"] if (ed.get("review") or {}).get("verdict") == "ok"
             and ed["from"] in ids and ed["other"] in ids
             and (not ed.get("to") or ed["to"] in ids)]
    return {**onto, "entities": entities, "edges": edges}


def recall_materials(cfg: Config, onto: dict, query: str, limit: int = 8,
                     version: str | None = None, card_id: str | None = None) -> dict:
    result = recall(onto, query, limit, version, card_id)
    from . import source_review
    pending = source_review.pending(cfg)
    state = publication(cfg, onto, pending=pending, require_snapshot_sync=False)
    result["publication"] = state
    pending_ids = {str(row["id"]) for row in pending}
    for hit in result["hits"]:
        if str(hit["id"]) in pending_ids:
            hit["status"] = "待复审"   # agent 要分得清：来源变了，正在复审，不能当已背书材料用
            hit["published"] = False
        else:
            hit["published"] = bool(state["ready"] and hit["status"] == "active")
    prefix = ""
    if not state["ready"]:
        prefix = "未发布：" + state["reason"] + "。"
    elif state["snapshot_stale"]:
        prefix = ("提示：有待复审卡已实时隔离，离线快照请运行 knowledger build 同步更新。"
                  if state["pending_count"] else "提示：离线快照尚未包含最新恢复的卡片，请运行 knowledger build 同步更新。")
    elif state["pending_count"]:
        prefix = f"提示：{state['pending_count']} 张卡待复审并已局部隔离。"
    if prefix:
        result["note"] = prefix + result["note"]
    return result


def _write_ontology(cfg: Config, onto: dict) -> None:
    # 替换完整文件，读者不会碰到半份 JSON。
    from uuid import uuid4
    tmp = cfg.build / f".ontology-{uuid4().hex}.tmp"
    try:
        tmp.write_text(json.dumps(onto, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(cfg.build / "ontology.json")
    finally:
        tmp.unlink(missing_ok=True)


def build(cfg: Config) -> int:
    onto = extract(cfg)
    cfg.build.mkdir(exist_ok=True)
    _write_ontology(cfg, onto)
    (cfg.build / "rewrite.json").write_text(json.dumps(onto["rewrite"], ensure_ascii=False, indent=1), encoding="utf-8")
    from .review_html import write_review_html
    write_review_html(cfg)   # graph.html 有「候选审核 →」链接，build 时一并生成免 404
    # graph.html 的五工位横幅 ④ 读 build/SNAPSHOT.md 头部，所以渲染必须等快照状态尘埃落定：
    # 过关 → 快照刚写，④ 出本轮数字；不过关 → 旧快照已删，④ 显示「未编译」（不能拿上一关的快照当现状）
    # 关 1/3/6 与 `knowledger check` 读同一张表。产物照常写出（图要能看待审项），不过关就非零退出
    # 待复审卡不进 probs：走局部隔离（进不了快照与读者视图，但不阻断整库发布）
    probs = check(onto, cfg) + [
        f"{p.relative_to(cfg.root)}: {e}"
        # include_staging=True 与 check 同口径：有主 staging 卡的关 1/3/6 问题也要拦
        for p, f, _ in iter_cards(cfg, include_staging=True) for e in check_instance(f, cfg)]
    from . import source_review
    pending = source_review.pending(cfg)
    pending_ids = sorted({str(item["id"]) for item in pending if item.get("id")})
    exclude_set = set(pending_ids)
    write_graph(cfg, onto, building=True, exclude_ids=exclude_set)
    (cfg.build / "graph.mmd").write_text(mermaid(cfg, onto), encoding="utf-8")
    for p in probs:
        print(f"  ✗ {p}")
    m = onto["meta"]
    if probs:
        # 先判门禁再写快照（v2 §4 S4'）：不过关不写新快照，旧快照也删——agent 不能拿上一关的快照当现状
        _drop_snapshot(cfg)
        _drop_banner_snapshot(cfg)   # 横幅 ④ 同步成「未编译」，别让页面报着一个刚被删的快照
        from .graph_html import write_html
        write_html(cfg)
        from .map_html import write_html as write_map
        write_map(cfg, {"entities": [], "edges": []})
        print(f"build：{m['cards']} 张卡 → {m['edges']} 条边 → {m['rewrite_terms']} 个 rewrite 词；{len(probs)} 个问题 → 快照未写，旧快照已删")
        print("  产物已写出但未过关（清单见上）：处理后 `knowledger check` → `knowledger build`")
        return 1
    snap = write_snapshot(cfg, onto, exclude_ids=exclude_set)
    m["excluded_pending"] = pending_ids
    n_draft = sum(1 for e in onto["entities"] if e["status"] == "draft")
    n_pending = sum(1 for e in onto["entities"] if e["status"] not in ("draft", "deprecated", "已废弃")
                    and str(e["id"]) in exclude_set)
    excl = f" / 待复审 {n_pending}" if n_pending else ""
    print(f"build：{m['cards']} 张卡 → {m['edges']} 条边 → {m['rewrite_terms']} 个 rewrite 词；{len(probs)} 个问题")
    print(f"快照 {len(onto['entities']) - n_draft - n_pending} 张（排除 draft {n_draft}{excl} / deprecated {m['deprecated']}）→ {snap.relative_to(cfg.root)}（索引，分片在 build/snapshot/）")
    if pending_ids:
        print(f"  ⚠ 局部隔离 {len(pending_ids)} 张待复审卡（未进入快照与读者视图）："
              f"{'、'.join(pending_ids[:8])}{'…' if len(pending_ids) > 8 else ''}；"
              f"负责人请通过 /tasks/ 或 knowledger refresh 复核")
    from .graph_html import write_html
    write_html(cfg)
    from .map_html import write_html as write_map
    write_map(cfg, published_view(onto, exclude_ids=exclude_set), pending_count=len(pending_ids))
    from zoneinfo import ZoneInfo
    m["published_at"] = datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(timespec="seconds")
    _write_ontology(cfg, onto)
    return 0


def check_cmd(cfg: Config) -> int:
    p = cfg.build / "ontology.json"
    if not p.exists():
        print("先 `knowledger build`")
        return 1
    onto = _read_json(p, cfg.root)
    fresh = extract(cfg)
    probs = check(onto, cfg, fresh=fresh)
    for q in probs:
        print(f"  ✗ {q}")
    if probs:
        print(f"三道关：{len(probs)} 个问题")
        return 1
    # 零问题才值得出清单：每条边指向谁审的、源 sha 是否对得上。
    # 三道关只核源 sha，不核卡内容——卡改了没重 build，产物就是旧的。
    # extract() 是确定的（时间戳只在 meta），所以直接整块比：覆盖 name/owner/边/候选条目等全部字段，不用枚举也不会漏。
    if onto["entities"] != fresh["entities"] or onto["edges"] != fresh["edges"]:
        old, new = {e["id"]: e for e in onto["entities"]}, {e["id"]: e for e in fresh["entities"]}
        diff_ids = sorted(k for k in old.keys() | new.keys() if old.get(k) != new.get(k))
        print(f"  ✗ [过期] 卡已改但未重新 build（{len(diff_ids)} 张卡受影响）：{'、'.join(diff_ids[:8])}{'…' if len(diff_ids) > 8 else ''}")
        print("三道关：产物与当前卡片不一致，先 `knowledger build`")
        return 1
    state = publication(cfg, onto, require_snapshot_sync=True)
    if not state["ready"]:
        print(f"  ✗ 未发布：{state['reason']}")
        return 1
    print(f"已发布 · {state['published_at']} · 快照索引和分片完整")
    if state["pending_count"] > 0:
        iso = state["isolated_ids"]
        print(f"  ⚠ 已局部隔离 {state['pending_count']} 张待复审卡（未进入快照，待负责人复核）："
              f"{'、'.join(iso[:8])}{'…' if len(iso) > 8 else ''}")
    fmap = {e["id"]: e["evidence"].get("src_sha") for e in fresh["entities"]}
    omap = {e["id"]: e["evidence"].get("src_sha") for e in onto["entities"]}
    print(f"三道关：0 个问题 · {len(onto['entities'])} 张卡 · {len(onto['edges'])} 条边")
    print("审计清单（每条边 → 审阅人 · 日期 · 源 sha 核对）：")
    for ed in onto["edges"]:
        r = ed.get("review") or {}
        # 边声明在 from 卡上，但事实依据可能在 other 卡（如 Doc）。两端所有有源的卡都要对账：产物旧 sha vs 现在新 sha
        ends = [x for x in (ed["from"], ed["other"]) if omap.get(x) is not None or fmap.get(x) is not None]
        if not ends:
            sha = "源sha —（两端均手工卡，无源）"
        else:
            marks = [f"{x[:9]}{'✓' if omap.get(x) == fmap.get(x) else '✗'}" for x in ends]
            sha = "源sha " + " ".join(marks)
        # 与 `review edges` 同口径：from 边 = 「我属于对方」→ 对方 --> 我；to 边 = 我 --> 对方
        left, right = (ed["other"], ed["from"]) if ed["direction"] == "in" else (ed["from"], ed["other"])
        if r.get("verdict") == "ok":
            print(f"  {left} --{ed['rel']}--> {right}  by {r.get('by')}  at {r.get('at')}  {sha}")
        else:
            print(f"  ⚠ {left} --{ed['rel']}--> {right}  未经人审（关 6 归 check/build 管，不在这里）")
    print("\n证明了什么：产物与当前卡片一致（卡改了会报「过期」）；源文档未漂移；标 ✓ 的边有人审记录且源 sha 对得上。")
    print("没证明什么：事实本身是否正确（那是审阅人的判断）；关 1/3/6 归 `check`/`build`，不在本命令范围。")
    return 0


# ---------- review UI（候选审核页） ----------
def _candidates_with_ctx(body: list[str]) -> list[dict]:
    """卡正文的候选条目区 → [{n, mark, text, line, ctx:±2行上下文}]。
    mark 有 •/§ 两种；api 行（ingest 的 candidate_tag 写反引号 METHOD /path）mark=None——不能丢，否则审核页与 parse_candidates 计数漂移。"""
    cands, in_sec = [], False
    for i, line in enumerate(body):
        if line.startswith("## 候选条目（"):
            in_sec = True
            continue
        if in_sec and line.startswith("## "):
            in_sec = False
        if not in_sec:
            continue
        m = re.match(r"(\d+)\. (?:([•§])\s*)?(.*)", line)
        if not m or not m.group(3).strip():
            continue
        ctx = [x for x in body[max(0, i - 2):i + 3] if x.strip()][:4]
        cands.append({"n": int(m.group(1)), "mark": m.group(2), "text": m.group(3).strip(), "line": i + 1, "ctx": ctx})
    return cands


def _annotate_sections_full(body_lines: list[str], cands: list[dict]) -> None:
    for x in cands:
        i = x["line"] - 1
        chain = []
        for j in range(i, -1, -1):
            if body_lines[j].startswith("## ") and not body_lines[j].startswith("## 候选条目"):
                chain.append(body_lines[j][3:].strip())
        x["section"] = " > ".join(reversed(chain[:2])) or "（无章节）"


def _annotate_dups(cards: list[dict]) -> None:
    """查重信号：同文本（归一化后）出现在其他卡/其他序号 → dup_of。同卡内重复也算。"""
    seen: dict[str, list[str]] = {}
    for c in cards:
        for x in c["candidates"]:
            key = re.sub(r"\s+", "", x["text"].lower())
            seen.setdefault(key, []).append(f"{c['id']}#{x['n']}")
    for c in cards:
        for x in c["candidates"]:
            key = re.sub(r"\s+", "", x["text"].lower())
            others = [s for s in seen.get(key, []) if s != f"{c['id']}#{x['n']}"]
            if others:
                x["dup_of"] = others[:4]


def _load_playbooks(cfg: Config) -> list[dict]:
    """service 块的 Playbook 卡 = 业务硬规则。返回 [{id,name,text,terms}]，页面端做候选文本的词重叠匹配。"""
    out = []
    for _, f, body in iter_cards(cfg, include_staging=True):
        if f.get("type") != "Playbook":
            continue
        m = re.search(r"## 定义\s*\n(.*?)(?=\n## |\Z)", body, re.S)
        text = (m.group(1) if m else body)[:300].strip()
        out.append({"id": f.get("id"), "name": f.get("name"), "text": text[:200],
                    "_terms": terms(f.get("name") or "") | terms(text)})
    return out


def review_data(cfg: Config) -> dict:
    """候选审核页的数据：候选 + 源文上下文 + 父章节 + 查重 + 规则命中 + 已有裁决。
    裁决持久层是 ontology/review-decisions.json（cards 重跑不碰它）；页面只生成和展示，落地走下载文件。
    参照分层依据设计思考稿：①这条是什么（section）②要不要进库（dup + rule_hits）③判得一致吗（页面侧进度）。"""
    cards = []
    # 不走 iter_cards：它滤掉无主 staging 卡，而候选裁决本来就发生在认领前——审核页是 CLI/人口径，收全量
    paths = [*(cfg.blocks_dir.rglob("*.md") if cfg.blocks_dir.exists() else []),
             *(cfg.staging.rglob("*.md") if cfg.staging.exists() else [])]
    for p in sorted(paths):
        if p.name.startswith("_"):
            continue
        f, body = fm.read_card(p)
        cands = _candidates_with_ctx(body.splitlines())
        if cands:
            lines = body.splitlines()
            _annotate_sections_full(lines, cands)
            cards.append({"id": f.get("id") or p.stem, "name": f.get("name") or p.name, "block": f.get("block") or "?",
                          "status": f.get("status") or "draft", "file": str(p.relative_to(cfg.root)), "candidates": cands})
    _annotate_dups(cards)
    rules = _load_playbooks(cfg)
    for c in cards:
        for x in c["candidates"]:
            x["rule_hits"] = [{"id": r["id"], "name": r["name"], "text": r["text"]}
                              for r in rules if len(terms(x["text"]) & r["_terms"]) >= 4]
    rules = [{k: v for k, v in r.items() if not k.startswith("_")} for r in rules]   # 内部匹配字段不进 JSON
    dec_path = cfg.ontology / "review-decisions.json"
    decisions = {}
    if dec_path.exists():
        try:
            decisions = _read_json(dec_path, cfg.root).get("decisions", {})
        except GateError as exc:
            print(f"⚠ 无法读取审核结果，导入前请先恢复记录：{exc}")
    total = sum(len(c["candidates"]) for c in cards)
    return {"name": cfg.name, "cards": cards, "decisions": decisions, "rules": rules,
            "meta": {"cards": len(cards), "candidates": total,
                     "dot": sum(1 for c in cards for x in c["candidates"] if x["mark"] == "•"),
                     "sec": sum(1 for c in cards for x in c["candidates"] if x["mark"] == "§")}}


def recall_cmd(cfg: Config, query: str, card_id: str | None = None) -> int:
    p = cfg.build / "ontology.json"
    if not p.exists():
        print("先 `knowledger build`")
        return 1
    onto = _read_json(p, cfg.root)
    print(json.dumps(recall_materials(cfg, onto, query, card_id=card_id), ensure_ascii=False, indent=1))
    return 0


def _blast(changed: list[str], cfg: Config) -> dict:
    """影响半径：变了/没了的源 → 波及哪些卡（含 owner/块）、哪些已审边。源→卡靠卡身的 raw/ 行，不建新索引。
    无主的 staging 卡也算：源变了它一样要重看，不能因为「没人认」就从待办里消失。
    读不了的卡/产物只降级不中断（drift 是周维护命令，一张坏卡不该挡住整份报告），但一定说出来。"""
    touched = set(changed)
    # 不走 iter_cards：它会把无主 staging 卡滤掉，而源变了无主卡一样要重看
    paths = [*(cfg.blocks_dir.rglob("*.md") if cfg.blocks_dir.exists() else []),
             *(cfg.staging.rglob("*.md") if cfg.staging.exists() else [])]
    hit, warnings_ = [], []
    for card_path in sorted(paths):
        if card_path.name.startswith("_"):
            continue
        try:
            f, body = fm.read_card(card_path)
        except (UnicodeDecodeError, OSError) as e:
            warnings_.append(f"{card_path.relative_to(cfg.root)} 读不了（{type(e).__name__}），未计入影响半径")
            continue
        src = source_of(body, cfg)[0]
        if src and src.removeprefix("raw/") in touched:   # 卡身写 raw/x，manifest 存 x
            if f.get("id"):
                hit.append(f)
            else:
                warnings_.append(f"{card_path.relative_to(cfg.root)} frontmatter 缺 id，未计入影响半径")
    ids = {f.get("id") for f in hit}
    edges = []
    p = cfg.build / "ontology.json"
    if p.exists() and ids:
        try:
            onto = _read_json(p, cfg.root)
            edges = [ed for ed in onto["edges"]
                     if (ed["from"] in ids or ed["other"] in ids) and (ed.get("review") or {}).get("verdict")]
        except (GateError, KeyError, TypeError) as e:
            warnings_.append(f"build/ontology.json 读不了（{e}），已审边统计不可信——先 `knowledger build`")
    owners: dict[str, int] = {}
    for f in hit:
        o = f.get("owner") or "待审"
        owners[o] = owners.get(o, 0) + 1
    return {"cards": hit, "edges": edges, "owners": owners, "warnings": warnings_}


def drift(cfg: Config, for_agent: bool = False) -> int:
    """Gate 2 + 影响半径：哪些源变了 → 待重审的是哪些卡 / 边 / 谁。
    for_agent=True（MCP）：没人认领的卡只报张数，不列 id/文件名——无主卡不算知识，不进 AI 产物，这里也不给它开枚举的口子。"""
    mp = cfg.ontology / "raw_manifest.json"
    if not mp.exists():
        print("先 `knowledger cards`")
        return 1
    manifest = _read_json(mp, cfg.root)
    # 已复核的版本优先于旧扫描清单（网页可直接在 scan 后确认）。
    reviewed = {source_of(body, cfg)[0].removeprefix("raw/") for _, card, body in iter_cards(cfg, False)
                if card.get("type") == "Doc" and card.get("source_reviews")
                and card.get("status") not in ("deprecated", "已废弃")}
    changed, gone = [], []
    for it in manifest["items"]:
        f = cfg.raw / it["path"]
        if not f.exists():
            gone.append(it["path"])
        elif it["path"] not in reviewed and hashlib.sha256(f.read_bytes()).hexdigest()[:12] != it["sha"]:
            changed.append(it["path"])
    from .source_review import pending
    for item in pending(cfg):
        rel = item["src"].removeprefix("raw/")
        if rel not in changed and rel not in gone:
            (changed if (cfg.raw / rel).is_file() else gone).append(rel)
    for c in changed:
        print("  待重审 ← 源已变" if for_agent else f"  待重审 ← {c} 源已变")
    for g in gone:
        print("  已删除" if for_agent else f"  已删除 ← {g}")
    print(f"源漂移：变化 {len(changed)} · 消失 {len(gone)}")
    if changed or gone:
        b = _blast(changed + gone, cfg)
        owners = {o: n for o, n in b["owners"].items() if o != "待审"}
        who = "，".join(f"{o} {n} 张" for o, n in sorted(owners.items(), key=lambda x: -x[1]))
        unclaimed = b["owners"].get("待审", 0)
        tail = (f" · 待重审人 {who}" if who else "") + (f" · {unclaimed} 张无主待认领" if unclaimed else "")
        print(f"影响半径：波及 {len(b['cards'])} 张卡 · {len(b['edges'])} 条已审边{tail}")
        # MCP 口径：没人认领的卡只报张数，不列 id/文件名/块——无主卡不算知识，不给枚举的口子
        for f in b["cards"]:
            if not (for_agent and (f.get("owner") or "待审") == "待审"):
                print(f"  {f.get('id')}  {f.get('name')}  [{f.get('block')}]  owner={f.get('owner') or '待审'}")
        for w in b["warnings"]:
            print(f"  ⚠ {w}")
    return 0
