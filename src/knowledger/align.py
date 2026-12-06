"""align.py — S2'：外围实例化 + 规则提议 + 落边（待审，人审后才进产物）。

规格：docs/align-pipeline-design-v2.md §4 S2'、§3 J1/J3/J5、§2 诚实性 2。
规则只提议；边由 `align --apply` 以待审状态写进外围卡 frontmatter，再由人 `approve`。
提议落 ontology/align-proposals.json：可重跑且保留已裁决（decisions 节）。
"""
from __future__ import annotations

import hashlib
import json
import math
import re
from collections import Counter, defaultdict
from datetime import date, datetime
from pathlib import Path

from . import fm
from .compile import terms
from .config import Config
from .core import load_glossary
from .ingest import iter_cards
from .review import ReviewDenied

# 素材目录前缀 → (类型, 备注)。未列出的目录不建卡——06_资料使用口径 是合规约束（禁用词/红线），
# 不是知识（v2 §2 信任边界 2；§7 未决 5）：本轮只进素材区，不建实例卡、不进提议、不进矩阵。
DIR_TYPES: dict[str, tuple[str, str]] = {
    "01": ("Article", ""),
    "02": ("Competitor", ""),
    "03": ("Article", "产品册"),
    "04": ("CustomerCase", ""),
    "05": ("Keyword", ""),
}
# 外围类型 → 对齐关系。Competitor 本轮不对齐（竞品不是自家功能的覆盖物）。
ALIGN_REL: dict[str, str] = {
    "TestCase": "covers",
    "Article": "about",
    "Keyword": "about",
    "CustomerCase": "applies_to",
}

PROPOSALS_FILE = "align-proposals.json"
BODY_SNIPPET = 200          # 匹配器输入：name/title/term + 正文前 N 字
MIN_NAME_LEN = 3            # 第 2 级全名子串最短 3 字：2 字名（列表/导出/拜访）实测 12/27 误命中（v2 §4 S2'）
ID_RE = re.compile(r"F-?(\d{2,5})")
DEF_SPLIT = re.compile(r"[。！？\n]")


def _sha8(v: str) -> str:
    # 带前缀：fm._scalar 会把纯数字标量 int 化（S1' row_sha 同一个坑），hexdigest 可能碰巧全数字
    return "p" + hashlib.sha256(v.encode("utf-8")).hexdigest()[:8]


# ---------- 1. 外围实例化 ----------
def instantiate(cfg: Config, src: str) -> int:
    """素材目录 → 外围实例卡（每份 md 一张，status=draft，owner=块 owner）。
    id = P-<sha8(相对路径)>：重跑幂等（同路径同 id，已存在即跳过，不覆盖人工编辑）。"""
    root = Path(src)
    if not root.is_dir():
        print(f"✗ 目录不存在: {root}")
        return 1
    made = skipped = 0
    skipped_dirs: Counter[str] = Counter()
    for p in sorted(root.rglob("*")):
        if not p.is_file() or p.suffix.lower() != ".md" or p.name.startswith("."):
            continue
        rel = p.relative_to(root)
        mapping = DIR_TYPES.get(rel.parts[0][:2]) if len(rel.parts) > 1 else None
        if mapping is None:
            skipped_dirs[rel.parts[0] if len(rel.parts) > 1 else "（根目录）"] += 1
            continue
        type_, note = mapping
        spec = cfg.types.get(type_)
        if spec is None:
            print(f"✗ 类型 {type_} 未在 knowledger.yaml 定义——先配好外围类型再实例化")
            return 1
        blk = spec.block
        owners = cfg.blocks[blk].owners or []
        if not owners:
            print(f"✗ {blk} 块没有 owners，外围卡无主不能落库")
            return 1
        cid = "P-" + _sha8(str(rel))[1:8]
        dst = cfg.blocks_dir / blk / type_.lower() / f"{cid}.md"
        if dst.exists():
            skipped += 1
            continue
        stem = p.stem
        f: dict = {"id": cid, "type": type_, "name": stem, "owner": owners[0], "block": blk,
                   "status": "draft", "valid_from": date.today().isoformat(),
                   "sources": [{"doc": str(rel), "version": date.today().strftime("%Y-%m")}], "relates_to": []}
        todo: list[str] = []
        if type_ == "Article":
            f["title"] = stem
            f["reviewer"] = "待补"
            todo.append("reviewer：待补（Article 必填，人填）")
        elif type_ == "Keyword":
            f["term"] = stem
            f["state"] = "待补"
            todo.append("state：待补（必须是 已发/待发/未发 之一，人工填；未填会被关 1 拦下）")
        elif type_ == "CustomerCase":
            f["customer"] = "待补"
            f["authorized"] = "待确认"
            todo.append("customer / authorized：待补（客户名与脱敏授权，人确认，不要编造）")
        elif type_ == "Competitor":
            f["authorized"] = "待确认"
            f["source_url"] = "待补"
            f["captured_at"] = date.today().isoformat()
            todo.append("authorized / source_url：待补（竞品名以 name 为准，授权与人确认）")
        body = ["## 说明", "- 外围素材卡（市场部资料交接）；status=draft，对齐 + 人审后 `knowledger activate`"]
        if note:
            body.append(f"- 类别：{note}")
        body += [f"- 待补字段：{'；'.join(todo) if todo else '无'}", "", "## 待验证 / 争议", "无", "",
                 "## 原文", f"<!-- 机器拷贝自 {rel}；以 raw/material 下的原件为准，改原件后重跑 instantiate -->", "",
                 p.read_text(encoding="utf-8", errors="ignore").strip(), ""]
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_text(fm.dump(f, "\n".join(body)), encoding="utf-8")
        made += 1
        print(f"+ {cid} {stem} [{type_} → {blk}]")
    for d, n in sorted(skipped_dirs.items()):
        print(f"· 跳过 {d}：{n} 份（非 md 或不在实例化范围——06_资料使用口径 是约束不是知识，不建卡）")
    print(f"instantiate：新建 {made} · 已存在跳过 {skipped}")
    if made:
        print("下一步：`knowledger align`（提议）→ `knowledger align --apply <卡> --to <核心id> --by <owner>` → `approve`")
    return 0


# ---------- 2. 匹配器 ----------
class CoreIndex:
    """核心卡集合 = 类型带 core: true 的卡。含 contains 链（层级路径）与 ## 定义 首句。"""

    def __init__(self, cfg: Config):
        cards = []
        for _, f, b in iter_cards(cfg, include_staging=False):
            spec = cfg.types.get(str(f.get("type") or ""))
            # deprecated 核心卡不算对齐目标：人工改挂挂到废弃卡、unplaced 把指向废弃卡的 ok 边当已归位，都是错（复审）
            if f.get("id") and spec is not None and spec.core and f.get("status") not in ("deprecated", "已废弃"):
                cards.append((f, b))
        self.by_id: dict[str, dict] = {str(f["id"]): f for f, _ in cards}
        self.by_name: dict[str, list[dict]] = defaultdict(list)
        for f in self.by_id.values():
            self.by_name[str(f.get("name", ""))].append(f)
        # 第 2 级全名子串：≥3 字，但**根节点豁免**——真实表里「彩蝶」「芒哥」是 2 字根（产品名），
        # 一刀切 3 字会让它们五级都不可达；非根的 2 字名（列表/拜访/导出）实测误命中 12/27，仍不进本级。
        parent0: dict[str, str] = {}
        for f in self.by_id.values():
            for r in f.get("relates_to", []) or []:
                if isinstance(r, dict) and r.get("rel") == "contains" and r.get("from") in self.by_id:
                    parent0[str(f["id"])] = str(r["from"])
        self.root_names = {str(f.get("name", "")) for cid, f in self.by_id.items() if cid not in parent0}
        self.names_sorted = sorted((n for n in self.by_name if len(n) >= MIN_NAME_LEN or n in self.root_names),
                                  key=len, reverse=True)
        parent: dict[str, str] = {}
        for f in self.by_id.values():
            for r in f.get("relates_to", []) or []:
                if isinstance(r, dict) and r.get("rel") == "contains" and r.get("from") in self.by_id:
                    parent[str(f["id"])] = str(r["from"])
        self.ancestors: dict[str, list[str]] = {}
        self.path: dict[str, str] = {}
        for cid in self.by_id:
            chain, seen = [], {cid}
            cur = parent.get(cid)
            while cur and cur not in seen:
                seen.add(cur)
                chain.append(str(self.by_id[cur].get("name", "")))
                cur = parent.get(cur)
            self.ancestors[cid] = [a for a in dict.fromkeys(chain)
                                   if a != str(self.by_id[cid].get("name", ""))]   # 去掉同名链的退化段（父子同名在真实表存在）
            self.path[cid] = " / ".join(reversed([str(self.by_id[cid].get("name", ""))] + chain))
        self.def_of: dict[str, str] = {}
        for f, body in cards:
            m = re.search(r"## 定义\s*\n(.*?)(?=\n## |\Z)", body, re.S)
            first = next((s.strip() for s in DEF_SPLIT.split(m.group(1)) if s.strip()), "") if m else ""
            self.def_of[str(f["id"])] = first[:80]
        # 第 5 级：名称 bigram 的文档频率与 IDF；df>15 的通用 bigram 不参与（实测 26 个，719 核心口径）
        df: Counter[str] = Counter()
        for f in self.by_id.values():
            for t in terms(str(f.get("name", ""))):
                df[t] += 1
        n = len(self.by_id) or 1
        self.generic = {t for t, d in df.items() if d > 15}
        self.idf = {t: math.log(n / (1 + d)) for t, d in df.items()}
        self.name_terms = {cid: terms(str(f.get("name", ""))) for cid, f in self.by_id.items()}

    def propose(self, text: str, alias2std: dict[str, str], topk: int = 3) -> list[dict]:
        out: list[dict] = []
        # 1 ID 精确（实测 120/120；确定性，失一即 bug）
        for m in ID_RE.finditer(text):
            cid = next((k for k in self.by_id if k == f"F-{m.group(1)}"), None)
            if cid and cid not in {p["to"] for p in out}:
                out.append({"to": cid, "method": "id", "score": 1.0})
        if out:
            return out[:topk]
        # 2 全名子串（≥3 字、最长优先、不重叠；2 字名不进本级——降到第 5 级按 bigram 算）
        hits: list[dict] = []
        span: list[str] = []
        for n in self.names_sorted:
            if n in text and not any(n in h or h in n for h in span):
                span.append(n)
                hits += self.by_name[n]
        if len(hits) == 1:
            return [{"to": str(hits[0]["id"]), "method": "name", "score": 0.9}]
        if hits:
            # 3 层级路径段消歧（重名 39 组 103 行：带路径词 top-3 95%，平局按命中数诚实给分）
            scored = [(sum(1 for a in self.ancestors[str(c["id"])] if a and a in text), c) for c in hits]
            best = max(s for s, _ in scored)
            if best > 0:
                top = [c for s, c in scored if s == best]
                out = [{"to": str(c["id"]), "method": "path", "score": 0.8 if len(top) == 1 else 0.6} for c in top[:topk]]
                # 根节点没有祖先、路径分永远 0——不能因为消歧就把它丢掉（「正也销讯通…」里的根被两个「市场活动」挤掉）
                if len(out) < topk:
                    roots = [c for s, c in scored if s == 0 and not self.ancestors[str(c["id"])]]
                    out += [{"to": str(c["id"]), "method": "name", "score": 0.5} for c in roots[:topk - len(out)]]
                return out
            return [{"to": str(c["id"]), "method": "name", "score": 0.5} for c in hits[:topk]]
        # 4 别名表（glossary.csv 别名 → 标准术语 → 名字含标准术语的核心卡）
        for a, std in sorted(alias2std.items(), key=lambda kv: -len(kv[0])):
            if a in text:
                cands = [c for n, cs in self.by_name.items() if std in n for c in cs]
                if cands:
                    return [{"to": str(c["id"]), "method": "alias", "score": 0.4} for c in cands[:topk]]
        # 5 名称 bigram 兜底（IDF 加权、剔除通用 bigram）。
        # ponytail: 真实 GEO 长文上分数无区分度（8–15 挤在一起，多卡 top1/top2 分差 0），全是猜——
        # 只给第 1 名、标 weak，且要求 top1 明显高于 top2（否则并列就是噪声）。
        # 天花板：短标题用例（测试侧）上 bigram 本可给 2–3 个可信候选；要精细就上向量，现在不值得。
        tt = terms(text)
        scored = []
        for cid, nt in self.name_terms.items():
            common = (nt & tt) - self.generic
            if not common:
                continue
            if len(common) >= 2 or any(len(t) >= 3 for t in common):
                scored.append((sum(self.idf.get(t, 0.0) for t in common), cid))
        scored.sort(key=lambda x: (-x[0], x[1]))
        if not scored or scored[0][0] <= 0:
            return []
        gap = scored[0][0] - (scored[1][0] if len(scored) > 1 else 0.0)
        if len(scored) > 1 and gap < scored[0][0] * 0.15:
            return []   # 并列 = 分不出像不像，不提议（归待归位比编造诚实）
        return [{"to": cid, "method": "bigram", "score": round(s, 2), "weak": True} for s, cid in scored[:1]]


def _dep_sha(pf: dict, core_name: str) -> str:
    """提案依赖字段的指纹：外围卡 name/title/term + 核心卡 name。
    不用整卡 sha——任一次 approve 会让同卡其它提案假陈旧（v2 §4 S2'）。"""
    vals = [str(pf.get("name") or "")]
    if pf.get("title"):
        vals.append(str(pf["title"]))
    if pf.get("term"):
        vals.append(str(pf["term"]))
    return _sha8("\x1f".join([*vals, str(core_name)]))


def _alias_map(cfg: Config) -> dict[str, str]:
    try:
        rows, _ = load_glossary(cfg)
    except Exception:
        return {}
    out: dict[str, str] = {}
    for r in rows:
        std = str(r.get("标准术语", ""))
        for a in re.split(r"[;；,，/]", r.get("别名", "") or ""):
            if a.strip() and std:
                out[a.strip()] = std
    return out


def _load_proposals(cfg: Config) -> dict:
    p = cfg.ontology / PROPOSALS_FILE
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        print(f"✗ {PROPOSALS_FILE} 不是合法 JSON: {e}——修好或删掉再跑")
        return {}


def _match_text(f: dict, body: str) -> str:
    """匹配器的输入：name/title/term + **正文素材本身**（`## 原文` 节），不含卡自己的样板文字。
    否则「外围素材卡（市场部资料交接）」里的「市场部」会命中核心卡「市场部关系」——真实数据上 23/23 张全被它污染。"""
    m = re.search(r"## 原文\s*\n(.*?)(?=\n## |\Z)", body, re.S)
    src = m.group(1) if m else body
    return " ".join([str(f.get("name") or ""), str(f.get("title") or ""), str(f.get("term") or ""),
                      src[:BODY_SNIPPET].replace("\n", " ")])


def propose(cfg: Config) -> tuple[dict, list, int]:
    """全量重跑匹配器 → 写 align-proposals.json（保留 decisions）。返回 (按卡分组提议, 外围卡清单, 核心数)。
    S3'：上一版无提议、这次出了非 weak 提议、且卡仍待归位（无 ok 边指向核心）→ 提议标 new（核心扩了自动重试）。"""
    idx = CoreIndex(cfg)
    if not idx.by_id:
        return {}, [], 0
    alias2std = _alias_map(cfg)
    prev_path = cfg.ontology / PROPOSALS_FILE
    prev = _load_proposals(cfg)
    decisions = prev.get("decisions", {})
    prev_props = prev.get("proposals", {})
    first_run = not prev_path.exists()   # 首跑没有「上一版」，无「变化」可言，不标 new
    periph, props = [], {}
    for p, f, body in iter_cards(cfg, include_staging=False):
        if f.get("type") not in ALIGN_REL or not f.get("id"):
            continue
        cid = str(f["id"])
        # REJECTED / CONFIRMED 从卡上的边戳派生：approve … wrong 后 decisions 不能仍停在 CONFIRMED（三态只落一态）
        stamped = {str(r.get("to")): r for r in f.get("relates_to", []) or [] if isinstance(r, dict) and r.get("to")}
        dec = decisions.get(cid)
        if isinstance(dec, dict):
            for to, d in dec.items():
                st = stamped.get(to)
                if st and st.get("review") in ("ok", "wrong"):
                    d["state"] = "CONFIRMED" if st["review"] == "ok" else "REJECTED"
                    d["by"], d["at"] = st.get("review_by"), st.get("review_at")
    for p, f, body in iter_cards(cfg, include_staging=False):
        if f.get("type") not in ALIGN_REL or not f.get("id"):
            continue
        cid = str(f["id"])
        text = _match_text(f, body)
        placed = any(isinstance(r, dict) and r.get("review") == "ok"
                     and str(r.get("to") or r.get("from") or "") in idx.by_id
                     for r in f.get("relates_to", []) or [])
        plist = [{**pr, "path": idx.path[pr["to"]], "def": idx.def_of[pr["to"]],
                  "dep_sha": _dep_sha(f, str(idx.by_id[pr["to"]].get("name", "")))}
                 for pr in idx.propose(text, alias2std)]
        if not first_run and not placed and not any(not pr.get("weak") for pr in prev_props.get(cid) or []) \
                and any(not pr.get("weak") for pr in plist):   # weak→强也算跃迁：weak-only 的卡（待归位里占 2 张）拿不到信号就不公平
            for pr in plist:
                if not pr.get("weak"):
                    pr["new"] = True
        props[cid] = plist
        periph.append({"id": cid, "name": f.get("name"), "type": f.get("type"), "file": p})
    out = {"generated_at": datetime.now().isoformat(timespec="seconds"),
           "core_cards": len(idx.by_id), "proposals": props, "decisions": decisions}
    n_rej = sum(1 for d in decisions.values() if isinstance(d, dict) for x in d.values() if x.get("state") == "REJECTED")
    if n_rej:
        print(f"  decisions：{n_rej} 条由 approve wrong 派生为 REJECTED")
    cfg.ontology.mkdir(exist_ok=True)
    (cfg.ontology / PROPOSALS_FILE).write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    return props, periph, len(idx.by_id)


# ---------- 3. 落边（待审） ----------
def apply(cfg: Config, card: str, to: str, by: str) -> int:
    data = _load_proposals(cfg)
    if not data:
        print("✗ 还没有提议：先 `knowledger align`")
        return 1
    cards = {str(f.get("id")): f for _, f, _ in iter_cards(cfg, include_staging=True)}
    if card not in cards:
        print(f"✗ 找不到卡 {card}")
        return 1
    t = str(cards[card].get("type") or "")
    if t not in ALIGN_REL:
        print(f"✗ 类型 {t} 本轮不对齐（Competitor 不建对齐边；其余外围类型须在 ALIGN_REL 里）")
        return 1
    props = data.get("proposals", {}).get(card)
    prop = next((x for x in (props or []) if x["to"] == to or x["to"] == f"F-{to}"), None)
    idx = CoreIndex(cfg)
    tid = manual = None
    if prop is not None:
        tid = str(prop["to"])
    elif props:   # 有提议的卡行为不变：仍要求 --to 在提议里
        print(f"✗ {card} 的提议里没有 {to}——有提议的卡只能落提议里的目标（无提议卡才可人工改挂）")
        return 1
    else:   # S3' 人工改挂：无提议卡允许 --to 任意存在的核心卡；decisions 记 method: manual
        tid = next((k for k in idx.by_id if k == to or k == f"F-{to}"), None)
        if tid is None:
            print(f"✗ {to} 不是存在的核心卡 id——人工改挂要 --to <核心卡 id>（`knowledger unplaced` 看待归位清单）")
            return 1
        manual = True
    target = idx.by_id.get(tid)
    if target is None:
        print(f"✗ 目标核心卡 {tid} 不存在")
        return 1
    for p, f, body in iter_cards(cfg, include_staging=True):
        if str(f.get("id")) != card:
            continue
        blk = cfg.blocks.get(str(f.get("block") or ""))
        owners = (blk.owners if blk else None) or []
        if by not in owners:
            raise ReviewDenied(f"{by} 不是 {f.get('block')} 块的 owner，无权落边（该块 owners: {owners}）。by 必须是真人口述的 owner 名字。")
        rel = ALIGN_REL[t]
        # 陈旧判定：只对提案依赖的字段做 sha（外围 name/title/term + 核心卡 name），变了就拒绝；
        # 人工改挂没有提议可陈旧——当场算指纹存进 decisions
        cur_sha = _dep_sha(f, str(target.get("name", "")))
        if prop is not None and cur_sha != prop.get("dep_sha"):
            print("✗ 提案已陈旧（依赖字段变了）→ 重跑 `knowledger align` 再落边")
            return 1
        rels = f.get("relates_to")
        rels = [] if not isinstance(rels, list) else [r for r in rels if isinstance(r, dict)]
        # fm 对 `k: []` 回读是 "[]" 字符串（test_s1 已记）；落边前归一化，否则 str.append 炸
        if any(r.get("rel") == rel and str(r.get("to")) == tid for r in rels):
            print(f"✗ {card} 已有边 {rel} → {tid}（待审或已审），不重复落")
            return 1
        rels.append({"rel": rel, "to": tid})
        f["relates_to"] = rels
        p.write_text(fm.dump(f, body), encoding="utf-8")
        dec = data.setdefault("decisions", {}).setdefault(card, {})
        dec[tid] = {"state": "CONFIRMED", "by": by, "at": datetime.now().isoformat(timespec="seconds"),
                    "rel": rel, "dep_sha": cur_sha, **({"method": "manual"} if manual else {})}
        (cfg.ontology / PROPOSALS_FILE).write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"✓ {card} --{rel}--> {tid}（待审，等人工 approve" + ("，人工改挂）" if manual else "）"))
        print(f"  下一步：knowledger approve {card} {rel} {tid} ok|wrong --by <{f.get('block')} 块 owner>")
        return 0
    print(f"✗ 找不到卡 {card}")
    return 1


# ---------- 4. 人读清单 ----------
def run(cfg: Config) -> int:
    props, periph, core_n = propose(cfg)
    if not core_n:
        print("没有核心卡（类型带 core: true）——先 `knowledger import-table` 导入核心，再对外围做提议")
        return 1
    if not periph:
        print("没有外围实例卡（Article/Keyword/CustomerCase/TestCase）——先 `knowledger align --material <目录>` 或 `knowledger add`")
        return 0
    noprop = [c for c in periph if not props.get(c["id"])]
    total = sum(len(v) for v in props.values())
    print(f"align：核心 {core_n} 张 · 外围 {len(periph)} 张 · 提议 {total} 条 · 无提议 {len(noprop)} 张\n")
    n_new = sum(1 for lst in props.values() if any(pr.get("new") for pr in lst))
    if n_new:
        print(f"★ {n_new} 张待归位出现新提议（核心扩了 → 自动重试命中）——`knowledger unplaced` 看清单\n")
    for c in periph:
        plist = props.get(c["id"]) or []
        print(f"◆ {c['id']} 「{c['name']}」 [{c['type']}]")
        if not plist:
            print("   （无提议 → 人工改挂或归入待归位，v2 §4 S3'）\n")
            continue
        for pr in plist:
            print(f"   → {pr['to']} ｜ {pr['method']} {pr['score']} ｜ {pr['path']}")
            print(f"     定义：{pr['def'] or '（无 ## 定义）'}")
        print()
    print("落边：knowledger align --apply <卡id> --to <核心id> --by <owner> → 待审边 → approve 逐条人审（--apply 不自动签 ok）")
    print("重跑幂等：align 可反复跑，decisions 节保留已裁决；依赖字段（name/title/term + 核心卡 name）变了 → 落边时拒绝")
    return 0


# ---------- 5. 待归位（S3'，派生：不加字段） ----------
def _unplaced_note(props: list[dict], wrong: list[str]) -> tuple[str, str]:
    """（提议摘要, 建议动作）。wrong = 卡上被人 approve wrong 且指向核心卡的目标。"""
    strong = [pr for pr in props if not pr.get("weak")]
    if wrong:
        return f"被人 wrong（曾挂 {'、'.join(wrong)}）", "人工改挂：align --apply <卡> --to <核心id> --by <owner> → approve"
    if strong:
        return f"有强提议但未落边（→ {'、'.join(str(pr['to']) for pr in strong)}）", "先 align --apply 落边，再 approve"
    if props:
        return "只有 weak 提议（bigram 兜底，不可信）", "人工改挂，或本轮就归待归位"
    return "无提议", "等核心扩（本轮先归待归位）"


def unplaced_rows(cfg: Config) -> list[tuple[dict, str, str, bool]]:
    """待归位行的纯读计算（不打印、不写文件）——build/_stations 只需要行数，
    不能让一次 build 把入库的 ontology/unplaced.md 刷成新时间戳（复审：MCP build 也会触发）。"""
    idx = CoreIndex(cfg)
    props = _load_proposals(cfg).get("proposals", {})
    rows: list[tuple[dict, str, str, bool]] = []
    for _, f, _body in iter_cards(cfg, include_staging=False):
        if f.get("type") not in ALIGN_REL or not f.get("id") or f.get("status") in ("deprecated", "已废弃"):
            continue
        rels = [r for r in f.get("relates_to", []) or [] if isinstance(r, dict)]
        if any(r.get("review") == "ok" and str(r.get("to") or r.get("from") or "") in idx.by_id for r in rels):
            continue   # 已有 ok 边指向核心卡 = 已归位（目标已废弃的进 realign 清单，不在这里）
        cid = str(f["id"])
        wrong = sorted({str(r.get("to")) for r in rels
                        if r.get("review") == "wrong" and str(r.get("to") or "") in idx.by_id})
        summary, advice = _unplaced_note(props.get(cid) or [], wrong)
        is_new = any(pr.get("new") for pr in (props.get(cid) or []))
        rows.append((f, cid, f"{summary} ｜ 建议：{advice}", is_new))
    return rows


def unplaced(cfg: Config) -> int:
    """待归位清单：外围类型卡里没有任何 ok 边指向 core: true 类型卡的（active/draft 都算，deprecated 不算）。
    纯派生不加字段；清单写 ontology/unplaced.md（重跑覆盖）。无提议卡的人工出口 = align --apply --to（method: manual）。"""
    rows = unplaced_rows(cfg)
    for f, cid, note, is_new in rows:
        print(f"◆ {cid} 「{f.get('name')}」 [{f.get('type')}] ｜ {note}{' ｜ ★ 新提议' if is_new else ''}")
    n_new = sum(1 for *_x, i in rows if i)
    out = cfg.ontology / "unplaced.md"
    out.parent.mkdir(exist_ok=True)
    lines = [f"# 待归位清单 · {cfg.name}", "",
             f"> 生成 {datetime.now().isoformat(timespec='seconds')} · 外围卡（{' / '.join(ALIGN_REL)}）里"
             "没有任何 ok 边指向核心卡的卡 · S3' 派生，不加字段",
             "> 核心扩表后重跑 `knowledger align` 自动重试；本文件重跑 `knowledger unplaced` 覆盖", ""]
    lines += [f"- `{cid}` 「{f.get('name')}」 [{f.get('type')}] ｜ {note}{' ｜ ★ 新提议' if is_new else ''}"
              for f, cid, note, is_new in rows]
    if not rows:
        lines.append("（无：所有外围卡都有 ok 边指向核心卡）")
    else:
        lines += ["", f"共 {len(rows)} 张" + (f"，{n_new} 张出现新提议" if n_new else "")]
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"\nunplaced：{len(rows)} 张待归位 → {out.relative_to(cfg.root)}"
          + (f"（{n_new} 张出现新提议）" if n_new else ""))
    return 0
