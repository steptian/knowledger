"""cli.py — one verb per step. Run `knowledger` from anywhere inside a kb directory (walks up like git)."""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from . import __version__
from . import assets
from . import compile as C
from . import align, core, ingest, review, source_review
from .config import ConfigError, load as load_cfg

TEMPLATES = Path(__file__).parent / "templates"


def _init(args) -> int:
    dest = Path(args.dir)
    if (dest / "knowledger.yaml").exists() and not args.force:
        print(f"✗ {dest}/knowledger.yaml 已存在（--force 覆盖配置，不碰数据）")
        return 1
    dest.mkdir(parents=True, exist_ok=True)
    for sub in ("raw", "staging", "blocks", "ontology", "eval"):
        (dest / sub).mkdir(exist_ok=True)
    tpl = (TEMPLATES / "knowledger.yaml").read_text(encoding="utf-8")
    (dest / "knowledger.yaml").write_text(tpl.replace("__NAME__", args.name or dest.name), encoding="utf-8")
    for name in ("glossary.csv", "taxonomy.md", "gitignore"):
        out = dest / (".gitignore" if name == "gitignore" else f"ontology/{name}")
        if not out.exists():
            out.write_text((TEMPLATES / name).read_text(encoding="utf-8"), encoding="utf-8")
    (dest / "raw" / "README.md").write_text(
        "# raw/ · 只读归档\n\n`knowledger scan` 把文档**原样**放这里：零改名、零改结构。此后 raw 只增不改。\n", encoding="utf-8")
    # one good example + one deliberately broken, so `knowledger selftest` has teeth on day one.
    # first block = first declared in the template (product), and its owner (张三) — both in the template.
    first_block, first_owner = "product", "张三"
    ex = dest / "blocks" / first_block / "examples"
    ex.mkdir(parents=True, exist_ok=True)
    (ex / "EXAMPLE-001.md").write_text(
        (TEMPLATES / "example.md").read_text(encoding="utf-8").replace("__FIRST_BLOCK__", first_block), encoding="utf-8")
    (ex / "_bad-001.md").write_text(
        (TEMPLATES / "example_bad.md").read_text(encoding="utf-8").replace("__FIRST_BLOCK__", first_block), encoding="utf-8")
    print(f"init → {dest}/\n"
          f"  knowledger.yaml      ← 唯一配置：改名字 / 块 / owners / 类型\n"
          f"  ontology/       ← glossary.csv 术语表（3 行示例）、taxonomy.md\n"
          f"  blocks/         ← 一条好样例 + 一条故意违规（selftest 用）\n\n"
          f"下一步：编辑 knowledger.yaml 填你的块和 owner → `knowledger scan <文档目录>` → `knowledger cards`")
    return 0


def _approve(a) -> int:
    if a.all:
        if a.card or a.rel or a.other or a.verdict:
            print("✗ --all 批量模式不传 card/rel/other/verdict（那是单条模式）")
            return 1
        if not a.block:
            print("✗ --all 需要 --block（批量背书只作用于本块，不越界）")
            return 1
        if not a.xlsx:
            print("✗ --all 需要 --xlsx（证据指针 batch:<源表 sha8>:<行 sha>:<日期> 要算源表指纹）")
            return 1
        return review.approve_all(load_cfg(), a.block, a.by, a.xlsx, a.exported, a.note or a.note_kw, a.batch_rel)
    if not (a.card and a.rel and a.other and a.verdict):
        print("✗ 单条审批需要 card rel other verdict 四个位置参数（或用 --block <块> --all 批量）")
        return 1
    return review.approve(load_cfg(), a.card, a.rel, a.other, a.verdict, a.note or a.note_kw, a.by)


def _recall(a) -> int:
    if bool(a.query) == bool(a.card_id):
        print("✗ recall 的 query 与 --id 二选一：精确反查 `knowledger recall --id F-xxx`；关键词召回传 query")
        return 1
    return C.recall_cmd(load_cfg(), a.query or "", a.card_id)


def _serve(a) -> int:
    try:
        from .mcp_server import serve
    except ImportError:
        print("✗ 需要 MCP SDK：pip install 'knowledger[mcp]'", file=sys.stderr)
        return 2
    token = None
    if a.http and not a.tokens_file and a.token_env:
        token = os.environ.get(a.token_env)
        if not token:
            print(f"✗ 环境变量 {a.token_env} 为空——先 export {a.token_env}=<token>", file=sys.stderr)
            return 2
    return serve(root=a.root, http=a.http, host=a.host, port=a.port, token=token,
                 allowed_hosts=[h for h in (a.allowed_hosts or "").split(",") if h],
                 tokens_file=a.tokens_file or None,
                 admin_port=a.admin_port or None,
                 admin_token=os.environ.get(a.admin_token_env) if a.admin_port else None,
                 public_url=a.public_url)


def _token_cmd(a) -> int:
    from .remote import TokenStore
    store = TokenStore(a.file)
    if a.action == "list":
        if not store.list():
            print("（还没有 token）")
        for t in store.list():
            print(f"{t.public()['token']}  {t.role:8}  {t.name}  {t.created}")
        return 0
    if a.action == "create":
        if not a.name:
            print("✗ 要 --name（持有人名字）")
            return 1
        t = store.create(a.name, a.role)
        print(f"✓ 已签发：{t.name}（{'全权' if t.role == 'full' else '只读'}）\n  Bearer {t.token}\n  （只显示这一次，丢了就撤销重发）")
        return 0
    # revoke：支持唯一前缀（也能直接粘 `token list` 里那个带 … 的显示值）
    clean = a.token.split("…")[0].strip()
    hits = [t for t in store.list() if t.token == clean or t.token.startswith(clean)]
    if not hits:
        print(f"✗ 没找到匹配 {clean!r} 的 token")
        return 1
    if len(hits) > 1:
        print("✗ 前缀匹配到多个 token，请给更长的前缀")
        return 1
    store.revoke(hits[0].token)
    print(f"✓ 已撤销 {hits[0].name}（{hits[0].role}）")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="knowledger", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--version", action="version", version=f"knowledger {__version__}")
    sp = ap.add_subparsers(dest="cmd", required=True)

    i = sp.add_parser("init", help="在工作目录生成骨架（空模板）")
    i.add_argument("dir", nargs="?", default=".")
    i.add_argument("--name", help="知识库名字（默认目录名）")
    i.add_argument("--force", action="store_true", help="覆盖 knowledger.yaml")
    i.set_defaults(fn=_init)

    s = sp.add_parser("scan", help="文档原样进 raw/")
    s.add_argument("src", nargs="+")
    s.set_defaults(fn=lambda a: ingest.scan(load_cfg(), a.src))

    lk = sp.add_parser("lark", help="飞书文档经 lark-cli 拉 markdown 进 raw/feishu/（外部命令，核心零依赖）")
    lk.add_argument("url", nargs="+")
    lk.set_defaults(fn=lambda a: ingest.lark(load_cfg(), a.url))

    sp.add_parser("cards", help="为 raw/ 每份文档建索引卡 → staging/").set_defaults(
        fn=lambda a: ingest.cards(load_cfg()))

    sp.add_parser("check", help="关 1 结构 + 关 3 块归属 + 关 6 边已人审").set_defaults(fn=lambda a: core.check(load_cfg()))
    l = sp.add_parser("lint", help="关 2：术语覆盖率 + 待归一队列")
    l.add_argument("--upstream", help="上游目录（与上游源同步检测）")
    l.set_defaults(fn=lambda a: core.lint(load_cfg(), a.upstream))
    sp.add_parser("snapshot", help="关 4：deprecated 物理移出快照").set_defaults(fn=lambda a: core.snapshot(load_cfg()))
    sp.add_parser("selftest", help="故意违规样例必须被拦").set_defaults(fn=lambda a: core.selftest(load_cfg()))

    a = sp.add_parser("add", help="新建一条实例骨架（不手写 frontmatter 也行）")
    for k in ("--type", "--id", "--name", "--owner", "--block"):
        a.add_argument(k, required=True)
    a.add_argument("--doc")
    a.add_argument("--ver", default="1")
    a.set_defaults(fn=lambda x: core.add(load_cfg(), type_=x.type, id_=x.id, name=x.name, owner=x.owner,
                                         block=x.block, doc=x.doc, ver=x.ver))

    sp.add_parser("build", help="编译：本体产物 + AI 快照 + rewrite 词典 → build/").set_defaults(
        fn=lambda x: C.build(load_cfg()))
    sp.add_parser("verify", help="编译三道关：格式 / 指纹 / 回溯").set_defaults(fn=lambda x: C.check_cmd(load_cfg()))
    q = sp.add_parser("recall", help="召回材料包（advisory）；--id 精确反查一张卡")
    q.add_argument("query", nargs="?", default=None)
    q.add_argument("--id", dest="card_id", help="卡 id，如 F-124：返回该卡 + 定义 + 层级路径 + 一跳邻居边")
    q.set_defaults(fn=_recall)
    refresh = sp.add_parser("refresh", help="查看源文变更，带 --revision 和 --by 确认并重建")
    refresh.add_argument("card")
    refresh.add_argument("--by")
    refresh.add_argument("--revision")
    refresh.set_defaults(fn=lambda a: source_review.command(load_cfg(), a))
    sp.add_parser("drift", help="哪些源文档变了 → 待重审").set_defaults(fn=lambda x: C.drift(load_cfg()))
    sp.add_parser("assets", help="生成资产台账 → build/ASSETS.md（聚合/完整性/覆盖度矩阵，人看）").set_defaults(
        fn=lambda a: assets.run(load_cfg()))
    rv = sp.add_parser("review", help="待审清单")
    rv.add_argument("what", choices=["cards", "edges", "defs", "tree", "import"])
    rv.add_argument("--block")
    rv.add_argument("--type", action="append", help="按实例类型过滤（可多次传，取并集；仅 defs / edges 生效）")
    rv.add_argument("--file", help="review import：指定导出文件路径（默认取 ~/Downloads 最新）")
    rv.set_defaults(fn=lambda x: review.run(load_cfg(), x.what, x.block, getattr(x, "file", None), getattr(x, "type", None)))
    cl = sp.add_parser("claim", help="认领一张 staging 卡：写 owner、归位 blocks/<块>/（权限=关 3 同表）")
    cl.add_argument("card")
    cl.add_argument("--block", help="纠正归属块（默认卡上机器推断的块）")
    cl.add_argument("--owner", help="责任人（默认同 --by）")
    cl.add_argument("--by", required=True, help="操作人，须是该块 owner")
    cl.set_defaults(fn=lambda a: review.claim(load_cfg(), a.card, a.block, a.owner, a.by))
    ac = sp.add_parser("activate", help="把卡 status 从 draft 置为 active（权限=块 owner，与 approve/claim 同表）")
    ac.add_argument("card")
    ac.add_argument("--by", required=True, help="操作人，须是该块 owner")
    ac.set_defaults(fn=lambda a: review.activate(load_cfg(), a.card, a.by))
    sp.add_parser("graph", help="输出 Mermaid 关系图文本（贴飞书/Notion 即可看）").set_defaults(
        fn=lambda x: review.mermaid_cmd(load_cfg()))
    o_ = sp.add_parser("open", help="浏览器打开 build/ 下的页面：graph（默认，待办总览）或 review（候选审核，键盘流）")
    o_.add_argument("what", nargs="?", choices=["graph", "review"], default="graph")
    o_.set_defaults(fn=lambda x: review.open_html(load_cfg(), x.what))
    ap_ = sp.add_parser("serve", help="以 MCP server 启动（stdio）。需 pip install knowledger[mcp]")
    ap_.add_argument("--http", action="store_true", help="远程模式：streamable-http（端点 /mcp），默认 stdio")
    ap_.add_argument("--host", default="127.0.0.1", help="http 模式监听地址（默认 127.0.0.1）")
    ap_.add_argument("--port", type=int, default=8848, help="http 模式端口（默认 8848）")
    ap_.add_argument("--root", help="知识库目录（默认：从当前目录往上找 knowledger.yaml）")
    ap_.add_argument("--token-env", default="KNOWLEDGER_TOKEN",
                      help="从哪个环境变量读 Bearer token（默认 KNOWLEDGER_TOKEN）；http 模式绑非本机必须带")
    ap_.add_argument("--allowed-hosts", default="",
                      help="http 模式允许的 Host 白名单（逗号分隔）；反代后必须带上公网域名，否则 SDK 报 421")
    ap_.add_argument("--tokens-file", default="",
                      help="多 token 文件（名字/角色/令牌）：readonly 令牌禁写工具；给了它就忽略 --token-env")
    ap_.add_argument("--admin-port", type=int, default=0,
                      help="起一个只绑 127.0.0.1 的 token 管理界面（需 --tokens-file + admin token）")
    ap_.add_argument("--admin-token-env", default="KNOWLEDGER_ADMIN_TOKEN",
                      help="从哪个环境变量读管理界面 admin token（默认 KNOWLEDGER_ADMIN_TOKEN）")
    ap_.add_argument("--public-url", default="",
                      help="对外 MCP 端点 URL（如 https://kb.example.com/mcp）——管理界面用它生成安装文本")
    ap_.set_defaults(fn=_serve)
    itb = sp.add_parser("import-table", help="核心表 xlsx → 核心卡（每行一卡，id=F-<功能ID>，层级 → contains 边；合并写）")
    itb.add_argument("xlsx")
    itb.add_argument("--block", default="product", help="目标块（默认 product）")
    itb.add_argument("--owner", required=True, help="新卡 owner（须在该块 owners 里；已有卡保留原 owner）")
    itb.add_argument("--refresh-definitions", action="store_true",
                     help="重导时用表里的概述/逻辑覆盖 ## 定义（默认不碰人写的定义）")
    itb.set_defaults(fn=lambda x: review.import_table(load_cfg(), x.xlsx, x.block, x.owner, x.refresh_definitions))

    al_ = sp.add_parser("align", help="S2'：外围卡 ↔ 核心卡对齐——提议（人读）、实例化素材、落待审边（人审后才进产物）")
    al_.add_argument("--material", help="外围素材目录：每份 md 建一张外围卡（按子目录前缀定类型；06_* 不建卡）")
    al_.add_argument("--apply", metavar="CARD", help="把这张外围卡的提议落成待审边（需 --to --by；不自动签 ok）")
    al_.add_argument("--to", help="目标核心卡 id")
    al_.add_argument("--by", help="操作人，须是外围卡所在块 owner（与 approve 同表）")
    al_.set_defaults(fn=lambda a: align.instantiate(load_cfg(), a.material)
                     if a.material else
                     align.apply(load_cfg(), a.apply, a.to, a.by)
                     if a.apply else
                     align.run(load_cfg()))
    sp.add_parser("unplaced", help="S3'：待归位清单（外围卡没有任何 ok 边指向核心卡）→ ontology/unplaced.md").set_defaults(
        fn=lambda a: align.unplaced(load_cfg()))

    tk = sp.add_parser("token", help="远程 token 管理：create（签发）/ list（列出）/ revoke（撤销）")
    tk.add_argument("action", choices=["list", "create", "revoke"])
    tk.add_argument("--file", default=os.environ.get(
        "KNOWLEDGER_TOKENS_FILE", str(Path.home() / ".knowledger" / "tokens.json")),
        help="token 文件路径（默认 ~/.knowledger/tokens.json，或环境变量 KNOWLEDGER_TOKENS_FILE）")
    tk.add_argument("--name", default="", help="持有人名字（create）")
    tk.add_argument("--role", default="readonly", choices=["readonly", "full"], help="角色（create）")
    tk.add_argument("token", nargs="?", default="", help="要撤销的 token（全串或唯一前缀）")
    tk.set_defaults(fn=_token_cmd)

    ap_ = sp.add_parser("approve", help="人审一条边（关 6）；--all 批量背书本块全部待审边")
    for k in ("card", "rel", "other", "verdict"):
        ap_.add_argument(k, nargs="?")
    ap_.add_argument("note", nargs="?", default="")
    ap_.add_argument("--block", help="--all 时必传：只背书这个块的边")
    ap_.add_argument("--all", action="store_true", help="批量背书本块全部待审边")
    ap_.add_argument("--xlsx", help="--all 时必传：源表路径，算证据指针的源表 sha8")
    ap_.add_argument("--exported", help="源表导出日期（默认从文件名里的 20261124 解析）")
    ap_.add_argument("--note", dest="note_kw", default="", help="--all 时附加在证据指针后的备注")
    ap_.add_argument("--batch-rel", default="contains",
                     help="--all 只背书这种关系的边（默认 contains；对齐边 covers/about/applies_to 要人逐条审）")
    ap_.add_argument("--by", required=True, help="审核人")
    ap_.set_defaults(fn=_approve)

    args = ap.parse_args(argv)
    try:
        return args.fn(args)
    except (ConfigError, core.GateError, review.ReviewDenied) as e:
        print(f"✗ {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
