"""Compare the reviewed Doc with its current source, independently of scan time."""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from datetime import datetime
from zoneinfo import ZoneInfo

from . import fm, ingest
from .config import Config
from .core import GateError

_SECTION = re.compile(r"^## 候选条目[^\n]*\n.*?(?=^## |\Z)", re.M | re.S)
_SHA = re.compile(r"(`raw/[^`]+`[　 ]+sha `)([a-fA-F0-9]{8,64})`")


def _digest(data):
    return hashlib.sha256(data).hexdigest()


def _source(cfg, src):
    path = (cfg.root / src).resolve()
    if not path.is_relative_to(cfg.raw.resolve()):
        raise GateError("来源不在 raw 目录内")
    return path


def pending(cfg: Config) -> list[dict]:
    rows = []
    for _, f, body in ingest.iter_cards(cfg, include_staging=False):
        if f.get("type") != "Doc" or f.get("status") in ("deprecated", "已废弃"):
            continue
        src, _ = ingest.source_of(body, cfg)
        if not src:
            continue
        path = _source(cfg, src)
        current = _digest(path.read_bytes()) if path.is_file() else ""
        old = _SHA.search(body)
        baseline = str(f.get("source_sha", "")).removeprefix("sha256-") or (
            old[2].lower() if old else ""
        )
        side = path.with_name(path.name + ".md")
        side_changed = "sidecar_sha" in f and f["sidecar_sha"] != ingest.sidecar_sha(
            side
        )
        if baseline and current.startswith(baseline) and not side_changed:
            continue
        rows.append(
            {
                "id": f.get("id"),
                "owner": f.get("owner"),
                "src": src,
                "name": f.get("name"),
                "block": f.get("block"),
                "status": f.get("status"),
                "reason": "原件缺失"
                if not current
                else (
                    "旁车已变"
                    if side_changed
                    else ("原件已变" if baseline else "缺少审核指纹")
                ),
            }
        )
    return rows


def _prepare(cfg, cid, by=None):
    from .review import _definition, _edges

    if not any(row["id"] == cid for row in pending(cfg)):
        raise GateError("该卡当前没有待复审的来源，请刷新待办")
    matches = [
        (p, f, b) for p, f, b in ingest.iter_cards(cfg, False) if f.get("id") == cid
    ]
    if len(matches) != 1:
        raise GateError("卡号不唯一，请先处理重复卡")
    card, f, body = matches[0]
    block = cfg.blocks.get(f.get("block"))
    if by is not None and (
        not block or by != f.get("owner") or by not in (block.owners or [])
    ):
        raise GateError("仅该卡的具名负责人且具备块审核权限才能确认")
    src, _ = ingest.source_of(body, cfg)
    path = _source(cfg, src)
    if not path.is_file():
        raise GateError("原件缺失，请先恢复原件或由维护者确认废弃")
    section = _SECTION.search(body)
    if not section or not _SHA.search(body) or len(_SECTION.findall(body)) != 1:
        raise GateError("非标准索引卡，请维护者人工核对来源和候选段落")
    raw = path.read_bytes()
    digest = _digest(raw)
    side = path.with_name(path.name + ".md")
    if side.exists():
        if not side.resolve().is_relative_to(
            cfg.raw.resolve()
        ) or ingest._sidecar_stale(side, digest[:12]):
            raise GateError("旁车待更新，请维护者先检查并重新运行 cards")
        text = side.read_text(encoding="utf-8")
    elif path.suffix.lower() in ingest.BINARY_EXT | ingest.DOCX_EXT:
        raise GateError("请维护者先运行 cards 并核对抽取的旁车文本")
    else:
        text = raw.decode("utf-8-sig")
    if not text.strip():
        raise GateError("没有可复审的正文，请检查原件或旁车")
    cands = ingest.extract_candidates(cfg, text)
    after = f"## 候选条目（{len(cands)} 条；人审后决定哪些升为实例）\n\n" + "\n".join(
        ingest.candidate_lines(cands)
    )
    edges = [
        f"{e['card']} · {e['rel']} · {e['from'] or e['to']} · {e['review']['verdict'] or '待审'}"
        for e in _edges(cfg)
        if cid in (e["card"], e["from"], e["to"])
    ]
    data = dict(
        id=cid,
        src=src,
        before=section[0].strip(),
        after=after,
        text=text,
        definition=_definition(body),
        edges=edges,
        sha=digest,
        sidecar_sha=ingest.sidecar_sha(side),
    )
    data["revision"] = _digest(json.dumps([data, f, body], sort_keys=True).encode())
    return data, card, f, body


def preview(cfg, cid, by=None):
    return _prepare(cfg, cid, by)[0]


def confirm(cfg, cid, by, revision):
    """Keep the same card, human definition and reviewed links. Journal each source revision."""
    import fcntl

    from . import compile as compiler

    cfg.build.mkdir(exist_ok=True)
    with (cfg.build / ".refresh.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        data, card, f, body = _prepare(cfg, cid, by)
        if not by or data["revision"] != revision:
            raise GateError("预览后内容已变化，请重新查看差异再确认")
        digest = data["sha"]
        now = datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(timespec="seconds")
        history = f.setdefault("source_reviews", [])
        if not isinstance(history, list):
            raise GateError("来源审核历史格式异常，请维护者检查")
        history.append(
            {
                "by": by,
                "at": now,
                "previous": f.get("source_sha") or "sha256-" + _SHA.search(body)[2],
                "accepted": "sha256-" + digest,
                "revision": revision,
            }
        )
        f["source_sha"] = "sha256-" + digest
        f["sidecar_sha"] = data["sidecar_sha"]
        body = _SECTION.sub(lambda _: data["after"] + "\n\n", body, count=1)
        body = _SHA.sub(lambda m: m[1] + digest[:8] + "`", body, count=1)
        updated = fm.dump(f, body)
        if fm.parse(updated)[0] != f:
            raise GateError("审核信息无法完整保存，请检查卡片字段")
        with tempfile.NamedTemporaryFile(
            dir=card.parent, mode="w", encoding="utf-8", delete=False
        ) as tmp:
            try:
                tmp.write(updated)
                tmp.flush()
                os.chmod(tmp.name, card.stat().st_mode & 0o777)
                os.replace(tmp.name, card)
            finally:
                if os.path.exists(tmp.name):
                    os.unlink(tmp.name)
        return compiler.build(cfg)


def status_of(cfg, cid: str) -> str:
    """卡当前 status（确认后提示「草稿仍需激活」还是「已恢复展示」要用）。"""
    for _p, f, _b in ingest.iter_cards(cfg, False):
        if str(f.get("id")) == str(cid):
            return f.get("status") or ""
    return ""


def command(cfg, args):
    if not args.revision and not args.by:
        print(json.dumps(preview(cfg, args.card), ensure_ascii=False, indent=2))
        return 0
    if not args.revision or not args.by:
        raise GateError("确认需要同时指定 --revision 和 --by")
    rc = confirm(cfg, args.card, args.by, args.revision)
    if rc:
        print("已确认来源。本轮尚未发布，请查看待办与构建日志。")
    elif status_of(cfg, args.card) == "draft":
        print("已确认来源。构建完成，当前仍为草稿，需激活后才会对读者展示。")
    else:
        left = len(pending(cfg))
        print(
            "已确认来源。已重新发布并恢复展示。"
            + (f"（另有 {left} 张卡待复审已隔离）" if left else "")
        )
    return rc


def dashboard(cfg, name, role):
    from . import compile as compiler
    from .review import _edges

    tasks = pending(cfg)
    cards = ingest.iter_cards(cfg, False)
    counts = {
        "pending": len(tasks),
        "unclaimed": sum(
            1
            for p in cfg.staging.glob("*.md")
            if fm.read_card(p)[0].get("owner", "待审") == "待审"
        ),
        "drafts": sum(f.get("status") == "draft" for _, f, _ in cards),
        "edges": sum(
            e["review"]["verdict"] not in ("ok", "wrong") for e in _edges(cfg)
        ),
        "missing_reviewers": sum(
            f.get("type") == "Article"
            and f.get("reviewer") in (None, "", "待补", "待审")
            and f.get("status") not in ("deprecated", "已废弃")
            for _, f, _ in cards
        ),
    }
    mine = []
    for task in tasks:
        if role != "admin" and (role != "full" or task["owner"] != name):
            continue
        block = cfg.blocks.get(task["block"])
        task["can_review"] = bool(
            role == "full" and block and name in (block.owners or [])
        )
        mine.append(task)
    sync_path = cfg.build / "sync-status.json"
    sync = None
    if sync_path.is_file() and role in ("full", "admin"):
        try:
            sync = json.loads(sync_path.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            sync = {"state": "error", "message": "同步状态文件无法读取，请检查回流日志"}
    path = cfg.build / "ontology.json"
    try:
        onto = compiler._read_json(path, cfg.root) if path.exists() else None
        state = compiler.publication(
            cfg, onto, pending=tasks, require_snapshot_sync=False
        )
    except GateError as exc:
        state = {"ready": False, "reason": str(exc), "published_at": ""}
    return dict(
        name=name, role=role, publication=state, sync=sync, counts=counts, tasks=mine
    )
